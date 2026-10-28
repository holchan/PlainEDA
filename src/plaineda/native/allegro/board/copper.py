"""Static authored circles/polygons and explicit holes, without generated fill state."""

from decimal import Decimal

from plaineda.board import model as m
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Circle, Line, Path, Point
from plaineda.core.values import Units
from plaineda.native.allegro.artwork_plan import path_program
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.geometry_reader import read as geometry
from plaineda.native.allegro.observation import NativeObject, Observation
from plaineda.native.allegro.skill import string
from plaineda.native.allegro.voids import circle_path


def supported(boundary: object) -> bool:
    return isinstance(boundary, Circle) or (
        isinstance(boundary, Path)
        and boundary.closed
        and all(isinstance(segment, Line) for segment in boundary.segments)
    )


def validate(shape: m.CopperShape) -> None:
    if (
        shape.kind != m.ShapeKind.STATIC
        or not supported(shape.boundary)
        or any(not supported(hole) for hole in shape.voids)
        or shape.priority is not None
        or shape.parameters is not None
        or shape.properties
        or shape.layer not in {"TOP", "BOTTOM"}
    ):
        raise PlainEDAError(
            "BOARD_UNSUPPORTED_NATIVE_SLICE",
            "Static copper requires circles or closed line polygons on TOP/BOTTOM, "
            "without policy or property overrides.",
            "copper.shapes",
        )


def boundary_program(boundary: Circle | Path, units: Units) -> list[str]:
    return (
        circle_path(boundary, Decimal(0), units)
        if isinstance(boundary, Circle)
        else path_program(boundary, Decimal(0), units)
    )


def plan(shape: m.CopperShape, units: Units) -> tuple[str, ...]:
    validate(shape)
    lines = boundary_program(shape.boundary, units)
    lines.extend(
        (
            "(setq pedaOpenShape (axlDBCreateOpenShape pedaPath t "
            f"{string('ETCH/' + shape.layer)} {string(shape.net)} nil))",
            '(unless pedaOpenShape (error "BOARD_SHAPE_OPEN_FAILED"))',
        )
    )
    for hole in shape.voids:
        lines.extend(boundary_program(hole, units))
        lines.append(
            '(unless (axlDBCreateVoid pedaOpenShape pedaPath) (error "BOARD_VOID_FAILED"))'
        )
    lines.append(
        '(unless (axlDBCreateCloseShape pedaOpenShape t) (error "BOARD_SHAPE_CLOSE_FAILED"))'
    )
    return tuple(lines)


def contains(point: Point, boundary: Circle | Path) -> bool:
    """Exact winding for line polygons; boundary points count as copper."""
    if isinstance(boundary, Circle):
        return (point.x - boundary.center.x) ** 2 + (
            point.y - boundary.center.y
        ) ** 2 <= boundary.radius**2
    winding = 0
    for segment in boundary.segments:
        if not isinstance(segment, Line):
            return False
        a, b = segment.start, segment.end
        cross = (b.x - a.x) * (point.y - a.y) - (point.x - a.x) * (b.y - a.y)
        if (
            cross == 0
            and min(a.x, b.x) <= point.x <= max(a.x, b.x)
            and min(a.y, b.y) <= point.y <= max(a.y, b.y)
        ):
            return True
        if a.y <= point.y < b.y and cross > 0:
            winding += 1
        elif b.y <= point.y < a.y and cross < 0:
            winding -= 1
    return winding != 0


def connects(point: Point, shape: m.CopperShape) -> bool:
    return contains(point, shape.boundary) and not any(
        contains(point, hole) for hole in shape.voids
    )


def read(item: NativeObject, observed: Observation, units: Units, net: str) -> m.CopperShape:
    boundary = geometry(item, observed, units)
    holes = tuple(
        geometry(hole, observed, units) for hole in related(item.attributes.get("voids"), observed)
    )
    layer = item.attributes.get("layer")
    if not isinstance(layer, str) or not layer.startswith("ETCH/"):
        raise PlainEDAError("BOARD_UNSUPPORTED_NATIVE_SLICE", "Copper layer is unclassified.")
    shape = m.CopperShape(net, layer.removeprefix("ETCH/"), boundary, voids=holes)
    validate(shape)
    return shape
