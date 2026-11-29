"""Validate checkout-local implementation declarations and proof sources."""

from __future__ import annotations

import ast
import hashlib
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, cast

DIMENSIONS = (
    "model",
    "source_read",
    "source_write",
    "validate",
    "native_read",
    "native_build",
    "fresh_reopen",
    "causal_edit",
    "gen2",
    "source_isolation",
    "corpus",
)
STATES = frozenset({"verified", "characterized", "refused", "absent", "not-run", "not-applicable"})
PROOF_ROLES = ("positive", "negative", "reopen", "regression")
EVIDENCE_FIELDS = {
    "capability",
    "area",
    "profile",
    "test_id",
    "test_file",
    "sha256",
}
CONTROL_EVIDENCE_FIELD = "control_evidence_id"


@dataclass(frozen=True)
class AuditResult:
    """Local catalog results that do not require the Engineering reviewer."""

    errors: tuple[str, ...]
    gaps: tuple[str, ...]
    promoted: tuple[str, ...]
    complete: tuple[str, ...]
    failed: tuple[str, ...] = ()


def is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _safe_test_path(value: object, root: Path) -> tuple[Path | None, str | None]:
    if not isinstance(value, str) or not value or "\\" in value:
        return None, "test_file must be a normalized repository-relative path"
    relative = PurePosixPath(value)
    if relative.is_absolute() or any(part in {".", ".."} for part in relative.parts):
        return None, "test_file is not a safe repository-relative path"
    if not relative.parts or relative.parts[0] != "tests":
        return None, "test_file must refer to a file under tests/"
    root = root.resolve()
    candidate = root.joinpath(*relative.parts)
    try:
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(root)
    except (OSError, ValueError):
        return None, "test_file is missing or escapes the repository"
    current = candidate
    while current != root:
        if is_link(current):
            return None, "test_file traverses a symlink or junction"
        current = current.parent
    if not resolved.is_file():
        return None, "test_file is not an ordinary file"
    return resolved, None


def _test_symbols(test_id: str, test_file: str) -> tuple[str, ...] | None:
    expected_module = test_file.removesuffix(".py").replace("/", ".")
    if "::" in test_id:
        module, *symbols = test_id.split("::")
        if module != test_file or not symbols:
            return None
    else:
        prefix = expected_module + "."
        if not test_id.startswith(prefix):
            return None
        symbols = test_id[len(prefix) :].split(".")
    if not symbols or any(not symbol for symbol in symbols):
        return None
    return tuple(symbols)


