"""Board source packages: strict typed sections and explicitly declared source closure.

``data`` is resolved authored state for comparison/digests, not a relocation plan.
``write_source`` writes real owned packages and preserves deliberate shared Refs.
The caller owns staging/publication; this module never replaces a destination tree.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable
from dataclasses import fields, is_dataclass, replace
from pathlib import Path
from typing import cast

from plaineda.board import model as m
from plaineda.board._codec import decode, encode, physical_route, sort_rows
from plaineda.board.capabilities import Feature
from plaineda.core.composition import field_path
from plaineda.core.constraints import cset_from_document, csets_document
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import (
    Table,
    Value,
    canonical_json,
    digest,
    dumps,
    freeze,
    sequence,
    table,
    text,
)
from plaineda.core.geometry import Circle, Geometry, Line, Point
from plaineda.core.geometry import Path as GeometryPath
from plaineda.core.package_layout import PackageLayout
from plaineda.core.provenance import explain
from plaineda.core.resolution import logical_reference
from plaineda.core.source_clone import clone
from plaineda.core.source_encoding import filenames
from plaineda.core.source_graph import File, Inline, Ref, Resolved, SourceGraph, source
from plaineda.core.values import EntityId, Units, integer, number
from plaineda.footprint.constraints import cset_catalog
from plaineda.footprint.contacts import Padstack, PadstackRef, padstack_registry
from plaineda.footprint.package import read as read_footprint
from plaineda.footprint.sources import Sources, clone_document
from plaineda.footprint.test_preparation import PadstackChoice


def layout(path: Path) -> PackageLayout:
    return PackageLayout.source(path)


def blank(
    name: str = "BlankBoard", identity: str = "blank-board", unit: str = "mm", accuracy: int = 4
) -> Table:
    value = m.Board(EntityId(identity), name, Units(unit, accuracy))
    return data(value)


def section_schema(name: str) -> str:
    return f"plaineda/board-{name.replace('_', '-')}/1"


def section_data(name: str, value: object) -> Table:
    return _section_encoded(value).with_field("schema", section_schema(name))


def inspected_routing(value: m.BoardRouting) -> m.BoardRouting:
    """Physical routing in canonical inspection order, retaining conductor multiplicity."""
    from plaineda.board.routing import normalize

    routes = normalize(
        tuple(physical_route(route) for route in value.routes),
        barriers=frozenset(via.at for via in value.vias),
    )
    return replace(
        value,
        routes=tuple(sorted(routes, key=lambda row: canonical_json(canonical_value(encode(row))))),
        vias=tuple(
            sorted(value.vias, key=lambda row: canonical_json(canonical_value(encode(row))))
        ),
    )


def _section_encoded(
    value: object, *, authored_routing: bool = False, semantic_routing: bool = False
) -> Table:
    if isinstance(value, m.BoardTechnology):
        value = replace(
            value,
            layers=tuple(
                layer
                for layer in value.layers
                if layer.name not in {"TOP", "BOTTOM"} or layer != m.Layer(layer.name)
            ),
            stackups=tuple(
                stack
                for stack in value.stackups
                if stack != m.Stackup("PRIMARY", ("TOP", "BOTTOM"))
            ),
        )
    if isinstance(value, m.BoardRouting) and not authored_routing:
        value = inspected_routing(value)
    document = table(encode(value))
    if (
        isinstance(value, m.BoardRouting)
        and not authored_routing
        and semantic_routing
        and value.routes
    ):
        from plaineda.board.routing import semantic_route_data

        document = document.with_field(
            "routes",
            semantic_route_data(
                value.routes,
                barriers=frozenset(via.at for via in value.vias),
            ),
        )
    if isinstance(value, m.BoardConstraints) and value.csets:
        document = document.with_field("csets", csets_document(value.csets).require("csets"))
    if isinstance(value, m.BoardConstraints) and value.regions:
        regions: list[Value] = []
        for raw_region, model_region in zip(
            sequence(document.get("regions", ())), value.regions, strict=True
        ):
            region = table(raw_region)
            shapes = tuple(_region_shape_document(shape) for shape in model_region.shapes)
            region = region.without("boundary", "layers", "additional_shapes")
            region = region.with_field("shapes", shapes)
            rules: list[Value] = []
            for raw_rule in sequence(region.get("class_rules", ())):
                rule = table(raw_rule)
                class_name = rule.get("class_name")
                if class_name is not None:
                    rule = rule.with_field("class", class_name).without("class_name")
                rules.append(rule)
            if rules:
                region = region.with_field("class_rules", tuple(rules))
            regions.append(region)
        document = document.with_field("regions", tuple(regions))
    return document


def _section(name: str, document: Table) -> object:
    if document.get("schema") != section_schema(name):
        raise PlainEDAError("SOURCE_DOMAIN_MISMATCH", "Wrong Board section schema.", name)
    content = document.without("schema")
    if name == "constraints" and content.get("csets") is not None:
        catalog = cset_catalog()
        csets = tuple(
            cset_from_document(table(row), catalog) for row in sequence(content.get("csets"))
        )
        content = content.without("csets")
        content = _region_shapes(content)
        content = _region_class_names(content)
        decoded = decode(m.BoardConstraints, content)
        return replace(decoded, csets=csets)
    if name == "constraints":
        content = _region_shapes(content)
        content = _region_class_names(content)
    return decode(m.SECTIONS[name], content)


def _region_shape_document(shape: m.RegionShape) -> Table:
    geometry = shape.geometry
    if isinstance(geometry, GeometryPath):
        from plaineda.board.constraints import characterized_region_rectangle

        if characterized_region_rectangle(geometry):
            points = tuple(segment.start for segment in geometry.segments)
            minimum_x = min(point.x for point in points)
            maximum_x = max(point.x for point in points)
            minimum_y = min(point.y for point in points)
            maximum_y = max(point.y for point in points)
            geometry_data = Table(
                (
                    ("origin", (minimum_x, minimum_y)),
                    ("size", (maximum_x - minimum_x, maximum_y - minimum_y)),
                    ("type", "rectangle"),
                )
            )
        else:
            geometry_data = table(encode(geometry))
    else:
        geometry_data = table(encode(geometry))
    return Table((("geometry", geometry_data), ("layer", shape.layer)))


def _region_shape_from_document(document: Table) -> m.RegionShape:
    if {key for key, _ in document.entries} != {"geometry", "layer"}:
        raise PlainEDAError(
            "BOARD_INVALID_REGION_SHAPE", "A Region shape requires only geometry and layer."
        )
    geometry_document = table(document.require("geometry"))
    kind = text(geometry_document.get("type"))
    if kind == "rectangle":
        if {key for key, _ in geometry_document.entries} != {"origin", "size", "type"}:
            raise PlainEDAError(
                "BOARD_INVALID_REGION_SHAPE", "A rectangle requires origin and positive size."
            )
        origin = sequence(geometry_document.require("origin"))
        size = sequence(geometry_document.require("size"))
        if len(origin) != 2 or len(size) != 2:
            raise PlainEDAError(
                "BOARD_INVALID_REGION_SHAPE", "Rectangle origin and size require two values."
            )
        x, y = (number(value) for value in origin)
        width, height = (number(value) for value in size)
        if width <= 0 or height <= 0:
            raise PlainEDAError(
                "BOARD_INVALID_REGION_SHAPE", "Rectangle width and height must be positive."
            )
        first = Point(x, y)
        second = Point(x + width, y)
        third = Point(x + width, y + height)
        fourth = Point(x, y + height)
        geometry: Geometry = GeometryPath(
            (
                Line(first, second),
                Line(second, third),
                Line(third, fourth),
                Line(fourth, first),
            ),
            closed=True,
        )
    else:
        geometry = decode(cast(type[Geometry], GeometryPath | Circle), geometry_document)
    return m.RegionShape(text(document.require("layer")), geometry)


def _region_shapes(content: Table) -> Table:
    """Decode canonical shape children and accept the former boundary/layers spelling."""
    raw_regions = content.get("regions")
    if raw_regions is None:
        return content
    regions: list[Value] = []
    for raw_region in sequence(raw_regions):
        region = table(raw_region)
        raw_shapes = region.get("shapes")
        if raw_shapes is None:
            if region.get("boundary") is not None or region.get("layers") is not None:
                if {key for key, _ in region.entries} & {"additional_shapes"}:
                    raise PlainEDAError(
                        "BOARD_INVALID_REGION_SHAPE",
                        "Legacy Region source cannot contain additional_shapes.",
                    )
                legacy_layers = tuple(text(value) for value in sequence(region.get("layers", ())))
                if len(legacy_layers) != 1:
                    raise PlainEDAError(
                        "BOARD_INVALID_REGION_SHAPE",
                        "Legacy Region source requires one layer and one boundary.",
                    )
                geometry = decode(
                    cast(type[Geometry], GeometryPath | Circle),
                    table(region.require("boundary")),
                )
                shape = m.RegionShape(legacy_layers[0], geometry)
                region = region.without("boundary", "layers")
                region = region.with_field("shapes", (encode(shape),))
            regions.append(region)
            continue
        if {key for key, _ in region.entries} & {
            "boundary",
            "layers",
            "additional_shapes",
        }:
            raise PlainEDAError(
                "BOARD_INVALID_REGION_SHAPE",
                "Use either shapes or the legacy boundary/layers fields, not both.",
            )
        shapes = tuple(
            _region_shape_from_document(table(raw_shape)) for raw_shape in sequence(raw_shapes)
        )
        if not shapes:
            raise PlainEDAError(
                "BOARD_INVALID_REGION_SHAPE", "A Region must own at least one shape."
            )
        region = region.with_field("shapes", tuple(encode(shape) for shape in shapes))
        regions.append(region)
    return content.with_field("regions", tuple(regions))


def _region_class_names(content: Table) -> Table:
    """Map the source's readable `class` key to the Python-safe `class_name` field."""
    raw_regions = content.get("regions")
    if raw_regions is None:
        return content
    regions: list[Value] = []
    for raw_region in sequence(raw_regions):
        region = table(raw_region)
        rules: list[Value] = []
        for raw_rule in sequence(region.get("class_rules", ())):
            rule = table(raw_rule)
            class_name = rule.get("class")
            if class_name is not None:
                rule = rule.with_field("class_name", class_name).without("class")
            rules.append(rule)
        if rules:
            region = region.with_field("class_rules", tuple(rules))
        regions.append(region)
    return content.with_field("regions", tuple(regions))


