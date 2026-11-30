"""Read the small, portable preferences used by an explicitly selected Project."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.source_graph import Snapshot, SourceGraph
from plaineda.core.values import Units
from plaineda.core.workspace import Workspace

SCHEMA = "plaineda/project/1"


@dataclass(frozen=True)
class Project:
    """Operation preferences for a Project, independent of Workspace storage."""

    path: Path
    name: str
    units: str | None = None
    accuracy: int | None = None
    schematic: str | None = None
    board: str | None = None
    snapshot: Snapshot | None = field(default=None, compare=False, repr=False, kw_only=True)

    def resolve_path(self, raw: str) -> Path:
        candidate = Path(raw)
        return candidate if candidate.is_absolute() else (self.path.parent / candidate).resolve()


def load_project(path: Path, graph: SourceGraph | None = None) -> Project:
    """Load one explicitly selected Project TOML file without discovering a Project."""
    graph = graph if graph is not None else SourceGraph()
    selected = graph.physical(path)
    if not selected.is_file():
        raise PlainEDAError(
            "PROJECT_FILE_REQUIRED",
            "Select an existing Project TOML file with --project.",
            str(selected),
        )
    try:
        selected, parsed, snapshot = _read_project_document(path, graph)
    except PlainEDAError as exc:
        if exc.diagnostic.code != "INVALID_TOML":
            raise
        raise PlainEDAError(
            "PROJECT_READ_FAILED", exc.diagnostic.message, exc.diagnostic.location
        ) from exc
    except (OSError, tomllib.TOMLDecodeError, UnicodeError, ValueError) as exc:
        raise PlainEDAError(
            "PROJECT_READ_FAILED", f"Cannot read Project TOML: {exc}", str(selected)
        ) from exc

    return replace(_project(selected, parsed), snapshot=snapshot)


def project_at_root(path: Path, graph: SourceGraph) -> Project | None:
    """Recognize a Project family declaration in the selected manifest's guarded TOML."""
    try:
        selected, parsed, snapshot = _read_project_document(path, graph)
    except PlainEDAError:
        raise
    except ValueError as exc:
        raise PlainEDAError("INVALID_TOML", str(exc), str(path)) from exc
    schema = parsed.get("schema")
    if isinstance(schema, str) and schema.startswith("plaineda/project/"):
        return replace(_project(selected, parsed), snapshot=snapshot)
    return None


def preference_snapshot(
    project: Project | None, *, unit: str | None, accuracy: int | None
) -> Snapshot | None:
    """Return the selected Project guard when any grid dimension consults it."""
    if project is None or (unit is not None and accuracy is not None):
        return None
    return project.snapshot


def _read_project_document(
    path: Path,
    graph: SourceGraph,
) -> tuple[Path, dict[str, object], Snapshot]:
    selected = graph.physical(path)
    with graph.scope() as scope:
        document = graph.resolve_table(path)
        selected = graph.owner(document, selected)
        parsed: dict[str, object] = dict(document.entries)
        if document.get("schema") == SCHEMA and any(
            edge.relationship == "compose" for edge in scope.edges
        ):
            raise PlainEDAError(
                "COMPOSITION_SCOPE_UNSUPPORTED",
                "A Project selects a complete declaration through a Ref, without composition.",
                str(selected),
            )
    snapshot = graph.snapshot(scope)
    return selected, parsed, snapshot


def _project(selected: Path, parsed: dict[str, object]) -> Project:
    required = {"schema", "name"}
    allowed = required | {"units", "accuracy", "schematic", "board"}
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
    if units is not None and (not isinstance(units, str) or not units.strip()):
        raise PlainEDAError(
            "PROJECT_UNITS_INVALID", "Project units must be nonempty text.", str(selected)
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

    schematic = parsed.get("schematic")
    board = parsed.get("board")
    for field_name, raw_path in (("schematic", schematic), ("board", board)):
        if raw_path is not None and (
            not isinstance(raw_path, str)
            or not raw_path.strip()
            or any(ord(character) < 32 or ord(character) == 127 for character in raw_path)
        ):
            raise PlainEDAError(
                "PROJECT_SOURCE_PATH_INVALID",
                f"Project {field_name} path must be a nonempty single-line string.",
                str(selected),
            )
        if isinstance(raw_path, str):
            candidate = Path(raw_path)
            if candidate.anchor and not candidate.is_absolute():
                raise PlainEDAError(
                    "PROJECT_SOURCE_PATH_INVALID",
                    f"Project {field_name} path must be relative or fully absolute.",
                    str(selected),
                )

    return Project(
        selected,
        name.strip(),
        units,
        accuracy,
        schematic if isinstance(schematic, str) else None,
        board if isinstance(board, str) else None,
    )


def resolve_project(explicit: Path | None, workspace: Workspace | None) -> Project | None:
    """Resolve an explicit Project or the sole top-level Workspace Project file.

    Project files are discovered only inside the resolved Workspace's configured
    project directory. A missing directory or no TOML files means standalone
    operation; multiple files are an ambiguity that the operator must resolve.
    """
    if explicit is not None:
        return load_project(explicit)
    if workspace is None:
        return None
    raw_directory = workspace.root / workspace.paths.project
    curr = raw_directory
    while True:
        if curr.is_symlink() or curr.is_junction():
            raise PlainEDAError(
                "PROJECT_DIRECTORY_INVALID",
                "Workspace Project location must be a regular directory.",
                str(raw_directory),
            )
        if curr == workspace.root or curr.parent == curr:
            break
        curr = curr.parent
    directory = raw_directory.resolve()
    if not directory.is_relative_to(workspace.root.resolve()):
        raise PlainEDAError(
            "PROJECT_PATH_INVALID", "Workspace Project path escapes the Workspace.", str(directory)
        )
    if not raw_directory.exists():
        return None
    if directory.is_symlink() or directory.is_junction() or not directory.is_dir():
        raise PlainEDAError(
            "PROJECT_DIRECTORY_INVALID",
            "Workspace Project location must be a regular directory.",
            str(directory),
        )
    try:
        candidates: list[Path] = sorted(
            [
                path
                for path in raw_directory.iterdir()
                if path.suffix.casefold() == ".toml"
                and (path.is_file() or path.is_symlink() or path.is_junction())
            ],
            key=lambda path: path.name.casefold(),
        )
    except OSError as exc:
        raise PlainEDAError(
            "PROJECT_READ_FAILED", f"Cannot list Workspace Projects: {exc}", str(directory)
        ) from exc
    if not candidates:
        return None
    if len(candidates) > 1:
        names = ", ".join(path.name for path in candidates)
        raise PlainEDAError(
            "PROJECT_SELECTION_AMBIGUOUS",
            f"Workspace contains multiple top-level Project TOML files: {names}.",
            str(directory),
            "Select one explicitly with --project PATH.",
        )
    selected = candidates[0]
    if selected.is_symlink() or selected.is_junction():
        raise PlainEDAError(
            "PROJECT_FILE_INVALID", "A discovered Project must be a regular file.", str(selected)
        )
    return load_project(selected)
