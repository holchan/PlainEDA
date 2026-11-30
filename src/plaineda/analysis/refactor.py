"""Bind explicitly selected grouped DC net literals to Board declarations."""

from pathlib import Path

from plaineda.analysis.dc import resolve
from plaineda.board.refactor import net_keys
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, table
from plaineda.core.refactor import Index


def collect(index: Index, path: Path) -> None:
    """Validate a Board-backed grouped study and collect both net selectors."""
    root = index.graph.resolve_table(path)
    sink = root.get("sink")
    if (
        root.get("kind") != "board-dc-drop"
        or root.get("project") is not None
        or not isinstance(sink, Table)
        or sink.get("component") is None
    ):
        raise PlainEDAError(
            "REFACTOR_SOURCE_UNSUPPORTED",
            "Select a Board-backed grouped DC study as an explicit consumer.",
            str(path),
        )
    study = resolve(path, index.graph)
    nets = net_keys(index, study.board_path)
    sink = table(study.document.require("sink"))
    for polarity in ("positive", "negative"):
        selector = sink.get(polarity)
        if isinstance(selector, Table):
            name = selector.get("net")
            if isinstance(name, str):
                index.use(nets[name], selector, "net")
