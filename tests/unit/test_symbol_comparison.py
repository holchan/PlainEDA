"""Source comparisons preserve group ownership without treating member order as state."""

import io
import json
import unittest
from contextlib import redirect_stdout
from dataclasses import replace

from plaineda.application import Context, registry
from plaineda.cli import main
from plaineda.commands.refactor import prepare
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, load, table
from plaineda.core.geometry import Circle, DrawingLine, DrawingPolyline, Ellipse, Line, Point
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
    Pin,
    Stroke,
    Symbol,
    Unit,
    View,
    unit_data,
)
from tests.support import temporary_directory


def example():
    group = GraphicGroup(
        "glyph",
        Point(20, 30),
        (
            Graphic(Circle(Point(0, 0), 5)),
            Graphic(Ellipse(Point(4, 6), 2, 5, -90)),
            Graphic(DrawingLine(Point(0, 0), Point(4, 8))),
        ),
        (Label("first", Point(1, 2)), Label("second", Point(3, 4))),
    )
    pin = Pin("signal", " SIG ", 0, Point(0, 0), Point(10, 0))
    normal = View("normal", (pin,), groups=(group, replace(group, name="badge")))
    convert = replace(normal, name="convert", pins=(replace(pin, position=5),))
    return Symbol(
        "part",
        "Part",
        (Unit("A", (normal, convert)), Unit("B", (normal, convert))),
        mappings=(
            PhysicalMapping("A", ((0, ""), (5, "PAD5")), "A", ((5, 2),), (0,)),
            PhysicalMapping("B", ((0, "PAD2"), (5, "PAD7")), "B"),
        ),
        aliases=("Other", "Alternative"),
    )


def reversed_members(value):
    return replace(
        value,
        units=tuple(
            replace(
                unit,
                views=tuple(
                    replace(
                        view,
                        groups=tuple(
                            replace(
                                group,
                                graphics=tuple(reversed(group.graphics)),
                                labels=tuple(reversed(group.labels)),
                            )
                            for group in reversed(view.groups)
                        ),
                    )
                    for view in unit.views
                ),
            )
            for unit in value.units
        ),
    )


def changed_group(value, group):
    unit = value.units[0]
    view = unit.views[0]
    return replace(
        value,
        units=(
            replace(unit, views=(replace(view, groups=(group, view.groups[1])), unit.views[1])),
            *value.units[1:],
        ),
    )


def source_tree(root):
    return {path.relative_to(root): path.read_bytes() for path in root.rglob("*.toml")}


