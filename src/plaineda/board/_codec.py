"""One strict decoding boundary for immutable Board records and their source projection."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import MISSING, Field, fields, is_dataclass, replace
from decimal import Decimal
from enum import Enum
from fractions import Fraction
from functools import cache
from types import UnionType
from typing import Union, cast, get_args, get_origin, get_type_hints

from plaineda.board import model as m
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, canonical_json, sequence, table, text
from plaineda.core.geometry import (
    Arc,
    Circle,
    Line,
    Path,
    Point,
    area_geometry_data,
    geometry_from_data,
    geometry_source_data,
)
from plaineda.core.values import EntityId, integer, number
from plaineda.footprint.contacts import Padstack


@cache
def hints(kind: type) -> dict[str, object]:
    return get_type_hints(kind)


@cache
def members(kind: type) -> tuple[Field[object], ...]:
    return fields(kind)


def encode(value: object) -> Value:
    """Sparse defaults; None is absent, optional empty arrays/false/zero remain explicit."""
    if isinstance(value, Enum):
        return encode(value.value)
    if isinstance(value, EntityId):
        return value.value
    if isinstance(value, Point):
        return value.x, value.y
    if isinstance(value, Line | Arc):
        return geometry_source_data(Path((value,)))
    if isinstance(value, Circle | Path):
        if isinstance(value, Path) and value.closed:
            value = geometry_from_data(area_geometry_data(value))
        return geometry_source_data(value)
    if isinstance(value, Padstack):
        return value.document()
    if isinstance(value, m.Route):
        return route_data(value)
    if isinstance(value, str | bool | int | Decimal | Table):
        return value
    if isinstance(value, tuple):
        return tuple(encode(item) for item in cast(tuple[object, ...], value))
    if is_dataclass(value) and not isinstance(value, type):
        result: list[tuple[str, Value]] = []
        for member in members(type(value)):
            selected: object = getattr(value, member.name)
            default = member.default
            if default is MISSING and member.default_factory is not MISSING:
                default = member.default_factory()
            if selected is not None and (default is MISSING or selected != default):
                result.append((member.name, encode(selected)))
        return Table(tuple(sorted(result)))
    raise PlainEDAError(
        "BOARD_SOURCE_ENCODING", "Value has no canonical Board encoding.", type(value).__name__
    )


def decode[T](kind: type[T], document: Table) -> T:
    try:
        return cast(T, value(kind, document))
    except PlainEDAError as error:
        diagnostic = error.diagnostic
        if kind is not m.BoardPlacement or not diagnostic.location.startswith("components["):
            raise
        raise PlainEDAError(
            diagnostic.code,
            diagnostic.message,
            f"placement.{diagnostic.location}",
            diagnostic.remedy,
            diagnostic.report_path,
        ) from error


def value(kind: object, raw: Value) -> object:
    origin, args = get_origin(kind), get_args(kind)
    if kind is Point:
        pair = sequence(raw)
        if len(pair) != 2:
            raise PlainEDAError("BOARD_INVALID_POINT", "Use exactly two coordinates.")
        return Point(number(pair[0]), number(pair[1]))
    if kind is EntityId:
        return EntityId(text(raw))
    if kind is Padstack:
        return Padstack.read(table(raw))
    if kind is m.Route:
        return route(table(raw))
    if origin in (UnionType, Union):
        if set(args) == {Path, Circle}:
            return geometry_from_data(table(raw))
        candidates = tuple(
            sorted(
                (candidate for candidate in args if candidate is not type(None)),
                key=lambda candidate: candidate is not type(raw),
            )
        )
        errors: list[PlainEDAError] = []
        for candidate in candidates:
            try:
                return value(candidate, raw)
            except PlainEDAError as error:
                errors.append(error)
        raise PlainEDAError(
            "BOARD_INVALID_VALUE",
            "Value does not match its declared source type.",
            "; ".join(str(error) for error in errors),
        )
    if origin is tuple:
        items = sequence(raw)
        if len(args) == 2 and args[1] is Ellipsis:
            return tuple(value(args[0], item) for item in items)
        if len(items) != len(args):
            raise PlainEDAError("BOARD_INVALID_TUPLE", "Unexpected number of items.")
        return tuple(value(expected, item) for expected, item in zip(args, items, strict=True))
    if kind is str:
        return text(raw)
    if kind is bool:
        if type(raw) is not bool:
            raise PlainEDAError("BOARD_EXPECTED_BOOLEAN", "A boolean is required.")
        return raw
    if kind is int:
        return integer(raw)
    if kind is Decimal:
        if not isinstance(raw, int | Decimal) or isinstance(raw, bool):
            raise PlainEDAError("BOARD_EXPECTED_NUMBER", "Use an exact TOML number.")
        return number(raw)
    if isinstance(kind, type) and issubclass(kind, Enum):
        try:
            return kind(text(raw))
        except ValueError as error:
            raise PlainEDAError(
                "BOARD_UNKNOWN_ENUM", "Choose a declared semantic enum value.", str(raw)
            ) from error
    if isinstance(kind, type) and is_dataclass(kind):
        document = table(raw)
        selected_members = {member.name: member for member in members(kind)}
        extra = {key for key, _ in document.entries} - selected_members.keys()
        if extra:
            raise PlainEDAError("UNKNOWN_AUTHORED_FIELD", ", ".join(sorted(extra)), kind.__name__)
        annotations = hints(kind)
        values: dict[str, object] = {}
        for name, member in selected_members.items():
            selected = document.get(name)
            if selected is not None:
                try:
                    values[name] = value(annotations[name], selected)
                except PlainEDAError as error:
                    if kind is not m.Component or name != "at":
                        raise
                    diagnostic = error.diagnostic
                    selector = canonical_json(document.require("refdes"))
                    raise PlainEDAError(
                        diagnostic.code,
                        diagnostic.message,
                        f"components[refdes={selector}].at",
                        diagnostic.remedy,
                        diagnostic.report_path,
                    ) from error
            elif member.default is MISSING and member.default_factory is MISSING:
                raise PlainEDAError(
                    "MISSING_FIELD", f"Required field {name!r} is missing.", kind.__name__
                )
        return kind(**values)
    raise PlainEDAError(
        "BOARD_SOURCE_TYPE", "No source codec is registered.", str(cast(object, kind))
    )


def route(document: Table) -> m.Route:
    extra = {key for key, _ in document.entries} - {
        "net",
        "layer",
        "width",
        "start",
        "segments",
        "start_pin",
        "end_pin",
        "start_via",
        "end_via",
        "fixed",
        "dynamic_fillet",
    }
    if extra:
        raise PlainEDAError("UNKNOWN_AUTHORED_FIELD", ", ".join(sorted(extra)), "Route")
    start = cast(Point, value(Point, document.require("start")))
    segments: list[m.RouteSegment] = []
    width = cast(Decimal, value(Decimal, document.require("width")))
    for raw in sequence(document.require("segments")):
        row = table(raw)
        end = cast(Point, value(Point, row.require("to")))
        kind = text(row.require("kind"))
        geometry: Line | Arc
        if kind == "line":
            geometry = Line(start, end)
            row = row.without("kind", "to")
        elif kind == "arc":
            center = cast(Point, value(Point, row.require("center")))
            clockwise = cast(bool, value(bool, row.require("clockwise")))
            geometry = Arc(start, end, center, clockwise)
            row = row.without("kind", "to", "center", "clockwise")
        else:
            raise PlainEDAError(
                "BOARD_INVALID_ROUTE_SEGMENT", "Routed etch supports line and arc segments.", kind
            )
        # Geometry is decoded once using Core; the remaining record is strictly typed.
        annotations = hints(m.RouteSegment)
        allowed = {member.name for member in members(m.RouteSegment)} - {"geometry"}
        if {key for key, _ in row.entries} - allowed:
            raise PlainEDAError("UNKNOWN_AUTHORED_FIELD", "Unexpected route segment field.")
        kwargs = {key: value(annotations[key], selected) for key, selected in row.entries}
        construct_segment = cast(Callable[..., m.RouteSegment], m.RouteSegment)
        segment = construct_segment(geometry=geometry, **kwargs)
        # Whole-routing normalization knows via/endpoint barriers. A local
        # record decoder must not erase a boundary before that context exists.
        segments.append(segment)
        start = end
    kwargs = {
        key: value(hints(m.Route)[key], selected)
        for key, selected in document.entries
        if key not in {"start", "segments", "width", "net", "layer"}
    }
    construct_route = cast(Callable[..., m.Route], m.Route)
    return construct_route(
        text(document.require("net")),
        text(document.require("layer")),
        width,
        tuple(segments),
        **kwargs,
    )


def mergeable(first: m.RouteSegment, second: m.RouteSegment) -> bool:
    if first.width != second.width or any(
        (
            first.taper,
            second.taper,
            first.static_fillet,
            second.static_fillet,
            first.route_tab,
            second.route_tab,
            first.fixed,
            second.fixed,
        )
    ):
        return False
    if isinstance(first.geometry, Line) and isinstance(second.geometry, Line):
        a, b, c = first.geometry.start, first.geometry.end, second.geometry.end
        ax, ay = Fraction(a.x), Fraction(a.y)
        bx, by = Fraction(b.x), Fraction(b.y)
        cx, cy = Fraction(c.x), Fraction(c.y)
        return (
            b == second.geometry.start
            and (bx - ax) * (cy - by) == (by - ay) * (cx - bx)
            and (bx - ax) * (cx - bx) + (by - ay) * (cy - by) > 0
        )
    if isinstance(first.geometry, Arc) and isinstance(second.geometry, Arc):
        if first.geometry.end != second.geometry.start:
            return False
        if first.geometry.center != second.geometry.center:
            return False
        if first.geometry.clockwise != second.geometry.clockwise:
            return False
        center = first.geometry.center
        clockwise = first.geometry.clockwise
        sx = Fraction(first.geometry.start.x) - Fraction(center.x)
        sy = Fraction(first.geometry.start.y) - Fraction(center.y)

        def angle_key(point: Point) -> tuple[int, Fraction]:
            dx = Fraction(point.x) - Fraction(center.x)
            dy = Fraction(point.y) - Fraction(center.y)
            dot = sx * dx + sy * dy
            cross = sx * dy - sy * dx
            if clockwise:
                cross = -cross
            position = dot / (abs(dot) + abs(cross))
            return (0, -position) if cross >= 0 else (1, position)

        # The joint must precede the endpoint within one directed revolution.
        # Equality or a wrapped endpoint would erase a full turn when merged.
        return (0, Fraction(-1)) < angle_key(first.geometry.end) < angle_key(second.geometry.end)

    return False


def physical_route(route: m.Route) -> m.Route:
    """Retain ordered geometry while eliding physically redundant width assignments."""
    return replace(
        route,
        segments=tuple(
            replace(segment, width=None) if segment.width == route.width else segment
            for segment in route.segments
        ),
    )


def route_data(route: m.Route) -> Table:
    rows: list[Table] = []
    for segment in route.segments:
        row = table(encode(segment)).without("geometry")
        geometry = segment.geometry
        row = row.with_field("kind", "line" if isinstance(geometry, Line) else "arc")
        row = row.with_field("to", encode(geometry.end))
        if isinstance(geometry, Arc):
            row = row.with_field("center", encode(geometry.center)).with_field(
                "clockwise", geometry.clockwise
            )
        rows.append(row)
    fields_: list[tuple[str, Value]] = [
        ("net", route.net),
        ("layer", route.layer),
        ("width", route.width),
        ("start", encode(route.segments[0].geometry.start)),
        ("segments", tuple(rows)),
    ]
    for name in ("start_pin", "end_pin", "start_via", "end_via", "fixed", "dynamic_fillet"):
        selected: object = getattr(route, name)
        if selected is not None and selected is not False and selected != "":
            fields_.append((name, encode(selected)))
    return Table(tuple(sorted(fields_)))


def sort_rows(rows: tuple[Value, ...]) -> tuple[Value, ...]:
    return tuple(sorted(rows, key=canonical_json))
