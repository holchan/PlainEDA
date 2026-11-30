"""Footprint application capabilities; parser objects never cross this boundary."""

import re
from pathlib import Path
from uuid import uuid4

from plaineda.application import (
    BuildRequest,
    Context,
    CreateRequest,
    Descriptor,
    EditRequest,
    ExtractRequest,
    Loaded,
    Result,
    SourceType,
    creation_destination,
    creation_units,
    require_template_creation_units,
)
from plaineda.core.composition import field_part, lookup, selector_parts
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, canonical_json, freeze, sequence, table, text
from plaineda.core.document import load as load_document
from plaineda.core.library import Index, registration
from plaineda.core.project import preference_snapshot
from plaineda.core.provenance import Provenance, explain
from plaineda.core.publication_group import PublicationGroup
from plaineda.core.source_graph import Compose, File, Ref, SourceGraph, source
from plaineda.core.transactions import Publication
from plaineda.core.values import integer
from plaineda.footprint.artwork import artwork_data, artwork_from_data
from plaineda.footprint.contacts import pad_slot
from plaineda.footprint.operations import create as create_package
from plaineda.footprint.operations import creation_identity, write_creation
from plaineda.footprint.package import DOMAINS, Footprint, read
from plaineda.footprint.text import Text


def _create_registered(
    destination: Path, request: CreateRequest, context: Context, template: Footprint | None
) -> Footprint:
    workspace = context.workspace
    if workspace is None:
        raise PlainEDAError(
            "DESTINATION_REQUIRED", "Select a workspace before registering a source."
        )
    identity = creation_identity(request.name, request.identity)
    logical = identity if identity.startswith("footprint:") else "footprint:" + identity
    update = registration(
        workspace.root / workspace.paths.library, logical, destination / "footprint.toml"
    )
    source = Publication(
        destination, context.state(destination), inputs=template.inputs if template else ()
    )
    membership = update.publication(context.state(destination))
    with PublicationGroup((source, membership)) as group:
        write_creation(
            source.staged,
            destination,
            request.name,
            units=creation_units(request),
            template=template,
            identity=identity,
            resolver=context.resolver,
        )
        expected = read(source.staged, context.resolver, location=destination).semantic_digest
        update.stage(membership.staged)

        def verify() -> None:
            if read(destination, context.resolver).semantic_digest != expected:
                raise PlainEDAError("CANDIDATE_CHANGED", "The new Footprint changed before commit.")
            if Index.read(load_document(update.path)) != update.index:
                raise PlainEDAError("CANDIDATE_CHANGED", "The library index changed before commit.")

        group.commit(verify)
    return read(destination, context.resolver)


def create(request: CreateRequest, context: Context) -> Result:
    destination = creation_destination(request, context, "footprint", library=True, package=True)
    template = None
    if request.template is not None:
        graph = context.resolver.source_graph()
        template = read(
            context.resolver.select(request.template, graph), context.resolver, graph=graph
        )
    if template is not None:
        require_template_creation_units(request, template.units, "footprint")
    if request.output is None:
        value = _create_registered(destination, request, context, template)
    else:
        value = create_package(
            destination,
            request.name,
            context.state(destination),
            units=creation_units(request),
            template=template,
            resolver=context.resolver,
            identity=request.identity,
        )
    return Result(value.root, summary(value))


def summary(value: Footprint) -> Table:
    return table(
        freeze(
            {
                "id": value.id.value,
                "name": value.name,
                "path": str(value.root),
                "semantic_digest": value.semantic_digest,
                "units": {"units": value.units.name, "accuracy": value.units.accuracy},
                "counts": {
                    "pins": len(sequence(value.section("pins").get("pins"))),
                    "vias": len(sequence(value.section("pins").get("vias", ()))),
                    "texts": len(sequence(value.section("text").get("texts"))),
                    "padstacks": len(value.padstacks),
                    "artwork": sum(len(artwork.entities) for _, artwork in value.artworks),
                    "models": len(value.assets),
                },
                "inputs": [{"path": str(path), "digest": digest} for path, digest in value.inputs],
            }
        )
    )


