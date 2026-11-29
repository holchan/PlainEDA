"""Validate requirement-to-test references without importing host/native test code."""

from __future__ import annotations

import ast
import re
import tomllib
from pathlib import Path

from requirement_witnesses import static_errors

ROOT = Path(__file__).resolve().parents[1]


def check(root: Path = ROOT) -> list[str]:
    """Mapped tests must exist; mapping alone never establishes conformance."""
    path = root / "tests/contracts/requirements.toml"
    registry = tomllib.loads(path.read_text(encoding="utf-8"))
    errors: list[str] = []
    seen: set[str] = set()
    for requirement in registry["requirements"]:
        identity = requirement["id"]
        if identity in seen:
            errors.append(f"Duplicate requirement: {identity}")
        seen.add(identity)
        references = requirement.get("tests", [])
        if (
            requirement["implementation_test"] != "planned"
            and not references
            and not requirement.get("witnesses")
        ):
            errors.append(f"Mapped requirement has no protecting test: {identity}")
        for reference in references:
            if not re.fullmatch(r"tests(?:\.[A-Za-z_]\w*){4}", reference):
                errors.append(f"Invalid test reference for {identity}: {reference}")
                continue
            *module, class_name, method_name = reference.split(".")
            path = root.joinpath(*module).with_suffix(".py")
            if not path.is_file():
                errors.append(f"Missing protecting test for {identity}: {reference}")
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            found = any(
                isinstance(node, ast.ClassDef)
                and node.name == class_name
                and any(
                    isinstance(member, ast.FunctionDef)
                    and member.name == method_name
                    and member.name.startswith("test_")
                    for member in node.body
                )
                for node in tree.body
            )
            if not found:
                errors.append(f"Missing protecting test for {identity}: {reference}")
    return errors + static_errors(root)


if __name__ == "__main__":
    failures = check()
    for failure in failures:
        print(failure)
    raise SystemExit(bool(failures))
