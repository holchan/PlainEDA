"""Source-isolated OLB roles, normal text and DEFAULT displays use native save/reopen."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.document import Table, dumps
from plaineda.core.geometry import (
    Cubic,
    DrawingArc,
    DrawingLine,
    DrawingPolyline,
    Ellipse,
    Point,
    Rectangle,
)
from plaineda.core.geometry import (
    Path as GeometryPath,
)
from plaineda.native.capture.port import connect
from plaineda.symbol.engine import build, extract, load_collection, semantic_state, write_source
from plaineda.symbol.model import (
    Display,
    Font,
    Graphic,
    GraphicGroup,
    Label,
    PhysicalMapping,
    Pin,
    Role,
    Stroke,
    Symbol,
    Unit,
    View,
)


@unittest.skipUnless(os.environ.get("PLAINEDA_CAPTURE_TESTS") == "1", "Opt-in Capture test.")
class NativeCaptureSymbolsTests(unittest.TestCase):
    def test_two_cubic_grouped_bezier_chain_survives_reopen_and_source_only_generation_two(self):
        base = os.environ.get(
            "PLAINEDA_NATIVE_TEST_ROOT", str(Path.home() / "Documents/Codex/capture-tests")
        )
        directory = Path(base) / str(uuid4())[:8]
        print(f"Capture two-cubic Bezier chain evidence: {directory}", flush=True)
        source = directory / "authored/symbol.toml"
        source.parent.mkdir(parents=True)
        first = Cubic(Point(0, 0), Point(20, 40), Point(60, 40), Point(80, 0))
        second = Cubic(Point(80, 0), Point(100, -40), Point(140, -40), Point(160, 0))
        geometry = GeometryPath((first, second))
        member = Graphic(geometry)
        symbol = Symbol(
            "grouped-bezier-chain",
            "Grouped Bezier Chain",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            groups=(GraphicGroup("ContinuousCurve", Point(200, 200), (member,)),),
                        ),
                    ),
                ),
            ),
        )
        write_source(symbol, source, directory / "assets")
        expected = semantic_state(load_collection(source).value)
        runtime = connect()
        for generation in (1, 2):
            native = directory / f"generation-{generation}.olb"
            build(source, native, directory / f"state-{generation}", runtime)
            extracted = extract(
                native,
                directory / f"extracted-{generation}",
                directory / f"extract-state-{generation}",
                runtime,
            )
            observed = load_collection(extracted).value
            self.assertEqual(semantic_state(observed), expected)
            (observed_symbol,) = observed.symbols
            (unit,) = observed_symbol.units
            (view,) = unit.views
            (group,) = view.groups
            (observed_member,) = group.graphics
            self.assertEqual(group.name, "ContinuousCurve")
            self.assertEqual(group.at, Point(200, 200))
            self.assertEqual(observed_member.geometry, geometry)
            self.assertEqual(len(observed_member.geometry.segments), 2)
            native.rename(directory / f"unavailable-generation-{generation}.olb")
            source.parent.rename(directory / f"unavailable-source-{generation}")
            source = extracted

    def test_value_if_present_display_survives_two_source_only_generations(self):
        base = os.environ.get(
            "PLAINEDA_NATIVE_TEST_ROOT", str(Path.home() / "Documents/Codex/capture-tests")
        )
        directory = Path(base) / str(uuid4())[:8]
        print(f"Capture conditional display evidence: {directory}", flush=True)
        source = directory / "authored/symbol.toml"
        source.parent.mkdir(parents=True)
        display = Display(
            "PART_NUMBER",
            Point(0, 0),
            mode=4,
            value_if_present=True,
        )
        absent_value_display = Display(
            "OPTIONAL_VALUE",
            Point(10, 0),
            mode=4,
            value_if_present=True,
        )
        symbol = Symbol(
            "conditional-display",
            "Conditional Display",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            properties=Table((("PART_NUMBER", "PN-42"),)),
                            displays=(display, absent_value_display),
                        ),
                    ),
                ),
            ),
        )
        write_source(symbol, source, directory / "assets")
        expected = semantic_state(load_collection(source).value)
        runtime = connect()
        for generation in (1, 2):
            native = directory / f"generation-{generation}.olb"
            build(source, native, directory / f"state-{generation}", runtime)
            extracted = extract(
                native,
                directory / f"extracted-{generation}",
                directory / f"extract-state-{generation}",
                runtime,
            )
            self.assertEqual(semantic_state(load_collection(extracted).value), expected)
            native.rename(directory / f"unavailable-native-{generation}.olb")
            source.parent.rename(directory / f"unavailable-source-{generation}")
            source = extracted

    def test_grouped_bezier_survives_reopen_and_source_only_generation_two(self):
        base = os.environ.get(
            "PLAINEDA_NATIVE_TEST_ROOT", str(Path.home() / "Documents/Codex/capture-tests")
        )
        directory = Path(base) / str(uuid4())[:8]
        print(f"Capture grouped Bezier evidence: {directory}", flush=True)
        source = directory / "authored/symbol.toml"
        source.parent.mkdir(parents=True)
        member = Graphic(
            GeometryPath((Cubic(Point(0, 0), Point(20, 40), Point(60, 40), Point(80, 0)),))
        )
        symbol = Symbol(
            "grouped-bezier",
            "Grouped Bezier",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            groups=(GraphicGroup("Curve", Point(100, 100), (member,)),),
                        ),
                    ),
                ),
            ),
        )
        write_source(symbol, source, directory / "assets")
        expected = semantic_state(load_collection(source).value)
        runtime = connect()
        for generation in (1, 2):
            native = directory / f"generation-{generation}.olb"
            build(source, native, directory / f"state-{generation}", runtime)
            extracted = extract(
                native,
                directory / f"extracted-{generation}",
                directory / f"extract-state-{generation}",
                runtime,
            )
            self.assertEqual(semantic_state(load_collection(extracted).value), expected)
            native.rename(directory / f"unavailable-native-{generation}.olb")
            source.parent.rename(directory / f"unavailable-source-{generation}")
            source = extracted

    def test_grouped_bezier_reopens_in_a_distinct_native_test(self):
        base = os.environ.get(
            "PLAINEDA_NATIVE_TEST_ROOT", str(Path.home() / "Documents/Codex/capture-tests")
        )
        directory = Path(base) / str(uuid4())[:8]
        print(f"Capture grouped Bezier independent reopen evidence: {directory}", flush=True)
        source = directory / "authored/symbol.toml"
        source.parent.mkdir(parents=True)
        member = Graphic(
            GeometryPath((Cubic(Point(0, 0), Point(20, 40), Point(60, 40), Point(80, 0)),))
        )
        symbol = Symbol(
            "grouped-bezier-reopen",
            "Grouped Bezier Reopen",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            groups=(GraphicGroup("Curve", Point(100, 100), (member,)),),
                        ),
                    ),
                ),
            ),
        )
        write_source(symbol, source, directory / "assets")
        expected = semantic_state(load_collection(source).value)
        native = directory / "generation-1.olb"
        runtime = connect()
        build(source, native, directory / "state-1", runtime)
        reopened_source = extract(
            native, directory / "reopened", directory / "reopen-state", runtime
        )
        self.assertEqual(semantic_state(load_collection(reopened_source).value), expected)
        self.assertEqual(
            load_collection(reopened_source).value.symbols[0]
            .units[0]
            .views[0]
            .groups[0]
            .graphics[0]
            .geometry,
            member.geometry,
        )

    def test_grouped_bezier_curve_change_survives_source_only_generation_two(self):
        base = os.environ.get(
            "PLAINEDA_NATIVE_TEST_ROOT", str(Path.home() / "Documents/Codex/capture-tests")
        )
        directory = Path(base) / str(uuid4())[:8]
        print(f"Capture grouped Bezier mutation evidence: {directory}", flush=True)
        source = directory / "authored/symbol.toml"
        source.parent.mkdir(parents=True)
        member = Graphic(
            GeometryPath((Cubic(Point(0, 0), Point(20, 40), Point(60, 40), Point(80, 0)),))
        )
        symbol = Symbol(
            "grouped-bezier-mutation",
            "Grouped Bezier Mutation",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            groups=(GraphicGroup("Curve", Point(100, 100), (member,)),),
                        ),
                    ),
                ),
            ),
        )
        write_source(symbol, source, directory / "assets")
        original_state = semantic_state(load_collection(source).value)
        runtime = connect()

        generation_1 = directory / "generation-1.olb"
        build(source, generation_1, directory / "state-1", runtime)
        extracted_1 = extract(
            generation_1, directory / "extracted-1", directory / "extract-state-1", runtime
        )
        observed_1 = load_collection(extracted_1).value
        self.assertEqual(semantic_state(observed_1), original_state)

        observed_symbol = observed_1.symbols[0]
        (unit,) = observed_symbol.units
        (view,) = unit.views
        (group,) = view.groups
        (observed_member,) = group.graphics
        (curve,) = observed_member.geometry.segments
        changed_curve = replace(curve, control1=Point(23, 41))
        changed_member = replace(
            observed_member, geometry=GeometryPath((changed_curve,))
        )
        changed_group = replace(group, graphics=(changed_member,))
        changed_view = replace(view, groups=(changed_group,))
        changed_unit = replace(unit, views=(changed_view,))
        changed_symbol = replace(observed_symbol, units=(changed_unit,))
        source_2 = directory / "generation-2-source/symbol.toml"
        write_source(changed_symbol, source_2, directory / "generation-2-source/assets")
        expected_2 = semantic_state(load_collection(source_2).value)
        self.assertNotEqual(expected_2, original_state)

        generation_1.rename(directory / "unavailable-generation-1.olb")
        source.parent.rename(directory / "unavailable-authored-source")
        extracted_1.parent.rename(directory / "unavailable-generation-1-source")

        generation_2 = directory / "generation-2.olb"
        build(source_2, generation_2, directory / "state-2", runtime)
        extracted_2 = extract(
            generation_2, directory / "extracted-2", directory / "extract-state-2", runtime
        )
        observed_2 = semantic_state(load_collection(extracted_2).value)
        self.assertEqual(observed_2, expected_2)
        self.assertNotEqual(observed_2, original_state)

    def test_aliases_that_match_other_primary_names_preserve_separate_definitions(self):
        base = os.environ.get(
            "PLAINEDA_NATIVE_TEST_ROOT", str(Path.home() / "Documents/Codex/capture-tests")
        )
        directory = Path(base) / str(uuid4())[:8]
        print(f"Capture alias evidence: {directory}", flush=True)
        sources = directory / "authored"
        sources.mkdir(parents=True)
        references = []
        for index, (name, aliases) in enumerate(
            (
                ("Alpha", ("beta", "gamma", "ordinary-alias")),
                ("Beta", ("alpha",)),
                ("Gamma", ()),
                ("__PlainEDA_alias_stage_0", ()),
            )
        ):
            symbol = Symbol(
                name,
                name,
                (
                    Unit(
                        "main",
                        (
                            View(
                                "normal",
                                (Pin("input", f"PIN-{index}", 0, Point(10, 0), Point(0, 0)),),
                            ),
                        ),
                    ),
                ),
                mappings=(PhysicalMapping("main", ((0, str(index + 1)),)),),
                aliases=aliases,
            )
            path = sources / f"symbol-{index}.toml"
            write_source(symbol, path, sources / "assets")
            references.append(Table((("ref", path.name),)))
        source = sources / "collection.toml"
        source.write_text(
            dumps(
                Table(
                    (
                        ("domain", "symbol"),
                        ("schema", "plaineda/collection/1"),
                        ("symbols", tuple(references)),
                    )
                )
            ),
            encoding="utf-8",
        )
        expected = semantic_state(load_collection(source).value)
        runtime = connect()
        for generation in (1, 2):
            native = directory / f"generation-{generation}.olb"
            build(source, native, directory / f"state-{generation}", runtime)
            source = extract(
                native,
                directory / f"extracted-{generation}",
                directory / f"extract-state-{generation}",
                runtime,
            )
            self.assertEqual(semantic_state(load_collection(source).value), expected)
            native.rename(directory / f"unavailable-{generation}.olb")

    def test_exact_pin_numbers_and_displays_with_italic_fonts_two_generations(self):
        base = os.environ.get(
            "PLAINEDA_NATIVE_TEST_ROOT", str(Path.home() / "Documents/Codex/capture-tests")
        )
        directory = Path(base) / str(uuid4())[:8]
        print(f"Capture pin fields evidence: {directory}", flush=True)
        source = directory / "authored/symbol.toml"
        source.parent.mkdir(parents=True)
        display = Display(
            "FLOAT", Point(20, 10), rotation=90, font=Font(italic=True), color=12, mode=2
        )
        symbol = Symbol(
            "pin-fields",
            "Pin fields",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            (
                                Pin(
                                    "input",
                                    " IN ",
                                    0,
                                    Point(10, 0),
                                    Point(0, 0),
                                    properties=Table((("FLOAT", "UniqueNet"),)),
                                    displays=(
                                        display,
                                        Display("Name", Point(2, 8), font=Font(default=True)),
                                    ),
                                ),
                            ),
                            properties=Table((("PSpiceModelingAppType", "PwlComparator"),)),
                        ),
                        View(
                            "convert",
                            (
                                Pin(
                                    "input",
                                    "ALT",
                                    0,
                                    Point(10, 0),
                                    Point(0, 0),
                                    properties=Table((("FLOAT", "UniqueNet"),)),
                                    displays=(
                                        Display("FLOAT", Point(30, 20), font=Font(default=True)),
                                    ),
                                ),
                            ),
                        ),
                    ),
                ),
            ),
            mappings=(PhysicalMapping("main", ((0, ' "1" '),)),),
        )
        write_source(symbol, source, directory / "assets")
        expected = semantic_state(load_collection(source).value)
        runtime = connect()
        for generation in (1, 2):
            native = directory / f"generation-{generation}.olb"
            build(source, native, directory / f"state-{generation}", runtime)
            source = extract(
                native,
                directory / f"extracted-{generation}",
                directory / f"extract-state-{generation}",
                runtime,
            )
            self.assertEqual(semantic_state(load_collection(source).value), expected)
            native.rename(directory / f"unavailable-{generation}.olb")

    def test_pin_source_keys_and_position_mappings_survive_source_isolated_generations(self):
        base = os.environ.get(
            "PLAINEDA_NATIVE_TEST_ROOT", str(Path.home() / "Documents/Codex/capture-tests")
        )
        directory = Path(base) / str(uuid4())[:8]
        print(f"Capture pin-key evidence: {directory}", flush=True)
        source = directory / "authored/symbol.toml"
        source.parent.mkdir(parents=True)
        symbol = Symbol(
            "pin-keys",
            "Pin keys",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            (
                                Pin("logical-input", "IN", 0, Point(10, 0), Point(0, 0)),
                                Pin("logical-output", "OUT", 3, Point(0, 10), Point(0, 0)),
                            ),
                        ),
                    ),
                ),
            ),
            mappings=(PhysicalMapping("main", ((0, "P1"), (3, "P9"))),),
        )
        write_source(symbol, source, directory / "assets")
        expected = semantic_state(load_collection(source).value)
        runtime = connect()
        for generation in (1, 2):
            native = directory / f"generation-{generation}.olb"
            build(source, native, directory / f"state-{generation}", runtime)
            extracted = extract(
                native,
                directory / f"extracted-{generation}",
                directory / f"extract-state-{generation}",
                runtime,
            )
            self.assertEqual(semantic_state(load_collection(extracted).value), expected)
            native.rename(directory / f"unavailable-native-{generation}.olb")
            source.parent.rename(directory / f"unavailable-source-{generation}")
            source = extracted

    def test_role_definitions_text_and_default_display_two_generations(self):
        base = os.environ.get(
            "PLAINEDA_NATIVE_TEST_ROOT", str(Path.home() / "Documents/Codex/capture-tests")
        )
        directory = Path(base) / str(uuid4())[:8]
        print(f"Capture Symbol evidence: {directory}", flush=True)
        sources = directory / "authored"
        sources.mkdir(parents=True)

        def p(x, y):
            return Point(D(x), D(y))

        references = []
        for role in Role:
            pins = (
                (Pin("pin", " \u00d82 ", 0, p(10, 10), p(0, 10)),)
                if role
                in {
                    Role.NORMAL,
                    Role.GLOBAL,
                    Role.OFFPAGE,
                    Role.PORT,
                }
                else ()
            )
            if role == Role.NORMAL:
                pins += (Pin("not-shared", '"9"', 1, p(10, 30), p(0, 30)),)
            graphics = (Graphic(Rectangle(p(0, 0), p(20, 20))),)
            if role == Role.NORMAL:
                graphics += (Graphic(DrawingLine(p(30, 30), p(30, 30))),)
                graphics += tuple(
                    Graphic(DrawingArc(p(sx, sy), p(ex, ey), (p(x1, y1), p(x2, y2))))
                    for name, x1, y1, x2, y2, sx, sy, ex, ey in (
                        ("elliptic-arc", 0, 0, 20, 10, 20, 5, 10, 10),
                        ("full-arc", 0, 0, 20, 20, 20, 10, 20, 10),
                        ("point-arc", 0, 0, 0, 0, 0, 0, 0, 0),
                        ("flat-arc", 0, 0, 20, 0, 20, 0, 0, 0),
                        ("inverted-frame-arc", 0, 29, 28, 1, 28, 15, 28, 15),
                    )
                )
                graphics += (
                    Graphic(
                        DrawingArc(p(20, 5), p(10, 10), (p(0, 0), p(20, 10)), True),
                    ),
                    Graphic(
                        DrawingPolyline((p(0, 0), p(10, 10), p(20, 0))),
                        Stroke("dash-dot", 2),
                    ),
                    Graphic(
                        DrawingPolyline((p(0, 0), p(10, 10), p(20, 0)), True),
                        Stroke("dot", 3, "hatched", 4),
                    ),
                    Graphic(
                        DrawingPolyline((p(30, 30), p(40, 40))),
                        Stroke("unspecified"),
                    ),
                    Graphic(
                        Rectangle(p(0, 0), p(10, 10)),
                        Stroke("unspecified"),
                    ),
                )
                graphics += tuple(
                    Graphic(
                        DrawingPolyline(points, closed),
                    )
                    for closed in (False, True)
                    for index, points in enumerate(
                        (
                            (),
                            (p(3, 4),),
                            (p(3, 4), p(3, 4)),
                            (p(0, 0), p(10, 10), p(10, 10), p(20, 0)),
                        )
                    )
                )
                graphics += tuple(
                    Graphic(Ellipse(p(40, 40), D(x), D(y)))
                    for name, x, y in (
                        ("flat-ellipse", 10, 0),
                        ("thin-ellipse", 0, 10),
                        ("point-ellipse", 0, 0),
                    )
                )
                graphics += tuple(
                    Graphic(Rectangle(p(0, 0), p(x, y)))
                    for name, x, y in (("zero-height", 1, 0), ("zero-width", 0, 1), ("point", 0, 0))
                )
            view = View(
                "normal",
                pins,
                graphics=graphics,
                labels=(Label("A\u00e7\u00e3o \u00d8", p(0, 20), bounds=(p(0, 20), p(40, 30))),),
                properties=Table(
                    (
                        ("GAIN", "1"),
                        ("INIT", '"0000"'),
                        ("MESSAGE", '"constraint failed"'),
                        ("PSpiceTemplate", " X^@REFDES %1 @MODEL  "),
                        ("}", '{literal "value" [not_a_command] $not_a_variable \\n'),
                    )
                )
                if role == Role.NORMAL
                else Table(),
                value="  Authored value  " if role == Role.NORMAL else "",
                groups=(
                    GraphicGroup(
                        "Hysteresis",
                        p(18, 16),
                        (
                            Graphic(DrawingPolyline((p(4, 8), p(4, 0), p(16, 0)))),
                            Graphic(DrawingPolyline((p(12, 0), p(12, 8), p(0, 8)))),
                        ),
                    ),
                    GraphicGroup("Empty", p(5, 6)),
                )
                if role == Role.NORMAL
                else (),
                displays=(Display("GAIN", p(0, 40), font=Font(default=True), mode=2),)
                if role == Role.NORMAL
                else (),
                bounds=(p(0, 0), p(20, 20)),
            )
            symbol = Symbol(
                str(role),
                f"Plain-{role}",
                (
                    Unit(
                        "main",
                        (
                            view,
                            View(
                                "convert", (Pin("converted", "ALTERNATE", 2, p(10, 10), p(0, 10)),)
                            ),
                        ),
                    )
                    if role == Role.NORMAL
                    else Unit("main", (view,)),
                ),
                role,
                mappings=(PhysicalMapping("main", ((0, "1"), (1, "2"), (2, "3")), excluded=(0,)),)
                if role == Role.NORMAL
                else (),
                aliases=("z-alias", "a-alias") if role == Role.NORMAL else (),
                properties=Table((("Manufacturer", "PlainEDA"), ("PackageNote", "a\u00e7\u00e3o")))
                if role == Role.NORMAL
                else Table(),
            )
            path = sources / (str(role) + ".toml")
            write_source(symbol, path, directory / "assets")
            references.append(Table((("ref", path.name), ("schema", "plaineda/symbol/1"))))
        source = sources / "collection.toml"
        source.write_text(
            dumps(
                Table(
                    (
                        ("defaults", Table()),
                        ("domain", "symbol"),
                        ("schema", "plaineda/collection/1"),
                        ("symbols", tuple(references)),
                    )
                )
            ),
            encoding="utf-8",
        )
        expected = semantic_state(load_collection(source).value)
        runtime = connect()
        for generation in (1, 2):
            native = directory / f"generation-{generation}.olb"
            build(source, native, directory / f"state-{generation}", runtime)
            source = extract(
                native,
                directory / f"extracted-{generation}",
                directory / f"extract-state-{generation}",
                runtime,
            )
            self.assertEqual(semantic_state(load_collection(source).value), expected)
            native.rename(directory / f"unavailable-{generation}.olb")


if __name__ == "__main__":
    unittest.main()
