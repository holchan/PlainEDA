"""Manufacturing semantics of a hole, distinct from copper pad artwork."""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, freeze, sequence, table, text
from plaineda.core.values import number


def decimal(row: Table, field: str, default: int = 0) -> Decimal:
    return number(row.get(field, default))


def integer(row: Table, field: str) -> int:
    value = decimal(row, field)
    if value != value.to_integral_value():
        raise PlainEDAError(
            "INVALID_DRILL_INTEGER", "This manufacturing field requires an integer."
        )
    return int(value)


@dataclass(frozen=True)
class Tolerance:
    plus: Decimal = Decimal(0)
    minus: Decimal = Decimal(0)

    def __post_init__(self) -> None:
        if self.plus < 0 or self.minus < 0:
            raise PlainEDAError(
                "INVALID_HOLE_TOLERANCE", "Tolerance magnitudes cannot be negative."
            )

    @classmethod
    def read(cls, row: Table, field: str = "tolerance") -> Tolerance:
        values = sequence(row.get(field, (0, 0)))
        if len(values) != 2:
            raise PlainEDAError("INVALID_HOLE_TOLERANCE", "Use [plus, minus] tolerance magnitudes.")
        return cls(number(values[0]), number(values[1]))


@dataclass(frozen=True)
class DrillSymbol:
    shape: str = "NULL"
    width: Decimal = Decimal(0)
    height: Decimal = Decimal(0)
    characters: str = ""

    def document(self) -> Table:
        values: dict[str, object] = {"shape": self.shape}
        if self.shape != "NULL" or self.width or self.height:
            values.update(width=self.width, height=self.height)
        if self.characters:
            values["characters"] = self.characters
        return table(freeze(values))

    @classmethod
    def read(cls, row: Table) -> DrillSymbol:
        return cls(
            text(row.require("shape")),
            decimal(row, "width"),
            decimal(row, "height"),
            text(row.get("characters", "")),
        )

    def __post_init__(self) -> None:
        if self.shape not in {
            "NULL",
            "CIRCLE",
            "SQUARE",
            "RECTANGLE",
            "OBLONG_X",
            "OBLONG_Y",
            "HEXAGON",
            "HEXAGON_X",
            "HEXAGON_Y",
            "OCTAGON",
            "CROSS",
            "DIAMOND",
            "TRIANGLE",
            "TRIANGLE_1",
        }:
            raise PlainEDAError("INVALID_DRILL_SYMBOL", "Select a defined drill symbol shape.")
        if len(self.characters) > 3 or any(ord(c) < 32 for c in self.characters):
            raise PlainEDAError(
                "INVALID_DRILL_CHARACTERS", "Use at most three printable characters."
            )
        if self.shape == "NULL":
            if self.width < 0 or self.height < 0:
                raise PlainEDAError("INVALID_DRILL_SYMBOL", "Symbol dimensions cannot be negative.")
        elif self.width <= 0 or self.height <= 0:
            raise PlainEDAError("INVALID_DRILL_SYMBOL", "A drill symbol needs positive dimensions.")


def slot_symbol(kind: str, width: Decimal, height: Decimal) -> DrillSymbol:
    """The slot determines its default figure; characters remain independently editable."""
    shape = ("OBLONG_X" if width >= height else "OBLONG_Y") if kind == "OVAL_SLOT" else "RECTANGLE"
    return DrillSymbol(shape, width, height)


@dataclass(frozen=True)
class ActualHole:
    width: Decimal
    height: Decimal
    tolerance: Tolerance
    tolerance_y: Tolerance

    def __post_init__(self) -> None:
        if self.width <= 0 or self.height <= 0:
            raise PlainEDAError("INVALID_ACTUAL_HOLE", "Actual hole dimensions must be positive.")


@dataclass(frozen=True)
class Counterbore:
    diameter: Decimal
    depth: Decimal
    tolerance: Tolerance
    from_bottom: bool

    def __post_init__(self) -> None:
        if self.diameter <= 0 or self.depth <= 0 or type(self.from_bottom) is not bool:
            raise PlainEDAError(
                "INVALID_COUNTER_HOLE", "A counterbore needs a diameter, depth and side."
            )


