"""Live Board technology values compared against a freshly observed native bootstrap."""

from dataclasses import replace
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from math import isqrt

from plaineda.board import model as m
from plaineda.board.comparison import technology_state
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId, Units, decimal_text, number
from plaineda.footprint import materials as fp_materials
from plaineda.native.allegro import materials as allegro_materials
from plaineda.native.allegro import technology as physical
from plaineda.native.allegro.board import stackups
from plaineda.native.allegro.contacts import numeric
from plaineda.native.allegro.observation import Fields, NativeValue, Observation
from plaineda.native.allegro.skill import literal, string
from plaineda.native.allegro.source_reader import read_units

NATIVE_FIELDS = {
    "material": "material",
    "thickness": "thickness",
    "width": "width",
    "conductivity": "conductivity",
    "si_ignore": "siIgnore",
    "embedded": "embedded",
    "etch_factor": "etchFactor",
    "coupling": "diffCouplingType",
    "spacing": "diffSpacing",
    "frequency": "freqDepFile",
    "shield": "shield",
}
FUNCTIONS = (
    "axlXSectionGet",
    "axlXSectionSet",
    "axlXSectionModify",
    "axlGetParam",
    "axlSetParam",
    "axlMaterialGet",
)

_CONNECTION_STATIC = {
    m.Connection.DIRECT: "Full contact",
    m.Connection.THERMAL: "Orthogonal",
    m.Connection.NONE: "None",
}
_CONNECTION_DYNAMIC = {
    m.Connection.DIRECT: "Full contact",
    m.Connection.THERMAL: "Orthogonal",
    m.Connection.NONE: "None",
}
_FILL_DYNAMIC = {m.Fill.SOLID: "Solid", m.Fill.HATCHED: "XHatch"}
_FILL_STATIC = {m.Fill.SOLID: "Off", m.Fill.HATCHED: "Medium"}


def invalid(message: str) -> PlainEDAError:
    return PlainEDAError("BOARD_NATIVE_TECHNOLOGY_UNCLASSIFIED", message, "technology")


def values(layer: m.Layer) -> tuple[tuple[str, str | Decimal | bool], ...]:
    rows: tuple[tuple[str, str | Decimal | bool | None], ...] = (
        ("material", layer.material or None),
        ("thickness", layer.thickness),
        ("width", layer.width),
        ("conductivity", layer.conductivity),
        ("si_ignore", layer.si_ignore),
        ("embedded", layer.embedded),
        ("etch_factor", layer.etch_factor),
        ("coupling", layer.coupling),
        ("spacing", layer.spacing),
        ("frequency", layer.frequency),
        ("shield", layer.shield),
    )
    return tuple((name, value) for name, value in rows if value is not None)


def _native_value(name: str, value: str | Decimal | bool) -> str:
    if name == "material":
        if not isinstance(value, str):
            raise invalid("Layer material must be a string.")
        return string(value)
    if name == "conductivity":
        if not isinstance(value, Decimal):
            raise invalid("Layer conductivity must be an exact decimal value.")
        return literal(f"{decimal_text(value)} mho/cm")
    if name == "embedded":
        if value not in (None, False, True, "NOT_EMBEDDED", "BODY_UP", "BODY_DOWN"):
            raise invalid(f"Unknown embedded enum: {value}")
        if value == "BODY_DOWN":
            return string("BODY_DOWN")
        if value in (True, "BODY_UP"):
            return string("BODY_UP")
        return string("NOT_EMBEDDED")
    if name == "coupling":
        if not isinstance(value, Decimal):
            raise invalid("Layer coupling must be a decimal value.")
        return string("EDGE") if value > 0 else "nil"
    if name == "frequency":
        if not isinstance(value, Decimal):
            raise invalid("Layer frequency must be a decimal value.")
        return string(decimal_text(value))
    return literal(value)


def area_suppress_length(area: Decimal, units: Units) -> Decimal:
    """Map square source units to the exact native areaSuppress length.

    Allegro squares this native length. Do not approximate irrational roots or
    round a root that falls between the selected Board's native grid points.
    """
    area = number(area)
    ratio = Fraction(area)
    numerator_root = isqrt(ratio.numerator)
    denominator_root = isqrt(ratio.denominator)
    if (
        numerator_root * numerator_root != ratio.numerator
        or denominator_root * denominator_root != ratio.denominator
    ):
        raise PlainEDAError(
            "BOARD_AREA_SUPPRESS_UNREPRESENTABLE",
            "minimum_island_area must have an exact rational square root for Allegro's "
            "length-valued areaSuppress parameter.",
            "technology.shape_static.minimum_island_area",
        )
    root = Fraction(numerator_root, denominator_root)
    native_steps = root / Fraction(units.quantum)
    if native_steps.denominator != 1:
        raise PlainEDAError(
            "BOARD_AREA_SUPPRESS_UNREPRESENTABLE",
            "The exact square root of minimum_island_area is outside the selected native "
            "design grid.",
            "technology.shape_static.minimum_island_area",
        )
    from decimal import ROUND_HALF_EVEN, localcontext

    with localcontext() as ctx:
        ctx.prec = max(100, len(str(native_steps.numerator)) + units.accuracy + 16)
        ctx.rounding = ROUND_HALF_EVEN
        return Decimal(native_steps.numerator) * units.quantum


