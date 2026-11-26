"""Compare observable authoring facts while normalizing explicitly local source selectors."""

from __future__ import annotations

from collections import Counter
from dataclasses import replace

from plaineda.core.document import Table, Value, canonical_json, sequence, table
from plaineda.core.geometry import (
    Arc,
    Circle,
    DrawingArc,
    DrawingPolyline,
    Ellipse,
    Line,
    Point,
    drawing_data,
    drawing_from_data,
)
from plaineda.core.geometry import Path as GeometryPath
from plaineda.core.values import number
from plaineda.native.capture.mapping import cells, default_designator, device_for
from plaineda.schematic.connectivity import split_wires
from plaineda.schematic.model import (
    Page,
    Schematic,
    instance_data,
    page_data,
    symbol_for,
    wire_data,
)
from plaineda.schematic.spans import merged
from plaineda.symbol.model import GraphicGroup, Label, Symbol, data, group_data, label_data


def _without_ids(rows: tuple[Value, ...]) -> tuple[Table, ...]:
    return tuple(table(row).without("id") for row in rows)


def _presentation(value: Value) -> Value:
    """Normalize unordered presentation collections and equivalent drawing-line forms."""
    if isinstance(value, Table):
        raw_geometry = value.get("geometry")
        if isinstance(raw_geometry, Table):
            geometry = drawing_from_data(raw_geometry)
            if (
                isinstance(geometry, GeometryPath)
                and (geometry.closed or len(geometry.segments) > 1)
                and all(isinstance(segment, Line) for segment in geometry.segments)
            ):
                geometry = DrawingPolyline(
                    (geometry.segments[0].start, *(segment.end for segment in geometry.segments)),
                    geometry.closed,
                )
                value = value.with_field("geometry", drawing_data(geometry))
            if (
                isinstance(geometry, GeometryPath)
                and len(geometry.segments) == 1
                and isinstance(geometry.segments[0], Arc)
            ):
                from decimal import Inexact, Rounded, localcontext

                arc = geometry.segments[0]
                with localcontext() as ctx:
                    ctx.prec = max(ctx.prec, 200)
                    ctx.traps[Inexact] = False
                    ctx.traps[Rounded] = False
                    radius = (
                        (arc.start.x - arc.center.x) ** 2 + (arc.start.y - arc.center.y) ** 2
                    ).sqrt()
                    frame = sequence(value.get("arc_bounds", ()))
                    if frame:
                        first, second = (sequence(item) for item in frame)
                        a, b, c, d = (*first, *second)
                        bounds = (Point(number(a), number(b)), Point(number(c), number(d)))
                    else:
                        bounds = (
                            Point(arc.center.x - radius, arc.center.y - radius),
                            Point(arc.center.x + radius, arc.center.y + radius),
                        )
                geometry = DrawingArc(arc.start, arc.end, bounds, arc.clockwise)
            if isinstance(geometry, Circle):
                geometry = Ellipse(geometry.center, geometry.radius, geometry.radius)
                value = value.with_field("geometry", drawing_data(geometry))
            if isinstance(geometry, DrawingArc):
                if geometry.clockwise:
                    geometry = DrawingArc(geometry.end, geometry.start, geometry.frame)
                value = value.with_field("geometry", drawing_data(geometry)).with_field(
                    "arc_bounds", ()
                )
        if value.get("type") == "path" and value.get("closed") is False:
            segments = sequence(value.get("segments", ()))
            if len(segments) == 1 and table(segments[0]).get("type") == "line":
                # A single open segment and an independent stroke use the same Line primitive.
                # Coincident drawing endpoints never enter compiled paths.
                return table(segments[0])
        return Table(
            tuple(
                (
                    key,
                    tuple(sorted(sequence(selected), key=canonical_json))
                    if key in {"displays", "graphics", "groups", "labels"}
                    else selected,
                )
                for key, item in value.entries
                for selected in (_presentation(item),)
            )
        )
    if isinstance(value, tuple):
        return tuple(_presentation(item) for item in value)
    return value


