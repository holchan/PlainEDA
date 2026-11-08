"""Sanitized physical-layer construction and independent stackup observation."""

from __future__ import annotations

import math
from decimal import Decimal

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.values import EntityId, Units, decimal_text, number
from plaineda.footprint.technology import DrawingLayer, PhysicalLayer, Technology, locator
from plaineda.native.allegro import metadata
from plaineda.native.allegro.identities import entity_identity
from plaineda.native.allegro.observation import Foreign, NativeObject, NativeValue, Observation
from plaineda.native.allegro.skill import string


def _unavailable(message: str, location: str = "technology") -> PlainEDAError:
    return PlainEDAError("NATIVE_TECHNOLOGY_UNAVAILABLE", message, location)


def _value(value: str | Decimal | int | bool | None) -> str:
    if value is None:
        return "nil"
    if isinstance(value, bool):
        return "t" if value else "nil"
    if isinstance(value, str):
        return string(value)
    return decimal_text(Decimal(value))


def _settings(layer: PhysicalLayer) -> tuple[tuple[str, str | Decimal | int | bool | None], ...]:
    return (
        ("thickness", layer.thickness),
        ("tolMinus", layer.tolerance_minus),
        ("tolPlus", layer.tolerance_plus),
        ("layerId", layer.label),
        ("mfg", layer.manufacturing_group),
        ("negativeArtwork", layer.negative),
        ("unusedPin", layer.suppress_unused_pins),
        ("unusedVia", layer.suppress_unused_vias),
        ("embedded", layer.embedded),
        ("embeddedAttach", layer.attachment),
        ("conductivity", decimal_text(layer.conductivity)),
        ("dielectricConst", decimal_text(layer.dielectric_constant)),
        ("lossTangent", decimal_text(layer.loss_tangent)),
        ("etchFactor", layer.etch_angle),
        ("shield", layer.shield),
        ("width", layer.typical_width),
        ("siIgnore", layer.ignore_in_analysis),
        ("diffCouplingType", layer.differential_coupling),
        ("diffSpacing", layer.differential_spacing),
    )