def area_suppress(observed: Observation, units: Units) -> Decimal:
    """Read the static owner value as a native length on the selected grid."""
    record = dict(observed.parameters).get("shapeStatic")
    if record is None or record.get("objType") != "shapeStatic":
        raise invalid("Missing or unclassified shapeStatic parameter owner.")
    try:
        return numeric(record.get("areaSuppress"), units)
    except PlainEDAError as exc:
        raise invalid(
            "The native shapeStatic.areaSuppress value is unavailable or unclassified."
        ) from exc


def _to_footprint_library(materials: tuple[m.Material, ...]) -> fp_materials.Library:
    converted: list[fp_materials.Material] = []
    for mat in materials:
        models: list[fp_materials.Model] = []
        if mat.dielectric_constant is not None or mat.loss_tangent is not None:
            models.append(
                fp_materials.Model(
                    "dielectric",
                    (
                        (
                            Decimal(1000),
                            mat.dielectric_constant
                            if mat.dielectric_constant is not None
                            else Decimal(0),
                            mat.loss_tangent if mat.loss_tangent is not None else Decimal(-1),
                        ),
                    ),
                )
            )
        if mat.conductivity is not None:
            models.append(
                fp_materials.Model("metal", ((Decimal(25), mat.conductivity * Decimal(100)),))
            )
        if mat.thermal_conductivity is not None or mat.density is not None:
            models.append(
                fp_materials.Model(
                    "thermal",
                    (
                        (
                            Decimal(25),
                            (mat.thermal_conductivity or Decimal(0)) * Decimal(100),
                            mat.density or Decimal(0),
                            Decimal(0),
                            Decimal(0),
                            Decimal(0),
                        ),
                    ),
                )
            )
        converted.append(fp_materials.Material(mat.name, (), tuple(models)))
    return fp_materials.Library(tuple(converted))


def _from_footprint_material(mat: fp_materials.Material) -> m.Material:
    location = f"technology.materials[name={mat.name}]"
    if mat.thickness is not None or mat.flags:
        field = "default thickness" if mat.thickness is not None else "flags"
        raise PlainEDAError(
            "BOARD_NATIVE_TECHNOLOGY_UNCLASSIFIED",
            f"Material '{mat.name}' {field} cannot be reproduced by Board scalars.",
            location,
        )
    dielectric_constant: Decimal | None = None
    loss_tangent: Decimal | None = None
    conductivity: Decimal | None = None
    thermal_conductivity: Decimal | None = None
    density: Decimal | None = None
    for model in mat.models:
        if model.kind == "dielectric" and model.rows:
            if model.rows[0][1] > 0:
                dielectric_constant = model.rows[0][1]
            if model.rows[0][2] >= 0:
                loss_tangent = model.rows[0][2]
        elif model.kind == "metal" and model.rows and model.rows[0][1] > 0:
            conductivity = model.rows[0][1] / Decimal(100)
        elif model.kind == "thermal" and model.rows:
            if model.rows[0][1] > 0:
                thermal_conductivity = model.rows[0][1] / Decimal(100)
            if model.rows[0][2] > 0:
                density = model.rows[0][2]
    converted = m.Material(
        name=mat.name,
        dielectric_constant=dielectric_constant,
        loss_tangent=loss_tangent,
        conductivity=conductivity,
        thermal_conductivity=thermal_conductivity,
        density=density,
    )
    encoded = _to_footprint_library((converted,)).materials[0]
    if encoded != mat or converted == m.Material(mat.name):
        encoded_models = {model.kind: model for model in encoded.models}
        unsupported = next(
            (model.kind for model in mat.models if encoded_models.get(model.kind) != model),
            "missing",
        )
        raise PlainEDAError(
            "BOARD_NATIVE_TECHNOLOGY_UNCLASSIFIED",
            f"Material '{mat.name}' {unsupported} model cannot be reproduced by Board "
            "scalars: sample coordinates, coefficients or model metadata differ.",
            location,
        )
    return converted


def _encode_decimal(value: Decimal) -> str:
    encoded = decimal_text(value)
    return encoded if "." in encoded else encoded + ".0"


