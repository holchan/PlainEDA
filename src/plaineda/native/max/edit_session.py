"""Transient geometry editing with explicit source ownership and guarded text saves."""

from __future__ import annotations

import math
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import (
    Table,
    Value,
    canonical_json,
    digest,
    dumps,
    freeze,
    load,
    read_json,
    sequence,
    table,
    text,
)
from plaineda.core.publication_group import PublicationGroup
from plaineda.core.resolution import EMPTY_RESOLVER, Provider, Resolver
from plaineda.core.source_graph import SourceGraph
from plaineda.core.source_graph import source as relationship
from plaineda.core.transactions import Publication, content_digest
from plaineda.core.values import EntityId, number
from plaineda.footprint import artwork_io
from plaineda.footprint.artwork import (
    Arc,
    Artwork,
    Circle,
    Cubic,
    Entity,
    Geometry,
    Kind,
    Point,
    Segment,
    artwork_data,
    artwork_from_data,
    entity_data,
    geometry_from_data,
    semantic_data,
)
from plaineda.footprint.artwork import (
    Path as GeometryPath,
)
from plaineda.footprint.artwork_context import DEFAULT_LAYERS, validate_role
from plaineda.footprint.contacts import NamedFigure, Padstack, Pin, Via, padstack_registry
from plaineda.footprint.package import Footprint, validate_state
from plaineda.footprint.package import read as read_package
from plaineda.footprint.technology import Technology
from plaineda.native.allegro.artwork_runtime import handle as artwork_handle
from plaineda.native.max.projection import project, project_entity
from plaineda.native.max.topology import validate_edit as validate_topology

SCHEMA = "plaineda/geometry-edit-session/1"


def saved_bindings(witness: Table, accepted: Artwork, reopened: Artwork) -> tuple[Table, ...]:
    """Bind live handles to reopened facts, preserving direct owners and multiplicity.

    Correspondence is prepared before publication. Neither writer order nor optional
    source IDs identify occurrences; equal siblings consume separate matching rows.
    """
    rows = sequence(witness.require("nodes"))
    if len(rows) != len(accepted.entities) or len(rows) != len(reopened.entities):
        raise PlainEDAError("MAX_BINDING_MISMATCH", "Saved occurrence counts differ.")

    def signature(artwork: Artwork, entity: Entity) -> str:
        children = tuple(
            sorted(signature(artwork, child) for child in artwork.entities if child.owner is entity)
        )
        return canonical_json(
            entity_data(entity).without("id", "parent").with_field("children", children)
        )

    matches: dict[int, Entity] = {}

    def match(source_owner: Entity | None, target_owner: Entity | None) -> None:
        available = [entity for entity in reopened.entities if entity.owner is target_owner]
        for index, entity in enumerate(accepted.entities):
            if entity.owner is not source_owner:
                continue
            key = signature(accepted, entity)
            selected = next(
                (i for i, item in enumerate(available) if signature(reopened, item) == key), None
            )
            if selected is None:
                raise PlainEDAError(
                    "MAX_BINDING_MISMATCH", "Saved facts or direct void ownership differ."
                )
            target = available.pop(selected)
            matches[index] = target
            match(entity, target)
        if available:
            raise PlainEDAError("MAX_BINDING_MISMATCH", "Unmatched saved occurrences remain.")

    match(None, None)
    return tuple(
        _document(
            {
                "handle": table(row).require("handle"),
                "occurrence": next(
                    i for i, entity in enumerate(reopened.entities) if entity is matches[index]
                ),
                "entity": entity_data(matches[index]).without("id", "parent"),
            }
        )
        for index, row in enumerate(rows)
    )


def _document(fields: dict[str, Value]) -> Table:
    return Table(tuple(sorted(fields.items())))


