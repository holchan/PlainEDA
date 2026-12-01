"""Locate the declarations contributing to a matched Project net mismatch."""

from dataclasses import dataclass
from pathlib import Path

from plaineda.core.composition import field_part, lookup
from plaineda.core.document import Table, canonical_json
from plaineda.core.provenance import Provenance, explain
from plaineda.core.source_graph import SourceGraph
from plaineda.schematic.hierarchy import FlatConnectivity
from plaineda.schematic.model import Instance, OccurrenceOverride, Schematic
from plaineda.schematic.terminal_provenance import number_origins
from plaineda.symbol.model import Symbol


@dataclass(frozen=True)
class FootprintSelection:
    """Effective selection and its supplying field in the resolved Schematic."""

    value: str
    occurrence: tuple[str, ...]
    field: tuple[str, ...]


def footprint_selection(
    schematic: Schematic,
    occurrence: tuple[str, ...],
    instance: Instance,
    symbol: Symbol,
    override: OccurrenceOverride | None,
) -> FootprintSelection:
    """Select a nonblank assignment by occurrence, instance, then Symbol precedence."""
    page = next(page for page in schematic.pages if page.id == occurrence[-2])
    page_prefix = (f"pages[id={canonical_json(page.id)}]",)
    instance_prefix = (*page_prefix, f"instances[index={page.instances.index(instance)}]")
    if override is not None:
        for key in ("PCB Footprint", "footprint"):
            raw = override.properties.get(key)
            if isinstance(raw, str) and raw.strip():
                return FootprintSelection(
                    raw.strip(),
                    occurrence,
                    (
                        f"occurrence_overrides[index={schematic.occurrence_overrides.index(override)}]",
                        "properties",
                        canonical_json(key) if " " in key else key,
                    ),
                )
    for key in ("PCB Footprint", "footprint"):
        raw = instance.properties.get(key)
        if isinstance(raw, str) and raw.strip():
            return FootprintSelection(
                raw.strip(),
                occurrence,
                (*instance_prefix, "properties", canonical_json(key) if " " in key else key),
            )
    symbol_prefix = (
        (*page_prefix, f"symbols[id={canonical_json(symbol.id)}]")
        if symbol in page.symbols
        else (f"symbols[id={canonical_json(symbol.id)}]",)
    )
    if not isinstance(instance.definition, str):
        symbol_prefix = (*instance_prefix, "definition")
    return FootprintSelection(symbol.footprint.strip(), occurrence, (*symbol_prefix, "footprint"))


def footprint_mismatch_remedy(
    graph: SourceGraph,
    schematic_path: Path,
    refdes: str,
    selections: tuple[FootprintSelection, ...],
    *,
    board_path: Path | None = None,
    board_value: str = "",
) -> str:
    """Locate the selected assignments through the operation's captured graph."""
    graph.snapshot().verify()
    details: list[str] = []

    def addresses(path: Path, field: tuple[str, ...], value: str) -> str:
        origins = explain(graph, graph.document(path), field, path)
        return "; ".join(
            dict.fromkeys(
                f"{origin.source}:{'.'.join(origin.field)}"
                for origin in origins
                if origin.source
                and origin.field
                and origin.category != "default/derived"
                and isinstance(
                    raw := lookup(graph.document(Path(origin.source)), origin.field), str
                )
                and raw.strip() == value
            )
        )

    for selection in selections:
        address = addresses(schematic_path, selection.field, selection.value)
        details.append(
            f"Schematic {refdes} occurrence {canonical_json(selection.occurrence)} "
            f"selection {canonical_json(selection.value)} from literal field "
            f"{canonical_json(field_part(selection.field[-1])[0])}: "
            f"{address or 'source address unavailable'}."
        )
    if board_path is not None:
        field = ("placement", f"components[refdes={canonical_json(refdes)}]", "footprint")
        address = addresses(board_path, field, board_value)
        details.append(
            f"Board {refdes} footprint {canonical_json(board_value)}: "
            f"{address or 'source address unavailable'}."
        )
        instruction = "Compare and reconcile the effective Schematic selection and Board footprint."
    else:
        instruction = (
            "Reconcile the Schematic Footprint choices across these units "
            "before comparing the Board."
        )
    graph.snapshot().verify()
    return " ".join((instruction, *details))


def _addresses(
    graph: SourceGraph, origins: tuple[Provenance, ...], expected: str
) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            f"{origin.source}:{'.'.join(origin.field)}"
            for origin in origins
            if origin.source
            and origin.field
            and origin.category != "default/derived"
            and lookup(graph.document(Path(origin.source)), origin.field) == expected
        )
    )


def pin_mismatch_remedy(
    graph: SourceGraph,
    schematic: Schematic,
    schematic_path: Path,
    board_path: Path,
    flat: FlatConnectivity,
    references: dict[tuple[str, ...], str],
    net_name: str,
    schematic_members: set[str],
    board_members: set[str],
) -> str:
    """Explain differing members using verified addresses in the captured inputs."""
    graph.snapshot().verify()
    details: list[str] = []
    for net in flat.nets:
        names = (*net.names, *net.global_names) or (net.id,)
        if not any(name.casefold() == net_name.casefold() for name in names):
            continue
        for pin in net.pins:
            member = f"{references.get(pin.occurrence, pin.instance)}.{pin.number}"
            if (
                member not in schematic_members - board_members
                or pin.excluded
                or not pin.number
                or not (pin.physical or pin.global_)
            ):
                continue
            origins = number_origins(graph, schematic_path, schematic, pin.occurrence, pin.pin)
            addresses = _addresses(graph, origins, pin.number)
            if addresses:
                details.append(
                    f"Schematic {member} (occurrence {canonical_json(pin.occurrence)}, "
                    f"logical pin {canonical_json(pin.pin)}) number: {'; '.join(addresses)}."
                )

    # Read the selected net collection's authored order, not the normalized model order.
    origins = explain(graph, graph.document(board_path), ("logical", "nets"), board_path)
    for origin in origins:
        if not origin.source or not origin.field:
            continue
        owner = Path(origin.source)
        document = graph.document(owner)
        rows = lookup(document, origin.field)
        if not isinstance(rows, tuple):
            continue
        for i, row in enumerate(rows):
            if not isinstance(row, Table) or row.get("name") != net_name:
                continue
            pins = row.get("pins")
            if not isinstance(pins, tuple):
                continue
            for j, member in enumerate(pins):
                if not isinstance(member, str) or member not in board_members - schematic_members:
                    continue
                field = (*origin.field[:-1], f"nets[index={i}]", f"pins[index={j}]")
                addresses = _addresses(graph, explain(graph, document, field, owner), member)
                if addresses:
                    details.append(f"Board {member} membership: {'; '.join(addresses)}.")
    graph.snapshot().verify()
    return " ".join(
        (
            "Compare the Schematic number assignments and Board memberships; "
            "either declaration may be intentional.",
            *dict.fromkeys(details),
        )
    )
