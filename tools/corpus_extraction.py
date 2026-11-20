"""Closed public Footprint extraction with durable, fingerprint-bound case evidence."""

from __future__ import annotations

import inspect
import json
import re
import shutil
import sys
import time
from collections import Counter
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import cast
from uuid import uuid4

from corpus_state import bind, case_key, commit, ordinary, sha256, source_fingerprint
from corpus_state import cached as cached_record

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import load, sequence, table
from plaineda.core.transactions import atomic_json
from plaineda.footprint.package import Footprint
from plaineda.footprint.package import read as read_package
from plaineda.native.allegro.extraction import extract
from plaineda.native.allegro.observation import program
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.skill import Symbol, literal, parse

CONTRACT = "plaineda/footprint-corpus-extraction/1"
ERROR_CODES = frozenset(
    {
        "NATIVE_EXECUTION_FAILED",
        "NATIVE_TIMEOUT",
        "NATIVE_ATTESTATION_MISSING",
        "CAPABILITY_PROFILE_MISMATCH",
        "NATIVE_OPERATION_INCOMPLETE",
        "NATIVE_OUTPUT_MISSING",
        "INPUT_CHANGED",
        "NATIVE_INPUT_CHANGED",
        "NATIVE_OBSERVATION_INCOMPLETE",
        "NATIVE_ATTRIBUTE_MISSING",
        "NATIVE_REFERENCE_MISSING",
        "INVALID_NATIVE_RECORD",
        "INVALID_ATTACHMENT_OBSERVATION",
        "INVALID_NATIVE_DIAGNOSTIC",
        "INVALID_NATIVE_DATA",
        "INVALID_NATIVE_ESCAPE",
        "TRUNCATED_NATIVE_DATA",
        "EXTRA_NATIVE_DATA",
        "NATIVE_RECORD_TOO_LARGE",
        "NATIVE_FRAME_TOO_LARGE",
        "NATIVE_NESTING_LIMIT",
        "NATIVE_CREATE_FAILED",
        "NATIVE_STEP_EXPORT_INCOMPLETE",
        "NATIVE_STEP_EXPORT_INVALID",
        "NATIVE_STEP_UPDATE_FAILED",
        "PADSTACK_EDITOR_NOT_FOUND",
    }
)


def code_fingerprint(repository: Path) -> dict[str, str]:
    """Bind schemas, profiles, resource programs and the complete loaded source tree."""
    return source_fingerprint(repository, ("corpus.py", "corpus_extraction.py", "corpus_state.py"))


def runtime_fingerprint(runtime: Runtime, directory: Path, repository: Path) -> dict[str, object]:
    """Reacquire callable availability, rather than trusting a prior runtime label."""
    names = set(BASE_FUNCTIONS)
    for path in (repository / "src/plaineda/native/allegro").rglob("*"):
        if path.suffix in {".py", ".il"}:
            names.update(
                re.findall(r"\b(?:axl|make_axl)[A-Za-z0-9_]+\b", path.read_text(encoding="utf-8"))
            )
    ordered = tuple(sorted(names))
    selected = literal(tuple(Symbol(name) for name in ordered))
    code = f"""(setq pedaCorpusFunctions
 (foreach mapcar pedaFunction {selected}
  (list (get_pname pedaFunction) (isCallable pedaFunction))))
(setq pedaCorpusPort (outfile "capabilities.sexp"))
(fprintf pedaCorpusPort "%L\\n" (list (axlVersion 'fullVersion) pedaCorpusFunctions))
(close pedaCorpusPort)
"""
    runtime.run(
        directory,
        code,
        new_name="plaineda_corpus_capabilities",
        required=tuple(dict.fromkeys((*BASE_FUNCTIONS, *program()[1]))),
    )
    observed = parse((directory / "capabilities.sexp").read_text(encoding="utf-8"))
    if (
        not isinstance(observed, tuple)
        or len(observed) != 2
        or not isinstance(observed[0], str)
        or not isinstance(observed[1], tuple)
        or len(observed[1]) != len(ordered)
    ):
        raise ValueError("Invalid live corpus runtime capability fingerprint")
    callables: list[tuple[str, bool]] = []
    for name, row in zip(ordered, observed[1], strict=True):
        if (
            not isinstance(row, tuple)
            or len(row) != 2
            or row[0] != name
            or row[1] not in (None, Symbol("t"))
        ):
            raise ValueError("Invalid live corpus callable inventory")
        callables.append((name, row[1] is not None))
    binaries: dict[str, str | None] = {}
    for name in ("allegro.exe", "padstack_editor.exe", "sym_3d_update.exe"):
        path = runtime.root / "tools/bin" / name
        binaries[name] = sha256(path) if path.is_file() else None
    return {
        "root": str(runtime.root),
        "product": runtime.product,
        "release": observed[0],
        "callables": callables,
        "binaries": binaries,
    }