def from_data(
    document: Table,
    *,
    footprints: tuple[m.FootprintDefinition, ...] = (),
    attachments: tuple[m.Attachment, ...] = (),
) -> m.Board:
    """Decode resolved section tables; external definitions/assets require graph resolution."""
    if document.get("schema") != m.SCHEMA:
        raise PlainEDAError("SOURCE_DOMAIN_MISMATCH", "Expected plaineda/board/1.")
    allowed = {member.name for member in fields(m.Board)} - {"units", "source_bindings"}
    allowed |= {"schema", "unit", "units", "accuracy"}
    extra = {key for key, _ in document.entries} - allowed
    if extra:
        raise PlainEDAError("UNKNOWN_AUTHORED_FIELD", ", ".join(sorted(extra)), "Board")
    if document.get("footprints") and not footprints:
        raise PlainEDAError(
            "BOARD_DEFINITIONS_REQUIRE_RESOLUTION",
            "Resolve Footprint relationships with source.load before decoding.",
        )
    if document.get("attachments") and not attachments:
        raise PlainEDAError(
            "BOARD_ASSETS_REQUIRE_RESOLUTION",
            "Resolve authored attachment bytes with source.load before decoding.",
        )
    kwargs: dict[str, object] = {}
    for name in m.SECTIONS:
        selected = document.get(name)
        if selected is not None:
            kwargs[name] = _section(name, table(selected))
    for name, kind in (
        ("module_definitions", m.ModuleDefinition),
        ("via_structure_definitions", m.ViaStructureDefinition),
    ):
        kwargs[name] = tuple(
            decode(kind, table(row).without("schema")) for row in sequence(document.get(name, ()))
        )
    kwargs["padstacks"] = tuple(
        Padstack.read(table(row)) for row in sequence(document.get("padstacks", ()))
    )
    legacy_unit = document.get("unit")
    authored_units = document.get("units")
    if (legacy_unit is None) == (authored_units is None):
        raise PlainEDAError(
            "INVALID_BOARD_UNITS",
            "Specify exactly one of 'units' or the legacy 'unit' field.",
            "units",
        )
    construct = cast(Callable[..., m.Board], m.Board)
    unit_name = authored_units if authored_units is not None else legacy_unit
    value = construct(
        EntityId(text(document.require("id"))),
        text(document.require("name")),
        Units(text(unit_name), integer(document.require("accuracy"))),
        footprints=footprints,
        attachments=attachments,
        **kwargs,
    )
    declared_by_name = {d.name.casefold(): d for d in value.properties.definitions}
    builtin_net_props = {"max_via_count", "min_line_width", "max_line_width"}
    for net in value.logical.nets:
        for prop in net.properties:
            k = prop.name.casefold()
            if k in builtin_net_props:
                continue
            decl = declared_by_name.get(k)
            if decl is None or "nets" not in decl.objects:
                raise PlainEDAError(
                    "BOARD_UNDECLARED_PROPERTY",
                    f"Net property '{prop.name}' is not declared for nets in "
                    "properties.definitions.",
                    f"logical.nets[{net.name}].properties[{prop.name}]",
                )
    for shape in value.copper.shapes:
        for prop in shape.properties:
            k = prop.name.casefold()
            decl = declared_by_name.get(k)
            if decl is None or "shapes" not in decl.objects:
                raise PlainEDAError(
                    "BOARD_UNDECLARED_PROPERTY",
                    f"Shape property '{prop.name}' is not declared for shapes in "
                    "properties.definitions.",
                    f"copper.shapes.properties[{prop.name}]",
                )
    return _padstack_names(
        value,
        registry=padstack_registry(
            value.padstacks,
            documents=tuple(table(row) for row in sequence(document.get("padstacks", ()))),
        ),
        strict=True,
    )


