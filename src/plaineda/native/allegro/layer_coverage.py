"""Account for layer views without treating their native transport numbers as identities."""

from plaineda.core.values import Units
from plaineda.footprint.technology import DrawingLayer, PhysicalLayer, Technology
from plaineda.native.allegro import layer_state
from plaineda.native.allegro.observation import Fields, NativeValue, Observation

STYLE = frozenset({"color", "pattern", "visible"})
IDENTITY = frozenset({"name", "parentName", "objType"})
GROUP = STYLE | {"name", "objType", "groupMembers", "nChildren"}
PHYSICAL_VIEWS = frozenset(
    {
        "ETCH",
        "DRC ERROR CLASS",
        "PIN",
        "ROUTE KEEPOUT",
        "VIA CLASS",
        "VIA KEEPOUT",
        "ANTI ETCH",
        "BOUNDARY",
        "CONSTRAINT REGION",
        "PLAN",
        "CAVITY",
    }
)


def _body(fields: Fields, *, etch: bool) -> tuple[tuple[str, NativeValue], ...]:
    # paramLayer.number is documented as meaningful only for ETCH. On other
    # classes native built-ins use fixed indices (up to 253), while custom
    # members use allocated positions; neither is a display priority or ID.
    skipped = STYLE | IDENTITY
    if not etch:
        skipped |= {"number"}
    return tuple((name, value) for name, value in fields.entries if name not in skipped)


def _custom_body(*, user_defined: bool | None = True) -> tuple[tuple[str, NativeValue], ...]:
    return (
        ("drcPhotoType", "positive"),
        ("fillinMaterial", None),
        ("isEtch", None),
        ("material", None),
        ("nextLayer", None),
        ("thickness", None),
        ("type", None),
        ("userDefined", user_defined),
    )


def _drawing_body(layer: DrawingLayer) -> tuple[tuple[str, NativeValue], ...]:
    values = dict(_custom_body())
    values.update(
        drcPhotoType=layer.drc_photo_type,
        isEtch=True if layer.is_etch else None,
        nextLayer=layer.next_layer,
    )
    return tuple(sorted(values.items()))


def _physical(fields: Fields, group: str, layers: tuple[PhysicalLayer, ...], units: Units) -> bool:
    if group not in PHYSICAL_VIEWS:
        return False
    for index, layer in enumerate(layers):
        if layer.name != fields.get("name"):
            continue
        values: dict[str, NativeValue] = dict(_custom_body())
        values.update(
            isEtch=True,
            drcPhotoType="negative" if layer.negative else "positive",
            nextLayer=layers[index + 1].name if index + 1 < len(layers) else None,
        )
        if group == "ETCH":
            values.update(
                fillinMaterial=layer.fill_material or "",
                material=layer.material,
                type=layer.kind,
                # This parameter view is a fixed six-place display string;
                # the physical XSection owner retains full numeric precision.
                # paramLayer renders thickness in mil even when the drawing
                # and full XSection observation use millimeters/inches/um.
                thickness=f"{units.convert(layer.thickness, Units('mil', 6)):.6f} mil",
                number=index,
            )
        return fields.get("number") == index and _body(fields, etch=group == "ETCH") == tuple(
            sorted(values.items())
        )
    return False


def classified(
    observed: Observation, baseline: Observation, technology: Technology, units: Units
) -> frozenset[str]:
    """Return only fully accounted parameter records; unknown bodies remain unclassified.

    Live appearance is owned by Parameters. Existing layer bodies must still
    equal a fresh profile. Newly created drawing layers must match the public
    nonconductor profile and have an explicit Technology owner. Physical views
    must agree with the ordered, independently decoded XSection owner.
    """
    rows = {group.name: group.members for group in layer_state.inventory(observed)}
    records = dict(layer_state.records(observed))
    reference = dict(layer_state.records(baseline))
    owned = {layer.name: layer for layer in technology.layers}
    masks: set[str] = {
        layer.name.removeprefix("PIN/")
        for layer in technology.layers
        if layer.kind == "PAD_MASK" and layer.name.startswith("PIN/")
    }
    registered = dict(observed.inventory).get("user_masks")
    if not isinstance(registered, tuple) or any(not isinstance(name, str) for name in registered):
        masks = set()
    else:
        names = {name for name in registered if isinstance(name, str)}
        masks = masks & names if len(names) == len(registered) else set()
    physical = tuple(layer for layer in technology.stackup if layer.kind in {"CONDUCTOR", "PLANE"})
    authored_order: dict[str, tuple[str, ...]] = {}
    authored_names: dict[str, frozenset[str]] = {}
    for layer in technology.layers:
        if layer.kind != "NON_CONDUCTOR":
            continue
        class_name, _, subclass = layer.name.partition("/")
        key = class_name.casefold()
        authored_order[key] = (*authored_order.get(key, ()), subclass.casefold())
        authored_names[key] = frozenset(
            (*authored_names.get(key, frozenset()), subclass.casefold())
        )
    covered: set[str] = set()
    for name, fields in records.items():
        group, _, _ = name.partition("/")
        layer_state.style(fields)
        number = fields.get("number")
        if type(number) is not int or not 0 <= number <= 255:
            continue
        expected = reference.get(name)
        body = _body(fields, etch=group == "ETCH")
        matched = (
            (
                _physical(fields, group, physical, units)
                if fields.get("isEtch") is True and group in PHYSICAL_VIEWS
                else False
            )
            or (
                group != "ETCH"
                and name in owned
                and body == _drawing_body(owned[name])
            )
            or (
                expected is not None
                and body == _body(expected, etch=group == "ETCH")
            )
            or (
                group in {"PIN", "VIA CLASS"}
                and name.partition("/")[2] in masks
                and body == _custom_body(user_defined=None)
            )
        )
        if matched:
            covered.add("paramLayerGroup:" + name.replace("/", "/paramLayer:", 1))
    parameters = dict(observed.parameters)
    baseline_parameters = dict(baseline.parameters)
    for group, members in rows.items():
        key = "paramLayerGroup:" + group
        fields = parameters.get(key)
        if fields is None or frozenset(name for name, _ in fields.entries) != GROUP:
            continue
        custom_order = authored_order.get(group.casefold(), ())
        custom_names = authored_names.get(group.casefold(), frozenset())
        observed_custom_order = tuple(
            member.casefold() for member in members if member.casefold() in custom_names
        )
        if observed_custom_order != custom_order:
            continue
        if (
            fields.get("objType") != "paramLayerGroup"
            or fields.get("name") != group
            or fields.get("nChildren") != len(members)
            or fields.get("groupMembers") != (members or None)
            or any(key + "/paramLayer:" + member not in covered for member in members)
        ):
            continue
        if not members:
            if fields == baseline_parameters.get(key):
                covered.add(key)
            continue
        if group in PHYSICAL_VIEWS:
            ordered = tuple(layer.name for layer in physical)
            if tuple(member for member in members if member in ordered) != ordered:
                continue
        if all(
            fields.get(name)
            == (
                next(iter(values))
                if len(values := {records[group + "/" + member].get(name) for member in members})
                == 1
                else -1
            )
            for name in STYLE
        ):
            covered.add(key)
    return frozenset(covered)
