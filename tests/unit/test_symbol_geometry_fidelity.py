"""Symbol geometry equivalence preserves exact facts under caller Decimal contexts."""

import shutil
import unittest
from dataclasses import FrozenInstanceError, replace
from decimal import (
    ROUND_05UP,
    ROUND_CEILING,
    ROUND_DOWN,
    ROUND_FLOOR,
    ROUND_HALF_DOWN,
    ROUND_HALF_EVEN,
    ROUND_HALF_UP,
    ROUND_UP,
    Decimal,
    localcontext,
)

from plaineda.application import Context, registry
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, load, sequence, table
from plaineda.core.geometry import Circle, Cubic, DrawingPolyline, Ellipse, Point
from plaineda.core.geometry import Path as GeometryPath
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.symbol.comparison import state
from plaineda.symbol.engine import load as load_symbol
from plaineda.symbol.engine import write_source
from plaineda.symbol.model import (
    Font,
    Graphic,
    GraphicGroup,
    Label,
    PhysicalMapping,
    Stroke,
    Symbol,
    Unit,
    View,
    data,
)
from tests.support import temporary_directory


def scene(graphics=(), *, grouped=False, labels=()):
    view = (
        View(
            "normal", groups=(GraphicGroup("glyph", Point("123.456", "-78.901"), graphics, labels),)
        )
        if grouped
        else View("normal", graphics=graphics, labels=labels)
    )
    return Symbol("geometry", "Geometry", (Unit("main", (view,)),))