@dataclass(frozen=True)
class GeometryEditSession:
    """Engine-owned baseline; hosts supply geometry witnesses, never source resolution."""

    source: Path
    baseline: Artwork
    inputs: tuple[tuple[Path, str], ...]
    context: Table
    helpers: tuple[Table, ...] = ()
    owner: Path | None = None
    resolver: Resolver = EMPTY_RESOLVER

    def data(self) -> Table:
        return _document(
            {
                "schema": SCHEMA,
                "source": str(self.source),
                "owner": str(self.owner) if self.owner is not None else "",
                "libraries": tuple(
                    Table((("name", provider.name), ("root", str(provider.root.resolve()))))
                    for provider in self.resolver.providers
                ),
                "semantic_digest": digest(artwork_data(self.baseline)),
                "baseline": artwork_data(self.baseline),
                "inputs": tuple(
                    table(freeze({"path": str(path), "digest": value}))
                    for path, value in self.inputs
                ),
                "context": self.context,
                "helpers": self.helpers,
                "capabilities": table(
                    freeze(
                        {
                            "save": True,
                            "reload": True,
                            "validate": True,
                            "create": True,
                            "delete": True,
                            "geometry": ["line", "arc", "circle", "path", "cubic"],
                            "electrical_freeform": False,
                        }
                    )
                ),
            }
        )

    def envelope(self, session_file: Path) -> Table:
        projected = self.baseline.with_entities(
            tuple(project_entity(entity, self.baseline.units) for entity in self.baseline.entities)
        )
        return _document(
            {
                "schema": "plaineda/max-projection/2",
                "session": str(session_file.resolve()),
                "baseline_digest": digest(artwork_data(self.baseline)),
                "source_path": str(self.source),
                "owner_path": str(self.owner) if self.owner is not None else "",
                "source": artwork_data(self.baseline),
                "projection": artwork_data(projected),
                "context": self.context,
                "helpers": self.helpers,
                "capabilities": self.data().require("capabilities"),
            }
        )

    def verify(self, resolver: Resolver | None = None) -> None:
        for path, expected in self.inputs:
            if content_digest(path) != expected:
                raise PlainEDAError(
                    "SOURCE_CHANGED_DURING_EDIT",
                    "An input changed while this geometry session was open.",
                    str(path),
                    "Reload before saving; your Max edits remain in the scene.",
                )
        graph = (resolver or self.resolver).source_graph()
        identity = self.baseline.id if self.context.get("role") in {"SHAPE", "FLASH"} else None
        current = graph.resolve(
            self.source,
            lambda document: artwork_from_data(document, identity=identity),
        ).value
        if self.context.get("role") == "ARTWORK" and self.baseline.layer:
            leaves = artwork_io.by_layer((current,))
            if len(leaves) == 1:
                current = leaves[0]
        if current.layer != self.baseline.layer or digest(semantic_data(current)) != digest(
            semantic_data(self.baseline)
        ):
            raise PlainEDAError(
                "SOURCE_CHANGED_DURING_EDIT", "The resolved geometry baseline changed."
            )

    def validate(self, candidate: Artwork, witness: Table | None = None) -> Artwork:
        if candidate.id != self.baseline.id or candidate.units != self.baseline.units:
            raise PlainEDAError(
                "MAX_SCOPE_CHANGED", "The edit session cannot change its identity or units."
            )
        if self.baseline.layer and any(
            entity.layer != self.baseline.layer for entity in candidate.entities
        ):
            raise PlainEDAError("MAX_SCOPE_CHANGED", "Edit one declared artwork layer per session.")
        baseline = self.baseline
        if witness is not None:
            # Session-only occurrence correspondence; never serialize these keys to source.
            members = list(baseline.entities)
            used: set[int] = set()
            for row_value in sequence(witness.require("nodes")):
                row = table(row_value)
                reading = row.get("circle_reading")
                if reading is None:
                    continue
                geometry = geometry_from_data(
                    table(read_json(text(table(reading).require("source"))))
                )
                metadata = table(row.require("metadata"))
                occurrence = table(reading).require("occurrence")
                matches = [
                    index
                    for index, entity in enumerate(baseline.entities)
                    if index not in used
                    and index == occurrence
                    and entity.geometry == geometry
                    and entity.kind.value == metadata.require("kind")
                    and entity.layer == metadata.require("layer")
                ]
                if len(matches) != 1:
                    raise PlainEDAError(
                        "MAX_TOPOLOGY_UNPROVEN",
                        "The circle reading does not identify one saved occurrence.",
                        text(row.require("key")),
                    )
                index = matches[0]
                used.add(index)
                members[index] = replace(members[index], id=EntityId(text(row.require("key"))))
            baseline = baseline.with_entities(tuple(members))
        candidate = validate_topology(baseline, candidate)
        validate_role(
            candidate,
            text(self.context.require("role")),
            text(self.context.require("name")),
        )
        for entity in candidate.entities:
            if (
                entity.kind is Kind.CLINE
                and isinstance(entity.geometry, GeometryPath)
                and any(isinstance(segment, Cubic) for segment in entity.geometry.segments)
            ):
                raise PlainEDAError(
                    "ELECTRICAL_FREEFORM_UNCHARACTERIZED",
                    "Electrical paths require straight or circular segments; cubic artwork "
                    "tolerance cannot establish routing invariants.",
                    entity.id.value if entity.id is not None else entity.layer,
                )

        return candidate


