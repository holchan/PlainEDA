"""Interpret the bounded source-requirement bindings shared by checks and receipts."""

from __future__ import annotations

import ast
import hashlib
import json
import re
import tomllib
from collections import Counter
from pathlib import Path
from typing import Any

SCHEMA = "plaineda/requirement-witnesses/1"


def definitions(root: Path) -> list[list[str]]:
    """Read stable keys without importing Product or test modules."""
    path = root / "tests/contracts/requirements.toml"
    if not path.exists():
        return []
    rows = tomllib.loads(path.read_text(encoding="utf-8"))["requirements"]
    if not isinstance(rows, list):
        raise ValueError("Requirement registry must contain a list of requirements.")
    keys: list[list[str]] = []
    identities: set[str] = set()
    for row in rows:
        identity = row.get("id") if isinstance(row, dict) else None
        if not isinstance(identity, str) or not identity.strip():
            raise ValueError("Invalid requirement identifier.")
        if identity in identities:
            raise ValueError("Duplicate requirement identifier.")
        identities.add(identity)
        cases = row.get("witnesses", [])
        if not isinstance(cases, list):
            raise ValueError("Requirement witnesses must be a list of case keys.")
        for case in cases:
            if not isinstance(case, str) or not re.fullmatch(r"[a-z][a-z0-9-]*", case):
                raise ValueError("Invalid requirement witness key.")
            keys.append([row["id"], case])
    if len({tuple(key) for key in keys}) != len(keys):
        raise ValueError("Duplicate requirement witness key.")
    return sorted(keys)


def digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def static_errors(root: Path) -> list[str]:
    """Check literal parameter markers, never import host-dependent tests."""
    try:
        expected = definitions(root)
    except (ValueError, KeyError, TypeError) as exc:
        return [str(exc)]
    found: list[list[str]] = []
    errors: list[str] = []
    for path in sorted((root / "tests/unit").rglob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            if ast.unparse(node.func) != "pytest.mark.requirement":
                continue
            if (
                len(node.args) != 2
                or node.keywords
                or any(
                    not isinstance(arg, ast.Constant) or not isinstance(arg.value, str)
                    for arg in node.args
                )
            ):
                errors.append(f"Nonliteral requirement witness marker: {path.name}")
                continue
            found.append([str(arg.value) for arg in node.args if isinstance(arg, ast.Constant)])
    counts = Counter(tuple(key) for key in found)
    for key in expected:
        if counts[tuple(key)] != 1:
            errors.append(f"Requirement witness must have exactly one marker: {key}")
    for key in found:
        if key not in expected:
            errors.append(f"Unknown requirement witness: {key}")
    return errors


def validate_inventory(
    value: Any, expected: list[list[str]], nodes: list[str]
) -> list[dict[str, str]]:
    """Require one unambiguous collected item per registered stable key."""
    if not isinstance(value, list):
        raise ValueError("Missing requirement binding inventory.")
    rows = value
    keys: list[list[str]] = []
    bound_nodes: list[str] = []
    for row in rows:
        if (
            not isinstance(row, dict)
            or set(row) != {"requirement", "case", "node_id"}
            or any(not isinstance(v, str) for v in row.values())
        ):
            raise ValueError("Malformed requirement binding inventory.")
        keys.append([row["requirement"], row["case"]])
        bound_nodes.append(row["node_id"])
    if sorted(keys) != expected or len(set(bound_nodes)) != len(bound_nodes):
        raise ValueError("Missing, duplicate or unknown requirement binding.")
    if not set(bound_nodes) <= set(nodes):
        raise ValueError("Requirement binding names an uncollected item.")
    if rows != sorted(rows, key=lambda row: (row["requirement"], row["case"])):
        raise ValueError("Unsorted requirement binding inventory.")
    return rows


def observations(
    inventory: list[dict[str, str]], assigned: list[str], outcomes: list[dict[str, Any]]
) -> list[dict[str, str]]:
    """Derive observations only from complete actual phase records."""
    if not isinstance(outcomes, list):
        raise ValueError("Missing requirement outcomes.")
    selected = [row for row in inventory if row["node_id"] in assigned]
    if len(outcomes) != len(selected):
        raise ValueError("Missing or duplicate requirement outcomes.")
    result = []
    for binding, outcome in zip(selected, outcomes, strict=True):
        if (
            not isinstance(outcome, dict)
            or set(outcome) != {"node_id", "reports"}
            or outcome["node_id"] != binding["node_id"]
        ):
            raise ValueError("Ambiguous requirement outcome assignment.")
        reports = outcome["reports"]
        if not isinstance(reports, list) or any(
            not isinstance(report, dict)
            or set(report) != {"phase", "outcome", "expected_failure", "subtest"}
            or report["phase"] not in {"setup", "call", "teardown"}
            or report["outcome"] not in {"passed", "failed", "skipped"}
            or type(report["expected_failure"]) is not bool
            or type(report["subtest"]) is not bool
            for report in reports
        ):
            raise ValueError("Invalid requirement phase evidence.")
        terminal = [report for report in reports if not report["subtest"]]
        passed = [report["phase"] for report in terminal] == ["setup", "call", "teardown"] and all(
            report["outcome"] == "passed" and not report["expected_failure"] for report in reports
        )
        result.append({**binding, "observation": "passed" if passed else "not-passed"})
    return result
