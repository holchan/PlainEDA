"""Exact interval operations for authored and observed straight electrical spans."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from fractions import Fraction

from plaineda.core.geometry import Point

type Span = tuple[Point, Point]


def overlap(first: Span, second: Span) -> Span | None:
    a, b = first
    c, d = second
    dx, dy = Fraction(b.x) - Fraction(a.x), Fraction(b.y) - Fraction(a.y)
    if dx * (Fraction(c.y) - Fraction(a.y)) != dy * (Fraction(c.x) - Fraction(a.x)) or dx * (
        Fraction(d.y) - Fraction(a.y)
    ) != dy * (Fraction(d.x) - Fraction(a.x)):
        return None
    axis: Callable[[Point], Decimal] = (lambda p: p.x) if dx else (lambda p: p.y)
    a, b = sorted(first, key=axis)
    c, d = sorted(second, key=axis)
    low, high = max((a, c), key=axis), min((b, d), key=axis)
    return (low, high) if axis(low) < axis(high) else None


def merged(spans: tuple[Span, ...]) -> tuple[Span, ...]:
    lines: dict[tuple[Fraction | None, Fraction], list[Span]] = {}
    for a, b in spans:
        if a == b:
            continue
        if a.x == b.x:
            key = None, Fraction(a.x)
        else:
            slope = (Fraction(b.y) - Fraction(a.y)) / (Fraction(b.x) - Fraction(a.x))
            key = slope, Fraction(a.y) - slope * Fraction(a.x)
        lines.setdefault(key, []).append((a, b))
    result: list[Span] = []
    for (slope, _), selected in lines.items():
        axis: Callable[[Point], Decimal] = (lambda p: p.y) if slope is None else (lambda p: p.x)
        ordered = sorted(
            (tuple(sorted(span, key=axis)) for span in selected), key=lambda span: axis(span[0])
        )
        first, last = ordered[0]
        for begin, end in ordered[1:]:
            if axis(begin) > axis(last):
                result.append((first, last))
                first, last = begin, end
            elif axis(end) > axis(last):
                last = end
        result.append((first, last))
    return tuple(sorted(result, key=lambda span: tuple((p.x, p.y) for p in span)))