def plan(technology: Technology) -> list[str]:
    unsupported = tuple(
        layer.name
        for layer in technology.layers
        if layer.is_etch or layer.drc_photo_type != "positive" or layer.next_layer is not None
    )
    if unsupported:
        raise PlainEDAError(
            "NATIVE_DRAWING_LAYER_STATE_UNSUPPORTED",
            "Allegro exposes these drawing-layer fields as read-only. The current "
            "supported non-conductor builder has no construction route for their "
            "observed values.",
            ", ".join(unsupported),
        )
    lines: list[str] = []
    for layer in technology.layers:
        if layer.kind == "PAD_MASK":
            lines.append(
                f"(unless (axlPadUserMaskLayers 'create {string(layer.name.split('/')[1])}) "
                '(error "PAD_MASK_CREATION_FAILED"))'
            )
            continue
        lines.append(
            f"(unless (axlLayerCreateNonConductor {string(layer.name)}) "
            '(error "DRAWING_LAYER_CREATION_FAILED"))'
        )
    if not technology.stackup:
        if technology.locks:
            raise _unavailable("Stackup locks need an explicit physical stackup.")
        return lines
    for layer in technology.stackup:
        if (layer.suppress_unused_pins or layer.suppress_unused_vias) and (
            layer.kind not in {"CONDUCTOR", "PLANE"} or layer.name in {"TOP", "BOTTOM"}
        ):
            raise _unavailable(
                "Unused-pad suppression applies to internal conductive layers.", layer.id.value
            )
        if layer.shield and layer.kind != "PLANE":
            raise _unavailable("Shield state requires a PLANE layer.", layer.id.value)
        if layer.fill_material is not None or layer.cut_layer or layer.frequency_table is not None:
            raise _unavailable(
                "Fill material, cut layers and external frequency tables need their native routes.",
                layer.id.value,
            )
        if layer.name in {"TOP", "BOTTOM"} and layer.constraint is not None:
            raise _unavailable("External layer constraints need their property assignment route.")
    lines.extend(
        [
            "(foreach pedaLayer (reverse (axlXSectionGet nil 'all))",
            '  (unless (or (equal pedaLayer->layerFunction "SURFACE") '
            '(member pedaLayer->name (list "TOP" "BOTTOM")))',
            '    (unless (axlXSectionDelete pedaLayer) (error "STACKUP_DELETE_FAILED"))))',
        ]
    )
    stackup = technology.stackup
    top = next(index for index, layer in enumerate(stackup) if layer.name == "TOP")
    bottom = next(index for index, layer in enumerate(stackup) if layer.name == "BOTTOM")
    ordered = (
        *((layer, "'top") for layer in stackup[1:top]),
        *((layer, "'bottom") for layer in stackup[top + 1 : bottom]),
        *((layer, "'afterBottom") for layer in reversed(stackup[bottom + 1 : -1])),
    )
    for layer, position in ordered:
        fields = f"?name {_value(layer.name or None)} ?layerType {string(layer.kind)} "
        fields += f"?material {string(layer.material)} ?thickness {_value(layer.thickness)}"
        if layer.function is not None and layer.kind in {"MASK", "DIELECTRIC"}:
            fields += f" ?layerFunction {string(layer.function)}"
        lines.append(f"(setq pedaLayerDefinition (axlXSectionModify {fields}))")
        if layer.constraint is not None:
            lines.append(f"pedaLayerDefinition->constraint = {string(layer.constraint)}")
        lines.append(
            f"(unless (axlXSectionCreate nil {position} pedaLayerDefinition) "
            '(error "STACKUP_CREATE_FAILED"))'
        )
    for ordinal, layer in enumerate(stackup):
        lines.extend(
            [
                f"(setq pedaLayer (nth {ordinal} (axlXSectionGet nil 'all)))",
                '(unless pedaLayer (error "STACKUP_LAYER_MISSING"))',
                f"(unless (axlXSectionSet pedaLayer (axlXSectionModify "
                f'?material {string(layer.material)})) (error "STACKUP_MATERIAL_FAILED"))',
            ]
        )
        settings = " ".join(f"?{name} {_value(value)}" for name, value in _settings(layer))
        if layer.function is not None and layer.kind in {"MASK", "DIELECTRIC"}:
            settings += f" ?layerFunction {string(layer.function)}"
        lines.append(
            f"(unless (axlXSectionSet pedaLayer (axlXSectionModify {settings})) "
            '(error "STACKUP_SETTINGS_FAILED"))'
        )
        # This table is an in-memory construction map. Stackup objects are
        # reacquired by their natural name and ordered position after reopen.
        lines.append(f"(setarray pedaEntities {string(layer.id.value)} pedaLayer)")
    locks = "(list " + " ".join("'" + item.lower() for item in technology.locks) + ")"
    lines.append(
        f'(unless (axlXSectionSet \'locked {locks}) (error "STACKUP_LOCK_WRITE_FAILED"))'
        if technology.locks
        else "(axlXSectionSet 'locked nil)"
    )
    return lines


def _objects(observation: Observation) -> tuple[NativeObject, ...]:
    values = dict(observation.inventory).get("xsection_objects")
    if not isinstance(values, tuple) or not all(isinstance(value, Foreign) for value in values):
        raise PlainEDAError(
            "NATIVE_STACKUP_MISSING", "Ordered physical-layer observation is missing."
        )
    objects = tuple(
        observation.object(value.representation) for value in values if isinstance(value, Foreign)
    )
    if len({item.locator for item in objects}) != len(objects) or {
        item.locator for item in observation.objects if item.attributes.get("objType") == "xsection"
    } != {item.locator for item in objects}:
        raise PlainEDAError(
            "NATIVE_STACKUP_INVENTORY_INVALID",
            "Physical-layer inventory is incomplete or duplicated.",
        )
    return objects


