"""Freeze and resume a private Capture corpus through canonical source-only rebuilds."""

from __future__ import annotations

import argparse
import concurrent.futures as futures
import json
import shutil
import sys
import time
import traceback
from collections import Counter
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import corpus_state as state  # noqa: E402

from plaineda.core.diagnostics import PlainEDAError  # noqa: E402
from plaineda.core.document import canonical_json  # noqa: E402
from plaineda.core.transactions import atomic_json  # noqa: E402
from plaineda.native.capture.port import NativeCapture  # noqa: E402
from plaineda.native.capture.runtime import Runtime  # noqa: E402
from plaineda.native.capture.semantics import schematic_state  # noqa: E402
from plaineda.schematic import engine as schematic  # noqa: E402
from plaineda.schematic.model import PAGE_SCHEMA  # noqa: E402
from plaineda.schematic.model import SCHEMA as SCHEMATIC_SCHEMA  # noqa: E402
from plaineda.symbol import engine as symbol  # noqa: E402
from plaineda.symbol.model import SCHEMA as SYMBOL_SCHEMA  # noqa: E402
from plaineda.symbol.model import UNIT_SCHEMA  # noqa: E402

CONTRACT = "plaineda/capture-corpus-two-generations/1"
STAGE = "canonical-native-two-generations"
SELECTION = "plaineda/capture-corpus-selection/1"
MANIFEST = "plaineda/capture-corpus-manifest/1"
TOOLS = ("capture_corpus.py", "corpus_state.py")
SCHEMAS = (SYMBOL_SCHEMA, UNIT_SCHEMA, symbol.COLLECTION_SCHEMA, PAGE_SCHEMA, SCHEMATIC_SCHEMA)


def ordinary(path: Path) -> None:
    state.ordinary(path)


def fixture(path: Path) -> dict:
    ordinary(path)
    if path.exists() and not path.is_file():
        raise ValueError(f"Select a native file: {path}")
    if not path.is_file():
        return {"available": False, "sha256": None, "bytes": None}
    before = path.stat()
    sha = state.sha256(path)
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError(f"Input changed while fingerprinting: {path}")
    return {"available": True, "sha256": sha, "bytes": after.st_size}


def runtime_fingerprint(runtime: Runtime) -> dict:
    runtime.validate()
    capdb = runtime.root / "tools/capture/tclscripts/capDB"
    resources = state.files(capdb) if capdb.is_dir() else {}
    return {
        "root": str(runtime.root),
        "timeout": runtime.timeout,
        "executable": state.sha256(runtime.executable),
        "library": state.sha256(runtime.library),
        "capdb": resources,
        "required_commands": [
            "XMATIC_DSN2XML",
            "XMATIC_XML2DSN",
            "XMATIC_OLB2XML",
            "XMATIC_XML2OLB",
            "DboTclHelper_sCreateSession",
        ],
    }


def prepare(selection: Path, destination: Path, runtime: Runtime) -> dict:
    ordinary(selection)
    ordinary(destination)
    if destination.exists():
        raise ValueError("The frozen manifest must be new")
    source = json.loads(selection.read_text(encoding="utf-8"))
    if not isinstance(source, dict) or source.get("schema") != SELECTION:
        raise ValueError("Expected a Capture corpus selection")
    rows = source.get("cases")
    if not isinstance(rows, list) or not rows:
        raise ValueError("Select at least one explicit native input")
    cases, seen = [], set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"file", "category", "required"}:
            raise ValueError("Each selection needs file, category and required")
        if (
            not isinstance(row["file"], str)
            or not isinstance(row["category"], str)
            or not row["category"]
            or type(row["required"]) is not bool
        ):
            raise ValueError("Invalid corpus selection fields")
        path = Path(row["file"])
        if not path.is_absolute() or path.suffix.lower() not in {".olb", ".dsn"}:
            raise ValueError("Select absolute OLB and DSN files")
        ordinary(path)
        path = path.resolve()
        identity = str(path).casefold()
        if identity in seen:
            raise ValueError(f"Duplicate corpus input: {path}")
        seen.add(identity)
        cases.append(
            {
                **row,
                "file": str(path),
                "id": state.fingerprint(identity)[:16],
                "kind": path.suffix.lower()[1:],
                **fixture(path),
            }
        )
    binding = {
        "schema": MANIFEST,
        "contract": CONTRACT,
        "schemas": list(SCHEMAS),
        "repository": str(ROOT),
        "code": state.source_fingerprint(ROOT, TOOLS),
        "runtime": runtime_fingerprint(runtime),
        "selection_sha256": state.sha256(selection),
        "cases": sorted(cases, key=lambda row: row["file"].casefold()),
    }
    manifest = {"binding": binding, "sha256": state.fingerprint(binding)}
    atomic_json(destination, manifest)
    return manifest


