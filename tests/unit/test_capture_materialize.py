"""Pure-Python unit tests for Capture XML projection and Dbo Tcl materialization."""

from __future__ import annotations

import sys
import unittest
import xml.etree.ElementTree as ET
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.geometry import Point
from plaineda.native.capture.materialize import (
    _needs_exact_native_property,
    _trimmed_markers,
    bounds,
    coordinate,
    cstring,
    finish_library,
    font,
    point,
    symbol_projection,
)
from plaineda.native.capture.occurrences import write as write_occurrences
from plaineda.native.capture.schematics import write_design
from plaineda.native.capture.symbols import Library
from plaineda.schematic.model import (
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
    ElectricalType,
    Font,
    Label,
    PhysicalMapping,
    Pin,
    Role,
    Symbol,
    Unit,
    View,
)
from tests.support import temporary_directory


class _FakeRuntime:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Path]] = []

    def run(self, script: str, directory: Path) -> None:
        self.calls.append((script, directory))


def _make_bitmap(width: int = 2, height: int = 2, fill: bytes = b"\x01") -> Bitmap:
    return Bitmap("assets/test.bmp", b"BM" + fill * 64, width, height)


class CaptureMaterializeHelperTests(unittest.TestCase):
    def test_tcl_formatting_helpers_and_off_grid_rejection(self):
        self.assertEqual(cstring("R1"), '[DboTclHelper_sMakeCString "R1"]')
        self.assertEqual(coordinate(D(10)), "10")
        self.assertEqual(point(Point(D(10), D(-20))), "[DboTclHelper_sMakeCPoint 10 -20]")
        self.assertEqual(
            bounds((Point(D(0), D(1)), Point(D(2), D(3)))),
            "[DboTclHelper_sMakeCRect 0 1 2 3]",
        )
        font_expr = font(Font("Arial", height=-12, weight=700, italic=True))
        self.assertIn("DboTclHelper_sMakeLOGFONT", font_expr)
        self.assertIn('"Arial" -12', font_expr)
        self.assertIn(" 700 1 ", font_expr)

        for bad in (D("1.5"), D("NaN"), D("Infinity")):
            with self.subTest(bad=bad), self.assertRaises(PlainEDAError) as caught:
                coordinate(bad)
            self.assertEqual(caught.exception.diagnostic.code, "CAPTURE_OFF_GRID_COORDINATE")

    def test_exact_property_and_trimmed_marker_helpers(self):
        self.assertTrue(_needs_exact_native_property(" lead"))
        self.assertTrue(_needs_exact_native_property("trail "))
        self.assertTrue(_needs_exact_native_property('a"b'))
        self.assertFalse(_needs_exact_native_property("plain"))

        markers = _trimmed_markers(
            ("clean", " padded ", "__PlainEDA_p_1__", " end "), "__PlainEDA_p_"
        )
        self.assertEqual(
            markers,
            ((1, "__PlainEDA_p_1___"), (3, "__PlainEDA_p_3__")),
        )


