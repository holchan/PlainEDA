"""Inspect or prove a private native corpus through immutable isolated copies."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from collections import Counter
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from corpus_state import ordinary  # noqa: E402

from plaineda.core.diagnostics import PlainEDAError  # noqa: E402
from plaineda.core.transactions import atomic_json  # noqa: E402
from plaineda.native.allegro.profile import BASE_FUNCTIONS  # noqa: E402
from plaineda.native.allegro.runtime import Runtime  # noqa: E402
from plaineda.native.allegro.skill import Symbol, parse, string  # noqa: E402


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def discover_files(root: Path, suffix: str = "") -> tuple[Path, ...]:
    """Discover nested resources without flattening identities or following links."""
    ordinary(root)
    if not root.is_dir() or root.is_symlink() or root.is_junction():
        raise ValueError("Corpus root must be an ordinary directory")
    result: list[Path] = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or path.is_junction():
            raise ValueError(f"Corpus links are not allowed: {path}")
        if path.is_file() and (not suffix or path.suffix.casefold() == suffix.casefold()):
            if not path.resolve().is_relative_to(root.resolve()):
                raise ValueError(f"Corpus input escapes its root: {path}")
            result.append(path)
    return tuple(result)


def snapshot(root: Path) -> dict[str, str]:
    return {path.relative_to(root).as_posix(): sha256(path) for path in discover_files(root)}


PRELUDE = """
(defun pedaCensusAttribute (object name)
  (if (member name object->?) (get object name) nil))
