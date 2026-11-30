"""Decode an explicit replacement of one visible geometry scope from Max."""

from decimal import Decimal

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, read_json, sequence, table, text
from plaineda.core.values import EntityId, Units, number
from plaineda.footprint.artwork import Artwork, Circle, Entity, Kind, Point, geometry_from_data
from plaineda.native.max.projection import verify


def circle_geometry(row: Table, units: Units) -> Circle | None:
    """Decode session circle readings and preserve dimensions unchanged since acceptance."""
    reading = row.get("circle_reading")
    if reading is None:
        return None
    record = table(reading)
    if {key for key, _ in record.entries} != {"source", "evaluated", "occurrence"}:
        raise PlainEDAError("INVALID_MAX_REQUEST", "Invalid circle session reading.")
    occurrence = record.require("occurrence")
    if type(occurrence) is not int or occurrence < 0:
        raise PlainEDAError("INVALID_MAX_REQUEST", "Invalid circle occurrence.")
    source = geometry_from_data(table(read_json(text(record.require("source")))))
    baseline = geometry_from_data(table(record.require("evaluated")))
    current = geometry_from_data(table(row.require("current")))
    if (
        not isinstance(source, Circle)
        or not isinstance(baseline, Circle)
        or not isinstance(current, Circle)
    ):
        raise PlainEDAError("INVALID_MAX_REQUEST", "Circle readings require analytic circles.")
    verify(source, baseline, units, text(row.require("key")))

    def dimension(authored: Decimal, before: Decimal, now: Decimal) -> Decimal:
        return authored if before == now else number(_quantize(now, units))

    return Circle(
        Point(
            dimension(source.center.x, baseline.center.x, current.center.x),
            dimension(source.center.y, baseline.center.y, current.center.y),
        ),
        dimension(source.radius, baseline.radius, current.radius),
    )


def _quantize(value: Value, units: Units) -> Value:
    if isinstance(value, Table):
        return Table(tuple((key, _quantize(item, units)) for key, item in value.entries))
    if isinstance(value, tuple):
        return tuple(_quantize(item, units) for item in value)
    if isinstance(value, int | Decimal) and not isinstance(value, bool):
        from decimal import localcontext

        with localcontext() as ctx:
            ctx.prec = max(ctx.prec, 200)
            return number(value).quantize(units.quantum)
    return value


def reconcile(request: Table) -> Artwork:
    """Names are source keys; handles resolve relationships inside this export.

    Session circle readings preserve only individually untouched authored dimensions.
    New or copied nodes supply evaluated geometry without inherited occurrence bindings.
    """
    if {key for key, _ in request.entries} != {"schema", "header", "nodes"}:
        raise PlainEDAError("INVALID_MAX_REQUEST", "Unexpected or missing host fields.")
    if request.get("schema") != "plaineda/max-witness/2":
        raise PlainEDAError(
            "UNKNOWN_MAX_PROTOCOL", "Reopen the TOML source using the current Max extension."
        )
    header = table(read_json(text(request.require("header"))))
    if {key for key, _ in header.entries} not in (
        {"id", "unit", "accuracy"},
        {"id", "key", "unit", "accuracy"},
    ):
        raise PlainEDAError("INVALID_MAX_REQUEST", "Invalid artwork header.")
    accuracy = header.require("accuracy")
    if type(accuracy) is not int:
        raise PlainEDAError("INVALID_ACCURACY", "Accuracy must be an integer.")
    units = Units(text(header.require("unit")), accuracy)
    records = tuple(table(row) for row in sequence(request.require("nodes")))
    keys: dict[int, EntityId] = {}
    names: set[EntityId] = set()
    for row in records:
        if {key for key, _ in row.entries} - {"circle_reading"} != {
            "handle",
            "key",
            "current",
            "metadata",
            "properties",
        }:
            raise PlainEDAError("INVALID_MAX_REQUEST", "Invalid node fields.")
        handle = row.require("handle")
        if type(handle) is not int or handle <= 0 or handle in keys:
            raise PlainEDAError(
                "INVALID_MAX_REQUEST", "Node handles must be unique positive integers."
            )
        identity = EntityId(text(row.require("key")))
        if identity in names:
            raise PlainEDAError(
                "DUPLICATE_ID",
                "Rename the Max objects so their source keys are distinct.",
                identity.value,
            )
        keys[handle] = identity
        names.add(identity)
    entities: list[Entity] = []
    for row, identity in zip(records, keys.values(), strict=True):
        metadata = table(row.require("metadata"))
        if {key for key, _ in metadata.entries} != {
            "kind",
            "layer",
            "width",
            "segment_widths",
            "filled",
            "net",
            "parent",
        }:
            raise PlainEDAError("INVALID_MAX_REQUEST", "Invalid authoring metadata.")
        parent = metadata.require("parent")
        if type(parent) is not int or parent < 0 or (parent and parent not in keys):
            raise PlainEDAError(
                "INVALID_VOID_PARENT", "Choose a parent present in the exported scope."
            )
        filled = metadata.require("filled")
        if type(filled) is not bool:
            raise PlainEDAError("INVALID_MAX_REQUEST", "Fill must be a boolean.")
        try:
            kind = Kind(text(metadata.require("kind")))
        except ValueError as exc:
            raise PlainEDAError("INVALID_ARTWORK_KIND", "Unknown semantic kind.") from exc
        # Accuracy describes coordinates in the design grid. Widths are a
        # separate native quantity and must retain the value the host reports.
        strokes = tuple(number(value) for value in sequence(metadata.require("segment_widths")))
        entities.append(
            Entity(
                identity,
                kind,
                text(metadata.require("layer")),
                circle_geometry(row, units)
                or geometry_from_data(table(_quantize(row.require("current"), units))),
                strokes[0] if strokes else number(metadata.require("width")),
                filled,
                text(metadata.require("net")),
                keys[parent].value if parent else "",
                table(row.require("properties")),
                strokes,
            )
        )
    key = text(header.get("key", header.require("id")))
    if "/" in key and any(entity.layer != key for entity in entities):
        raise PlainEDAError("MAX_SCOPE_CHANGED", "Edit one declared layer per session.")
    return Artwork(key, units, tuple(entities), key if "/" in key else "")
