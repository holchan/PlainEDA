"""Presence-aware dynamic shape layer/group defaults; global controls stay global."""

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.values import Units
from plaineda.footprint.parameters import Settings
from plaineda.footprint.shape_parameters import SHAPE_GROUPS, DynamicShapes, ShapeOverride, Shapes
from plaineda.footprint.technology import Technology
from plaineda.native.allegro import dynamic_shape_parameters as dynamic
from plaineda.native.allegro.observation import Observation
from plaineda.native.allegro.shape_parameters import PARTIAL_FILL, choice
from plaineda.native.allegro.skill import string

PREFIX = "shapeDynamic:etch/shapeDynamicLayer:"
GLOBAL_ONLY = frozenset(
    {
        "artwork_format",
        "delete_antenna_shapes",
        "delete_isolated_shapes",
        "combine_return_path_voids",
        "fill_style",
        "pad_void_corners",
        "void_suppressed_pads",
        "line_extra_clearance",
        "text_extra_clearance",
        "shape_extra_clearance",
        *(
            owner + "." + field
            for owner in ("pins", "smd", "vias")
            for field in ("extra_clearance", "best_fit")
        ),
    }
)
FIELDS = tuple(row for row in dynamic.DYNAMIC_FIELDS if row[0] not in GLOBAL_ONLY)
NATIVE_FIELDS = frozenset({"objType", "xHatchFillPartial", *(row[2] for row in FIELDS)})


def native_scope(scope: str) -> str:
    return "cdn_" + scope.lower() if scope in SHAPE_GROUPS else scope.removeprefix("ETCH/")


def _merge(base: Table, override: Table) -> Table:
    result = base
    for key, value in override.entries:
        old = result.get(key)
        child = _merge(old, value) if isinstance(old, Table) and isinstance(value, Table) else value
        result = result.with_field(key, child)
    return result


def _group(scope: str, technology: Technology) -> str:
    if scope in SHAPE_GROUPS:
        return scope
    layers = tuple(layer for layer in technology.stackup if layer.kind in {"CONDUCTOR", "PLANE"})
    names = tuple("ETCH/" + layer.name for layer in layers)
    if not names:
        if scope not in {"ETCH/TOP", "ETCH/BOTTOM"}:
            raise PlainEDAError("SHAPE_LAYER_MISSING", "Override layer is not a conductor.", scope)
        return "OUTER"
    if scope not in names:
        raise PlainEDAError("SHAPE_LAYER_MISSING", "Override layer is not a conductor.", scope)
    index = names.index(scope)
    return (
        "OUTER"
        if index in {0, len(names) - 1}
        else "INNER_PLANE"
        if layers[index].kind == "PLANE"
        else "INNER_SIGNAL"
    )