def _wires(
    page: Page, symbols: tuple[Symbol, ...]
) -> tuple[tuple[Table, ...], tuple[tuple[Value, ...], ...]]:
    """Capture splits paths at branches and derives dots per conductor class."""
    endpoints: Counter[tuple[bool, Point]] = Counter()
    by_payload: dict[str, tuple[Table, list[tuple[tuple[Point, Point], list[Value]]]]] = {}
    for wire in split_wires(page, symbols):
        endpoints.update((wire.bus, point) for point in wire.points)
        document = wire_data(wire)
        payload = document.without("id", "junctions", "points", "aliases")
        entry = by_payload.setdefault(canonical_json(payload), (payload, []))
        entry[1].append(
            ((wire.points[0], wire.points[1]), list(sequence(document.require("aliases"))))
        )
    rows: list[Table] = []
    for payload, items in by_payload.values():
        # Group connected segments so disjoint conductors keep their own alias ownership.
        parents = list(range(len(items)))

        def find(idx: int, p: list[int] = parents) -> int:
            while p[idx] != idx:
                p[idx] = p[p[idx]]
                idx = p[idx]
            return idx

        by_point: dict[Point, int] = {}
        for idx, (span, _) in enumerate(items):
            for pt in span:
                if pt in by_point:
                    a, b = find(idx), find(by_point[pt])
                    if a != b:
                        parents[max(a, b)] = min(a, b)
                else:
                    by_point[pt] = idx

        components: dict[int, tuple[list[tuple[Point, Point]], list[Value]]] = {}
        for idx, (span, aliases) in enumerate(items):
            comp = components.setdefault(find(idx), ([], []))
            comp[0].append(span)
            comp[1].extend(aliases)

        for selected, aliases in components.values():
            rows.append(
                Table(
                    (
                        ("aliases", tuple(sorted(aliases, key=canonical_json))),
                        ("payload", payload),
                        (
                            "segments",
                            tuple(
                                tuple((p.x, p.y) for p in span) for span in merged(tuple(selected))
                            ),
                        ),
                    )
                )
            )
    junctions = {(wire.bus, at) for wire in page.wires for at in wire.junctions}
    junctions.update(key for key, count in endpoints.items() if count >= 3)
    authored = tuple(
        (is_bus, at.x, at.y)
        for is_bus, at in sorted(junctions, key=lambda item: (item[0], item[1].x, item[1].y))
    )
    return tuple(sorted(rows, key=canonical_json)), authored


