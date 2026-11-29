"""Run unit tests in isolated Python modes and retain observed outcomes and logs."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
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


def worker(shard_index: int = 0, shard_count: int = 1, profile: str = "full") -> int:
    """Execute the selected pytest unit collection in one Python mode."""
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(ROOT / "src"))
    from unit_test_worker import run_unit_tests

    summary, exit_code = run_unit_tests(ROOT, shard_index, shard_count, profile)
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


def run_process(
    command: list[str],
    *,
    timeout: float,
    stdout_path: Path,
    stderr_path: Path,
    environment: dict[str, str],
    cancellation: Event | None = None,
) -> ProcessResult:
    """Run one owned unit worker and stream complete output directly to retained logs."""
    started = time.monotonic()
    status: str | None = None
    returncode: int | None = None
    error: str | None = None
    with stdout_path.open("xb") as stdout, stderr_path.open("xb") as stderr:
        try:
            process = subprocess.Popen(
                command,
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
                    returncode = process.wait(timeout=timeout)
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
    summary = _worker_summary(stdout_content)
    if status is not None:
        return ProcessResult(
            status,
            returncode,
            time.monotonic() - started,
            summary,
            stdout_path,
            stderr_path,
            error,
        )
    if summary is None:
        status = "ERRORED"
        error = "Worker exited without a structured pytest summary."
    elif summary.get("infrastructure_error") is True:
        status = "ERRORED"
        error = str(summary.get("infrastructure_message") or "Unit collection or execution failed.")
    elif returncode == 0 and summary.get("successful") is True:
        status = "PASSED"
        error = None
    else:
        status = "FAILED"
        error = None
    return ProcessResult(
        status,
        returncode,
        time.monotonic() - started,
        summary,
        stdout_path,
        stderr_path,
        error,
    )


def _write_json(path: Path, value: dict[str, Any]) -> None:
    staged = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with staged.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(staged, path)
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
        "logs": {
            "stdout": {
                "path": result.stdout_path.relative_to(run_root).as_posix(),
            },
            "stderr": {
                "path": result.stderr_path.relative_to(run_root).as_posix(),
            },
        },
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
    record["item_diagnostics"] = [
        {"node_id": node, "outcome": outcome, "log": record["logs"]["stdout"]["path"]}
        for outcome, key in (("failed", "failure_cases"), ("error", "error_cases"))
        for node in record[key]
    ]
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
            if collection is not None and identity != collection:
                raise ValueError("Shard collections differ.")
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
        if collection is not None and identity != collection:
            raise ValueError("Shard collections differ.")
        collection = identity


def _validate_shard(
    mode: str, result: ProcessResult, index: int, shard_count: int, profile: str
) -> tuple[list[str], list[str], list[str]]:
    summary = result.summary
    if summary is None:
        raise ValueError("A shard has no summary.")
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
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        return worker(args.shard_index, args.shard_count, args.profile)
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
            ]
            futures[mode, index] = executor.submit(
                run_process,
                command,
                timeout=args.timeout,
                stdout_path=output / f"{mode}.{index}.stdout.log",
                stderr_path=output / f"{mode}.{index}.stderr.log",
                environment=environment,
                cancellation=cancellation,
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