def read(observed: Observation, units: Units) -> tuple[ShapeOverride, ...]:
    names = dict(observed.inventory).get("dynamic_shape_scopes")
    if (
        not isinstance(names, tuple)
        or not names
        or any(not isinstance(name, str) for name in names)
        or len({name.casefold() for name in names if isinstance(name, str)}) != len(names)
        or not {"cdn_outer", "cdn_inner_plane", "cdn_inner_signal"}.issubset(names)
    ):
        raise PlainEDAError("NATIVE_SHAPE_SCOPES_UNCLASSIFIED", "Missing or invalid scope census.")
    registry = dict(observed.inventory).get("layers")
    if registry is not None:
        etch = (
            [row for row in registry if isinstance(row, tuple) and row and row[0] == "ETCH"]
            if isinstance(registry, tuple)
            else []
        )
        if (
            len(etch) != 1
            or len(etch[0]) != 3
            or not isinstance(etch[0][1], tuple)
            or any(not isinstance(name, str) for name in etch[0][1])
            or set(names) != {"cdn_outer", "cdn_inner_plane", "cdn_inner_signal", *etch[0][1]}
        ):
            raise PlainEDAError(
                "NATIVE_SHAPE_SCOPES_UNCLASSIFIED",
                "Shape scope census differs from the independent layer registry.",
            )
    records = dict(observed.parameters)
    if {key for key in records if key.startswith(PREFIX)} != {PREFIX + str(name) for name in names}:
        raise PlainEDAError("NATIVE_SHAPE_SCOPES_UNCLASSIFIED", "Layer parameter census differs.")
    result: list[ShapeOverride] = []
    active_groups = any(
        {key for key, _ in records[PREFIX + name].entries} != {"objType"}
        for name in ("cdn_outer", "cdn_inner_plane", "cdn_inner_signal")
    )
    owned: dict[str, frozenset[str]] = {}
    if active_groups:
        from plaineda.native.allegro import shape_ownership

        owned = shape_ownership.local_fields(
            observed,
            tuple(name for name in names if isinstance(name, str) and not name.startswith("cdn_")),
        )
    for name in names:
        assert isinstance(name, str)
        live = records[PREFIX + name]
        keys = {key for key, _ in live.entries}
        if (
            not keys.issubset(NATIVE_FIELDS)
            or "objType" not in keys
            or live.get("objType") != "shapeDynamicLayer:" + name.upper()
        ):
            raise PlainEDAError(
                "NATIVE_PARAMETER_UNCLASSIFIED", "Unclassified layer shape fields.", name
            )
        if keys == {"objType"}:
            continue
        if not name.startswith("cdn_") and active_groups:
            live = type(live)(
                tuple(
                    (key, value)
                    for key, value in live.entries
                    if key == "objType" or key in owned[name]
                )
            )
            keys = {key for key, _ in live.entries}
            if keys == {"objType"}:
                continue
        scope = name.removeprefix("cdn_").upper() if name.startswith("cdn_") else "ETCH/" + name
        result.append(
            ShapeOverride(
                scope,
                dynamic.decode(live, units, sparse=True),
                choice(live.get("xHatchFillPartial"), PARTIAL_FILL, "xHatchFillPartial")
                if "xHatchFillPartial" in keys
                else None,
            )
        )
    shapes = Shapes(overrides=tuple(result))
    Settings.read(Settings(shapes=shapes).document())
    return shapes.overrides


def validate_effective(
    global_value: DynamicShapes, overrides: tuple[ShapeOverride, ...], technology: Technology
) -> None:
    """Validate inherited companions without expanding the sparse authored records."""
    groups = {row.scope: row for row in overrides if row.scope in SHAPE_GROUPS}
    for row in overrides:
        merged = global_value.document()
        group = groups.get(_group(row.scope, technology))
        if row.scope not in SHAPE_GROUPS and group is not None:
            merged = _merge(merged, group.dynamic.document())
        merged = _merge(merged, row.dynamic.document())
        value = DynamicShapes.read(merged)
        Settings.read(Settings(shapes=Shapes(dynamic=value)).document())


