"""Run unit tests in isolated Python modes and retain observed outcomes and logs."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from typing import Any, cast
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class ProcessResult:
    status: str
    returncode: int | None
    seconds: float
    summary: dict[str, Any] | None
    stdout_path: Path
    stderr_path: Path
    error: str | None = None
    partial_path: Path | None = None


def worker(
    shard_index: int = 0,
    shard_count: int = 1,
    profile: str = "full",
    partial_output: Path | None = None,
) -> int:
    """Execute the selected pytest unit collection in one Python mode."""
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(ROOT / "src"))
    from unit_test_worker import run_unit_tests

    summary, exit_code = run_unit_tests(ROOT, shard_index, shard_count, profile, partial_output)
    print(
        json.dumps(summary, separators=(",", ":")),
        flush=True,
    )
    return exit_code


def _ordinary(path: Path) -> bool:
    return not path.is_symlink() and not (hasattr(path, "is_junction") and path.is_junction())


def _worker_summary(stdout: bytes) -> dict[str, Any] | None:
    for line in reversed(stdout.decode("utf-8", errors="replace").splitlines()):
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if (
            isinstance(value, dict)
            and cast(dict[str, Any], value).get("schema") == "plaineda/unit-run/1"
        ):
            return cast(dict[str, Any], value)
    return None


def _read_partial(path: Path) -> dict[str, Any] | None:
    with path.open("rb") as stream:
        try:
            parsed = json.loads(stream.readline())
        except json.JSONDecodeError:  # An older single-document report can span lines.
            stream.seek(0)
            parsed = json.load(stream)
        if not isinstance(parsed, dict):
            return None
        header = cast(dict[str, Any], parsed)
        if header.get("schema") == "plaineda/unit-run-partial/1":
            return header if not stream.read().strip() else None
        if header.get("schema") != "plaineda/unit-run-partial/2":
            return None

        last_started: str | None = None
        outcomes: dict[str, dict[str, Any]] = {}
        for line in stream:
            if not line.endswith(b"\n"):  # Worker exited in the middle of its last append.
                break
            parsed = json.loads(line)
            if not isinstance(parsed, dict):
                return None
            record = cast(dict[str, Any], parsed)
            if isinstance(record.get("started"), str) and len(record) == 1:
                last_started = record["started"]
                continue
            raw_item = record.get("item")
            raw_counts = record.get("subtests")
            if not isinstance(raw_item, dict) or not isinstance(raw_counts, dict):
                return None
            item = cast(dict[str, Any], raw_item)
            counts = cast(dict[str, Any], raw_counts)
            if (
                not isinstance(item.get("node_id"), str)
                or not set(counts) <= {"passed", "failed", "skipped"}
                or any(type(n) is not int or n < 0 for n in counts.values())
            ):
                return None
            outcomes[item["node_id"]] = record
        subtests: Counter[str] = Counter()
        for record in outcomes.values():
            subtests.update(record["subtests"])
        return {
            **header,
            "items": [outcomes[node]["item"] for node in sorted(outcomes)],
            "last_started_node_id": last_started,
            "subtests": dict(subtests),
        }


def _partial_summary(
    path: Path | None, *, status: str, returncode: int | None, error: str | None
) -> dict[str, Any] | None:
    if path is None or not path.is_file():
        return None
    try:
        value = _read_partial(path)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if value is None:
        return None
    items_value = value.get("items")
    if not isinstance(items_value, list) or any(not isinstance(item, dict) for item in items_value):
        return None
    items = cast(list[dict[str, Any]], items_value)
    node_id_values = [item.get("node_id") for item in items]
    if any(not isinstance(node_id, str) for node_id in node_id_values):
        return None
    node_ids = cast(list[str], node_id_values)
    if len(node_ids) != len(set(node_ids)):
        return None
    outcome_values = [item.get("outcome") for item in items]
    if any(
        not isinstance(outcome, str) or outcome not in {"passed", "failed", "error", "skipped"}
        for outcome in outcome_values
    ):
        return None
    outcomes = cast(list[str], outcome_values)
    subtests_value = value.get("subtests")
    if not isinstance(subtests_value, dict) or any(
        type(subtests_value.get(key, 0)) is not int or subtests_value.get(key, 0) < 0
        for key in ("passed", "failed", "skipped")
    ):
        return None
    subtests = cast(dict[str, Any], subtests_value)
    interrupted = value.get("last_started_node_id")
    if interrupted is not None and not isinstance(interrupted, str):
        return None
    cases = {
        "failed": sorted(
            node_id
            for node_id, outcome in zip(node_ids, outcomes, strict=True)
            if outcome == "failed"
        ),
        "error": sorted(
            node_id
            for node_id, outcome in zip(node_ids, outcomes, strict=True)
            if outcome == "error"
        ),
        "skipped": sorted(
            node_id
            for node_id, outcome in zip(node_ids, outcomes, strict=True)
            if outcome == "skipped"
        ),
    }
    completed = sorted(node_ids)
    interrupted = interrupted if interrupted not in set(completed) else None
    return {
        "schema": "plaineda/unit-run/1",
        "partial": True,
        "optimized": value.get("optimized"),
        "profile": value.get("profile"),
        "selection": value.get("selection"),
        "shard_index": value.get("shard_index"),
        "shard_count": value.get("shard_count"),
        "inventory_node_ids": value.get("inventory_node_ids"),
        "slow_node_ids": value.get("slow_node_ids"),
        "collection_node_ids": value.get("collection_node_ids"),
        "assigned_node_ids": value.get("assigned_node_ids"),
        "completed_node_ids": completed,
        "collection_complete": value.get("collection_complete"),
        "items": items,
        "subtests": {key: subtests.get(key, 0) for key in ("passed", "failed", "skipped")},
        "tests": len(completed),
        "failures": len(cases["failed"]),
        "errors": len(cases["error"]),
        "skipped": len(cases["skipped"]),
        "failure_cases": cases["failed"],
        "error_cases": cases["error"],
        "skipped_cases": cases["skipped"],
        "interrupted_node_id": interrupted,
        "successful": False,
        "infrastructure_error": True,
        "infrastructure_message": error
        or f"Worker {status.lower()} (exit code {returncode}) before a complete summary.",
    }


def run_process(
    command: list[str],
    *,
    timeout: float,
    stdout_path: Path,
    stderr_path: Path,
    environment: dict[str, str],
    cancellation: Event | None = None,
    partial_output_path: Path | None = None,
) -> ProcessResult:
    """Run one owned unit worker and stream complete output directly to retained logs."""
    started = time.monotonic()
    status: str | None = None
    returncode: int | None = None
    error: str | None = None
    executable: str | None = None
    base_executable: str = getattr(sys, "_base_executable", sys.executable)
    if (
        os.name == "nt"
        and os.path.normcase(command[0]) == os.path.normcase(sys.executable)
        and os.path.normcase(base_executable) != os.path.normcase(sys.executable)
    ):
        # The Windows venv redirector waits for another Python process. Killing
        # only the redirector orphans that child with our log handles still open.
        # Launch CPython directly, using the same venv identity handoff as its
        # redirector, so wait/kill/terminate all address the actual worker.
        executable = base_executable
        environment = {**environment, "__PYVENV_LAUNCHER__": sys.executable}
    with stdout_path.open("xb") as stdout, stderr_path.open("xb") as stderr:
        try:
            process = subprocess.Popen(
                command,
                executable=executable,
                cwd=ROOT,
                env=environment,
                stdout=stdout,
                stderr=stderr,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except OSError as exc:
            status = "ERRORED"
            error = f"Worker could not start: {type(exc).__name__}."
            stderr.write(f"{type(exc).__name__}: {exc}\n".encode("utf-8", errors="replace"))
        else:
            try:
                if cancellation is None:
                    remaining = max(0.0, timeout - (time.monotonic() - started))
                    returncode = process.wait(timeout=remaining)
                else:
                    while True:
                        if cancellation.is_set():
                            raise KeyboardInterrupt
                        remaining = timeout - (time.monotonic() - started)
                        if remaining <= 0:
                            raise subprocess.TimeoutExpired(command, timeout)
                        try:
                            returncode = process.wait(timeout=min(0.1, remaining))
                            break
                        except subprocess.TimeoutExpired:
                            continue
            except subprocess.TimeoutExpired:
                process.kill()
                returncode = process.wait(timeout=15)
                status = "TIMED_OUT"
                error = f"Worker exceeded its {timeout}s process-exit deadline."
            except KeyboardInterrupt:
                process.terminate()
                try:
                    returncode = process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    returncode = process.wait(timeout=15)
                status = "CANCELLED"
                error = "The owned unit worker was cancelled; its complete logs were retained."

    stdout_content = stdout_path.read_bytes()
    complete_summary = _worker_summary(stdout_content)
    if complete_summary is None and status is None:
        status = "ERRORED"
        error = (
            f"Worker exited with code {returncode} without a structured pytest summary."
            if returncode is not None
            else "Worker exited without a structured pytest summary."
        )
    if complete_summary is not None:
        summary = complete_summary
        if status is None and summary.get("infrastructure_error") is True:
            status = "ERRORED"
            error = str(
                summary.get("infrastructure_message") or "Unit collection or execution failed."
            )
        elif status is None and returncode == 0 and summary.get("successful") is True:
            status = "PASSED"
            error = None
        elif status is None:
            status = "FAILED"
            error = None
    else:
        assert status is not None
        summary = _partial_summary(
            partial_output_path,
            status=status,
            returncode=returncode,
            error=error,
        )
    return ProcessResult(
        status,
        returncode,
        time.monotonic() - started,
        summary,
        stdout_path,
        stderr_path,
        error,
        partial_output_path
        if complete_summary is None
        and partial_output_path is not None
        and partial_output_path.is_file()
        else None,
    )


def _write_json(path: Path, value: dict[str, Any]) -> None:
    staged = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with staged.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        for attempt in range(5):
            try:
                os.replace(staged, path)
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) not in {5, 32, 33} or attempt == 4:
                    raise
                time.sleep(0.05)
    finally:
        staged.unlink(missing_ok=True)


def _run_directory(run_id: str) -> Path:
    state = ROOT / ".plaineda"
    runs = state / "unit-tests"
    for path in (state, runs):
        if path.exists() and not _ordinary(path):
            raise ValueError(f"Refusing a linked unit-evidence path: {path}")
    runs.mkdir(parents=True, exist_ok=True)
    if not _ordinary(state) or not _ordinary(runs):
        raise ValueError("Refusing a linked unit-evidence path.")
    output = runs / run_id
    output.mkdir(exist_ok=False)
    return output


def _mode_record(mode: str, result: ProcessResult, run_root: Path) -> dict[str, Any]:
    summary = result.summary or {}
    tests = int(summary.get("tests", 0))
    failures = int(summary.get("failures", 0))
    errors = int(summary.get("errors", 0))
    skipped = int(summary.get("skipped", 0))
    logs: dict[str, dict[str, str]] = {
        "stdout": {"path": result.stdout_path.relative_to(run_root).as_posix()},
        "stderr": {"path": result.stderr_path.relative_to(run_root).as_posix()},
    }
    if result.partial_path is not None:
        logs["partial"] = {"path": result.partial_path.relative_to(run_root).as_posix()}
    record = {
        "mode": mode,
        "runner_status": result.status,
        "returncode": result.returncode,
        "seconds": round(result.seconds, 3),
        "counts": {
            "tests": tests,
            "passed": max(0, tests - failures - errors - skipped),
            "failures": failures,
            "errors": errors,
            "skipped": skipped,
        },
        "failure_cases": list(summary.get("failure_cases", [])),
        "error_cases": list(summary.get("error_cases", [])),
        "skipped_cases": list(summary.get("skipped_cases", [])),
        "logs": logs,
        "error": result.error,
    }
    for key in (
        "profile",
        "selection",
        "inventory_node_ids",
        "slow_node_ids",
        "collection_node_ids",
        "assigned_node_ids",
        "completed_node_ids",
    ):
        if key in summary:
            record[key] = summary[key]
    record["subtests"] = {
        key: summary.get("subtests", {}).get(key, 0) for key in ("passed", "failed", "skipped")
    }
    items_value = summary.get("items", [])
    item_rows = (
        cast(list[dict[str, Any]], items_value)
        if isinstance(items_value, list) and all(isinstance(item, dict) for item in items_value)
        else []
    )
    if item_rows:
        record["item_outcomes"] = item_rows
    item_by_node: dict[str, dict[str, Any]] = {
        item["node_id"]: item for item in item_rows if isinstance(item.get("node_id"), str)
    }
    stdout_log_path = logs["stdout"]["path"]
    diagnostics: list[dict[str, Any]] = [
        {
            "node_id": node,
            "outcome": outcome,
            "log": stdout_log_path,
            **{
                key: item_by_node[node][key]
                for key in ("failed_phase", "failed_subtest", "failure_details", "failure_detail")
                if node in item_by_node and key in item_by_node[node]
            },
        }
        for outcome, key in (("failed", "failure_cases"), ("error", "error_cases"))
        for node in record[key]
    ]
    interrupted_node_id = summary.get("interrupted_node_id")
    if isinstance(interrupted_node_id, str):
        record["interrupted_node_ids"] = [interrupted_node_id]
        diagnostics.append(
            {
                "node_id": interrupted_node_id,
                "outcome": "interrupted",
                "log": stdout_log_path,
                "detail": result.error,
            }
        )
    else:
        record["interrupted_node_ids"] = []
    record["item_diagnostics"] = diagnostics
    return record


def _state(records: list[dict[str, Any]]) -> str:
    statuses = [str(record["runner_status"]) for record in records]
    if any(status == "CANCELLED" for status in statuses):
        return "CANCELLED"
    if any(status == "TIMED_OUT" for status in statuses):
        return "TIMED_OUT"
    if any(status == "ERRORED" for status in statuses):
        return "ERRORED"
    if any(status == "FAILED" for status in statuses):
        return "FAILED"
    return "PASSED"


def _collections_match(records: list[dict[str, Any]]) -> bool:
    if [record.get("mode") for record in records] != ["normal", "optimized"]:
        return False
    return all(
        isinstance(records[0].get(key), list) and records[0][key] == records[1].get(key)
        for key in ("inventory_node_ids", "slow_node_ids", "collection_node_ids")
    ) and all(records[0].get(key) == records[1].get(key) for key in ("profile", "selection"))


def _selection(profile: str) -> str:
    if profile not in {"full", "fast"}:
        raise ValueError("Unknown unit selection profile.")
    return "all" if profile == "full" else "not slow"


def _aggregate_mode(
    mode: str, results: list[ProcessResult], output: Path, profile: str = "full"
) -> dict[str, Any]:
    shards: list[dict[str, Any]] = []
    collection = None
    for index, result in enumerate(results):
        validation_error = None
        try:
            identity = _validate_shard(mode, result, index, len(results), profile)
            if identity is not None and collection is not None and identity != collection:
                raise ValueError("Shard collections differ.")
            if identity is not None:
                collection = identity
        except (ValueError, TypeError, KeyError) as exc:
            validation_error = str(exc)
        observed = result if validation_error is None else replace(result, summary=None)
        shard = _mode_record(mode, observed, output)
        shard["shard_index"] = index
        shard["complete"] = validation_error is None and result.status in {"PASSED", "FAILED"}
        if validation_error is not None:
            if shard["runner_status"] not in {"TIMED_OUT", "CANCELLED"}:
                shard["runner_status"] = "ERRORED"
            shard["error"] = "; ".join(
                message for message in (result.error, validation_error) if message
            )
        shards.append(shard)
    if not shards:
        raise ValueError("No unit shards completed.")
    record: dict[str, Any] = {
        "mode": mode,
        "profile": profile,
        "selection": _selection(profile),
        "shards": shards,
        "complete": all(shard["complete"] for shard in shards),
        "seconds": round(max(result.seconds for result in results), 3),
        "runner_status": _state(shards),
        "returncode": next((r.returncode for r in results if r.returncode != 0), 0),
        "counts": {
            key: sum(shard["counts"][key] for shard in shards)
            for key in ("tests", "passed", "failures", "errors", "skipped")
        },
        "subtests": {
            key: sum(shard["subtests"][key] for shard in shards)
            for key in ("passed", "failed", "skipped")
        },
        "process_failures": [
            {
                "mode": mode,
                "shard_index": shard["shard_index"],
                "runner_status": shard["runner_status"],
                "returncode": shard["returncode"],
                "error": shard["error"],
                "logs": shard["logs"],
            }
            for shard in shards
            if not shard["complete"]
        ],
    }
    if collection is not None:
        for key, nodes in zip(
            ("collection_node_ids", "inventory_node_ids", "slow_node_ids"), collection, strict=True
        ):
            record[key] = nodes
    for key in (
        "failure_cases",
        "error_cases",
        "skipped_cases",
        "assigned_node_ids",
        "completed_node_ids",
        "interrupted_node_ids",
    ):
        record[key] = sorted(node for shard in shards for node in shard.get(key, []))
    record["item_diagnostics"] = [row for shard in shards for row in shard["item_diagnostics"]]
    record["logs"] = {}
    for name in ("stdout", "stderr"):
        path = output / f"{mode}.{name}.log"
        with path.open("wb") as stream:
            for result in results:
                with getattr(result, f"{name}_path").open("rb") as source:
                    while block := source.read(1024 * 1024):
                        stream.write(block)
        record["logs"][name] = {"path": path.name}
    partials = [
        result.partial_path.relative_to(output).as_posix()
        for result in results
        if result.partial_path is not None
    ]
    if partials:
        record["partial_outputs"] = partials
    if not record["complete"] and record["returncode"] == 0:
        record["returncode"] = 1
    return record


def _node_ids(value: Any) -> list[str]:
    if not isinstance(value, list):
        raise ValueError("A shard lacks a unique sorted node-ID list.")
    items = cast(list[object], value)
    if any(not isinstance(item, str) for item in items):
        raise ValueError("A shard contains a non-text node ID.")
    nodes = cast(list[str], items)
    if nodes != sorted(set(nodes)):
        raise ValueError("A shard contains duplicate or unsorted node IDs.")
    return nodes


def _validate_shards(mode: str, results: list[ProcessResult], profile: str = "full") -> None:
    if not results:
        raise ValueError("No unit shards completed.")
    collection = None
    for index, result in enumerate(results):
        identity = _validate_shard(mode, result, index, len(results), profile)
        if identity is not None and collection is not None and identity != collection:
            raise ValueError("Shard collections differ.")
        if identity is not None:
            collection = identity


def _validate_shard(
    mode: str, result: ProcessResult, index: int, shard_count: int, profile: str
) -> tuple[list[str], list[str], list[str]] | None:
    summary = result.summary
    if summary is None:
        raise ValueError("A shard has no summary.")
    if summary.get("partial") is True:
        return _validate_partial_shard(summary, result, mode, index, shard_count, profile)
    nodes = _node_ids(summary.get("collection_node_ids"))
    if not nodes:
        raise ValueError("A shard lacks a complete unique collection.")
    inventory = _node_ids(summary.get("inventory_node_ids"))
    slow = _node_ids(summary.get("slow_node_ids"))
    expected = inventory if profile == "full" else [n for n in inventory if n not in set(slow)]
    if (
        summary.get("profile") != profile
        or summary.get("selection") != _selection(profile)
        or not set(slow) <= set(inventory)
        or nodes != expected
    ):
        raise ValueError("Shard profile, inventory or selected collection is inconsistent.")
    assigned = nodes[index::shard_count]
    if (
        summary.get("collection_complete") is not True
        or summary.get("shard_index") != index
        or summary.get("shard_count") != shard_count
        or summary.get("optimized") is not (mode == "optimized")
        or summary.get("assigned_node_ids") != assigned
        or summary.get("completed_node_ids") != assigned
        or type(summary.get("tests")) is not int
        or summary.get("tests") != len(assigned)
    ):
        raise ValueError("Shard identity, collection or completion is inconsistent.")
    subtests = cast(dict[str, Any], summary.get("subtests"))
    if (
        not isinstance(summary.get("subtests"), dict)
        or not set(subtests) <= {"passed", "failed", "skipped"}
        or any(type(value) is not int or value < 0 for value in subtests.values())
    ):
        raise ValueError("Shard subtest counts are invalid.")
    adverse: list[str] = []
    for count, cases in (
        ("failures", "failure_cases"),
        ("errors", "error_cases"),
        ("skipped", "skipped_cases"),
    ):
        values = _node_ids(summary.get(cases))
        if (
            not set(values) <= set(assigned)
            or type(summary.get(count)) is not int
            or summary.get(count) != len(values)
        ):
            raise ValueError("Shard outcome counts are inconsistent.")
        adverse.extend(values)
    if subtests.get("failed", 0) and not (summary["failures"] or summary["errors"]):
        raise ValueError("Failed subtests lack a failed parent outcome.")
    if len(adverse) != len(set(adverse)):
        raise ValueError("Shard outcomes overlap.")
    if result.status == "PASSED" and (
        summary.get("successful") is not True
        or summary.get("infrastructure_error") is not False
        or summary["failures"]
        or summary["errors"]
        or result.returncode != 0
    ):
        raise ValueError("A shard reports an inconsistent success.")
    return nodes, inventory, slow


def _validate_partial_shard(
    summary: dict[str, Any],
    result: ProcessResult,
    mode: str,
    index: int,
    shard_count: int,
    profile: str,
) -> tuple[list[str], list[str], list[str]] | None:
    if result.status not in {"ERRORED", "TIMED_OUT", "CANCELLED"}:
        raise ValueError("A partial shard must have an incomplete process status.")
    if (
        summary.get("profile") != profile
        or summary.get("selection") != _selection(profile)
        or summary.get("optimized") is not (mode == "optimized")
        or summary.get("shard_index") != index
        or summary.get("shard_count") != shard_count
        or summary.get("collection_complete") not in {True, False}
    ):
        raise ValueError("Partial shard identity or selection is inconsistent.")
    inventory = _node_ids(summary.get("inventory_node_ids"))
    slow = _node_ids(summary.get("slow_node_ids"))
    nodes = _node_ids(summary.get("collection_node_ids"))
    assigned_record = _node_ids(summary.get("assigned_node_ids"))
    completed = _node_ids(summary.get("completed_node_ids"))
    items_value = summary.get("items")
    if not isinstance(items_value, list) or any(not isinstance(item, dict) for item in items_value):
        raise ValueError("Partial shard item outcomes are invalid.")
    items = cast(list[dict[str, Any]], items_value)
    if summary.get("collection_complete") is not True:
        if any((inventory, slow, nodes, assigned_record, completed, items)):
            raise ValueError("An interrupted collection cannot report item outcomes.")
        if any(summary.get(key) != 0 for key in ("tests", "failures", "errors", "skipped")):
            raise ValueError("An interrupted collection has nonzero item counts.")
        if summary.get("interrupted_node_id") is not None:
            raise ValueError("An interrupted collection cannot identify a started item.")
        return None
    expected = (
        inventory if profile == "full" else [node for node in inventory if node not in set(slow)]
    )
    if (
        not nodes
        or not set(slow) <= set(inventory)
        or nodes != expected
        or summary.get("assigned_node_ids") != nodes[index::shard_count]
        or assigned_record != nodes[index::shard_count]
        or not set(completed) <= set(assigned_record)
        or type(summary.get("tests")) is not int
        or summary["tests"] != len(completed)
    ):
        raise ValueError("Partial shard collection or completion is inconsistent.")
    item_ids: list[str] = []
    outcome_by_node: dict[str, str] = {}
    for item in items:
        node_id = item.get("node_id")
        outcome = item.get("outcome")
        if (
            not isinstance(node_id, str)
            or outcome not in {"passed", "failed", "error", "skipped"}
            or item.get("failed_phase") is not None
            and not isinstance(item.get("failed_phase"), str)
            or type(item.get("failed_subtest")) is not bool
            or not isinstance(item.get("failure_detail"), str)
            or not isinstance(item.get("failure_details"), list)
        ):
            raise ValueError("Partial shard item diagnostics are invalid.")
        item_ids.append(node_id)
        outcome_by_node[node_id] = outcome
    if item_ids != completed:
        raise ValueError("Partial shard outcomes do not match its completed node IDs.")
    categories = {
        "failed": sorted(node for node, outcome in outcome_by_node.items() if outcome == "failed"),
        "error": sorted(node for node, outcome in outcome_by_node.items() if outcome == "error"),
        "skipped": sorted(
            node for node, outcome in outcome_by_node.items() if outcome == "skipped"
        ),
    }
    adverse: list[str] = []
    for outcome, count_key, cases_key in (
        ("failed", "failures", "failure_cases"),
        ("error", "errors", "error_cases"),
        ("skipped", "skipped", "skipped_cases"),
    ):
        cases = _node_ids(summary.get(cases_key))
        if (
            cases != categories[outcome]
            or type(summary.get(count_key)) is not int
            or summary.get(count_key) != len(cases)
        ):
            raise ValueError("Partial shard outcome counts are inconsistent.")
        adverse.extend(cases)
    subtests = summary.get("subtests")
    if (
        not isinstance(subtests, dict)
        or set(subtests) != {"passed", "failed", "skipped"}
        or any(type(value) is not int or value < 0 for value in subtests.values())
    ):
        raise ValueError("Partial shard subtest counts are invalid.")
    if subtests["failed"] and not (summary["failures"] or summary["errors"]):
        raise ValueError("Failed partial subtests lack a failed parent outcome.")
    if len(adverse) != len(set(adverse)):
        raise ValueError("Partial shard outcomes overlap.")
    interrupted = summary.get("interrupted_node_id")
    if interrupted is not None and (
        not isinstance(interrupted, str)
        or interrupted not in assigned_record
        or interrupted in completed
    ):
        raise ValueError("Partial shard interruption does not identify an unfinished item.")
    return nodes, inventory, slow


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--profile",
        choices=("full", "fast"),
        default="full",
        help="Full unit inventory (default) or fast feedback excluding slow stress tests",
    )
    parser.add_argument("--mode", choices=("normal", "optimized", "both"), default="both")
    parser.add_argument("--timeout", type=int, default=300, help="Process exit deadline per worker")
    parser.add_argument(
        "--jobs",
        type=int,
        default=min(4, os.cpu_count() or 1),
        help="Total worker process budget across modes (1-16; default at most 4)",
    )
    parser.add_argument("--shard-index", type=int, default=0, help=argparse.SUPPRESS)
    parser.add_argument("--shard-count", type=int, default=1, help=argparse.SUPPRESS)
    parser.add_argument("--partial-output", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        return worker(args.shard_index, args.shard_count, args.profile, args.partial_output)
    if not 1 <= args.jobs <= 16:
        parser.error("--jobs must be between 1 and 16")
    if args.mode == "both" and args.jobs < 2:
        parser.error("--mode both requires at least two jobs for concurrent Python modes")
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    started_at = datetime.now(UTC).isoformat()
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]
    output = _run_directory(run_id)
    environment = os.environ.copy()
    environment.pop("PYTHONOPTIMIZE", None)
    environment.pop("PYTEST_ADDOPTS", None)
    environment.pop("PYTEST_PLUGINS", None)
    environment["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    manifest: dict[str, Any] = {
        "schema": "plaineda/unit-test-run/1",
        "run_id": run_id,
        "suite": "tests/unit",
        "profile": "python-unit" if args.profile == "full" else "python-unit-fast",
        "selection": _selection(args.profile),
        "full_inventory": args.profile == "full",
        "runner_status": "RUNNING",
        "started_at": started_at,
        "evidence_root": output.relative_to(ROOT).as_posix(),
        "timeout_seconds_per_worker": args.timeout,
        "modes": [],
    }
    result_path = output / "result.json"
    _write_json(result_path, manifest)
    selected_modes = ("normal", "optimized") if args.mode == "both" else (args.mode,)
    print(f"Unit run {run_id}: {args.mode}; logs retained in {output}", flush=True)
    shard_count = max(1, args.jobs // len(selected_modes))
    manifest["worker_budget"] = args.jobs
    manifest["shards_per_mode"] = shard_count
    execution_started = time.monotonic()
    tasks = [(mode, index) for index in range(shard_count) for mode in selected_modes]
    cancellation = Event()
    with ThreadPoolExecutor(max_workers=args.jobs) as executor:
        futures: dict[tuple[str, int], Future[ProcessResult]] = {}
        for mode, index in tasks:
            command = [
                sys.executable,
                "-u",
                *(["-O"] if mode == "optimized" else []),
                str(Path(__file__).resolve()),
                "--worker",
                "--profile",
                args.profile,
                "--shard-index",
                str(index),
                "--shard-count",
                str(shard_count),
                "--partial-output",
                str(output / f"{mode}.{index}.partial.jsonl"),
            ]
            futures[mode, index] = executor.submit(
                run_process,
                command,
                timeout=args.timeout,
                stdout_path=output / f"{mode}.{index}.stdout.log",
                stderr_path=output / f"{mode}.{index}.stderr.log",
                environment=environment,
                cancellation=cancellation,
                partial_output_path=output / f"{mode}.{index}.partial.jsonl",
            )
        try:
            for mode in selected_modes:
                results = [futures[mode, index].result() for index in range(shard_count)]
                manifest["modes"].append(_aggregate_mode(mode, results, output, args.profile))
                _write_json(result_path, manifest)
        except KeyboardInterrupt:
            cancellation.set()
            for mode in selected_modes:
                if any(record["mode"] == mode for record in manifest["modes"]):
                    continue
                results = [futures[mode, index].result() for index in range(shard_count)]
                manifest["modes"].append(_aggregate_mode(mode, results, output, args.profile))

    manifest["completed_at"] = datetime.now(UTC).isoformat()
    manifest["seconds"] = round(time.monotonic() - execution_started, 3)
    manifest["requested_modes"] = list(selected_modes)
    completed_modes = {str(record["mode"]) for record in manifest["modes"]}
    manifest["not_run_modes"] = [mode for mode in selected_modes if mode not in completed_modes]
    manifest["counts"] = {
        name: sum(int(record["counts"][name]) for record in manifest["modes"])
        for name in ("tests", "passed", "failures", "errors", "skipped")
    }
    manifest["runner_status"] = _state(manifest["modes"])
    if (
        selected_modes == ("normal", "optimized")
        and all("collection_node_ids" in record for record in manifest["modes"])
        and not _collections_match(manifest["modes"])
    ):
        manifest["runner_status"] = "ERRORED"
        manifest["validation_error"] = "Normal and optimized pytest collections differ."
    _write_json(result_path, manifest)
    print(json.dumps(manifest, separators=(",", ":"), sort_keys=True), flush=True)
    if manifest["runner_status"] == "PASSED":
        return 0
    return 130 if manifest["runner_status"] == "CANCELLED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
