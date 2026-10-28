"""Decode live manufacturing fields to shared hole semantics, then judge all fields."""

from __future__ import annotations

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units
from plaineda.footprint.contacts import Drill
from plaineda.footprint.drilling import (
    ActualHole,
    Backdrill,
    Counter,
    Counterbore,
    Countersink,
    DrillSymbol,
    Manufacturing,
    Multidrill,
    Tolerance,
    slot_symbol,
)
from plaineda.native.allegro.contacts import HOLES, native_point, numeric
from plaineda.native.allegro.drilling import verify
from plaineda.native.allegro.observation import Fields, NativeValue


def text(value: NativeValue) -> str:
    if not isinstance(value, str):
        raise PlainEDAError("INVALID_NATIVE_DRILL_DATA", "A manufacturing string is required.")
    return value


def flag(value: NativeValue) -> bool:
    if value is not True and value is not None:
        raise PlainEDAError("INVALID_NATIVE_DRILL_DATA", "A native Boolean is required.")
    return value is True


def integer(value: NativeValue) -> int:
    if type(value) is not int:
        raise PlainEDAError("INVALID_NATIVE_DRILL_DATA", "A manufacturing integer is required.")
    return value


def read(fields: Fields, units: Units, location: str) -> Drill:
    def pair(name: str, *, optional: bool = False) -> Tolerance:
        value = fields.get(name)
        if value is None and optional:
            return Tolerance()
        if not isinstance(value, tuple) or len(value) != 2:
            raise PlainEDAError("INVALID_NATIVE_DRILL_DATA", "A tolerance pair is required.", name)
        return Tolerance(numeric(value[0], units), numeric(value[1], units))

    kind = next((key for key, value in HOLES.items() if value == fields.get("holeType")), "")
    if not kind:
        raise PlainEDAError("NATIVE_HOLE_KIND_UNAVAILABLE", "Unclassified hole kind.", location)
    if dict(fields.entries).get("drillSize") not in {None, ""}:
        raise PlainEDAError(
            "NATIVE_DRILL_SIZE_UNAVAILABLE",
            "Independent drillSize needs a public construction route.",
            location,
        )
    slot = kind in {"OVAL_SLOT", "RECTANGLE_SLOT"}
    width = numeric(fields.get("drillSizeWidth" if slot else "drillDiameter"), units)
    height = numeric(fields.get("drillSizeHeight"), units) if slot else width
    symbol = DrillSymbol(
        text(fields.get("drillFigureName")),
        numeric(fields.get("drillFigureWidth"), units),
        numeric(fields.get("drillFigureHeight"), units),
        text(fields.get("drillChar")),
    )
    automatic = slot_symbol(kind, width, height) if slot else DrillSymbol()
    symbol = None if symbol == automatic else symbol
    actual = None
    if fields.get("actualHoleDiameter") is not None:
        actual_width = numeric(
            fields.get("actualSlotWidth" if slot else "actualHoleDiameter"), units
        )
        actual_height = numeric(fields.get("actualSlotHeight"), units) if slot else actual_width
        actual = ActualHole(
            actual_width,
            actual_height,
            pair("actualHoleTolerance"),
            pair("actualSlotHeightTolerance", optional=True),
        )
    counter: Counter | None = None
    counter_kind = fields.get("holeCounterType")
    if counter_kind == "bore":
        counter = Counterbore(
            numeric(fields.get("holeCounterDiameter"), units),
            numeric(fields.get("holeCounterDepth"), Units(units.name, 6)),
            pair("holeCounterTolerance"),
            flag(fields.get("holeCounterFromBottom")),
        )
    elif counter_kind == "sink":
        counter = Countersink(
            numeric(fields.get("holeCounterDiameter"), units),
            integer(fields.get("holeCounterAngle")),
            pair("holeCounterTolerance"),
            flag(fields.get("holeCounterFromBottom")),
        )
    elif counter_kind is not None:
        raise PlainEDAError(
            "NATIVE_COUNTER_KIND_UNAVAILABLE", "Unclassified counter hole kind.", location
        )
    backdrill = None
    if fields.get("backdrillDiameter") is not None:
        backdrill = Backdrill(
            numeric(fields.get("backdrillDiameter"), units),
            DrillSymbol(
                text(fields.get("backdrillFigureName")),
                numeric(fields.get("backdrillFigureWidth"), units),
                numeric(fields.get("backdrillFigureHeight"), units),
                text(fields.get("backdrillFigureChar")),
            ),
        )
    multi = None
    values = fields.get("multiDrillData")
    if values is not None:
        if not isinstance(values, tuple) or len(values) != 5:
            raise PlainEDAError(
                "INVALID_NATIVE_MULTIDRILL", "A complete grid is required.", location
            )
        multi = Multidrill(
            integer(values[0]),
            integer(values[1]),
            numeric(values[2], units),
            numeric(values[3], units),
            flag(values[4]),
        )
    result = Drill(
        kind,
        width,
        height,
        "" if kind == "NONE" else text(fields.get("plating")),
        native_point(fields.get("drillOffset"), units),
        Manufacturing(
            text(fields.get("drillToolSize")),
            pair("holeTolerance"),
            pair("holeToleranceY"),
            actual,
            text(fields.get("drillNonStandard"))
            if fields.get("drillNonStandard") is not None
            else "",
            symbol,
            counter,
            backdrill,
            multi,
        ),
    )
    verify(result, fields, units, location)
    return result