def plan(overrides: tuple[ShapeOverride, ...], units: Units, technology: Technology) -> list[str]:
    lines: list[str] = []
    # Groups precede layers so inherited companions are available during layer validation.
    for row in sorted(overrides, key=lambda item: (item.scope not in SHAPE_GROUPS, item.scope)):
        source = row.dynamic.document()
        for index in (1, 2):
            pattern = tuple(
                f"hatch.line_{field}_{index}" for field in ("width", "spacing", "angle")
            )
            present = tuple(path for path in pattern if dynamic.leaf(source, path) is not None)
            if present and len(present) != len(pattern):
                raise PlainEDAError(
                    "NATIVE_CAPABILITY_UNAVAILABLE",
                    "A scoped hatch pattern stores width, spacing and angle as one ownership unit.",
                    "shapes.overrides."
                    + row.scope
                    + "."
                    + next(path for path in pattern if path not in present),
                    f"Set line_width_{index}, line_spacing_{index} "
                    f"and line_angle_{index} together.",
                )
        values: list[tuple[str, str]] = []
        for path, kind, native in dynamic.DYNAMIC_FIELDS:
            value = dynamic.leaf(source, path)
            if value is None:
                continue
            if path in GLOBAL_ONLY:
                raise PlainEDAError(
                    "NATIVE_CAPABILITY_UNAVAILABLE",
                    "This control has no layer override write route.",
                    "shapes.overrides." + row.scope + "." + path,
                )
            if (
                path
                in {"hatch.border_width", "thermal_width.fixed_width", "thermal_width.extra_width"}
                and value == 0
            ):
                raise PlainEDAError(
                    "NATIVE_CAPABILITY_UNAVAILABLE",
                    "This zero scoped amount needs a faithful presence-preserving write route.",
                    "shapes.overrides." + row.scope + "." + path,
                )
            values.append((native, dynamic.encode(path, kind, value, units)))
        if row.partial_hatch_fill is not None:
            values.append(("xHatchFillPartial", string(PARTIAL_FILL[row.partial_hatch_fill])))
        selector = PREFIX + native_scope(row.scope)
        group = PREFIX + native_scope(_group(row.scope, technology))
        inherited = (
            ("shapeDynamic", selector)
            if row.scope in SHAPE_GROUPS
            else ("shapeDynamic", group, selector)
        )
        lines.extend(
            [
                '(setq pedaShapeMerged (makeTable "plaineda_shape_merged" nil))',
                "(foreach pedaShapeName (list "
                + " ".join(string(name) for name in inherited)
                + ")",
                " (let ((p (axlGetParam pedaShapeName)))",
                '  (unless p (error "SHAPE_SCOPE_MISSING"))',
                "  (foreach key p->? (setarray pedaShapeMerged key (get p key)))))",
                *(f"(setarray pedaShapeMerged '{key} {value})" for key, value in values),
                "(when (or ((arrayref pedaShapeMerged 'xHatchLineWidth1) >",
                "           (arrayref pedaShapeMerged 'xHatchBorderWidth))",
                "          ((arrayref pedaShapeMerged 'xHatchLineWidth2) >",
                "           (arrayref pedaShapeMerged 'xHatchBorderWidth)))",
                '(pedaFail "INVALID_SHAPE_HATCH" ' + string(row.scope),
                ' "Requested and inherited hatch widths exceed the border."))',
            ]
        )
        for prefix in ("pin", "smd", "via"):
            low = f"(arrayref pedaShapeMerged '{prefix}MinTherms)"
            high = f"(arrayref pedaShapeMerged '{prefix}MaxTherms)"
            style = f"(arrayref pedaShapeMerged '{prefix}ThermalType)"
            lines.extend(
                [
                    f"(when (or ({low} > {high})",
                    f' ({high} > (if (equal {style} "8 way connect") 8 4)))',
                    '(pedaFail "INVALID_SHAPE_THERMALS" ' + string(row.scope),
                    ' "Requested and inherited thermal counts conflict."))',
                ]
            )
        lines.extend(
            [
                f"(setq pedaParameter (axlGetParam {string(selector)}))",
                "(setq pedaParameterDirty nil)",
            ]
        )
        if row.scope not in SHAPE_GROUPS:
            lines.extend(
                [
                    "(foreach key pedaParameter->?",
                    " (unless (eq key 'objType) (remprop pedaParameter key)))",
                    *(f"pedaParameter->{key} = {value}" for key, value in values),
                    "(setq pedaParameterDirty t)",
                ]
            )
        else:
            lines.extend(
                line
                for key, value in values
                for line in (
                    f"(unless (and (member '{key} pedaParameter->?)",
                    f"             (equal pedaParameter->{key} {value}))",
                    f" pedaParameter->{key} = {value}",
                    " (setq pedaParameterDirty t))",
                )
            )
        lines.extend(
            [
                "(when pedaParameterDirty (unless (axlSetParam pedaParameter)",
                ' (error "SHAPE_OVERRIDE_WRITE_FAILED")))',
            ]
        )
    return lines


def verify(overrides: tuple[ShapeOverride, ...], observed: Observation, units: Units) -> None:
    actual = {row.scope: row for row in read(observed, units)}
    # These records are explicit source state, not effective flattened defaults.
    expected = {row.scope: row for row in overrides}
    if actual != expected:
        raise PlainEDAError(
            "NATIVE_PARAMETER_MISMATCH", "Persisted layer/group shape presence or values differ."
        )
