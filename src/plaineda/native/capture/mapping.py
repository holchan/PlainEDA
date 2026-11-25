"""Map logical Symbol parts to private Capture render cells and physical devices."""

from __future__ import annotations

from dataclasses import dataclass

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, sequence, table
from plaineda.symbol.model import PhysicalMapping, Symbol, Unit, select_mapping, view_data


def validate_device_numbering(numbering: int, designators: tuple[str, ...]) -> None:
    """Reject package numbering states the reader cannot reconstruct unambiguously."""
    if type(numbering) is not int or numbering not in {0, 1, 2}:
        raise PlainEDAError(
            "CAPTURE_DEVICE_NUMBERING_UNSUPPORTED",
            "Capture package device numbering uses an uncharacterized enumeration.",
            str(numbering),
        )
    if len(designators) > 1 and numbering == 2 and any(not value for value in designators):
        raise PlainEDAError(
            "CAPTURE_DEVICE_NUMBERING_UNSUPPORTED",
            "Multipart package numbering needs explicit designators or a characterized mode.",
            ", ".join(str(index + 1) for index, value in enumerate(designators) if not value),
        )
    if len(designators) > 1 and numbering in {0, 1}:
        effective = tuple(
            value or default_designator(index, len(designators), numbering)
            for index, value in enumerate(designators)
        )
        if len(set(effective)) != len(effective):
            raise PlainEDAError(
                "CAPTURE_DEVICE_NUMBERING_UNSUPPORTED",
                "Defaulted and explicit device designators must identify distinct physical parts.",
                ", ".join(effective),
            )


def default_designator(index: int, count: int, numbering: int) -> str:
    if count == 1:
        validate_device_numbering(numbering, ("",))
        return ""
    if numbering == 1:
        # Capture's alphabetic device numbering continues A..Z, AA..AZ, ... .
        result = ""
        value = index + 1
        while value:
            value, digit = divmod(value - 1, 26)
            result = chr(65 + digit) + result
        return result
    if numbering == 0:
        return str(index + 1)
    raise PlainEDAError(
        "CAPTURE_DEVICE_NUMBERING_UNSUPPORTED",
        "Multipart devices require alphabetic or numeric numbering.",
    )


def render_state(unit: Unit) -> tuple[Table, ...]:
    """A shared cell is a rendering fact; local source selectors do not distinguish it."""
    result: list[Table] = []
    for view in unit.views:
        row = view_data(view)
        for field in ("pins", "graphics", "labels"):
            row = row.with_field(
                field, tuple(table(item).without("id") for item in sequence(row.require(field)))
            )
        if row.get("groups") is not None:
            row = row.with_field(
                "groups",
                tuple(
                    table(group)
                    .without("id")
                    .with_field(
                        "graphics",
                        tuple(
                            table(item).without("id")
                            for item in sequence(table(group).require("graphics"))
                        ),
                    )
                    for group in sequence(row.require("groups"))
                ),
            )
        row = row.with_field(
            "images",
            tuple(
                table(image)
                .without("id")
                .with_field("asset", table(table(image).require("asset")).without("ref"))
                for image in sequence(row.require("images"))
            ),
        )
        result.append(row)
    return tuple(result)


@dataclass(frozen=True)
class Cell:
    name: str
    unit: Unit
    mappings: tuple[PhysicalMapping, ...]


def cells(symbol: Symbol) -> tuple[Cell, ...]:
    """Derive native cell sharing without making CellName an authored identity."""
    groups: list[list[Unit]] = []
    for unit in symbol.units:
        group = next(
            (
                group
                for group in groups
                if symbol.homogeneous and render_state(group[0]) == render_state(unit)
            ),
            None,
        )
        if group is None:
            groups.append([unit])
        else:
            group.append(unit)
    return tuple(
        Cell(
            symbol.name if len(groups) == 1 else f"{symbol.name}_{index + 1}",
            group[0],
            tuple(mapping for mapping in symbol.mappings if mapping.unit in {u.id for u in group})
            or (PhysicalMapping(group[0].id),),
        )
        for index, group in enumerate(groups)
    )


