"""Derived comparison angles retain exact values beyond authored number bounds."""

import io
import json
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from decimal import ROUND_DOWN, ROUND_UP, Decimal, localcontext
from fractions import Fraction

from plaineda.application import Context, registry
from plaineda.cli import main
from plaineda.core.comparison import compare
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, canonical_json, dumps, sequence, table
from plaineda.core.geometry import Circle, Ellipse, Point
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.core.values import number
from plaineda.schematic.comparison import state as schematic_state
from plaineda.schematic.model import Page, Schematic
from plaineda.symbol.comparison import collection, normalize_graphic_rows, state, unit_state
from plaineda.symbol.engine import load, write_source
from plaineda.symbol.model import (
    Graphic,
    GraphicGroup,
    Stroke,
    Symbol,
    Unit,
    View,
    data,
    graphic_data,
    graphic_from_data,
    unit_data,
)
from tests.support import temporary_directory

LONG_ANGLE = "-0." + "1234567890" * 12 + "12345678"
BOUNDARY_ANGLES = (
    LONG_ANGLE,
    "-1." + "23456789" * 15 + "2345678" + "e-100",
    "1." + "23456789" * 15 + "2345678" + "e100",
    "-1e100",
    "1e-100",
    "-0e-100",
    "180.000",
)


def scene(graphics, grouped=False):
    view = (
        View("normal", groups=(GraphicGroup("glyph", Point(3, 4), graphics),))
        if grouped
        else View("normal", graphics=graphics)
    )
    return Symbol("part", "Part", (Unit("main", (view,)),))


