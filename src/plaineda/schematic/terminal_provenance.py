"""Attribute scalar terminal numbers through the captured Schematic source graph."""

from pathlib import Path

from plaineda.core.composition import lookup
from plaineda.core.document import Table, canonical_json, sequence, table
from plaineda.core.provenance import Provenance, explain
from plaineda.core.source_graph import SourceGraph
from plaineda.schematic.hierarchy import occurrence_paths
from plaineda.schematic.model import Schematic, symbol_for
from plaineda.symbol.model import select_mapping


def number_origins(
    graph: SourceGraph,
    sch_path: Path,
    schematic: Schematic,
    occurrence: tuple[str, ...],
    pin_id: str,
) -> tuple[Provenance, ...]:
    """Locate the effective scalar number, retaining only its supplying scope."""
    instance = occurrence_paths(schematic).get(occurrence)
    if instance is None:
        return ()
    symbol = symbol_for(instance, schematic.instance_definitions(instance))
    view = next(
        v for u in symbol.units if u.id == instance.unit for v in u.views if v.name == instance.view
    )
    pin = next((p for p in view.pins if p.id == pin_id), None)
    if pin is None or pin.bus:
        return ()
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

    origins: list[Provenance] = []
    occ_pin = (
        next((p for p in override.pins if p.pin == pin.id and p.member is None), None)
        if override
        else None
    )
    inst_pin = next((p for p in instance.pins if p.pin == pin.id), None)
    if occ_pin is not None and occ_pin.number is not None and override:
        origins.extend(
            sch_origin((*override_prefix, f"pins[index={override.pins.index(occ_pin)}]", "number"))
        )
    elif inst_pin is not None and inst_pin.number is not None:
        origins.extend(
            sch_origin((*instance_prefix, f"pins[index={instance.pins.index(inst_pin)}]", "number"))
        )
    else:
        mapping = select_mapping(symbol, instance.unit, instance.device)
        for origin in symbol_origins:
            if not origin.source:
                continue
            owner = Path(origin.source)
            definition = lookup(graph.document(owner), origin.field)
            if not isinstance(definition, Table):
                continue
            for i, item in enumerate(sequence(definition.get("mappings", ()))):
                if mapping is None or i != symbol.mappings.index(mapping):
                    continue
                m = table(item)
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
    return tuple(origins)
