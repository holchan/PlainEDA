"""One bounded owned native frame for identity catalogs and exact curve witnesses.

The catalog carries identities and document membership, never a hidden native
seed or a cached replacement for live contacts, properties, text or geometry.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import zlib
from dataclasses import dataclass
from decimal import Decimal

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import (
    Table,
    equal,
    freeze,
    read_json,
    sequence,
    table,
    text,
)
from plaineda.core.values import EntityId
from plaineda.footprint.artwork import Arc, Entity, Kind, Path
from plaineda.footprint.artwork_io import by_layer
from plaineda.footprint.contacts import Padstack, Pin, Via
from plaineda.footprint.display import layer_name as validate_layer_name
from plaineda.footprint.package import Footprint
from plaineda.footprint.parameters import Settings, TextBlock
from plaineda.footprint.properties import Definition
from plaineda.footprint.step import Step
from plaineda.footprint.technology import Technology
from plaineda.native.allegro import layer_state, state_transport
from plaineda.native.allegro.observation import Observation

ATTACHMENT = state_transport.NAME
# Large artwork catalogs still contain identities and membership only. Keep
# explicit bounds below the native observation parser's 32 MB record limit.
MAX_BYTES = state_transport.MAX_BYTES
MAX_RAW_BYTES = 16_000_000


@dataclass(frozen=True)
class ArtworkMember:
    id: EntityId
    kind: Kind | None = None

    def document(self) -> tuple[str, ...]:
        return (self.id.value, self.kind.value) if self.kind is not None else (self.id.value,)


@dataclass(frozen=True)
class ArtworkIdentity:
    id: EntityId | str
    entities: tuple[ArtworkMember, ...]

    @property
    def key(self) -> str:
        return self.id.value if isinstance(self.id, EntityId) else self.id


@dataclass(frozen=True)
class MasterIdentity:
    name: str
    artwork: ArtworkIdentity


@dataclass(frozen=True)
class Catalog:
    artifact: EntityId
    name: str
    artworks: tuple[ArtworkIdentity, ...]
    padstacks: tuple[tuple[str, EntityId], ...]
    pins: tuple[EntityId, ...]
    texts: tuple[EntityId, ...]
    text_blocks: tuple[tuple[int, EntityId], ...]
    drawing_layers: tuple[tuple[str, EntityId], ...] = ()
    property_definitions: tuple[str, ...] = ()
    masters: tuple[MasterIdentity, ...] = ()
    constraint_modes: tuple[tuple[str, str], ...] = ()
    constraint_sets: tuple[tuple[str, str, EntityId], ...] = ()
    constraint_values: tuple[tuple[str, str, str, str], ...] = ()
    property_presence: tuple[tuple[str, str], ...] = ()
    step_models: tuple[tuple[str, EntityId], ...] = ()
    layer_presence: layer_state.Presence = ()
    palette_present: bool = False
    vias: tuple[tuple[int, EntityId], ...] = ()

    def document(self) -> Table:
        result = table(
            freeze(
                {
                    "artifact": self.artifact.value,
                    "name": self.name,
                    "artworks": [
                        {
                            **(
                                {"id": art.key}
                                if isinstance(art.id, EntityId)
                                else {"layer": art.key}
                            ),
                            "entities": [item.document() for item in art.entities],
                        }
                        for art in self.artworks
                    ],
                    "padstacks": [[name, identity.value] for name, identity in self.padstacks],
                    "pins": [identity.value for identity in self.pins],
                    "texts": [identity.value for identity in self.texts],
                    "text_blocks": [
                        [index, identity.value] for index, identity in self.text_blocks
                    ],
                    "drawing_layers": [
                        [name, identity.value] for name, identity in self.drawing_layers
                    ],
                    "property_definitions": list(self.property_definitions),
                }
            )
        )
        if self.masters:
            result = result.with_field(
                "masters",
                tuple(
                    table(
                        freeze(
                            {
                                "name": master.name,
                                "id": master.artwork.key,
                                "entities": [item.document() for item in master.artwork.entities],
                            }
                        )
                    )
                    for master in self.masters
                ),
            )
        if self.constraint_modes:
            result = result.with_field(
                "constraint_modes", tuple(tuple(item) for item in self.constraint_modes)
            )
        if self.constraint_sets:
            result = result.with_field(
                "constraint_sets",
                tuple(
                    (family, name, identity.value)
                    for family, name, identity in self.constraint_sets
                ),
            )
        if self.constraint_values:
            result = result.with_field("constraint_values", self.constraint_values)
        if self.property_presence:
            result = result.with_field("property_presence", self.property_presence)
        if self.step_models:
            result = result.with_field(
                "step_models",
                tuple((label, identity.value) for label, identity in self.step_models),
            )
        if self.layer_presence:
            result = result.with_field("layer_presence", self.layer_presence)
        if self.palette_present:
            result = result.with_field("palette_present", True)
        if self.vias:
            result = result.with_field(
                "vias", tuple((index, item.value) for index, item in self.vias)
            )
        return result

    @classmethod
    def from_footprint(
        cls, footprint: Footprint, curve_tolerance: Decimal | None = None
    ) -> Catalog:
        from plaineda.native.allegro import constraints, curves, property_reader
        from plaineda.native.allegro.identity_requirements import constraint_state
        from plaineda.native.allegro.property_owners import assignments

        def member(entity: Entity) -> ArtworkMember:
            # This catalog is a legacy read-compatibility carrier. New source
            # occurrences have no identity and therefore add no member record.
            if entity.id is None:
                raise ValueError("An identity-free Artwork occurrence has no legacy member record.")
            projected = curves.lower(entity, footprint.units, curve_tolerance)
            ambiguous = (
                entity.kind is Kind.LINE
                and isinstance(projected.geometry, Path)
                and len(projected.geometry.segments) == 1
                and isinstance(projected.geometry.segments[0], Arc)
            )
            return ArtworkMember(entity.id, Kind.LINE if ambiguous else None)

        state = constraint_state(footprint)
        display = Settings.read(footprint.section("parameters")).display
        property_rows = assignments(footprint)
        used = {item.property.casefold() for item in property_rows}
        legacy_artwork_keys = {
            entity.id.value
            for art in footprint.artworks
            for entity in art[1].entities
            if entity.id is not None
            and (
                entity.net
                or entity.properties.entries
                or any(
                    item.target == entity.id.value
                    for item in (*property_rows, *state.assignments)
                )
                or curves.requires_carrier(entity, footprint.units, curve_tolerance)
            )
        }
        for art in footprint.artworks:
            for entity in art[1].entities:
                if (
                    entity.id is not None
                    and entity.owner is not None
                    and entity.owner.id is not None
                    and entity.owner.id.value in legacy_artwork_keys
                ):
                    legacy_artwork_keys.add(entity.id.value)
        property_defaults = {
            (item.target, item.property.casefold()): item.value
            for item in property_reader.default_assignments(footprint.units)
        }
        mode_defaults = constraints.generic_modes() | {
            ("Electrical", name): value for name, value in constraints.DEFAULT_MODES.items()
        }
        return cls(
            footprint.id,
            footprint.name,
            tuple(
                ArtworkIdentity(
                    art.layer if art.id == art.layer else EntityId(art.id),
                    tuple(
                        member(entity)
                        for entity in art.entities
                        if entity.id is not None and entity.id.value in legacy_artwork_keys
                    ),
                )
                for art in by_layer(tuple(art for _, art in footprint.artworks))
            ),
            tuple(
                (recipe.name, recipe.id)
                for section in footprint.padstacks
                if (recipe := Padstack.read(section.document))
            ),
            tuple(pin.id for pin in Pin.read_all(footprint.section("pins"))),
            (),
            tuple(
                (block.index, block.id)
                for block in TextBlock.read_all(footprint.section("parameters"))
            ),
            tuple(
                (layer.name, layer.id)
                for layer in Technology.read(footprint.section("technology")).layers
            ),
            tuple(
                item.name
                for item in Definition.read_all(footprint.section("properties"))
                if item.hidden and item.name.casefold() not in used
            ),
            tuple(
                MasterIdentity(
                    master.name,
                    ArtworkIdentity(
                        master.id,
                        tuple(
                            member(entity)
                            for entity in master.artwork.entities
                            if entity.id is not None
                        ),
                    ),
                )
                for master in footprint.masters
            ),
            tuple(
                (item.family, item.name)
                for item in state.modes
                if mode_defaults.get((item.family, item.name)) == item.value
            ),
            tuple(
                (item.family, item.name, item.id)
                for item in state.definitions
                if item.family in {"Physical", "Spacing", "SameNet"}
            ),
            tuple(
                (item.family, item.name, value.layer, value.name)
                for item in state.definitions
                if item.family in {"Physical", "Spacing", "SameNet"}
                for value in item.values
                if constraints.default_values(item.family, value.layer, footprint.units).get(
                    value.name
                )
                == value.value
            ),
            tuple(
                (item.target, item.property)
                for item in assignments(footprint)
                if (item.target, item.property.casefold()) in property_defaults
                and equal(item.value, property_defaults[item.target, item.property.casefold()])
            ),
            tuple(
                (model.mapping, model.id)
                for model in Step.read(footprint.section("step")).models
                if model.id != EntityId("model:" + model.mapping)
            ),
            layer_state.presence(display),
            layer_state.palette_presence(display),
            tuple(
                (via.index, via.id)
                for via in Via.read_all(footprint.section("pins"))
                if via.index is not None
            ),
        )

    @classmethod
    def read(cls, data: Table) -> Catalog:
        required = {
            "artifact",
            "name",
            "artworks",
            "padstacks",
            "pins",
            "texts",
            "text_blocks",
        }
        supplied = {key for key, _ in data.entries}
        if not required <= supplied or not supplied <= required | {
            "drawing_layers",
            "property_definitions",
            "masters",
            "constraint_modes",
            "constraint_sets",
            "constraint_values",
            "property_presence",
            "step_models",
            "layer_presence",
            "palette_present",
            "vias",
        }:
            raise PlainEDAError("INVALID_NATIVE_CATALOG", "Unknown or missing identity fields.")
        seen: set[EntityId] = set()

        def identity(value: object) -> EntityId:
            if not isinstance(value, str):
                raise PlainEDAError("INVALID_NATIVE_CATALOG", "An identity must be text.")
            result = EntityId(value)
            if result in seen:
                raise PlainEDAError("INVALID_NATIVE_CATALOG", "Duplicate catalog identity.")
            seen.add(result)
            return result

        artifact = identity(data.require("artifact"))
        name = text(data.require("name"))
        if not name.strip() or len(name) > 1024 or any(ord(c) < 32 for c in name):
            raise PlainEDAError("INVALID_NATIVE_CATALOG", "Invalid artifact display name.")
        artworks: list[ArtworkIdentity] = []
        artwork_layers: set[str] = set()
        for raw in sequence(data.require("artworks")):
            row = table(raw)
            if {key for key, _ in row.entries} not in ({"id", "entities"}, {"layer", "entities"}):
                raise PlainEDAError("INVALID_NATIVE_CATALOG", "Invalid artwork identity record.")
            members: list[ArtworkMember] = []
            if row.get("layer") is not None:
                document_id: EntityId | str = text(row.require("layer"))
                validate_layer_name(document_id)
                if document_id in artwork_layers:
                    raise PlainEDAError("INVALID_NATIVE_CATALOG", "Duplicate artwork layer.")
                artwork_layers.add(document_id)
            else:
                document_id = identity(row.require("id"))
            for raw_member in sequence(row.require("entities")):
                member = sequence(raw_member)
                if len(member) not in {1, 2}:
                    raise PlainEDAError("INVALID_NATIVE_CATALOG", "Invalid artwork member pair.")
                kind = Kind.LINE if len(member) == 2 and member[1] == "LINE" else None
                if len(member) == 2 and kind is None:
                    raise PlainEDAError("INVALID_NATIVE_CATALOG", "Invalid artwork member kind.")
                members.append(ArtworkMember(identity(member[0]), kind))
            artworks.append(ArtworkIdentity(document_id, tuple(members)))
        stacks: list[tuple[str, EntityId]] = []
        names: set[str] = set()
        for raw in sequence(data.require("padstacks")):
            row = sequence(raw)
            if len(row) != 2:
                raise PlainEDAError("INVALID_NATIVE_CATALOG", "Invalid padstack identity pair.")
            stack_name = text(row[0])
            if not stack_name or stack_name.casefold() in names:
                raise PlainEDAError("INVALID_NATIVE_CATALOG", "Duplicate or empty padstack name.")
            names.add(stack_name.casefold())
            stacks.append((stack_name, identity(row[1])))
        pins = tuple(identity(value) for value in sequence(data.require("pins")))
        texts = tuple(identity(value) for value in sequence(data.require("texts")))
        blocks: list[tuple[int, EntityId]] = []
        indices: set[int] = set()
        for raw in sequence(data.require("text_blocks")):
            row = sequence(raw)
            if len(row) != 2 or type(row[0]) is not int or not 0 <= row[0] < 128:
                raise PlainEDAError("INVALID_NATIVE_CATALOG", "Invalid text-block identity pair.")
            index = row[0]
            if index in indices:
                raise PlainEDAError("INVALID_NATIVE_CATALOG", "Duplicate text-block index.")
            indices.add(index)
            blocks.append((index, identity(row[1])))
        drawings: list[tuple[str, EntityId]] = []
        layer_names: set[str] = set()
        for raw in sequence(data.get("drawing_layers", ())):
            row = sequence(raw)
            if len(row) != 2:
                raise PlainEDAError(
                    "INVALID_NATIVE_CATALOG", "Invalid drawing-layer identity pair."
                )
            layer_name = text(row[0])
            if (
                len(layer_name.split("/")) != 2
                or not all(layer_name.split("/"))
                or layer_name.casefold() in layer_names
            ):
                raise PlainEDAError("INVALID_NATIVE_CATALOG", "Invalid drawing-layer name.")
            layer_names.add(layer_name.casefold())
            drawings.append((layer_name, identity(row[1])))
        definitions = tuple(text(value) for value in sequence(data.get("property_definitions", ())))
        if len({name.casefold() for name in definitions}) != len(definitions) or any(
            not name or name.upper().startswith("PLAINEDA_") for name in definitions
        ):
            raise PlainEDAError("INVALID_NATIVE_CATALOG", "Invalid property-definition names.")
        masters: list[MasterIdentity] = []
        master_names: set[str] = set()
        for raw in sequence(data.get("masters", ())):
            row = table(raw)
            if {key for key, _ in row.entries} != {"id", "name", "entities"}:
                raise PlainEDAError("INVALID_NATIVE_CATALOG", "Invalid master identity record.")
            master_name = text(row.require("name"))
            if not master_name or master_name.casefold() in master_names:
                raise PlainEDAError("INVALID_NATIVE_CATALOG", "Invalid master name or kind.")
            master_names.add(master_name.casefold())
            master_id = identity(row.require("id"))
            members = []
            for raw_member in sequence(row.require("entities")):
                member = sequence(raw_member)
                if len(member) not in {1, 2}:
                    raise PlainEDAError("INVALID_NATIVE_CATALOG", "Invalid master member pair.")
                member_kind = Kind.LINE if len(member) == 2 and member[1] == "LINE" else None
                if len(member) == 2 and member_kind is None:
                    raise PlainEDAError("INVALID_NATIVE_CATALOG", "Invalid master member kind.")
                members.append(ArtworkMember(identity(member[0]), member_kind))
            masters.append(MasterIdentity(master_name, ArtworkIdentity(master_id, tuple(members))))
        modes: list[tuple[str, str]] = []
        for raw in sequence(data.get("constraint_modes", ())):
            pair = sequence(raw)
            if len(pair) != 2 or not all(isinstance(item, str) and item for item in pair):
                raise PlainEDAError("INVALID_NATIVE_CATALOG", "Invalid constraint mode identity.")
            family, mode_name = text(pair[0]), text(pair[1])
            if (
                family not in {"Electrical", "Physical", "Spacing", "SameNet"}
                or (family, mode_name) in modes
            ):
                raise PlainEDAError(
                    "INVALID_NATIVE_CATALOG", "Unknown or repeated constraint mode."
                )
            modes.append((family, mode_name))
        csets: list[tuple[str, str, EntityId]] = []
        for raw in sequence(data.get("constraint_sets", ())):
            row = sequence(raw)
            if len(row) != 3 or text(row[0]) not in {"Physical", "Spacing", "SameNet"}:
                raise PlainEDAError(
                    "INVALID_NATIVE_CATALOG", "Invalid generic constraint identity."
                )
            family, cset_name = text(row[0]), text(row[1])
            if not cset_name or any(item[:2] == (family, cset_name) for item in csets):
                raise PlainEDAError(
                    "INVALID_NATIVE_CATALOG", "Duplicated generic constraint identity."
                )
            csets.append((family, cset_name, identity(row[2])))
        presence: list[tuple[str, str, str, str]] = []
        for raw in sequence(data.get("constraint_values", ())):
            row = sequence(raw)
            if len(row) != 4:
                raise PlainEDAError(
                    "INVALID_NATIVE_CATALOG", "Invalid constraint presence witness."
                )
            item = (text(row[0]), text(row[1]), text(row[2]), text(row[3]))
            if (
                item in presence
                or item[:2] not in {value[:2] for value in csets}
                or not item[2]
                or not item[3]
            ):
                raise PlainEDAError(
                    "INVALID_NATIVE_CATALOG", "Ambiguous constraint presence witness."
                )
            presence.append(item)
        property_presence: list[tuple[str, str]] = []
        property_keys: set[tuple[str, str]] = set()
        for raw in sequence(data.get("property_presence", ())):
            row = sequence(raw)
            if len(row) != 2:
                raise PlainEDAError("INVALID_NATIVE_CATALOG", "Invalid property presence witness.")
            target, property_name = text(row[0]), text(row[1])
            if target != "design":
                EntityId(target)
            key = target, property_name.casefold()
            if (
                not property_name
                or any(ord(character) < 32 for character in property_name)
                or property_name.upper().startswith("PLAINEDA_")
                or key in property_keys
            ):
                raise PlainEDAError(
                    "INVALID_NATIVE_CATALOG", "Ambiguous property presence witness."
                )
            property_keys.add(key)
            property_presence.append((target, property_name))
        step_models: list[tuple[str, EntityId]] = []
        for raw in sequence(data.get("step_models", ())):
            row = sequence(raw)
            if len(row) != 2 or row[0] not in {"primary", "alt"}:
                raise PlainEDAError("INVALID_NATIVE_CATALOG", "Invalid STEP model identity alias.")
            label = text(row[0])
            if label in {item[0] for item in step_models} or row[1] == "model:" + label:
                raise PlainEDAError("INVALID_NATIVE_CATALOG", "Duplicate STEP mapping alias.")
            step_models.append((label, identity(row[1])))
        layer_presence: list[tuple[str, tuple[str, ...]]] = []
        layer_names_seen: set[str] = set()
        for raw in sequence(data.get("layer_presence", ())):
            row = sequence(raw)
            if len(row) != 2:
                raise PlainEDAError("INVALID_NATIVE_CATALOG", "Invalid layer presence witness.")
            appearance_name = text(row[0])
            validate_layer_name(appearance_name)
            fields = tuple(text(value) for value in sequence(row[1]))
            if (
                appearance_name.casefold() in layer_names_seen
                or not fields
                or len(set(fields)) != len(fields)
                or set(fields) - {"color", "pattern", "visible"}
            ):
                raise PlainEDAError("INVALID_NATIVE_CATALOG", "Ambiguous layer presence witness.")
            layer_names_seen.add(appearance_name.casefold())
            layer_presence.append((appearance_name, fields))
        palette_present = data.get("palette_present", False)
        if type(palette_present) is not bool or (
            "palette_present" in supplied and palette_present is not True
        ):
            raise PlainEDAError("INVALID_NATIVE_CATALOG", "Invalid palette presence witness.")
        vias: list[tuple[int, EntityId]] = []
        via_indices: set[int] = set()
        for raw in sequence(data.get("vias", ())):
            row = sequence(raw)
            if len(row) != 2 or type(row[0]) is not int or row[0] < 0 or row[0] in via_indices:
                raise PlainEDAError("INVALID_NATIVE_CATALOG", "Invalid via identity/index witness.")
            via_indices.add(row[0])
            vias.append((row[0], identity(row[1])))
        if vias != sorted(vias):
            raise PlainEDAError(
                "INVALID_NATIVE_CATALOG", "Via identity order differs from indices."
            )
        return cls(
            artifact,
            name,
            tuple(artworks),
            tuple(stacks),
            pins,
            texts,
            tuple(blocks),
            tuple(drawings),
            definitions,
            tuple(masters),
            tuple(modes),
            tuple(csets),
            tuple(presence),
            tuple(property_presence),
            tuple(step_models),
            tuple(layer_presence),
            palette_present,
            tuple(vias),
        )


@dataclass(frozen=True)
class Frame:
    catalog: Catalog
    curves: Table

def read(observed: Observation) -> Frame | None:
    inventory = dict(observed.inventory)
    value = state_transport.resolve(
        inventory.get("plaineda_state"), inventory.get("plaineda_state_parts")
    )
    if value is None:
        return None
    if len(value.encode("utf-8")) > MAX_BYTES:
        raise PlainEDAError("INVALID_NATIVE_STATE", "Invalid owned attachment type or size.")
    envelope = table(read_json(value))
    if (
        {key for key, _ in envelope.entries}
        != {
            "magic",
            "version",
            "flags",
            "raw_length",
            "stored_length",
            "sha256",
            "payload",
        }
        or (envelope.get("magic"), envelope.get("version"), envelope.get("flags"))
        != (
            "PLAINEDA",
            1,
            "zlib9-base64",
        )
        or type(envelope.get("version")) is not int
    ):
        raise PlainEDAError("INVALID_NATIVE_STATE", "Unknown owned attachment frame.")
    raw_length, stored_length = envelope.get("raw_length"), envelope.get("stored_length")
    checksum, payload = envelope.get("sha256"), envelope.get("payload")
    if (
        type(raw_length) is not int
        or not 0 < raw_length <= MAX_RAW_BYTES
        or type(stored_length) is not int
        or not 0 < stored_length <= MAX_BYTES
        or not isinstance(checksum, str)
        or len(checksum) != 64
        or any(character not in "0123456789abcdef" for character in checksum)
        or not isinstance(payload, str)
        or not payload.isascii()
    ):
        raise PlainEDAError("INVALID_NATIVE_STATE", "Invalid attachment lengths or checksum.")
    try:
        stored = base64.b64decode(payload, validate=True)
        if len(stored) != stored_length:
            raise PlainEDAError("INVALID_NATIVE_STATE", "Stored attachment length differs.")
        decoder = zlib.decompressobj(wbits=15)
        raw = decoder.decompress(stored, raw_length + 1)
        if (
            len(raw) != raw_length
            or not decoder.eof
            or decoder.unused_data
            or decoder.unconsumed_tail
            or not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), checksum)
        ):
            raise PlainEDAError("INVALID_NATIVE_STATE", "Owned attachment integrity check failed.")
        data = table(read_json(raw.decode("utf-8")))
    except (binascii.Error, zlib.error, UnicodeDecodeError) as exc:
        raise PlainEDAError("INVALID_NATIVE_STATE", "Corrupt encoded attachment payload.") from exc
    if {key for key, _ in data.entries} != {"schema", "catalog", "curves"} or (
        data.require("schema") != "plaineda/native-state/1"
    ):
        raise PlainEDAError("INVALID_NATIVE_STATE", "Unknown owned native frame.")
    return Frame(Catalog.read(table(data.require("catalog"))), table(data.require("curves")))


def owned_names(observed: Observation) -> frozenset[str]:
    """Only a complete validated frame establishes ownership of its physical parts."""
    if read(observed) is None:
        return frozenset()
    result = {ATTACHMENT}
    parts = dict(observed.inventory).get("plaineda_state_parts")
    if isinstance(parts, tuple):
        for part in parts:
            assert isinstance(part, tuple) and isinstance(part[0], str)
            result.add(part[0])
    return frozenset(result)
