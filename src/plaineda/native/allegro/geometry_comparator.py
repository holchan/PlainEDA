"""Judge observed geometry and report bounded native circle scalar roundoff."""

import math
from dataclasses import dataclass
from decimal import Decimal, localcontext

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, equal
from plaineda.core.geometry import Path, geometry_data, stroke_path
from plaineda.core.values import Units
from plaineda.footprint.artwork import Circle, Geometry, geometry_witness_data


@dataclass(frozen=True)
class Normalization:
    identity: str
    source: Decimal | str
    persisted: Decimal | str
    bound: Decimal | None
    field: str = "geometry.radius"
    method: str = ""

    def document(self) -> Table:
        result = Table(
            tuple(
                sorted(
                    (
                        ("classification", "CANONICALIZED_EQUIVALENT"),
                        ("identity", self.identity),
                        ("field", self.field),
                        ("source", self.source),
                        ("persisted", self.persisted),
                    )
                )
            )
        )
        if self.bound is not None:
            result = result.with_field("bound", self.bound)
        if self.method:
            result = result.with_field("method", self.method)
        return result


def verify(
    expected: Geometry,
    actual: Geometry,
    units: Units,
    identity: str,
    *,
    expected_widths: tuple[Decimal, ...] = (),
    actual_widths: tuple[Decimal, ...] = (),
) -> Normalization | None:
    def witness(
        geometry: Geometry, widths: tuple[Decimal, ...]
    ) -> tuple[Table, tuple[Decimal, ...]]:
        if widths and isinstance(geometry, Path):
            path, effective = stroke_path(geometry, widths)
            return geometry_data(path), effective
        return geometry_witness_data(geometry), ()

    if equal(witness(expected, expected_widths), witness(actual, actual_widths)):
        return None
    if (
        isinstance(expected, Circle)
        and isinstance(actual, Circle)
        and expected.center == actual.center
    ):
        # Circle constructors translate a binary64 center and radius into
        # native coordinates. Two ULPs at that coordinate scale bound the
        # observed translation/subtraction roundoff, independently of DBU.
        # Do not widen this to center edits, arc endpoints or widths.
        with localcontext() as context:
            context.prec = 240
            scale = max(
                abs(expected.center.x), abs(expected.center.y), expected.radius, actual.radius
            )
            bound = Decimal.from_float(math.ulp(float(scale))) * 2
            if bound < units.quantum / 2 and abs(expected.radius - actual.radius) <= bound:
                return Normalization(identity, expected.radius, actual.radius, bound)
    raise PlainEDAError(
        "NATIVE_GEOMETRY_MISMATCH", "Reopened geometry differs from canonical source.", identity
    )
