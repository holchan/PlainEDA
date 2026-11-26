"""Wire validation preserves exact authored junctions in every Decimal context."""

import itertools
import unittest
from dataclasses import FrozenInstanceError
from decimal import ROUND_CEILING, ROUND_FLOOR, Context, Decimal, Rounded, localcontext
from pathlib import Path
from tempfile import TemporaryDirectory

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Point
from plaineda.schematic.connectivity import compile
from plaineda.schematic.engine import load, write_sources
from plaineda.schematic.model import PAGE_SCHEMA, Page, Schematic, Wire


def p(x: str | int, y: str | int) -> Point:
    return Point(Decimal(x), Decimal(y))


def context_state(context: Context) -> tuple[object, ...]:
    return (
        context.prec,
        context.Emin,
        context.Emax,
        context.rounding,
        context.capitals,
        context.clamp,
        dict(context.traps),
        dict(context.flags),
    )


class WireExactnessTests(unittest.TestCase):
    def test_junction_geometry_and_diagnostics_ignore_ambient_context(self):
        diagonal = (p("100.01", "100.02"), p("200.04", "300.08"))
        middle = p("150.025", "200.05")
        origin = p(0, 0)
        cases = (
            (diagonal, (middle,), True),
            (diagonal[::-1], (middle,), True),
            (diagonal, (diagonal[0], diagonal[1]), True),
            (diagonal, (middle, middle, diagonal[0], middle), True),
            (diagonal, (p("150.025", "200.050000000000000000001"),), False),
            ((origin, p(3, 3)), (p(1, "1.00000000000000000000000000001"),), False),
            ((origin, p(3, 3)), (p(4, 4),), False),
            ((origin, p(3, 3)), (p(-1, -1),), False),
            ((origin, p(3, 3)), (p(1, "1.00000000000000000000000000001"), p(1, 1)), False),
            ((p("1e90", "2e90"), p("3e90", "6e90")), (p("2e90", "4e90"),), True),
            ((origin, p("2e-90", "4e-90")), (p("1e-90", "2e-90"),), True),
            ((origin, p("2e-90", "4e-90")), (p("1e-90", "3e-90"),), False),
            ((p(1, 2), p(5, 2)), (p(3, 2),), True),
            ((p(5, 2), p(1, 2)), (p(3, 2),), True),
            ((p(1, 2), p(5, 2)), (p(3, "2.000000000000000000001"),), False),
            ((p(1, 2), p(5, 2)), (p(6, 2),), False),
            ((p(2, 1), p(2, 5)), (p(2, 3),), True),
            ((p(2, 5), p(2, 1)), (p(2, 3),), True),
            ((p(2, 1), p(2, 5)), (p("2.000000000000000000001", 3),), False),
            ((p(2, 1), p(2, 5)), (p(2, 6),), False),
            ((origin, p(2, 2), p(4, 0)), (p(3, 1), p(2, 2)), True),
            ((origin, p(2, 2), origin), (p(1, 1),), True),
        )
        for precision, restricted, rounding, trapping, clamp in itertools.product(
            (1, 4, 28), (False, True), (ROUND_FLOOR, ROUND_CEILING), (False, True), (0, 1)
        ):
            with localcontext() as context:
                context.prec = precision
                context.Emin, context.Emax = (-3, 3) if restricted else (-999999, 999999)
                context.rounding, context.clamp = rounding, clamp
                for signal in context.traps:
                    context.traps[signal] = trapping
                context.clear_flags()
                before = context_state(context)
                for points, junctions, valid in cases:
                    with self.subTest(
                        precision=precision,
                        restricted=restricted,
                        rounding=rounding,
                        trapping=trapping,
                        clamp=clamp,
                        points=points,
                        junctions=junctions,
                    ):
                        if valid:
                            wire = Wire(points, junctions=junctions)
                            self.assertIs(wire.points, points)
                            self.assertIs(wire.junctions, junctions)
                        else:
                            with self.assertRaises(PlainEDAError) as caught:
                                Wire(points, junctions=junctions)
                            diagnostic = caught.exception.diagnostic
                            self.assertEqual(diagnostic.code, "INVALID_WIRE_JUNCTION")
                            self.assertEqual(
                                diagnostic.message,
                                f"Wire junction {junctions[0]} does not lie on any wire segment.",
                            )
                            self.assertEqual(diagnostic.location, "")
                        self.assertEqual(context_state(context), before)

    def test_degenerate_vertices_keep_their_diagnostic_precedence(self):
        origin = p(0, 0)
        for points in ((), (origin,), (origin, origin), (origin, p(1, 1), p(1, 1))):
            with self.subTest(points=points), localcontext() as context:
                context.prec, context.Emin, context.Emax = 1, -1, 1
                for signal in context.traps:
                    context.traps[signal] = True
                context.clear_flags()
                with self.assertRaises(PlainEDAError) as caught:
                    Wire(points, junctions=(p(7, 8),))
                self.assertEqual(caught.exception.diagnostic.code, "INVALID_WIRE")
                self.assertEqual(
                    str(caught.exception),
                    "An electrical wire requires distinct adjacent vertices.",
                )
                self.assertFalse(any(context.flags.values()))

    def test_validation_preserves_existing_flags_and_immutable_coordinates(self):
        points = (p("100.0100", "100.0200"), p("200.0400", "300.0800"))
        junctions = (p("150.02500", "200.05000"),) * 2
        authored = tuple(
            (point.x.as_tuple(), point.y.as_tuple()) for point in (*points, *junctions)
        )
        with localcontext() as context:
            context.prec, context.Emin, context.Emax = 1, -1, 1
            for signal in context.traps:
                context.traps[signal] = True
            context.clear_flags()
            context.flags[Rounded] = True
            before = context_state(context)
            wire = Wire(points, junctions=junctions)
            self.assertEqual(context_state(context), before)
        self.assertEqual(
            tuple(
                (point.x.as_tuple(), point.y.as_tuple())
                for point in (*wire.points, *wire.junctions)
            ),
            authored,
        )
        with self.assertRaises(FrozenInstanceError):
            wire.__setattr__("junctions", ())

    def test_actual_toml_load_is_exact_without_modifying_source(self):
        for junction, valid in (
            ("150.025, 200.05", True),
            ("100.01, 100.02", True),
            ("150.025, 200.050000000000000000001", False),
        ):
            with TemporaryDirectory() as directory:
                source = Path(directory) / "page.toml"
                authored = (
                    f'schema = "{PAGE_SCHEMA}"\nid = "p"\nname = "Page"\n'
                    "[[wires]]\npoints = [[100.01, 100.02], [200.04, 300.08]]\n"
                    f"junctions = [[{junction}]]\n"
                ).encode()
                source.write_bytes(authored)
                for trapping in (False, True):
                    with (
                        self.subTest(junction=junction, trapping=trapping),
                        localcontext() as context,
                    ):
                        context.prec, context.Emin, context.Emax = 4, -2, 2
                        for signal in context.traps:
                            context.traps[signal] = trapping
                        context.clear_flags()
                        before = context_state(context)
                        if valid:
                            wire = load(source).value.pages[0].wires[0]
                            x, y = junction.split(", ")
                            self.assertEqual(wire.junctions, (p(x, y),))
                            self.assertEqual(
                                wire.points, (p("100.01", "100.02"), p("200.04", "300.08"))
                            )
                        else:
                            with self.assertRaises(PlainEDAError) as caught:
                                load(source)
                            self.assertEqual(
                                caught.exception.diagnostic.code, "INVALID_WIRE_JUNCTION"
                            )
                        self.assertEqual(context_state(context), before)
                    self.assertEqual(source.read_bytes(), authored)

    def test_source_roundtrip_retains_junction_multiplicity_and_topology(self):
        points = (p("100.01", "100.02"), p("200.04", "300.08"))
        junction = p("150.025", "200.05")
        value = Schematic(
            "source",
            "Source",
            (
                Page(
                    "p",
                    "Page",
                    wires=(
                        Wire(points, junctions=(junction, junction, points[0])),
                        Wire((p("150.025", 100), p("150.025", 300))),
                    ),
                ),
            ),
        )
        self.assertEqual(len(compile(value).nets), 1)
        unjoined = Schematic(
            "source",
            "Source",
            (Page("p", "Page", wires=(Wire(points), value.pages[0].wires[1])),),
        )
        self.assertEqual(len(compile(unjoined).nets), 2)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = write_sources(value, root / "first")
            original = {
                path.relative_to(root / "first"): path.read_bytes()
                for path in (root / "first").rglob("*")
                if path.is_file()
            }
            with localcontext() as context:
                context.prec, context.Emin, context.Emax = 1, -1, 1
                for signal in context.traps:
                    context.traps[signal] = True
                context.clear_flags()
                decoded = load(source).value
                self.assertEqual(decoded, value)
                self.assertEqual(compile(decoded), compile(value))
                self.assertFalse(any(context.flags.values()))
            write_sources(decoded, root / "relocated")
            self.assertEqual(
                original,
                {
                    path.relative_to(root / "relocated"): path.read_bytes()
                    for path in (root / "relocated").rglob("*")
                    if path.is_file()
                },
            )
            self.assertEqual(
                original,
                {
                    path.relative_to(root / "first"): path.read_bytes()
                    for path in (root / "first").rglob("*")
                    if path.is_file()
                },
            )