def identity_owners(
    technology: Technology, observation: Observation
) -> tuple[tuple[EntityId, NativeObject], ...]:
    """Bind source layer references through verified natural/structural selectors."""
    if not technology.stackup:
        return ()
    objects = _objects(observation)
    if len(objects) != len(technology.stackup):
        raise PlainEDAError("NATIVE_STACKUP_MISMATCH", "Physical-layer count differs.")
    result: list[tuple[EntityId, NativeObject]] = []
    for expected, native in zip(technology.stackup, objects, strict=True):
        actual_name = _text(native.attributes.get("name")) or ""
        actual_kind = _text(native.attributes.get("layerType")) or "SURFACE"
        if (expected.name, expected.kind) != (actual_name, actual_kind):
            raise PlainEDAError(
                "NATIVE_STACKUP_MISMATCH",
                "A physical layer cannot be bound by its natural name and order.",
                expected.id.value,
            )
        result.append((expected.id, native))
    return tuple(result)


def _numeric(value: NativeValue, suffix: str = "") -> Decimal:
    if isinstance(value, str):
        first, _, unit = value.partition(" ")
        if unit != suffix:
            raise PlainEDAError("NATIVE_STACKUP_UNIT_INVALID", "Unexpected native electrical unit.")
        return number(first)
    if not isinstance(value, int | Decimal) or isinstance(value, bool):
        raise PlainEDAError("NATIVE_STACKUP_NUMBER_INVALID", "Invalid physical-layer number.")
    return number(value)


def _text(value: NativeValue) -> str | None:
    if value is not None and not isinstance(value, str):
        raise PlainEDAError("NATIVE_STACKUP_TEXT_INVALID", "Invalid physical-layer string.")
    return value


def _flag(value: NativeValue) -> bool:
    if value not in (True, None) or (value is not True and value is not None):
        raise PlainEDAError("NATIVE_STACKUP_FLAG_INVALID", "Invalid physical-layer Boolean.")
    return value is True


def _budget(scale: Decimal) -> Decimal:
    # Native thickness is the subtraction of floating-point Z boundaries. This
    # is a machine-roundoff allowance, independent of the design geometry grid.
    return Decimal.from_float(math.ulp(max(1.0, abs(float(scale))))) * 8


def _dimension(value: NativeValue, units: Units, scale: Decimal) -> Decimal:
    raw = _numeric(value)
    concise = raw.quantize(Decimal(1).scaleb(-units.accuracy - 6))
    return concise if abs(raw - concise) <= _budget(scale) else raw