def _validate_shape_policy(
    policy: m.ShapePolicy | None, units: Units | None, owner: str
) -> None:
    if policy is None:
        return
    if policy.minimum_island_area is not None:
        if units is None:
            raise invalid(f"Board design units are required for {owner}.minimum_island_area.")
        area_suppress_length(policy.minimum_island_area, units)
    if "shape_static" in owner:
        if policy.thermal_spokes is not None and not (1 <= policy.thermal_spokes <= 8):
            raise invalid(
                f"Static shape thermal_spokes must be between 1 and 8: {policy.thermal_spokes}"
            )
    elif "shape_dynamic" in owner and policy.thermal_spokes is not None:
        if not (1 <= policy.thermal_spokes <= 8):
            raise invalid(
                f"Dynamic shape thermal_spokes must be between 1 and 8: {policy.thermal_spokes}"
            )
        if policy.connection in (None, m.Connection.THERMAL) and policy.thermal_spokes > 4:
            raise invalid(
                f"Dynamic orthogonal thermal_spokes cannot exceed 4: {policy.thermal_spokes}"
            )


def validate(
    technology: m.BoardTechnology,
    *,
    geometry: bool,
    units: Units | None = None,
) -> None:
    stackups.validate(technology)
    primary = next(stack for stack in technology.effective_stackups if stack.name == "PRIMARY")
    primary_layers = set(primary.layers)
    allowed_functions = {
        m.LayerFunction.SIGNAL,
        m.LayerFunction.PLANE,
        m.LayerFunction.DIELECTRIC,
    }
    if any(layer.function not in allowed_functions for layer in technology.effective_layers):
        raise invalid(
            "Only signal, plane, and dielectric layers are characterized in the primary stackup."
        )
    outer_functions = {layer.name: layer.function for layer in technology.effective_layers}
    if any(
        outer_functions.get(name) is not m.LayerFunction.SIGNAL for name in ("TOP", "BOTTOM")
    ):
        raise invalid("TOP and BOTTOM must remain signal conductors in this profile.")
    for layer in technology.layers:
        if layer.shield is True and layer.function is not m.LayerFunction.PLANE:
            raise invalid("Shield state requires a PLANE layer.")
        if layer.native_code is not None:
            raise invalid("Layer native_code is a derived ordinal and cannot be authored.")
    if any(
        layer.conductivity is not None
        and layer.conductivity != layer.conductivity.to_integral_value()
        for layer in technology.layers
    ):
        raise PlainEDAError(
            "BOARD_NATIVE_CONDUCTIVITY_PRECISION",
            "Allegro XSection conductivity persists whole mho/cm values; fractional values "
            "are not supported by this profile.",
            "technology.layers.conductivity",
        )
    if any(
        layer.etch_factor is not None
        and (
            layer.etch_factor != layer.etch_factor.to_integral_value()
            or not (
                Decimal(45) <= layer.etch_factor <= Decimal(135)
                or Decimal(225) <= layer.etch_factor <= Decimal(315)
            )
        )
        for layer in technology.layers
    ):
        raise PlainEDAError(
            "BOARD_NATIVE_ETCH_FACTOR",
            "Allegro layer etch factors require an integer degree value from 45 to 135 "
            "or from 225 to 315.",
            "technology.layers.etch_factor",
        )
    _validate_shape_policy(technology.shape_static, units, "technology.shape_static")
    _validate_shape_policy(technology.shape_dynamic, units, "technology.shape_dynamic")
    if (
        technology.custom_smooth is not None
        and technology.custom_smooth.minimum_angle is not None
        and (
            technology.custom_smooth.minimum_angle < 0
            or technology.custom_smooth.minimum_angle
            != technology.custom_smooth.minimum_angle.to_integral_value()
        )
    ):
        raise invalid("Custom smooth minimum_angle requires a non-negative integer.")
    if any(
        layer.coupling is not None and layer.coupling not in (Decimal(0), Decimal(1))
        for layer in technology.layers
    ):
        raise invalid("Layer coupling only supports 0 or 1 (EDGE) in this profile.")
    if any(
        mat.dielectric_constant is not None and mat.loss_tangent is None
        for mat in technology.materials
    ):
        raise invalid("Dielectric materials require an explicit loss_tangent.")
    if {layer.name for layer in technology.effective_layers} != primary_layers:
        raise invalid(
            "Only layers declared in PRIMARY are characterized in this technology profile."
        )


