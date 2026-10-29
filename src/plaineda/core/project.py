"""Read the small, portable preferences used by an explicitly selected Project."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units

SCHEMA = "plaineda/project/1"


@dataclass(frozen=True)
class Project:
    """Operation preferences for a Project, independent of Workspace storage."""

    path: Path
    name: str
    units: str | None = None
    accuracy: int | None = None


def load_project(path: Path) -> Project:
    """Load one explicitly selected Project TOML file without discovering a Project."""
    selected = path.resolve()
    if not selected.is_file():
        raise PlainEDAError(
            "PROJECT_FILE_REQUIRED",
            "Select an existing Project TOML file with --project.",
            str(selected),
        )
    try:
        parsed = tomllib.loads(selected.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise PlainEDAError(
            "PROJECT_READ_FAILED", f"Cannot read Project TOML: {exc}", str(selected)
        ) from exc

    required = {"schema", "name"}
    allowed = required | {"units", "accuracy"}
    missing = sorted(required - parsed.keys())
    unknown = sorted(parsed.keys() - allowed)
    if missing or unknown:
        raise PlainEDAError(
            "PROJECT_FIELDS_INVALID",
            f"Invalid Project fields; missing={missing}, unknown={unknown}.",
            str(selected),
        )
    if parsed["schema"] != SCHEMA:
        raise PlainEDAError(
            "PROJECT_SCHEMA_UNSUPPORTED",
            f"Unsupported Project schema: {parsed['schema']!r}.",
            str(selected),
        )
    name = parsed["name"]
    if (
        not isinstance(name, str)
        or not name.strip()
        or any(ord(character) < 32 or ord(character) == 127 for character in name)
    ):
        raise PlainEDAError(
            "PROJECT_NAME_INVALID", "Project name must be a nonempty single line.", str(selected)
        )

    units = parsed.get("units")
    accuracy = parsed.get("accuracy")
    if units is not None and not isinstance(units, str):
        raise PlainEDAError(
            "PROJECT_UNITS_INVALID", "Project units must be text.", str(selected)
        )
    if accuracy is not None and type(accuracy) is not int:
        raise PlainEDAError(
            "PROJECT_ACCURACY_INVALID", "Project accuracy must be an integer.", str(selected)
        )
    if units is not None or accuracy is not None:
        try:
            Units(units or "mm", accuracy if accuracy is not None else 4)
        except PlainEDAError as exc:
            raise PlainEDAError(exc.diagnostic.code, exc.diagnostic.message, str(selected)) from exc

    return Project(selected, name.strip(), units, accuracy)