def read(observation: Observation, units: Units, artifact: EntityId) -> Technology:
    objects = _objects(observation)
    scale = sum((_numeric(item.attributes.get("thickness")) for item in objects), Decimal(0))
    stackup: list[PhysicalLayer] = []
    known = {
        "objType",
        "readOnly",
        "constraint",
        "conductor",
        "layerType",
        "layerFunction",
        "layerId",
        "material",
        "maskLayer",
        "mfg",
        "name",
        "negativeArtwork",
        "polyCutLayer",
        "position",
        "number",
        "prop",
        "thickness",
        "tolMinus",
        "tolPlus",
        "unusedPin",
        "unusedVia",
        "embedded",
        "embeddedAttach",
        "diffCouplingType",
        "diffSpacing",
        "conductivity",
        "dielectricConst",
        "etchFactor",
        "freqDepFile",
        "lossTangent",
        "shield",
        "width",
        "siIgnore",
        "fillinMaterial",
    }
    for ordinal, item in enumerate(objects):
        fields = item.attributes
        if {name for name, _ in fields.entries} != known:
            raise _unavailable("Unclassified physical-layer fields.", item.locator)
        name = _text(fields.get("name")) or ""
        kind = _text(fields.get("layerType")) or "SURFACE"
        if _flag(fields.get("conductor")) != (kind in {"CONDUCTOR", "PLANE"}):
            raise _unavailable("The native conductor flag disagrees with the layer kind.")
        mask = _text(fields.get("maskLayer"))
        if mask != (name if kind == "MASK" else None):
            raise _unavailable("A mask mapping does not match its physical layer name.")
        identity = entity_identity(item) or locator("stackup", name, ordinal).value
        angle = fields.get("etchFactor")
        if angle is not None and type(angle) is not int:
            raise _unavailable("The etch angle is not an integer.")
        constraint = _text(fields.get("constraint"))
        if item.properties is not None:
            if not isinstance(item.properties, tuple):
                raise _unavailable("Invalid physical-layer properties.")
            for row in item.properties:
                if isinstance(row, tuple) and len(row) == 2 and row[0] == "CONS_SUB_TYPE_ID":
                    constraint = _text(row[1])
        stackup.append(
            PhysicalLayer(
                EntityId(identity),
                ordinal,
                kind,
                name,
                _text(fields.get("material")) or "",
                _dimension(fields.get("thickness"), units, scale),
                _dimension(fields.get("tolMinus"), units, scale),
                _dimension(fields.get("tolPlus"), units, scale),
                _text(fields.get("layerFunction")),
                _text(fields.get("layerId")),
                _text(fields.get("mfg")),
                constraint,
                _flag(fields.get("negativeArtwork")),
                _flag(fields.get("unusedPin")),
                _flag(fields.get("unusedVia")),
                _text(fields.get("embedded")),
                _text(fields.get("embeddedAttach")),
                _numeric(fields.get("conductivity"), "mho/cm"),
                _numeric(fields.get("dielectricConst")),
                _numeric(fields.get("lossTangent")),
                angle,
                _text(fields.get("freqDepFile")),
                _flag(fields.get("shield")),
                _dimension(fields.get("width"), units, scale)
                if fields.get("width") is not None
                else None,
                _flag(fields.get("siIgnore")),
                _text(fields.get("diffCouplingType")),
                _dimension(fields.get("diffSpacing"), units, scale)
                if fields.get("diffSpacing") is not None
                else None,
                _text(fields.get("fillinMaterial")),
                _flag(fields.get("polyCutLayer")),
            )
        )
    locks = dict(observation.inventory).get("xsection_locks")
    if locks is not None and (
        not isinstance(locks, tuple) or any(value not in {"layer", "value"} for value in locks)
    ):
        raise _unavailable("Unclassified physical-layer lock state.")
    frame = metadata.read(observation)
    existing = dict(frame.catalog.drawing_layers) if frame is not None else {}
    parameters = dict(observation.parameters)
    drawings: list[DrawingLayer] = []
    layer_inventory = dict(observation.inventory).get("layers")
    if not isinstance(layer_inventory, tuple):
        raise _unavailable("The drawing-layer inventory is incomplete.")
    physical_names = {layer.name for layer in stackup if layer.name}
    user_masks = dict(observation.inventory).get("user_masks", ())
    if user_masks is None:
        user_masks = ()
    if not isinstance(user_masks, tuple) or any(not isinstance(name, str) for name in user_masks):
        raise _unavailable("Malformed pad mask inventory.")
    embedded_names = {
        layer.name for layer in stackup if layer.embedded not in {None, "NOT_EMBEDDED"}
    }
    # Creating a physical conductive layer also creates these class/subclass
    # views. Their existence is derived from the stackup, not a second owner.
    associated = {
        "ETCH",
        "PIN",
        "VIA CLASS",
        "DRC ERROR CLASS",
        "ROUTE KEEPOUT",
        "VIA KEEPOUT",
        "ANTI ETCH",
        "BOUNDARY",
        "CONSTRAINT REGION",
        "PLAN",
        "CAVITY",
    }
    for row in layer_inventory:
        if not isinstance(row, tuple) or len(row) != 3 or not isinstance(row[0], str):
            raise _unavailable("Malformed drawing-layer inventory.")
        class_name = row[0]
        subclasses, custom = row[1], row[2]
        if class_name == "PIN":
            if not isinstance(subclasses, tuple) or any(
                name not in subclasses for name in user_masks
            ):
                raise _unavailable("A registered pad mask has no PIN layer.")
            for name in user_masks:
                assert isinstance(name, str)
                full_name = "PIN/" + name
                identity = existing.get(full_name) or locator("layers", full_name)
                drawings.append(DrawingLayer(identity, len(drawings), full_name, "PAD_MASK"))
        if custom is None:
            continue
        if not isinstance(custom, tuple) or not isinstance(subclasses, tuple):
            raise _unavailable("Malformed drawing-layer names.")
        for name in custom:
            if not isinstance(name, str) or name not in subclasses:
                raise _unavailable("A custom drawing layer is absent from its class.")
            if class_name == "PIN" and name in user_masks:
                continue
            if class_name in associated and name in physical_names:
                continue
            if class_name == "RIGID FLEX" and name in physical_names:
                continue
            if class_name in {
                "REF DES",
                "DEVICE TYPE",
                "COMPONENT VALUE",
                "USER PART NUMBER",
                "TOLERANCE",
            } and any(
                name in {"ASSEMBLY_" + layer, "DISPLAY_" + layer} for layer in embedded_names
            ):
                continue
            if class_name == "EMBEDDED GEOMETRY" and any(
                name == prefix + "_" + layer
                for layer in embedded_names
                for prefix in (
                    "ASSEMBLY",
                    "DISPLAY",
                    "DFA_BOUND",
                    "PLACE_BOUND",
                    "SOLDERMASK",
                    "PASTEMASK",
                )
            ):
                continue
            if (
                class_name == "BOARD GEOMETRY"
                and name == "NCROUTE_PATH"
                and class_name + "/" + name not in existing
            ):
                continue
            if class_name == "ETCH":
                raise _unavailable("An ETCH layer is absent from the physical stackup.")
            full_name = class_name + "/" + name
            identity = existing.get(full_name) or locator("layers", full_name)
            fields = parameters.get(
                "paramLayerGroup:" + class_name + "/paramLayer:" + name
            )
            if fields is None:
                if any(key.startswith("paramLayerGroup:") for key in parameters):
                    raise _unavailable(
                        "A custom drawing layer has no native parameter record.", full_name
                    )
                is_etch, photo_type, next_layer = None, "positive", None
            else:
                is_etch = fields.get("isEtch")
                photo_type = fields.get("drcPhotoType")
                next_layer = fields.get("nextLayer")
            if is_etch not in (True, None):
                raise _unavailable("A custom drawing layer has an invalid etch flag.", full_name)
            if not isinstance(photo_type, str) or photo_type not in {"positive", "negative"}:
                raise _unavailable(
                    "A custom drawing layer has an unknown photoplot type.", full_name
                )
            if next_layer is not None and not isinstance(next_layer, str):
                raise _unavailable(
                    "A custom drawing layer has an invalid next-layer relation.", full_name
                )
            drawings.append(
                DrawingLayer(
                    identity,
                    len(drawings),
                    full_name,
                    "PAD_MASK" if class_name == "PIN" and name in user_masks else "NON_CONDUCTOR",
                    is_etch is True,
                    photo_type,
                    next_layer,
                )
            )
    return Technology(
        tuple(drawings), tuple(stackup), tuple(sorted(str(item).upper() for item in locks or ()))
    )