def _plan_shape_policy(
    param_name: str,
    var_name: str,
    policy: m.ShapePolicy,
    units: Units | None,
    *,
    dynamic: bool,
) -> list[str]:
    updates: list[tuple[str, str]] = []
    if policy.clearance is not None:
        encoded = _encode_decimal(policy.clearance)
        if dynamic:
            updates.append(("shapeOversize", encoded))
        else:
            updates.append(("shapeClearanceType", string("Default")))
            updates.append(("shapeDefault", encoded))
    if policy.connection is not None:
        mapping = _CONNECTION_DYNAMIC if dynamic else _CONNECTION_STATIC
        updates.append(("pinThermalType", string(mapping[policy.connection])))
    if policy.thermal_gap is not None:
        encoded = _encode_decimal(policy.thermal_gap)
        if dynamic:
            updates.append(("pinOversize", encoded))
        else:
            updates.append(("pinClearanceType", string("Default")))
            updates.append(("pinDefault", encoded))
    if policy.thermal_width is not None:
        encoded = _encode_decimal(policy.thermal_width)
        if dynamic:
            updates.append(("thermalWidthUseFixed", "t"))
            updates.append(("thermalWidthFixed", encoded))
        else:
            updates.append(("thermalWidth", encoded))
    if policy.thermal_spokes is not None:
        field_name = "pinMaxTherms" if dynamic else "thermalMax"
        updates.append((field_name, str(policy.thermal_spokes)))
    if policy.fill is not None:
        if dynamic:
            updates.append(("fillStyle", string(_FILL_DYNAMIC[policy.fill])))
        else:
            updates.append(("xHatchFillPartial", string(_FILL_STATIC[policy.fill])))
    if policy.hatch_pitch is not None and dynamic:
        encoded = _encode_decimal(policy.hatch_pitch)
        updates.append(("xHatchLineSpacing1", encoded))
        updates.append(("xHatchLineSpacing2", encoded))
    if policy.minimum_island_area is not None:
        if units is None:
            raise invalid(
                "Board design units and minimum_island_area are required for this profile."
            )
        length = area_suppress_length(policy.minimum_island_area, units)
        updates.append(("areaSuppress", _encode_decimal(length)))
    if policy.remove_islands is not None and dynamic:
        updates.append(("deleteIsolatedShapes", "t" if policy.remove_islands else "nil"))
    if not updates:
        return []
    label = "DYNAMIC" if dynamic else "STATIC"
    lines = [
        f'(setq {var_name} (axlGetParam "{param_name}"))',
        f'(unless {var_name} (error "{label}_SHAPE_PARAMETER_MISSING"))',
    ]
    for field, value in updates:
        lines.extend(
            (
                f"(unless (equal {var_name}->{field} {value})",
                f" {var_name}->{field} = {value}",
                f" (unless (axlSetParam {var_name})",
                f'  (error "{label}_SHAPE_PARAMETER_WRITE_FAILED")))',
            )
        )
    return lines