def load(path: Path, graph: SourceGraph | None = None) -> Resolved[m.Board]:
    graph = graph or SourceGraph()
    path = path.resolve()
    if path.is_dir():
        path /= "board.toml"
    document = graph.resolve_table(path, expected_schema=m.SCHEMA, allow_compose=False)
    resolved = document
    refs: list[tuple[str, str, Ref, Path]] = []
    for name in m.SECTIONS:
        row = document.get(name)
        if row is not None:
            relationship = table(row)
            # Reusable section composition is explicit; complete Board roots never compose.
            try:
                declared = source(relationship)
            except PlainEDAError as error:
                if name != "placement":
                    raise
                diagnostic = error.diagnostic
                raise PlainEDAError(
                    diagnostic.code,
                    diagnostic.message,
                    f"{graph.owner(relationship, path)}: {name}",
                    diagnostic.remedy,
                    diagnostic.report_path,
                ) from error
            selected = graph.resolve_table(
                declared,
                owner=graph.owner(relationship, path),
                expected_schema=section_schema(name),
            )
            resolved = resolved.with_field(name, selected)
            if isinstance(declared, Ref):
                refs.append(
                    (
                        name,
                        "",
                        declared,
                        graph.locator(declared.locator, graph.owner(relationship, path)),
                    )
                )
    definitions: list[m.FootprintDefinition] = []
    for raw in sequence(document.get("footprints", ())):
        row = table(raw)
        selected = source(row)
        if not isinstance(selected, File | Ref | Inline):
            raise PlainEDAError(
                "COMPOSITION_SCOPE_UNSUPPORTED", "Whole Footprint definitions do not compose."
            )
        if isinstance(selected, File | Ref) and selected.section:
            raise PlainEDAError(
                "BOARD_SELECTED_DEFINITION_UNSUPPORTED",
                "A Footprint definition must select a complete source root "
                "with its own semantic key.",
            )
        owner = graph.owner(row, path)
        with graph.scope() as selection_scope:
            graph.observe(owner)
            manifest = graph.resolve_table(
                selected, owner=owner, expected_schema="plaineda/footprint/1", allow_compose=False
            )
            context = graph.owner(manifest, owner)
            footprint = read_footprint(
                context, graph=graph, manifest=manifest, selection_scope=selection_scope
            )
        definitions.append(m.FootprintDefinition(footprint.id, footprint, selected))
        if isinstance(selected, Ref):
            refs.append(
                ("footprints", footprint.id.value, selected, graph.locator(selected.locator, owner))
            )
    for name, schema in (
        ("padstacks", "plaineda/footprint-padstack/1"),
        ("module_definitions", section_schema("module")),
        ("via_structure_definitions", section_schema("via-structure")),
    ):
        values: list[Table] = []
        for raw in sequence(document.get(name, ())):
            row = table(raw)
            declared = source(row)
            if isinstance(declared, File | Ref) and declared.section:
                raise PlainEDAError(
                    "BOARD_SELECTED_DEFINITION_UNSUPPORTED",
                    "Reusable Board definitions must select complete source roots.",
                )
            owner = graph.owner(row, path)
            selected = graph.resolve_table(
                declared,
                owner=owner,
                expected_schema=schema,
                allow_compose=False,
            )
            values.append(selected)
            if isinstance(declared, Ref):
                refs.append(
                    (
                        name,
                        text(selected.require("name" if name == "padstacks" else "id")),
                        declared,
                        graph.locator(declared.locator, owner),
                    )
                )
        resolved = resolved.with_field(name, tuple(values) if values else None)
    attachments: list[m.Attachment] = []
    for raw in sequence(document.get("attachments", ())):
        row = table(raw)
        if {key for key, _ in row.entries} - {"name", "media_type", "file", "ref"} or bool(
            row.get("file")
        ) == bool(row.get("ref")):
            raise PlainEDAError(
                "BOARD_INVALID_ATTACHMENT",
                "An authored attachment selects one owned file or explicit Ref.",
            )
        form = "file" if row.get("file") is not None else "ref"
        locator = text(row.require(form))
        if form == "file":
            File(locator)  # Validate the shared portable relationship grammar.
        owner = graph.owner(row, path)
        asset = graph.locator(locator, owner)
        payload = graph.read_bytes(asset)
        graph.record(str(owner), str(asset), "asset" if form == "file" else "ref")
        if form == "ref":
            refs.append(("attachments", text(row.require("name")), Ref(locator), asset))
        attachments.append(
            m.Attachment(
                text(row.require("name")),
                text(row.require("media_type")),
                payload,
                asset.name,
                locator if form == "ref" else "",
            )
        )
    try:
        board = from_data(resolved, footprints=tuple(definitions), attachments=tuple(attachments))
    except PlainEDAError as error:
        diagnostic = error.diagnostic
        if diagnostic.location.startswith("placement.components[") and diagnostic.location.endswith(
            "].at"
        ):
            origins = explain(graph, document, field_path(diagnostic.location), path)
            supplying = next((origin for origin in reversed(origins) if origin.source), None)
            if supplying is not None:
                field = ".".join(supplying.declaration or supplying.field)
                raise PlainEDAError(
                    diagnostic.code,
                    diagnostic.message,
                    f"{supplying.source}: {field}",
                    diagnostic.remedy,
                    diagnostic.report_path,
                ) from error
        if diagnostic.code != "BOARD_ZONE_INTERIOR_OVERLAP":
            raise
        fields = getattr(error, "locations", ())
        if not fields:
            raise
        locations: list[str] = []
        seen: set[str] = set()
        for field in fields:
            for origin in explain(graph, document, field_path(field), path):
                location = f"{origin.source}: {'.'.join(origin.field)}"
                if location not in seen:
                    seen.add(location)
                    locations.append(location)
        raise PlainEDAError(
            diagnostic.code,
            diagnostic.message,
            "; ".join(locations),
            diagnostic.remedy,
            diagnostic.report_path,
        ) from error
    binding_values = _binding_values(board) if refs else {}
    board = replace(
        board,
        source_bindings=tuple(
            m.SourceBinding(
                scope,
                key,
                relationship,
                target,
                digest(canonical_value(binding_values[scope, key])),
            )
            for scope, key, relationship, target in refs
        ),
    )
    canonical = data(board)
    return Resolved(board, canonical, digest(canonical), graph.snapshot(), ())


