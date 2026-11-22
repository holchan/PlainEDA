"""Manufacturing constructors and independent, complete hole-field comparison."""

from dataclasses import replace
from decimal import Decimal
from fractions import Fraction

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units, decimal_text
from plaineda.footprint.contacts import Drill
from plaineda.footprint.drilling import (
    Counterbore,
    Countersink,
    DrillSymbol,
    Tolerance,
    slot_symbol,
)
from plaineda.native.allegro.numbers import grid
from plaineda.native.allegro.observation import Fields, NativeValue
from plaineda.native.allegro.skill import string


def dimension(value: Decimal, units: Units) -> str:
    if Fraction(value) % Fraction(units.quantum) != 0:
        raise PlainEDAError("OFF_NATIVE_GRID", "A manufacturing dimension is outside its grid.")
    return decimal_text(value)


def tolerance(value: Tolerance, units: Units) -> str:
    return f"(list {dimension(value.plus, units)} {dimension(value.minus, units)})"


def symbol_plan(value: DrillSymbol, units: Units) -> str:
    if value.shape not in {
        "NULL",
        "CIRCLE",
        "SQUARE",
        "RECTANGLE",
        "OBLONG_X",
        "OBLONG_Y",
        "HEXAGON_X",
        "HEXAGON_Y",
        "OCTAGON",
        "CROSS",
        "DIAMOND",
        "TRIANGLE_1",
    }:
        raise PlainEDAError(
            "NATIVE_CAPABILITY_UNAVAILABLE", "This drill symbol needs characterization."
        )
    native_shape = "TRIANGLE" if value.shape == "TRIANGLE_1" else value.shape
    return (
        f"?figure '{native_shape} ?figureSize (list {dimension(value.width, units)} "
        f"{dimension(value.height, units)}) ?drillChar {string(value.characters)}"
    )


def plan(drill: Drill, units: Units) -> str:
    value = drill.manufacturing
    args = [
        f"?drillToolSize {string(value.tool_size)}",
        f"?holeTolerance {tolerance(value.tolerance, units)}",
        f"?holeToleranceY {tolerance(value.tolerance_y, units)}",
    ]
    if value.nonstandard:
        args.append(f"?drillNonStandard '{value.nonstandard}")
    if value.symbol is not None:
        if drill.kind in {"OVAL_SLOT", "RECTANGLE_SLOT"} and (
            value.symbol.shape != slot_symbol(drill.kind, drill.width, drill.height).shape
            or (value.symbol.width, value.symbol.height) != (drill.width, drill.height)
        ):
            raise PlainEDAError(
                "NATIVE_CAPABILITY_UNAVAILABLE",
                "This slot symbol needs the Pad Editor construction route.",
            )
        symbol = value.symbol
        if deferred_rectangle(drill):
            # The constructor refuses equal-sided RECTANGLE drill figures.
            # The public figure setter preserves their exact native identity.
            symbol = replace(symbol, shape="SQUARE")
        args.append(symbol_plan(symbol, units))
    actual = value.actual
    if actual:
        if drill.kind in {"OVAL_SLOT", "RECTANGLE_SLOT"}:
            args.append(
                f"?actualSlotSize (list {dimension(actual.width, units)} "
                f"{dimension(actual.height, units)})"
            )
            args.append(f"?actualSlotHeightTolerance {tolerance(actual.tolerance_y, units)}")
        else:
            args.append(f"?actualHoleDiameter {dimension(actual.width, units)}")
        args.append(f"?actualHoleTolerance {tolerance(actual.tolerance, units)}")
    counter = value.counter
    if counter:
        # S010 does not expose both orientations of each counter kind through
        # this constructor. Do not normalize an unsupported requested side.
        if counter.from_bottom != isinstance(counter, Counterbore):
            raise PlainEDAError(
                "NATIVE_CAPABILITY_UNAVAILABLE",
                "This counter-hole side has no verified constructor route.",
            )
        kind = "bore" if isinstance(counter, Counterbore) else "sink"
        args.extend(
            (
                f"?holeCounterType {string(kind)}",
                f"?holeCounterDiameter {dimension(counter.diameter, units)}",
                f"?holeCounterTolerance {tolerance(counter.tolerance, units)}",
                f"?holeCounterFromBottom {'t' if counter.from_bottom else 'nil'}",
            )
        )
        if isinstance(counter, Counterbore):
            args.append(f"?holeCounterDepth {dimension(counter.depth, Units(units.name, 6))}")
        else:
            args.append(f"?holeCounterAngle {counter.angle}")
    backdrill = value.backdrill
    if backdrill:
        symbol_plan(backdrill.symbol, units)
        args.extend(
            (
                f"?backdrillDiameter {dimension(backdrill.diameter, units)}",
                f"?backdrillFigureName '{backdrill.symbol.shape}",
                f"?backdrillFigureChar {string(backdrill.symbol.characters)}",
                f"?backdrillFigureWidth {dimension(backdrill.symbol.width, units)}",
                f"?backdrillFigureHeight {dimension(backdrill.symbol.height, units)}",
            )
        )
    multi = value.multidrill
    if multi:
        args.append(
            f"?multiDrillData (list {multi.rows} {multi.columns} "
            f"{dimension(multi.clearance_x, units)} {dimension(multi.clearance_y, units)}"
            + (' "staggered"' if multi.staggered else "")
            + ")"
        )
    return " ".join(args)