def plan(
    technology: m.BoardTechnology,
    *,
    geometry: bool,
    units: Units | None = None,
) -> tuple[str, ...]:
    validate(technology, geometry=geometry, units=units)
    lines: list[str] = []
    explicit_materials = tuple(mat for mat in technology.materials if mat != m.Material(mat.name))
    if explicit_materials:
        lines.extend(allegro_materials.plan(_to_footprint_library(explicit_materials)))
    for layer in technology.layers:
        explicit = values(layer)
        if not explicit:
            continue
        set_expr = (
            "(unless (axlXSectionSet pedaPhysicalLayer (axlXSectionModify "
            + " ".join(
                f"?{NATIVE_FIELDS[name]} {_native_value(name, value)}"
                for name, value in explicit
            )
            + ')) (error "BOARD_PHYSICAL_LAYER_FAILED"))'
        )
        lines.extend(
            (
                "(setq pedaPhysicalLayer nil)",
                "(foreach pedaCandidate (axlXSectionGet nil 'all)",
                f" (when (equal pedaCandidate->name {string(layer.name)}) "
                "(setq pedaPhysicalLayer pedaCandidate)))",
            )
        )
        if layer.name in {"TOP", "BOTTOM"}:
            lines.append('(unless pedaPhysicalLayer (error "BOARD_PHYSICAL_LAYER_MISSING"))')
            lines.append(set_expr)
        else:
            lines.append(f"(when pedaPhysicalLayer {set_expr})")
    if technology.shape_static is not None:
        lines.extend(
            _plan_shape_policy(
                "shapeStatic",
                "pedaStaticShapeParam",
                technology.shape_static,
                units,
                dynamic=False,
            )
        )
    if technology.shape_dynamic is not None:
        lines.extend(
            _plan_shape_policy(
                "shapeDynamic",
                "pedaDynamicShapeParam",
                technology.shape_dynamic,
                units,
                dynamic=True,
            )
        )
    if technology.dynamic_fillet is not None:
        fillet = technology.dynamic_fillet
        fillet_updates: list[tuple[str, str]] = [
            ("dynamic", "t" if fillet.enabled else "nil")
        ]
        if fillet.radius is not None:
            fillet_updates.append(("pinMaxOffset", _encode_decimal(fillet.radius)))
        if fillet.maximum_length is not None:
            fillet_updates.append(("pinMaxLineWidth", _encode_decimal(fillet.maximum_length)))
        if fillet.minimum_angle is not None:
            fillet_updates.append(("pinDesiredAngle", str(int(fillet.minimum_angle))))
        lines.extend(
            (
                '(setq pedaFilletParam (axlGetParam "fillet"))',
                '(unless pedaFilletParam (error "FILLET_PARAMETER_MISSING"))',
                *(
                    line
                    for field, val in fillet_updates
                    for line in (
                        f"pedaFilletParam->{field} = {val}",
                    )
                ),
                '(unless (axlSetParam pedaFilletParam) (error "FILLET_PARAMETER_WRITE_FAILED"))',
            )
        )
    if technology.custom_smooth is not None:
        smooth_updates: list[tuple[str, str]] = []
        if technology.custom_smooth.radius is not None:
            smooth_updates.append(("radius", literal(technology.custom_smooth.radius)))
        if technology.custom_smooth.minimum_angle is not None:
            smooth_updates.append(("minAngle", literal(technology.custom_smooth.minimum_angle)))
        if smooth_updates:
            lines.extend(
                (
                    '(setq pedaSmoothParam (axlGetParam "customSmooth"))',
                    '(unless pedaSmoothParam (error "SMOOTH_PARAMETER_MISSING"))',
                    *(f"pedaSmoothParam->{field} = {val}" for field, val in smooth_updates),
                    (
                        '(unless (axlSetParam pedaSmoothParam) '
                        '(error "SMOOTH_PARAMETER_WRITE_FAILED"))'
                    ),
                )
            )
    return tuple(lines)


def _decode_frequency(raw: str | None) -> Decimal | None:
    if not raw:
        return None
    token = raw.strip().split()[0]
    try:
        return number(Decimal(token))
    except (InvalidOperation, PlainEDAError):
        raise PlainEDAError(
            "BOARD_UNSUPPORTED_FREQUENCY_DEPENDENT_TABLE",
            "Frequency-dependent table file references require further routes.",
            raw,
        ) from None


def layers(observed: Observation) -> m.BoardTechnology:
    """Acquire supported live layer values; the residual audit retains all other fields."""
    units = read_units(observed)
    primary = next(
        stack
        for stack in stackups.read(observed, units).effective_stackups
        if stack.name == "PRIMARY"
    )
    actual = physical.read(observed, units, EntityId("board-native-technology"))
    allowed_kinds = {"CONDUCTOR", "PLANE", "DIELECTRIC"}
    layer_names = tuple(
        layer.name
        for layer in actual.stackup
        if layer.kind in allowed_kinds and layer.name in primary.layers
    )
    if layer_names != primary.layers:
        raise invalid("The native PRIMARY layer inventory differs from its ordered stackup.")
    selected_layers: list[m.Layer] = []
    for layer in actual.stackup:
        if layer.name not in primary.layers or layer.kind not in allowed_kinds:
            continue
        function = (
            m.LayerFunction.PLANE
            if layer.kind == "PLANE"
            else m.LayerFunction.DIELECTRIC
            if layer.kind == "DIELECTRIC"
            else m.LayerFunction.SIGNAL
        )
        if layer.embedded in (None, "NOT_EMBEDDED"):
            embedded = False
        elif layer.embedded == "BODY_UP":
            embedded = True
        elif layer.embedded == "BODY_DOWN":
            embedded = "BODY_DOWN"
        else:
            raise invalid(f"Unknown embedded enum: {layer.embedded}")
        if layer.differential_coupling == "EDGE":
            coupling = Decimal(1)
        elif layer.differential_coupling is None:
            coupling = Decimal(0)
        else:
            raise invalid(f"Unknown diffCouplingType: {layer.differential_coupling}")
        selected_layers.append(
            m.Layer(
                layer.name,
                function=function,
                material=layer.material,
                thickness=layer.thickness,
                width=layer.typical_width,
                conductivity=layer.conductivity,
                si_ignore=layer.ignore_in_analysis,
                embedded=embedded,
                etch_factor=(
                    Decimal(layer.etch_angle) if layer.etch_angle is not None else None
                ),
                coupling=coupling,
                spacing=layer.differential_spacing,
                frequency=_decode_frequency(layer.frequency_table),
                shield=layer.shield,
            )
        )
    selected = tuple(selected_layers)
    if tuple(layer.name for layer in selected) != primary.layers:
        raise invalid("Native layer acquisition is incomplete or out of stackup order.")
    referenced_materials = tuple(
        m.Material(name)
        for name in sorted({layer.material for layer in selected if layer.material})
    )
    return m.BoardTechnology(layers=selected, materials=referenced_materials)


