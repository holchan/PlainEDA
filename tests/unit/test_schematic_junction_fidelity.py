"""Exact electrical contacts survive subdivision, source relocation and numeric contexts."""

import itertools
import unittest
from dataclasses import replace
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, localcontext
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Point
from plaineda.schematic.connectivity import compile, contains, split_wires, transform
from plaineda.schematic.engine import load, write_sources
from plaineda.schematic.model import (
    Alias,
    BusEntry,
    Connection,
    ConnectionRole,
    Instance,
    Page,
    Scene,
    Schematic,
    Wire,
)
from plaineda.schematic.spans import merged, overlap
from plaineda.symbol.model import Pin, Role, Symbol, Unit, View


def p(x: int | str, y: int | str) -> Point:
    return Point(Decimal(x), Decimal(y))


def scene(wires: tuple[Wire, ...]) -> Schematic:
    return Schematic("junctions", "Junctions", (Page("p", "Page", wires=wires),))


def on_path(wire: Wire, point: Point) -> bool:
    px, py = Fraction(point.x), Fraction(point.y)
    for a, b in itertools.pairwise(wire.points):
        ax, ay, bx, by = map(Fraction, (a.x, a.y, b.x, b.y))
        if ax == bx:
            if px == ax and min(ay, by) <= py <= max(ay, by):
                return True
        else:
            t = (px - ax) / (bx - ax)
            if 0 <= t <= 1 and py == ay + t * (by - ay):
                return True
    return False


def wire_groups(value: Schematic) -> set[frozenset[str]]:
    return {frozenset(net.names) for net in compile(value).nets if net.wires}


