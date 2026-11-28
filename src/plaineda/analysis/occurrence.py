"""Logical occurrence contacts over a validated, captured Project."""

from dataclasses import replace
from pathlib import Path
from typing import NoReturn

from plaineda.analysis.model import BoardContact
from plaineda.application import CapturedProject, capture_project
from plaineda.core.composition import lookup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, canonical_json, sequence, table
from plaineda.core.provenance import Provenance, explain
from plaineda.core.source_graph import SourceGraph
from plaineda.schematic import hierarchy
from plaineda.schematic.model import primitive_for, symbol_for
from plaineda.symbol.model import select_mapping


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
    from plaineda.analysis.application import resolve_contacts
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
    symbol_prefix = (
        (*page_prefix, f"symbols[id={canonical_json(symbol.id)}]")
        if symbol in page.symbols
        else (f"symbols[id={canonical_json(symbol.id)}]",)
    )
    if not isinstance(instance.definition, str):
        symbol_prefix = (*instance_prefix, "definition")

    def sch_origin(parts: tuple[str, ...]) -> tuple[Provenance, ...]:
        return explain(graph, raw, parts, sch_path)

    symbol_origins = sch_origin(symbol_prefix)
    instance_symbol_source = False
    if isinstance(instance.definition, str):
        definition_origins = sch_origin((*instance_prefix, "definition"))
        authored_symbol = next(
            (
                origin
                for origin in reversed(definition_origins)
                if origin.source
                and isinstance(lookup(graph.document(Path(origin.source)), origin.field), Table)
            ),
            None,
        )
        if authored_symbol is not None:
            symbol_origins = (authored_symbol,)
            instance_symbol_source = True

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
        if (
            terminal.excluded
            or not terminal.number
            or terminal.no_connect
            or not (terminal.physical or terminal.global_)
        ):
            fail(
                "CONTACT_NOT_CONNECTED",
                "The terminal is excluded, unmapped or no-connect.",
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
        occ_pin = (
            next((p for p in override.pins if p.pin == pin.id and p.member is None), None)
            if override
            else None
        )
        inst_pin = next((p for p in instance.pins if p.pin == pin.id), None)
        if occ_pin is not None and occ_pin.number is not None and override:
            origins.extend(
                sch_origin(
                    (*override_prefix, f"pins[index={override.pins.index(occ_pin)}]", "number")
                )
            )
        elif inst_pin is not None and inst_pin.number is not None:
            origins.extend(
                sch_origin(
                    (*instance_prefix, f"pins[index={instance.pins.index(inst_pin)}]", "number")
                )
            )
        else:
            mapping = select_mapping(symbol, instance.unit, instance.device)
            for origin in symbol_origins:
                if not origin.source:
                    continue
                owner = Path(origin.source)
                definition = table(lookup(graph.document(owner), origin.field))
                for i, item in enumerate(sequence(definition.get("mappings", ()))):
                    m = table(item)
                    if (
                        mapping is None
                        or m.get("unit") != mapping.unit
                        or m.get("designator", "") != mapping.designator
                    ):
                        continue
                    for j, number in enumerate(sequence(m.get("numbers", ()))):
                        if table(number).get("position") == pin.position:
                            mapping_path = (
                                f"mappings[index={i}]",
                                f"numbers[index={j}]",
                                "number",
                            )
                            if instance_symbol_source:
                                origins.extend(
                                    sch_origin((*instance_prefix, "definition", *mapping_path))
                                )
                            else:
                                origins.extend(
                                    explain(
                                        graph,
                                        graph.document(owner),
                                        (*origin.field, *mapping_path),
                                        owner,
                                    )
                                )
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