class SymbolComparisonTests(unittest.TestCase):
    def test_public_diff_ignores_group_member_order_in_inline_and_multipart_sources(self):
        multipart = example()
        small = replace(
            multipart, units=(Unit("main", (multipart.units[0].views[0],)),), mappings=()
        )
        for model in (small, multipart):
            with self.subTest(units=len(model.units)), temporary_directory() as root:
                left, right = root / "left/symbol.toml", root / "right/symbol.toml"
                changed = reversed_members(model)
                write_source(model, left)
                write_source(changed, right)
                self.assertEqual(load_symbol(left).value, model)
                self.assertEqual(load_symbol(right).value, changed)
                with redirect_stdout(io.StringIO()) as output:
                    status = main(["diff", str(left), str(right), "--json"])
                self.assertEqual(status, 0, output.getvalue())
                self.assertEqual(json.loads(output.getvalue()), {"equivalent": True, "changes": []})

    def test_standalone_normal_convert_and_legacy_units_use_the_same_comparison(self):
        with temporary_directory() as root:
            model = example()
            left, right = root / "left/symbol.toml", root / "right/symbol.toml"
            write_source(model, left)
            changed = reversed_members(model)
            write_source(changed, right)
            context = Context(EMPTY_RESOLVER)
            for a, b in zip(load(left).require("units"), load(right).require("units"), strict=True):
                for field in ("file", "convert_file"):
                    with self.subTest(unit=a.require("id"), representation=field):
                        _, _, changes = registry().diff(
                            left.parent / a.require(field), right.parent / b.require(field), context
                        )
                        self.assertEqual(changes, ())
            legacy_left, legacy_right = root / "legacy-left.toml", root / "legacy-right.toml"
            legacy_left.write_text(dumps(unit_data(model.units[0])), encoding="utf8")
            legacy_right.write_text(dumps(unit_data(changed.units[0])), encoding="utf8")
            self.assertEqual(registry().diff(legacy_left, legacy_right, context)[2], ())

    def test_grouped_geometry_aliases_follow_the_ungrouped_rules(self):
        model = example()
        group = model.units[0].views[0].groups[0]
        circle, ellipse, line = group.graphics
        equivalent = replace(
            group,
            graphics=(
                replace(circle, geometry=Ellipse(Point(0, 0), 5, 5, 270)),
                replace(ellipse, geometry=Ellipse(Point(4, 6), 5, 2, 0)),
                line,
            ),
        )
        self.assertEqual(state(model), state(changed_group(model, equivalent)))
        self.assertNotEqual(model, changed_group(model, equivalent))

    def test_group_normalization_retains_membership_multiplicity_and_presentation(self):
        model = example()
        group = model.units[0].views[0].groups[0]
        graphic, *others = group.graphics
        label, second = group.labels
        variants = (
            replace(group, name="renamed"),
            replace(group, at=Point(21, 30)),
            replace(group, graphics=tuple(others)),
            replace(group, graphics=(*group.graphics, graphic)),
            replace(group, graphics=(*others, replace(graphic, at=Point(1, 0)))),
            replace(group, graphics=(*others, replace(graphic, rotation=90))),
            replace(group, graphics=(*others, replace(graphic, color=12))),
            replace(group, graphics=(*others, replace(graphic, locked=True))),
            replace(group, graphics=(*others, replace(graphic, stroke=Stroke(width=2)))),
            replace(group, graphics=(*others, replace(graphic, stroke=Stroke(style="dash")))),
            replace(group, graphics=(*others, replace(graphic, stroke=Stroke(fill="solid")))),
            replace(group, labels=(second,)),
            replace(group, labels=(*group.labels, label)),
            replace(group, labels=(replace(label, content="edited"), second)),
            replace(group, labels=(replace(label, at=Point(2, 2)), second)),
            replace(group, labels=(replace(label, color=12), second)),
            replace(group, labels=(replace(label, rotation=90), second)),
            replace(group, labels=(replace(label, justification=2), second)),
            replace(group, labels=(replace(label, font=Font(italic=True)), second)),
            replace(group, labels=(replace(label, bounds=(Point(0, 0), Point(8, 8))), second)),
        )
        baseline = state(model)
        for ordinal, variant in enumerate(variants):
            with self.subTest(variant=ordinal):
                self.assertNotEqual(baseline, state(changed_group(model, variant)))
        view = model.units[0].views[0]
        flattened = replace(view, groups=(), graphics=group.graphics * 2, labels=group.labels * 2)
        self.assertNotEqual(
            baseline,
            state(
                replace(
                    model,
                    units=(
                        replace(model.units[0], views=(flattened, model.units[0].views[1])),
                        model.units[1],
                    ),
                )
            ),
        )
        transferred = replace(
            view,
            groups=(
                replace(group, graphics=tuple(others), labels=(second,)),
                replace(
                    view.groups[1],
                    graphics=(*view.groups[1].graphics, graphic),
                    labels=(*view.groups[1].labels, label),
                ),
            ),
        )
        self.assertNotEqual(
            baseline,
            state(
                replace(
                    model,
                    units=(
                        replace(model.units[0], views=(transferred, model.units[0].views[1])),
                        model.units[1],
                    ),
                )
            ),
        )
        duplicate_group = replace(view, groups=(*view.groups, group))
        self.assertNotEqual(
            baseline,
            state(
                replace(
                    model,
                    units=(
                        replace(model.units[0], views=(duplicate_group, model.units[0].views[1])),
                        model.units[1],
                    ),
                )
            ),
        )

    def test_order_inside_a_grouped_path_or_polyline_remains_semantic(self):
        model = example()
        group = model.units[0].views[0].groups[0]
        a, b = Point(0, 0), Point(10, 0)
        for geometry, changed in (
            (DrawingPolyline((a, b, a)), DrawingPolyline((b, a, b))),
            (
                GeometryPath((Line(a, b), Line(b, a))),
                GeometryPath((Line(b, a), Line(a, b))),
            ),
        ):
            with self.subTest(geometry=type(geometry).__name__):
                first = changed_group(model, replace(group, graphics=(Graphic(geometry),)))
                second = changed_group(model, replace(group, graphics=(Graphic(changed),)))
                self.assertNotEqual(state(first), state(second))

    def test_writer_reload_fixed_points_keep_authored_member_order_and_alias_spelling(self):
        with temporary_directory() as root:
            model = reversed_members(example())
            first, second = root / "first/symbol.toml", root / "second/symbol.toml"
            before = state(model)
            write_source(model, first)
            reloaded = load_symbol(first).value
            self.assertEqual(reloaded, model)
            self.assertEqual(state(reloaded), before)
            self.assertEqual(state(model), before)
            write_source(reloaded, second)
            self.assertEqual(source_tree(first.parent), source_tree(second.parent))
            document = load(first.parent / load(first).require("units")[0].require("file"))
            self.assertEqual(document.require("groups")[0].require("name"), "badge")
            self.assertEqual(
                document.require("groups")[0]
                .require("graphics")[-1]
                .require("geometry")
                .require("type"),
                "circle",
            )

    def test_convert_pin_refactor_preserves_groups_shared_normal_and_mapping_positions(self):
        for kind in ("file", "ref"):
            with self.subTest(kind=kind), temporary_directory() as root:
                model = example()
                owner = root / "symbol.toml"
                write_source(model, owner)
                document = load(owner)
                a, b = document.require("units")
                normal = root / a.require("file")
                alternate = root / a.require("convert_file")
                alias = root / "alternate-alias.toml"
                alias.write_text(
                    dumps(
                        Table(
                            tuple(
                                sorted(
                                    ((kind, alternate.relative_to(root).as_posix()), ("id", "A"))
                                )
                            )
                        )
                    ),
                    encoding="utf8",
                )
                a = a.without("file").with_field("ref", normal.relative_to(root).as_posix())
                a = a.with_field("convert_file", alias.name)
                owner.write_text(dumps(document.with_field("units", (a, b))), encoding="utf8")
                before = source_tree(root)
                with self.assertRaises(PlainEDAError) as ambiguous:
                    prepare(owner, "pin", "signal", "renamed", EMPTY_RESOLVER)
                self.assertEqual(ambiguous.exception.diagnostic.code, "REFACTOR_KEY_AMBIGUOUS")
                if kind == "ref":
                    with self.assertRaises(PlainEDAError) as shared:
                        prepare(
                            owner,
                            "pin",
                            "signal",
                            "renamed",
                            EMPTY_RESOLVER,
                            scope="symbol/part/A/convert",
                        )
                    self.assertEqual(shared.exception.diagnostic.code, "REFACTOR_SHARED_SOURCE")
                self.assertEqual(source_tree(root), before)
                plan, validate = prepare(
                    owner,
                    "pin",
                    "signal",
                    "renamed",
                    EMPTY_RESOLVER,
                    scope="symbol/part/A/convert",
                    within=(alternate,) if kind == "ref" else (),
                )
                original = alternate.read_bytes()
                alternate.write_bytes(original + b"\n# Concurrent authored edit\n")
                concurrent = source_tree(root)
                with self.assertRaises(PlainEDAError) as conflict:
                    plan.apply(root / "state", validate)
                self.assertEqual(conflict.exception.diagnostic.code, "INPUT_CHANGED")
                self.assertEqual(source_tree(root), concurrent)
                alternate.write_bytes(original)
                plan.apply(root / "state", validate)
                changed = load_symbol(owner).value
                expected_pin = replace(model.units[0].views[1].pins[0], id="renamed")
                expected_view = replace(model.units[0].views[1], pins=(expected_pin,))
                expected_unit = replace(
                    model.units[0], views=(model.units[0].views[0], expected_view)
                )
                self.assertEqual(changed, replace(model, units=(expected_unit, model.units[1])))
                self.assertEqual(normal.read_bytes(), before[normal.relative_to(root)])
                self.assertEqual(changed.mappings, model.mappings)
                for unit, original in zip(changed.units, model.units, strict=True):
                    for view, previous in zip(unit.views, original.views, strict=True):
                        self.assertEqual(view.groups, previous.groups)

    def test_unknown_group_fields_remain_refused(self):
        with temporary_directory() as root:
            owner = root / "symbol.toml"
            write_source(example(), owner)
            normal = root / load(owner).require("units")[0].require("file")
            document = load(normal)
            groups = document.require("groups")
            group = table(groups[0]).with_field("decorative", True)
            normal.write_text(
                dumps(document.with_field("groups", (group, *groups[1:]))), encoding="utf8"
            )
            with self.assertRaises(PlainEDAError) as caught:
                load_symbol(owner)
            self.assertEqual(caught.exception.diagnostic.code, "UNKNOWN_AUTHORED_FIELD")