def _defines_test(path: Path, symbols: tuple[str, ...]) -> bool:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, UnicodeError, SyntaxError):
        return False
    nodes: list[ast.stmt] = tree.body
    for symbol in symbols[:-1]:
        definition = next(
            (
                node
                for node in nodes
                if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name == symbol
            ),
            None,
        )
        if not isinstance(definition, ast.ClassDef):
            return False
        nodes = definition.body
    final = symbols[-1]
    return any(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == final
        and node.name.startswith("test_")
        for node in nodes
    )


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def audit_local(rows: object, areas: set[str], root: Path | None = None) -> AuditResult:
    """Validate local declarations without importing external review infrastructure."""
    if not isinstance(rows, list):
        return AuditResult(("Capability evidence must be an array of records",), (), (), ())
    root = root or Path(__file__).resolve().parents[1]
    errors: list[str] = []
    promoted: list[str] = []
    failed: list[str] = []
    seen: set[str] = set()
    required = {"id", "area", "scope", "tests", *DIMENSIONS}
    optional = {"profile", "proofs"}
    for candidate in cast(list[Any], rows):
        row: Any = candidate
        if (
            not isinstance(row, dict)
            or not required <= set(cast(dict[str, Any], row))
            or set(cast(dict[str, Any], row)) - required - optional
        ):
            errors.append("Capability evidence must declare every dimension and no unknown fields")
            continue
        row = cast(dict[str, Any], row)
        identity = row["id"]
        if not isinstance(identity, str) or not identity or identity in seen:
            errors.append("Capability evidence identity is invalid or duplicated")
            continue
        seen.add(identity)
        row_error_start = len(errors)
        if not isinstance(row["area"], str) or row["area"] not in areas:
            errors.append(f"Unknown capability evidence area: {identity}")
        if not isinstance(row["scope"], str) or not row["scope"].strip():
            errors.append(f"Missing capability evidence scope: {identity}")
        if any(not isinstance(row[key], str) or row[key] not in STATES for key in DIMENSIONS):
            errors.append(f"Unknown capability evidence state: {identity}")
        tests = row["tests"]
        if (
            not isinstance(tests, list)
            or not tests
            or not all(isinstance(value, str) and value for value in cast(list[Any], tests))
        ):
            errors.append(f"Missing capability evidence test IDs: {identity}")
            test_ids: list[str] = []
        else:
            test_ids = cast(list[str], tests)
        if row.get("native_build") != "verified":
            continue
        promoted.append(identity)
        profile = row.get("profile")
        if profile is not None and (not isinstance(profile, str) or not profile.strip()):
            errors.append(f"{identity}: runtime profile must be a nonempty string")
        proofs = row.get("proofs")
        if proofs is None:
            if len(errors) > row_error_start:
                failed.append(identity)
            continue
        if not isinstance(proofs, dict):
            errors.append(f"{identity}: proofs must be a record")
            failed.append(identity)
            continue
        proofs = cast(dict[str, Any], proofs)
        allowed = {"capability", "area", "profile", *PROOF_ROLES}
        unknown = set(proofs) - allowed
        if unknown:
            errors.append(f"{identity}: unknown proof fields {sorted(unknown)}")
        for binding, expected in (
            ("capability", identity),
            ("area", row["area"]),
            ("profile", profile),
        ):
            actual = proofs.get(binding)
            if actual is not None and actual != expected:
                errors.append(f"{identity}: proof {binding} {actual!r} does not match {expected!r}")
        used_test_ids: dict[str, str] = {}
        for role in PROOF_ROLES:
            references = proofs.get(role)
            if references is None:
                continue
            if not isinstance(references, list):
                errors.append(f"{identity}: {role} proof references must be an array")
                continue
            for index, reference in enumerate(cast(list[Any], references)):
                location = f"{identity}: {role}[{index}]"
                if (
                    not isinstance(reference, dict)
                    or not set(cast(dict[str, Any], reference)) >= EVIDENCE_FIELDS
                    or set(cast(dict[str, Any], reference))
                    - EVIDENCE_FIELDS
                    - {CONTROL_EVIDENCE_FIELD}
                ):
                    errors.append(
                        f"{location}: evidence reference fields are incomplete or unknown"
                    )
                    continue
                reference = cast(dict[str, Any], reference)
                for binding, expected in (
                    ("capability", identity),
                    ("area", row["area"]),
                    ("profile", profile),
                ):
                    if reference[binding] != expected:
                        errors.append(
                            f"{location}: {binding} {reference[binding]!r} "
                            f"does not match {expected!r}"
                        )
                test_id = reference["test_id"]
                test_file = reference["test_file"]
                expected_digest = reference["sha256"]
                if not isinstance(test_id, str) or test_id not in test_ids:
                    errors.append(f"{location}: test_id is absent from the capability test list")
                    continue
                previous_role = used_test_ids.get(test_id)
                if previous_role is not None:
                    errors.append(
                        f"{identity}: one test cannot stand in for both {previous_role} and {role}"
                    )
                else:
                    used_test_ids[test_id] = role
                if not isinstance(test_file, str):
                    errors.append(f"{location}: test_file must be a string")
                    continue
                test_path, path_error = _safe_test_path(test_file, root)
                if path_error is not None or test_path is None:
                    errors.append(f"{location}: {path_error}")
                    continue
                symbols = _test_symbols(test_id, test_file)
                if symbols is None or not _defines_test(test_path, symbols):
                    errors.append(f"{location}: test_id does not resolve to a test in test_file")
                    continue
                if not isinstance(expected_digest, str) or not re.fullmatch(
                    r"[0-9a-f]{64}", expected_digest
                ):
                    errors.append(f"{location}: sha256 must be 64 lowercase hexadecimal characters")
                    continue
                if file_sha256(test_path) != expected_digest:
                    errors.append(f"{location}: test_file hash mismatch")
        if len(errors) > row_error_start:
            failed.append(identity)
    return AuditResult(tuple(errors), (), tuple(promoted), (), tuple(failed))
