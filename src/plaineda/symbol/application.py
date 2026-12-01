"""Symbol and Unit product capabilities, independent of parser spelling."""

from pathlib import Path

from plaineda.application import (
    BuildRequest,
    Context,
    CreateRequest,
    Descriptor,
    ExtractRequest,
    Loaded,
    Result,
    SourceType,
    capture_bindings,
    create_source,
)
from plaineda.capture.report import CaptureExtractionReport, record_runtime_failure
from plaineda.core.composition import Origin, Source, field_part, lookup, selector_parts
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, canonical_json, freeze, sequence, table
from plaineda.core.provenance import Provenance, explain
from plaineda.core.source_graph import Compose, File, Inline, Ref, SourceGraph, source
from plaineda.core.values import integer
from plaineda.symbol.authoring import blank
from plaineda.symbol.comparison import collection, unit_state
from plaineda.symbol.images import provider
from plaineda.symbol.source import (
    clone_document,
    layout,
    load_collection,
    unit_documents,
    unit_source_state,
)
from plaineda.symbol.source import (
    load as load_symbol,
)


def create(request: CreateRequest, context: Context) -> Result:
    return create_source(
        request,
        context,
        domain="symbol",
        schema="plaineda/symbol/1",
        blank=blank,
        loader=load_symbol,
        rewrite_document=clone_document,
        layout=layout,
        library=True,
    )


def load(path: Path, context: Context, graph: SourceGraph) -> Loaded:
    value = load_collection(path, graph)
    return Loaded(
        "symbol",
        value.document,
        collection(value.value.symbols, value.value.defaults),
        value.snapshot,
        value.origins,
    )


def load_unit(path: Path, context: Context, graph: SourceGraph) -> Loaded:
    value = graph.resolve(path, lambda document: unit_source_state(document, provider(graph, path)))
    document = value.value
    return Loaded("unit", document, unit_state(document), value.snapshot, value.origins)


def _view_origins(
    graph: SourceGraph, declaration: Table, owner: Path, tail: tuple[str, ...]
) -> tuple[Origin, ...]:
    if not tail or field_part(tail[0])[0] not in {"graphics", "groups", "labels"}:
        return ()
    selected = source(declaration)
    context = graph.owner(declaration, owner)
    if isinstance(selected, File | Ref):
        target = graph.locator(selected.locator, context)
        document = graph.document(target)
        if selected.section:
            document = table(lookup(document, selected.section))
        return _view_origins(graph, document, target, tail)
    if isinstance(selected, Compose):
        origins: list[Origin] = []
        for origin in graph.composition_resolution(selected, context)[1]:
            operation = selected.operations.operations[origin.operation]
            if isinstance(operation, Source) and operation.reference:
                target = graph.locator(operation.reference, context)
                document = graph.document(target)
                if operation.section:
                    document = table(lookup(document, operation.section))
                origins.extend(_view_origins(graph, document, target, tail))
            origins.append(origin)
        return tuple(origins)
    if selected.document is not declaration:
        return _view_origins(graph, selected.document, context, tail)
    return ()


def _view_query(
    representation: Table,
    view: Table,
    tail: tuple[str, ...],
    origins: tuple[Origin, ...] = (),
) -> tuple[str, ...]:
    prefix = (
        (f"views[name={view.require('name')}]",) if representation.get("views") is not None else ()
    )
    if tail and field_part(tail[0])[0] == "pins" and field_part(tail[0])[1]:
        pin = table(lookup(view, tail[:1]))
        tail = (f"pins[id={canonical_json(pin.require('id'))}]", *tail[1:])
        if len(tail) == 2 and field_part(tail[1])[0] in {"start", "hotspot"}:
            tail = (tail[0], field_part(tail[1])[0])
    if tail and field_part(tail[0])[0] == "images" and field_part(tail[0])[1]:
        field, selector = field_part(tail[0])
        key, explicit, _ = selector_parts(selector)
        if explicit and key == "index":
            authored_view = representation
            if representation.get("views") is not None:
                authored_view = table(
                    lookup(representation, (f"views[name={view.require('name')}]",))
                )
            authored = lookup(authored_view, tail[:1])
            if (
                isinstance(authored, Table)
                and isinstance(authored.get("id"), str)
                and authored.get("id")
            ):
                tail = (f"{field}[id={canonical_json(authored.require('id'))}]", *tail[1:])
    if tail and field_part(tail[0])[0] in {"graphics", "groups", "labels"}:
        authored_view = table(lookup(representation, prefix)) if prefix else representation
        translated: list[str] = []
        for part in tail:
            field, selector = field_part(part)
            if field not in {"graphics", "groups", "labels"} or not selector:
                translated.extend(tail[len(translated) :])
                break
            authored = lookup(authored_view, (part,))
            if not isinstance(authored, Table):
                translated.extend(tail[len(translated) :])
                break
            key, explicit, _ = selector_parts(selector)
            if explicit and key == "index":
                identity = "id" if authored.get("id") is not None else "name"
                selected = authored.get(identity)
                if (
                    isinstance(selected, str)
                    and selected
                    and sum(
                        table(row).get(identity) == selected
                        for row in sequence(authored_view.get(field))
                    )
                    == 1
                ):
                    part = f"{field}[{identity}={canonical_json(selected)}]"
            translated.append(part)
            authored_view = authored
        tail = tuple(translated)
        query = (*prefix, *tail)
        for origin in reversed(origins):
            if not origin.path:
                continue
            for index, (left, right) in enumerate(zip(query, origin.path, strict=False)):
                left_field, left_selector = field_part(left)
                right_field, right_selector = field_part(right)
                if left_field != right_field or bool(left_selector) != bool(right_selector):
                    break
                if left_selector:
                    try:
                        candidate = lookup(representation, origin.path[: index + 1])
                    except PlainEDAError as error:
                        if error.diagnostic.code != "DUPLICATE_ID":
                            raise
                        break
                    if candidate is not lookup(representation, query[: index + 1]):
                        break
            else:
                return (*origin.path[: len(query)], *query[len(origin.path) :])
    return (*prefix, *tail)