class SymbolDerivedComparisonTests(unittest.TestCase):
    def test_accepted_coefficient_and_exponent_boundaries_are_exact_in_caller_contexts(self):
        for angle in BOUNDARY_ANGLES:
            for swapped in (False, True):
                geometry = Ellipse(
                    Point("1e100", "1e-100"), 2 if swapped else 5, 5 if swapped else 2, angle
                )
                expected = (Fraction(angle) + (90 if swapped else 0)) % 180
                row = graphic_data(Graphic(geometry))
                for precision in (1, 6, 28, 256):
                    for rounding in (ROUND_DOWN, ROUND_UP):
                        for trapped in (False, True):
                            with (
                                self.subTest(
                                    angle=angle,
                                    swapped=swapped,
                                    precision=precision,
                                    rounding=rounding,
                                    trapped=trapped,
                                ),
                                localcontext() as ctx,
                            ):
                                ctx.prec, ctx.rounding = precision, rounding
                                ctx.Emin, ctx.Emax, ctx.clamp = -3, 3, 1
                                for signal in ctx.traps:
                                    ctx.traps[signal] = trapped
                                ctx.clear_flags()
                                before = ctx.copy()
                                normalized = normalize_graphic_rows((row,))[0]
                                actual = table(normalized.require("geometry")).require("rotation")
                                self.assertIsInstance(actual, str)
                                self.assertEqual(Fraction(actual), expected)
                                self.assertEqual(
                                    normalize_graphic_rows((normalized,)), (normalized,)
                                )
                                canonical_json(normalized)
                                self.assertFalse(any(ctx.flags.values()))
                                self.assertEqual(ctx.traps, before.traps)
                                self.assertEqual(
                                    (ctx.prec, ctx.rounding, ctx.Emin, ctx.Emax, ctx.clamp),
                                    (
                                        before.prec,
                                        before.rounding,
                                        before.Emin,
                                        before.Emax,
                                        before.clamp,
                                    ),
                                )

    def test_internal_angle_text_is_canonical_and_authored_bounds_are_unchanged(self):
        for angle in (LONG_ANGLE, BOUNDARY_ANGLES[1]):
            model = scene((Graphic(Ellipse(Point(0, 0), 5, 2, angle)),))
            row = normalize_graphic_rows((graphic_data(model.units[0].views[0].graphics[0]),))[0]
            rotation = table(row.require("geometry")).require("rotation")
            self.assertGreater(len(Decimal(rotation).as_tuple().digits), 128)
            with self.assertRaises(PlainEDAError):
                number(rotation)
            with self.assertRaises(PlainEDAError):
                canonical_json(Decimal(rotation))
            with self.assertRaises(PlainEDAError):
                graphic_from_data(row)
            canonical_json(state(model))
        for invalid in ("1" * 129, "1e101", "1e-101"):
            with self.subTest(invalid=invalid), self.assertRaises(PlainEDAError):
                Ellipse(Point(0, 0), 5, 2, invalid)
        for angle in ("0", "-0.000", "180", "360.000", "-180"):
            row = normalize_graphic_rows(
                (graphic_data(Graphic(Ellipse(Point(0, 0), 5, 2, angle))),)
            )[0]
            self.assertEqual(table(row.require("geometry")).require("rotation"), "0")

    def test_axis_aliases_circles_and_nearby_physical_mutations(self):
        for grouped in (False, True):
            for first, second in (
                ("89.123456789012345678901234567890", "-0.876543210987654321098765432110"),
                ("45.000", "-45"),
            ):
                left = scene((Graphic(Ellipse(Point(0, 0), 5, 2, first)),), grouped)
                right = scene((Graphic(Ellipse(Point(0, 0), 2, 5, second)),), grouped)
                self.assertEqual(state(left), state(right))
            circle = scene((Graphic(Circle(Point(0, 0), 5)),), grouped)
            for angle in BOUNDARY_ANGLES:
                self.assertEqual(
                    state(circle),
                    state(scene((Graphic(Ellipse(Point(0, 0), 5, 5, angle)),), grouped)),
                )
            original = Graphic(Ellipse(Point(0, 0), 5, 2, LONG_ANGLE))
            mutations = (
                replace(
                    original, geometry=replace(original.geometry, rotation=LONG_ANGLE[:-1] + "9")
                ),
                replace(original, geometry=Ellipse(Point("1e-100", 0), 5, 2, LONG_ANGLE)),
                replace(
                    original,
                    geometry=Ellipse(Point(0, 0), "5.000000000000000000000000001", 2, LONG_ANGLE),
                ),
                replace(original, rotation=90),
                replace(original, at=Point(1, 0)),
                replace(original, color=12),
                replace(original, locked=True),
                replace(original, stroke=Stroke(width=1)),
            )
            for mutation in mutations:
                self.assertTrue(
                    compare(state(scene((original,), grouped)), state(scene((mutation,), grouped)))
                )

    def test_group_order_multiplicity_and_ownership_with_derived_angles(self):
        first = Graphic(Ellipse(Point(0, 0), 5, 2, LONG_ANGLE))
        second = Graphic(Ellipse(Point(1, 0), 5, 2, BOUNDARY_ANGLES[1]))
        groups = (
            GraphicGroup("one", Point(3, 4), (first, second)),
            GraphicGroup("two", Point(5, 6), (second,)),
        )
        model = Symbol("part", "Part", (Unit("main", (View("normal", groups=groups),)),))

        def with_groups(selected):
            return replace(model, units=(Unit("main", (View("normal", groups=selected),)),))

        reordered = tuple(
            replace(g, graphics=tuple(reversed(g.graphics))) for g in reversed(groups)
        )
        self.assertEqual(state(model), state(with_groups(reordered)))
        for variant in (
            (groups[0], groups[1], groups[0]),
            (replace(groups[0], graphics=(first, first, second)), groups[1]),
            (replace(groups[0], graphics=(second,)), replace(groups[1], graphics=(first, second))),
            (replace(groups[0], at=Point(4, 4)), groups[1]),
        ):
            self.assertNotEqual(state(model), state(with_groups(variant)))

    def test_consumers_and_public_source_fixed_points(self):
        model = scene((Graphic(Ellipse(Point(0, 0), 5, 2, LONG_ANGLE)),), True)
        before = dumps(data(model))
        canonical_json(unit_state(unit_data(model.units[0])))
        canonical_json(collection((model,), Table()))
        schematic = Schematic(
            "drawing",
            "Drawing",
            (
                Page(
                    "main",
                    "main",
                    graphics=(Graphic(Ellipse(Point(0, 0), 5, 2, LONG_ANGLE)),),
                    symbols=(model,),
                ),
            ),
            symbols=(replace(model, id="global", name="Global"),),
        )
        canonical_json(schematic_state(schematic))
        with temporary_directory() as root:
            left, right = root / "left/symbol.toml", root / "right/symbol.toml"
            write_source(model, left)
            self.assertEqual(load(left).value, model)
            write_source(load(left).value, right)

            def tree(path):
                return {p.relative_to(path): p.read_bytes() for p in path.rglob("*.toml")}

            self.assertEqual(tree(left.parent), tree(right.parent))
            context = Context(EMPTY_RESOLVER)
            self.assertEqual(registry().diff(left, right, context)[2], ())
            loaded = registry().load(left, context)
            self.assertEqual(loaded.document, data(model))
            canonical_json(loaded.semantic)
            for action in ("validate", "inspect"):
                with redirect_stdout(io.StringIO()) as output:
                    status = main([action, str(left), "--json"])
                self.assertEqual(status, 0, output.getvalue())
                document = json.loads(output.getvalue(), parse_float=Decimal)
                if action == "validate":
                    self.assertTrue(document["valid"])
                else:
                    self.assertEqual(
                        document["units"][0]["views"][0]["groups"][0]["graphics"][0]["geometry"][
                            "rotation"
                        ],
                        Decimal(LONG_ANGLE),
                    )
            changed = scene((Graphic(Ellipse(Point(0, 0), 5, 2, LONG_ANGLE[:-1] + "9")),), True)
            write_source(changed, root / "changed/symbol.toml")
            changes = registry().diff(left, root / "changed/symbol.toml", context)[2]
            self.assertTrue(changes)
            with redirect_stdout(io.StringIO()) as output:
                status = main(["diff", str(left), str(root / "changed/symbol.toml"), "--json"])
            self.assertEqual(status, 2, output.getvalue())
            self.assertFalse(json.loads(output.getvalue())["equivalent"])
            for change in changes:
                canonical_json(change.document())
            for name, selected in (("first", model), ("second", changed)):
                (root / f"{name}.toml").write_text(
                    dumps(unit_data(selected.units[0])), encoding="utf8"
                )
            self.assertTrue(registry().diff(root / "first.toml", root / "second.toml", context)[2])
        self.assertEqual(dumps(data(model)), before)
        view = table(sequence(table(sequence(data(model).require("units"))[0]).require("views"))[0])
        group = table(sequence(view.require("groups"))[0])
        geometry = table(table(sequence(group.require("graphics"))[0]).require("geometry"))
        self.assertIsInstance(geometry.require("rotation"), Decimal)
