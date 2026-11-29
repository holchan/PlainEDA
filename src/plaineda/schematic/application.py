"""Schematic and Page application capabilities with explicit native build boundaries."""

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
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import freeze, sequence, table
from plaineda.core.source_graph import SourceGraph
from plaineda.schematic.authoring import blank
from plaineda.schematic.comparison import page_state, state
from plaineda.schematic.field_provenance import provenance
from plaineda.schematic.source import layout, load_page
from plaineda.schematic.source import load as load_schematic
from plaineda.symbol.source import clone_document


def create(request: CreateRequest, context: Context) -> Result:
    return create_source(
        request,
        context,
        domain="schematic",
        schema="plaineda/schematic/1",
        blank=blank,
        loader=load_schematic,
        rewrite_document=clone_document,
        layout=layout,
        library=False,
    )


def load(path: Path, context: Context, graph: SourceGraph) -> Loaded:
    value = load_schematic(path, graph)
    return Loaded("schematic", value.document, state(value.value), value.snapshot, value.origins)


def page(path: Path, context: Context, graph: SourceGraph) -> Loaded:
    value = load_page(path, graph)
    return Loaded("page", value.document, page_state(value.value), value.snapshot, value.origins)


def build(request: BuildRequest, context: Context, loaded: Loaded) -> Result:
    from plaineda.schematic.engine import build as native_build

    if request.output is None:
        raise PlainEDAError(
            "DESTINATION_REQUIRED",
            "Select --output FILE.dsn.",
            remedy="Choose the native design destination.",
        )
    if loaded.path is None or loaded.graph is None:
        raise PlainEDAError("MISSING_SOURCE_CONTEXT", "Build requires a resolved source closure.")
    bindings = capture_bindings()
    path = native_build(
        loaded.path,
        request.output,
        context.state(request.output),
        bindings.connect(request.cadence_root, request.timeout),
        bindings.schematic_projection,
        replace=request.replace,
        graph=loaded.graph,
    )
    return Result(path, table(freeze({"path": str(path.resolve()), "verified": True})))


def extract(request: ExtractRequest, context: Context) -> Result:
    from plaineda.schematic.engine import extract as native_extract

    report_output = CaptureExtractionReport.path_for(context.state(request.destination))
    try:
        bindings = capture_bindings()
        capture = bindings.connect(request.cadence_root, request.timeout)
    except BaseException as error:
        record_runtime_failure(
            report_output,
            request.native,
            request.destination,
            "schematic",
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
        bindings.schematic_projection,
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
    pages = (
        (document,)
        if value.source_type == "page"
        else tuple(table(row) for row in sequence(document.get("pages", ())))
    )
    definitions = {
        str(table(symbol).require("id"))
        for owner in (document, *pages)
        for symbol in sequence(owner.get("symbols", ()))
    }
    wires = tuple(table(wire) for page in pages for wire in sequence(page.get("wires", ())))
    connections = tuple(
        table(row) for page in pages for row in sequence(page.get("connections", ()))
    )
    return (
        ("Source key", str(document.get("id"))),
        ("Pages", str(len(pages))),
        ("Symbol definitions", str(len(definitions))),
        ("Instances", str(sum(len(sequence(page.get("instances", ()))) for page in pages))),
        ("Wires", str(len(wires))),
        ("Bus wires", str(sum(bool(wire.get("bus")) for wire in wires))),
        (
            "Ports / globals",
            str(
                sum(row.get("role") in {"port", "global", "power", "ground"} for row in connections)
            ),
        ),
        ("Connections", str(len(connections))),
        ("Scenes", str(len(sequence(document.get("scenes", ()))))),
        ("Occurrence overrides", str(len(sequence(document.get("occurrence_overrides", ()))))),
        (
            "Native target",
            "Requires the containing Schematic" if value.source_type == "page" else "Capture DSN",
        ),
    )


def descriptors() -> tuple[Descriptor, ...]:
    from plaineda.schematic.reference import provide

    return (
        Descriptor(
            "schematic",
            "schematic",
            (SourceType("plaineda/schematic/1"),),
            load,
            build=build,
            create=create,
            summary=inspect_summary,
            provenance=provenance,
            reference=provide,
            extract=extract,
            native_inputs=(".dsn",),
            native_outputs=(".dsn",),
            manifests=("schematic.toml",),
            debug_extraction=True,
        ),
        Descriptor(
            "page",
            "schematic",
            (SourceType("plaineda/schematic-page/1"),),
            page,
            container="Schematic",
            summary=inspect_summary,
            provenance=provenance,
            reference=provide,
        ),
    )