def symbol_state(value: Symbol, *, expected: Symbol | None = None) -> Table:
    """Local selectors stay typed while vendor-generated text bounds stay contextual."""
    document = data(value).without("id")

    def selectors(
        symbol: Symbol,
    ) -> tuple[dict[str, str | tuple[str, ...]], dict[int, str]]:
        physical = tuple(mapping for cell in cells(symbol) for mapping in cell.mappings)
        designators = tuple(
            mapping.designator or default_designator(index, len(physical), symbol.numbering)
            for index, mapping in enumerate(physical)
        )
        by_unit: dict[str, list[str]] = {unit.id: [] for unit in symbol.units}
        by_mapping: dict[int, str] = {}
        authored_mappings = {id(mapping) for mapping in symbol.mappings}
        for mapping, designator in zip(physical, designators, strict=True):
            by_unit[mapping.unit].append(designator)
            if id(mapping) in authored_mappings:
                by_mapping[id(mapping)] = designator
        return (
            {
                unit: ("physical-devices", *sorted(values))
                if len(values) > 1
                else values[0]
                if values and values[0]
                else "main"
                for unit, values in by_unit.items()
            },
            by_mapping,
        )

    selected, mapping_selectors = selectors(value)
    expected_selectors = selectors(expected)[0] if expected is not None else {}
    expected_units = (
        {expected_selectors[unit.id]: unit for unit in expected.units} if expected else {}
    )
    actual_units = {unit.id: unit for unit in value.units}
    units: list[Table] = []
    for raw in sequence(document.require("units")):
        unit = table(raw)
        unit_id = str(unit.require("id"))
        actual_unit = actual_units[unit_id]
        expected_unit = expected_units.get(selected[unit_id])
        expected_views = (
            {view.name: view for view in expected_unit.views} if expected_unit is not None else {}
        )
        actual_views = {view.name: view for view in actual_unit.views}
        views: list[Table] = []
        for item in sequence(unit.require("views")):
            view = table(item)
            view_name = str(view.require("name"))
            if view_name in expected_views and view_name in actual_views:
                labels = symbol_labels(
                    expected_views[view_name].labels,
                    actual_views[view_name].labels,
                )
                view = view.with_field("labels", tuple(label_data(label) for label in labels))
            for field in ("pins", "graphics", "labels"):
                view = view.with_field(field, _without_ids(sequence(view.require(field))))
            if view.get("groups"):
                actual_groups = actual_views[view_name].groups
                expected_group_buckets: dict[tuple[str, Point], list[GraphicGroup]] = {}
                if view_name in expected_views:
                    for group in expected_views[view_name].groups:
                        expected_group_buckets.setdefault((group.name, group.at), []).append(group)
                actual_group_counts: Counter[tuple[str, Point]] = Counter(
                    (group.name, group.at) for group in actual_groups
                )
                canonical_groups: list[Table] = []
                for group in actual_groups:
                    group_key = (group.name, group.at)
                    expected_candidates = expected_group_buckets.get(group_key, [])
                    if len(expected_candidates) == 1 and actual_group_counts[group_key] == 1:
                        group = replace(
                            group,
                            labels=symbol_labels(expected_candidates[0].labels, group.labels),
                        )
                    raw_group = group_data(group).without("id")
                    canonical_groups.append(
                        raw_group.with_field(
                            "graphics", _without_ids(sequence(raw_group.require("graphics")))
                        )
                    )
                view = view.with_field("groups", tuple(canonical_groups))
            view = view.with_field(
                "images",
                tuple(
                    table(image)
                    .without("id")
                    .with_field("asset", table(table(image).require("asset")).without("ref"))
                    for image in sequence(view.require("images"))
                ),
            )
            views.append(view)
        units.append(unit.with_field("id", selected[unit_id]).with_field("views", tuple(views)))
    result = table(
        _presentation(
            document.with_field("units", tuple(units)).with_field(
                "mappings",
                tuple(
                    table(row)
                    .with_field("unit", selected[str(table(row).require("unit"))])
                    .with_field("designator", mapping_selectors[id(mapping)])
                    for row, mapping in zip(
                        sequence(document.require("mappings")), value.mappings, strict=True
                    )
                ),
            )
        )
    )

    for field in ("units", "mappings"):
        result = result.with_field(
            field, tuple(sorted(sequence(result.require(field)), key=canonical_json))
        )
    return result


def page_labels(expected: tuple[Label, ...], observed: tuple[Label, ...]) -> tuple[Label, ...]:
    """Omitted Page text bounds are native layout; explicitly authored bounds stay exact.

    Reserve exact explicit matches first, including duplicate text. Only then may
    an otherwise identical unbounded label consume one native observation.
    """
    explicit = Counter(label for label in expected if label.bounds is not None)
    generated = Counter(label for label in expected if label.bounds is None)
    reserved: set[int] = set()
    for index, label in enumerate(observed):
        if explicit[label]:
            explicit[label] -= 1
            reserved.add(index)
    result: list[Label] = []
    for index, label in enumerate(observed):
        unbounded = replace(label, bounds=None)
        if index not in reserved and generated[unbounded]:
            generated[unbounded] -= 1
            label = unbounded
        result.append(label)
    return tuple(result)