def load(path: Path, context: Context, graph: SourceGraph) -> Loaded:
    value = read(path, context.resolver, graph=graph)
    if value.snapshot is None:
        raise PlainEDAError("MISSING_SNAPSHOT", "The loaded Footprint has no input snapshot.")
    return Loaded(
        "footprint",
        value.manifest,
        value.semantic_state,
        value.snapshot,
        value.origins,
        inspection=value.semantic_state,
    )


def _text_query(value: Loaded, document: Table, path: tuple[str, ...]) -> tuple[str, ...]:
    """Map sorted presentation rows to their authored occurrence or style selector."""
    if not path:
        return path
    collection, selector = field_part(path[0])
    if not selector or collection not in {"texts", "font_styles"}:
        return path
    selected = table(lookup(table(value.semantic.require("text")), path[:1]))
    if collection == "font_styles":
        return (f"font_styles[name={canonical_json(selected.require('name'))}]", *path[1:])
    rows = sequence(table(value.semantic.require("text")).require("texts"))
    position = next(index for index, row in enumerate(rows) if row is selected)
    raw_rows = sequence(document.require("texts"))
    source_order = sorted(
        range(len(raw_rows)), key=lambda index: integer(table(raw_rows[index]).get("index", index))
    )
    authored = sorted(
        zip(source_order, Text.read_all(document), strict=True),
        key=lambda pair: canonical_json(pair[1].document().without("id", "index")),
    )
    raw_index = authored[position][0]
    raw_row = raw_rows[raw_index]
    query = (f"texts[index={raw_index}]", *path[1:])
    # A local edit can use a native field selector rather than a structural
    # position. Preserve that spelling so the composition history matches it.
    for origin in reversed(value.origins):
        if len(origin.path) < 2 or origin.path[0] != "text":
            continue
        name, identity = field_part(origin.path[1])
        if name != "texts" or not identity:
            continue
        tail = origin.path[2:]
        if tuple(map(field_part, tail[: len(path) - 1])) != tuple(
            map(field_part, path[1 : len(tail) + 1])
        ):
            continue
        try:
            candidate = lookup(document, origin.path[1:2])
        except PlainEDAError as error:
            if error.diagnostic.code != "DUPLICATE_ID":
                raise
            continue
        if candidate is raw_row:
            return (origin.path[1], *path[1:])
    return query


def _pin_query(value: Loaded, path: tuple[str, ...]) -> tuple[str, ...]:
    if not path:
        return path
    collection, selector = field_part(path[0])
    if collection != "pins" or not selector:
        return path
    key, explicit, _ = selector_parts(selector)
    if not explicit or key != "index":
        return path
    selected = table(lookup(value.semantic, ("pins", path[0])))
    number = selected.get("number")
    if number is None:
        return path
    return (f"pins[number={canonical_json(number)}]", *path[1:])


def _pad_query(
    recipe: Table,
    document: Table,
    path: tuple[str, ...],
    graph: SourceGraph,
    raw: Table,
    owner: Path,
) -> tuple[str, ...]:
    """Bind an inspected pad to its authored slot and explicit controlling selector."""
    if not path:
        return path
    collection, selector = field_part(path[0])
    if collection != "pads" or not selector:
        return path
    selected = lookup(recipe, path[:1])
    if not isinstance(selected, Table):
        return path
    slot = pad_slot(text(selected.require("selector")), text(selected.require("category")))
    rows = sequence(document.get("pads", ()))
    index = next(
        index
        for index, row in enumerate(rows)
        if isinstance(row, Table)
        and pad_slot(text(row.require("selector")), text(row.require("category"))) == slot
    )
    query = (f"pads[index={index}]", *path[1:])
    # Follow declared boundaries to the composition which supplied this recipe.
    # Its edit paths record control even when the assigned scalar did not change.
    relationship = source(raw)
    while isinstance(relationship, File | Ref):
        owner = graph.locator(relationship.locator, owner)
        current = graph.document(owner)
        if relationship.section:
            current = table(lookup(current, relationship.section))
        relationship = source(current)
    if not isinstance(relationship, Compose):
        return query
    _, origins = graph.composition_resolution(relationship, owner)
    for origin in reversed(origins):
        if not origin.path:
            continue
        name, identity = field_part(origin.path[0])
        if name != "pads" or not identity:
            continue
        tail = origin.path[1:]
        common = min(len(tail), len(path) - 1)
        if tuple(map(field_part, tail[:common])) != tuple(map(field_part, path[1 : 1 + common])):
            continue
        try:
            candidate = lookup(document, origin.path[:1])
        except PlainEDAError as error:
            if error.diagnostic.code != "DUPLICATE_ID":
                raise
            continue
        if candidate is rows[index]:
            return (origin.path[0], *path[1:])
    return query


