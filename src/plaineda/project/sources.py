"""Acquire declared Project relationships through their domain source codecs."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from plaineda.board import source as board_source
from plaineda.board.model import Board
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.project import Project, load_project
from plaineda.core.source_graph import Snapshot, SourceGraph
from plaineda.schematic import source as schematic_source
from plaineda.schematic.model import Schematic


@dataclass(frozen=True)
class ProjectSources:
    project: Project
    schematic: Schematic | None
    board: Board | None
    schematic_path: Path | None
    board_path: Path | None
    snapshot: Snapshot


def load(path: Path, graph: SourceGraph | None = None) -> ProjectSources:
    """Read a Project and its declared closure without comparing the designs."""
    graph = graph if graph is not None else SourceGraph()
    return read(load_project(path, graph), graph)


def read(project: Project, graph: SourceGraph) -> ProjectSources:
    """Read optional children on the caller's graph, retaining declaration owners."""
    with graph.scope() as scope:
        if project.snapshot is not None:
            project.snapshot.verify()
            for binding in project.snapshot.path_bindings:
                graph.physical(binding.alias)
            for item in project.snapshot.inputs:
                graph.observe(item.path, allow_absent=item.digest == "absent")
            for edge in project.snapshot.edges:
                graph.record(edge.owner, edge.target, edge.relationship)
        else:
            graph.observe(project.path)

        def child_path(locator: str | None) -> Path | None:
            if locator is None:
                return None
            if graph.portable and Path(locator).is_absolute():
                raise PlainEDAError(
                    "PROJECT_PATH_NOT_PORTABLE",
                    "Portable validation requires relative schematic and board paths.",
                    str(project.path),
                )
            selected = graph.locator(locator, project.path)
            graph.record(str(project.path), str(selected), "ref")
            return selected

        schematic_path = child_path(project.schematic)
        board_path = child_path(project.board)
        schematic = (
            schematic_source.load(schematic_path, graph).value
            if schematic_path is not None
            else None
        )
        board = board_source.load(board_path, graph).value if board_path is not None else None
    snapshot = graph.snapshot(scope)
    if project.snapshot is not None:
        project.snapshot.verify_consistent(snapshot)
    return ProjectSources(project, schematic, board, schematic_path, board_path, snapshot)