def symbol_labels(expected: tuple[Label, ...], observed: tuple[Label, ...]) -> tuple[Label, ...]:
    """Normalize only extents generated for source labels with no authored bounds."""
    explicit = Counter(label for label in expected if label.bounds is not None)
    generated = Counter(label for label in expected if label.bounds is None)
    reserved: set[int] = set()
    for index, label in enumerate(observed):
        if explicit[label]:
            explicit[label] -= 1
            reserved.add(index)
    result: list[Label] = []
    for index, label in enumerate(observed):
        unbounded = replace(label, bounds=None)
        if index not in reserved and generated[unbounded]:
            generated[unbounded] -= 1
            label = unbounded
        result.append(label)
    return tuple(result)


def schematic_state(value: Schematic, *, expected: Schematic | None = None) -> Table:
    expected_symbols = (
        {(str(symbol.role), symbol.name): symbol for symbol in expected.definitions}
        if expected is not None
        else {}
    )
    if expected is not None:
        expected_pages = {page.id: page for page in expected.pages}
        scopes = {
            (scene.name, index): expected_pages[identity]
            for scene in expected.memberships
            for index, identity in enumerate(scene.pages)
        }
        observed_scopes = {
            identity: (scene.name, index)
            for scene in value.memberships
            for index, identity in enumerate(scene.pages)
        }
        value = replace(
            value,
            pages=tuple(
                replace(page, labels=page_labels(source_page.labels, page.labels))
                if (source_page := scopes.get(observed_scopes[page.id])) is not None
                else page
                for page in value.pages
            ),
        )
    from plaineda.schematic.model import data as schematic_data

    definitions = {symbol.id: symbol for symbol in value.definitions}

    def identity(key: str) -> str:
        from plaineda.native.capture.cache import signature

        symbol = definitions[key]
        return signature(symbol)

    pages: list[Table] = []
    memberships = {
        page: (scene.name, index)
        for scene in value.memberships
        for index, page in enumerate(scene.pages)
    }
    # Native library Views are a set; Page order inside each Schematic is a list.
    for page in sorted(value.pages, key=lambda page: memberships[page.id]):
        document = page_data(page).without("id", "symbols")
        from plaineda.capture.defaults import page_state

        document = document.with_field("settings", page_state(page.settings))
        instances: list[Table] = []
        for instance in page.instances:
            symbol = symbol_for(instance, value.definitions)
            unit = next(unit for unit in symbol.units if unit.id == instance.unit)
            view = next(view for view in unit.views if view.name == instance.view)
            positions = {pin.id: str(pin.position) for pin in view.pins}
            no_connects = {pin.id: pin.no_connect for pin in view.pins}
            row = instance_data(instance).with_field(
                "definition",
                identity(instance.definition)
                if isinstance(instance.definition, str)
                else symbol_state(symbol).without("name"),
            )
            if not isinstance(instance.definition, str):
                row = row.with_field("name", instance.name or instance.reference)
            # Capture materializes its standard instance slots even when their
            # authored selection is DEFAULT. Compare their effective values.
            properties = instance.properties
            if properties.get("Value") is None:
                default_value = (
                    view.value or symbol.name if isinstance(instance.definition, str) else ""
                )
                properties = properties.with_field("Value", default_value)
            if properties.get("PCB Footprint") is None:
                properties = properties.with_field("PCB Footprint", symbol.footprint)
            row = row.with_field("properties", properties)
            if not instance.device:
                row = row.with_field(
                    "device",
                    device_for(symbol, instance.unit),
                )
            unit_mappings = tuple(
                mapping for mapping in symbol.mappings if mapping.unit == instance.unit
            )
            unit_selector = (
                device_for(symbol, instance.unit)
                if len(unit_mappings) <= 1
                else unit_mappings[0].designator
            )
            row = row.with_field(
                "unit",
                unit_selector or "main",
            )
            row = row.with_field(
                "pins",
                tuple(
                    sorted(
                        (
                            table(pin)
                            .with_field(
                                "no_connect",
                                table(pin).get(
                                    "no_connect", no_connects[str(table(pin).require("pin"))]
                                ),
                            )
                            .with_field("pin", positions[str(table(pin).require("pin"))])
                            for pin in sequence(row.require("pins"))
                        ),
                        key=lambda pin: str(table(pin).require("pin")),
                    )
                ),
            )
            instances.append(row)
        document = document.with_field(
            "instances",
            tuple(sorted(instances, key=lambda row: str(table(row).require("reference")))),
        )
        document = document.with_field(
            "connections",
            tuple(
                table(row)
                .without("id")
                .with_field("definition", identity(str(table(row).require("definition"))))
                for row in sequence(document.require("connections"))
            ),
        )
        for field in ("graphics", "labels", "bus_entries"):
            document = document.with_field(field, _without_ids(sequence(document.require(field))))
        wires, junctions = _wires(page, value.definitions)
        document = document.with_field("wires", wires).with_field("wire_junctions", junctions)
        document = document.with_field(
            "images",
            tuple(
                table(image)
                .without("id")
                .with_field("asset", table(table(image).require("asset")).without("ref"))
                for image in sequence(document.require("images"))
            ),
        )
        pages.append(document)
    names = {page.id: page.name for page in value.pages}
    scopes = {page: scene.name for scene in value.memberships for page in scene.pages}
    root = schematic_data(value).without("id", "name")
    from plaineda.schematic.hierarchy import occurrence_paths

    occurrences = occurrence_paths(value)
    overrides: list[Table] = []
    for raw in sequence(root.require("occurrence_overrides")):
        row = table(raw)
        path = tuple(str(item) for item in sequence(row.require("path")))
        instance = occurrences[path]
        terminal_positions: dict[str, int] = {}
        if instance is not None:
            symbol = symbol_for(instance, value.definitions)
            view = next(
                v
                for u in symbol.units
                if u.id == instance.unit
                for v in u.views
                if v.name == instance.view
            )
            terminal_positions = {pin.id: pin.position for pin in view.pins}
        row = row.with_field(
            "pins",
            tuple(
                sorted(
                    (
                        table(pin).with_field(
                            "pin", terminal_positions[str(table(pin).require("pin"))]
                        )
                        for pin in sequence(row.require("pins"))
                    ),
                    key=canonical_json,
                )
            ),
        )
        row = row.with_field(
            "titleblocks",
            tuple(
                sorted(
                    (
                        table(tb).with_field(
                            "page",
                            f"{scopes[str(table(tb).require('page'))]}/"
                            f"{names[str(table(tb).require('page'))]}",
                        )
                        for tb in sequence(row.get("titleblocks", ()))
                    ),
                    key=canonical_json,
                )
            ),
        )
        overrides.append(
            row.with_field(
                "path",
                tuple(
                    f"{scopes[part]}/{names[part]}" if index % 2 == 0 else part
                    for index, part in enumerate(path)
                ),
            )
        )
    root = root.with_field("occurrence_overrides", tuple(sorted(overrides, key=canonical_json)))
    return table(
        _presentation(
            root.with_field("pages", tuple(pages))
            .with_field(
                "symbols",
                tuple(
                    symbol_state(
                        symbol,
                        expected=expected_symbols.get((str(symbol.role), symbol.name)),
                    )
                    for symbol in sorted(
                        value.definitions, key=lambda symbol: canonical_json(symbol_state(symbol))
                    )
                ),
            )
            .with_field(
                "scenes",
                tuple(
                    Table(
                        (
                            ("name", scene.name),
                            ("pages", tuple(names[page] for page in scene.pages)),
                        )
                    )
                    for scene in sorted(value.memberships, key=lambda scene: scene.name)
                ),
            )
        )
    )