def canonical_value(value: Value, context: str = "", owner: str = "") -> Value:
    """Preserve semantic sequences and sort the remaining record collections."""
    if context == "state" and owner == "footprints":
        return value  # Footprint canonical semantics belong to its shared codec.
    if isinstance(value, Table):
        return Table(
            tuple((key, canonical_value(selected, key, context)) for key, selected in value.entries)
        )
    if isinstance(value, tuple):
        rows = tuple(canonical_value(row, context, owner) for row in value)
        # All Board record collections are set-like except these semantic sequences.
        semantic = (
            context == "segments"
            or context == "vias"
            and owner in {"rules", "sets"}
            or context == "layers"
            and owner == "stackups"
            or context == "csets"
            and owner in {"constraints", ""}
            or context == "layers"
            and owner == "csets"
            or context == "names"
            and owner == "layers"
            or context == "pins"
            and owner == "schedules"
            or context == "nets"
            and owner in {"buses", "xnets"}
            or context == "bridge_pins"
            and owner == "xnets"
        )
        # Coordinate pairs, control-point arrays and polygon vertices are geometry.
        if semantic or not rows or not isinstance(rows[0], Table | str):
            return rows
        return sort_rows(rows)
    return value


def _padstack_names(
    board: m.Board, *, registry: dict[str, Padstack] | None = None, strict: bool = False
) -> m.Board:
    registry = padstack_registry(board.padstacks) if registry is None else registry

    def visit(value: object) -> object:
        if isinstance(value, m.PinOverride):
            recipe = registry.get(value.padstack) if value.padstack is not None else None
            if (
                value.padstack is not None
                and recipe is not None
                and value.padstack != recipe.name
                and any(
                    padstack.name == value.padstack
                    for definition in board.footprints
                    for padstack in Sources.resolved(definition.footprint).padstacks
                )
            ):
                raise PlainEDAError(
                    "PADSTACK_REFERENCE_CONFLICT",
                    "A Board recipe alias conflicts with a Footprint recipe name.",
                    value.padstack,
                )
            return replace(value, padstack=recipe.name) if recipe is not None else value
        if isinstance(value, m.Via | m.ViaLocator):
            recipe = registry.get(value.padstack)
            if recipe is None and strict:
                raise PlainEDAError(
                    "BOARD_UNDECLARED_PADSTACK",
                    "Use a declared native padstack name.",
                    value.padstack,
                )
            return replace(value, padstack=recipe.name) if recipe is not None else value
        if isinstance(value, PadstackChoice):
            recipe = registry.get(value.id.value) if value.id is not None else None
            return replace(value, id=PadstackRef(recipe.name)) if recipe is not None else value
        if isinstance(value, tuple):
            return tuple(visit(item) for item in cast(tuple[object, ...], value))
        if (
            is_dataclass(value)
            and not isinstance(value, type)
            and type(value).__module__ == m.__name__
        ):
            changes = {member.name: visit(getattr(value, member.name)) for member in fields(value)}
            return replace(value, **changes)
        return value

    return cast(m.Board, visit(board))


