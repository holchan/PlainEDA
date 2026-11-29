"""Run non-native unit tests and retain a fingerprinted, compact result."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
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

from requirement_witnesses import SCHEMA, definitions, observations, validate_inventory
from requirement_witnesses import digest as witness_digest

ROOT = Path(__file__).resolve().parents[1]
EXCLUDED_DIRECTORIES = frozenset(
    {"__pycache__", ".pytest_cache", ".ruff_cache", ".venv", "node_modules"}
)


@dataclass(frozen=True)
class ProcessResult:
    status: str
    returncode: int | None
    seconds: float
    summary: dict[str, Any] | None
    stdout_path: Path
    stderr_path: Path
    stdout_sha256: str
    stderr_sha256: str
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


def _source_files(paths: tuple[Path, ...]) -> list[Path]:
    files: set[Path] = set()
    for root in paths:
        if root.is_file():
            if _ordinary(root):
                files.add(root)
            continue
        if not root.is_dir() or not _ordinary(root):
            continue
        for directory, names, filenames in os.walk(root, followlinks=False):
            parent = Path(directory)
            names[:] = [
                name
                for name in names
                if name not in EXCLUDED_DIRECTORIES and _ordinary(parent / name)
            ]
            for name in filenames:
                candidate = parent / name
                if candidate.suffix in {".pyc", ".pyo"} or not _ordinary(candidate):
                    continue
                files.add(candidate)
    return sorted(files)


def fingerprint(paths: tuple[Path, ...], *, root: Path | None = None) -> str:
    """Hash selected source trees by relative path and complete file contents."""
    root = root or ROOT
    digest = hashlib.sha256(b"plaineda/fingerprint-tree/1\0")
    for path in _source_files(paths):
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        digest.update(b"\0")
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        digest.update(b"\0")
    return digest.hexdigest()


def revision_fingerprints(
    spec_fingerprint: str | None, profile: str = "full"
) -> dict[str, str | None]:
    fingerprints: dict[str, str | None] = {
        "source": fingerprint((ROOT / "src",)),
        "tests": fingerprint(
            (
                ROOT / "tests/unit",
                ROOT / "tests/fixtures",
                ROOT / "tests/__init__.py",
                ROOT / "tests/support.py",
            )
        ),
        "harness": fingerprint(
            (
                ROOT / "tools/run_unit_tests.py",
                ROOT / "tools/unit_test_worker.py",
                ROOT / "tools/requirement_witnesses.py",
                ROOT / "tests/contracts/requirements.toml",
                ROOT / "conftest.py",
                ROOT / "pyproject.toml",
                ROOT / "pytest.ini",
                ROOT / "setup.cfg",
                ROOT / "tox.ini",
                ROOT / "tools/requirements-dev.txt",
                ROOT / "tests/conftest.py",
            )
        ),
        "spec": spec_fingerprint,
        "selection": hashlib.sha256(
            json.dumps(
                {
                    "profile": profile,
                    "selection": _selection(profile),
                    "witness_schema": SCHEMA,
                    "bindings": definitions(ROOT),
                },
                sort_keys=True,
            ).encode()
        ).hexdigest(),
    }
    identity = json.dumps(fingerprints, sort_keys=True, separators=(",", ":"))
    fingerprints["revision"] = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return fingerprints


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


def _file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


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
    stdout_hash = hashlib.sha256(stdout_content).hexdigest()
    stderr_hash = _file_sha256(stderr_path)
    summary = _worker_summary(stdout_content)
    if status is not None:
        return ProcessResult(
            status,
            returncode,
            time.monotonic() - started,
            summary,
            stdout_path,
            stderr_path,
            stdout_hash,
            stderr_hash,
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
        stdout_hash,
        stderr_hash,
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
                "sha256": result.stdout_sha256,
            },
            "stderr": {
                "path": result.stderr_path.relative_to(run_root).as_posix(),
                "sha256": result.stderr_sha256,
            },
        },
        "error": result.error,
    }
    for key in ("collection_sha256", "inventory_sha256", "slow_sha256", "profile", "selection"):
        if isinstance(summary.get(key), str):
            record[key] = summary[key]
    for key in (
        "witness_schema",
        "requirement_inventory",
        "requirement_inventory_sha256",
        "requirement_outcomes",
        "requirement_observations",
        "assigned_node_ids",
        "completed_node_ids",
    ):
        if key in summary:
            record[key] = summary[key]
    return record


def _git_head() -> str | None:
    try:
        completed = subprocess.run(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
            capture_output=True,
            check=False,
            timeout=5,
            text=True,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    value = completed.stdout.strip()
    return value if completed.returncode == 0 and re.fullmatch(r"[0-9a-f]{40,64}", value) else None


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
        isinstance(records[0].get(key), str)
        and re.fullmatch(r"[0-9a-f]{64}", records[0][key]) is not None
        and records[0][key] == records[1].get(key)
        for key in ("collection_sha256", "inventory_sha256", "slow_sha256")
    ) and all(
        records[0].get(key) == records[1].get(key)
        for key in ("profile", "selection", "witness_schema", "requirement_inventory_sha256")
    )


def _selection(profile: str) -> str:
    if profile not in {"full", "fast"}:
        raise ValueError("Unknown unit selection profile.")
    return "all" if profile == "full" else "not slow"


def _aggregate_mode(
    mode: str, results: list[ProcessResult], output: Path, profile: str = "full"
) -> dict[str, Any]:
    validation_error = None
    try:
        _validate_shards(mode, results, profile)
    except (ValueError, TypeError, KeyError) as exc:
        validation_error = str(exc)
    shards: list[dict[str, Any]] = []
    for result in results:
        try:
            shards.append(_mode_record(mode, result, output))
        except (ValueError, TypeError):
            shards.append(_mode_record(mode, replace(result, summary=None), output))
    record = dict(shards[0])
    record["logs"] = dict(record["logs"])
    record["shards"] = shards
    record["seconds"] = round(max(result.seconds for result in results), 3)
    record["runner_status"] = _state(shards)
    record["returncode"] = next(
        (result.returncode for result in results if result.returncode != 0), 0
    )
    record["counts"] = {
        key: sum(shard["counts"][key] for shard in shards)
        for key in ("tests", "passed", "failures", "errors", "skipped")
    }
    for key in ("failure_cases", "error_cases", "skipped_cases"):
        record[key] = sorted(case for shard in shards for case in shard[key])
    record["subtests"] = {
        key: sum((result.summary or {}).get("subtests", {}).get(key, 0) for result in results)
        if validation_error is None
        else 0
        for key in ("passed", "failed", "skipped")
    }
    record["requirement_observations"] = (
        sorted(
            (row for shard in shards for row in shard.get("requirement_observations", [])),
            key=lambda row: (row["requirement"], row["case"]),
        )
        if validation_error is None
        else []
    )
    for key in ("assigned_node_ids", "completed_node_ids"):
        record[key] = sorted(node for shard in shards for node in shard.get(key, []))
    record["requirement_outcomes"] = (
        [row for shard in shards for row in shard.get("requirement_outcomes", [])]
        if validation_error is None
        else []
    )
    for name in ("stdout", "stderr"):
        path = output / f"{mode}.{name}.log"
        with path.open("wb") as stream:
            for result in results:
                with getattr(result, f"{name}_path").open("rb") as source:
                    while block := source.read(1024 * 1024):
                        stream.write(block)
        record["logs"][name] = {"path": path.name, "sha256": _file_sha256(path)}
    if validation_error is not None:
        if record["runner_status"] not in {"TIMED_OUT", "CANCELLED"}:
            record["runner_status"] = "ERRORED"
        record["error"] = validation_error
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
    binding_inventory = None
    collection: tuple[list[str], list[str], list[str]] | None = None
    for index, result in enumerate(results):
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
            or any(
                summary.get(key)
                != hashlib.sha256("".join(n + "\n" for n in values).encode()).hexdigest()
                for key, values in (("inventory_sha256", inventory), ("slow_sha256", slow))
            )
        ):
            raise ValueError("Shard profile, inventory or selected collection is inconsistent.")
        identity = (nodes, inventory, slow)
        if collection is not None and identity != collection:
            raise ValueError("Shard collections differ.")
        collection = identity
        digest = hashlib.sha256("".join(node + "\n" for node in nodes).encode()).hexdigest()
        assigned = nodes[index :: len(results)]
        if (
            summary.get("collection_sha256") != digest
            or summary.get("collection_complete") is not True
            or summary.get("shard_index") != index
            or summary.get("shard_count") != len(results)
            or summary.get("optimized") is not (mode == "optimized")
            or summary.get("assigned_node_ids") != assigned
            or summary.get("completed_node_ids") != assigned
            or type(summary.get("tests")) is not int
            or summary.get("tests") != len(assigned)
        ):
            raise ValueError("Shard identity, collection or completion is inconsistent.")
        if summary.get("witness_schema") != SCHEMA:
            raise ValueError("Missing current requirement witness scheme.")
        bindings = validate_inventory(
            summary.get("requirement_inventory"), definitions(ROOT), inventory
        )
        if summary.get("requirement_inventory_sha256") != witness_digest(bindings):
            raise ValueError("Requirement inventory digest differs.")
        if binding_inventory is not None and bindings != binding_inventory:
            raise ValueError("Shard requirement binding inventories differ.")
        binding_inventory = bindings
        observed = observations(bindings, assigned, summary.get("requirement_outcomes"))
        if summary.get("requirement_observations") != observed:
            raise ValueError("Requirement observations disagree with assigned phase evidence.")
        for row in observed:
            if row["observation"] == "passed" and (
                row["node_id"] not in summary["completed_node_ids"]
                or any(
                    row["node_id"] in summary.get(key, [])
                    for key in ("failure_cases", "error_cases", "skipped_cases")
                )
                or summary.get("infrastructure_error") is not False
            ):
                raise ValueError("Requirement passed observation conflicts with item outcome.")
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--profile",
        choices=("full", "fast"),
        default="full",
        help="Full unit inventory (default) or fast feedback excluding slow stress tests",
    )
    parser.add_argument("--mode", choices=("normal", "optimized", "both"), default="both")
    parser.add_argument("--timeout", type=int, default=300, help="Process exit deadline per mode")
    parser.add_argument(
        "--spec-fingerprint",
        default=os.environ.get("PLAINEDA_SPEC_FINGERPRINT"),
        help="SHA-256 of the audited product/operations specification package",
    )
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
    if args.spec_fingerprint is not None and not re.fullmatch(
        r"[0-9a-f]{64}", args.spec_fingerprint
    ):
        parser.error("--spec-fingerprint must be 64 lowercase hexadecimal characters")

    started_at = datetime.now(UTC).isoformat()
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]
    output = _run_directory(run_id)
    environment = os.environ.copy()
    environment.pop("PYTHONOPTIMIZE", None)
    environment.pop("PYTEST_ADDOPTS", None)
    environment.pop("PYTEST_PLUGINS", None)
    environment["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    before = revision_fingerprints(args.spec_fingerprint, args.profile)
    manifest: dict[str, Any] = {
        "schema": "plaineda/unit-test-run/1",
        "witness_schema": SCHEMA,
        "run_id": run_id,
        "suite": "tests/unit",
        "profile": "python-unit" if args.profile == "full" else "python-unit-fast",
        "selection": _selection(args.profile),
        "full_inventory": args.profile == "full",
        "runner_status": "RUNNING",
        "started_at": started_at,
        "git_head": _git_head(),
        "fingerprints": before,
        "revision_id": before["revision"],
        "evidence_root": output.relative_to(ROOT).as_posix(),
        "environment": {
            "python_implementation": sys.implementation.name,
            "python_version": platform.python_version(),
            "platform": platform.platform(),
            "machine": platform.machine(),
        },
        "timeout_seconds_per_mode": args.timeout,
        "modes": [],
        "acceptance_status": "UNCHANGED",
    }
    environment_identity = json.dumps(
        manifest["environment"], sort_keys=True, separators=(",", ":")
    )
    manifest["environment_fingerprint"] = hashlib.sha256(
        environment_identity.encode("utf-8")
    ).hexdigest()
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

    after = revision_fingerprints(args.spec_fingerprint, args.profile)
    manifest["completed_at"] = datetime.now(UTC).isoformat()
    manifest["seconds"] = round(time.monotonic() - execution_started, 3)
    manifest["requested_modes"] = list(selected_modes)
    completed_modes = {str(record["mode"]) for record in manifest["modes"]}
    manifest["not_run_modes"] = [mode for mode in selected_modes if mode not in completed_modes]
    manifest["counts"] = {
        name: sum(int(record["counts"][name]) for record in manifest["modes"])
        for name in ("tests", "passed", "failures", "errors", "skipped")
    }
    manifest["revision_stable"] = before == after
    if before != after:
        manifest["runner_status"] = "INVALIDATED"
        manifest["revision_after_run"] = after
    else:
        manifest["runner_status"] = _state(manifest["modes"])
        if (
            selected_modes == ("normal", "optimized")
            and len(manifest["modes"]) == 2
            and manifest["runner_status"] == "PASSED"
            and not _collections_match(manifest["modes"])
        ):
            manifest["runner_status"] = "ERRORED"
            manifest["validation_error"] = (
                "Normal and optimized pytest collections differ or lack a digest."
            )
    _write_json(result_path, manifest)
    print(json.dumps(manifest, separators=(",", ":"), sort_keys=True), flush=True)
    if manifest["runner_status"] == "PASSED":
        return 0
    return 130 if manifest["runner_status"] == "CANCELLED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
