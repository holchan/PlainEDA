"""Compact Capture save/reopen gates use only declared sources after relocation."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.document import Table
from plaineda.core.geometry import DrawingArc, DrawingLine, DrawingPolyline, Ellipse, Point
from plaineda.native.capture.port import connect
from plaineda.native.capture.semantics import schematic_state
from plaineda.native.capture.topology import observe
from plaineda.schematic.engine import build, extract, load, write_sources
from plaineda.schematic.model import (
    Alias,
    BusEntry,
    Connection,
    ConnectionRole,
    Instance,
    OccurrenceOverride,
    Page,
    PinOverride,
    Scene,
    Schematic,
    TerminalOccurrenceOverride,
    Wire,
)
from plaineda.symbol.images import Bitmap, Image
from plaineda.symbol.model import (
    Display,
    Font,
    Graphic,
    GraphicGroup,
    Label,
    PhysicalMapping,
    Pin,
    Role,
    Symbol,
    Unit,
    View,
)
from tests.fixtures.capture_global_scope import scenario
from tests.fixtures.capture_images import native_bitmap


@unittest.skipUnless(os.environ.get("PLAINEDA_CAPTURE_TESTS") == "1", "Opt-in Capture test.")
class NativeCaptureScenesTests(unittest.TestCase):
    def test_bus_endpoint_at_scalar_crossing_preserves_three_native_groups(self):
        center = Point(200, 200)
        horizontal = Wire(
            (Point(100, 200), Point(300, 200)),
            aliases=(Alias("HORIZONTAL", Point(100, 200)),),
        )
        vertical = Wire(
            (Point(200, 100), Point(200, 300)),
            aliases=(Alias("VERTICAL", Point(200, 100)),),
        )
        bus = Wire(
            (center, Point(300, 300)),
            bus=True,
            aliases=(Alias("DATA[1..0]", center),),
        )
        value = Schematic(
            "mixed-crossing",
            "Mixed crossing",
            (Page("page", "Page", wires=(horizontal, vertical, bus)),),
        )
        evidence = Path(
            os.environ.get(
                "PLAINEDA_NATIVE_TEST_ROOT", str(Path.home() / "Documents/Codex/capture-tests")
            )
        )
        directory = evidence / f"crossing-{uuid4().hex[:8]}"
        print(f"Capture wire crossing evidence: {directory}", flush=True)
        source = write_sources(value, directory / "authored")
        runtime = connect()

        for generation in (1, 2):
            native = directory / f"g{generation}.dsn"
            build(source, native, directory / f"build{generation}", runtime)
            facts = observe(native, runtime.runtime, directory / f"reopen{generation}")
            scalar_groups = {wire.group for wire in facts.wires if not wire.bus}
            bus_groups = {wire.group for wire in facts.wires if wire.bus}
            self.assertEqual(len(scalar_groups), 2)
            self.assertEqual(len(bus_groups), 1)
            self.assertTrue(scalar_groups.isdisjoint(bus_groups))
            self.assertEqual(
                {wire.effective_name for wire in facts.wires if not wire.bus},
                {"HORIZONTAL", "VERTICAL"},
            )

            extracted = extract(
                native,
                directory / f"source{generation}",
                directory / f"extract{generation}",
                runtime,
            )
            actual = load(extracted).value
            self.assertEqual(schematic_state(actual, expected=value), schematic_state(value))
            native.rename(directory / f"retired{generation}.dsn")
            source.parent.rename(directory / f"retired-source{generation}")
            source = extracted

    def test_page_text_generated_and_explicit_bounds_two_generations(self):
        value = Schematic(
            "text-bounds",
            "Text bounds",
            (
                Page(
                    "page",
                    "Page",
                    labels=(
                        Label("Automatic text layout", Point(50, 60)),
                        Label(
                            "Explicit text layout",
                            Point(50, 100),
                            bounds=(Point(50, 100), Point(200, 120)),
                        ),
                    ),
                ),
            ),
        )
        evidence = Path(
            os.environ.get(
                "PLAINEDA_NATIVE_TEST_ROOT", str(Path.home() / "Documents/Codex/capture-tests")
            )
        )
        directory = evidence / str(uuid4())[:8]
        print(f"Capture generated Page text evidence: {directory}", flush=True)
        runtime = connect()
        source = write_sources(value, directory / "authored")
        for generation in (1, 2):
            native = directory / f"generation-{generation}.dsn"
            build(source, native, directory / f"state-{generation}", runtime)
            extracted = extract(
                native,
                directory / f"extracted-{generation}",
                directory / f"extract-state-{generation}",
                runtime,
            )
            actual = load(extracted).value
            self.assertEqual(schematic_state(value), schematic_state(actual, expected=value))
            self.assertEqual(actual.pages[0].labels[1].bounds, value.pages[0].labels[1].bounds)
            self.assertIsNotNone(actual.pages[0].labels[0].bounds)
            native.rename(directory / f"unavailable-{generation}.dsn")
            source.parent.rename(directory / f"unavailable-source-{generation}")
            source, value = extracted, actual

    def test_hierarchical_ports_and_offpage_isolate_global_flat_nets(self):
        for value in (
            scenario(second_page=True),
            scenario(name="VDD"),
            scenario(ConnectionRole.OFFPAGE),
        ):
            with self.subTest(connector=value.pages[1].connections[-1].role):
                self.two_generations(value)

    def test_page_exact_text_and_grid_label_widths_two_generations(self):
        self.two_generations(
            Schematic(
                "exact-page-fields",
                "Exact Page fields",
                (
                    Page(
                        "page",
                        "  Page  ",
                        labels=(
                            Label(
                                "  Layer:    ",
                                Point(50, 60),
                                bounds=(Point(50, 60), Point(100, 80)),
                            ),
                            Label(
                                "First line\r\nSecond line\r\n",
                                Point(50, 90),
                                bounds=(Point(50, 90), Point(150, 110)),
                            ),
                            Label(
                                "__PlainEDA_page_text_0__",
                                Point(50, 120),
                                bounds=(Point(50, 120), Point(150, 140)),
                            ),
                        ),
                        settings=Table((("horizontal_width", 10), ("vertical_width", 12))),
                    ),
                ),
            )
        )

    def test_page_bitmap_instances_preserve_external_bytes_placement_and_bounds(self):
        first = Image(Point(30, 40), (Point(30, 40), Point(60, 80)), Bitmap.decode(native_bitmap()))
        second = Image(
            Point(92, 45),
            (Point(92, 45), Point(140, 100)),
            Bitmap.decode(native_bitmap(0, 0, 255)),
        )
        self.two_generations(
            Schematic("images", "Page images", (Page("page", "Page", images=(first, second)),))
        )

    def test_cached_definition_properties_shared_pins_and_degenerate_drawings(self):
        view = View(
            "normal",
            (Pin("p", " PIN ", 0, Point(10, 0), Point(0, 0)),),
            properties=Table((("ViewNote", "  view-owned  "),)),
            groups=(
                GraphicGroup(
                    "Cached glyph",
                    Point(20, 30),
                    (Graphic(DrawingPolyline((Point(0, 0), Point(5, 8), Point(10, 0)))),),
                ),
            ),
        )
        symbol = Symbol(
            "definition",
            "Definition",
            (
                Unit(
                    "main",
                    (
                        view,
                        View("convert", (Pin("converted", "ALT", 2, Point(10, 0), Point(0, 0)),)),
                    ),
                ),
            ),
            mappings=(PhysicalMapping("main", ((0, "1"), (2, "3")), excluded=(0,)),),
            properties=Table((("DefinitionNote", "definition-owned"),)),
        )
        page = Page(
            "p",
            "Page",
            (
                Instance("U1", symbol.id, "main", Point(100, 100)),
                Instance("U2", symbol.id, "main", Point(200, 100), view="convert"),
            ),
            graphics=(
                Graphic(DrawingLine(Point(200, 200), Point(200, 200))),
                Graphic(Ellipse(Point(200, 300), D(10), D(0))),
                Graphic(
                    DrawingArc(Point(20, 5), Point(10, 10), (Point(0, 0), Point(20, 10))),
                    at=Point(400, 300),
                    rotation=90,
                    color=7,
                    locked=True,
                ),
                Graphic(
                    DrawingArc(Point(20, 10), Point(20, 10), (Point(0, 0), Point(20, 20))),
                    at=Point(500, 300),
                ),
                Graphic(
                    DrawingPolyline((Point(0, 0), Point(10, 10), Point(10, 10), Point(20, 0))),
                    at=Point(600, 300),
                ),
                Graphic(
                    DrawingLine(Point(0, 0), Point(20, 10)),
                    at=Point(300, 300),
                    rotation=90,
                    color=7,
                    locked=True,
                ),
            ),
        )
        self.two_generations(Schematic("s", "Fields", (page,), (symbol,)))

    def test_pwl_comparator_pin_presentation_survives_schematic_cache_generations(self):
        name_display = Display("Name", Point(2, 8), font=Font(italic=True))
        pin = Pin(
            "input",
            "IN",
            0,
            Point(10, 0),
            Point(0, 0),
            properties=Table((("FLOAT", "UniqueNet"),)),
            displays=(name_display,),
        )
        symbol = Symbol(
            "pwl-comparator",
            "PWL Comparator",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            (pin,),
                            properties=Table((("PSpiceModelingAppType", "PwlComparator"),)),
                        ),
                    ),
                ),
            ),
            mappings=(PhysicalMapping("main", ((0, ""),)),),
        )
        value = Schematic(
            "pwl-cache",
            "PWL Cache",
            (
                Page(
                    "page",
                    "Page",
                    (Instance("U1", symbol.id, "main", Point(100, 100)),),
                ),
            ),
            (symbol,),
        )
        evidence = Path(
            os.environ.get(
                "PLAINEDA_NATIVE_TEST_ROOT", str(Path.home() / "Documents/Codex/capture-tests")
            )
        )
        directory = evidence / str(uuid4())[:8]
        print(f"Capture cached PSpice pin presentation evidence: {directory}", flush=True)
        runtime = connect()
        source = write_sources(value, directory / "authored")
        authored = load(source).value
        self.assertEqual(
            authored.definitions[0].mappings,
            (PhysicalMapping("main", ((0, ""),)),),
        )
        expected = schematic_state(authored)

        for generation in (1, 2):
            native = directory / f"generation-{generation}.dsn"
            build(source, native, directory / f"state-{generation}", runtime)
            previous_source = source
            source = extract(
                native,
                directory / f"extracted-{generation}",
                directory / f"extract-state-{generation}",
                runtime,
            )
            actual = load(source).value
            self.assertEqual(expected, schematic_state(actual))
            observed_symbol = next(
                definition for definition in actual.definitions if definition.name == symbol.name
            )
            observed_view = observed_symbol.units[0].views[0]
            self.assertEqual(
                observed_view.properties,
                Table((("PSpiceModelingAppType", "PwlComparator"),)),
            )
            observed_pin = observed_view.pins[0]
            self.assertEqual(observed_pin.properties, Table((("FLOAT", "UniqueNet"),)))
            self.assertEqual(observed_pin.displays, (name_display,))

            native.rename(directory / f"unavailable-{generation}.dsn")
            previous_source.parent.rename(directory / f"unavailable-source-{generation}")
            self.assertNotEqual(source.parent, previous_source.parent)

    def two_generations(self, value):
        evidence = Path(
            os.environ.get(
                "PLAINEDA_NATIVE_TEST_ROOT", str(Path.home() / "Documents/Codex/capture-tests")
            )
        )
        directory = evidence / str(uuid4())[:8]
        print(f"Capture scene evidence: {directory}", flush=True)
        runtime = connect()
        source = write_sources(value, directory / "authored")
        expected = schematic_state(load(source).value)
        for generation in (1, 2):
            native = directory / f"generation-{generation}.dsn"
            build(source, native, directory / f"state-{generation}", runtime)
            previous_source = source
            source = extract(
                native,
                directory / f"extracted-{generation}",
                directory / f"extract-state-{generation}",
                runtime,
            )
            self.assertEqual(expected, schematic_state(load(source).value))
            native.rename(directory / f"unavailable-{generation}.dsn")
            self.assertNotEqual(source.parent, previous_source.parent)

    def test_branches_crossings_bus_entries_and_ordered_members_two_generations(self):

        def p(x, y):
            return Point(D(x), D(y))

        wires = (
            Wire((p(100, 100), p(300, 100)), style="unspecified"),
            Wire((p(200, 100), p(200, 200))),
            Wire((p(100, 300), p(300, 300))),
            Wire((p(200, 250), p(200, 350))),
            Wire((p(100, 500), p(300, 500)), junctions=(p(200, 500),)),
            Wire((p(200, 450), p(200, 550))),
            Wire((p(400, 100), p(600, 100)), True, aliases=(Alias("D[3..0]", p(400, 100)),)),
            Wire((p(500, 110), p(500, 200)), aliases=(Alias("D0", p(500, 200)),)),
        )
        value = Schematic(
            "scene",
            "Scene",
            (
                Page(
                    "p",
                    "Page",
                    wires=wires,
                    bus_entries=(BusEntry(p(490, 100), p(500, 110)),),
                ),
            ),
        )
        self.two_generations(value)

    def test_instance_pin_swap_keeps_definition_and_other_instance_numbers(self):
        def p(x, y):
            return Point(D(x), D(y))

        symbol = Symbol(
            "dual",
            "Dual",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            (
                                Pin("a", "A", 0, p(10, 10), p(0, 10)),
                                Pin("b", "B", 1, p(30, 10), p(40, 10)),
                            ),
                            bounds=(p(0, 0), p(40, 20)),
                        ),
                    ),
                ),
            ),
            mappings=(
                PhysicalMapping(
                    "main",
                    ((0, "1"), (1, "2")),
                    swaps=((0, 1), (1, 1)),
                ),
            ),
        )
        value = Schematic(
            "s",
            "Swap",
            (
                Page(
                    "p",
                    "Page",
                    (
                        Instance(
                            "U1",
                            "dual",
                            "main",
                            p(100, 100),
                            pins=(
                                PinOverride("a", number="2"),
                                PinOverride("b", number="1"),
                            ),
                        ),
                        Instance("U2", "dual", "main", p(300, 100)),
                    ),
                ),
            ),
            (symbol,),
        )
        self.two_generations(value)

    def test_bus_ranges_bridge_entry_and_native_merged_spans(self):
        def p(x, y):
            return Point(D(x), D(y))

        wires = []
        for index, names in enumerate(
            (
                ("C[7:0]", "C[3:0]"),
                ("O[7:4]", "O[5:2]"),
                ("D[7:4]", "D[3:0]"),
                ("A[3:0]", "B[0:3]"),
            )
        ):
            y = 100 + 100 * index
            wires.extend(
                (
                    Wire(
                        (p(100, y), p(300, y)),
                        True,
                        aliases=(Alias(names[0], p(100, y)),),
                    ),
                    Wire(
                        (p(300, y), p(500, y)),
                        True,
                        aliases=(Alias(names[1], p(500, y)),),
                    ),
                )
            )
        wires.extend(
            (
                Wire(
                    (p(100, 600), p(300, 600)),
                    True,
                    aliases=(Alias("X[3:0]", p(100, 600)),),
                ),
                Wire(
                    (p(310, 610), p(500, 610)),
                    True,
                    aliases=(Alias("Y[0:3]", p(500, 610)),),
                ),
            )
        )
        self.two_generations(
            Schematic(
                "b",
                "Buses",
                (
                    Page(
                        "p",
                        "Page",
                        wires=tuple(wires),
                        bus_entries=(BusEntry(p(300, 600), p(310, 610)),),
                    ),
                ),
            )
        )

    def test_repeated_hierarchy_globals_nc_sparse_overrides_and_same_named_cache(self):
        def p(x, y):
            return Point(D(x), D(y))

        leaf = Symbol(
            "leaf",
            "Leaf",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            (
                                Pin("P", "P", 0, p(0, 0), p(0, 0)),
                                Pin(
                                    "GND", "GND", 1, p(20, 0), p(20, 0), visible=False, global_=True
                                ),
                            ),
                            properties=Table((("GAIN", "1"),)),
                            displays=(Display("GAIN", p(0, 40), font=Font(default=True), mode=2),),
                            labels=(Label("LOCAL", p(0, 20), bounds=(p(0, 20), p(40, 30))),),
                        ),
                    ),
                ),
            ),
            mappings=(PhysicalMapping("main", ((0, "1"), (1, "2"))),),
        )
        other = replace(
            leaf,
            id="other",
            units=(
                Unit(
                    "main",
                    (
                        replace(
                            leaf.units[0].views[0],
                            properties=Table((("GAIN", "2"),)),
                        ),
                    ),
                ),
            ),
        )
        port = Symbol(
            "port",
            "Port",
            (Unit("main", (View("normal", (Pin("port", "port", 0, p(0, 0), p(0, 0)),)),)),),
            Role.PORT,
        )
        local = Unit(
            "local",
            (
                View(
                    "normal",
                    (
                        Pin(
                            "IN", "IN", 0, p(0, 0), p(0, 0), left_pointing=True, right_pointing=True
                        ),
                    ),
                    bounds=(p(0, 0), p(20, 20)),
                ),
            ),
        )
        first = Instance("X1", local, "local", p(100, 100), contents="child", primitive=None)
        parent = Page(
            "parent",
            "Parent",
            (
                Instance("D1", "leaf", "main", p(100, 100), pins=(PinOverride("GND", True),)),
                first,
                Instance("D2", "other", "main", p(300, 100), pins=(PinOverride("P", number="99"),)),
                replace(first, reference="X2", at=p(300, 100)),
            ),
        )
        child = Page(
            "child-page",
            "Child",
            (Instance("R1", "leaf", "main", p(0, 0)),),
            connections=(Connection(ConnectionRole.PORT, "IN", "port", p(0, 0)),),
        )
        value = Schematic(
            "s",
            "S",
            (parent, child),
            (leaf, other, port),
            scenes=(Scene("main", ("parent",)), Scene("child", ("child-page",))),
            occurrence_overrides=(
                OccurrenceOverride(
                    ("parent", "X1", "child-page", "R1"),
                    Table((("Manufacturer", "Acme"),)),
                    (
                        TerminalOccurrenceOverride(
                            "P",
                            Table((("BiasValue Current", " 0A "),)),
                            name="P_CHANGED",
                            number="77",
                        ),
                    ),
                ),
            ),
        )
        self.two_generations(value)


if __name__ == "__main__":
    unittest.main()
