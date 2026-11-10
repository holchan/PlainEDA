"""Resolve declared Symbol sources and atomically publish verified native libraries."""

from __future__ import annotations

import re
import shutil
from dataclasses import replace as replaced
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, digest, dumps, sequence, table, text
from plaineda.core.source_encoding import filenames, omit
from plaineda.core.source_graph import File, Ref, Resolved, SourceGraph, source
from plaineda.core.transactions import Publication, content_digest
from plaineda.native.capture.port import CapturePort, symbol_state
from plaineda.symbol.contracts import COLLECTION
from plaineda.symbol.images import provider as asset_provider
from plaineda.symbol.images import publish as publish_image
from plaineda.symbol.model import (
    SCHEMA,
    UNIT_SCHEMA,
    Library,
    Symbol,
    Unit,
    data,
    from_data,
)
from plaineda.symbol.source import layout, representation_views, source_data, unit_source_data

COLLECTION_SCHEMA = COLLECTION.schema


def unit_documents(relationship: Table, graph: SourceGraph, owner: Path) -> tuple[Table, ...]:
    """Resolve explicitly declared representations; filenames never select a view."""
    context = graph.owner(relationship, owner)
    normal = graph.resolve_table(
        source(relationship.without("convert_file")), owner=context, expected_schema=UNIT_SCHEMA
    )
    convert_file = relationship.get("convert_file")
    if convert_file is None:
        return (normal,)
    if not isinstance(source(relationship.without("convert_file")), File | Ref):
        raise PlainEDAError("INVALID_UNIT", "convert_file requires a Unit file or ref.")
    alternate = graph.resolve_table(
        File(text(convert_file), text(normal.require("id")), UNIT_SCHEMA),
        owner=graph.field_owner(relationship, "convert_file", context),
    )
    return normal, alternate


def resolve_unit(relationship: Table, graph: SourceGraph, owner: Path) -> Unit:
    documents = unit_documents(relationship, graph, owner)
    views = tuple(
        representation_views(document, asset_provider(graph, graph.owner(document, owner)))
        for document in documents
    )
    normal = Unit(text(documents[0].require("id")), views[0])
    if len(views) == 1:
        return normal
    alternate = views[1]
    if len(normal.views) != 1 or len(alternate) != 1 or alternate[0].name != "convert":
        raise PlainEDAError(
            "INVALID_UNIT", "Declare one Normal source and a source with convert = true."
        )
    return Unit(normal.id, (normal.views[0], alternate[0]))


def resolve_document(root: Table, graph: SourceGraph, path: Path) -> Symbol:
    units = tuple(
        resolve_unit(table(item), graph, path) for item in sequence(root.require("units"))
    )
    return from_data(root, units=units)


def load(path: Path, graph: SourceGraph | None = None) -> Resolved[Symbol]:
    graph = graph or SourceGraph()
    path = path.resolve()
    root = graph.resolve_table(path, expected_schema=SCHEMA, allow_compose=False)
    value = resolve_document(root, graph, path)
    canonical = data(value)
    return Resolved(value, canonical, digest(canonical), graph.snapshot(), ())


def load_collection(path: Path, graph: SourceGraph | None = None) -> Resolved[Library]:
    graph = graph or SourceGraph()
    path = path.resolve()
    root = graph.resolve_table(path, allow_compose=False)
    if root.get("schema") == SCHEMA:
        symbol = load(path, graph)
        value = Library((symbol.value,))
        return Resolved(
            value, symbol.document, symbol.semantic_digest, symbol.snapshot, symbol.origins
        )
    if root.get("schema") != COLLECTION_SCHEMA or root.get("domain") != "symbol":
        raise PlainEDAError("SOURCE_DOMAIN_MISMATCH", "Expected a Symbol or Symbol collection.")
    COLLECTION.check_fields(root)
    symbols: list[Symbol] = []
    for item in sequence(root.require("symbols")):
        document = graph.resolve_table(
            source(table(item)),
            owner=graph.owner(table(item), path),
            expected_schema=SCHEMA,
            allow_compose=False,
        )
        symbols.append(resolve_document(document, graph, path))
    value = Library(tuple(symbols), table(root.get("defaults", COLLECTION.default("defaults"))))
    identities = [(str(symbol.role), symbol.name) for symbol in value.symbols]
    if len(set(identities)) != len(identities):
        raise PlainEDAError("DUPLICATE_SYMBOL", "A collection cannot select a Symbol twice.")
    canonical = collection_data(value)
    return Resolved(value, canonical, digest(canonical), graph.snapshot(), ())


def collection_data(value: Library) -> Table:
    return Table(
        (
            ("defaults", value.defaults),
            ("domain", "symbol"),
            ("schema", COLLECTION_SCHEMA),
            ("symbols", tuple(data(symbol) for symbol in value.symbols)),
        )
    )


def semantic_state(value: Library, *, expected: Library | None = None) -> Table:
    # Native collection ordering is not semantic; Unit and pin mappings preserve their order.
    expected_symbols = (
        {(str(symbol.role), symbol.name): symbol for symbol in expected.symbols}
        if expected is not None
        else {}
    )
    return Table(
        (
            ("defaults", value.defaults),
            (
                "symbols",
                tuple(
                    symbol_state(
                        symbol,
                        expected=expected_symbols.get((str(symbol.role), symbol.name)),
                    )
                    for symbol in sorted(
                        value.symbols, key=lambda item: (str(item.role), item.name)
                    )
                ),
            ),
        )
    )


def safe_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]", "-", name).strip(".-")
    return cleaned[:80] or "symbol"


