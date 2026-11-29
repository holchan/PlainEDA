"""Shared analysis source fields and guarded Board resolution."""

from pathlib import Path
from typing import NoReturn

from plaineda.board import model as board_model
from plaineda.board import source as board_source
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, freeze, table
from plaineda.core.source_graph import SourceGraph

SCHEMA = "plaineda/analysis/1"


def location(path: Path, field: str) -> str:
    return f"{path}:{field}"


def fail(code: str, message: str, path: Path, field: str, remedy: str = "") -> NoReturn:
    raise PlainEDAError(code, message, location(path, field), remedy)


def fields(document: Table, allowed: frozenset[str], path: Path, prefix: str = "") -> None:
    extra = sorted({key for key, _ in document.entries} - allowed)
    if extra:
        field = f"{prefix}.{extra[0]}" if prefix else extra[0]
        fail(
            "UNKNOWN_AUTHORED_FIELD",
            f"Unknown authored field {field!r}.",
            path,
            field,
            "Remove the unknown field or use a field from the selected analysis source reference.",
        )


def required(document: Table, name: str, path: Path, prefix: str = "") -> Value:
    value = document.get(name)
    if value is None:
        field = f"{prefix}.{name}" if prefix else name
        fail(
            "MISSING_FIELD",
            f"Required field {field!r} is missing.",
            path,
            field,
            "Add the required field with a value that matches this source contract.",
        )
    return value


def text(value: Value, path: Path, field: str) -> str:
    if not isinstance(value, str):
        fail("EXPECTED_TEXT", "Expected authored text.", path, field)
    return value


def _board_path(locator: str, path: Path, graph: SourceGraph) -> Path:
    """Resolve the explicit Board reference without inferring folder ownership."""
    try:
        target = graph.locator(locator, path)
    except PlainEDAError as error:
        diagnostic = error.diagnostic
        raise PlainEDAError(
            diagnostic.code,
            diagnostic.message,
            location(path, "board"),
            diagnostic.remedy or "Use a relative Board source locator.",
        ) from error
    if target.is_dir():
        target = target / "board.toml"
    if target.suffix.casefold() != ".toml":
        fail(
            "BOARD_SOURCE_REQUIRED",
            "The board field must name a Board TOML source or package directory.",
            path,
            "board",
            "Select a relative board.toml source.",
        )
    return target


def load_board(locator: str, path: Path, graph: SourceGraph) -> tuple[Path, board_model.Board]:
    board_path = _board_path(locator, path, graph)
    graph.record(str(path), str(board_path), "ref")
    try:
        resolved = board_source.load(board_path, graph)
    except PlainEDAError as error:
        diagnostic = error.diagnostic
        raise PlainEDAError(
            diagnostic.code,
            diagnostic.message,
            location(path, "board"),
            diagnostic.remedy or "Repair the referenced Board source closure.",
        ) from error
    return board_path, resolved.value


def readiness_issue(path: Path, code: str, field: str, message: str, remedy: str) -> Table:
    return table(
        freeze(
            {"code": code, "location": location(path, field), "message": message, "remedy": remedy}
        )
    )