def document(technology: Technology) -> Table:
    return technology.document()


def verify(technology: Technology, units: Units, observation: Observation) -> None:
    inventory = dict(observation.inventory).get("layers")
    if technology.layers:
        if not isinstance(inventory, tuple):
            raise PlainEDAError(
                "NATIVE_LAYER_INVENTORY_MISSING", "Drawing-layer inventory is missing."
            )
        names: set[str] = set()
        for entry in inventory:
            if isinstance(entry, tuple) and len(entry) == 3 and isinstance(entry[1], tuple):
                names.update(f"{entry[0]}/{value}" for value in entry[1])
        if any(layer.name not in names for layer in technology.layers):
            raise PlainEDAError("NATIVE_DRAWING_LAYER_MISMATCH", "A drawing layer was lost.")
    if not technology.stackup and not technology.layers:
        return
    actual = read(observation, units, EntityId("footprint:comparison"))
    expected_custom: dict[str, tuple[str, ...]] = {}
    actual_custom: dict[str, tuple[str, ...]] = {}
    for layers, destination in (
        (technology.layers, expected_custom),
        (actual.layers, actual_custom),
    ):
        by_class: dict[str, list[str]] = {}
        for layer in layers:
            if layer.kind == "NON_CONDUCTOR":
                class_name, _, subclass = layer.name.partition("/")
                by_class.setdefault(class_name.casefold(), []).append(subclass.casefold())
        destination.update({name: tuple(values) for name, values in by_class.items()})
    expected_layer_state = {
        layer.name.casefold(): (
            layer.kind,
            layer.is_etch,
            layer.drc_photo_type,
            layer.next_layer,
        )
        for layer in technology.layers
    }
    actual_layer_state = {
        layer.name.casefold(): (
            layer.kind,
            layer.is_etch,
            layer.drc_photo_type,
            layer.next_layer,
        )
        for layer in actual.layers
    }
    expected_masks = {
        layer.name.casefold() for layer in technology.layers if layer.kind == "PAD_MASK"
    }
    actual_masks = {layer.name.casefold() for layer in actual.layers if layer.kind == "PAD_MASK"}
    if (
        expected_custom != actual_custom
        or expected_layer_state != actual_layer_state
        or expected_masks != actual_masks
    ):
        raise PlainEDAError(
            "NATIVE_DRAWING_LAYER_MISMATCH",
            "Drawing-layer membership, per-class order or authored parameters differ.",
        )
    if not technology.stackup:
        return
    if len(actual.stackup) != len(technology.stackup) or set(actual.locks) != set(technology.locks):
        raise PlainEDAError("NATIVE_STACKUP_MISMATCH", "Physical-layer membership or locks differ.")
    scale = sum((layer.thickness for layer in actual.stackup), Decimal(0))
    for expected, persisted in zip(technology.stackup, actual.stackup, strict=True):
        pairs = (
            (expected.kind, persisted.kind),
            (expected.name, persisted.name),
            # The Allegro xsection API canonicalizes material-library names
            # to uppercase after save/reopen (for example, "Copper" becomes
            # "COPPER"). Keep the authored spelling in source while comparing
            # the native material identity without case.
            (expected.material.casefold(), persisted.material.casefold()),
            (expected.function or expected.kind, persisted.function),
            (expected.manufacturing_group, persisted.manufacturing_group),
            (expected.constraint, persisted.constraint),
            (expected.negative, persisted.negative),
            (expected.suppress_unused_pins, persisted.suppress_unused_pins),
            (expected.suppress_unused_vias, persisted.suppress_unused_vias),
            (expected.embedded, persisted.embedded),
            (expected.attachment, persisted.attachment),
            (expected.conductivity, persisted.conductivity),
            (expected.dielectric_constant, persisted.dielectric_constant),
            (expected.loss_tangent, persisted.loss_tangent),
            (expected.etch_angle, persisted.etch_angle),
            (expected.shield, persisted.shield),
            (expected.ignore_in_analysis, persisted.ignore_in_analysis),
            (expected.differential_coupling, persisted.differential_coupling),
            (expected.fill_material, persisted.fill_material),
            (expected.cut_layer, persisted.cut_layer),
        )
        if expected.label is not None:
            pairs += ((expected.label, persisted.label),)
        if any(first != second for first, second in pairs):
            raise PlainEDAError(
                "NATIVE_STACKUP_MISMATCH", "Physical-layer settings differ.", expected.id.value
            )
        dimensions = (
            (expected.thickness, persisted.thickness),
            (expected.tolerance_minus, persisted.tolerance_minus),
            (expected.tolerance_plus, persisted.tolerance_plus),
            (expected.typical_width, persisted.typical_width),
            (expected.differential_spacing, persisted.differential_spacing),
        )
        for first, second in dimensions:
            if first is not None and (second is None or abs(first - second) > _budget(scale)):
                raise PlainEDAError(
                    "NATIVE_STACKUP_MISMATCH",
                    "Physical-layer dimensions differ.",
                    expected.id.value,
                )