@dataclass(frozen=True)
class Countersink:
    diameter: Decimal
    angle: int
    tolerance: Tolerance
    from_bottom: bool

    def __post_init__(self) -> None:
        if (
            self.diameter <= 0
            or type(self.angle) is not int
            or not 1 <= self.angle <= 90
            or type(self.from_bottom) is not bool
        ):
            raise PlainEDAError(
                "INVALID_COUNTER_HOLE", "A countersink needs a diameter, angle and side."
            )


type Counter = Counterbore | Countersink


@dataclass(frozen=True)
class Backdrill:
    diameter: Decimal
    symbol: DrillSymbol

    def __post_init__(self) -> None:
        if self.diameter <= 0:
            raise PlainEDAError("INVALID_BACKDRILL", "Backdrill diameter must be positive.")


@dataclass(frozen=True)
class Multidrill:
    rows: int
    columns: int
    clearance_x: Decimal
    clearance_y: Decimal
    staggered: bool

    def __post_init__(self) -> None:
        if (
            type(self.rows) is not int
            or type(self.columns) is not int
            or self.rows < 1
            or self.columns < 1
            or self.rows * self.columns > 10_000
            or self.clearance_x < 0
            or self.clearance_y < 0
            or (self.columns > 1 and self.clearance_x == 0)
            or (self.rows > 1 and self.clearance_y == 0)
            or type(self.staggered) is not bool
        ):
            raise PlainEDAError(
                "INVALID_MULTIDRILL", "Repeated drill positions require positive axis clearances."
            )


