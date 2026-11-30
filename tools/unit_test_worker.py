"""Collect and execute the repository's unit tests through pytest hooks."""

from __future__ import annotations

import json
import os
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any
from uuid import uuid4


class UnitTestReportPlugin:
    """Retain one terminal outcome for each repository-relative pytest item."""

    def __init__(
        self,
        root: Path,
        shard_index: int = 0,
        shard_count: int = 1,
        profile: str = "full",
        partial_output: Path | None = None,
    ) -> None:
        if profile not in {"full", "fast"}:
            raise ValueError("Unknown unit selection profile.")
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
        self.partial_output = partial_output
        self._write_inventory()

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
        self._write_inventory()

    def pytest_runtest_logstart(self, nodeid: str, location: Any) -> None:
        try:
            started = self._relative_nodeid(nodeid)
        except ValueError as exc:
            self.infrastructure_messages.append(str(exc))
            return
        self._append_progress({"started": started})

    def pytest_runtest_logreport(self, report: Any) -> None:
        try:
            node_id = self._relative_nodeid(str(report.nodeid))
        except ValueError as exc:
            self.infrastructure_messages.append(str(exc))
            return
        if node_id not in self.node_ids:
            self.infrastructure_messages.append(f"Unexpected pytest item report: {node_id}")
        self.reports[node_id].append(report)
        reports = self.reports[node_id]
        if self.partial_output is not None and self._item_complete(reports):
            subtests = Counter(
                entry.outcome for entry in reports if getattr(entry, "context", None) is not None
            )
            self._append_progress(
                {"item": self._item_outcome(node_id, reports), "subtests": subtests}
            )

    def pytest_sessionfinish(self, session: Any, exitstatus: int) -> None:
        self.session_exit_code = int(exitstatus)

    @staticmethod
    def _item_complete(reports: list[Any]) -> bool:
        terminal_reports = [
            report for report in reports if getattr(report, "context", None) is None
        ]
        phases = {report.when for report in terminal_reports}
        setup_passed = any(
            report.when == "setup" and report.outcome == "passed" for report in terminal_reports
        )
        return {"setup", "teardown"} <= phases and (not setup_passed or "call" in phases)

    @staticmethod
    def _item_outcome(node_id: str, reports: list[Any]) -> dict[str, Any]:
        complete = UnitTestReportPlugin._item_complete(reports)
        terminal_reports = [
            report for report in reports if getattr(report, "context", None) is None
        ]
        failed = [report for report in reports if report.outcome == "failed"]
        phase_error = any(report.when in {"setup", "teardown"} for report in failed)
        call_failure = any(report.when == "call" for report in failed)
        skipped = any(report.outcome == "skipped" for report in terminal_reports)
        if phase_error or not complete:
            outcome = "error"
        elif call_failure:
            outcome = "failed"
        elif skipped:
            outcome = "skipped"
        else:
            outcome = "passed"
        failures: list[dict[str, Any]] = []
        for report in failed:
            context = getattr(report, "context", None)
            longrepr = getattr(report, "longrepr", None)
            failures.append(
                {
                    "phase": str(report.when),
                    "subtest": context is not None,
                    "context": str(context) if context is not None else None,
                    "detail": str(longrepr) if longrepr else "",
                }
            )
        failed_phases = sorted({str(entry["phase"]) for entry in failures})
        return {
            "node_id": node_id,
            "outcome": outcome,
            "failed_phase": ", ".join(failed_phases) if failed_phases else None,
            "failed_subtest": any(bool(entry["subtest"]) for entry in failures),
            "failure_details": failures,
            "failure_detail": "\n\n".join(
                str(entry["detail"]) for entry in failures if entry["detail"]
            ),
        }

    def _inventory_record(self) -> dict[str, Any]:
        return {
            "schema": "plaineda/unit-run-partial/2",
            "optimized": sys.flags.optimize > 0,
            "profile": self.profile,
            "selection": "all" if self.profile == "full" else "not slow",
            "shard_index": self.shard_index,
            "shard_count": self.shard_count,
            "inventory_node_ids": self.inventory_node_ids,
            "slow_node_ids": self.slow_node_ids,
            "collection_node_ids": self.collection_node_ids,
            "assigned_node_ids": self.node_ids,
            "collection_complete": self.collection_complete,
        }

    def _write_inventory(self) -> None:
        if self.partial_output is None:
            return
        staged = self.partial_output.with_name(
            f".{self.partial_output.name}.{os.getpid()}.{uuid4().hex}.tmp"
        )
        try:
            with staged.open("x", encoding="utf-8", newline="\n") as stream:
                json.dump(self._inventory_record(), stream, separators=(",", ":"))
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            for attempt in range(5):
                try:
                    os.replace(staged, self.partial_output)
                    break
                except PermissionError as exc:
                    if getattr(exc, "winerror", None) not in {5, 32, 33} or attempt == 4:
                        raise
                    time.sleep(0.05)
        finally:
            staged.unlink(missing_ok=True)

    def _append_progress(self, record: dict[str, Any]) -> None:
        if self.partial_output is None:
            return
        # The trailing newline commits this record for recovery after process termination.
        data = (json.dumps(record, separators=(",", ":")) + "\n").encode("utf-8")
        for attempt in range(5):
            try:
                stream = self.partial_output.open("ab")
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) not in {5, 32, 33} or attempt == 4:
                    raise
                time.sleep(0.05)
        # Retry only opening the file: a failed write may already have appended bytes.
        with stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())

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
        item_outcomes: list[dict[str, Any]] = []

        for node_id in self.node_ids:
            reports = self.reports.get(node_id, [])
            complete = self._item_complete(reports)
            if complete:
                completed_node_ids.append(node_id)
            if not complete:
                self.infrastructure_messages.append(f"Incomplete pytest item reports: {node_id}")
            item = self._item_outcome(node_id, reports)
            item_outcomes.append(item)
            if item["outcome"] == "error":
                error_cases.append(node_id)
            elif item["outcome"] == "failed":
                failure_cases.append(node_id)
            elif item["outcome"] == "skipped":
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
        summary: dict[str, Any] = {
            "schema": "plaineda/unit-run/1",
            "optimized": sys.flags.optimize > 0,
            "profile": self.profile,
            "selection": "all" if self.profile == "full" else "not slow",
            "inventory_node_ids": self.inventory_node_ids,
            "slow_node_ids": self.slow_node_ids,
            "shard_index": self.shard_index,
            "shard_count": self.shard_count,
            "collection_node_ids": self.collection_node_ids or self.node_ids,
            "assigned_node_ids": self.node_ids,
            "completed_node_ids": completed_node_ids,
            "items": item_outcomes,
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
        if infrastructure_error:
            summary["infrastructure_message"] = "; ".join(sorted(set(self.infrastructure_messages)))
        return summary


def run_unit_tests(
    root: Path,
    shard_index: int = 0,
    shard_count: int = 1,
    profile: str = "full",
    partial_output: Path | None = None,
) -> tuple[dict[str, Any], int]:
    """Run tests/unit once and return a hook-derived summary and worker exit code."""
    import pytest

    repository = root.resolve()
    plugin = UnitTestReportPlugin(repository, shard_index, shard_count, profile, partial_output)
    exit_code = int(
        pytest.main(
            [
                "--rootdir",
                str(repository),
                "--color=no",
                "--capture=tee-sys",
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
