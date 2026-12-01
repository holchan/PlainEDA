"""Board capabilities behind the same source operations as the other CAD engines."""

import re
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from plaineda.application import (
    BuildRequest,
    Context,
    CreateRequest,
    Descriptor,
    ExtractRequest,
    FieldReading,
    Loaded,
    Result,
    SourceType,
    create_source,
    creation_units,
    require_template_creation_units,
)
from plaineda.board import engine, source
from plaineda.board._codec import route as decode_route
from plaineda.board.model import Board, Route
from plaineda.core.composition import field_part, field_path, lookup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, canonical_json, freeze, sequence, table
from plaineda.core.project import preference_snapshot
from plaineda.core.provenance import Provenance, explain
from plaineda.core.source_graph import Resolved, SourceGraph
from plaineda.core.source_graph import source as relationship
from plaineda.core.source_text import patch_strings
from plaineda.footprint.sources import clone_document


def create(request: CreateRequest, context: Context) -> Result:
    units = creation_units(request)

    def load_created(path: Path, graph: SourceGraph) -> Resolved[Board]:
        resolved = _load_source(path, graph)
        if request.template is not None:
            require_template_creation_units(request, resolved.value.units, "board")
        return resolved

    return create_source(
        request,
        context,
        domain="board",
        schema="plaineda/board/1",
        blank=lambda identity, name: source.blank(name, identity, units.name, units.accuracy),
        loader=load_created,
        rewrite_document=clone_document,
        layout=source.layout,
        library=False,
    )


def load(path: Path, context: Context, graph: SourceGraph) -> Loaded:
    resolved = _load_source(path, graph)
    document = source.data(resolved.value, semantic_routing=False)
    semantic = source.data(resolved.value)
    return Loaded(
        "board",
        document,
        semantic,
        resolved.snapshot,
        resolved.origins,
        inspection=lambda: _inspection(resolved.value, document),
    )


def _load_source(path: Path, graph: SourceGraph) -> Resolved[Board]:
    try:
        return source.load(path, graph)
    except PlainEDAError as error:
        diagnostic = error.diagnostic
        if diagnostic.code != "BOARD_NONCONDUCTOR_LAYER":
            raise
        root = path.resolve()
        if root.is_dir():
            root /= "board.toml"
        location = _conductor_source_location(graph, root, diagnostic.location)
        raise PlainEDAError(
            diagnostic.code,
            diagnostic.message,
            location or diagnostic.location,
            diagnostic.remedy,
            diagnostic.report_path,
        ) from error


def _conductor_source_location(graph: SourceGraph, path: Path, location: str) -> str:
    match = re.fullmatch(
        r"(?:(module_definitions|via_structure_definitions)\[id=([^]]+)\]\.)?"
        r"(routing|copper)\.(routes|vias|shapes)\[index=(\d+)\]\.(layer|from_layer|to_layer)",
        location,
    )
    if match is None:
        return ""
    definition_collection, definition_id, section_name, collection, row_index, _field = (
        match.groups()
    )
    owner = path
    document = graph.document(path)
    if definition_collection and definition_id:
        rows = sequence(document.get(definition_collection, ()))
        for raw in rows:
            row = table(raw)
            declared = relationship(row)
            target = graph.resolve_table(declared, owner=graph.owner(row, path))
            if str(target.get("id", "")) == definition_id:
                document = target
                owner = graph.owner(target, path)
                break
        else:
            return ""
    section = document.get(section_name)
    if section is None:
        return ""
    section_table = table(section)
    if any(section_table.get(key) is not None for key in ("file", "ref", "compose", "inline")):
        document = graph.resolve_table(
            relationship(section_table), owner=graph.owner(section_table, owner)
        )
        owner = graph.owner(document, owner)
    else:
        document = section_table
        owner = graph.owner(section_table, owner)

    rows = sequence(document.get(collection, ()))
    row = table(rows[int(row_index)])
    owner = graph.field_owner(row, _field, graph.owner(row, owner))
    authored = graph.document(owner)
    matches: list[Table] = []

    def find(value: Value) -> None:
        if isinstance(value, Table):
            if value == row:
                matches.append(value)
            for _, child in value.entries:
                find(child)
        elif isinstance(value, tuple):
            for child in value:
                find(child)

    find(authored)
    exact = [candidate for candidate in matches if candidate is row]
    candidates = exact or matches
    if len(candidates) != 1:
        return f"{owner}: {location}"
    selected = candidates[0]
    marker = "plaineda_diagnostic_" + uuid4().hex

    def mark(value: Value) -> Value:
        if value is selected:
            return selected.with_field(_field, marker)
        if isinstance(value, Table):
            return Table(tuple((key, mark(child)) for key, child in value.entries))
        if isinstance(value, tuple):
            return tuple(mark(child) for child in value)
        return value

    source_text = graph.read_bytes(owner).decode("utf-8")
    marked = patch_strings(source_text, authored, table(mark(authored)))
    line = marked.count("\n", 0, marked.index(marker)) + 1
    return f"{owner}:{line}: {location}"