(defun pedaCensus ()
 (let ((db (axlDBGetDesign)) (settings (axlGetParam "paramDesign")))
  (list (axlDesignType nil) (axlDesignType t) settings->units settings->accuracy
    (length db->pins) (length db->text) (length db->symdefs)
    (length (axlGetAllAttachmentNames))
    (foreach mapcar padstack db->padstacks
      (list padstack->name
        (pedaCensusAttribute padstack 'usage)
        (pedaCensusAttribute padstack 'holeType)
        (foreach mapcar pad padstack->pads pad->figureName))))))
(setq pedaCensusOutput (outfile "census.sexp"))
(fprintf pedaCensusOutput "(\\n")
"""


def census_batch(files: list[tuple[str, Path]], directory: Path, runtime: Runtime) -> list[dict]:
    directory.mkdir()
    inputs = directory / "inputs"
    inputs.mkdir()
    operations = [PRELUDE]
    hashes = {}
    for index, (name, source) in enumerate(files):
        expected = sha256(source)
        destination = inputs / f"case-{index:04d}.dra"
        shutil.copy2(source, destination)
        if sha256(source) != expected or sha256(destination) != expected:
            raise ValueError(f"Input changed while copying: {name}")
        hashes[name] = expected
        operations.append(
            f"(setq pedaCaseResult (errset (progn "
            f'(unless (axlOpenDesign ?design {string(destination.as_posix())} ?mode "wf" ?noMru t) '
            '(error "CORPUS_OPEN_FAILED")) (pedaCensus)) nil))\n'
            f'(fprintf pedaCensusOutput "%L\\n" (list {index} (car pedaCaseResult)))\n'
            "(drain pedaCensusOutput)"
        )
    operations.extend(['(fprintf pedaCensusOutput ")\\n")', "(close pedaCensusOutput)"])
    failure = ""
    failure_code = ""
    try:
        runtime.run(
            directory / "native",
            "\n".join(operations),
            required=(*BASE_FUNCTIONS, "axlOpenDesign", "axlGetAllAttachmentNames"),
        )
    except PlainEDAError as exc:
        if exc.diagnostic.code == "CANCELLED":
            raise KeyboardInterrupt from exc
        failure = str(exc)
        failure_code = exc.diagnostic.code
    result_path = directory / "native/census.sexp"
    rows = (
        parse(result_path.read_text(encoding="utf-8"))
        if result_path.is_file() and not failure
        else ()
    )
    if not isinstance(rows, tuple):
        raise ValueError("Invalid corpus output frame")
    observed = {}
    for row in rows:
        if not isinstance(row, tuple) or len(row) != 2 or not isinstance(row[0], int):
            raise ValueError("Invalid corpus output row")
        if row[0] in observed or not 0 <= row[0] < len(files):
            raise ValueError("Invalid corpus case index")
        observed[row[0]] = row[1]
    results = []
    for index, (name, source) in enumerate(files):
        if sha256(source) != hashes[name]:
            raise ValueError(f"Original changed during census: {name}")
        value = observed.get(index)
        record = {"file": name, "sha256": hashes[name], "stage": "native-inventory"}
        if value is None or failure:
            record.update(
                status="failed",
                code=failure_code or "CORPUS_CASE_FAILED",
                diagnostic=failure or "Native inventory failed",
            )
        else:
            if (
                not isinstance(value, tuple)
                or len(value) != 9
                or not all(isinstance(item, str) for item in value[:3])
                or not all(type(item) is int and item >= 0 for item in value[3:8])
                or value[8] is not None
                and not isinstance(value[8], tuple)
            ):
                raise ValueError("Invalid native inventory fields")
            record.update(
                status="observed",
                design_type=list(value[:2]),
                unit=value[2],
                accuracy=value[3],
                pins=value[4],
                texts=value[5],
                symdefs=value[6],
                attachments=value[7],
                padstacks=value[8] or [],
            )
        results.append(record)
    return results


def normalize(value):
    if isinstance(value, Symbol):
        return value.name
    if isinstance(value, tuple):
        return [normalize(item) for item in value]
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--output", type=Path, required=True, help="New evidence directory")
    parser.add_argument("--batch-size", type=int, default=16)
    parser.add_argument(
        "--limit", type=int, help="Explicitly limit selected DRA inputs to a prefix"
    )
    parser.add_argument("--cadence-root", type=Path)
    parser.add_argument("--product")
    parser.add_argument("--timeout", type=int, default=90)
    parser.add_argument(
        "--resume", action="store_true", help="Resume verified completed case evidence"
    )
    parser.add_argument("--stage", choices=("inventory", "extraction"), default="inventory")
    parser.add_argument("--jobs", type=int, default=1, help="Closed extraction workers, 1..8")
    parser.add_argument("--file", action="append", help="Select a corpus-relative DRA; repeatable")
    parser.add_argument(
        "--failed-from", type=Path, help="Select refused/error cases from prior evidence"
    )
    parser.add_argument(
        "--retry-failed", action="store_true", help="Retry failures in a bound resume"
    )
    args = parser.parse_args()
    ordinary(args.dataset)
    ordinary(args.output)
    dataset, output = args.dataset.resolve(), args.output.resolve()
    if (
        not dataset.is_dir()
        or args.dataset.is_symlink()
        or args.dataset.is_junction()
        or output.is_relative_to(dataset)
        or dataset.is_relative_to(output)
        or not 1 <= args.batch_size <= 256
        or not 1 <= args.jobs <= 8
    ):
        parser.error(
            "Select an existing corpus, external evidence directory, and batch size 1..256"
        )
    if args.stage != "extraction" and (
        args.jobs != 1 or args.file or args.failed_from or args.retry_failed
    ):
        parser.error("Worker and failure-subset options require --stage extraction")
    if args.retry_failed and not args.resume:
        parser.error("--retry-failed requires --resume")
    if args.file and args.failed_from:
        parser.error("Select --file or --failed-from")
    if output.exists() and not args.resume:
        parser.error("The evidence directory must be new")
    if args.resume and not (output / "originals.json").is_file():
        parser.error("Resume requires the original corpus fingerprint")
    output.mkdir(parents=True, exist_ok=args.resume)
    before = snapshot(dataset)
    if args.resume:
        if before != json.loads((output / "originals.json").read_text(encoding="utf-8")):
            parser.error("Corpus changed since the original run")
    else:
        atomic_json(output / "originals.json", before)
    candidates = [(name, dataset / name) for name in before if name.lower().endswith(".dra")]
    complete_selection = True
    if args.file or args.failed_from:
        from corpus_extraction import failed_files

        selected = set(args.file) if args.file else failed_files(args.failed_from)
        if not selected or selected - {name for name, _ in candidates}:
            parser.error("Select existing corpus-relative DRA paths without duplicates or escapes")
        if args.file and len(selected) != len(args.file):
            parser.error("Select each corpus input only once")
        candidates = [(name, path) for name, path in candidates if name in selected]
        complete_selection = False
    if args.limit is not None:
        if args.limit < 1:
            parser.error("--limit must be positive")
        candidates = candidates[: args.limit]
        complete_selection = False
    if not candidates:
        parser.error("No DRA inputs were selected")
    runtime = Runtime.discover(args.cadence_root, args.product, args.timeout)
    if args.stage == "extraction":
        from corpus_extraction import run

        return run(
            dataset,
            output,
            candidates,
            before,
            runtime,
            ROOT,
            resume=args.resume,
            retry_failed=args.retry_failed,
            jobs=args.jobs,
            complete_selection=complete_selection,
        )
    results = (
        json.loads((output / "cases.json").read_text(encoding="utf-8"))
        if args.resume and (output / "cases.json").is_file()
        else []
    )
    if len(results) > len(candidates) or any(
        row.get("file") != candidates[index][0]
        or row.get("sha256") != before[candidates[index][0]]
        or row.get("stage") != "native-inventory"
        or row.get("status") not in {"observed", "failed"}
        for index, row in enumerate(results)
    ):
        parser.error("Existing cases do not match the selected corpus prefix")
    for offset in range(len(results), len(candidates), args.batch_size):
        batch = candidates[offset : offset + args.batch_size]
        records = census_batch(batch, output / str(uuid4()), runtime)
        results.extend(records)
        atomic_json(output / "cases.json", normalize(tuple(results)))
        print(
            f"Observed {len(results)}/{len(candidates)}; failures: "
            f"{sum(row['status'] != 'observed' for row in results)}",
            flush=True,
        )
    after = snapshot(dataset)
    if before != after:
        raise ValueError("Corpus originals changed during the run")
    summary = {
        "stage": "native-inventory",
        "canonical_roundtrip": False,
        "original_files": len(before),
        "originals_unchanged": True,
        "dra_files": len(candidates),
        "limited": args.limit is not None,
        "statuses": dict(Counter(row["status"] for row in results)),
        "types": dict(Counter("/".join(row.get("design_type", ["UNKNOWN"])) for row in results)),
        "units": dict(Counter(row.get("unit", "UNKNOWN") for row in results)),
    }
    atomic_json(output / "summary.json", summary)
    print(json.dumps(summary, indent=2))
    return int(any(row["status"] != "observed" for row in results))


if __name__ == "__main__":
    raise SystemExit(main())