def _helpers(package: Footprint, artwork: Artwork) -> tuple[Table, ...]:
    """Readable pin/origin/bounds context is display-only, never editable artwork."""
    helpers: list[Table] = []

    def point(x: Decimal, y: Decimal) -> list[Decimal]:
        return [package.units.convert(x, artwork.units), package.units.convert(y, artwork.units)]

    helpers.append(
        table(
            freeze(
                {
                    "id": "origin",
                    "label": "Origin",
                    "type": "anchor",
                    "point": [0, 0],
                    "readonly": True,
                }
            )
        )
    )
    padstacks = padstack_registry(
        tuple(Padstack.read(section.document) for section in package.padstacks)
    )
    masters = {(master.kind, master.name.casefold()): master for master in package.masters}
    for pin in (*Pin.read_all(package.section("pins")), *Via.read_all(package.section("pins"))):
        is_pin = isinstance(pin, Pin)
        recipe = padstacks[pin.padstack.value]
        if is_pin:
            label = f"Pin {pin.number}" if pin.number else f"Mechanical pin at {pin.position}"
        else:
            label = (
                f"Via {recipe.name} at "
                f"({package.units.convert(pin.position.x, artwork.units)}, "
                f"{package.units.convert(pin.position.y, artwork.units)})"
            )
        mirrored = pin.mirrored if is_pin else pin.mirror in {"BOTH", "GEOMETRY"}
        helpers.append(
            table(
                freeze(
                    {
                        "id": f"{'pin' if is_pin else 'via'}-{pin.id.value}",
                        "label": label,
                        "type": "anchor",
                        "point": point(pin.position.x, pin.position.y),
                        "readonly": True,
                    }
                )
            )
        )
        quadrant = (pin.rotation % 360) / 90
        if quadrant == int(quadrant):
            cosine, sine = (
                (Decimal(1), Decimal(0)),
                (Decimal(0), Decimal(1)),
                (Decimal(-1), Decimal(0)),
                (Decimal(0), Decimal(-1)),
            )[int(quadrant) % 4]
        else:
            angle = math.radians(float(pin.rotation))
            cosine, sine = Decimal(str(math.cos(angle))), Decimal(str(math.sin(angle)))

        def center(
            x: Decimal,
            y: Decimal,
            pin: Pin | Via = pin,
            cosine: Decimal = cosine,
            sine: Decimal = sine,
            mirrored: bool = mirrored,
        ) -> list[Decimal]:
            # Context is a display projection. It never supplies reconstruction geometry.
            x = -x if mirrored else x
            return point(
                pin.position.x + x * cosine - y * sine, pin.position.y + x * sine + y * cosine
            )

        for index, pad in enumerate(recipe.pads):
            if pad.category != "REGULAR" or not isinstance(pad.detail, NamedFigure):
                continue
            master = masters[(pad.shape, pad.detail.master.casefold())]

            def placed(value: Point, offset: Point = pad.offset) -> Point:
                x, y = center(value.x + offset.x, value.y + offset.y)
                return Point(x, y)

            for entity in master.artwork.entities:
                geometry = _placed_helper(project(entity.geometry, artwork.units), placed, mirrored)
                helper_entity = replace(
                    entity,
                    geometry=geometry,
                    width=package.units.convert(entity.width, artwork.units),
                )
                entity_key = entity.id.value if entity.id is not None else artwork_handle(entity)
                helpers.append(
                    table(
                        freeze(
                            {
                                "id": f"{pin.id.value}-master-{index}-{entity_key}",
                                "label": f"{label} · {pad.selector} · {master.name}",
                                "type": "geometry",
                                "entity": entity_data(helper_entity),
                                "readonly": True,
                            }
                        )
                    )
                )

        outlines = [
            (
                f"pad-{index}",
                f"{label} · {pad.selector} extent",
                pad.shape == "CIRCLE",
                pad.width,
                pad.height,
                pad.offset,
            )
            for index, pad in enumerate(recipe.pads)
            if pad.category == "REGULAR" and pad.width > 0 and pad.height > 0
        ]
        if recipe.drill.width > 0 and recipe.drill.height > 0:
            outlines.append(
                (
                    "drill",
                    f"{label} · drill extent",
                    recipe.drill.kind == "CIRCLE_DRILL",
                    recipe.drill.width,
                    recipe.drill.height,
                    recipe.drill.offset,
                )
            )
        for identity, label, circular, width, height, offset in outlines:
            helpers.append(
                table(
                    freeze(
                        {
                            "id": f"{pin.id.value}-{identity}",
                            "label": label,
                            "type": "circle" if circular else "rectangle",
                            "center": center(offset.x, offset.y),
                            "width": package.units.convert(width, artwork.units),
                            "height": package.units.convert(height, artwork.units),
                            "rotation": pin.rotation,
                            "readonly": True,
                        }
                    )
                )
            )
    bounds = table(package.section("design").require("extents"))
    left = point(number(bounds.require("min_x")), number(bounds.require("min_y")))
    right = point(number(bounds.require("max_x")), number(bounds.require("max_y")))
    helpers.append(
        table(
            freeze(
                {
                    "id": "bounds",
                    "label": "Package bounds",
                    "type": "bounds",
                    "minimum": left,
                    "maximum": right,
                    "readonly": True,
                }
            )
        )
    )
    return tuple(helpers)