def verify_manifest(manifest: dict) -> tuple[dict, Runtime]:
    binding = manifest.get("binding")
    if not isinstance(binding, dict) or state.fingerprint(binding) != manifest.get("sha256"):
        raise ValueError("The frozen manifest digest is invalid")
    if (
        binding.get("schema") != MANIFEST
        or binding.get("contract") != CONTRACT
        or binding.get("schemas") != list(SCHEMAS)
        or binding.get("repository") != str(ROOT)
        or binding.get("code") != state.source_fingerprint(ROOT, TOOLS)
    ):
        raise ValueError("Frozen source/schema/contract fingerprint changed")
    runtime = Runtime.discover(Path(binding["runtime"]["root"]), binding["runtime"]["timeout"])
    if runtime_fingerprint(runtime) != binding["runtime"]:
        raise ValueError("Frozen native runtime fingerprint changed")
    for row in binding["cases"]:
        if fixture(Path(row["file"])) != {k: row[k] for k in ("available", "sha256", "bytes")}:
            raise ValueError(f"Frozen input availability or digest changed: {row['file']}")
    return binding, runtime


def relocated(source: Path, destination: Path, loader) -> tuple[Path, object]:
    relative = source.relative_to(source.parent)
    source.parent.rename(destination)
    source = destination / relative
    resolved = loader(source)
    if any(not item.path.is_relative_to(destination) for item in resolved.snapshot.inputs):
        raise ValueError("Extracted sources refer outside their relocated source tree")
    if any(item.path.suffix.lower() in {".dsn", ".olb"} for item in resolved.snapshot.inputs):
        raise ValueError("A native input leaked into the canonical source graph")
    return source, resolved


def two_generations(row: dict, directory: Path, runtime: Runtime) -> dict:
    capture = NativeCapture(runtime)
    engine = symbol if row["kind"] == "olb" else schematic
    loader = symbol.load_collection if row["kind"] == "olb" else schematic.load
    semantics = symbol.semantic_state if row["kind"] == "olb" else schematic_state
    native = directory / ("input0." + row["kind"])
    source = engine.extract(native, directory / "p0", directory / "s0", capture)
    source, resolved = relocated(source, directory / "r0", loader)
    native.rename(directory / ("unavailable0." + row["kind"]))
    expected = semantics(resolved.value)
    states = []
    for generation in (0, 1, 2):
        if generation:
            native = directory / f"native{generation}.{row['kind']}"
            engine.build(source, native, directory / f"b{generation}", capture)
            source = engine.extract(
                native, directory / f"p{generation}", directory / f"s{generation}", capture
            )
            source, resolved = relocated(source, directory / f"r{generation}", loader)
            native.rename(directory / f"unavailable{generation}.{row['kind']}")
        actual = semantics(resolved.value)
        if actual != expected:
            raise PlainEDAError("CORPUS_SEMANTIC_MISMATCH", "A generation changed typed state.")
        path = directory / f"semantic{generation}.json"
        path.write_text(canonical_json(actual), encoding="utf-8", newline="\n")
        states.append(state.sha256(path))
    return {
        "contract": CONTRACT,
        "generations": 2,
        "states": states,
        "relocated_sources": True,
        "native_source_references": False,
        "independent_scoped_topology": row["kind"] == "dsn",
        "independent_flat_partition": row["kind"] == "dsn",
        "native_symbol_reopen": row["kind"] == "olb",
    }