def _canonical_csets(board: m.Board) -> m.Board:
    from plaineda.board.validation import normalized_csets

    csets = normalized_csets(board)
    if csets and csets != board.constraints.csets:
        return replace(board, constraints=replace(board.constraints, csets=csets))
    return board


def data(board: m.Board, *, semantic_routing: bool = True) -> Table:
    board = _canonical_csets(_padstack_names(board))
    fields_: list[tuple[str, Value]] = [
        ("schema", m.SCHEMA),
        ("id", board.id.value),
        ("name", board.name),
        ("units", board.units.name),
        ("accuracy", board.units.accuracy),
    ]
    for name in m.SECTIONS:
        encoded = _section_encoded(getattr(board, name), semantic_routing=semantic_routing)
        if encoded.entries:
            fields_.append((name, encoded.with_field("schema", section_schema(name))))
    if board.footprints:
        fields_.append(
            (
                "footprints",
                tuple(
                    Table(
                        (
                            ("id", definition.id.value),
                            ("state", definition.footprint.semantic_state),
                        )
                    )
                    for definition in board.footprints
                ),
            )
        )
    for name in ("padstacks", "module_definitions", "via_structure_definitions"):
        selected = cast(tuple[object, ...], getattr(board, name))
        if selected:
            fields_.append((name, tuple(encode(row) for row in selected)))
    if board.attachments:
        fields_.append(
            (
                "attachments",
                tuple(
                    table(
                        freeze(
                            {
                                "name": attachment.name,
                                "media_type": attachment.media_type,
                                "sha256": hashlib.sha256(attachment.payload).hexdigest(),
                            }
                        )
                    )
                    for attachment in board.attachments
                ),
            )
        )
    return table(canonical_value(Table(tuple(sorted(fields_)))))


