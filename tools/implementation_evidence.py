"""Validate evidence bindings for promoted implementation capabilities."""

from __future__ import annotations

import ast
import hashlib
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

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
STATES = frozenset(
    {"verified", "characterized", "refused", "absent", "not-run", "not-applicable"}
)
PROOF_ROLES = ("positive", "negative", "reopen", "regression")
EVIDENCE_FIELDS = {
    "capability",
    "area",
    "profile",
    "test_id",
    "test_file",
    "sha256",
}
ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class AuditResult:
    """Structural errors and explicit evidence gaps for the existing registry."""

    errors: tuple[str, ...]
    gaps: tuple[str, ...]
    promoted: tuple[str, ...]
    complete: tuple[str, ...]


def _is_link(path: Path) -> bool:
    is_junction = getattr(Path, "is_junction", lambda item: False)
    return path.is_symlink() or is_junction(path)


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
        if _is_link(current):
            return None, "test_file traverses a symlink or junction"
        current = current.parent
    if not resolved.is_file():
        return None, "test_file is not an ordinary file"
    return resolved, None


def _test_symbols(test_id: str, test_file: str) -> tuple[str, ...] | None:
    """Return the class/function path only when the ID names this exact module."""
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


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def audit(rows: object, areas: set[str], root: Path | None = None) -> AuditResult:
    """Check explicit proof bindings; missing bindings are reported, never inferred."""
    if not isinstance(rows, list):
        return AuditResult(("Capability evidence must be an array of records",), (), (), ())
    root = root or ROOT
    errors: list[str] = []
    gaps: list[str] = []
    promoted: list[str] = []
    complete: list[str] = []
    seen: set[str] = set()
    required = {"id", "area", "scope", "tests", *DIMENSIONS}
    optional = {"profile", "proofs"}
    for row in rows:
        if not isinstance(row, dict) or not required <= set(row) or set(row) - required - optional:
            errors.append("Capability evidence must declare every dimension and no unknown fields")
            continue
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
            or not all(isinstance(value, str) and value for value in tests)
        ):
            errors.append(f"Missing capability evidence test IDs: {identity}")
            test_ids: list[str] = []
        else:
            test_ids = tests

        if row.get("native_build") != "verified":
            continue
        promoted.append(identity)
        missing: list[str] = []
        if row.get("native_read") != "verified":
            missing.append("verified native_read")
        if row.get("fresh_reopen") != "verified":
            missing.append("verified fresh_reopen")
        profile = row.get("profile")
        if profile is None:
            missing.append("runtime profile")
        elif not isinstance(profile, str) or not profile.strip():
            errors.append(f"{identity}: runtime profile must be a nonempty string")

        proofs = row.get("proofs")
        if proofs is None:
            missing.extend(PROOF_ROLES)
        elif not isinstance(proofs, dict):
            errors.append(f"{identity}: proofs must be a record")
        else:
            allowed_proof_fields = {"capability", "area", "profile", *PROOF_ROLES}
            unknown = set(proofs) - allowed_proof_fields
            if unknown:
                errors.append(f"{identity}: unknown proof fields {sorted(unknown)}")
            for binding, expected in (
                ("capability", identity),
                ("area", row["area"]),
                ("profile", profile),
            ):
                actual = proofs.get(binding)
                if actual is None:
                    missing.append(f"{binding} binding")
                elif actual != expected:
                    errors.append(
                        f"{identity}: proof {binding} {actual!r} does not match {expected!r}"
                    )

            used_test_ids: dict[str, str] = {}
            for role in PROOF_ROLES:
                references = proofs.get(role)
                if references is None:
                    missing.append(role)
                    continue
                if not isinstance(references, list):
                    errors.append(f"{identity}: {role} proof references must be an array")
                    continue
                if not references:
                    missing.append(role)
                    continue
                for index, reference in enumerate(references):
                    location = f"{identity}: {role}[{index}]"
                    if not isinstance(reference, dict) or set(reference) != EVIDENCE_FIELDS:
                        errors.append(
                            f"{location}: evidence reference fields are incomplete or unknown"
                        )
                        continue
                    for binding, expected in (
                        ("capability", identity),
                        ("area", row["area"]),
                        ("profile", profile),
                    ):
                        actual = reference[binding]
                        if actual != expected:
                            errors.append(
                                f"{location}: {binding} {actual!r} does not match {expected!r}"
                            )
                    test_id = reference["test_id"]
                    test_file = reference["test_file"]
                    expected_digest = reference["sha256"]
                    if not isinstance(test_id, str) or test_id not in test_ids:
                        errors.append(
                            f"{location}: test_id is absent from the capability test list"
                        )
                        continue
                    previous_role = used_test_ids.get(test_id)
                    if previous_role is not None:
                        errors.append(
                            f"{identity}: one test cannot stand in for both "
                            f"{previous_role} and {role}"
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
                        errors.append(
                            f"{location}: test_id does not resolve to a test in test_file"
                        )
                        continue
                    if not isinstance(expected_digest, str) or not re.fullmatch(
                        r"[0-9a-f]{64}", expected_digest
                    ):
                        errors.append(
                            f"{location}: sha256 must be 64 lowercase hexadecimal characters"
                        )
                        continue
                    actual_digest = _file_sha256(test_path)
                    if actual_digest != expected_digest:
                        errors.append(f"{location}: test_file hash mismatch")

        if missing:
            gaps.append(f"{identity}: missing " + ", ".join(dict.fromkeys(missing)))
        elif len(errors) == row_error_start:
            complete.append(identity)
    return AuditResult(tuple(errors), tuple(gaps), tuple(promoted), tuple(complete))


def check(rows: object, areas: set[str]) -> list[str]:
    """Compatibility wrapper used by repository checks that need only hard errors."""
    return list(audit(rows, areas).errors)