def cell_for(symbol: Symbol, unit: str) -> Cell:
    for cell in cells(symbol):
        if cell.unit.id == unit or any(mapping.unit == unit for mapping in cell.mappings):
            return cell
    # A logical part without an explicit physical mapping still belongs to its render group.
    selected = next((part for part in symbol.units if part.id == unit), None)
    if selected is not None:
        return next(
            cell for cell in cells(symbol) if render_state(cell.unit) == render_state(selected)
        )
    raise PlainEDAError("REFERENCE_NOT_FOUND", "Unknown logical Symbol part.", unit)


def unit_for_device(symbol: Symbol, designator: str) -> Unit:
    if not symbol.mappings and len(symbol.units) == 1:
        return symbol.units[0]
    physical = tuple(mapping for cell in cells(symbol) for mapping in cell.mappings)
    mappings = [
        mapping
        for index, mapping in enumerate(physical)
        if (mapping.designator or default_designator(index, len(physical), symbol.numbering))
        == designator
    ]
    if len(mappings) == 1:
        return next(unit for unit in symbol.units if unit.id == mappings[0].unit)
    # A one-Unit Symbol may omit a physical mapping entirely. Once mappings
    # exist, however, an unknown native designator cannot safely select that
    # Unit by fallback: it may be a stale or foreign device reference.
    raise PlainEDAError(
        "REFERENCE_AMBIGUOUS", "The physical device does not select one logical part.", designator
    )


def device_for(symbol: Symbol, unit: str, selected: str = "") -> str:
    """The selected logical Unit determines an omitted native device designator."""
    mapping = select_mapping(symbol, unit, selected)
    if mapping is None:
        return selected
    physical = tuple(mapping for cell in cells(symbol) for mapping in cell.mappings)
    for index, candidate in enumerate(physical):
        if candidate is mapping:
            return mapping.designator or default_designator(index, len(physical), symbol.numbering)
    raise PlainEDAError(
        "INVALID_PHYSICAL_MAPPING", "The selected mapping is absent from its render cell.", unit
    )


def native_device_for(symbol: Symbol, unit: str, selected: str = "") -> str:
    """Encode a package mapping as Capture's internal device slot for numbering 0/1."""
    mapping = select_mapping(symbol, unit, selected)
    if mapping is None:
        return selected
    physical = tuple(mapping for cell in cells(symbol) for mapping in cell.mappings)
    for index, candidate in enumerate(physical):
        if candidate is mapping:
            if symbol.numbering == 0:
                return str(-(index + 1))
            if mapping.designator:
                return mapping.designator
            return default_designator(index, len(physical), symbol.numbering)
    raise PlainEDAError(
        "INVALID_PHYSICAL_MAPPING", "The selected mapping is absent from its render cell.", unit
    )


def mapping_for_native_device(symbol: Symbol, selector: str) -> PhysicalMapping:
    """Resolve Capture's negative package slot without treating it as a designator."""
    if symbol.numbering != 0:
        raise PlainEDAError(
            "CAPTURE_DEVICE_NUMBERING_UNSUPPORTED",
            "Native negative device slots are characterized for numeric package numbering only.",
            str(symbol.numbering),
        )
    try:
        native_index = int(selector)
    except ValueError as exc:
        raise PlainEDAError(
            "REFERENCE_AMBIGUOUS",
            "The native package slot does not select a physical part.",
            selector,
        ) from exc
    if str(native_index) != selector or native_index >= 0:
        raise PlainEDAError(
            "REFERENCE_AMBIGUOUS",
            "The native package slot does not select a physical part.",
            selector,
        )
    physical = tuple(mapping for cell in cells(symbol) for mapping in cell.mappings)
    index = -native_index - 1
    if index >= len(physical):
        raise PlainEDAError(
            "REFERENCE_AMBIGUOUS",
            "The native package slot does not select a physical part.",
            selector,
        )
    return physical[index]


def resolve_native_device(symbol: Symbol, selector: str) -> tuple[PhysicalMapping, str]:
    """Decode Capture's negative package slot to its physical mapping and semantic designator."""
    mapping = mapping_for_native_device(symbol, selector)
    physical = tuple(item for cell in cells(symbol) for item in cell.mappings)
    index = next(index for index, candidate in enumerate(physical) if candidate is mapping)
    semantic = mapping.designator or default_designator(index, len(physical), symbol.numbering)
    return mapping, semantic