class SymbolProjectionTests(unittest.TestCase):
    def test_symbol_projection_library_mode_strips_conflicts_and_owned_nodes(self):
        xml = """<Lib>
  <Package>
    <Defn name="Alpha" />
    <PackageAlias><Defn name="ALPHA" /></PackageAlias>
    <PackageAlias><Defn name="beta" /></PackageAlias>
    <PackageAlias><Defn name="UniqueAlias" /></PackageAlias>
    <PackageUserProp><Defn name="P" val="1" /></PackageUserProp>
    <NormalView>
      <CommentText><Defn name="c" /></CommentText>
      <Text><Defn name="t" /></Text>
      <Bitmap><Defn name="b" /></Bitmap>
      <Polygon><Defn name="pg" /></Polygon>
      <Polyline><Defn name="pl" /></Polyline>
      <Line><Defn /></Line>
      <SymbolDisplayProp><PropFont><Defn name="" /></PropFont></SymbolDisplayProp>
      <SymbolDisplayProp><PropFont><Defn name="Arial" /></PropFont></SymbolDisplayProp>
      <PinDisplayProp><Defn name="PinNum" /></PinDisplayProp>
    </NormalView>
  </Package>
  <Package>
    <Defn name="Beta" />
    <ConvertView>
      <CommentText><Defn name="c2" /></CommentText>
    </ConvertView>
  </Package>
  <PortSymbol>
    <Text><Defn name="port_text" /></Text>
    <Line><Defn /></Line>
  </PortSymbol>
</Lib>"""
        with temporary_directory() as directory:
            source = directory / "source.xml"
            destination = directory / "projected.xml"
            source.write_text(xml, encoding="utf-8")

            symbol_projection(source, destination, design=False)
            root = ET.parse(destination).getroot()

            alpha_aliases = [
                el.find("Defn").get("name") for el in root.findall("./Package[1]/PackageAlias")
            ]
            self.assertEqual(alpha_aliases, ["ALPHA", "UniqueAlias"])
            self.assertEqual(root.findall(".//PackageUserProp"), [])
            self.assertEqual(root.findall(".//PinDisplayProp"), [])
            self.assertEqual(len(root.findall(".//SymbolDisplayProp")), 1)
            self.assertEqual(root.find(".//SymbolDisplayProp/PropFont/Defn").get("name"), "Arial")
            for stripped in ("CommentText", "Text", "Bitmap", "Polygon", "Polyline"):
                self.assertEqual(root.findall(f".//{stripped}"), [])
            self.assertEqual(len(root.findall(".//NormalView/Line")), 1)
            self.assertEqual(len(root.findall(".//PortSymbol/Line")), 1)

    def test_symbol_projection_design_mode_marks_trimmed_names_and_cleans_occurrences(self):
        xml = """<Design>
  <Package>
    <Defn name="Alpha" />
    <PackageAlias><Defn name="Beta" /></PackageAlias>
  </Package>
  <Package><Defn name="Beta" /></Package>
  <Schematic>
    <Page>
      <Defn name="  Page One  " />
      <GraphicCommentTextInst><Defn name="  Note  " /></GraphicCommentTextInst>
      <GraphicCommentTextInst><Defn name="Plain" /></GraphicCommentTextInst>
      <Port><Defn name="P1" /></Port>
      <TitleBlock><Defn name="TB1" /></TitleBlock>
      <DrawnInst><Defn name="D1" /></DrawnInst>
      <Bitmap><Defn name="B1" /></Bitmap>
      <GraphicBitMapInst><Defn name="GB1" /></GraphicBitMapInst>
      <WireScalar><Defn /></WireScalar>
    </Page>
  </Schematic>
  <Occurrences>
    <Defn />
    <InstOccurrence refInstId="42" />
  </Occurrences>
</Design>"""
        with temporary_directory() as directory:
            source = directory / "design.xml"
            destination = directory / "projected.xml"
            source.write_text(xml, encoding="utf-8")

            symbol_projection(source, destination, design=True)
            root = ET.parse(destination).getroot()

            self.assertEqual(len(root.findall("./Package[1]/PackageAlias")), 1)
            self.assertEqual(
                root.find("./Schematic/Page/Defn").get("name"), "__PlainEDA_page_name_0__"
            )
            labels = [
                el.find("Defn").get("name")
                for el in root.findall("./Schematic/Page/GraphicCommentTextInst")
            ]
            self.assertEqual(labels, ["__PlainEDA_page_text_0__", "Plain"])
            for tag in ("Port", "TitleBlock", "DrawnInst", "Bitmap", "GraphicBitMapInst"):
                self.assertEqual(root.findall(f".//Page/{tag}"), [])
            self.assertEqual(len(root.findall(".//Page/WireScalar")), 1)
            occurrences = root.find("Occurrences")
            self.assertIsNotNone(occurrences)
            inst_occs = occurrences.findall("InstOccurrence")
            self.assertEqual(len(inst_occs), 1)
            self.assertEqual(inst_occs[0].find("Defn").get("refInstId"), "-1")