def deferred_rectangle(drill: Drill) -> bool:
    symbol = drill.manufacturing.symbol
    return (
        drill.kind not in {"OVAL_SLOT", "RECTANGLE_SLOT"}
        and symbol is not None
        and symbol.shape == "RECTANGLE"
        and symbol.width == symbol.height
    )


def after_creation(drill: Drill) -> list[str]:
    lines: list[str] = []
    if deferred_rectangle(drill):
        lines.append(
            '(unless (axlPadstackEdit pedaPadstack \'drillFigureName "RECTANGLE") '
            '(error "RECTANGULAR_DRILL_FIGURE_FAILED"))'
        )
    if drill.kind == "NONE":
        value = drill.manufacturing
        if value.tool_size:
            raise PlainEDAError(
                "NATIVE_CAPABILITY_UNAVAILABLE",
                "An inactive drill-tool identifier requires a verified setter.",
            )
        if value.symbol is not None:
            lines.append(
                "(unless (axlPadstackEdit pedaPadstack 'drillChar "
                f"{string(value.symbol.characters)}) "
                '(error "INACTIVE_DRILL_CHARACTERS_FAILED"))'
            )
        if value.tolerance != Tolerance():
            # A no-hole constructor ignores these stored preferences. The
            # public setter retains them without introducing a physical hole.
            lines.append(
                "(unless (axlPadstackEdit pedaPadstack 'holeTolerance "
                f"(list {decimal_text(value.tolerance.plus)} "
                f"{decimal_text(value.tolerance.minus)})) "
                '(error "INACTIVE_HOLE_TOLERANCE_FAILED"))'
            )
    return lines