def _decode_materials(observed: Observation, bootstrap: Observation) -> tuple[m.Material, ...]:
    obs_inv = dict(observed.inventory)
    if isinstance(obs_inv.get("material_library"), str):
        defaults = allegro_materials.defaults()
        lib = allegro_materials.observe(observed).apply(defaults)
        baseline = allegro_materials.observe(bootstrap).apply(defaults)
        delta = lib.delta(baseline)
        if delta.removed:
            name = delta.removed[0]
            raise PlainEDAError(
                "BOARD_NATIVE_TECHNOLOGY_UNCLASSIFIED",
                f"Material '{name}' removal cannot be reproduced by Board scalars.",
                f"technology.materials[name={name}]",
            )
        return tuple(_from_footprint_material(item) for item in delta.materials)
    raw = obs_inv.get("board_materials")
    if not isinstance(raw, tuple):
        return ()
    base_raw = dict(bootstrap.inventory).get("board_materials")
    baseline_by_name: dict[str, m.Material] = {}
    if isinstance(base_raw, tuple):
        for entry in base_raw:
            mat = _decode_axl_material_entry(entry)
            if mat is not None:
                baseline_by_name[mat.name.casefold()] = mat
    result: list[m.Material] = []
    seen_by_name: dict[str, m.Material] = {}
    for entry in raw:
        mat = _decode_axl_material_entry(entry)
        if mat is not None:
            key = mat.name.casefold()
            if key in seen_by_name:
                if seen_by_name[key] != mat:
                    raise invalid(f"Conflicting material definitions for '{mat.name}'")
                continue
            if baseline_by_name.get(key) != mat:
                seen_by_name[key] = mat
                result.append(mat)
    return tuple(result)


def _decode_axl_material_entry(entry: NativeValue) -> m.Material | None:
    if not isinstance(entry, tuple):
        return None
    fields = Fields.from_native(entry)
    entries = dict(fields.entries)
    name = entries.get("name")
    if not isinstance(name, str) or not name.strip():
        return None
    dielectric = entries.get("dielectric")
    if dielectric is not None:
        if not isinstance(dielectric, int | Decimal) or isinstance(dielectric, bool):
            try:
                dielectric = Decimal(str(dielectric))
            except (InvalidOperation, ValueError):
                raise invalid(f"Invalid dielectric constant: {dielectric}") from None
        if dielectric < 0:
            raise invalid(f"Negative dielectric constant: {dielectric}")
    loss = entries.get("lossTangent")
    if loss is not None:
        if not isinstance(loss, int | Decimal) or isinstance(loss, bool):
            try:
                loss = Decimal(str(loss))
            except (InvalidOperation, ValueError):
                raise invalid(f"Non-numeric loss tangent: {loss}") from None
        if loss < 0:
            raise invalid(f"Negative loss tangent: {loss}")
    cond = entries.get("electricalConductivity")
    therm = entries.get("thermalConductivity")
    return m.Material(
        name=name,
        dielectric_constant=(
            number(dielectric)
            if isinstance(dielectric, int | Decimal)
            and not isinstance(dielectric, bool)
            and dielectric > 0
            else None
        ),
        loss_tangent=(
            number(loss)
            if isinstance(loss, int | Decimal) and not isinstance(loss, bool) and loss >= 0
            else None
        ),
        conductivity=_parse_unit_string(cond, "mho/cm"),
        thermal_conductivity=_parse_unit_string(therm, "w/cm-degC"),
    )


def _parse_unit_string(value: NativeValue, expected_unit: str) -> Decimal | None:
    if not isinstance(value, str) or not value.strip():
        return None
    num_text, _, unit = value.strip().partition(" ")
    if unit and unit != expected_unit:
        raise invalid(f"Expected unit '{expected_unit}', got '{unit}'")
    try:
        parsed = number(Decimal(num_text))
        if parsed < 0:
            raise invalid(f"Negative value in unit string: {parsed}")
        return parsed
    except (InvalidOperation, PlainEDAError):
        raise invalid(f"Invalid number in unit string: {value}") from None


def _opt_get(record: Fields, key: str) -> NativeValue | None:
    return dict(record.entries).get(key)