class OccurrenceBusSelectorTests(unittest.TestCase):
    def placed_design(self, name, terminals):
        pin = Pin("bus", "D[1..0]", 0, Point(0, 0), Point(10, 0), bus=True)
        decoy = replace(pin, name="OTHER[9..8]", position=5)
        symbol = Symbol(
            "BUS",
            "BUS",
            (
                Unit("other", (View("normal", (decoy,)),)),
                Unit("selected", (View("normal", (decoy,)), View("convert", (pin,)))),
            ),
            mappings=(
                PhysicalMapping("other", designator="A"),
                PhysicalMapping("selected", designator="B"),
            ),
            homogeneous=False,
        )
        instance = Instance(
            "U1",
            symbol.id,
            "selected",
            Point(20, 20),
            view="convert",
            pins=(PinOverride("bus", name=name),) if name is not None else (),
        )
        return Schematic(
            "s",
            "S",
            (Page("p", "Page", (instance,), symbols=(symbol,)),),
            occurrence_overrides=(OccurrenceOverride(("p", "U1"), pins=terminals),),
        )

    def assert_writers(self, value, targets, *, local=False):
        runtime = _FakeRuntime()
        with temporary_directory() as directory:
            xml = directory / "design.xml"
            write_design(value, xml)
            root = ET.parse(xml).getroot()
            owners = {
                node.find("Defn").get("dbId"): (
                    page.find("Defn").get("name"),
                    node.find("Reference/Defn").get("name"),
                )
                for page in root.findall("Schematic/Page")
                for tag in ("PartInst", "DrawnInst")
                for node in page.findall(tag)
            }
            page_ids = {page.name: page.id for page in value.pages}
            edited_paths = []

            def visit(node, path):
                locator = node.find("Defn").get("refInstId")
                if locator != "-1":
                    page_name, reference = owners[locator]
                    path = (*path, page_ids[page_name], reference)
                if node.findall("PortOccurrence"):
                    edited_paths.append(path)
                for child in node.findall("InstOccurrence"):
                    visit(child, path)

            visit(root.find("Occurrences/InstOccurrence"), ())
            self.assertEqual(
                edited_paths, [override.path for override in value.occurrence_overrides]
            )
            ports = root.findall(".//PortOccurrence")
            self.assertEqual(len(ports), len(targets))
            for port, (member, properties) in zip(ports, targets, strict=True):
                locator = port.find("Defn")
                self.assertEqual(locator.get("keyType"), "PinPosition")
                self.assertEqual(locator.get("refKey"), "0")
                self.assertEqual(locator.get("refBusMemberName"), member)
                self.assertEqual(
                    {p.get("name"): p.get("val") for p in port.findall("OccUserProp/Defn")},
                    properties,
                )
            finish_library(
                Library(value.definitions),
                directory / "design.dsn",
                runtime,
                directory / "work",
                schematic=value,
            )
            self.assertEqual([p.name for _, p in runtime.calls], ["runtime", "occurrences"])
            script = runtime.calls[-1][0]
            blocks = script.split("set matched 0\n")[1:]
            self.assertEqual(len(blocks), len(targets))
            for block, (member, properties) in zip(blocks, targets, strict=True):
                selector = (
                    '[pe_text $pin_name] eq "D\\[1..0]"'
                    if local
                    else "[$pin GetPinPosition $status] == 0"
                )
                condition = f' if {{{selector} && $member eq "{member}"}} {{'
                self.assertIn(condition, block)
                self.assertIn(
                    "if {$matched != 1} {error OCCURRENCE_TERMINAL_SELECTION_FAILED}", block
                )
                for name, content in properties.items():
                    self.assertIn(
                        f"$port NewUserProp {cstring(name)} {cstring(content)} $status", block
                    )
                    self.assertLess(block.index(condition), block.index("$port NewUserProp"))
            return script

    def test_effective_range_orders_both_payload_selectors(self):
        terminals = (
            TerminalOccurrenceOverride("bus", member=0, name="AUX"),
            TerminalOccurrenceOverride("bus", member=3, number="7"),
        )
        for name, members in (
            ("RENAMED[3..0]", ("RENAMED3", "RENAMED0")),
            ("RENAMED[0..3]", ("RENAMED0", "RENAMED3")),
        ):
            with self.subTest(name=name):
                self.assert_writers(
                    self.placed_design(name, terminals),
                    ((members[0], {"Name": "AUX"}), (members[1], {"Number": "7"})),
                )

    def test_single_member_whole_pin_and_inherited_range(self):
        for name, member in (("RENAMED[0..0]", "RENAMED0"), (None, "D1")):
            with self.subTest(name=name):
                self.assert_writers(
                    self.placed_design(
                        name,
                        (
                            TerminalOccurrenceOverride("bus", member=0, name="AUX"),
                            TerminalOccurrenceOverride("bus", properties=Table((("Note", "all"),))),
                        ),
                    ),
                    ((member, {"Name": "AUX"}), ("", {"Note": "all"})),
                )

    def test_invalid_terminal_refuses_both_writers_before_occurrence_dispatch(self):
        for terminal in (
            TerminalOccurrenceOverride("bus", member=1, number="7"),
            TerminalOccurrenceOverride("missing", number="7"),
        ):
            with self.subTest(terminal=terminal), temporary_directory() as directory:
                value = self.placed_design(
                    "RENAMED[0..0]",
                    (
                        TerminalOccurrenceOverride("bus", member=0, name="AUX"),
                        terminal,
                    ),
                )
                parent = ET.Element("Design")
                with self.assertRaises(PlainEDAError) as caught:
                    write_occurrences(parent, value, {("p", "U1"): 1})
                self.assertEqual(caught.exception.diagnostic.code, "REFERENCE_NOT_FOUND")
                self.assertEqual(list(parent), [])
                xml = directory / "design.xml"
                xml.write_bytes(b"previous output")
                with self.assertRaises(PlainEDAError) as caught:
                    write_design(value, xml)
                self.assertEqual(caught.exception.diagnostic.code, "REFERENCE_NOT_FOUND")
                self.assertEqual(xml.read_bytes(), b"previous output")
                runtime = _FakeRuntime()
                with self.assertRaises(PlainEDAError) as caught:
                    finish_library(
                        Library(value.definitions),
                        directory / "design.dsn",
                        runtime,
                        directory / "work",
                        schematic=value,
                    )
                self.assertEqual(caught.exception.diagnostic.code, "REFERENCE_NOT_FOUND")
                self.assertFalse(any(p.name == "occurrences" for _, p in runtime.calls))

    def test_scalar_pin_whole_edit_succeeds_but_member_selector_refuses(self):
        value = self.placed_design(None, (TerminalOccurrenceOverride("bus", name="AUX"),))
        page = value.pages[0]
        symbol = page.symbols[0]
        unit = symbol.units[1]
        view = unit.views[1]
        pin = replace(view.pins[0], name="A", bus=False)
        unit = replace(unit, views=(unit.views[0], replace(view, pins=(pin,))))
        symbol = replace(symbol, units=(symbol.units[0], unit))
        value = replace(value, pages=(replace(page, symbols=(symbol,)),))
        self.assert_writers(value, (("", {"Name": "AUX"}),))
        value = replace(
            value,
            occurrence_overrides=(
                OccurrenceOverride(
                    ("p", "U1"),
                    pins=(TerminalOccurrenceOverride("bus", member=0, name="AUX"),),
                ),
            ),
        )
        with temporary_directory() as directory:
            with self.assertRaises(PlainEDAError) as caught:
                write_design(value, directory / "design.xml")
            self.assertEqual(caught.exception.diagnostic.code, "REFERENCE_NOT_FOUND")
            runtime = _FakeRuntime()
            with self.assertRaises(PlainEDAError) as caught:
                finish_library(
                    Library(value.definitions),
                    directory / "design.dsn",
                    runtime,
                    directory / "work",
                    schematic=value,
                )
            self.assertEqual(caught.exception.diagnostic.code, "REFERENCE_NOT_FOUND")
            self.assertFalse(any(p.name == "occurrences" for _, p in runtime.calls))

    def test_drawn_local_bus_override_selects_only_named_hierarchy_occurrence(self):
        pin = Pin(
            "bus",
            "D[1..0]",
            0,
            Point(0, 0),
            Point(10, 0),
            bus=True,
            left_pointing=True,
            right_pointing=True,
        )
        local = Unit("local", (View("normal", (pin,)),))
        block = Unit("block")
        parents = tuple(
            Instance(ref, block, "block", Point(x, 0), primitive=False, contents="child")
            for ref, x in (("X1", 0), ("X2", 100))
        )
        leaf = Instance("U1", local, "local", Point(0, 0), primitive=True)
        for parent in ("X1", "X2"):
            with self.subTest(parent=parent):
                path = ("top", parent, "child", "U1")
                value = Schematic(
                    "s",
                    "S",
                    (Page("top", "Top", parents), Page("child", "Child", (leaf,))),
                    root="main",
                    scenes=(Scene("main", ("top",)), Scene("child", ("child",))),
                    occurrence_overrides=(
                        OccurrenceOverride(
                            path, pins=(TerminalOccurrenceOverride("bus", member=1, name="AUX"),)
                        ),
                    ),
                )
                script = self.assert_writers(value, (("D0", {"Name": "AUX"}),), local=True)
                selected = f'[list "top" "{parent}" "child" "U1"]'
                self.assertEqual(script.count("set occurrence [dict get $occurrences "), 1)
                self.assertIn(f"set occurrence [dict get $occurrences {selected}]", script)