def _placed_helper(geometry: Geometry, point: Callable[[Point], Point], mirrored: bool) -> Geometry:
    if isinstance(geometry, Circle):
        return replace(geometry, center=point(geometry.center))
    segments: list[Segment] = []
    for segment in geometry.segments:
        moved = replace(segment, start=point(segment.start), end=point(segment.end))
        if isinstance(moved, Arc):
            moved = replace(
                moved, center=point(moved.center), clockwise=moved.clockwise != mirrored
            )
        elif isinstance(moved, Cubic):
            moved = replace(moved, control1=point(moved.control1), control2=point(moved.control2))
        segments.append(moved)
    return GeometryPath(tuple(segments), geometry.closed)


def open_session(
    source: Path,
    *,
    owner: Path | None = None,
    resolver: Resolver = EMPTY_RESOLVER,
    graph: SourceGraph | None = None,
) -> GeometryEditSession:
    graph = graph if graph is not None else resolver.source_graph()
    source = resolver.select(source, graph)
    resolved = graph.resolve(source, artwork_from_data)
    artwork = resolved.value
    inputs = dict(resolved.snapshot.publication_inputs)
    layers = set(DEFAULT_LAYERS) | {entity.layer for entity in artwork.entities}
    nets: set[str] = {entity.net for entity in artwork.entities if entity.net}
    role, name, label, artifact = "ARTWORK", "", source.stem, ""
    source_key = artwork.id
    helpers: tuple[Table, ...] = ()
    if owner is not None:
        owner = resolver.select(owner, graph)
        package = read_package(owner, resolver, graph=graph)
        owned = dict(
            next(section for section in package.sections if section.name == "artwork").resources
        )
        selected_master = next(
            (
                item
                for item in package.masters
                if owned.get(item.source_key, Path()).resolve() == source
            ),
            None,
        )
        selected = next((art for path, art in package.artworks if path.resolve() == source), None)
        if selected_master is not None:
            artwork = selected_master.artwork
        elif selected is not None:
            artwork = selected
        source_key = selected_master.source_key if selected_master is not None else artwork.id
        if owned.get(source_key, Path()).resolve() != source:
            raise PlainEDAError(
                "ARTWORK_OWNER_MISMATCH", "This owner does not declare the selected artwork."
            )
        inputs.update(package.inputs)
        helpers = _helpers(package, artwork)
        artifact, label = package.id.value, package.name
        master = selected_master
        if master is not None:
            role, name, label = master.kind, master.name, master.name
            layers = {"ETCH/TOP"}
            nets = set[str]()
        else:
            technology = Technology.read(package.section("technology"))
            layers.update(layer.name for layer in technology.layers)
            layers.update(
                "ETCH/" + layer.name
                for layer in technology.stackup
                if layer.kind in {"CONDUCTOR", "PLANE"}
            )
            nets.update(
                text(table(row).require("name"))
                for row in sequence(package.section("electrical").require("nets"))
            )
    else:
        layers.update(("ETCH/TOP", "ETCH/BOTTOM"))
    if role == "ARTWORK" and artwork.layer:
        leaves = artwork_io.by_layer((artwork,))
        if len(leaves) == 1:
            artwork = leaves[0]
    if artwork.layer:
        layers = {artwork.layer}
    context = table(
        freeze(
            {
                "schema": "plaineda/artwork-context/1",
                "document": source_key,
                "label": label,
                "role": role,
                "name": name,
                "artifact": artifact,
                "target_layer": artwork.layer
                or ("ETCH/TOP" if role != "ARTWORK" else DEFAULT_LAYERS[0]),
                "scope_layer": artwork.layer,
                "layers": sorted(layers),
                "nets": sorted(nets),
                "kinds": [kind.value for kind in Kind]
                if role == "ARTWORK"
                else ["SHAPE", "RECTANGLE", "VOID"]
                if role == "FLASH"
                else ["SHAPE", "RECTANGLE"],
            }
        )
    )
    session = GeometryEditSession(
        source, artwork, tuple(inputs.items()), context, helpers, owner, resolver
    )
    session.validate(artwork)
    session.verify()
    return session