def _material_query(value: Loaded, document: Table, path: tuple[str, ...]) -> tuple[str, ...]:
    """Resolve inspected library positions through material names and model types."""
    if not path:
        return path
    library = table(value.semantic.require("materials"))
    collection, selector = field_part(path[0])
    if not selector:
        return path
    if collection == "removed":
        selected = lookup(library, path[:1])
        rows = sequence(document.get("removed", ()))
        return (f"removed[index={rows.index(selected)}]", *path[1:])
    if collection != "materials":
        return path
    material = table(lookup(library, path[:1]))
    query = (f"materials[name={canonical_json(material.require('name'))}]", *path[1:])
    if len(path) > 1:
        collection, selector = field_part(path[1])
        if collection == "models" and selector:
            model = table(lookup(material, path[1:2]))
            query = (
                query[0],
                f"models[type={canonical_json(model.require('type'))}]",
                *path[2:],
            )
    return query


def provenance(value: Loaded, path: tuple[str, ...]) -> tuple[Provenance, ...]:
    if value.graph is None or value.path is None:
        raise PlainEDAError("MISSING_SOURCE_CONTEXT", "Provenance requires a source closure.")
    graph, owner = value.graph, value.path
    domain = path[0].partition("[")[0]
    domains = table(value.document.require("domains"))
    if domain in DOMAINS:
        relationship = domains.get(domain)
        if not relationship:
            return (Provenance("default/derived", field=path),)
        raw = (
            Table((("file", relationship),))
            if isinstance(relationship, str)
            else table(relationship)
        )
        query = path[1:]
        if domain == "pins":
            query = _pin_query(value, query)
        if domain == "materials":
            document = graph.resolve_table(source(raw), owner=graph.owner(raw, owner))
            query = _material_query(value, document, query)
        if domain == "text" and query and field_part(query[0])[1]:
            # Re-resolve the selected presentation relationship with complete
            # source metadata before explaining its normalized inspection rows.
            document = graph.resolve_table(source(raw), owner=graph.owner(raw, owner))
            if document.get("schema") == "plaineda/footprint-text/1" and not document.get("source"):
                query = _text_query(value, document, query)
        return tuple(
            Provenance(item.category, item.source, (domain, *item.field), item.operation)
            for item in explain(graph, raw, query, owner)
        )
    if domain == "padstacks":
        from plaineda.core.composition import lookup

        selected = table(lookup(value.semantic, (path[0],)))
        name = text(selected.require("name"))
        for relationship in sequence(domains.get("padstacks", ())):
            raw = (
                Table((("file", relationship),))
                if isinstance(relationship, str)
                else table(relationship)
            )
            context = graph.owner(raw, owner)
            document = graph.resolve_table(source(raw), owner=context)
            if document.get("name") == name:
                query = _pad_query(selected, document, path[1:], graph, raw, context)
                return explain(graph, raw, query, context)
    # Derived artwork/asset projections have no direct manifest field. They must
    # not be attributed to a fictitious inline declaration in the manifest.
    return (Provenance("default/derived", field=path),)


