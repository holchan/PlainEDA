"""Logical occurrence contacts over a validated, captured Project."""

from dataclasses import replace
from pathlib import Path
from typing import NoReturn

from plaineda.analysis.contacts import resolve_contacts
from plaineda.analysis.model import BoardContact
from plaineda.application import CapturedProject, capture_project
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, canonical_json
from plaineda.core.provenance import Provenance, explain
from plaineda.core.source_graph import SourceGraph
from plaineda.schematic import hierarchy
from plaineda.schematic.model import primitive_for, symbol_for
from plaineda.schematic.terminal_provenance import number_origins


def fail(code: str, message: str, path: Path, field: str) -> NoReturn:
    raise PlainEDAError(
        code,
        message,
        f"{path}:{field}",
        "Inspect the Schematic occurrence_overrides and resolved Symbol pin IDs.",
    )


def project(locator: str, path: Path, graph: SourceGraph) -> CapturedProject:
    try:
        target = graph.locator(locator, path)
    except PlainEDAError as error:
        d = error.diagnostic
        raise PlainEDAError(
            d.code,
            d.message,
            f"{path}:project",
            d.remedy or "Use a relative Project locator for portable validation.",
        ) from error
    graph.record(str(path), str(target), "ref")
    return capture_project(target, graph)


def select_path(value: Value, path: Path) -> tuple[str, ...]:
    if (
        not isinstance(value, tuple)
        or len(value) < 2
        or len(value) % 2
        or any(
            not isinstance(item, str) or not item.strip() or not item.isprintable()
            for item in value
        )
    ):
        fail(
            "CONTACT_OCCURRENCE_INVALID",
            "Use a full array of Page IDs and instance keys.",
            path,
            "sink.occurrence",
        )
    return tuple(str(item) for item in value)


def contacts(
    row: Table,
    path: Path,
    graph: SourceGraph,
    captured: CapturedProject,
    occurrence: tuple[str, ...],
) -> tuple[BoardContact, BoardContact]:
    # Reuse the physical contact and polarity checks after logical resolution.
    from plaineda.board.validation import pin_selector_map

    schematic = captured.schematic
    instance = hierarchy.occurrence_paths(schematic).get(occurrence)
    if instance is None:
        fail(
            "CONTACT_OCCURRENCE_UNKNOWN",
            "No occurrence has this complete path.",
            path,
            "sink.occurrence",
        )
    if not primitive_for(instance, schematic):
        fail(
            "CONTACT_OCCURRENCE_NOT_PRIMITIVE",
            "Select a primitive leaf, not a block.",
            path,
            "sink.occurrence",
        )
    symbol = symbol_for(instance, schematic.instance_definitions(instance))
    view = next(
        v for u in symbol.units if u.id == instance.unit for v in u.views if v.name == instance.view
    )
    refdes = dict(captured.occurrence_references)[occurrence]
    selected: list[tuple[str, str, tuple[Provenance, ...]]] = []
    sch_path = captured.schematic_path
    raw = graph.document(sch_path)
    page = next(p for p in schematic.pages if p.id == occurrence[-2])
    page_prefix = (f"pages[id={canonical_json(page.id)}]",)
    instance_prefix = (*page_prefix, f"instances[index={page.instances.index(instance)}]")
    override = next((o for o in schematic.occurrence_overrides if o.path == occurrence), None)
    override_prefix = (
        (f"occurrence_overrides[index={schematic.occurrence_overrides.index(override)}]",)
        if override
        else ()
    )

    def sch_origin(parts: tuple[str, ...]) -> tuple[Provenance, ...]:
        return explain(graph, raw, parts, sch_path)

    for side in ("positive", "negative"):
        pin_id = row.require(side)
        pin = next((p for p in view.pins if p.id == pin_id), None)
        if pin is None:
            fail(
                "CONTACT_PIN_UNKNOWN",
                f"Unknown scalar Symbol pin ID {pin_id!r}.",
                path,
                "sink." + side,
            )
        if pin.bus:
            fail(
                "CONTACT_PIN_UNSUPPORTED",
                "Bus pins cannot select scalar contacts.",
                path,
                "sink." + side,
            )
        matches = [
            (net, p)
            for net in captured.connectivity.nets
            for p in net.pins
            if p.occurrence == occurrence and p.pin == pin.id
        ]
        if len(matches) != 1:
            fail(
                "CONTACT_NOT_CONNECTED",
                "The logical pin has no unique connected terminal.",
                path,
                "sink." + side,
            )
        net, terminal = matches[0]
        if terminal.excluded or not terminal.number or not (terminal.physical or terminal.global_):
            fail(
                "CONTACT_NOT_CONNECTED",
                "The terminal is excluded, unmapped or nonphysical.",
                path,
                "sink." + side,
            )
        contact = f"{refdes}.{terminal.number}"
        board_net = next((n for n in captured.board.logical.nets if contact in n.pins), None)
        if board_net is None or not any(
            board_net.name.casefold() == n.casefold()
            for n in (*net.names, *net.global_names, net.id)
        ):
            fail(
                "CONTACT_NOT_CONNECTED",
                "The terminal has no validated Board net membership.",
                path,
                "sink." + side,
            )
        origins = list(
            sch_origin(
                (*override_prefix, "reference")
                if override and override.reference is not None
                else (*instance_prefix, "reference")
            )
        )
        origins.extend(number_origins(graph, sch_path, schematic, occurrence, pin.id))
        origins.extend(
            explain(
                graph,
                graph.document(captured.board_path),
                ("logical", f"nets[name={canonical_json(board_net.name)}]", "pins"),
                captured.board_path,
            )
        )
        selected.append((pin.id, contact, tuple(origins)))
    physical = Table(
        tuple(sorted((side, selected[i][1]) for i, side in enumerate(("positive", "negative"))))
    )
    resolved = resolve_contacts(
        physical,
        path,
        "sink",
        captured.board,
        pin_selector_map(captured.board),
        {n.name: tuple(n.pins) for n in captured.board.logical.nets},
    )
    return (
        replace(resolved[0], logical_pin=selected[0][0], origins=selected[0][2]),
        replace(resolved[1], logical_pin=selected[1][0], origins=selected[1][2]),
    )