def validate_proof(record: dict, case: Path, kind: str) -> None:
    if record["status"] != "passed":
        if not isinstance(record.get("code"), str) or not record["code"]:
            raise ValueError("A nonpassing case needs a diagnostic")
        return
    expected = {
        "contract": CONTRACT,
        "generations": 2,
        "relocated_sources": True,
        "native_source_references": False,
        "independent_scoped_topology": kind == "dsn",
        "independent_flat_partition": kind == "dsn",
        "native_symbol_reopen": kind == "olb",
    }
    proof = record.get("proof", {})
    if not isinstance(proof, dict) or any(
        type(proof.get(key)) is not type(value) or proof.get(key) != value
        for key, value in expected.items()
    ):
        raise ValueError("Passing Capture evidence lacks the complete native contract")
    directory = case / "attempts" / record["attempt"]
    states = [state.sha256(directory / f"semantic{n}.json") for n in (0, 1, 2)]
    if proof.get("states") != states or len(set(states)) != 1:
        raise ValueError("Passing Capture generation states differ")
    if not all((directory / f"unavailable{n}.{kind}").is_file() for n in (0, 1, 2)):
        raise ValueError("Passing Capture evidence lacks relocated native generations")
    for operation in ("s0", "b1", "s1", "b2", "s2"):
        journals = list((directory / operation / "transactions").glob("*/journal.json"))
        if len(journals) != 1:
            raise ValueError("Passing Capture evidence lacks an engine publication")
        journal = journals[0]
        if json.loads(journal.read_text(encoding="utf-8")).get("phase") != "committed":
            raise ValueError("Passing Capture evidence contains an incomplete publication")
        operation_root = journal.parent / (
            "materialize" if operation.startswith("b") else "observe"
        )
        observation = operation_root / (
            "observer" if operation.startswith("b") else "observation"
        )
        channels = (observation / "runtime",)
        if kind == "dsn":
            channels += (observation / "topology", operation_root / "flat")
        for channel in channels:
            log = channel / "native.log"
            if not log.is_file() or "PLAINEDA_COMPLETE" not in log.read_text(encoding="utf-8"):
                raise ValueError(
                    "Passing Capture evidence lacks a completed independent observation"
                )


def process(
    row: dict, binding: dict, output: Path, runtime: Runtime, workers: int, retry_refused=False
) -> dict:
    case = output / "cases" / row["id"]
    key = state.case_key(binding, row["file"], row["sha256"])
    previous = state.cached(case, row["file"], row["sha256"], key, STAGE)
    if previous is not None:
        validate_proof(previous, case, row["kind"])
        if previous["status"] == "passed" or previous["status"] == "refused" and not retry_refused:
            return previous
    attempt = uuid4().hex
    directory = case / "attempts" / attempt
    ordinary(directory)
    directory.mkdir(parents=True)
    copied = directory / ("input0." + row["kind"])
    original = Path(row["file"])
    start = time.monotonic()
    record = {
        "file": row["file"],
        "sha256": row["sha256"],
        "cache_key": key,
        "stage": STAGE,
        "worker_count": workers,
        "copied_source": copied.name,
    }
    try:
        if state.sha256(original) != row["sha256"]:
            raise ValueError("Original changed before the case")
        shutil.copyfile(original, copied)
        if state.sha256(copied) != row["sha256"]:
            raise ValueError("Isolated input copy differs from the original")
        proof = two_generations(row, directory, runtime)
        record.update(status="passed", proof=proof)
        validate_proof({**record, "attempt": attempt}, case, row["kind"])
    except PlainEDAError as exc:
        code = exc.diagnostic.code
        if code == "CANCELLED":
            raise KeyboardInterrupt from exc
        record.update(
            status="refused" if code.startswith("CAPTURE_") and "UNSUPPORTED" in code else "error",
            code=code,
            diagnostic=str(exc),
        )
    except Exception as exc:
        record.update(status="error", code="CORPUS_RUNNER_FAILURE", diagnostic=str(exc))
        (directory / "traceback.txt").write_text(traceback.format_exc(), encoding="utf-8")
    retained = directory / ("unavailable0." + row["kind"])
    if copied.is_file():
        copied.rename(retained)
    copied = retained
    record["copied_source"] = copied.name
    record.update(
        elapsed_seconds=round(time.monotonic() - start, 3),
        original_unchanged=original.is_file() and state.sha256(original) == row["sha256"],
        copy_unchanged=copied.is_file() and state.sha256(copied) == row["sha256"],
    )
    if not record["original_unchanged"] or not record["copy_unchanged"]:
        record.update(status="error", code="CORPUS_INPUT_CHANGED", diagnostic="Input changed.")
    record = state.commit(case, attempt, record)
    validate_proof(record, case, row["kind"])
    return record