def inspect_summary(value: Loaded) -> tuple[tuple[str, str], ...]:
    state = value.semantic
    design = table(state.require("design"))

    def count(section: str, collection: str) -> int:
        return len(sequence(table(state.require(section)).get(collection, ())))

    return (
        ("Source key", str(value.document.get("layer", value.document.get("id")))),
        ("Design", str(design.get("design_type"))),
        ("Units", f"{design.get('units', design.get('unit'))} / accuracy {design.get('accuracy')}"),
        ("Pins", str(count("pins", "pins"))),
        ("Vias", str(count("pins", "vias"))),
        ("Padstacks", str(len(sequence(state.get("padstacks", ()))))),
        ("Artwork documents", str(len(sequence(state.get("artwork", ()))))),
        (
            "Artwork entities",
            str(
                sum(
                    len(sequence(table(row).get("entities", ())))
                    for row in sequence(state.get("artwork", ()))
                )
            ),
        ),
        ("Text items", str(count("text", "texts"))),
        ("STEP models", str(count("step", "models"))),
        ("Property definitions", str(count("properties", "definitions"))),
        ("Property assignments", str(count("properties", "assignments"))),
        ("Constraint sets", str(count("constraints", "sets"))),
        ("Native target", "Allegro DRA / library"),
    )


def artwork_summary(value: Loaded) -> tuple[tuple[str, str], ...]:
    return (
        ("Source key", str(value.document.get("layer", value.document.get("id")))),
        ("Entities", str(len(sequence(value.document.get("entities", ()))))),
        ("Native target", "Requires the containing Footprint"),
    )


def load_artwork(path: Path, context: Context, graph: SourceGraph) -> Loaded:
    resolved = graph.resolve(path, artwork_from_data)
    canonical = artwork_data(resolved.value)
    return Loaded("artwork", canonical, canonical, resolved.snapshot, resolved.origins)


def build(request: BuildRequest, context: Context, loaded: Loaded) -> Result:
    from plaineda.native.allegro.build import build as native_build
    from plaineda.native.allegro.runtime import Runtime

    if loaded.path is None or loaded.graph is None:
        raise PlainEDAError("MISSING_SOURCE_CONTEXT", "Build requires a resolved source closure.")
    value = read(loaded.path, context.resolver, graph=loaded.graph)
    destination = request.output
    library = destination is None or destination.suffix.lower() != ".dra"
    if destination is None:
        if context.workspace is None:
            raise PlainEDAError("DESTINATION_REQUIRED", "Select --output PATH or a workspace.")
        slug = re.sub(r"[^A-Za-z0-9_-]+", "-", value.name).strip("-").lower()
        if not slug:
            raise PlainEDAError("DESTINATION_REQUIRED", "This name requires --output PATH.")
        destination = context.workspace.root / context.workspace.paths.native / "footprint" / slug
    controls = request.controls
    result = native_build(
        value,
        destination,
        context.state(destination),
        Runtime.discover(request.cadence_root, controls.product, request.timeout),
        replace=request.replace,
        curve_tolerance=controls.curve_tolerance,
        library=library,
        native_name=controls.native_name,
        jobs=controls.jobs,
    )
    adjustments = len(result.geometry_normalizations) + len(result.compiled_geometry_normalizations)
    document = table(
        freeze(
            {
                "output": str(result.output),
                "library": str(result.library) if result.library else "",
                "verified": True,
                "semantic_digest": result.semantic_digest,
                "diagnostics": str(result.diagnostics),
                "drc_count": result.drc_count,
                "geometry_normalizations": tuple(
                    item.document() for item in result.geometry_normalizations
                ),
                "compiled_geometry_normalizations": tuple(
                    item.document() for item in result.compiled_geometry_normalizations
                ),
                "comparison": "CANONICALIZED_EQUIVALENT" if adjustments else "EXACT",
            }
        )
    )
    return Result(result.output, document)