def symbol_provenance(value: Loaded, path: tuple[str, ...]) -> tuple[Provenance, ...]:
    """Translate canonical mapping positions and view paths to authored source fields."""
    graph, owner = value.graph, value.path
    if graph is None or owner is None:
        raise PlainEDAError("MISSING_SOURCE_CONTEXT", "Provenance requires a source closure.")
    value.snapshot.verify()
    root = graph.document(owner)
    if (
        value.source_type == "unit"
        and path
        and field_part(path[0])[0] == "views"
        and field_part(path[0])[1]
    ):
        representation = graph.resolve_table(owner)
        view = table(lookup(value.document, path[:1]))
        return explain(
            graph,
            root,
            _view_query(
                representation, view, path[1:], _view_origins(graph, root, owner, path[1:])
            ),
            owner,
        )
    # A Schematic selects the same canonical Symbol structure as a collection.
    # Keep its captured graph and root so nested File ownership has relationship context.
    schematic_member = value.source_type in {"schematic", "page"}
    collection_member = value.source_type == "symbol-collection" or schematic_member
    parts = path[1:] if collection_member else path
    if len(parts) < 2 or (collection_member and field_part(path[0])[0] != "symbols"):
        return explain(graph, root, path, owner)
    parent, parent_selector = field_part(parts[0])
    field, selector = field_part(parts[1])
    if (
        parent not in {"mappings", "units"}
        or not parent_selector
        or (parent == "mappings" and field not in {"numbers", "swaps", "excluded"})
        or (parent == "units" and field != "views")
        or not selector
    ):
        return explain(graph, root, path, owner)

    resolved = value.document
    raw = graph.resolve_table(owner, allow_compose=False)
    prefix: tuple[str, ...] = ()
    if collection_member:
        symbol = table(lookup(resolved, path[:1]))
        index = sequence(resolved.require("symbols")).index(symbol)
        declaration = table(sequence(raw.require("symbols"))[index])
        raw = graph.resolve_table(
            source(declaration),
            owner=graph.owner(declaration, owner),
            expected_schema="plaineda/symbol/1",
            allow_compose=False,
        )
        resolved = symbol
        prefix = (f"symbols[index={index}]",)
    if parent == "units":
        unit = table(lookup(resolved, parts[:1]))
        unit_index = sequence(resolved.require("units")).index(unit)
        declaration = table(sequence(raw.require("units"))[unit_index])
        context = graph.owner(declaration, owner)
        documents = unit_documents(declaration, graph, context)
        view = table(lookup(unit, parts[1:2]))
        alternate = len(documents) == 2 and view.require("name") == "convert"
        authored = documents[1] if alternate else documents[0]
        if alternate:
            relationship = Table((("file", declaration.require("convert_file")),))
            context = graph.field_owner(declaration, "convert_file", context)
        else:
            relationship = declaration.without("convert_file")
        query = _view_query(
            authored, view, parts[2:], _view_origins(graph, relationship, context, parts[2:])
        )
        if isinstance(source(relationship), Inline):
            return explain(graph, root, (*prefix, f"units[index={unit_index}]", *query), owner)
        context_origins = explain(graph, root, prefix, owner) if schematic_member else ()
        return (*context_origins, *explain(graph, relationship, query, context))
    mapping = table(lookup(resolved, parts[:1]))
    mapping_index = sequence(resolved.require("mappings")).index(mapping)
    raw_mapping = table(sequence(raw.require("mappings"))[mapping_index])
    selected = lookup(mapping, parts[1:2])
    position = integer(selected if field == "excluded" else table(selected).require("position"))
    # Mapping order is authored. Numbers, swaps and exclusions are normalized by logical position.
    raw_positions = tuple(
        integer(row if field == "excluded" else table(row).require("position"))
        for row in sequence(raw_mapping.require(field))
    )
    query = (
        *prefix,
        f"mappings[index={mapping_index}]",
        f"{field}[index={raw_positions.index(position)}]",
        *parts[2:],
    )
    return explain(graph, root, query, owner)