def read_session(path: Path) -> GeometryEditSession:
    data = table(read_json(path.read_text(encoding="utf-8")))
    if data.get("schema") != SCHEMA or {key for key, _ in data.entries} != {
        "schema",
        "source",
        "owner",
        "libraries",
        "semantic_digest",
        "baseline",
        "inputs",
        "context",
        "helpers",
        "capabilities",
    }:
        raise PlainEDAError("UNKNOWN_MAX_PROTOCOL", "Invalid geometry editing session.")
    baseline = artwork_from_data(table(data.require("baseline")))
    context = table(data.require("context"))
    baseline = replace(baseline, layer=text(context.get("scope_layer", "")))
    if digest(artwork_data(baseline)) != data.require("semantic_digest"):
        raise PlainEDAError("MAX_BASELINE_CORRUPT", "The saved geometry baseline is inconsistent.")
    owner = text(data.require("owner"))
    providers: list[Provider] = []
    for raw in sequence(data.require("libraries")):
        row = table(raw)
        root = Path(text(row.require("root")))
        if {key for key, _ in row.entries} != {"name", "root"} or not root.is_absolute():
            raise PlainEDAError("MAX_BASELINE_CORRUPT", "Invalid session library context.")
        providers.append(Provider(text(row.require("name")), root))
    resolver = Resolver.workspace(None, tuple(providers))
    inputs: list[tuple[Path, str]] = []
    for raw in sequence(data.require("inputs")):
        row = table(raw)
        selected = Path(text(row.require("path")))
        value = text(row.require("digest"))
        if (
            not selected.is_absolute()
            or len(value) != 64
            or any(c not in "0123456789abcdef" for c in value)
        ):
            raise PlainEDAError("MAX_BASELINE_CORRUPT", "Invalid session input snapshot.")
        inputs.append((selected, value))
    source = Path(text(data.require("source")))
    if not source.is_absolute() or source not in dict(inputs):
        raise PlainEDAError("MAX_BASELINE_CORRUPT", "The source is missing from its snapshot.")
    return GeometryEditSession(
        source,
        baseline,
        tuple(inputs),
        context,
        tuple(table(item) for item in sequence(data.require("helpers"))),
        Path(owner) if owner else None,
        resolver,
    )


def _decode_session_artwork(session: GeometryEditSession, document: Table) -> Artwork:
    identity = session.baseline.id if session.context.get("role") in {"SHAPE", "FLASH"} else None
    return artwork_from_data(document, identity=identity)


def _updated_source(
    session: GeometryEditSession, candidate: Artwork, raw: Table | None = None
) -> Table:
    """Replace the selected geometry scope, retaining its explicit source relationship."""
    raw = load(session.source) if raw is None else raw
    candidate = replace(candidate, layer=session.baseline.layer)
    preserve_id = session.context.get("role") == "ARTWORK" and not session.baseline.layer
    if raw.get("compose") is None and raw.get("ref") is None:
        if raw.get("inline") is not None:
            return Table(
                (
                    (
                        "inline",
                        artwork_io.source_data(
                            candidate, scoped=bool(session.baseline.layer), preserve_id=preserve_id
                        ),
                    ),
                )
            )
        return artwork_io.source_data(
            candidate, scoped=bool(session.baseline.layer), preserve_id=preserve_id
        )
    if raw.get("ref") is not None:
        inherited = raw.without("ref").with_field("source", raw.require("ref"))
        raw = Table((("compose", (inherited,)),))
    operations = list(sequence(raw.require("compose")))
    # The editor replaces this geometry collection rather than recovering object identity.
    entities = artwork_io.source_data(candidate, scoped=bool(session.baseline.layer)).require(
        "entities"
    )
    operations.append(Table((("set", Table((("entities", entities),))),)))
    if session.context.get("role") == "ARTWORK" and session.baseline.layer:
        operations.append(Table((("set", Table((("layer", session.baseline.layer),))),)))
        original = resolver_document(session)
        if original.get("id") is not None:
            operations.append(Table((("delete", ("id",)),)))
    return raw.with_field("compose", tuple(operations))


