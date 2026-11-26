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
    create_source,
)
from plaineda.capture.report import CaptureExtractionReport, record_runtime_failure
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, freeze, sequence, table
from plaineda.core.source_graph import SourceGraph
from plaineda.symbol.authoring import blank
from plaineda.symbol.comparison import collection, unit_state
from plaineda.symbol.engine import load as load_symbol
from plaineda.symbol.engine import load_collection
from plaineda.symbol.images import provider
from plaineda.symbol.source import clone_document, layout, unit_source_state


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


def build(request: BuildRequest, context: Context, loaded: Loaded) -> Result:
    from plaineda.native.capture.port import connect
    from plaineda.symbol.engine import build as native_build

    if request.output is None:
        raise PlainEDAError(
            "DESTINATION_REQUIRED",
            "Select --output FILE.olb.",
            remedy="Choose the native library destination.",
        )
    if loaded.path is None or loaded.graph is None:
        raise PlainEDAError("MISSING_SOURCE_CONTEXT", "Build requires a resolved source closure.")
    path = native_build(
        loaded.path,
        request.output,
        context.state(request.output),
        connect(request.cadence_root, request.timeout),
        replace=request.replace,
        graph=loaded.graph,
    )
    return Result(path, table(freeze({"path": str(path.resolve()), "verified": True})))


def extract(request: ExtractRequest, context: Context) -> Result:
    from plaineda.native.capture.port import connect
    from plaineda.symbol.engine import extract as native_extract

    report_output = CaptureExtractionReport.path_for(context.state(request.destination))
    try:
        capture = connect(request.cadence_root, request.timeout)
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
            summary=inspect_summary,
            reference=provide,
        ),
    )