def _inspection(board: Board, document: Table) -> Table:
    required = source.required_features(board)
    try:
        from plaineda.native.allegro.board.port import PROFILE, preflight
    except ModuleNotFoundError as error:
        missing = error.name or str(error)
        if missing != "plaineda.native" and not missing.startswith("plaineda.native."):
            raise
        return document.with_field(
            "native_capabilities",
            table(
                freeze(
                    {
                        "required": tuple({"feature": str(feature)} for feature in required),
                        "preflight": {
                            "status": "unavailable",
                            "code": "BOARD_NATIVE_PROFILE_UNAVAILABLE",
                            "reason": f"Native profile adapter module is unavailable: {missing}",
                        },
                    }
                )
            ),
        )

    planning = {"status": "supported"}
    try:
        preflight(board)
    except PlainEDAError as error:
        diagnostic = error.diagnostic
        planning = {
            "status": "unsupported",
            "code": diagnostic.code,
            "reason": diagnostic.message,
            "location": diagnostic.location,
        }
    return document.with_field(
        "native_capabilities",
        table(
            freeze(
                {
                    "profile": PROFILE.name,
                    "required": tuple(
                        {
                            "feature": str(feature),
                            "status": str(PROFILE.gate(feature).status),
                            "reason": PROFILE.gate(feature).reason,
                        }
                        for feature in required
                    ),
                    "preflight": planning,
                }
            )
        ),
    )


def _source_query(
    value: Loaded, graph: SourceGraph, owner: Path, path: tuple[str, ...]
) -> tuple[str, ...] | None:
    """Translate canonical collection positions to actual authored row positions.

    Keyed records bind by their natural key; anonymous records require exact
    canonical content. A normalized/repartitioned record is derived and must not
    borrow the provenance of an unrelated raw ordinal.
    """
    view: Value = value.document
    raw: Value = graph.document(owner)
    mapped: list[str] = []
    context = ""
    for part in path:
        if not isinstance(raw, Table) or not isinstance(view, Table):
            return None
        raw = graph.resolve_table(relationship(raw), owner=graph.owner(raw, owner))
        selected = lookup(view, (part,))
        name, selector = field_part(part)
        mapped_part = part
        if selector:
            candidates = sequence(raw.get(name, ()))
            natural = next(
                (
                    (key,)
                    for key in ("id", "name", "refdes")
                    if isinstance(selected, Table) and isinstance(selected.get(key), str)
                ),
                (),
            )
            if context == "constraints" and name == "csets":
                natural = ("family", "name")
            matches: list[int] = []
            for index, candidate in enumerate(candidates):
                resolved: Value = (
                    graph.resolve_table(
                        relationship(candidate), owner=graph.owner(candidate, owner)
                    )
                    if isinstance(candidate, Table)
                    else candidate
                )
                if natural and isinstance(resolved, Table) and isinstance(selected, Table):
                    equal = all(resolved.get(key) == selected.get(key) for key in natural)
                else:
                    equal = selected is not None and canonical_json(
                        source.canonical_value(resolved, name, context)
                    ) == canonical_json(selected)
                if equal:
                    matches.append(index)
            if len(matches) != 1:
                return None
            mapped_part = (
                f"{name}[refdes={canonical_json(selected.require('refdes'))}]"
                if context == "placement" and name == "components" and isinstance(selected, Table)
                else f"{name}[index={matches[0]}]"
            )
        mapped.append(mapped_part)
        child = lookup(raw, (mapped_part,))
        if child is None:
            return (*mapped, *path[len(mapped) :])
        owner = graph.field_owner(raw, name, owner)
        raw, view, context = child, selected if selected is not None else Table(), name
    return tuple(mapped)


