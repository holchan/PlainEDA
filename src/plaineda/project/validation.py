"""Locate the declarations contributing to a matched Project net mismatch."""

from pathlib import Path

from plaineda.core.composition import lookup
from plaineda.core.document import Table, canonical_json
from plaineda.core.provenance import Provenance, explain
from plaineda.core.source_graph import SourceGraph
from plaineda.schematic.hierarchy import FlatConnectivity
from plaineda.schematic.model import Schematic
from plaineda.schematic.terminal_provenance import number_origins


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