def source_tree(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*.toml")}


class SymbolGeometryFidelityTests(unittest.TestCase):
    def test_ellipse_axis_equivalence_is_exact_and_context_independent(self):
        center = Point("12345.67890123456789", "-9876.543210987654321")
        cases = (
            ("-45.123456789", True, "44.876543211"),
            ("315.123456789", False, "135.123456789"),
            ("-405.123456789", True, "44.876543211"),
            ("1e100", False, "100"),
            ("-1e100", False, "80"),
            ("-1e-100", False, "179." + "9" * 100),
            ("0", True, "90"),
            ("-270", True, "0"),
        )
        roundings = (
            ROUND_05UP,
            ROUND_CEILING,
            ROUND_DOWN,
            ROUND_FLOOR,
            ROUND_HALF_DOWN,
            ROUND_HALF_EVEN,
            ROUND_HALF_UP,
            ROUND_UP,
        )
        for grouped in (False, True):
            for angle, swapped, canonical in cases:
                left = scene(
                    (
                        Graphic(
                            Ellipse(
                                center,
                                "2.3456" if swapped else "5.6789",
                                "5.6789" if swapped else "2.3456",
                                angle,
                            )
                        ),
                    ),
                    grouped=grouped,
                )
                right = scene(
                    (Graphic(Ellipse(center, "5.6789", "2.3456", canonical)),), grouped=grouped
                )
                expected = state(right)
                before = dumps(data(left))
                for precision in (1, 2, 6, 28, 128):
                    for rounding in roundings:
                        for trapped in (False, True):
                            with (
                                self.subTest(
                                    grouped=grouped,
                                    angle=angle,
                                    precision=precision,
                                    rounding=rounding,
                                    trapped=trapped,
                                ),
                                localcontext() as context,
                            ):
                                context.prec = precision
                                context.rounding = rounding
                                context.Emax, context.Emin, context.clamp = 3, -3, 1
                                for signal in context.traps:
                                    context.traps[signal] = trapped
                                context.clear_flags()
                                settings = context.copy()
                                self.assertEqual(state(left), expected)
                                self.assertEqual(state(right), expected)
                                self.assertFalse(any(context.flags.values()))
                                self.assertEqual(context.prec, settings.prec)
                                self.assertEqual(context.rounding, settings.rounding)
                                self.assertEqual(context.traps, settings.traps)
                                self.assertEqual(
                                    (context.Emax, context.Emin, context.clamp),
                                    (settings.Emax, settings.Emin, settings.clamp),
                                )
                self.assertEqual(dumps(data(left)), before)

    def test_nearby_physical_rotations_do_not_collapse_under_low_precision(self):
        for grouped in (False, True):
            left = scene((Graphic(Ellipse(Point(0, 0), 5, 2, "45.123456789")),), grouped=grouped)
            right = scene((Graphic(Ellipse(Point(0, 0), 5, 2, "45.123456788")),), grouped=grouped)
            for precision in (1, 6, 28):
                with self.subTest(grouped=grouped, precision=precision), localcontext() as context:
                    context.prec = precision
                    context.clear_flags()
                    self.assertNotEqual(state(left), state(right))
                    self.assertFalse(any(context.flags.values()))

    def test_circular_ellipses_ignore_only_axis_rotation(self):
        center = Point("123.456", "-78.901")
        for grouped in (False, True):
            circle = scene((Graphic(Circle(center, "5.123456789")),), grouped=grouped)
            for angle in ("-1e100", "-45.123456789", "270", "1e-100"):
                ellipse = scene(
                    (Graphic(Ellipse(center, "5.123456789", "5.123456789", angle)),),
                    grouped=grouped,
                )
                with self.subTest(grouped=grouped, angle=angle), localcontext() as context:
                    context.prec = 1
                    for signal in context.traps:
                        context.traps[signal] = True
                    context.clear_flags()
                    self.assertEqual(state(circle), state(ellipse))
                    self.assertFalse(any(context.flags.values()))

    def test_independent_graphic_order_preserves_multiplicity_and_all_facts(self):
        graphic = Graphic(Ellipse(Point("123.456", "-78.901"), "5.6789", "2.3456", "12.3456"))
        other = Graphic(Circle(Point(7, 9), 3))
        variants = (
            replace(
                graphic, geometry=replace(graphic.geometry, center=Point("123.457", "-78.901"))
            ),
            replace(graphic, geometry=replace(graphic.geometry, radius_x=Decimal("5.6788"))),
            replace(graphic, geometry=replace(graphic.geometry, radius_y=Decimal("2.3455"))),
            replace(graphic, geometry=replace(graphic.geometry, rotation=Decimal("12.3455"))),
            replace(graphic, at=Point(1, 0)),
            replace(graphic, rotation=90),
            replace(graphic, name="named"),
            replace(graphic, color=12),
            replace(graphic, locked=True),
            replace(graphic, stroke=Stroke(width=2)),
            replace(graphic, stroke=Stroke(style="dash")),
            replace(graphic, stroke=Stroke(fill="solid")),
            replace(graphic, stroke=Stroke(fill="hatched", hatch=2)),
        )
        for grouped in (False, True):
            original = scene((graphic, other, graphic), grouped=grouped)
            expected = state(original)
            self.assertEqual(expected, state(scene((other, graphic, graphic), grouped=grouped)))
            for rows in (
                (graphic, other),
                (graphic, other, graphic, graphic),
                *((changed, other, graphic) for changed in variants),
            ):
                with self.subTest(grouped=grouped, rows=rows):
                    self.assertNotEqual(expected, state(scene(rows, grouped=grouped)))

    def test_labels_sparse_scenes_and_named_group_ownership(self):
        label = Label('literal " text ', Point("3.125", "5.875"))
        other = Label("second", Point(-1, 2))
        for grouped in (False, True):
            original = scene(grouped=grouped, labels=(label, other, label))
            self.assertEqual(
                state(original), state(scene(grouped=grouped, labels=(other, label, label)))
            )
            for changed in (
                replace(label, content="changed"),
                replace(label, at=Point(3, 5)),
                replace(label, rotation=90),
                replace(label, justification=2),
                replace(label, font=Font(italic=True)),
                replace(label, color=12),
                replace(label, bounds=(Point(0, 0), Point(10, 10))),
            ):
                self.assertNotEqual(
                    state(original), state(scene(grouped=grouped, labels=(changed, other, label)))
                )
            for labels in ((label, other), (label, other, label, label)):
                self.assertNotEqual(state(original), state(scene(grouped=grouped, labels=labels)))
        self.assertEqual(state(scene()), state(scene()))
        self.assertNotEqual(state(scene()), state(scene(grouped=True)))
        original = scene((Graphic(Circle(Point(0, 0), 3)),), grouped=True, labels=(label,))
        view = original.units[0].views[0]
        group = view.groups[0]
        for groups in (
            (replace(group, name="renamed"),),
            (replace(group, at=Point(0, 0)),),
            (group, group),
            (replace(group, graphics=()), replace(group, name="other")),
        ):
            changed = replace(original, units=(Unit("main", (replace(view, groups=groups),)),))
            self.assertNotEqual(state(original), state(changed))
        self.assertNotEqual(state(original), state(scene(group.graphics, labels=group.labels)))
        with self.assertRaises(FrozenInstanceError):
            group.name = "mutated"

    def test_multisegment_curves_keep_control_points_and_segment_order(self):
        a, b = Point("1.125", "2.25"), Point("12.5", "8.75")
        first = Cubic(a, Point(3, 7), Point(8, 9), b)
        second = Cubic(b, Point(11, 3), Point(4, 1), a)
        curve = GeometryPath((first, second))
        variants = (
            GeometryPath((second, first)),
            GeometryPath((first, second), closed=True),
            GeometryPath((replace(first, control1=Point("3.001", 7)), second)),
            GeometryPath((first, replace(second, control2=Point("4.001", 1)))),
            GeometryPath((first,)),
            GeometryPath((first, second, first, second)),
        )
        for grouped in (False, True):
            original = scene((Graphic(curve),), grouped=grouped)
            for changed in variants:
                self.assertNotEqual(
                    state(original), state(scene((Graphic(changed),), grouped=grouped))
                )
            polyline = DrawingPolyline((a, b, a, a))
            self.assertNotEqual(
                state(scene((Graphic(polyline),), grouped=grouped)),
                state(scene((Graphic(replace(polyline, points=(a, a, b, a))),), grouped=grouped)),
            )

    def test_relocated_toml_only_writer_reader_fixed_points_and_public_diff(self):
        circle = Graphic(Circle(Point("123.456", "-78.901"), "5.123456789"))
        ellipse = Graphic(Ellipse(Point(5, 9), "2.3456", "5.6789", "-45.123456789"))
        first = Cubic(Point(0, 0), Point(1, 3), Point(4, 5), Point(6, 7))
        second = Cubic(first.end, Point(8, 9), Point(10, 11), Point(12, 13))
        curve = Graphic(GeometryPath((first, second)))
        rows = (circle, ellipse, circle, curve)
        aliases = (
            curve,
            replace(
                circle,
                geometry=Ellipse(
                    circle.geometry.center, "5.123456789", "5.123456789", "-123.456789"
                ),
            ),
            replace(ellipse, geometry=Ellipse(Point(5, 9), "5.6789", "2.3456", "44.876543211")),
            circle,
        )
        for grouped in (False, True):
            small = scene(rows, grouped=grouped, labels=(Label("local", Point(3, 5)),))
            equivalent = scene(aliases, grouped=grouped, labels=(Label("local", Point(3, 5)),))
            for split in (False, True):
                original = small
                changed = equivalent
                if split:
                    original = replace(
                        small,
                        mappings=(PhysicalMapping("main"), PhysicalMapping("empty")),
                        units=(
                            Unit(
                                "main",
                                (
                                    small.units[0].views[0],
                                    replace(small.units[0].views[0], name="convert"),
                                ),
                            ),
                            Unit("empty"),
                        ),
                    )

                    changed = replace(
                        equivalent,
                        mappings=(PhysicalMapping("main"), PhysicalMapping("empty")),
                        units=(
                            Unit(
                                "main",
                                (
                                    equivalent.units[0].views[0],
                                    replace(equivalent.units[0].views[0], name="convert"),
                                ),
                            ),
                            Unit("empty"),
                        ),
                    )
                with self.subTest(grouped=grouped, split=split), temporary_directory() as root:
                    source, alias = root / "source/symbol.toml", root / "alias/symbol.toml"
                    write_source(original, source)
                    write_source(changed, alias)
                    before = source_tree(source.parent)
                    self.assertEqual(load_symbol(source).value, original)
                    self.assertEqual(load_symbol(alias).value, changed)
                    context = Context(EMPTY_RESOLVER)
                    self.assertEqual(registry().diff(source, alias, context)[2], ())
                    relocated = root / "relocated/symbol.toml"
                    shutil.copytree(source.parent, relocated.parent)
                    shutil.rmtree(source.parent)
                    loaded = load_symbol(relocated).value
                    self.assertEqual(loaded, original)
                    self.assertEqual(state(loaded), state(changed))
                    write_source(loaded, root / "second/symbol.toml")
                    self.assertEqual(source_tree(root / "second"), before)
                    self.assertEqual(source_tree(relocated.parent), before)
                    owner = load(relocated)
                    if split:
                        representation = relocated.parent / table(
                            owner.require("units")[0]
                        ).require("file")
                        document = load(representation)
                    else:
                        representation = relocated
                        document = owner
                    selected = document if split else table(sequence(document.require("units"))[0])
                    container = (
                        table(sequence(selected.require("groups"))[0]) if grouped else selected
                    )
                    graphics = sequence(container.require("graphics"))
                    graphic = table(graphics[0])
                    geometry = table(graphic.require("geometry")).with_field("unobserved_axis", 1)
                    container = container.with_field(
                        "graphics", (graphic.with_field("geometry", geometry), *graphics[1:])
                    )
                    selected = selected.with_field("groups", (container,)) if grouped else container
                    document = document.with_field("units", (selected,)) if not split else selected
                    representation.write_text(dumps(document), encoding="utf8")
                    with self.assertRaises(PlainEDAError) as caught:
                        load_symbol(relocated)
                    self.assertEqual(caught.exception.diagnostic.code, "INVALID_GEOMETRY")

    def test_sparse_scenes_preserve_empty_and_label_only_groups_in_source(self):
        label = Label("only text", Point("3.125", "5.875"))
        for grouped in (False, True):
            for labels in ((), (label,)):
                original = scene(grouped=grouped, labels=labels)
                with self.subTest(grouped=grouped, labels=labels), temporary_directory() as root:
                    first, second = root / "first/symbol.toml", root / "second/symbol.toml"
                    write_source(original, first)
                    loaded = load_symbol(first).value
                    self.assertEqual(loaded, original)
                    self.assertEqual(state(loaded), state(original))
                    write_source(loaded, second)
                    self.assertEqual(source_tree(first.parent), source_tree(second.parent))