def provenance(value: Loaded, path: tuple[str, ...]) -> tuple[Provenance, ...]:
    if value.graph is None or value.path is None:
        raise PlainEDAError("MISSING_SOURCE_CONTEXT", "Explanation requires a source closure.")
    graph, owner = value.graph, value.path
    if not path:
        return explain(graph, graph.document(owner), path, owner)
    first = path[0]
    if first == "native_capabilities":
        return (Provenance("default/derived", field=path),)
    # The semantic view sorts named collections. Its structural positions must
    # not accidentally select a different authored relationship in raw TOML.
    if first.startswith("footprints["):
        selected = table(lookup(value.document, (first,)))
        first = f"footprints[id={selected.require('id')}]"
        path = (first, *path[1:])
    if first.startswith("footprints[") and len(path) > 2 and path[1] == "state":
        from plaineda.footprint.application import provenance as footprint_provenance

        selected = table(lookup(value.document, (first,)))
        board = source.load(owner, graph).value
        definition = next(item for item in board.footprints if item.id.value == selected.get("id"))
        footprint = definition.footprint
        projected = Loaded(
            "footprint",
            footprint.manifest,
            footprint.semantic_state,
            graph.snapshot(),
            path=footprint.manifest_path or owner,
            graph=graph,
        )
        return footprint_provenance(projected, path[2:])
    if first.startswith("attachments[") and len(path) > 1 and path[1] == "sha256":
        selected = table(lookup(value.document, (first,)))
        board = source.load(owner, graph).value
        asset = next(item for item in board.attachments if item.name == selected.get("name"))
        return (
            Provenance(
                "derived-from-shared-asset" if asset.reference else "derived-from-owned-asset",
                field=path,
            ),
        )
    query = _source_query(value, graph, owner, path)
    if query is None:
        return (Provenance("default/derived", field=path),)
    return explain(graph, graph.document(owner), query, owner)


def _ordered_physical_route(route: Route) -> Route:
    width = route.segments[0].width
    if width is None:
        width = route.width
    return replace(
        route,
        width=width,
        segments=tuple(
            replace(segment, width=segment.width if segment.width is not None else route.width)
            for segment in route.segments
        ),
    )