def build(request: BuildRequest, context: Context, loaded: Loaded) -> Result:
    from plaineda.symbol.engine import build as native_build

    if request.output is None:
        raise PlainEDAError(
            "DESTINATION_REQUIRED",
            "Select --output FILE.olb.",
            remedy="Choose the native library destination.",
        )
    if loaded.path is None or loaded.graph is None:
        raise PlainEDAError("MISSING_SOURCE_CONTEXT", "Build requires a resolved source closure.")
    bindings = capture_bindings()
    path = native_build(
        loaded.path,
        request.output,
        context.state(request.output),
        bindings.connect(request.cadence_root, request.timeout),
        bindings.symbol_projection,
        replace=request.replace,
        graph=loaded.graph,
    )
    return Result(path, table(freeze({"path": str(path.resolve()), "verified": True})))


def extract(request: ExtractRequest, context: Context) -> Result:
    from plaineda.symbol.engine import extract as native_extract

    report_output = CaptureExtractionReport.path_for(context.state(request.destination))
    try:
        bindings = capture_bindings()
        capture = bindings.connect(request.cadence_root, request.timeout)
    except BaseException as error:
        record_runtime_failure(
            report_output,
            request.native,
            request.destination,
            "symbol",
            request.mode,
            error,
            replace=request.replace,
            keep_previous=request.keep,
        )
        if isinstance(error, PlainEDAError):
            diagnostic = error.diagnostic
            raise PlainEDAError(
                diagnostic.code,
                diagnostic.message,
                diagnostic.location,
                diagnostic.remedy,
                str(report_output),
            ) from error
        raise PlainEDAError(
            "NATIVE_RUNTIME_UNAVAILABLE",
            "The Capture runtime could not be initialized; see the operation report.",
            str(request.native),
            str(error),
            str(report_output),
        ) from error
    path = native_extract(
        request.native,
        request.destination,
        context.state(request.destination),
        capture,
        bindings.symbol_projection,
        replace=request.replace,
        keep_previous=request.keep,
        mode=request.mode,
        report_output=report_output,
    )
    return Result(
        path,
        table(
            freeze(
                {
                    "path": str(path.resolve()),
                    "verified": True,
                    "mode": request.mode,
                    "report_path": str(report_output),
                }
            )
        ),
    )


def inspect_summary(value: Loaded) -> tuple[tuple[str, str], ...]:
    document = value.document
    if value.source_type == "unit":
        units = (document,)
        symbols = ()
    else:
        symbols = (
            (document,)
            if document.get("units") is not None
            else tuple(table(row) for row in sequence(document.get("symbols", ())))
        )
        units = tuple(
            table(unit) for symbol in symbols for unit in sequence(symbol.get("units", ()))
        )
    views = tuple(table(view) for unit in units for view in sequence(unit.get("views", ())))

    def count(field: str) -> int:
        return sum(len(sequence(view.get(field, ()))) for view in views)

    result = (
        ("Symbols", str(len(symbols))),
        ("Units", str(len(units))),
        ("Views", str(len(views))),
        ("Pins", str(count("pins"))),
        (
            "Physical mappings",
            str(sum(len(sequence(symbol.get("mappings", ()))) for symbol in symbols)),
        ),
        ("Aliases", str(sum(len(sequence(symbol.get("aliases", ()))) for symbol in symbols))),
        ("Drawing groups", str(count("groups"))),
        (
            "Graphics",
            str(
                count("graphics")
                + sum(
                    len(sequence(table(group).get("graphics", ())))
                    for view in views
                    for group in sequence(view.get("groups", ()))
                )
            ),
        ),
        (
            "Labels",
            str(
                count("labels")
                + sum(
                    len(sequence(table(group).get("labels", ())))
                    for view in views
                    for group in sequence(view.get("groups", ()))
                )
            ),
        ),
        ("Images", str(count("images"))),
        (
            "Native target",
            "Requires the containing Symbol" if value.source_type == "unit" else "Capture OLB",
        ),
    )
    if value.source_type == "symbol-collection":
        defaults = table(document.get("defaults", Table()))
        result += (("Default properties", str(len(defaults.entries))),)
    return result


def descriptors() -> tuple[Descriptor, ...]:
    from plaineda.symbol.reference import provide

    return (
        Descriptor(
            "symbol",
            "symbol",
            (SourceType("plaineda/symbol/1"),),
            load,
            build=build,
            create=create,
            provenance=symbol_provenance,
            summary=inspect_summary,
            reference=provide,
            native_outputs=(".olb",),
            manifests=("symbol.toml",),
        ),
        Descriptor(
            "symbol-collection",
            "symbol",
            (SourceType("plaineda/collection/1", "symbol"),),
            load,
            build=build,
            extract=extract,
            provenance=symbol_provenance,
            summary=inspect_summary,
            reference=provide,
            native_inputs=(".olb",),
            native_outputs=(".olb",),
            manifests=("collection.toml",),
            debug_extraction=True,
        ),
        Descriptor(
            "unit",
            "symbol",
            (SourceType("plaineda/symbol-unit/1"),),
            load_unit,
            container="Symbol",
            provenance=symbol_provenance,
            summary=inspect_summary,
            reference=provide,
        ),
    )