def records(binding: dict, output: Path) -> list[dict]:
    result = []
    for row in binding["cases"]:
        base = {key: row[key] for key in ("id", "file", "kind", "category", "required")}
        if not row["available"]:
            result.append(
                {
                    **base,
                    "status": "unavailable",
                    "code": "CORPUS_SOURCE_UNAVAILABLE",
                    "diagnostic": (
                        "No file existed at this frozen locator; no replacement was used."
                    ),
                }
            )
            continue
        case = output / "cases" / row["id"]
        previous = state.cached(
            case,
            row["file"],
            row["sha256"],
            state.case_key(binding, row["file"], row["sha256"]),
            STAGE,
        )
        # Error records are retained diagnostics, while cached() deliberately refuses their reuse.
        if previous is None and (case / "result.json").is_file():
            failed = json.loads((case / "result.json").read_text(encoding="utf-8"))
            if failed.get("status") == "error":
                previous = failed
        if previous is not None:
            validate_proof(previous, case, row["kind"])
        result.append({**base, **(previous or {"status": "not_run"})})
    return result


def smoke_required(existing: list[dict], olb_workers: int, dsn_workers: int) -> None:
    for kind, workers in (("olb", olb_workers), ("dsn", dsn_workers)):
        if workers > 1 and not any(
            row["kind"] == kind
            and row["status"] == "passed"
            and row.get("worker_count") == 1
            and type(row.get("worker_count")) is int
            for row in existing
        ):
            raise ValueError(
                f"Complete a current-bound serial {kind.upper()} smoke before concurrency"
            )


def report(binding: dict, output: Path, rows: list[dict]) -> dict:
    summary = {
        "contract": CONTRACT,
        "binding_sha256": state.fingerprint(binding),
        "cases": len(rows),
        "statuses": dict(Counter(row["status"] for row in rows)),
        "by_kind": {
            kind: dict(Counter(row["status"] for row in rows if row["kind"] == kind))
            for kind in ("olb", "dsn")
        },
        "required_unavailable": sum(
            row["required"] and row["status"] == "unavailable" for row in rows
        ),
        "all_available_passed": all(row["status"] in {"passed", "unavailable"} for row in rows)
        and any(row["status"] == "passed" for row in rows),
        "full_corpus_passed": all(
            row["status"] == "passed" or not row["required"] and row["status"] == "unavailable"
            for row in rows
        )
        and any(row["status"] == "passed" for row in rows),
    }
    atomic_json(output / "cases.json", rows)
    atomic_json(output / "summary.json", summary)
    return summary