def write_source(
    board: m.Board,
    path: Path,
    *,
    final_manifest: Path | None = None,
    authored_routing: bool = False,
) -> Path:
    """Write a package, optionally retaining authored route defaults and width assignments."""
    board = _canonical_csets(_padstack_names(board))
    if any(
        binding.scope == "padstacks"
        and binding.key not in {recipe.name for recipe in board.padstacks}
        for binding in board.source_bindings
    ):
        raise PlainEDAError(
            "BOARD_SHARED_SOURCE_CHANGED",
            "Edit or remove the explicit shared padstack relationship before changing its key.",
            "padstacks",
        )
    path = path.resolve()
    if path.suffix.lower() != ".toml":
        path /= "board.toml"
    if path.exists():
        raise PlainEDAError(
            "DESTINATION_EXISTS", "Source writing requires fresh caller-owned staging.", str(path)
        )
    final_manifest = final_manifest.resolve() if final_manifest is not None else path
    package = layout(path)
    root = blank(board.name, board.id.value, board.units.name, board.units.accuracy)
    bindings = {(binding.scope, binding.key): binding for binding in board.source_bindings}
    for name in m.SECTIONS:
        selected = _section_encoded(getattr(board, name))
        reference = _shared(bindings, name, "", selected, final_manifest.parent)
        if reference is not None:
            root = root.with_field(name, reference)
            continue
        if not selected.entries:
            continue
        if authored_routing and name == "routing":
            selected = _section_encoded(board.routing, authored_routing=True)
        child = package.child(name + ".toml")
        _write(child, table(canonical_value(selected)).with_field("schema", section_schema(name)))
        relationship = Table((("file", child.relative_to(path.parent).as_posix()),))
        if name not in {"copper", "drawing", "logical", "placement", "routing"}:
            relationship = relationship.with_field("schema", section_schema(name))
        root = root.with_field(name, relationship)
    definitions: list[Table] = []
    definition_names = filenames(
        tuple((definition.id.value, definition.id.value) for definition in board.footprints)
    )
    for definition in sorted(board.footprints, key=lambda item: item.id.value):
        relationship = definition.relationship
        if (
            isinstance(relationship, File | Ref)
            and relationship.schema
            and relationship.schema != "plaineda/footprint/1"
        ):
            raise PlainEDAError(
                "SOURCE_DOMAIN_MISMATCH",
                "Wrong Footprint relationship schema.",
                definition.id.value,
            )
        if isinstance(relationship, Ref):
            binding = bindings.get(("footprints", definition.id.value))
            target = None
            if binding is not None and binding.relationship == relationship:
                target = binding.target
                if digest(canonical_value(definition.footprint.semantic_state)) != binding.digest:
                    raise PlainEDAError(
                        "BOARD_SHARED_SOURCE_CHANGED",
                        "The shared Footprint changed without an explicit relationship edit.",
                        f"footprints[id={definition.id.value}]",
                        "Edit the shared source deliberately or replace its Ref with owned source.",
                    )
            locator = _ref_locator(relationship.locator, target, final_manifest.parent)
            definitions.append(
                _reference_data(relationship, locator).with_field("id", definition.id.value)
            )
            continue
        child_root = package.child("footprints") / Path(definition_names[definition.id.value]).stem
        footprint = definition.footprint
        manifest = footprint.manifest_path
        if manifest is not None and footprint.snapshot is not None:
            footprint.snapshot.verify()
            graph = SourceGraph()
            copied = clone(
                graph,
                manifest,
                final_manifest.parent / child_root.relative_to(path.parent) / "footprint.toml",
                identity=footprint.id.value,
                name=footprint.name,
                rewrite_document=clone_document,
                snapshot=footprint.snapshot,
                root_document=footprint.manifest if isinstance(relationship, Inline) else None,
            )
            copied.write(child_root)
        else:
            child_root.parent.mkdir(parents=True, exist_ok=True)
            Sources.resolved(footprint).stage(child_root)
        definitions.append(
            Table(
                tuple(
                    sorted(
                        (
                            (
                                "file",
                                (child_root / "footprint.toml").relative_to(path.parent).as_posix(),
                            ),
                            ("id", definition.id.value),
                        )
                    )
                )
            )
        )
    if definitions:
        root = root.with_field("footprints", tuple(definitions))
    for name, kind in (
        ("padstacks", "padstack"),
        ("module_definitions", "module"),
        ("via_structure_definitions", "via-structure"),
    ):
        entries: list[Table] = []
        collection = cast(tuple[object, ...], getattr(board, name))
        rows = tuple(table(encode(item)) for item in collection)
        key_field = "name" if name == "padstacks" else "id"
        names = filenames(
            tuple((text(row.require(key_field)), text(row.require(key_field))) for row in rows)
        )
        for row in rows:
            identity = text(row.require(key_field))
            schema = (
                "plaineda/footprint-padstack/1" if name == "padstacks" else section_schema(kind)
            )
            reference = _shared(bindings, name, identity, row, final_manifest.parent)
            if reference is not None:
                entries.append(reference)
                continue
            child = package.child(name) / names[identity]
            _write(child, row.with_field("schema", schema))
            entries.append(
                Table(
                    tuple(
                        sorted(
                            (
                                ("file", child.relative_to(path.parent).as_posix()),
                                ("schema", schema),
                            )
                        )
                    )
                )
            )
            if name != "padstacks":
                entries[-1] = entries[-1].with_field("id", identity)
        if entries:
            root = root.with_field(name, tuple(entries))
    attachments: list[Table] = []
    for attachment in sorted(board.attachments, key=lambda item: item.name):
        row = Table((("media_type", attachment.media_type), ("name", attachment.name)))
        if attachment.reference:
            ref = attachment.reference
            if not logical_reference(ref):
                binding = bindings.get(("attachments", attachment.name))
                target = (
                    binding.target
                    if binding is not None and binding.relationship.locator == ref
                    else (final_manifest.parent / ref).resolve()
                )
                if target.is_file() and target.read_bytes() != attachment.payload:
                    raise PlainEDAError(
                        "BOARD_SHARED_SOURCE_CHANGED",
                        "Resolved shared attachment changed without an explicit relationship edit.",
                        "attachments",
                        "Edit the shared asset deliberately or replace its Ref with owned payload.",
                    )
                ref = _ref_locator(ref, target, final_manifest.parent)
            row = row.with_field("ref", ref)
        else:
            child = (
                package.child("assets")
                / hashlib.sha256(attachment.payload).hexdigest()[:16]
                / attachment.filename
            )
            child.parent.mkdir(parents=True, exist_ok=True)
            child.write_bytes(attachment.payload)
            row = row.with_field("file", child.relative_to(path.parent).as_posix())
        attachments.append(row)
    if attachments:
        root = root.with_field("attachments", tuple(attachments))
    _write(path, root)
    return path


