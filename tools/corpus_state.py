"""Small immutable fingerprints and durable case records for native corpus tests."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import cast

from plaineda.core.transactions import atomic_json


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def fingerprint(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def ordinary(path: Path) -> None:
    """Reject redirected ancestors before resolving, reading or writing a path."""
    if any(item.is_symlink() or item.is_junction() for item in (path, *path.parents)):
        raise ValueError(f"Corpus paths cannot traverse links: {path}")


def files(root: Path) -> dict[str, str]:
    """Fingerprint an entire ordinary tree, including unexpected added files."""
    ordinary(root)
    if not root.is_dir():
        raise ValueError("Evidence must be an ordinary directory")
    result: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or path.is_junction():
            raise ValueError(f"Links are not allowed in evidence: {path}")
        if path.is_file():
            result[path.relative_to(root).as_posix()] = sha256(path)
    return result


def source_fingerprint(repository: Path, tool_names: tuple[str, ...]) -> dict[str, str]:
    """Bind the loaded source tree, including schemas, profiles and resource programs."""
    result = {
        "src/" + name: value
        for name, value in files(repository / "src").items()
        if "__pycache__" not in Path(name).parts
    }
    for name in tool_names:
        if Path(name).name != name or not name.endswith(".py"):
            raise ValueError("Choose an ordinary tool basename")
        path = repository / "tools" / name
        ordinary(path)
        result["tools/" + name] = sha256(path)
    return result


def bind(output: Path, binding: Mapping[str, object], *, resume: bool) -> dict[str, object]:
    """Require the same input/code/schema/runtime/contract bindings on resume."""
    normalized = cast(dict[str, object], json.loads(json.dumps(binding, sort_keys=True)))
    manifest = output / "run.json"
    ordinary(manifest)
    if resume:
        if not manifest.is_file() or json.loads(manifest.read_text(encoding="utf-8")) != normalized:
            raise ValueError("Resume source/schema/runtime/contract/input fingerprints differ")
    else:
        if manifest.exists():
            raise ValueError("A new run cannot replace its immutable bindings")
        atomic_json(manifest, normalized)
    return normalized


def case_key(binding: Mapping[str, object], file: str, sha: str) -> str:
    return fingerprint({"bindings": binding, "file": file, "sha256": sha})


def cached(case: Path, file: str, sha: str, key: str, stage: str) -> dict[str, object] | None:
    """Reuse only a terminal case with unchanged, completely retained evidence."""
    path = case / "result.json"
    ordinary(path)
    if not path.is_file():
        return None
    raw: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("A completed case must be a JSON object")
    row = cast(dict[str, object], raw)
    attempt = row.get("attempt")
    copied = row.get("copied_source")
    evidence = row.get("evidence")
    if (
        row.get("file") != file
        or row.get("sha256") != sha
        or row.get("cache_key") != key
        or row.get("stage") != stage
        or row.get("status") not in ("passed", "refused", "error")
    ):
        raise ValueError(f"Existing case result does not match its bound input: {file}")
    if row["status"] == "error":
        # A failed actor may have left an incomplete tree or changed its owned copy.
        # Retain these diagnostics, but always run a fresh attempt on resume.
        return None
    if (
        row.get("original_unchanged") is not True
        or row.get("copy_unchanged") is not True
        or not isinstance(attempt, str)
        or not re.fullmatch(r"[a-f0-9]{32}", attempt)
        or not isinstance(evidence, dict)
        or not evidence
        or not isinstance(copied, str)
    ):
        raise ValueError(f"Existing case result does not match its bound input: {file}")
    evidence = cast(dict[str, object], evidence)
    if (
        not copied
        or "\\" in copied
        or ":" in copied
        or PurePosixPath(copied).is_absolute()
        or any(part in ("", ".", "..") for part in copied.split("/"))
        or evidence.get(copied) != sha
    ):
        raise ValueError(f"Retained input copy differs from its bound source: {file}")
    if files(case / "attempts" / attempt) != evidence:
        raise ValueError(f"Completed corpus case evidence changed: {file}")
    terminal = json.loads(
        (case / "attempts" / attempt / "terminal.json").read_text(encoding="utf-8")
    )
    if terminal != {name: value for name, value in row.items() if name != "evidence"}:
        raise ValueError(f"Completed corpus terminal outcome changed: {file}")
    return row


def commit(case: Path, attempt_id: str, record: Mapping[str, object]) -> dict[str, object]:
    """Write a terminal result after all owned native processes have finished."""
    if not re.fullmatch(r"[a-f0-9]{32}", attempt_id):
        raise ValueError("A corpus attempt needs a fresh UUID hex directory")
    row = dict(record)
    row.pop("evidence", None)
    row["attempt"] = attempt_id
    directory = case / "attempts" / attempt_id
    ordinary(directory / "terminal.json")
    ordinary(case / "result.json")
    # Bind the reported role/outcome to the retained attempt too. Hashing only
    # native files would let an outer error marker be relabeled as reusable.
    atomic_json(directory / "terminal.json", row)
    row["evidence"] = files(directory)
    atomic_json(case / "result.json", row)
    return row