def _decode_shape_policy(
    observed: Observation,
    bootstrap: Observation,
    units: Units,
    *,
    dynamic: bool,
) -> m.ShapePolicy | None:
    param_key = "shapeDynamic" if dynamic else "shapeStatic"
    obs_rec = dict(observed.parameters).get(param_key)
    base_rec = dict(bootstrap.parameters).get(param_key)
    if obs_rec is None or base_rec is None:
        return None
    if obs_rec.get("objType") != param_key or base_rec.get("objType") != param_key:
        raise invalid(f"Missing or unclassified {param_key} parameter owner.")

    def diff_num(field: str) -> Decimal | None:
        ov, bv = _opt_get(obs_rec, field), _opt_get(base_rec, field)
        if ov is None or bv is None or ov == bv:
            return None
        val = numeric(ov, units)
        if val < 0:
            raise invalid(f"Negative {field} value is not supported: {val}")
        return val

    clearance = diff_num("shapeOversize" if dynamic else "shapeDefault")
    thermal_gap = diff_num("pinOversize" if dynamic else "pinDefault")
    thermal_width = diff_num("thermalWidthFixed" if dynamic else "thermalWidth")

    connection: m.Connection | None = None
    ov_conn, bv_conn = _opt_get(obs_rec, "pinThermalType"), _opt_get(base_rec, "pinThermalType")
    valid_therms = {
        "Full contact": m.Connection.DIRECT,
        "Orthogonal": m.Connection.THERMAL,
        "Diagonal": m.Connection.THERMAL,
        "8 way connect": m.Connection.THERMAL,
        "None": m.Connection.NONE,
    }
    if ov_conn is not None:
        if not isinstance(ov_conn, str) or ov_conn not in valid_therms:
            raise invalid(f"Unknown pinThermalType: {ov_conn}")
        if ov_conn != bv_conn:
            connection = valid_therms[ov_conn]

    thermal_spokes: int | None = None
    spokes_key = "pinMaxTherms" if dynamic else "thermalMax"
    ov_spokes, bv_spokes = _opt_get(obs_rec, spokes_key), _opt_get(base_rec, spokes_key)
    if ov_spokes is not None:
        if type(ov_spokes) is not int or not (1 <= ov_spokes <= 8):
            raise invalid(f"Out of range {spokes_key}: {ov_spokes}")
        if ov_spokes != bv_spokes:
            thermal_spokes = ov_spokes

    fill: m.Fill | None = None
    if not dynamic:
        ov_fill = _opt_get(obs_rec, "xHatchFillPartial")
        bv_fill = _opt_get(base_rec, "xHatchFillPartial")
        if ov_fill is not None:
            if ov_fill not in {"Off", "Low", "Medium", "High"}:
                raise invalid(f"Invalid xHatchFillPartial enum: {ov_fill}")
            if ov_fill != bv_fill:
                fill = m.Fill.SOLID if ov_fill == "Off" else m.Fill.HATCHED
    else:
        ov_fill, bv_fill = _opt_get(obs_rec, "fillStyle"), _opt_get(base_rec, "fillStyle")
        if ov_fill is not None:
            if ov_fill not in {"Solid", "XHatch"}:
                raise invalid(f"Invalid fillStyle enum: {ov_fill}")
            if ov_fill != bv_fill:
                fill = m.Fill.SOLID if ov_fill == "Solid" else m.Fill.HATCHED

    hatch_pitch = diff_num("xHatchLineSpacing1") if dynamic else None

    minimum_island_area: Decimal | None = None
    ov_area, bv_area = _opt_get(obs_rec, "areaSuppress"), _opt_get(base_rec, "areaSuppress")
    if ov_area is not None and bv_area is not None:
        actual_suppress = numeric(ov_area, units)
        default_suppress = numeric(bv_area, units)
        if actual_suppress < 0:
            raise invalid(f"Negative areaSuppress value is not supported: {actual_suppress}")
        if actual_suppress != default_suppress:
            from decimal import ROUND_HALF_EVEN, localcontext

            with localcontext() as ctx:
                ctx.prec = max(100, len(actual_suppress.as_tuple().digits) * 2 + 16)
                ctx.rounding = ROUND_HALF_EVEN
                minimum_island_area = actual_suppress * actual_suppress

    remove_islands: bool | None = None
    if dynamic:
        ov_rem, bv_rem = (
            _opt_get(obs_rec, "deleteIsolatedShapes"),
            _opt_get(base_rec, "deleteIsolatedShapes"),
        )
        if ov_rem != bv_rem and ov_rem in (True, None):
            remove_islands = ov_rem is True
    else:
        ov_split, bv_split = _opt_get(obs_rec, "allowSplit"), _opt_get(base_rec, "allowSplit")
        if ov_split is not None:
            if ov_split not in {"Yes", "No", "Confirm"}:
                raise invalid(f"Invalid allowSplit enum: {ov_split}")
            if ov_split != bv_split:
                remove_islands = ov_split in ("Yes", "Confirm")

    policy = m.ShapePolicy(
        clearance=clearance,
        connection=connection,
        thermal_gap=thermal_gap,
        thermal_width=thermal_width,
        thermal_spokes=thermal_spokes,
        fill=fill,
        hatch_pitch=hatch_pitch,
        minimum_island_area=minimum_island_area,
        remove_islands=remove_islands,
    )
    return None if policy == m.ShapePolicy() else policy