@dataclass(frozen=True)
class Manufacturing:
    tool_size: str = ""
    tolerance: Tolerance = Tolerance()
    tolerance_y: Tolerance = Tolerance()
    actual: ActualHole | None = None
    nonstandard: str = ""
    symbol: DrillSymbol | None = None
    counter: Counter | None = None
    backdrill: Backdrill | None = None
    multidrill: Multidrill | None = None

    def document(self, kind: str) -> Table:
        values: dict[str, object] = {}
        if self.tool_size:
            values["tool_size"] = self.tool_size
        if self.nonstandard:
            values["nonstandard"] = self.nonstandard
        for name, tolerance in (("tolerance", self.tolerance), ("tolerance_y", self.tolerance_y)):
            if tolerance != Tolerance():
                values[name] = [tolerance.plus, tolerance.minus]
        if self.actual is not None:
            actual = self.actual
            values["actual"] = {
                **(
                    {"width": actual.width, "height": actual.height}
                    if kind in {"OVAL_SLOT", "RECTANGLE_SLOT"}
                    else {"diameter": actual.width}
                ),
                "tolerance": [actual.tolerance.plus, actual.tolerance.minus],
                **(
                    {"tolerance_y": [actual.tolerance_y.plus, actual.tolerance_y.minus]}
                    if kind in {"OVAL_SLOT", "RECTANGLE_SLOT"}
                    else {}
                ),
            }
        if self.counter is not None:
            counter = self.counter
            values["counter"] = {
                "kind": "BORE" if isinstance(counter, Counterbore) else "SINK",
                "diameter": counter.diameter,
                "tolerance": [counter.tolerance.plus, counter.tolerance.minus],
                "from_bottom": counter.from_bottom,
                **(
                    {"depth": counter.depth}
                    if isinstance(counter, Counterbore)
                    else {"angle": counter.angle}
                ),
            }
        if self.multidrill is not None:
            multi = self.multidrill
            values["multidrill"] = {
                "rows": multi.rows,
                "columns": multi.columns,
                "clearance_x": multi.clearance_x,
                "clearance_y": multi.clearance_y,
                "staggered": multi.staggered,
            }
        result = table(freeze(values))
        if self.symbol is not None and self.symbol != DrillSymbol():
            result = result.with_field("symbol", self.symbol.document())
        if self.backdrill is not None:
            result = result.with_field(
                "backdrill",
                Table((("diameter", self.backdrill.diameter),)).with_field(
                    "symbol", self.backdrill.symbol.document()
                ),
            )
        return result

    def __post_init__(self) -> None:
        if self.nonstandard not in {
            "",
            "LASER_DRILL",
            "PLASMA_DRILL",
            "PUNCH_DRILL",
            "PHOTO_DRILL",
            "COND_INK_DRILL",
            "WET_DRY_DRILL",
            "OTHER_DRILL",
        }:
            raise PlainEDAError("INVALID_DRILL_PROCESS", "Select a defined drill process.")
        if any(ord(c) < 32 for c in self.tool_size):
            raise PlainEDAError("INVALID_DRILL_TOOL", "Use a printable tool identifier.")

    @classmethod
    def read(cls, row: Table, kind: str) -> Manufacturing:
        slot = kind in {"OVAL_SLOT", "RECTANGLE_SLOT"}
        actual = None
        if row.get("actual") is not None:
            data = table(row.require("actual"))
            required = {"width", "height"} if slot else {"diameter"}
            dimensions = {key for key, _ in data.entries} & {"diameter", "width", "height"}
            if dimensions != required or (not slot and data.get("tolerance_y") is not None):
                raise PlainEDAError(
                    "INVALID_ACTUAL_HOLE", "Actual dimensions must match the hole kind."
                )
            width = decimal(data, "width" if slot else "diameter")
            actual = ActualHole(
                width,
                decimal(data, "height") if slot else width,
                Tolerance.read(data),
                Tolerance.read(data, "tolerance_y"),
            )
        counter: Counter | None = None
        if row.get("counter") is not None:
            data = table(row.require("counter"))
            bottom = data.require("from_bottom")
            if not isinstance(bottom, bool):
                raise PlainEDAError("INVALID_COUNTER_ORIENTATION", "Select the counter hole side.")
            if data.require("kind") == "BORE":
                counter = Counterbore(
                    decimal(data, "diameter"), decimal(data, "depth"), Tolerance.read(data), bottom
                )
            else:
                counter = Countersink(
                    decimal(data, "diameter"),
                    integer(data, "angle"),
                    Tolerance.read(data),
                    bottom,
                )
        backdrill = None
        if row.get("backdrill") is not None:
            data = table(row.require("backdrill"))
            backdrill = Backdrill(
                decimal(data, "diameter"), DrillSymbol.read(table(data.require("symbol")))
            )
        multidrill = None
        if row.get("multidrill") is not None:
            data = table(row.require("multidrill"))
            staggered = data.get("staggered", False)
            if not isinstance(staggered, bool):
                raise PlainEDAError("INVALID_MULTIDRILL", "Staggered must be Boolean.")
            multidrill = Multidrill(
                integer(data, "rows"),
                integer(data, "columns"),
                decimal(data, "clearance_x"),
                decimal(data, "clearance_y"),
                staggered,
            )
        result = cls(
            text(row.get("tool_size", "")),
            Tolerance.read(row),
            Tolerance.read(row, "tolerance_y"),
            actual,
            text(row.get("nonstandard", "")),
            DrillSymbol.read(table(row.require("symbol")))
            if row.get("symbol") is not None
            else None,
            counter,
            backdrill,
            multidrill,
        )
        if (
            kind == "NONE"
            and replace(result, tool_size="", tolerance=Tolerance(), symbol=None) != cls()
        ):
            raise PlainEDAError("DRILL_DATA_WITHOUT_HOLE", "Physical hole controls require a hole.")
        if not slot and result.tolerance_y != Tolerance():
            raise PlainEDAError("INVALID_HOLE_TOLERANCE", "Y tolerance applies only to a slot.")
        if slot and (result.nonstandard or counter or backdrill or multidrill):
            raise PlainEDAError(
                "INVALID_SLOT_MANUFACTURING",
                "These manufacturing controls require a circular hole.",
            )
        if kind != "CIRCLE_DRILL" and (result.nonstandard or counter or backdrill or multidrill):
            raise PlainEDAError(
                "INVALID_HOLE_MANUFACTURING",
                "Secondary manufacturing controls require a circular hole.",
            )
        if counter and counter.diameter <= decimal(row, "diameter", 0):
            raise PlainEDAError(
                "INVALID_COUNTER_HOLE", "The counter hole must be wider than the finished hole."
            )
        if backdrill and backdrill.diameter <= decimal(row, "diameter", 0):
            raise PlainEDAError(
                "INVALID_BACKDRILL", "The backdrill must be wider than the finished hole."
            )
        return result