def run(
    manifest: dict,
    output: Path,
    *,
    resume=False,
    only=(),
    olb_workers=1,
    dsn_workers=1,
    retry_refused=False,
):
    ordinary(output)
    if not 1 <= olb_workers <= 8 or not 1 <= dsn_workers <= 4:
        raise ValueError("Characterized maximum concurrency is OLB 8 and DSN 4")
    binding, runtime = verify_manifest(manifest)
    if output.exists() and not resume:
        raise ValueError("Select a new evidence directory or --resume")
    for row in binding["cases"]:
        native = Path(row["file"])
        if output.is_relative_to(native.parent) or native.is_relative_to(output):
            raise ValueError("Evidence must be outside every native source directory")
    output.mkdir(parents=True, exist_ok=resume)
    state.bind(output, binding, resume=resume)
    current = records(binding, output)
    previous_attempts = {row["id"]: row.get("attempt") for row in current}
    smoke_required(current, olb_workers, dsn_workers)
    ids = {row["id"] for row in binding["cases"]}
    if set(only) - ids:
        raise ValueError("Unknown frozen case identifier")
    selected = [
        row for row in binding["cases"] if row["available"] and (not only or row["id"] in only)
    ]
    if not selected:
        raise ValueError("Select at least one available frozen case")
    # Profiles were proved per domain, so never add eight OLB and four DSN workers together.
    for kind, workers in (("olb", olb_workers), ("dsn", dsn_workers)):
        pending_rows = iter(row for row in selected if row["kind"] == kind)
        with futures.ThreadPoolExecutor(max_workers=workers) as pool:
            pending = {}

            def submit(pending_rows=pending_rows, pending=pending, workers=workers):
                if (row := next(pending_rows, None)) is not None:
                    pending[
                        pool.submit(process, row, binding, output, runtime, workers, retry_refused)
                    ] = row

            for _ in range(workers):
                submit()
            transport_faults = 0
            stopped = False
            while pending:
                done, _ = futures.wait(pending, return_when=futures.FIRST_COMPLETED)
                for future in done:
                    row = pending.pop(future)
                    result = future.result()
                    print(
                        json.dumps(
                            {
                                "id": row["id"],
                                "kind": kind,
                                "status": result["status"],
                                "code": result.get("code"),
                                "reused": previous_attempts.get(row["id"]) == result["attempt"],
                            }
                        ),
                        flush=True,
                    )
                    transport_faults += result.get("code") in {
                        "NATIVE_PROCESS_FAILURE",
                        "NATIVE_TIMEOUT",
                    }
                    stopped |= transport_faults >= 3
                    if not stopped:
                        submit()
            if stopped:
                break
    verify_manifest(manifest)
    current = records(binding, output)
    summary = report(binding, output, current)
    print(json.dumps(summary, indent=2), flush=True)
    selected_ids = {row["id"] for row in selected}
    if only:
        return int(any(row["status"] != "passed" for row in current if row["id"] in selected_ids))
    return int(not summary["full_corpus_passed"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    freeze = commands.add_parser(
        "prepare", help="Hash inputs/code/runtime without starting native jobs"
    )
    freeze.add_argument("selection", type=Path)
    freeze.add_argument("--output", type=Path, required=True)
    freeze.add_argument("--cadence-root", type=Path)
    freeze.add_argument("--timeout", type=int, default=1800)
    execute = commands.add_parser("run", help="Run or resume the frozen canonical/native contract")
    execute.add_argument("manifest", type=Path)
    execute.add_argument("--output", type=Path, required=True)
    execute.add_argument("--resume", action="store_true")
    execute.add_argument(
        "--only", action="append", default=[], help="Frozen case ID; repeat for a smoke"
    )
    execute.add_argument("--olb-workers", type=int, default=1)
    execute.add_argument("--dsn-workers", type=int, default=1)
    execute.add_argument("--retry-refused", action="store_true")
    args = parser.parse_args()
    for path in (
        (args.selection, args.output) if args.command == "prepare" else (args.manifest, args.output)
    ):
        ordinary(path)
    if args.command == "prepare":
        prepared = prepare(
            args.selection.resolve(),
            args.output.resolve(),
            Runtime.discover(args.cadence_root, args.timeout),
        )
        print(
            json.dumps({"sha256": prepared["sha256"], "cases": len(prepared["binding"]["cases"])})
        )
        return 0
    return run(
        json.loads(args.manifest.read_text(encoding="utf-8")),
        args.output.resolve(),
        resume=args.resume,
        only=args.only,
        olb_workers=args.olb_workers,
        dsn_workers=args.dsn_workers,
        retry_refused=args.retry_refused,
    )


if __name__ == "__main__":
    raise SystemExit(main())
