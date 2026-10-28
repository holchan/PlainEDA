"""Require a reviewed runtime-independent reason for each production assertion."""

from __future__ import annotations

import ast
import hashlib
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Scope:
    file: str
    name: str
    sha256: str
    expressions: tuple[str, ...]


def inventory(root: Path = ROOT) -> tuple[Scope, ...]:
    result: list[Scope] = []
    for path in sorted((root / "src").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        scopes: dict[ast.AST, tuple[str, list[ast.Assert]]] = {}
        assertions = sorted(
            (node for node in ast.walk(tree) if isinstance(node, ast.Assert)),
            key=lambda node: node.lineno,
        )
        for assertion in assertions:
            node: ast.AST = assertion
            name: list[str] = []
            owner: ast.AST = tree
            while node in parents:
                node = parents[node]
                if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                    if not name:
                        owner = node
                    name.insert(0, node.name)
            scope_name = ".".join(name) or "<module>"
            scopes.setdefault(owner, (scope_name, []))[1].append(assertion)
        for node, (name, rows) in scopes.items():
            result.append(
                Scope(
                    path.relative_to(root).as_posix(),
                    name,
                    hashlib.sha256(ast.dump(node).encode("utf-8")).hexdigest(),
                    tuple(ast.unparse(row.test) for row in rows),
                )
            )
    return tuple(result)


def check(root: Path = ROOT) -> list[str]:
    catalog = root / "tools/catalog/assertions.toml"
    try:
        data = tomllib.loads(catalog.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return [f"Assertion review catalog is unavailable: {error}"]
    if data.get("schema") != "plaineda/assertion-review/1":
        return ["Unknown assertion review schema."]
    reviews: dict[tuple[str, str], dict[str, object]] = {}
    errors: list[str] = []
    for row in data.get("scopes", []):
        key = (row.get("file", ""), row.get("scope", ""))
        if key in reviews:
            errors.append(f"Duplicate assertion review: {key}")
        if row.get("kind") not in {"A", "D"} or not row.get("reason"):
            errors.append(f"Assertion needs an A/D classification and proof rationale: {key}")
        reviews[key] = row
    for scope in inventory(root):
        key = scope.file, scope.name
        row = reviews.pop(key, None)
        if row is None:
            errors.append(f"Unreviewed production assertion: {key}")
        elif row.get("sha256") != scope.sha256 or row.get("expressions") != list(scope.expressions):
            errors.append(f"Assertion scope changed; review its runtime proof again: {key}")
    errors.extend(f"Obsolete assertion review: {key}" for key in sorted(reviews))
    return errors


if __name__ == "__main__":
    failures = check()
    for failure in failures:
        print(failure)
    raise SystemExit(bool(failures))