def resolver_document(session: GeometryEditSession) -> Table:
    return session.resolver.source_graph().resolve_table(session.source)


def _local_inherited_save(
    session: GeometryEditSession,
    candidate: Artwork,
    state: Path,
    resolver: Resolver,
    transport: Path,
    *,
    observe_publication: Callable[[Publication], None] | None = None,
) -> Path:
    """Publish a local canvas delta and index delta together; shared definitions stay shared."""
    if session.owner is None:
        raise PlainEDAError(
            "MAX_EDIT_OWNER_REQUIRED",
            "An inherited edit requires its owning Footprint.",
            str(session.source),
            "Open this artwork through its Footprint before saving a local edit.",
        )
    package = read_package(session.owner, resolver)
    manifest_path = package.manifest_path or package.root / "footprint.toml"
    section = next(section for section in package.sections if section.name == "artwork")

    def fresh(name: str) -> Path:
        proposed = package.root / name
        ordinal = 2
        while proposed.exists():
            proposed = package.root / f"{Path(name).stem}-{ordinal}.toml"
            ordinal += 1
        return proposed

    label = re.sub(r"[^A-Za-z0-9_.-]+", "-", session.baseline.id).strip(".-") or "geometry"
    local = fresh("artwork-" + label + "-edit.toml")
    index = fresh("artwork-local.toml")
    try:
        base_locator = Path(os.path.relpath(session.source, local.parent)).as_posix()
    except ValueError:
        base_locator = session.source.as_posix()
    canvas = _updated_source(
        session, candidate, Table((("compose", (Table((("source", base_locator),)),)),))
    )
    domains = table(package.manifest.require("domains"))
    original = domains.require("artwork")
    if isinstance(original, str):
        if section.path is None:
            raise PlainEDAError(
                "MAX_EDIT_SOURCE_REQUIRED",
                "The artwork index has no resolved source path.",
                str(manifest_path),
                "Reload the Footprint and resolve its artwork index before saving.",
            )
        try:
            locator = Path(os.path.relpath(section.path, index.parent)).as_posix()
        except ValueError:
            locator = section.path.as_posix()
        initial = Table(
            (
                ("compose", (Table((("source", locator),)),)),
                ("domain", "artwork"),
                ("schema", "plaineda/composition/1"),
            )
        )
    else:
        relationship_source = table(original)
        relation = "file" if relationship_source.get("file") is not None else "ref"
        if relationship_source.get(relation) is not None:
            reference = relationship_source.without(relation).with_field(
                "source", relationship_source.require(relation)
            )
            initial = Table(
                (
                    ("compose", (reference,)),
                    ("domain", "artwork"),
                    ("schema", "plaineda/composition/1"),
                )
            )
        elif relationship_source.get("inline") is not None:
            # The index keeps the same directory as its original inline owner.
            initial = table(relationship_source.require("inline"))
            if initial.get("compose") is None:
                initial = Table(
                    (
                        (
                            "compose",
                            (
                                Table((("source", text(initial.get("source", ""))),)),
                                Table((("set", initial.without("schema", "source")),)),
                            ),
                        ),
                        ("domain", "artwork"),
                        ("schema", "plaineda/composition/1"),
                    )
                )
        else:
            initial = relationship_source
    operations = sequence(initial.get("compose", ()))
    role = text(session.context.require("role"))
    name = text(session.context.get("name", ""))
    master_edit = role in {"SHAPE", "FLASH"}
    selected_row = (
        next(
            table(row)
            for row in sequence(section.document.require("documents"))
            if (
                table(row).get("role") == role and table(row).get("name") == name
                if master_edit
                else table(row).get("id", table(row).get("layer")) == session.baseline.id
            )
        )
        .without("ref")
        .with_field("file", local.name)
    )
    if role == "ARTWORK":
        selected_row = selected_row.without("id").with_field("layer", session.baseline.layer)
    # Snapshot the selected collection with explicit locators. Unchanged shared
    # canvases remain Ref; ownership never follows the directory of this new index.
    owned = package.snapshot.owned_sources(manifest_path) if package.snapshot else frozenset[Path]()
    resources = dict(section.resources)
    rows_list: list[Table] = []
    for raw_row in sequence(section.document.require("documents")):
        row = table(raw_row)
        key = (
            text(row.get("id", row.get("layer"))) if not master_edit else text(row.require("name"))
        )
        if (master_edit and row.get("role") == role and key == name) or (
            not master_edit and key == session.baseline.id
        ):
            rows_list.append(selected_row)
            continue
        path = resources[key]
        form = "file" if path in owned and row.get("ref") is None else "ref"
        try:
            locator = Path(os.path.relpath(path, index.parent)).as_posix()
        except ValueError:
            if form == "file":
                raise PlainEDAError(
                    "NONPORTABLE_REFERENCE", "Owned artwork must share a volume."
                ) from None
            locator = path.as_posix()
        rows_list.append(row.without("file", "ref").with_field(form, locator))
    rows = tuple(rows_list)
    changed_file = Table((("documents", rows),))
    index_document = initial.with_field("compose", (*operations, Table((("set", changed_file),))))
    manifest = package.manifest.with_field("domains", domains.with_field("artwork", index.name))
    updated_section = replace(
        section,
        document=section.document.with_field("documents", rows),
        path=index,
        resources=tuple(
            (identity, local if identity == session.context.get("document") else path)
            for identity, path in section.resources
        ),
    )
    expected = replace(
        package,
        manifest=manifest,
        sections=tuple(
            updated_section if item.name == "artwork" else item for item in package.sections
        ),
        artworks=tuple(
            (local, candidate) if artwork.id == session.baseline.id else (path, artwork)
            for path, artwork in package.artworks
        ),
        masters=tuple(
            replace(master, artwork=candidate) if master.id.value == session.baseline.id else master
            for master in package.masters
        ),
    )
    validate_state(expected)
    guarded = (*session.inputs, (transport.resolve(), content_digest(transport)))
    canvas_publication = Publication(local, state, inputs=guarded)
    index_publication = Publication(index, state, inputs=guarded)
    owner_publication = Publication(manifest_path, state, replace=True, inputs=guarded)
    if observe_publication is not None:
        for publication in (canvas_publication, index_publication, owner_publication):
            observe_publication(publication)
    with PublicationGroup((canvas_publication, index_publication, owner_publication)) as group:
        canvas_publication.staged.write_text(dumps(canvas), encoding="utf-8", newline="\n")
        index_publication.staged.write_text(dumps(index_document), encoding="utf-8", newline="\n")
        owner_publication.staged.write_text(dumps(manifest), encoding="utf-8", newline="\n")
        observed = resolver.source_graph().resolve_table(relationship(canvas), owner=local)
        if digest(semantic_data(_decode_session_artwork(session, observed))) != digest(
            semantic_data(candidate)
        ):
            raise PlainEDAError("MAX_SAVE_MISMATCH", "The local delta changes unrelated geometry.")

        def validate_committed() -> None:
            if read_package(manifest_path, resolver).semantic_digest != expected.semantic_digest:
                raise PlainEDAError(
                    "MAX_SAVE_MISMATCH", "The local index changes unrelated package state."
                )

        group.commit(validate_committed)
    return local