def verify(drill: Drill, fields: Fields, units: Units, location: str) -> None:
    def mismatch(condition: bool) -> None:
        if condition:
            raise PlainEDAError(
                "NATIVE_DRILL_MANUFACTURING_MISMATCH",
                "Persisted manufacturing data differs.",
                location,
            )

    def numeric(value: NativeValue, precision: Units = units) -> Decimal:
        return grid(value, precision)

    def pair(field: str, expected: Tolerance, optional: bool = False) -> None:
        value = fields.get(field)
        if optional and value is None:
            mismatch(expected != Tolerance())
            return
        if not isinstance(value, tuple) or len(value) != 2:
            raise PlainEDAError("INVALID_NATIVE_DRILL_DATA", "Expected a tolerance pair.")
        mismatch((numeric(value[0]), numeric(value[1])) != (expected.plus, expected.minus))

    value = drill.manufacturing
    mismatch(fields.get("drillToolSize") != value.tool_size)
    pair("holeTolerance", value.tolerance)
    pair("holeToleranceY", value.tolerance_y)
    mismatch((fields.get("drillNonStandard") or "") != value.nonstandard)
    symbol = value.symbol or (
        slot_symbol(drill.kind, drill.width, drill.height)
        if drill.kind in {"OVAL_SLOT", "RECTANGLE_SLOT"}
        else DrillSymbol()
    )
    mismatch(fields.get("drillFigureName") != symbol.shape)
    mismatch(numeric(fields.get("drillFigureWidth")) != symbol.width)
    mismatch(numeric(fields.get("drillFigureHeight")) != symbol.height)
    mismatch(fields.get("drillChar") != symbol.characters)
    actual = value.actual
    if actual:
        mismatch(numeric(fields.get("actualHoleDiameter")) != actual.width)
        pair("actualHoleTolerance", actual.tolerance)
        slot = drill.kind in {"OVAL_SLOT", "RECTANGLE_SLOT"}
        mismatch(numeric(fields.get("actualSlotWidth")) != (actual.width if slot else 0))
        mismatch(numeric(fields.get("actualSlotHeight")) != (actual.height if slot else 0))
        pair("actualSlotHeightTolerance", actual.tolerance_y)
    else:
        mismatch(
            any(
                fields.get(field) is not None
                for field in (
                    "actualHoleDiameter",
                    "actualHoleTolerance",
                    "actualSlotWidth",
                    "actualSlotHeight",
                    "actualSlotHeightTolerance",
                )
            )
        )
    counter = value.counter
    mismatch(
        fields.get("holeCounterType")
        != ("bore" if isinstance(counter, Counterbore) else "sink" if counter else None)
    )
    mismatch(numeric(fields.get("holeCounterDiameter")) != (counter.diameter if counter else 0))
    mismatch(
        numeric(fields.get("holeCounterDepth"), Units(units.name, 6))
        != (counter.depth if isinstance(counter, Counterbore) else 0)
    )
    mismatch(
        fields.get("holeCounterAngle") != (counter.angle if isinstance(counter, Countersink) else 0)
    )
    mismatch(
        (fields.get("holeCounterFromBottom") is True) != (counter.from_bottom if counter else False)
    )
    pair("holeCounterTolerance", counter.tolerance if counter else Tolerance())
    backdrill = value.backdrill
    expected: tuple[NativeValue, ...] = (
        (
            backdrill.diameter,
            backdrill.symbol.shape,
            backdrill.symbol.characters,
            backdrill.symbol.width,
            backdrill.symbol.height,
        )
        if backdrill
        else (None,) * 5
    )
    for field, wanted in zip(
        (
            "backdrillDiameter",
            "backdrillFigureName",
            "backdrillFigureChar",
            "backdrillFigureWidth",
            "backdrillFigureHeight",
        ),
        expected,
        strict=True,
    ):
        actual_value = fields.get(field)
        mismatch((numeric(actual_value) if isinstance(wanted, Decimal) else actual_value) != wanted)
    multi = value.multidrill
    actual_multi = fields.get("multiDrillData")
    if multi:
        if not isinstance(actual_multi, tuple) or len(actual_multi) != 5:
            raise PlainEDAError(
                "INVALID_NATIVE_MULTIDRILL", "Expected a complete multidrill layout."
            )
        mismatch(
            (
                actual_multi[0],
                actual_multi[1],
                numeric(actual_multi[2]),
                numeric(actual_multi[3]),
                actual_multi[4] is True,
            )
            != (
                multi.rows,
                multi.columns,
                multi.clearance_x,
                multi.clearance_y,
                multi.staggered,
            )
        )
    else:
        mismatch(actual_multi is not None)