class FinishLibraryTests(unittest.TestCase):
    def test_finish_library_noop_when_nothing_needs_materialization(self):
        plain = Symbol(
            "R",
            "R",
            (Unit("u1", (View("normal", (Pin("p1", "1", 0, Point(0, 0), Point(0, 0)),)),)),),
        )
        runtime = _FakeRuntime()
        with temporary_directory() as directory:
            finish_library(Library((plain,)), directory / "out.olb", runtime, directory / "work")
        self.assertEqual(runtime.calls, [])

    def test_finish_library_handles_properties_roles_scenes_and_conflicting_aliases(self):
        bmp_a = _make_bitmap(fill=b"\x01")
        bmp_b = _make_bitmap(fill=b"\x02")
        pin_normal = Pin(
            "p1",
            " IN ",
            1,
            Point(0, 0),
            Point(0, 0),
            displays=(Display("Name", Point(0, 0)),),
        )
        u1 = Symbol(
            "U1",
            "U1",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            (pin_normal,),
                            value=" 10k ",
                            labels=(
                                Label("lbl", Point(5, 5), bounds=(Point(5, 5), Point(10, 10))),
                            ),
                            images=(Image(Point(0, 0), (Point(0, 0), Point(10, 10)), bmp_a),),
                            displays=(Display("Value", Point(1, 2), font=Font(default=True)),),
                            properties=Table((("Note", " exact "),)),
                        ),
                        View(
                            "convert",
                            images=(Image(Point(0, 0), (Point(0, 0), Point(10, 10)), bmp_b),),
                        ),
                    ),
                ),
            ),
            aliases=("u2", "__PlainEDA_alias_stage_0"),
            properties=Table((("PkgProp", "val"),)),
            mappings=(PhysicalMapping("main", ((1, " 1 "),), "A"),),
        )
        u2 = Symbol(
            "U2",
            "U2",
            (Unit("main", (View("normal"),)),),
        )
        stage_collision = Symbol(
            "__PlainEDA_alias_stage_0",
            "StageCollision",
            (Unit("main", (View("normal"),)),),
        )
        port_sym = Symbol(
            "VCC",
            "VCC",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            displays=(Display("Value", Point(0, 0), font=Font(default=True)),),
                        ),
                    ),
                ),
            ),
            role=Role.PORT,
        )
        runtime = _FakeRuntime()
        with temporary_directory() as directory:
            native = directory / "lib.olb"
            work = directory / "work"
            finish_library(
                Library((u1, u2, stage_collision, port_sym)),
                native,
                runtime,
                work,
            )
            self.assertEqual(len(runtime.calls), 1)
            script, run_dir = runtime.calls[0]
            self.assertEqual(run_dir, work / "runtime")
            self.assertIn("$session GetLib", script)
            self.assertIn("$package SetEffectivePropStringValue", script)
            self.assertIn("$device SetPinNumber 1", script)
            self.assertIn("$lib GetPortSymbol", script)
            self.assertIn("$lib NewPartsIter", script)
            self.assertIn("$connection SetPartValue", script)
            self.assertIn("$symbol_pin SetName", script)
            self.assertIn("$lib RenameObject $package", script)
            self.assertIn("__PlainEDA_alias_stage_0_", script)
            self.assertIn("$package AddAlias", script)
            self.assertIn("$session SaveLib $lib", script)
            self.assertTrue((work / "bitmap0.bmp").is_file())
            self.assertTrue((work / "bitmap1.bmp").is_file())

    def test_finish_library_schematic_connections_local_instances_and_occurrences(self):
        bmp = _make_bitmap(width=4, height=4)
        pkg_pin = Pin("p1", "A", 1, Point(0, 0), Point(0, 0))
        pkg_sym = Symbol(
            "RES",
            "RES",
            (Unit("u1", (View("normal", (pkg_pin,)),)),),
            mappings=(PhysicalMapping("u1", ((1, "1"),), "A"),),
        )
        port_sym = Symbol(
            "P",
            "P",
            (
                Unit(
                    "u1",
                    (
                        View(
                            "normal",
                            (Pin("port", "VCC", 0, Point(0, 0), Point(0, 0)),),
                        ),
                    ),
                ),
            ),
            role=Role.PORT,
        )
        tb_sym = Symbol("TB", "TB", (Unit("u1", (View("normal"),)),), role=Role.TITLEBLOCK)
        local_unit = Unit(
            "blk",
            (
                View(
                    "normal",
                    (
                        Pin("l1", "IN", 0, Point(0, 0), Point(0, 0)),
                        Pin("l2", "D[0..1]", 1, Point(0, 10), Point(0, 10), bus=True),
                    ),
                    bounds=(Point(0, 0), Point(20, 20)),
                ),
            ),
        )
        pkg_inst = Instance(
            "R1",
            "RES",
            "u1",
            Point(10, 10),
            device="A",
            properties=Table((("Exact", "  sp  "),)),
            pins=(PinOverride("p1", number="9", properties=Table((("PinP", 'a"b'),))),),
            reference_fixed=True,
        )
        local_inst = Instance(
            "X1",
            local_unit,
            "blk",
            Point(30, 30),
            primitive=False,
            contents="child",
            properties=Table((("LocalP", "v"),)),
        )
        port_conn = Connection(
            ConnectionRole.PORT,
            "VCC",
            "P",
            Point(50, 50),
            electrical=ElectricalType.POWER,
            properties=Table((("ConnP", "1"),)),
        )
        tb_conn = Connection(
            ConnectionRole.TITLEBLOCK,
            "MAIN_TB",
            "TB",
            Point(0, 0),
            keep_lower_right=True,
            page_count=2,
            page_number=1,
        )
        wire = Wire(
            (Point(0, 0), Point(100, 0)),
            junctions=(Point(50, 0),),
        )
        page = Page(
            "p1",
            " Page 1 ",
            instances=(pkg_inst, local_inst),
            wires=(wire,),
            connections=(port_conn, tb_conn),
            labels=(Label("  Note  ", Point(5, 5)),),
            settings=Table((("horizontal_width", 10), ("vertical_width", 20))),
            images=(Image(Point(0, 0), (Point(0, 0), Point(4, 4)), bmp),),
        )
        child_page = Page("p2", "Child")
        schematic = Schematic(
            "sch1",
            "Top",
            (page, child_page),
            symbols=(pkg_sym, port_sym, tb_sym),
            root="TOP",
            scenes=(Scene("TOP", ("p1",)), Scene("child", ("p2",))),
            occurrence_overrides=(
                OccurrenceOverride(
                    ("p1", pkg_inst.key),
                    Table((("OccProp", "42"),)),
                    pins=(TerminalOccurrenceOverride("p1", properties=Table((("TermP", "x"),))),),
                ),
                OccurrenceOverride(
                    ("p1", local_inst.key),
                    Table(),
                    pins=(
                        TerminalOccurrenceOverride(
                            "l2", member=1, properties=Table((("BusMemberP", "y"),))
                        ),
                    ),
                ),
            ),
        )
        runtime = _FakeRuntime()
        with temporary_directory() as directory:
            finish_library(
                Library((pkg_sym, port_sym, tb_sym)),
                directory / "design.dsn",
                runtime,
                directory / "work",
                schematic=schematic,
            )
            self.assertEqual(len(runtime.calls), 2)
            main_script, main_dir = runtime.calls[0]
            occ_script, occ_dir = runtime.calls[1]
            self.assertEqual(main_dir, directory / "work" / "runtime")
            self.assertEqual(occ_dir, directory / "work" / "occurrences")
            self.assertIn("$session GetDesignAndSchematics", main_script)
            self.assertIn("$scene Rename $page", main_script)
            self.assertIn("$page SetHorizontalLabelWidth 10", main_script)
            self.assertIn("$text SetText", main_script)
            self.assertIn("$page NewGraphicBitMapInst", main_script)
            self.assertIn("$page NewDrawnInst", main_script)
            self.assertIn("$instance NewPortInstBus", main_script)
            self.assertIn("$instance SetUserEditAttributeOnProp", main_script)
            self.assertIn("$page NewPort", main_script)
            self.assertIn("$page NewTitleBlock", main_script)
            self.assertIn("$wire NewJunction", main_script)
            self.assertIn("$session SaveDesign $lib", main_script)
            self.assertIn("pe_visit $root {}", occ_script)
            self.assertIn("$occurrence NewUserProp", occ_script)
            self.assertIn("DboBaseObject_PORT_BUS_MEMBER_OCCURRENCE", occ_script)

    def test_finish_library_rejects_unsupported_titleblock_mirror_and_page_bitmaps(self):
        tb_sym = Symbol("TB", "TB", (Unit("u1", (View("normal"),)),), role=Role.TITLEBLOCK)
        bad_tb = Connection(ConnectionRole.TITLEBLOCK, "TB", "TB", Point(0, 0), mirror=True)
        page = Page("p1", "P1", connections=(bad_tb,))
        sch = Schematic(
            "s", "S", (page,), symbols=(tb_sym,), root="TOP", scenes=(Scene("TOP", ("p1",)),)
        )
        with temporary_directory() as directory:
            with self.assertRaises(PlainEDAError) as caught:
                finish_library(
                    Library((tb_sym,)),
                    directory / "d.dsn",
                    _FakeRuntime(),
                    directory / "w",
                    schematic=sch,
                )
            self.assertEqual(
                caught.exception.diagnostic.code, "CAPTURE_TITLEBLOCK_MIRROR_UNSUPPORTED"
            )

        bmp_1x1 = _make_bitmap(width=1, height=1)
        page_1x1 = Page(
            "p1", "P1", images=(Image(Point(0, 0), (Point(0, 0), Point(1, 1)), bmp_1x1),)
        )
        sch_1x1 = Schematic("s", "S", (page_1x1,), root="TOP", scenes=(Scene("TOP", ("p1",)),))
        with temporary_directory() as directory:
            with self.assertRaises(PlainEDAError) as caught:
                finish_library(
                    Library(()),
                    directory / "d.dsn",
                    _FakeRuntime(),
                    directory / "w2",
                    schematic=sch_1x1,
                )
            self.assertEqual(
                caught.exception.diagnostic.code, "CAPTURE_IMAGE_DIMENSIONS_UNSUPPORTED"
            )

        bmp_2x2 = _make_bitmap(width=2, height=2)
        page_offset = Page(
            "p1", "P1", images=(Image(Point(5, 5), (Point(0, 0), Point(2, 2)), bmp_2x2),)
        )
        sch_offset = Schematic(
            "s", "S", (page_offset,), root="TOP", scenes=(Scene("TOP", ("p1",)),)
        )
        with temporary_directory() as directory:
            with self.assertRaises(PlainEDAError) as caught:
                finish_library(
                    Library(()),
                    directory / "d.dsn",
                    _FakeRuntime(),
                    directory / "w3",
                    schematic=sch_offset,
                )
            self.assertEqual(
                caught.exception.diagnostic.code, "CAPTURE_IMAGE_PLACEMENT_UNSUPPORTED"
            )


if __name__ == "__main__":
    unittest.main()