def read(value: Loaded, path: tuple[str, ...]) -> FieldReading | None:
    """Read derived native capabilities, via coverage or effective segment widths."""
    if path and path[0] == "native_capabilities":
        selected = lookup(value.display, path)
        if selected is None:
            return None
        return FieldReading(selected, (Provenance("default/derived", field=path),))
    if (
        len(path) >= 3
        and path[0] == "routing"
        and field_part(path[1])[0] == "vias"
        and field_part(path[1])[1]
        and path[2] == "span_coverage"
    ):
        from plaineda.board.source_selectors import inspected_routing
        from plaineda.board.via_coverage import span_coverage

        row = lookup(value.document, path[:2])
        if row is None:
            return None
        if value.graph is None or value.path is None:
            raise PlainEDAError("MISSING_SOURCE_CONTEXT", "Reading requires a source closure.")
        graph, owner = value.graph, value.path
        graph.snapshot().verify()
        board = source.load(owner, graph).value
        rows = sequence(table(value.document.require("routing")).get("vias", ()))
        index = next(index for index, item in enumerate(rows) if item is row)
        via, via_owner = inspected_routing(board)[1][index]
        coverage = span_coverage(board, via, via_owner)
        # Geometry fields use the same inspected Board view as all other readings.
        fields = [str(field) for field in sequence(coverage.require("fields"))]
        recipe_path = (f"padstacks[name={canonical_json(via.padstack)}]",)
        recipe_row = lookup(value.document, recipe_path)
        if isinstance(recipe_row, Table):
            for pad_index, pad in enumerate(sequence(recipe_row.get("pads", ()))):
                if isinstance(pad, Table) and pad.get("category") == "REGULAR":
                    fields.append(f"{recipe_path[0]}.pads[index={pad_index}]")
        origins = tuple(
            dict.fromkeys(
                origin for field in fields for origin in provenance(value, field_path(field))
            )
        )
        selected = lookup(coverage, path[3:])
        graph.snapshot().verify()
        return FieldReading(selected, origins) if selected is not None else None
    if (
        len(path) != 4
        or field_part(path[0]) != ("routing", "")
        or field_part(path[1])[0] != "routes"
        or not field_part(path[1])[1]
        or field_part(path[2])[0] != "segments"
        or not field_part(path[2])[1]
        or field_part(path[3]) != ("width", "")
    ):
        return None
    route_row = lookup(value.document, path[:2])
    segment_row = lookup(value.document, path[:3])
    if route_row is None or segment_row is None:
        return None
    resolved = decode_route(table(route_row))
    segment_rows = sequence(table(route_row).require("segments"))
    segment_index = next(index for index, row in enumerate(segment_rows) if row is segment_row)
    segment = resolved.segments[segment_index]
    if segment.taper is not None:
        return None
    if value.graph is None or value.path is None:
        raise PlainEDAError("MISSING_SOURCE_CONTEXT", "Reading requires a source closure.")
    graph, owner = value.graph, value.path
    graph.snapshot().verify()
    root = graph.resolve_table(owner, allow_compose=False)
    declaration = table(root.require("routing"))
    authored = graph.resolve_table(relationship(declaration), owner=graph.owner(declaration, owner))
    rows = tuple(table(row) for row in sequence(authored.get("routes", ())))
    physical = _ordered_physical_route(resolved)
    matches = [
        index
        for index, row in enumerate(rows)
        if _ordered_physical_route(decode_route(row)) == physical
    ]
    origins = (Provenance("default/derived", field=path),)
    if len(matches) == 1:
        index = matches[0]
        raw_segment = table(sequence(rows[index].require("segments"))[segment_index])
        query = ("routing", f"routes[index={index}]", "width")
        if raw_segment.get("width") is not None:
            query = (*query[:2], f"segments[index={segment_index}]", "width")
        origins = explain(graph, graph.document(owner), query, owner)
    graph.snapshot().verify()
    return FieldReading(
        segment.width if segment.width is not None else resolved.width,
        origins,
        str(value.document.require("units")),
    )


def build(request: BuildRequest, context: Context, loaded: Loaded) -> Result:
    from plaineda.native.allegro.board.port import connect

    if request.output is None:
        raise PlainEDAError("DESTINATION_REQUIRED", "Select --output FILE.brd.")
    if loaded.path is None or loaded.graph is None:
        raise PlainEDAError("MISSING_SOURCE_CONTEXT", "Build requires a resolved source closure.")
    path = engine.build(
        loaded.path,
        request.output,
        context.state(request.output),
        connect(request.cadence_root, request.controls.product, request.timeout),
        replace=request.replace,
        graph=loaded.graph,
    )
    return Result(path, table(freeze({"path": str(path.resolve()), "verified": True})))


