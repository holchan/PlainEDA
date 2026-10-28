"""Decode and set the complete characterized fillet record without native clamping."""

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, table
from plaineda.core.values import Units, number
from plaineda.footprint.fillets import Fillets
from plaineda.native.allegro.contacts import coordinate, numeric
from plaineda.native.allegro.observation import Observation

FIELDS = (
    ("dynamic", "bool", "dynamic"),
    ("allow_drcs", "bool", "allowDRC"),
    ("curved", "bool", "curved"),
    ("unused_nets", "bool", "unusedNets"),
    ("bond_fingers", "bool", "finger"),
    ("undrilled_pads", "bool", "padsWithoutDrills"),
    *(
        (f"{owner}.{path}", kind, prefix + native)
        for owner, prefix in (("pins", "pin"), ("vias", "via"), ("junctions", "t"))
        for path, kind, native in (
            ("desired_angle", "int", "DesiredAngle"),
            ("maximum_angle", "int", "MaxAngle"),
            ("maximum_offset", "length", "MaxOffset"),
            ("minimum_line_width", "length", "MinLineWidth"),
            ("maximum_line_width", "length", "MaxLineWidth"),
        )
    ),
    ("pins.enabled", "bool", "pin"),
    ("vias.enabled", "bool", "via"),
    ("junctions.enabled", "bool", "ts"),
    *(
        (f"{owner}.{path}", "length", prefix + native)
        for owner, prefix in (("pins", "pin"), ("vias", "via"))
        for path, native in (
            ("minimum_arc_offset", "MinArcOffset"),
            ("maximum_arc_offset", "MaxArcOffset"),
        )
    ),
    *(
        (f"pads.{name}.{path}", kind, native)
        for name, code in (
            ("round", "Round"),
            ("square", "Square"),
            ("rectangular", "Rect"),
            ("oblong", "Oblong"),
            ("octagonal", "Octagon"),
        )
        for path, kind, native in (
            ("enabled", "bool", code.lower()),
            ("minimum_size", "length", "size" + code),
        )
    ),
    ("pads.custom_shape", "bool", "padShape"),
    ("taper.enabled", "bool", "taper"),
    ("taper.angle", "int", "taperAngle"),
    ("taper.maximum_offset", "length", "taperMaxOffset"),
)


def _leaf(source: Table, path: str) -> Value | None:
    owner, separator, child = path.partition(".")
    value = source.get(owner)
    return (
        _leaf(table(value), child)
        if separator and value is not None
        else (None if separator else value)
    )


def _put(source: Table, path: str, value: Value) -> Table:
    owner, separator, child = path.partition(".")
    return source.with_field(
        owner, _put(table(source.get(owner, Table())), child, value) if separator else value
    )


def read(observed: Observation, units: Units) -> Fillets:
    native = dict(observed.parameters).get("fillet")
    if (
        native is None
        or {key for key, _ in native.entries} != {"objType", *(name for _, _, name in FIELDS)}
        or native.get("objType") != "fillet"
    ):
        raise PlainEDAError(
            "NATIVE_PARAMETER_UNCLASSIFIED", "Missing or unclassified fillet fields.", "fillets"
        )
    source = Table()
    for path, kind, name in FIELDS:
        value = native.get(name)
        if kind == "bool":
            if value is not True and value is not None:
                raise PlainEDAError(
                    "NATIVE_PARAMETER_UNAVAILABLE", "Invalid fillet Boolean.", "fillets." + path
                )
            decoded = value is True
        elif kind == "int":
            if type(value) is not int:
                raise PlainEDAError(
                    "NATIVE_PARAMETER_UNAVAILABLE", "Invalid fillet angle.", "fillets." + path
                )
            decoded = value
        else:
            decoded = numeric(value, units)
        source = _put(source, path, decoded)
    from plaineda.footprint.parameters import Settings

    result = Settings.read(Settings(fillets=Fillets.read(source)).document()).fillets
    assert result is not None
    return result


def plan(value: Fillets | None, units: Units) -> list[str]:
    if value is None:
        return []
    from plaineda.footprint.parameters import Settings

    Settings.read(Settings(fillets=value).document())
    source = value.document()
    updates: list[str] = []
    encoded_fields: dict[str, str] = {}
    for path, kind, native in FIELDS:
        item = _leaf(source, path)
        if item is None:
            continue
        encoded = (
            "t"
            if item is True
            else "nil"
            if item is False
            else (str(int(number(item))) if kind == "int" else coordinate(number(item), units))
        )
        if kind == "length" and "." not in encoded:
            encoded += ".0"
        encoded_fields[native] = encoded
        updates.extend(
            [
                f"(unless (equal pedaParameter->{native} {encoded})",
                f" pedaParameter->{native} = {encoded}",
                " (setq pedaParameterDirty t))",
            ]
        )
    if not updates:
        return []
    guards: list[str] = []
    for owner, prefix in (("pins", "pin"), ("vias", "via"), ("junctions", "t")):
        for low, high in (
            ("MinLineWidth", "MaxLineWidth"),
            *((("MinArcOffset", "MaxArcOffset"),) if owner != "junctions" else ()),
        ):
            lower = encoded_fields.get(prefix + low, "pedaParameter->" + prefix + low)
            upper = encoded_fields.get(prefix + high, "pedaParameter->" + prefix + high)
            guards.extend(
                [
                    f"(when ({lower} > {upper})",
                    f' (pedaFail "INVALID_FILLET_RANGE" "fillets.{owner}"',
                    ' "Inherited fillet minimum exceeds maximum."))',
                ]
            )
    return [
        '(setq pedaParameter (axlGetParam "fillet"))',
        '(unless pedaParameter (pedaFail "NATIVE_CAPABILITY_UNAVAILABLE" "fillets"',
        ' "This Allegro product does not provide fillet parameters."))',
        "(setq pedaParameterDirty nil)",
        *guards,
        *updates,
        "(when pedaParameterDirty (unless (axlSetParam pedaParameter)",
        ' (error "FILLET_PARAMETER_WRITE_FAILED")))',
    ]


def verify(value: Fillets | None, observed: Observation, units: Units) -> None:
    if value is None:
        return
    expected, actual = value.document(), read(observed, units).document()
    for path, _, _ in FIELDS:
        requested = _leaf(expected, path)
        if requested is not None and requested != _leaf(actual, path):
            raise PlainEDAError(
                "NATIVE_PARAMETER_MISMATCH", "Persisted fillet control differs.", "fillets." + path
            )