def write_source(value: Symbol, path: Path, assets: Path | None = None) -> None:
    split = len(value.units) > 1 or any(len(unit.views) > 1 for unit in value.units)
    storage = layout(path)
    assets = assets if assets is not None else storage.child("assets")
    unit_directory = storage.child("units")
    path.parent.mkdir(parents=True, exist_ok=True)
    names = filenames(
        tuple(
            (unit.id + ":" + view.name, unit.id + (".convert" if view.name == "convert" else ""))
            for unit in value.units
            for view in unit.views
        )
    )
    units = tuple(
        replaced(
            unit,
            views=tuple(
                replaced(
                    view,
                    images=tuple(
                        publish_image(
                            image,
                            unit_directory / names[unit.id + ":" + view.name] if split else path,
                            assets,
                        )
                        for image in view.images
                    ),
                )
                for view in unit.views
            ),
        )
        for unit in value.units
    )
    document = source_data(replaced(value, units=units))
    if split:
        unit_directory.mkdir(parents=True, exist_ok=True)
        references: list[Table] = []
        for unit in units:
            selected = unit_directory / names[unit.id + ":normal"]
            selected.write_text(dumps(unit_source_data(unit)), encoding="utf-8", newline="\n")
            relationship = Table(
                (
                    ("file", selected.relative_to(path.parent).as_posix()),
                    ("id", unit.id),
                    ("schema", UNIT_SCHEMA),
                )
            )
            if len(unit.views) > 1:
                alternate = unit_directory / names[unit.id + ":convert"]
                alternate.write_text(
                    dumps(unit_source_data(unit, convert=True)), encoding="utf-8", newline="\n"
                )
                relationship = relationship.with_field(
                    "convert_file", alternate.relative_to(path.parent).as_posix()
                )
            references.append(relationship)
        document = document.with_field("units", tuple(references))
    path.write_text(dumps(document), encoding="utf-8", newline="\n")


def write_collection(value: Library, path: Path) -> Path:
    """Write an owned collection with the same per-artifact layout as standalone sources."""
    path.parent.mkdir(parents=True, exist_ok=True)
    sources = layout(path).child("symbols")
    names = filenames(tuple((symbol.id, symbol.name) for symbol in value.symbols))
    references: list[Table] = []
    for symbol in value.symbols:
        selected = sources / names[symbol.id]
        write_source(symbol, selected)
        references.append(
            Table((("file", selected.relative_to(path.parent).as_posix()), ("schema", SCHEMA)))
        )
    document = Table(
        (
            ("defaults", value.defaults),
            ("domain", "symbol"),
            ("schema", COLLECTION_SCHEMA),
            ("symbols", tuple(references)),
        )
    )
    path.write_text(dumps(omit(document, defaults=Table())), encoding="utf-8", newline="\n")
    return path


def extract(
    native: Path,
    destination: Path,
    state: Path,
    capture: CapturePort,
    *,
    replace: bool = False,
    keep_previous: bool = False,
) -> Path:
    native = native.resolve()
    if native.suffix.lower() != ".olb" or not native.is_file():
        raise PlainEDAError("CAPTURE_NATIVE_TYPE", "Select an existing OLB.", str(native))
    with Publication(
        destination,
        state,
        replace=replace,
        inputs=((native, content_digest(native)),),
        keep_previous=keep_previous,
    ) as publication:
        isolated = publication.directory / "observe"
        isolated.mkdir()
        copy = isolated / "source.olb"
        shutil.copyfile(native, copy)
        library = capture.observe_symbols(copy, isolated / "observation")
        publication.staged.mkdir()
        write_collection(library, publication.staged / "collection.toml")
        reconstructed = load_collection(publication.staged / "collection.toml")
        if semantic_state(reconstructed.value, expected=library) != semantic_state(library):
            raise PlainEDAError(
                "CANONICAL_ROUNDTRIP_MISMATCH",
                "Symbol source serialization changed semantic state.",
            )
        publication.commit(lambda candidate: load_collection(candidate / "collection.toml"))
    return destination / "collection.toml"


def build(
    artifact: Path,
    destination: Path,
    state: Path,
    capture: CapturePort,
    *,
    replace: bool = False,
    graph: SourceGraph | None = None,
) -> Path:
    resolved = load_collection(artifact, graph)
    if destination.suffix.lower() != ".olb":
        raise PlainEDAError("CAPTURE_NATIVE_TYPE", "Symbol build output must be an .olb file.")
    with Publication(
        destination, state, replace=replace, inputs=resolved.snapshot.publication_inputs
    ) as publication:
        staging = publication.directory / "materialize"
        staging.mkdir()
        planned_xml = staging / "input.xml"
        native = staging / "library.olb"
        # Decode constructed XML before vendor invocation; no original-native payload participates.
        planned = capture.plan_symbols(resolved.value, planned_xml)
        planned_state = semantic_state(planned, expected=resolved.value)
        if planned_state != semantic_state(resolved.value):
            raise PlainEDAError("BUILD_PLAN_MISMATCH", "The native plan changed Symbol state.")
        capture.materialize_symbols(resolved.value, planned_xml, native, staging)
        observed = capture.observe_symbols(native, staging / "observer")
        expected_state = planned_state
        if expected_state != semantic_state(observed, expected=resolved.value):
            raise PlainEDAError(
                "NATIVE_SEMANTIC_MISMATCH",
                "Reopened OLB differs from resolved Symbol semantics.",
                str(native),
            )
        resolved.snapshot.verify()
        shutil.copyfile(native, publication.staged)
        publication.commit(lambda candidate: content_digest(candidate))
    return destination