def extract(request: ExtractRequest, context: Context) -> Result:
    from plaineda.native.allegro.board.port import connect

    destination = request.destination
    project_unit = context.project.units if context.project is not None else None
    project_accuracy = context.project.accuracy if context.project is not None else None
    project_snapshot = preference_snapshot(
        context.project, unit=request.unit, accuracy=request.accuracy
    )
    report_output = (
        context.state(destination) / "extraction-reports" / f"{uuid4()}.toml"
        if request.unit is not None
        or request.accuracy is not None
        or project_unit is not None
        or project_accuracy is not None
        else None
    )
    operation_report = context.state(destination) / "extraction-reports" / f"{uuid4()}.toml"
    path = engine.extract(
        request.native,
        destination,
        context.state(destination),
        connect(request.cadence_root, request.product, request.timeout),
        replace=request.replace,
        keep_previous=request.keep,
        unit=request.unit,
        accuracy=request.accuracy,
        project_unit=project_unit,
        project_accuracy=project_accuracy,
        project_snapshot=project_snapshot,
        report_output=report_output,
        mode=request.mode,
        operation_report_output=operation_report,
    )
    result = {"path": str(path.resolve()), "verified": True}
    result["report_path"] = str(operation_report.resolve())
    if report_output is not None:
        result["unit_conversion_report"] = str(report_output.resolve())
    return Result(path, table(freeze(result)))


def inspect_summary(value: Loaded) -> tuple[tuple[str, str], ...]:
    document = value.document

    def count(section: str, collection: str) -> int:
        selected = document.get(section, Table())
        return len(sequence(table(selected).get(collection, ())))

    def names(collection: str, defaults: set[str]) -> int:
        technology = table(document.get("technology", Table()))
        return len(
            defaults
            | {str(table(row).require("name")) for row in sequence(technology.get(collection, ()))}
        )

    capability = table(value.display.get("native_capabilities", Table()))
    unsupported = sum(
        table(row).get("status") not in {None, "supported"}
        for row in sequence(capability.get("required", ()))
    )
    if table(capability.get("preflight", Table())).get("status") == "unsupported":
        unsupported = max(unsupported, 1)
    planning = table(capability.get("preflight", Table()))
    availability = (
        (("Native preflight", str(planning.get("reason"))),)
        if planning.get("status") == "unavailable"
        else ()
    )
    return (
        ("Source key", str(document.get("id"))),
        ("Name", str(document.get("name"))),
        (
            "Units",
            f"{document.get('units', document.get('unit'))} / accuracy {document.get('accuracy')}",
        ),
        ("Layers", str(names("layers", {"TOP", "BOTTOM"}))),
        ("Stackups", str(names("stackups", {"PRIMARY"}))),
        ("Flex zones", str(count("technology", "zones"))),
        ("Footprint definitions", str(len(sequence(document.get("footprints", ()))))),
        ("Components", str(count("placement", "components"))),
        ("Nets", str(count("logical", "nets"))),
        ("Routes", str(count("routing", "routes"))),
        ("Vias", str(count("routing", "vias"))),
        ("Copper shapes", str(count("copper", "shapes"))),
        ("Native capability gates", str(unsupported)),
        *availability,
        ("Native target", "Allegro BRD; capabilities depend on the active profile"),
    )


def descriptors() -> tuple[Descriptor, ...]:
    from plaineda.board.reference import provide

    return (
        Descriptor(
            "board",
            "board",
            (SourceType("plaineda/board/1"),),
            load,
            create=create,
            build=build,
            extract=extract,
            summary=inspect_summary,
            reference=provide,
            provenance=provenance,
            read=read,
            native_inputs=(".brd",),
            native_outputs=(".brd",),
            manifests=("board.toml",),
            build_controls=frozenset({"product"}),
            debug_extraction=True,
        ),
    )