def _decode_dynamic_fillet(
    observed: Observation, bootstrap: Observation, units: Units
) -> m.DynamicFilletPolicy | None:
    obs_rec = dict(observed.parameters).get("fillet")
    base_rec = dict(bootstrap.parameters).get("fillet")
    if obs_rec is None or base_rec is None:
        return None
    if obs_rec.get("objType") != "fillet" or base_rec.get("objType") != "fillet":
        raise invalid("Missing or unclassified fillet parameter owner.")
    obs_entries = dict(obs_rec.entries)
    base_entries = dict(base_rec.entries)
    if obs_entries == base_entries:
        return None
    enabled = obs_entries.get("dynamic") is True
    radius = (
        numeric(obs_entries["pinMaxOffset"], units)
        if obs_entries.get("pinMaxOffset") is not None
        and obs_entries.get("pinMaxOffset") != base_entries.get("pinMaxOffset")
        else None
    )
    maximum_length = (
        numeric(obs_entries["pinMaxLineWidth"], units)
        if obs_entries.get("pinMaxLineWidth") is not None
        and obs_entries.get("pinMaxLineWidth") != base_entries.get("pinMaxLineWidth")
        else None
    )
    raw_angle = obs_entries.get("pinDesiredAngle")
    minimum_angle = (
        Decimal(raw_angle)
        if type(raw_angle) is int and raw_angle != base_entries.get("pinDesiredAngle")
        else None
    )
    if (
        enabled == (base_entries.get("dynamic") is True)
        and radius is None
        and maximum_length is None
        and minimum_angle is None
    ):
        return None
    return m.DynamicFilletPolicy(
        enabled=enabled,
        radius=radius,
        maximum_length=maximum_length,
        minimum_angle=minimum_angle,
    )


def _decode_custom_smooth(
    observed: Observation, bootstrap: Observation, units: Units
) -> m.SmoothSettings | None:
    obs_rec = dict(observed.parameters).get("customSmooth")
    base_rec = dict(bootstrap.parameters).get("customSmooth")
    if obs_rec is None or base_rec is None:
        return None
    if obs_rec.get("objType") != "customSmooth" or base_rec.get("objType") != "customSmooth":
        raise invalid("Missing or unclassified customSmooth parameter owner.")
    diff_keys = {
        k
        for k in set(dict(obs_rec.entries).keys()) | set(dict(base_rec.entries).keys())
        if dict(obs_rec.entries).get(k) != dict(base_rec.entries).get(k)
    }
    if diff_keys:
        raise PlainEDAError(
            "BOARD_UNSUPPORTED_SMOOTH_SETTINGS",
            f"Unsupported native customSmooth delta in fields: {', '.join(sorted(diff_keys))}",
        )
    return None


def read(observed: Observation, bootstrap: Observation) -> m.BoardTechnology:
    """One snapshot decoder regardless of who created the native Board."""
    units = read_units(observed)
    if read_units(bootstrap) != units:
        raise invalid("Bootstrap units differ from the observed Board.")
    selected = technology_state(layers(observed), layers(bootstrap))
    materials = _decode_materials(observed, bootstrap)
    declared_mat_names = {mat.name.casefold() for mat in materials}
    extra_names: dict[str, str] = {}
    for layer in selected.layers:
        if layer.material and layer.material.casefold() not in declared_mat_names:
            extra_names.setdefault(layer.material.casefold(), layer.material)
    extra_mats = tuple(m.Material(name) for _, name in sorted(extra_names.items()))
    all_materials = materials + extra_mats
    shape_static = _decode_shape_policy(observed, bootstrap, units, dynamic=False)
    shape_dynamic = _decode_shape_policy(observed, bootstrap, units, dynamic=True)
    dynamic_fillet = _decode_dynamic_fillet(observed, bootstrap, units)
    custom_smooth = _decode_custom_smooth(observed, bootstrap, units)
    return replace(
        selected,
        materials=all_materials,
        shape_static=shape_static,
        shape_dynamic=shape_dynamic,
        dynamic_fillet=dynamic_fillet,
        custom_smooth=custom_smooth,
    )