def _write(path: Path, document: Table) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dumps(document), encoding="utf-8", newline="\n")


def _binding_values(board: m.Board) -> dict[tuple[str, str], Value]:
    board = _padstack_names(board)
    result: dict[tuple[str, str], Value] = {
        (name, ""): _section_encoded(getattr(board, name)) for name in m.SECTIONS
    }
    for definition in board.footprints:
        result["footprints", definition.id.value] = definition.footprint.semantic_state
    for scope in ("padstacks", "module_definitions", "via_structure_definitions"):
        for value in cast(tuple[object, ...], getattr(board, scope)):
            row = table(encode(value))
            result[scope, text(row.require("name" if scope == "padstacks" else "id"))] = row
    for attachment in board.attachments:
        result["attachments", attachment.name] = hashlib.sha256(attachment.payload).hexdigest()
    return result


def _ref_locator(locator: str, target: Path | None, owner: Path) -> str:
    if logical_reference(locator) or Path(locator).is_absolute() or target is None:
        return locator
    if (owner / locator).resolve() == target.resolve():
        return locator
    try:
        return Path(os.path.relpath(target, start=owner)).as_posix()
    except ValueError:
        return str(target)


def _reference_data(relationship: Ref, locator: str) -> Table:
    row = Table((("ref", locator),))
    if relationship.identity:
        row = row.with_field("id", relationship.identity)
    if relationship.schema:
        row = row.with_field("schema", relationship.schema)
    if relationship.section:
        row = row.with_field("section", ".".join(relationship.section))
    return row


