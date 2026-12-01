"""Bounded Board conductor geometry and effective local stackup coverage.

The contact proof and standalone via reading use the same land and bore bounds.
Unsupported geometry withholds confirmation rather than replacing it with a center.
"""

from dataclasses import dataclass, replace
from decimal import Decimal
from typing import cast

from plaineda.board import model as board_model
from plaineda.core.document import canonical_json
from plaineda.core.geometry import Circle, Geometry, Line
from plaineda.footprint.contacts import Pad, Padstack

Box = tuple[Decimal, Decimal, Decimal, Decimal]


@dataclass(frozen=True)
class Metal:
    """Definite and possible bounded planar metal for one inspected Board owner."""

    owner: str
    layer: str
    net: str
    box: Box
    holes: tuple[Box, ...] = ()
    possible_holes: tuple[Box, ...] | None = None
    possible_box: Box | None = None
    stroke_radius: Decimal | None = None
    stroke_axis: int = 0
    coverage: tuple[str, ...] = ()


class CoverageUnavailable(Exception):
    """An unsupported fact and the fields that must be repaired before proof."""

    def __init__(self, reason: str, fields: tuple[str, ...]) -> None:
        super().__init__(reason, fields)
        self.reason = reason
        self.fields = fields


def intersection(first: Box, second: Box) -> Box:
    """Return the closed bounding intersection, including an empty result."""
    return (
        max(first[0], second[0]),
        max(first[1], second[1]),
        min(first[2], second[2]),
        min(first[3], second[3]),
    )


def box_contact(first: Box, second: Box, *, boundary: bool) -> bool:
    """Test strict interior overlap or closed boundary contact."""
    left, bottom, right, top = intersection(first, second)
    if boundary:
        return left <= right and bottom <= top
    return left < right and bottom < top


def subtract(box: Box, hole: Box) -> list[Box]:
    """Tile a rectangular extent after subtracting a positive-area hole."""
    left, bottom, right, top = intersection(box, hole)
    if left >= right or bottom >= top:
        return [box]
    outer_left, outer_bottom, outer_right, outer_top = box
    tiles = (
        (outer_left, outer_bottom, left, outer_top),
        (right, outer_bottom, outer_right, outer_top),
        (left, outer_bottom, right, bottom),
        (left, top, right, outer_top),
    )
    return [tile for tile in tiles if tile[0] < tile[2] and tile[1] < tile[3]]


def rectangle(geometry: Geometry) -> Box | None:
    """Recognize the supported closed axis-aligned rectangle exactly."""
    if isinstance(geometry, Circle):
        return None
    if not geometry.closed or len(geometry.segments) != 4:
        return None
    if any(not isinstance(segment, Line) for segment in geometry.segments):
        return None
    segments = cast(tuple[Line, ...], geometry.segments)
    points = tuple(segment.start for segment in segments)
    left, right = min(point.x for point in points), max(point.x for point in points)
    bottom, top = min(point.y for point in points), max(point.y for point in points)
    corners = {(left, bottom), (left, top), (right, bottom), (right, top)}
    if left == right or bottom == top or {(point.x, point.y) for point in points} != corners:
        return None
    if any(
        segment.start.x != segment.end.x and segment.start.y != segment.end.y
        for segment in segments
    ):
        return None
    if any(
        segment.end != segments[(index + 1) % 4].start for index, segment in enumerate(segments)
    ):
        return None
    return left, bottom, right, top


def centered(anchor: tuple[Decimal, Decimal], width: Decimal, height: Decimal) -> Box:
    """Place an axis-aligned extent at its declared center."""
    x, y = anchor
    return x - width / 2, y - height / 2, x + width / 2, y + height / 2


def metal_pieces(metal: Metal, *, definite: bool) -> tuple[Box, ...]:
    """Subtract the bounded bore/voids while preserving uncertainty."""
    if definite and metal.coverage:
        return ()
    pieces = [metal.box if definite or metal.possible_box is None else metal.possible_box]
    holes = metal.holes if definite or metal.possible_holes is None else metal.possible_holes
    for hole in holes:
        pieces = [piece for current in pieces for piece in subtract(current, hole)]
    # A void can split a single owner into edge-connected tiles. Those tiles
    # remain one conductor, so the graph links them independently below.
    return tuple(pieces)


def coverage_contact(metal: Metal, box: Box) -> bool:
    """Check possible metal contact, including exact round stroke caps."""
    if metal.stroke_radius is not None:
        # Distance from the finite centerline to the rectangle includes round
        # caps exactly, without admitting the bounding box's square corners.
        radius = metal.stroke_radius
        left, bottom, right, top = metal.box
        if metal.stroke_axis == 0:
            bottom = top = (bottom + top) / 2
        else:
            left = right = (left + right) / 2
        dx = max(left - box[2], box[0] - right, Decimal(0))
        dy = max(bottom - box[3], box[1] - top, Decimal(0))
        return dx * dx + dy * dy <= radius * radius
    return any(
        box_contact(piece, box, boundary=True) for piece in metal_pieces(metal, definite=False)
    )


@dataclass(frozen=True)
class LandCoverage:
    """Local layer membership before any cross-layer barrel propagation."""

    layer: str
    stackups: tuple[str, ...]
    fields: tuple[str, ...]
    zones: tuple[int, ...]