def bindings(
    repository: Path,
    runtime: Mapping[str, object],
    candidates: list[tuple[str, Path]],
    originals: Mapping[str, str],
) -> dict[str, object]:
    code = code_fingerprint(repository)
    return {
        "contract": CONTRACT,
        "stage": "public-extraction",
        "python": list(sys.version_info[:3]),
        "source": code,
        "schemas": {name: value for name, value in code.items() if name.endswith(".schema.json")},
        "runtime": runtime,
        "inputs": [(name, originals[name]) for name, _ in candidates],
    }


def failed_files(path: Path) -> set[str]:
    data: object = json.loads(path.read_text(encoding="utf-8"))
    rows = cast(dict[str, object], data).get("cases") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        raise ValueError("A failed subset requires a corpus cases list or summary")
    result: set[str] = set()
    for raw in cast(list[object], rows):
        if not isinstance(raw, dict):
            raise ValueError("Malformed extraction failure selection")
        row = cast(dict[str, object], raw)
        name = row.get("file")
        if not isinstance(name, str) or row.get("status") not in ("passed", "refused", "error"):
            raise ValueError("Malformed extraction failure selection")
        if row["status"] != "passed":
            result.add(name)
    return result


def proof(directory: Path) -> dict[str, object]:
    """Require the closed gate's independent observations and complete audit."""
    runs = tuple((directory / "state/extractions").glob("*"))
    if len(runs) != 1:
        raise ValueError("Public extraction did not retain one unambiguous proof")
    run = runs[0]
    audit = load(run / "preservation.toml")
    if audit.get("complete") is not True or any(
        table(row).get("classification") == "UNSUPPORTED_HARD_FAIL"
        for row in sequence(audit.get("surfaces"))
    ):
        raise ValueError("Public extraction returned without a complete preservation audit")
    for name in (
        "original/observation.sexp",
        "first-independent/observation.sexp",
        "second-independent/observation.sexp",
        "first-source-comparison.toml",
        "second-source-comparison.toml",
    ):
        if not (run / name).is_file():
            raise ValueError(f"Public extraction is missing closed proof: {name}")
        if name.endswith(".toml") and load(run / name).get("classification") not in (
            "EXACT",
            "CANONICALIZED_EQUIVALENT",
        ):
            raise ValueError("Public extraction has an unsuccessful independent comparison")
    published = (directory / "published").resolve()
    package = read_package(published / "footprint.toml")
    if any(not path.resolve().is_relative_to(published) for path, _ in package.inputs):
        raise ValueError("Published extraction still depends on external source files")
    return {
        "proof": run.relative_to(directory).as_posix(),
        "two_generations": True,
        "published_digest": package.semantic_digest,
    }


def cached(directory: Path, name: str, expected: str, key: str) -> dict[str, object] | None:
    row = cached_record(directory, name, expected, key, "public-extraction")
    if row is None:
        return None
    attempt = directory / "attempts" / cast(str, row["attempt"])
    if row["status"] == "passed":
        if row.get("two_generations") is not True or not row.get("published_digest"):
            raise ValueError(f"A passed case lacks the closed proof: {name}")
        verified = proof(attempt)
        if verified["published_digest"] != row["published_digest"]:
            raise ValueError("Cached published semantic digest differs from the retained sources")
    return row


