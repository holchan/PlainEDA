"""Recognize a legacy figure name only after a complete primitive-boundary proof."""

from dataclasses import dataclass
from decimal import Decimal

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.values import Units
from plaineda.footprint.artwork import Arc, Line, Path, Point
from plaineda.native.allegro.geometry_comparator import verify
from plaineda.native.allegro.observation import NativeValue
from plaineda.native.allegro.pad_outline import read


@dataclass(frozen=True)
class Alias:
    target: str
    field: str
    native: str
    canonical: str
    rule: str = "complete-vertical-oblong-boundary"

    def document(self) -> Table:
        return Table(
            tuple(
                sorted(
                    (
                        ("classification", "CANONICALIZED_EQUIVALENT"),
                        ("target", self.target),
                        ("field", self.field),
                        ("native", self.native),
                        ("canonical", self.canonical),
                        ("rule", self.rule),
                    )
                )
            )
        )


def vertical_oblong(
    width: Decimal,
    height: Decimal,
    offset: Point,
    paths: NativeValue,
    units: Units,
    locator: str,
) -> None:
    if width <= 0 or height <= width or not isinstance(paths, tuple) or len(paths) != 1:
        raise PlainEDAError(
            "NATIVE_PRIMITIVE_ALIAS_UNVERIFIED",
            "A legacy oblong requires its complete vertical boundary.",
            locator,
        )
    radius, distance = width / 2, (height - width) / 2
    upper = Point(offset.x, offset.y + distance)
    lower = Point(offset.x, offset.y - distance)
    right_top = Point(offset.x + radius, upper.y)
    left_top = Point(offset.x - radius, upper.y)
    left_bottom = Point(offset.x - radius, lower.y)
    right_bottom = Point(offset.x + radius, lower.y)
    expected = Path(
        (
            Arc(right_top, left_top, upper, False),
            Line(left_top, left_bottom),
            Arc(left_bottom, right_bottom, lower, False),
            Line(right_bottom, right_top),
        ),
        True,
    )
    # This path comparison is exact: no bounding-box shortcut or wider tolerance.
    verify(expected, read(paths[0], units), units, locator)
