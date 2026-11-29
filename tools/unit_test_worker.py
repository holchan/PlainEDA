"""Collect and execute the repository's unit tests through pytest hooks."""

from __future__ import annotations

import hashlib
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from requirement_witnesses import SCHEMA, definitions, digest, observations, validate_inventory


class UnitTestReportPlugin:
    """Retain one terminal outcome for each repository-relative pytest item."""

    def __init__(
        self, root: Path, shard_index: int = 0, shard_count: int = 1, profile: str = "full"
    ) -> None:
        if profile not in {"full", "fast"}:
            raise ValueError("Unknown unit selection profile.")
        self.requirement_inventory: list[dict[str, str]] = []
        self.requirement_definitions = definitions(root)
        self.profile = profile
        self.inventory_node_ids: list[str] = []
        self.slow_node_ids: list[str] = []
        if not 0 <= shard_index < shard_count:
            raise ValueError("Invalid unit shard coordinates.")
        self.shard_index = shard_index
        self.shard_count = shard_count
        self.collection_node_ids: list[str] = []
        self.root = root.resolve()
        self.node_ids: list[str] = []
        self.reports: dict[str, list[Any]] = defaultdict(list)
        self.collection_complete = False
        self.collection_errors: list[str] = []
        self.infrastructure_messages: list[str] = []
        self.session_exit_code: int | None = None

    def _relative_nodeid(self, nodeid: str) -> str:
        path_text, separator, suffix = nodeid.replace("\\", "/").partition("::")
        candidate = Path(path_text)
        if not candidate.is_absolute():
            candidate = self.root / candidate
        try:
            relative = candidate.resolve().relative_to(self.root).as_posix()
        except ValueError as exc:
            raise ValueError("A collected item is outside the repository root.") from exc
        if not relative.startswith("tests/unit/"):
            raise ValueError("A collected item is outside tests/unit.")
        return f"{relative}{'::' + suffix if separator else ''}"

    def pytest_collectreport(self, report: Any) -> None:
        if report.failed:
            self.collection_errors.append(str(report.nodeid))

    def pytest_collection_finish(self, session: Any) -> None:
        self.collection_complete = True
        collected: list[str] = []
        for item in session.items:
            try:
                collected.append(self._relative_nodeid(str(item.nodeid)))
            except ValueError as exc:
                self.infrastructure_messages.append(str(exc))

        duplicates = sorted(node_id for node_id, count in Counter(collected).items() if count > 1)
        if duplicates:
            self.infrastructure_messages.append(
                f"Duplicate pytest node IDs: {', '.join(duplicates)}"
            )
            session.shouldfail = "Duplicate pytest node IDs were rejected."
        self.inventory_node_ids = sorted(set(collected))
        self.slow_node_ids = sorted(
            node_id
            for item, node_id in zip(session.items, collected, strict=True)
            if item.get_closest_marker("slow") is not None
        )
        for item, node_id in zip(session.items, collected, strict=True):
            for marker in getattr(item, "iter_markers", lambda name: [])("requirement"):
                if (
                    len(marker.args) != 2
                    or marker.kwargs
                    or any(not isinstance(arg, str) for arg in marker.args)
                ):
                    self.infrastructure_messages.append("Malformed requirement marker.")
                    continue
                self.requirement_inventory.append(
                    {
                        "requirement": marker.args[0],
                        "case": marker.args[1],
                        "node_id": node_id,
                    }
                )
        self.requirement_inventory.sort(key=lambda row: (row["requirement"], row["case"]))
        try:
            validate_inventory(
                self.requirement_inventory, self.requirement_definitions, self.inventory_node_ids
            )
        except ValueError as exc:
            self.infrastructure_messages.append(str(exc))
        slow = set(self.slow_node_ids)
        self.collection_node_ids = [
            node_id
            for node_id in self.inventory_node_ids
            if self.profile == "full" or node_id not in slow
        ]
        self.node_ids = self.collection_node_ids[self.shard_index :: self.shard_count]
        selected = set(self.node_ids)
        session.items[:] = [
            item
            for item, node_id in zip(session.items, collected, strict=True)
            if node_id in selected
        ]

    def pytest_runtest_logreport(self, report: Any) -> None:
        try:
            node_id = self._relative_nodeid(str(report.nodeid))
        except ValueError as exc:
            self.infrastructure_messages.append(str(exc))
            return
        if node_id not in self.node_ids:
            self.infrastructure_messages.append(f"Unexpected pytest item report: {node_id}")
        self.reports[node_id].append(report)

    def pytest_sessionfinish(self, session: Any, exitstatus: int) -> None:
        self.session_exit_code = int(exitstatus)

    def summary(self, exit_code: int) -> dict[str, Any]:
        collection_successful = (
            self.collection_complete
            and not self.collection_errors
            and not self.infrastructure_messages
            and bool(self.collection_node_ids or self.node_ids)
        )
        failure_cases: list[str] = []
        error_cases: list[str] = []
        skipped_cases: list[str] = []
        completed_node_ids: list[str] = []

        for node_id in self.node_ids:
            reports = self.reports.get(node_id, [])
            terminal_reports = [
                report for report in reports if getattr(report, "context", None) is None
            ]
            phases = {report.when for report in terminal_reports}
            setup_passed = any(
                report.when == "setup" and report.outcome == "passed" for report in terminal_reports
            )
            complete = {"setup", "teardown"} <= phases and (not setup_passed or "call" in phases)
            if complete:
                completed_node_ids.append(node_id)
            if not complete:
                self.infrastructure_messages.append(f"Incomplete pytest item reports: {node_id}")
            failed = [report for report in reports if report.outcome == "failed"]
            phase_error = any(report.when in {"setup", "teardown"} for report in failed)
            call_failure = any(report.when == "call" for report in failed)
            skipped = any(report.outcome == "skipped" for report in terminal_reports)
            if phase_error or not complete:
                error_cases.append(node_id)
            elif call_failure:
                failure_cases.append(node_id)
            elif skipped:
                skipped_cases.append(node_id)

        if self.collection_errors:
            self.infrastructure_messages.append(
                "Pytest collection reported an import or collection error."
            )
        if not self.collection_complete:
            self.infrastructure_messages.append("Pytest did not complete unit collection.")
        if self.session_exit_code is None:
            self.infrastructure_messages.append("Pytest did not finish its session.")
        elif self.session_exit_code != exit_code:
            self.infrastructure_messages.append("Pytest worker and session exit codes differ.")
        if not (self.collection_node_ids or self.node_ids):
            self.infrastructure_messages.append("Pytest collected no unit tests.")
        if exit_code not in {0, 1} and not (
            exit_code == 5 and collection_successful and not self.node_ids
        ):
            self.infrastructure_messages.append(
                f"Pytest exited with infrastructure code {exit_code}."
            )
        if exit_code == 1 and not failure_cases and not error_cases:
            self.infrastructure_messages.append("Pytest failed without a failing item report.")

        infrastructure_error = bool(self.infrastructure_messages)
        successful = (
            exit_code in {0, 5}
            and collection_successful
            and not failure_cases
            and not error_cases
            and not infrastructure_error
        )
        requirement_outcomes = [
            {
                "node_id": binding["node_id"],
                "reports": [
                    {
                        "phase": report.when,
                        "outcome": report.outcome,
                        "expected_failure": hasattr(report, "wasxfail"),
                        "subtest": getattr(report, "context", None) is not None,
                    }
                    for report in self.reports.get(binding["node_id"], [])
                ],
            }
            for binding in self.requirement_inventory
            if binding["node_id"] in self.node_ids
        ]
        requirement_observations = observations(
            self.requirement_inventory, self.node_ids, requirement_outcomes
        )
        if infrastructure_error:
            for observation in requirement_observations:
                observation["observation"] = "not-passed"
        summary: dict[str, Any] = {
            "witness_schema": SCHEMA,
            "requirement_inventory": self.requirement_inventory,
            "requirement_inventory_sha256": digest(self.requirement_inventory),
            "requirement_outcomes": requirement_outcomes,
            "requirement_observations": requirement_observations,
            "schema": "plaineda/unit-run/1",
            "optimized": sys.flags.optimize > 0,
            "profile": self.profile,
            "selection": "all" if self.profile == "full" else "not slow",
            "inventory_node_ids": self.inventory_node_ids,
            "slow_node_ids": self.slow_node_ids,
            "inventory_sha256": _digest(self.inventory_node_ids),
            "slow_sha256": _digest(self.slow_node_ids),
            "shard_index": self.shard_index,
            "shard_count": self.shard_count,
            "collection_node_ids": self.collection_node_ids or self.node_ids,
            "assigned_node_ids": self.node_ids,
            "completed_node_ids": completed_node_ids,
            "subtests": dict(
                Counter(
                    report.outcome
                    for reports in self.reports.values()
                    for report in reports
                    if getattr(report, "context", None) is not None
                )
            ),
            "tests": len(self.node_ids),
            "failures": len(failure_cases),
            "errors": len(error_cases),
            "skipped": len(skipped_cases),
            "failure_cases": failure_cases,
            "error_cases": error_cases,
            "skipped_cases": skipped_cases,
            "collection_complete": self.collection_complete,
            "successful": successful,
            "infrastructure_error": infrastructure_error,
        }
        if collection_successful:
            digest_input = "".join(
                f"{node_id}\n" for node_id in (self.collection_node_ids or self.node_ids)
            )
            summary["collection_sha256"] = hashlib.sha256(digest_input.encode("utf-8")).hexdigest()
        if infrastructure_error:
            summary["infrastructure_message"] = "; ".join(sorted(set(self.infrastructure_messages)))
        return summary


def _digest(nodes: list[str]) -> str:
    return hashlib.sha256("".join(node + "\n" for node in nodes).encode()).hexdigest()


def run_unit_tests(
    root: Path, shard_index: int = 0, shard_count: int = 1, profile: str = "full"
) -> tuple[dict[str, Any], int]:
    """Run tests/unit once and return a hook-derived summary and worker exit code."""
    import pytest

    repository = root.resolve()
    plugin = UnitTestReportPlugin(repository, shard_index, shard_count, profile)
    exit_code = int(
        pytest.main(
            [
                "--rootdir",
                str(repository),
                "--color=no",
                "-p",
                "no:cacheprovider",
                str(repository / "tests/unit"),
            ],
            plugins=[plugin],
        )
    )
    summary = plugin.summary(exit_code)
    if summary["successful"]:
        return summary, 0
    return summary, exit_code if exit_code else 1