def run_case(
    runtime: Runtime,
    entry: tuple[int, str, Path, str],
    output: Path,
    bound: Mapping[str, object],
    repository: Path,
    *,
    extractor: Callable[[Path, Path, Path, Runtime], Footprint] | None = None,
) -> dict[str, object]:
    index, name, source, expected = entry
    key = case_key(bound, name, expected)
    case = output / f"case-{index:05d}"
    attempt_id = uuid4().hex
    attempt = case / "attempts" / attempt_id
    inputs = attempt / "input"
    ordinary(inputs)
    inputs.mkdir(parents=True)
    copy = inputs / source.name
    row: dict[str, object] = {
        "file": name,
        "index": index,
        "sha256": expected,
        "cache_key": key,
        "stage": "public-extraction",
        "attempt": attempt_id,
        "status": "error",
        "two_generations": False,
        "copied_source": "input/" + source.name,
    }
    started = time.monotonic()
    if sha256(source) != expected or code_fingerprint(repository) != bound["source"]:
        raise ValueError("An input or the frozen corpus implementation changed before execution")
    shutil.copy2(source, copy)
    if sha256(source) != expected or sha256(copy) != expected:
        raise ValueError("A corpus input changed while making its isolated copy")
    try:
        target_extract = extractor or extract
        params = inspect.signature(target_extract).parameters
        if "mode" in params and "artifact_tier" in params:
            package = target_extract(
                copy,
                attempt / "published",
                attempt / "state",
                runtime,
                mode="debug",
                artifact_tier="full",
            )
        else:
            package = target_extract(copy, attempt / "published", attempt / "state", runtime)
        verified = proof(attempt)
        if verified["published_digest"] != package.semantic_digest:
            raise ValueError("Published extraction digest differs from the returned package")
        row.update(verified, status="passed")
    except PlainEDAError as failure:
        diagnostic = failure.diagnostic
        if diagnostic.code == "CANCELLED":
            raise KeyboardInterrupt from failure
        row.update(
            status="error" if diagnostic.code in ERROR_CODES else "refused",
            outcome=(
                "NATIVE_OR_HARNESS_FAULT"
                if diagnostic.code in ERROR_CODES
                else "SEMANTIC_MISMATCH"
                if "MISMATCH" in diagnostic.code
                else "SEMANTIC_REFUSAL"
            ),
            code=diagnostic.code,
            message=diagnostic.message,
            location=diagnostic.location,
            remedy=diagnostic.remedy,
        )
    except Exception as failure:
        row.update(code=type(failure).__name__, message=str(failure), outcome="HARNESS_FAULT")
    row.update(
        seconds=round(time.monotonic() - started, 3),
        original_unchanged=sha256(source) == expected,
        copy_unchanged=sha256(copy) == expected,
    )
    unchanged = (
        row["original_unchanged"]
        and row["copy_unchanged"]
        and code_fingerprint(repository) == bound["source"]
    )
    if not unchanged:
        row.update(status="error", code="INPUT_CHANGED", two_generations=False)
    row = commit(case, attempt_id, row)
    if not unchanged:
        raise ValueError("An original, isolated copy or frozen implementation changed")
    print(
        json.dumps({key: row.get(key) for key in ("index", "file", "status", "code", "seconds")}),
        flush=True,
    )
    return row


def run(
    dataset: Path,
    output: Path,
    candidates: list[tuple[str, Path]],
    originals: dict[str, str],
    runtime: Runtime,
    repository: Path,
    *,
    resume: bool,
    retry_failed: bool,
    jobs: int,
    complete_selection: bool,
) -> int:
    ordinary(output)
    current_runtime = runtime_fingerprint(runtime, output / "runtime" / uuid4().hex, repository)
    bound = bindings(repository, current_runtime, candidates, originals)
    bound = bind(output, bound, resume=resume)
    indices = {
        name: index
        for index, name in enumerate(name for name in originals if name.lower().endswith(".dra"))
    }
    records: dict[str, dict[str, object]] = {}
    pending: list[tuple[int, str, Path, str]] = []
    for name, path in candidates:
        index, expected = indices[name], originals[name]
        key = case_key(bound, name, expected)
        previous = cached(output / f"case-{index:05d}", name, expected, key) if resume else None
        if previous is not None and (
            previous["status"] == "passed" or previous["status"] == "refused" and not retry_failed
        ):
            records[name] = previous
        else:
            pending.append((index, name, path, expected))
    print(
        json.dumps(
            {
                "stage": "public-extraction",
                "selected": len(candidates),
                "reused": len(records),
                "pending": len(pending),
                "jobs": jobs,
            }
        ),
        flush=True,
    )
    with runtime.workers(jobs) as workers:
        finished = workers.map(
            lambda worker, entry: run_case(worker, entry, output, bound, repository), pending
        )
    records.update((cast(str, row["file"]), row) for row in finished)
    ordered = [records[name] for name, _ in candidates]
    # Per-case records remain sufficient for resume even if an aggregate writer fails.
    atomic_json(output / "cases.json", ordered)
    from corpus import snapshot

    if snapshot(dataset) != originals or code_fingerprint(repository) != bound["source"]:
        raise ValueError("Corpus originals or the frozen implementation changed during extraction")
    passed = all(row["status"] == "passed" for row in ordered)
    summary = {
        "stage": "public-extraction",
        "contract": CONTRACT,
        "original_files": len(originals),
        "dra_files": len(candidates),
        "resource_files": dict(Counter(Path(name).suffix.lower() for name in originals)),
        "resource_coverage": (
            "All corpus bytes inventoried; closed extraction attempted only for selected DRA"
        ),
        "standalone_pad_compiled_roundtrips": False,
        "statuses": dict(Counter(cast(str, row["status"]) for row in ordered)),
        "complete_selection": complete_selection,
        "all_selected_roundtrips_passed": passed,
        "full_dra_corpus_passed": passed and complete_selection,
        "full_library_roundtrip_proven": False,
        "originals_unchanged": True,
        "cases": ordered,
    }
    atomic_json(output / "summary.json", summary)
    print(json.dumps({key: value for key, value in summary.items() if key != "cases"}), flush=True)
    return int(not passed)