def _shared(
    bindings: dict[tuple[str, str], m.SourceBinding],
    scope: str,
    key: str,
    selected: Value,
    owner: Path,
) -> Table | None:
    binding = bindings.get((scope, key))
    if binding is None:
        return None
    if digest(canonical_value(selected)) != binding.digest:
        raise PlainEDAError(
            "BOARD_SHARED_SOURCE_CHANGED",
            "The resolved shared value changed without an explicit relationship edit.",
            scope,
            "Edit the shared source deliberately or replace its Ref with owned source.",
        )
    relationship = binding.relationship
    return _reference_data(relationship, _ref_locator(relationship.locator, binding.target, owner))


def required_features(board: m.Board) -> tuple[Feature, ...]:
    result = {Feature.BLANK}
    if board.design != m.BoardDesign():
        result.add(Feature.DESIGN)
    if board.padstacks or board.module_definitions or board.via_structure_definitions:
        result.add(Feature.DEFINITIONS)
    if board.via_structure_definitions:
        result.add(Feature.VIA_STRUCTURE)
    if board.module_definitions:
        result.add(Feature.MODULE_DEFINITION)
    for name, feature in (
        ("technology", Feature.TECHNOLOGY),
        ("logical", Feature.LOGICAL),
        ("placement", Feature.PLACEMENT),
        ("routing", Feature.ROUTING),
        ("drawing", Feature.DRAWING),
        ("manufacturing", Feature.MANUFACTURING),
    ):
        if (
            bool(_section_encoded(board.technology).entries)
            if name == "technology"
            else getattr(board, name) != m.SECTIONS[name]()
        ):
            result.add(feature)
    if any(
        isinstance(item.geometry, GeometryPath) and len(item.geometry.segments) > 1
        for item in board.drawing.geometry
    ):
        result.add(Feature.DRAWING_MULTI_SEGMENT)
    constraint_model = replace(
        board.constraints,
        csets=(),
        net_classes=(),
        class_pairs=(),
        modes=(),
        regions=(),
        overrides=(),
    )
    if constraint_model != m.BoardConstraints():
        result.add(Feature.CONSTRAINTS)
    if board.constraints.modes:
        result.add(Feature.CONSTRAINT_MODES)
    if board.constraints.csets:
        result.add(Feature.CONSTRAINT_CSETS)
        if any(
            cset.family == "physical" and any(rule.name == "vias" for rule in cset.rules)
            for cset in board.constraints.csets
        ):
            result.add(Feature.CONSTRAINT_VIA_LIST)
    if board.constraints.overrides:
        result.add(Feature.CONSTRAINT_OVERRIDES)
    if board.constraints.net_classes:
        result.add(Feature.NET_CLASSES)
    if board.constraints.class_pairs:
        result.add(Feature.CLASS_CLASS_SPACING)
    if board.constraints.regions:
        result.add(Feature.REGIONS)
        from plaineda.board.constraints import characterized_region_rectangle

        if any(
            not characterized_region_rectangle(shape.geometry)
            for region in board.constraints.regions
            for shape in region.shapes
        ):
            result.add(Feature.REGION_GENERAL_GEOMETRY)
    if any(
        net.csets.physical or net.csets.spacing or net.csets.same_net or net.csets.electrical
        for net in board.logical.nets
    ):
        result.add(Feature.CONSTRAINT_ASSIGNMENTS)
    if (
        board.properties.definitions
        or any(
            component.properties or any(override.properties for override in component.pin_overrides)
            for component in board.placement.components
        )
        or any(shape.properties for shape in board.copper.shapes)
    ):
        result.add(Feature.PROPERTY_DICTIONARY)
    if board.properties.values or board.properties.assignments or board.properties.groups:
        result.add(Feature.PROPERTIES)
    if board.footprints:
        result.add(Feature.PLACEMENT)
    if board.technology.zones:
        result.add(Feature.RIGID_FLEX)
    if board.manufacturing.backdrill is not None:
        result.add(Feature.BACKDRILL)
    if board.attachments:
        result.add(Feature.ATTACHMENTS)
    if board.placement.modules:
        result.add(Feature.MODULE)
    if board.placement.via_structures:
        result.add(Feature.VIA_STRUCTURE)
    if board.routing.via_arrays:
        result.add(Feature.VIA_ARRAY)
    if board.technology.dynamic_fillet is not None:
        result.add(Feature.DYNAMIC_FILLET)
    for route in board.routing.routes:
        if route.fixed:
            result.add(Feature.ROUTE_FIXED)
        if route.dynamic_fillet is not None:
            result.add(Feature.DYNAMIC_FILLET)
        for segment in route.segments:
            if segment.taper is not None:
                result.add(Feature.TAPER)
            if segment.static_fillet is not None:
                result.add(Feature.STATIC_FILLET)
            if segment.route_tab is not None:
                result.add(Feature.ROUTE_TAB)
    for shape in board.copper.shapes:
        result.add(
            Feature.COPPER_STATIC if shape.kind == m.ShapeKind.STATIC else Feature.COPPER_DYNAMIC
        )
    return tuple(sorted(result))
