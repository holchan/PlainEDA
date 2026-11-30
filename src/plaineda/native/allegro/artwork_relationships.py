"""Preserve exact void relationships across eligible native radius changes."""

from fractions import Fraction

from plaineda.core.boundaries import strictly_contains, supported
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Circle, Path
from plaineda.footprint.artwork import Entity


def relation(left: Circle | Path, right: Circle | Path) -> str:
    """Classify circles exactly, or strict containment of supported boundaries."""
    if isinstance(left, Circle) and isinstance(right, Circle):
        dx = Fraction(left.center.x) - Fraction(right.center.x)
        dy = Fraction(left.center.y) - Fraction(right.center.y)
        distance = dx * dx + dy * dy
        a, b = Fraction(left.radius), Fraction(right.radius)
        if distance == 0 and a == b:
            return "coincident"
        if distance > (a + b) ** 2:
            return "separate"
        if distance == (a + b) ** 2:
            return "externally tangent"
        if distance == (a - b) ** 2:
            return "internally tangent"
        if distance < (a - b) ** 2:
            return "left contains right" if a > b else "right contains left"
        return "crossing"
    return "strictly contained" if strictly_contains(left, right) else "not strictly contained"


def mismatch(
    left: tuple[Entity, Entity],
    right: tuple[Entity, Entity],
    location: str,
) -> PlainEDAError | None:
    """Return a located refusal only when a changed radius changes a relation."""
    expected_left, actual_left = left
    expected_right, actual_right = right
    changed = tuple(
        (label, expected.geometry, actual.geometry)
        for label, (expected, actual) in (("left", left), ("right", right))
        if isinstance(expected.geometry, Circle)
        and isinstance(actual.geometry, Circle)
        and expected.geometry.radius != actual.geometry.radius
    )
    if not changed:
        return None
    geometries = (
        expected_left.geometry,
        actual_left.geometry,
        expected_right.geometry,
        actual_right.geometry,
    )
    if not all(supported(value) for value in geometries):
        return None
    a, b, c, d = geometries
    before, after = relation(a, c), relation(b, d)
    if before == after:
        return None
    radii = "; ".join(
        f"{label} radius {expected.radius} -> {actual.radius}"
        for label, expected, actual in changed
    )
    return PlainEDAError(
        "NATIVE_VOID_MISMATCH",
        f"Void relationship on {expected_left.layer} changed: {before} -> {after}; {radii}.",
        location,
        "Keep clearance through native save/reopen or use exactly reproduced geometry.",
    )