class SchematicJunctionFidelityTests(unittest.TestCase):
    def test_fraction_oracle_for_endpoint_crossing_overlap_and_reversal(self):
        paths = (
            (p(100, 200), p(500, 200)),
            (p(300, 100), p(300, 400)),
            (p(300, 200), p(300, 400)),
            (p(200, 200), p(400, 200)),
            (p(200, 100), p(400, 300)),
            (p(100, 100), p(300, 200), p(500, 100)),
            (p(100, 500), p(500, 500)),
        )
        for first, second in itertools.combinations_with_replacement(paths, 2):
            for reverse, bus in itertools.product((False, True), repeat=2):
                left = Wire(first, bus=bus, name="A[1..0]" if bus else "A")
                right = Wire(
                    second[::-1] if reverse else second, bus=bus, name="B[1..0]" if bus else "B"
                )
                joined = any(on_path(right, q) for q in (first[0], first[-1])) or any(
                    on_path(left, q) for q in (right.points[0], right.points[-1])
                )
                must_refuse = not joined and (
                    any(on_path(right, q) for q in first[1:-1])
                    or any(on_path(left, q) for q in right.points[1:-1])
                )
                value = scene((left, right))
                with self.subTest(first=first, second=second, reverse=reverse, bus=bus):
                    self.assertEqual(
                        sum(bool(n.wires) for n in compile(value).nets), 1 if joined else 2
                    )
                    try:
                        divided = split_wires(value.pages[0], ())
                    except PlainEDAError as error:
                        self.assertTrue(must_refuse)
                        self.assertEqual(
                            error.diagnostic.code, "CAPTURE_UNJUNCTIONED_CROSSING_UNSUPPORTED"
                        )
                    else:
                        self.assertFalse(must_refuse)
                        self.assertEqual(wire_groups(value), wire_groups(scene(divided)))
                        self.assertEqual(split_wires(Page("p", "Page", wires=divided), ()), divided)

    def test_three_way_junction_and_unmarked_crossing_controls(self):
        horizontal = Wire((p(100, 200), p(500, 200)), name="A")
        vertical = Wire((p(300, 100), p(300, 400)), name="B")
        branch = Wire((p(300, 200), p(400, 300)), name="C")
        for wires, count in (
            ((horizontal, vertical), 2),
            ((replace(horizontal, junctions=(p(300, 200),)), vertical), 1),
            ((horizontal, vertical, branch), 1),
            ((horizontal, replace(vertical, bus=True, name="B[1..0]")), 2),
        ):
            value = scene(wires)
            self.assertEqual(sum(bool(n.wires) for n in compile(value).nets), count)
            self.assertEqual(
                wire_groups(value), wire_groups(scene(split_wires(value.pages[0], ())))
            )

    def test_exact_span_oracle_with_repeated_reversed_and_overlapping_intervals(self):
        for dx, dy in ((30, -3), (30, 0), (30, 2), (0, 30)):
            points = tuple(p(100 + dx * i, 200 + dy * i) for i in range(5))
            intervals = tuple(itertools.combinations(range(5), 2))
            for (a, b), (c, d) in itertools.product(intervals, repeat=2):
                for reverse in (False, True):
                    first = (points[a], points[b])
                    second = (points[d], points[c]) if reverse else (points[c], points[d])
                    occupied = set(range(a, b)) & set(range(c, d))
                    expected = (
                        (points[min(occupied)], points[max(occupied) + 1]) if occupied else None
                    )
                    self.assertEqual(overlap(first, second), expected)
                    result = merged((first, second, first[::-1]))
                    actual = {
                        i
                        for i in range(4)
                        if any(
                            on_path(
                                Wire((x, y)),
                                Point(
                                    Decimal(200 + dx * (2 * i + 1)) / 2,
                                    Decimal(400 + dy * (2 * i + 1)) / 2,
                                ),
                            )
                            for x, y in result
                        )
                    }
                    self.assertEqual(actual, set(range(a, b)) | set(range(c, d)))

    def test_fraction_containment_oracle_under_trapping_contexts(self):
        wire = Wire((p("100.01", "100.02"), p("200.04", "300.08")))
        candidates = (
            p("150.025", "200.05"),
            p("150.025", "200.050000000000000000001"),
            p("100.01", "100.02"),
            p("50", "0"),
        )
        for precision in (2, 7, 28):
            with localcontext() as context:
                context.prec = precision
                for signal in context.traps:
                    context.traps[signal] = True
                context.clear_flags()
                for candidate in candidates:
                    self.assertEqual(contains(*wire.points, candidate), on_path(wire, candidate))
                self.assertFalse(any(context.flags.values()))

    def test_placed_terminals_ignore_decimal_precision_exponents_and_traps(self):
        bounds = (p(-20, -30), p(80, 170))
        hotspot = p("12.5", "25.125")
        anchor = p(10000, 20000)
        unit = Unit("main", (View("normal", (Pin("p", "P", 0, hotspot, hotspot),), bounds=bounds),))
        # Independent affine matrices encode the eight Capture orientations.
        matrices = (
            (1, 0, 0, 1, 0, 0),
            (0, 1, -1, 0, 0, 100),
            (-1, 0, 0, -1, 100, 200),
            (0, -1, 1, 0, 200, 0),
        )
        for mirror, rotation in itertools.product((False, True), (0, 90, 180, 270)):
            a, b, c, d, tx, ty = matrices[rotation // 90]
            x, y = Fraction(hotspot.x), Fraction(hotspot.y)
            if mirror:
                x = 100 - x
            expected_x = Fraction(anchor.x) + a * x + b * y + tx
            expected_y = Fraction(anchor.y) + c * x + d * y + ty
            expected = Point(
                Decimal(expected_x.numerator) / Decimal(expected_x.denominator),
                Decimal(expected_y.numerator) / Decimal(expected_y.denominator),
            )
            instance = Instance("U1", unit, "main", anchor, rotation=rotation, mirror=mirror)
            value = Schematic(
                "placed",
                "Placed",
                (Page("p", "Page", (instance,), (Wire((expected, p(11000, 21000))),)),),
            )
            for precision, emax, emin, rounding in itertools.product(
                (2, 7, 28), (3, 999999), (-2, -999999), (ROUND_FLOOR, ROUND_CEILING)
            ):
                with (
                    self.subTest(
                        mirror=mirror,
                        rotation=rotation,
                        precision=precision,
                        emax=emax,
                        emin=emin,
                        rounding=rounding,
                    ),
                    localcontext() as context,
                ):
                    context.prec, context.Emax, context.Emin = precision, emax, emin
                    context.rounding = rounding
                    for signal in context.traps:
                        context.traps[signal] = True
                    context.clear_flags()
                    self.assertEqual(transform(hotspot, anchor, rotation, mirror, bounds), expected)
                    result = compile(value)
                    self.assertEqual(result.nets[0].pins[0].at, expected)
                    self.assertEqual(len(result.nets), 1)
                    self.assertEqual(len(split_wires(value.pages[0], ())), 1)
                    self.assertFalse(any(context.flags.values()))
            with TemporaryDirectory() as directory:
                first = write_sources(value, Path(directory) / "first")
                decoded = load(first).value
                second = write_sources(decoded, Path(directory) / "relocated")
                self.assertEqual(compile(value), compile(decoded))
                self.assertEqual(
                    {
                        path.relative_to(first.parent): path.read_bytes()
                        for path in first.parent.rglob("*.toml")
                    },
                    {
                        path.relative_to(second.parent): path.read_bytes()
                        for path in second.parent.rglob("*.toml")
                    },
                )
        with self.assertRaises(PlainEDAError) as caught:
            transform(hotspot, anchor, 45)
        self.assertEqual(caught.exception.diagnostic.code, "INVALID_ROTATION")

    def test_local_and_global_owners_do_not_join_independent_scenes(self):
        unit = Unit("main", (View("normal", (Pin("p", "P", 0, p(0, 0), p(0, 0)),)),))
        connector = Symbol("global", "Global", (unit,), role=Role.GLOBAL)
        pages = tuple(
            Page(key, key, wires=(Wire((p(100, 100), p(200, 100)), name="NET"),))
            for key in ("one", "two", "three")
        )
        value = Schematic(
            "owners",
            "Owners",
            pages,
            symbols=(connector,),
            scenes=(Scene("main", ("one", "two")), Scene("other", ("three",))),
        )
        self.assertEqual(len(compile(value).nets), 3)
        connected = tuple(
            replace(
                page, connections=(Connection(ConnectionRole.GLOBAL, "NET", "global", p(100, 100)),)
            )
            for page in pages
        )
        result = compile(replace(value, pages=connected))
        self.assertEqual(
            {frozenset(page for page, _ in net.wires) for net in result.nets},
            {frozenset(("one", "two")), frozenset(("three",))},
        )

    def test_bus_tap_ordered_alias_constraints_and_source_fixed_points(self):
        bus = Wire(
            (p(100, 100), p(500, 100)),
            bus=True,
            name="D[1..0]",
            aliases=(Alias("Q[0..1]", p(100, 50)),),
        )
        scalar = Wire((p(310, 110), p(310, 300)), name="D0", aliases=(Alias("Q1", p(400, 300)),))
        value = replace(
            scene((bus, scalar)),
            pages=(
                Page(
                    "p",
                    "Page",
                    wires=(bus, scalar),
                    bus_entries=(BusEntry(p(300, 100), p(310, 110)),),
                ),
            ),
        )
        original = compile(value)
        scalar_net = next(net for net in original.nets if "D0" in net.names)
        self.assertIn("Q1", scalar_net.names)
        self.assertNotIn("D1", scalar_net.names)
        bad = replace(scalar, aliases=(Alias("Q0", p(400, 300)),))
        with self.assertRaises(PlainEDAError) as caught:
            compile(replace(value, pages=(replace(value.pages[0], wires=(bus, bad)),)))
        self.assertEqual(caught.exception.diagnostic.code, "BUS_MEMBER_AMBIGUOUS")
        for candidate in (
            value,
            replace(value, pages=(replace(value.pages[0], wires=split_wires(value.pages[0], ())),)),
        ):
            with TemporaryDirectory() as directory:
                first = write_sources(candidate, Path(directory) / "first")
                decoded = load(first).value
                second = write_sources(decoded, Path(directory) / "relocated")
                self.assertEqual(compile(candidate), compile(decoded))
                self.assertEqual(
                    {
                        path.relative_to(first.parent): path.read_bytes()
                        for path in first.parent.rglob("*.toml")
                    },
                    {
                        path.relative_to(second.parent): path.read_bytes()
                        for path in second.parent.rglob("*.toml")
                    },
                )
