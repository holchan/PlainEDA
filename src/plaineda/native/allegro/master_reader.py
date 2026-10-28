"""Recover embedded SHAPE/FLASH geometry and registration from live native state."""

from dataclasses import dataclass, replace
from decimal import Decimal
from uuid import NAMESPACE_URL, uuid5

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId, Units, number
from plaineda.footprint.artwork import Point
from plaineda.footprint.masters import PadMaster
from plaineda.native.allegro import artwork_reader, metadata
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.observation import NativeObject, Observation
from plaineda.native.allegro.registered_geometry import restore


@dataclass(frozen=True)
class Masters:
    values: tuple[PadMaster, ...]
    locators: tuple[tuple[EntityId, str], ...]
    members: frozenset[str]
    registrations: tuple[tuple[EntityId, str], ...]
    frames: tuple[tuple[EntityId, Point], ...] = ()


def registration(item: NativeObject, units: Units) -> Point:
    properties = item.properties
    if not isinstance(properties, tuple):
        raise PlainEDAError("NATIVE_MASTER_REGISTRATION_MISSING", "Master properties are missing.")
    values: dict[str, str] = {}
    seen: set[str] = set()
    for row in properties:
        if not isinstance(row, tuple) or len(row) != 2 or not isinstance(row[0], str):
            raise PlainEDAError("NATIVE_MASTER_PROPERTY_UNCLASSIFIED", "Malformed master property.")
        if row[0].casefold() in seen:
            raise PlainEDAError(
                "NATIVE_MASTER_PROPERTY_UNCLASSIFIED", "Unclassified master property.", row[0]
            )
        seen.add(row[0].casefold())
        # Other properties remain on the master owner and are decoded by the
        # common dictionary/property reader. They are never silently discarded.
        if row[0] in {"SHAPE_X_OFF", "SHAPE_Y_OFF"}:
            if not isinstance(row[1], str):
                raise PlainEDAError(
                    "NATIVE_MASTER_REGISTRATION_INVALID", "Registration must be text."
                )
            values[row[0]] = row[1]

    def amount(name: str) -> Decimal:
        if name not in values:
            raise PlainEDAError(
                "NATIVE_MASTER_REGISTRATION_MISSING", "A registration axis is missing.", name
            )
        tokens = values[name].split()
        names = {"MILLIMETERS": "mm", "MILS": "mil", "INCHES": "in", "MICRONS": "um"}
        if len(tokens) != 2 or tokens[1] not in names:
            raise PlainEDAError(
                "NATIVE_MASTER_REGISTRATION_INVALID", "Unknown master registration unit.", name
            )
        return Units(names[tokens[1]], units.accuracy).convert(number(tokens[0]), units)

    return Point(amount("SHAPE_X_OFF"), amount("SHAPE_Y_OFF"))


def read(
    observed: Observation,
    units: Units,
    artifact: EntityId,
    *,
    identities: tuple[metadata.MasterIdentity, ...] | None = None,
) -> Masters:
    native = related(observed.object(observed.root).attributes.get("symdefs"), observed)
    frame = metadata.read(observed)
    catalogs = identities if identities is not None else (frame.catalog.masters if frame else ())
    catalog = {item.name.casefold(): item for item in catalogs}
    names: set[str] = set()
    values: list[PadMaster] = []
    locators: list[tuple[EntityId, str]] = []
    members: set[str] = set()
    registrations: list[tuple[EntityId, str]] = []
    frames: list[tuple[EntityId, Point]] = []
    for item in native:
        fields = dict(item.attributes.entries)
        if set(fields) != {
            "objType",
            "readOnly",
            "parent",
            "bBox",
            "name",
            "prop",
            "type",
            "children",
            "pins",
            "instances",
        }:
            raise PlainEDAError(
                "NATIVE_MASTER_FIELD_UNCLASSIFIED", "Unknown master fields.", item.locator
            )
        name, kind = fields["name"], fields["type"]
        if not isinstance(name, str) or name.casefold() in names or kind not in {"SHAPE", "FLASH"}:
            raise PlainEDAError(
                "NATIVE_MASTER_UNSUPPORTED",
                "Invalid, duplicate or unsupported master.",
                item.locator,
            )
        if fields["pins"] is not None or fields["instances"] is not None:
            raise PlainEDAError(
                "NATIVE_MASTER_UNSUPPORTED", "Pad masters cannot own pin or symbol instances."
            )
        names.add(name.casefold())
        managed = catalog.get(name.casefold())
        identity = (
            EntityId(managed.artwork.key)
            if managed
            else EntityId(
                "master:" + str(uuid5(NAMESPACE_URL, f"{artifact.value}/master/{name.casefold()}"))
            )
        )
        snapshot = artwork_reader.read(
            observed, units, identity, owner=item, catalog=managed.artwork if managed else None
        )
        offset = registration(item, units)
        document = snapshot.documents[0]
        document = replace(
            document,
            entities=tuple(
                replace(entity, geometry=restore(entity.geometry, offset, units))
                for entity in document.entities
            ),
        )
        values.append(PadMaster(managed.name if managed else name, str(kind), document))
        frames.append((identity, offset))
        locators.extend(((identity, item.locator), *snapshot.locators))
        members.update(artwork_reader.descendants(item, observed))
        registrations.extend((identity, axis) for axis in ("SHAPE_X_OFF", "SHAPE_Y_OFF"))
    if (frame or identities is not None) and set(catalog) != names:
        raise PlainEDAError(
            "NATIVE_MASTER_SET_MISMATCH", "Master membership differs from its identity catalog."
        )
    order = {item.artwork.id: index for index, item in enumerate(catalogs)}
    values.sort(key=lambda item: (order.get(item.id, len(order)), item.name.casefold()))
    return Masters(
        tuple(values), tuple(locators), frozenset(members), tuple(registrations), tuple(frames)
    )