def extract(request: ExtractRequest, context: Context) -> Result:
    from plaineda.native.allegro.extraction import extract as native_extract
    from plaineda.native.allegro.extraction import (
        record_runtime_failure,
        reported,
        resolve_artifact_tier,
    )
    from plaineda.native.allegro.runtime import Runtime

    if request.replace:
        raise PlainEDAError(
            "EXTRACTION_REPLACE_UNSUPPORTED",
            "Footprint extraction replaces only an existing package with the exact same identity.",
            str(request.output or request.native),
            "Remove --replace; extraction applies its identity check automatically.",
        )
    artifact_tier = resolve_artifact_tier(request.mode, request.artifact_tier)
    project_unit = context.project.units if context.project is not None else None
    project_accuracy = context.project.accuracy if context.project is not None else None
    project_snapshot = preference_snapshot(
        context.project, unit=request.unit, accuracy=request.accuracy
    )
    conversion_requested = (
        request.unit is not None
        or request.accuracy is not None
        or project_unit is not None
        or project_accuracy is not None
    )
    destination = request.destination
    state = context.state(destination)
    report_output = state / "extraction-reports" / f"{uuid4()}.toml"
    try:
        runtime = Runtime.discover(request.cadence_root, request.product, request.timeout)
    except KeyboardInterrupt as error:
        record_runtime_failure(
            report_output,
            request.native,
            destination,
            request.mode,
            error,
            artifact_tier=artifact_tier,
            interrupted=True,
        )
        error.__dict__["report_path"] = str(report_output)
        raise
    except PlainEDAError as error:
        record_runtime_failure(
            report_output,
            request.native,
            destination,
            request.mode,
            error,
            artifact_tier=artifact_tier,
        )
        raise reported(error, report_output) from error
    except Exception as error:
        record_runtime_failure(
            report_output,
            request.native,
            destination,
            request.mode,
            error,
            artifact_tier=artifact_tier,
        )
        raise PlainEDAError(
            "NATIVE_RUNTIME_UNAVAILABLE",
            "The Allegro runtime could not be initialized; see the operation report.",
            str(request.native),
            str(error),
            str(report_output),
        ) from error
    value = native_extract(
        request.native,
        destination,
        state,
        runtime,
        unit=request.unit,
        accuracy=request.accuracy,
        project_unit=project_unit,
        project_accuracy=project_accuracy,
        project_snapshot=project_snapshot,
        report_output=report_output,
        mode=request.mode,
        artifact_tier=artifact_tier,
        keep_previous=request.keep,
    )
    result = (
        summary(value)
        .with_field("verified", True)
        .with_field("report_path", str(report_output))
        .with_field("artifact_tier", artifact_tier)
    )
    if conversion_requested:
        result = result.with_field("unit_conversion_report", str(report_output))
    return Result(value.root, result)


def edit(request: EditRequest, context: Context, loaded: Loaded) -> Result:
    from plaineda.native.max.edit_session import open_session, write_session

    if loaded.path is None or loaded.graph is None:
        raise PlainEDAError("MISSING_SOURCE_CONTEXT", "Editing requires a resolved source closure.")
    graph = loaded.graph
    selected = loaded.path
    owner = context.resolver.select(request.owner, graph) if request.owner is not None else None
    if loaded.domain == "footprint":
        owner = selected
        package = read(selected, context.resolver, graph=graph)
        choices = tuple(
            (key, path)
            for section in package.sections
            if section.name == "artwork"
            for key, path in section.resources
            if request.artwork is None or key == request.artwork
        )
        if len(choices) != 1:
            raise PlainEDAError(
                "ARTWORK_SCOPE_REQUIRED",
                "Select one declared artwork with --artwork KEY.",
                str(selected),
            )
        selected = choices[0][1]
    session = open_session(selected, owner=owner, resolver=context.resolver, graph=graph)
    transport = (
        request.transport
        or context.state(selected) / "max/sessions" / str(uuid4()) / "session.json"
    )
    transport = transport.resolve()
    context.writable(transport)
    if transport.exists():
        raise PlainEDAError(
            "DESTINATION_EXISTS", "Choose a fresh editing session path.", str(transport)
        )
    write_session(transport, session)
    return Result(transport, session.envelope(transport))


def descriptors() -> tuple[Descriptor, ...]:
    from plaineda.footprint.reference import provide

    return (
        Descriptor(
            "footprint",
            "footprint",
            (SourceType("plaineda/footprint/1"),),
            load,
            build=build,
            create=create,
            summary=inspect_summary,
            reference=provide,
            provenance=provenance,
            extract=extract,
            edit=edit,
            native_inputs=(".dra",),
            native_outputs=(".dra",),
            directory_output=True,
            manifests=("footprint.toml",),
            build_controls=frozenset({"product", "curve_tolerance", "native_name", "jobs"}),
        ),
        Descriptor(
            "artwork",
            "footprint",
            (SourceType("plaineda/artwork/1"),),
            load_artwork,
            edit=edit,
            summary=artwork_summary,
            reference=provide,
            container="Footprint",
        ),
    )