def _edited_package(package: Footprint, candidate: Artwork, target: Path) -> Footprint:
    """Validate a canvas change against all of its owner's semantic relationships."""
    result = replace(
        package,
        artworks=tuple(
            (target, candidate) if artwork.id == candidate.id else (path, artwork)
            for path, artwork in package.artworks
        ),
        masters=tuple(
            replace(master, artwork=candidate) if master.artwork.id == candidate.id else master
            for master in package.masters
        ),
    )
    validate_state(result)
    return result


def write_session(path: Path, session: GeometryEditSession) -> None:
    """Session transport is transient JSON; the actual source remains TOML."""
    import os

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}-{uuid4()}.new")
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as stream:
            stream.write(canonical_json(session.data()) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def save(
    session_file: Path,
    candidate: Artwork,
    state: Path,
    *,
    resolver: Resolver = EMPTY_RESOLVER,
    expected_baseline: str = "",
    observe_publication: Callable[[Publication], None] | None = None,
    witness: Table | None = None,
) -> GeometryEditSession:
    session = read_session(session_file)
    if expected_baseline and expected_baseline != digest(artwork_data(session.baseline)):
        raise PlainEDAError(
            "SOURCE_CHANGED_DURING_EDIT",
            "This Max projection has an older baseline; reload before saving.",
        )
    # The host witness carries the selected document identity and each entity's
    # layer. Some contextual scopes (pad-master artwork) intentionally omit a
    # document-level layer from the Max header, so retain that owner fact from
    # the engine-validated baseline before comparing or publishing the edit.
    candidate = replace(candidate, layer=session.baseline.layer)
    candidate = session.validate(candidate, witness)
    # Save uses the context that produced this baseline. A different library
    # selection becomes a new baseline through an explicit Reload.
    resolver = session.resolver if session.resolver.providers else resolver
    session.verify(resolver)
    if candidate != session.baseline:
        if session.owner is not None:
            package = read_package(session.owner, resolver)
            if package.snapshot is None:
                raise PlainEDAError("MISSING_SNAPSHOT", "The editing owner has no source snapshot.")
            art_section = next(item for item in package.sections if item.name == "artwork")
            master_edit = session.context.get("role") in {"SHAPE", "FLASH"}
            selected_name = text(session.context.get("name", ""))
            declared = next(
                table(row)
                for row in sequence(art_section.document.require("documents"))
                if (
                    table(row).get("role") == session.context.get("role")
                    and table(row).get("name") == selected_name
                    if master_edit
                    else table(row).get("id", table(row).get("layer")) == candidate.id
                )
            )
            owned = package.snapshot.owned_sources(
                package.manifest_path or package.root / "footprint.toml"
            )
            legacy = (
                session.context.get("role") == "ARTWORK"
                and resolver_document(session).get("id") is not None
            )
            if declared.get("ref") is not None or session.source not in owned or legacy:
                local = _local_inherited_save(
                    session,
                    candidate,
                    state,
                    resolver,
                    session_file,
                    observe_publication=observe_publication,
                )
                refreshed = replace(
                    open_session(local, owner=session.owner, resolver=resolver),
                    baseline=candidate,
                )
                write_session(session_file, refreshed)
                return refreshed
        updated = _updated_source(session, candidate)
        expected = digest(semantic_data(candidate))
        expected_owner = (
            _edited_package(read_package(session.owner, resolver), candidate, session.source)
            if session.owner is not None
            else None
        )

        def validate(staged: Path) -> None:
            # Relative references retain their canonical owner's location during staging.
            observed = resolver.source_graph().resolve_table(
                relationship(load(staged)),
                owner=session.source,
            )
            if digest(semantic_data(_decode_session_artwork(session, observed))) != expected:
                raise PlainEDAError("MAX_SAVE_MISMATCH", "The local edit changes unrelated state.")
            if expected_owner is not None:
                graph = resolver.source_graph(locations=((staged, session.source),))
                owner = expected_owner.manifest_path or expected_owner.root / "footprint.toml"
                if (
                    read_package(owner, resolver, graph=graph).semantic_digest
                    != expected_owner.semantic_digest
                ):
                    raise PlainEDAError(
                        "MAX_SAVE_MISMATCH", "The edit changes unrelated owner state."
                    )

        try:
            pub = Publication(
                session.source,
                state,
                replace=True,
                inputs=(*session.inputs, (session_file.resolve(), content_digest(session_file))),
            )
            if observe_publication is not None:
                observe_publication(pub)
            with pub:
                pub.staged.write_text(dumps(updated), encoding="utf-8", newline="\n")
                pub.commit(validate)
        except PlainEDAError as exc:
            if exc.diagnostic.code in {"INPUT_CHANGED", "DESTINATION_CHANGED"}:
                raise PlainEDAError(
                    "SOURCE_CHANGED_DURING_EDIT",
                    "An input changed during Save; reload first.",
                    exc.diagnostic.location,
                ) from exc
            raise
    refreshed = replace(
        open_session(session.source, owner=session.owner, resolver=resolver), baseline=candidate
    )
    write_session(session_file, refreshed)
    return refreshed