def land_coverage(board: board_model.Board, metal: Metal) -> LandCoverage:
    """Check the full supported conductor extent against local layer lists."""
    stacks = {stack.name: stack.layers for stack in board.technology.effective_stackups}
    if "PRIMARY" not in stacks:
        raise CoverageUnavailable("unsupported-stackup", ("technology.stackups",))
    fields: list[str] = []
    applicable: list[str] = []
    zones: list[int] = []
    remaining = [metal.possible_box or metal.box]
    for index, zone in enumerate(board.technology.zones):
        field = f"technology.zones[index={index}]"
        bounds = rectangle(zone.boundary)
        if bounds is not None:
            remaining = [tile for box in remaining for tile in subtract(box, bounds)]
        if bounds is None or coverage_contact(metal, bounds):
            applicable.append(zone.stackup)
            zones.append(index)
        if metal.layer in stacks.get(zone.stackup, ()):
            continue
        if bounds is None or coverage_contact(metal, bounds):
            fields.extend(
                (
                    metal.owner,
                    field + ".boundary",
                    field + ".stackup",
                    f"technology.stackups[name={canonical_json(zone.stackup)}].layers",
                )
            )
    if any(coverage_contact(metal, box) for box in remaining):
        applicable.append("PRIMARY")
    if metal.layer not in stacks["PRIMARY"] and "PRIMARY" in applicable:
        fields.extend((metal.owner, 'technology.stackups[name="PRIMARY"].layers'))
    return LandCoverage(
        metal.layer, tuple(dict.fromkeys(applicable)), tuple(dict.fromkeys(fields)), tuple(zones)
    )


def stackup_coverage(
    board: board_model.Board, metals: tuple[Metal, ...], via_owners: set[str]
) -> tuple[Metal, ...]:
    """Withhold a definite barrel when any of its required lands lacks coverage."""
    decisions = [
        tuple(dict.fromkeys((*metal.coverage, *land_coverage(board, metal).fields)))
        for metal in metals
    ]
    # A barrel cannot establish a definite cross-layer connection if any of
    # its required lands lacks coverage, even when the other land is intact.
    via_fields = {
        owner: tuple(
            dict.fromkeys(
                field
                for metal, fields in zip(metals, decisions, strict=True)
                if metal.owner == owner
                for field in fields
            )
        )
        for owner in via_owners
    }
    return tuple(
        replace(metal, coverage=via_fields.get(metal.owner, fields))
        for metal, fields in zip(metals, decisions, strict=True)
    )


def via_metals(
    board: board_model.Board, via: board_model.Via, owner: str, *, possible_span: bool = False
) -> tuple[Metal, ...]:
    """Place bounded lands/bore; an unresolved possible span never supplies definite metal."""
    unresolved = not via.from_layer or not via.to_layer
    if unresolved and not possible_span:
        raise CoverageUnavailable("unresolved-span", (owner,))
    conductors = {
        layer.name
        for layer in board.technology.effective_layers
        if layer.function is not board_model.LayerFunction.DIELECTRIC
    }
    if conductors != {"TOP", "BOTTOM"}:
        raise CoverageUnavailable("unsupported-stackup", ("technology.stackups",))
    if not unresolved and {via.from_layer, via.to_layer} != {"TOP", "BOTTOM"}:
        raise CoverageUnavailable("unsupported-span", (owner,))
    recipe = next((item for item in board.padstacks if item.name == via.padstack), None)
    if not isinstance(recipe, Padstack):
        raise CoverageUnavailable("unsupported-contact", (owner,))
    if (
        recipe.usage != "THROUGH_VIA"
        or recipe.drill.kind != "CIRCLE_DRILL"
        or recipe.drill.offset.x
        or recipe.drill.offset.y
        or recipe.plural_via
        or recipe.drill.manufacturing.actual
        or recipe.drill.manufacturing.counter
        or recipe.drill.manufacturing.backdrill
        or recipe.drill.manufacturing.multidrill
    ):
        raise CoverageUnavailable("unsupported-contact", (owner,))
    pads: dict[str, Pad] = {}
    for pad in recipe.pads:
        if pad.category == "REGULAR" and pad.selector.upper() in {"TOP", "BOTTOM"}:
            pads[pad.selector.upper()] = pad
    if (
        len(recipe.pads) != 2
        or set(pads) != {"TOP", "BOTTOM"}
        or any(pad.shape != "RECTANGLE" or pad.offset.x or pad.offset.y for pad in pads.values())
    ):
        raise CoverageUnavailable("unsupported-contact", (owner,))
    if recipe.drill.plating not in {"PLATED", "NON_PLATED"}:
        raise CoverageUnavailable("unsupported-plating", (owner,))
    metals: list[Metal] = []
    for layer, pad in pads.items():
        width = pad.width
        height = pad.height
        hole_side = recipe.drill.width
        if min(width, height) <= hole_side:
            raise CoverageUnavailable("unsupported-contact", (owner,))
        box = centered((via.at.x, via.at.y), width, height)
        bore = centered((via.at.x, via.at.y), hole_side, hole_side)
        possible_bore = centered(
            (via.at.x, via.at.y),
            hole_side * Decimal("0.7"),
            hole_side * Decimal("0.7"),
        )
        metal = Metal(
            owner,
            layer,
            via.net,
            box,
            (bore,),
            (possible_bore,),
            coverage=(owner,) if unresolved else (),
        )
        metals.append(metal)
    return tuple(metals)
