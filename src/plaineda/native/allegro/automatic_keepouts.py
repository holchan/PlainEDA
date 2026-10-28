"""Verify derived route keepouts against live pin-pad boundaries and ownership."""

from dataclasses import dataclass

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.geometry_comparator import Normalization
from plaineda.native.allegro.geometry_comparator import verify as verify_geometry
from plaineda.native.allegro.geometry_reader import read as geometry
from plaineda.native.allegro.observation import Foreign, NativeObject, Observation
from plaineda.native.allegro.pad_outline import read as pad_geometry


@dataclass(frozen=True)
class Verified:
    members: frozenset[str] = frozenset()
    property_owners: frozenset[str] = frozenset()
    normalizations: tuple[Normalization, ...] = ()


def verify(observed: Observation, units: Units) -> Verified:
    """Classify no generated shape until its complete boundary and owner agree."""
    shapes = tuple(
        item
        for item in observed.objects
        if dict(item.attributes.entries).get("autoObject") is not None
        or dict(item.attributes.entries).get("autoKeepoutType") is not None
    )
    inventory = dict(observed.inventory)
    rows = inventory.get("pin_keepouts")
    if rows is None and "pin_keepouts" in inventory:
        rows = ()
    has_recipe = any(
        dict(item.attributes.entries).get("type") == "KEEPOUT"
        and dict(item.attributes.entries).get("figureName") not in {None, "NULL"}
        for item in observed.objects
    )
    if not shapes and not rows and not has_recipe:
        return Verified()

    def refuse(message: str, location: str = "") -> None:
        raise PlainEDAError("NATIVE_AUTOMATIC_KEEPOUT_MISMATCH", message, location)

    root = dict(observed.object(observed.root).attributes.entries)
    physical = [
        *related(root.get("pins"), observed),
        *(
            pin
            for symbol in related(root.get("symbols"), observed)
            for pin in related(dict(symbol.attributes.entries).get("pins"), observed)
        ),
    ]
    pins = {pin.locator for pin in physical}
    if not isinstance(rows, tuple):
        refuse("The pin keepout boundary inventory is missing.")
    assert isinstance(rows, tuple)
    expected: dict[tuple[str, str], NativeObject] = {}
    for row in rows:
        if (
            not isinstance(row, tuple)
            or len(row) != 3
            or not isinstance(row[0], Foreign)
            or not isinstance(row[1], str)
            or not isinstance(row[2], Foreign)
            or row[0].representation not in pins
        ):
            refuse("Invalid pin keepout inventory.")
        assert isinstance(row, tuple)
        owner, layer, pad = row
        assert isinstance(owner, Foreign) and isinstance(layer, str) and isinstance(pad, Foreign)
        key = (owner.representation, "ROUTE KEEPOUT/" + layer)
        if key in expected:
            refuse("Duplicate pin keepout inventory.")
        expected[key] = observed.object(pad.representation)
    queries = inventory.get("pad_queries")
    if not isinstance(queries, tuple):
        refuse("Padstack keepout queries are missing.")
    assert isinstance(queries, tuple)
    required: set[tuple[str, str]] = set()
    for pin in physical:
        definition = dict(pin.attributes.entries).get("definition")
        matching = [
            row
            for row in queries
            if isinstance(row, tuple) and len(row) == 2 and row[0] == definition
        ]
        if not isinstance(definition, Foreign) or len(matching) != 1:
            refuse("The generating pin's padstack query is missing.", pin.locator)
        slots = matching[0][1]
        if not isinstance(slots, tuple):
            refuse("Invalid padstack keepout query.", pin.locator)
        assert isinstance(slots, tuple)
        for query in slots:
            if not isinstance(query, tuple) or len(query) != 3:
                refuse("Invalid padstack keepout query.", pin.locator)
            assert isinstance(query, tuple)
            layer, category, pad = query
            if isinstance(layer, str) and layer.startswith("ETCH/") and category == "KEEPOUT":
                if pad is not None and not isinstance(pad, Foreign):
                    refuse("Invalid padstack keepout pad.", pin.locator)
                if isinstance(pad, Foreign):
                    fields = dict(observed.object(pad.representation).attributes.entries)
                    if fields.get("figureName") not in {None, "NULL"}:
                        required.add((pin.locator, "ROUTE KEEPOUT/" + layer.split("/", 1)[1]))
    if set(expected) != required:
        refuse("Pin keepout queries differ from their padstack recipes.")
    actual: dict[tuple[str, str], NativeObject] = {}
    members: set[str] = set()
    groups: dict[str, set[str]] = {}
    normalizations: list[Normalization] = []
    for item in shapes:
        fields = dict(item.attributes.entries)
        owner = fields.get("autoObject")
        layer = fields.get("layer")
        if (
            set(fields)
            != {
                "autoKeepoutType",
                "autoObject",
                "bBox",
                "branch",
                "cavity",
                "connect",
                "dynamicGroup",
                "fill",
                "fillOOD",
                "fillPatterns",
                "fillet",
                "isHole",
                "isRect",
                "layer",
                "nSegs",
                "net",
                "objType",
                "parent",
                "parentGroups",
                "priority",
                "prop",
                "readOnly",
                "region",
                "segments",
                "shapeAuto",
                "symbolEtch",
                "taper",
                "voids",
            }
            or fields.get("objType") != "shape"
            or fields.get("autoKeepoutType") != "same_layer_rko"
            or not isinstance(owner, Foreign)
            or owner.representation not in pins
            or not isinstance(layer, str)
            or fields.get("readOnly") is not True
            or fields.get("fill") is not True
            or fields.get("isRect") is not None
        ):
            refuse("Unsupported automatic keepout kind or owner.", item.locator)
        assert isinstance(owner, Foreign) and isinstance(layer, str)
        key = (owner.representation, layer)
        if key in actual or key not in expected:
            refuse("Automatic keepout membership differs.", item.locator)
        actual[key] = item
        for name in (
            "branch",
            "cavity",
            "connect",
            "dynamicGroup",
            "fillOOD",
            "fillPatterns",
            "fillet",
            "isHole",
            "net",
            "parent",
            "priority",
            "region",
            "shapeAuto",
            "symbolEtch",
            "taper",
            "voids",
        ):
            if name not in fields or fields[name] is not None:
                refuse("Unclassified automatic keepout state.", name)
        if item.properties != (("FIXED_PRIVATE", True),):
            refuse("Automatic keepout properties differ.", item.locator)
        paths = inventory.get("pad-outline:" + expected[key].locator)
        if not isinstance(paths, tuple) or len(paths) != 1:
            refuse("A complete pin keepout boundary is required.", item.locator)
        assert isinstance(paths, tuple)
        normalization = verify_geometry(
            pad_geometry(paths[0], units), geometry(item, observed, units), units, item.locator
        )
        if normalization is not None:
            normalizations.append(normalization)
        segments = related(fields.get("segments"), observed)
        if fields.get("nSegs") != len(segments) or not segments:
            refuse("Automatic keepout segment membership differs.", item.locator)
        for segment in segments:
            data = dict(segment.attributes.entries)
            if (
                data.get("layer") != layer
                or data.get("width") != 0
                or segment.properties is not None
                or data.get("parent") != Foreign(item.locator)
            ):
                refuse("Automatic keepout boundary state differs.", segment.locator)
            members.add(segment.locator)
        parents = related(fields.get("parentGroups"), observed)
        if len(parents) != 1:
            refuse("Automatic keepout group ownership differs.", item.locator)
        groups.setdefault(parents[0].locator, set()).add(item.locator)
        members.add(item.locator)
    if set(actual) != set(expected):
        refuse("A pin keepout shape is missing.")
    for locator, owned in groups.items():
        group = observed.object(locator)
        fields = dict(group.attributes.entries)
        if (
            set(fields)
            != {"groupMembers", "name", "objType", "parentGroups", "prop", "readOnly", "type"}
            or fields.get("objType") != "group"
            or fields.get("type") != "ADJACENT_RKO"
            or fields.get("name") != "UNNAMED"
            or fields.get("readOnly") is not True
            or fields.get("parentGroups") is not None
            or fields.get("prop") is not None
            or group.properties is not None
            or {member.locator for member in related(fields.get("groupMembers"), observed)} != owned
            or len(related(fields.get("groupMembers"), observed)) != len(owned)
        ):
            refuse("Automatic keepout group state differs.", locator)
        owners = {dict(observed.object(shape).attributes.entries)["autoObject"] for shape in owned}
        if len(owners) != 1:
            refuse("An automatic keepout group mixes pin owners.", locator)
        members.add(locator)
    return Verified(
        frozenset(members), frozenset(item.locator for item in shapes), tuple(normalizations)
    )
