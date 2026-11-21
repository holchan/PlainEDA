"""Every Schematic Page belongs to exactly one declared hierarchy scene."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.native.capture.semantics import schematic_state
from plaineda.schematic.connectivity import compile
from plaineda.schematic.hierarchy import occurrence_paths, resolve
from plaineda.schematic.model import Page, Scene, Schematic


class SchematicSceneMembershipTests(unittest.TestCase):
    def test_unassigned_page_is_rejected_at_model_boundary(self):
        with self.assertRaises(PlainEDAError) as caught:
            Schematic(
                "design",
                "Design",
                (Page("unassigned", "Unassigned"),),
                scenes=(Scene("main", ()),),
            )

        self.assertEqual(caught.exception.diagnostic.code, "REFERENCE_NOT_FOUND")
        self.assertEqual(caught.exception.diagnostic.location, "unassigned")

    def test_page_assigned_to_multiple_scenes_is_ambiguous(self):
        with self.assertRaises(PlainEDAError) as caught:
            Schematic(
                "design",
                "Design",
                (Page("shared", "Shared"),),
                scenes=(Scene("main", ("shared",)), Scene("child", ("shared",))),
            )

        self.assertEqual(caught.exception.diagnostic.code, "REFERENCE_AMBIGUOUS")
        self.assertIn("shared", caught.exception.diagnostic.location)

    def test_disjoint_scene_membership_is_usable_by_capture_consumers(self):
        value = Schematic(
            "design",
            "Design",
            (Page("parent", "Parent"), Page("child-page", "Child")),
            scenes=(Scene("main", ("parent",)), Scene("child", ("child-page",))),
        )

        self.assertEqual(
            {page: scene.name for scene in value.memberships for page in scene.pages},
            {"parent": "main", "child-page": "child"},
        )
        self.assertEqual(occurrence_paths(value), {(): None})
        self.assertIsInstance(schematic_state(value), Table)
        self.assertEqual(resolve(value, compile(value)).occurrences, ((),))

    def test_erc_connection_diagnostic_fields_roundtrip_and_reject_non_erc(self):
        from plaineda.core.diagnostics import PlainEDAError
        from plaineda.core.geometry import Point
        from plaineda.schematic.model import (
            Connection,
            ConnectionRole,
            connection_data,
            connection_from_data,
        )

        erc = Connection(
            ConnectionRole.ERC,
            "Error(ORCAP-1628)",
            "erc",
            Point(10, 20),
            detail="J1,1 Power Connected to Output",
            error="ERROR(ORCAP-1628): Possible pin type conflict",
            strlocation="SCHEMATIC1, PAGE1 (10.0, 20.0)",
        )
        self.assertEqual(connection_from_data(connection_data(erc)), erc)
        with self.assertRaises(PlainEDAError):
            Connection(ConnectionRole.PORT, "P1", "port", Point(0, 0), detail="unexpected")

    def test_erc_xml_strips_trailing_spaces_on_diagnostic_fields(self):
        import xml.etree.ElementTree as ET

        from plaineda.core.geometry import Point
        from plaineda.native.capture.schematics import read_connection
        from plaineda.symbol.model import Role, Symbol, Unit, View

        erc_symbol = Symbol(
            "erc",
            "ERC",
            units=(Unit("u1", (View("normal"),)),),
            role=Role.ERC,
        )
        node = ET.fromstring(
            '<ERC><Defn dbId="1" detail="TOP_DIFF_85_P " error="ERR_1 " '
            'libName="" locX="10" locY="20" mirror="0" name="ERC1" rotation="0" '
            'strlocation="PAGE1 (1, 2) " symbolName="ERC"/></ERC>'
        )
        conn = read_connection(node, (erc_symbol,), None)
        self.assertEqual(conn.at, Point(10, 20))
        self.assertEqual(conn.detail, "TOP_DIFF_85_P")
        self.assertEqual(conn.error, "ERR_1")
        self.assertEqual(conn.strlocation, "PAGE1 (1, 2)")

    def test_display_prop_lock_roundtrips_model_and_capture_xml(self):
        import xml.etree.ElementTree as ET

        from plaineda.core.geometry import Point
        from plaineda.native.capture.xml import Reader, read_display_state, write_displays
        from plaineda.symbol.model import Display, display_data, display_from_data

        locked = Display("Part Reference", Point(0, -10), locked=True)
        unlocked = Display("Value", Point(0, 10), locked=False)
        self.assertEqual(display_from_data(display_data(locked)), locked)
        self.assertEqual(display_from_data(display_data(unlocked)), unlocked)

        parent = ET.Element("PartInst")
        ET.SubElement(parent, "Defn")
        write_displays(parent, "PartInstDisplayProp", (locked, unlocked))
        for child in parent.findall("PartInstDisplayProp"):
            child.find("Defn").set("dbId", "1")
            child.find("Defn").set("useredit", "1")
        self.assertIsNotNone(parent.findall("PartInstDisplayProp")[0].find("DispPropLock"))
        self.assertIsNone(parent.findall("PartInstDisplayProp")[1].find("DispPropLock"))

        reopened, _ = read_display_state(Reader(parent), "PartInstDisplayProp")
        self.assertEqual(reopened, (locked, unlocked))

    def test_net_name_user_property_provenance_accepts_authored_and_refuses_unproven(self):
        import xml.etree.ElementTree as ET

        from plaineda.core.geometry import Point
        from plaineda.native.capture.schematics import read_page
        from plaineda.native.capture.topology import NativeWire, Observation

        xml = (
            '<Page><Defn name="P1"/><PageDateTime val="0"/>'
            '<NetScalar><Defn NetColor="48" NetLineStyle="5" NetLineWidth="3" name="P3V3_STBY"/>'
            '<WireScalar><Defn dbId="1" endX="100" endY="0" name="" startX="0" startY="0"/>'
            '<WireColor><Defn val="48"/></WireColor>'
            '<WireLineStyle><Defn val="5"/></WireLineStyle>'
            '<WireLineWidth><Defn val="3"/></WireLineWidth>'
            '<WireUserProp><Defn name="Net Name" val="P3V3_STBY"/></WireUserProp>'
            "</WireScalar></NetScalar></Page>"
        )
        page_el = ET.fromstring(xml)
        good_obs = Observation(
            (),
            (
                NativeWire(
                    "main",
                    "P1",
                    Point(0, 0),
                    Point(100, 0),
                    1,
                    "P3V3_STBY",
                    "P3V3_STBY",
                    "P3V3_STBY",
                    False,
                ),
            ),
        )
        page, _ = read_page(page_el, "main", (), good_obs, None)
        self.assertEqual(page.wires[0].properties.get("Net Name"), "P3V3_STBY")

        bad_obs = Observation(
            (),
            (
                NativeWire(
                    "main",
                    "P1",
                    Point(0, 0),
                    Point(100, 0),
                    1,
                    "P3V3_STBY",
                    "",
                    "OTHER_NET",
                    False,
                ),
            ),
        )
        with self.assertRaises(PlainEDAError) as caught:
            read_page(page_el, "main", (), bad_obs, None)
        self.assertEqual(caught.exception.diagnostic.code, "CAPTURE_NET_PROVENANCE_REQUIRED")

    def test_bitmap_image_roundtrips_and_rejects_invalid_base64(self):
        import struct
        import xml.etree.ElementTree as ET

        from plaineda.core.geometry import Point
        from plaineda.native.capture import images
        from plaineda.symbol.images import Bitmap, Image

        # Minimal valid 1x1 24-bit uncompressed BMP (58 bytes).
        bmp = (
            b"BM"
            + struct.pack("<IHHI", 58, 0, 0, 54)
            + struct.pack("<IiiHHIIiiII", 40, 1, 1, 1, 24, 0, 4, 0, 0, 0, 0)
            + b"\x00\x00\x00\x00"
        )
        image = Image(Point(10, 20), (Point(10, 20), Point(11, 21)), Bitmap.decode(bmp))
        parent = ET.Element("Page")
        images.write(parent, image)
        bitmap_el = parent.find("Bitmap")
        self.assertIsNotNone(bitmap_el)
        assert bitmap_el is not None
        defn = bitmap_el.find("Defn")
        assert defn is not None
        defn.set("dbId", "1")
        reopened = images.read(bitmap_el)
        self.assertEqual(reopened, image)

        bad_el = ET.fromstring(
            '<Bitmap><Defn dbId="2" locX="0" locY="0" '
            'x1="0" y1="0" x2="1" y2="1" val="not-base64!"/></Bitmap>'
        )
        with self.assertRaises(PlainEDAError) as caught:
            images.read(bad_el)
        self.assertEqual(caught.exception.diagnostic.code, "INVALID_IMAGE_ASSET")

    def test_titleblock_occurrence_override_roundtrips_model_source_and_capture_xml(self):
        from plaineda.core.document import Table
        from plaineda.core.geometry import Point
        from plaineda.native.capture.occurrences import read as read_occurrences
        from plaineda.native.capture.occurrences import write as write_occurrences
        from plaineda.native.capture.semantics import schematic_state
        from plaineda.schematic.model import (
            Connection,
            ConnectionRole,
            OccurrenceOverride,
            TitleBlockOccurrenceOverride,
            occurrence_data,
            occurrence_from_data,
        )
        from plaineda.schematic.source import document as schematic_document
        from plaineda.symbol.model import Role, Symbol, Unit, View

        tb_sym = Symbol("tb", "TB", units=(Unit("u1", (View("normal"),)),), role=Role.TITLEBLOCK)
        tb_conn = Connection(
            ConnectionRole.TITLEBLOCK, "TB", "tb", Point(0, 0), properties=Table((("Rev", "A"),))
        )
        tb_ov = TitleBlockOccurrenceOverride("p1", 0, Table((("Page Number", "2"), ("Rev", "B"))))
        ov = OccurrenceOverride((), titleblocks=(tb_ov,))
        self.assertEqual(occurrence_from_data(occurrence_data(ov)), ov)

        sch = Schematic(
            "design",
            "Design",
            (Page("p1", "Page1", connections=(tb_conn,)),),
            symbols=(tb_sym,),
            occurrence_overrides=(ov,),
        )
        # Source roundtrip omits empty defaults and preserves titleblocks.
        doc = schematic_document(
            Table(
                tuple(
                    sorted(
                        (
                            ("schema", "plaineda/schematic/1"),
                            ("id", "design"),
                            ("name", "Design"),
                            ("pages", ()),
                            ("occurrence_overrides", (occurrence_data(ov),)),
                        )
                    )
                )
            )
        )
        self.assertIn("occurrence_overrides", dict(doc.entries))
        self.assertIsInstance(schematic_state(sch), Table)

        import xml.etree.ElementTree as ET

        parent = ET.Element("Design")
        write_occurrences(parent, sch, {}, {("p1", 0): 42})
        occ_root = parent.find("Occurrences")
        self.assertIsNotNone(occ_root)
        reopened = read_occurrences(occ_root, sch, {}, {("main", "42"): ("p1", 0)})
        self.assertEqual(reopened, (ov,))

    def test_global_pin_joins_matching_global_connection_across_pages(self):
        from plaineda.core.geometry import Point
        from plaineda.schematic.connectivity import compile as compile_connectivity
        from plaineda.schematic.model import Connection, ConnectionRole, Instance
        from plaineda.symbol.model import ElectricalType, Pin, Role, Symbol, Unit, View

        gnd_sym = Symbol(
            "gnd",
            "GND",
            units=(
                Unit("u1", (View("normal", pins=(Pin("p", "1", 0, Point(0, 0), Point(0, 0)),)),)),
            ),
            role=Role.GLOBAL,
        )
        ic_sym = Symbol(
            "ic",
            "IC",
            units=(
                Unit(
                    "u1",
                    (
                        View(
                            "normal",
                            pins=(
                                Pin(
                                    "gnd",
                                    "GND",
                                    0,
                                    Point(0, 0),
                                    Point(0, 0),
                                    ElectricalType.POWER,
                                    visible=True,
                                    global_=True,
                                ),
                            ),
                        ),
                    ),
                ),
            ),
        )
        sch = Schematic(
            "design",
            "Design",
            (
                Page(
                    "p1",
                    "Page1",
                    connections=(Connection(ConnectionRole.GLOBAL, "GND", "gnd", Point(10, 10)),),
                ),
                Page(
                    "p2",
                    "Page2",
                    instances=(Instance("U1", "ic", "u1", Point(20, 20), view="normal"),),
                ),
            ),
            symbols=(gnd_sym, ic_sym),
        )
        compiled = compile_connectivity(sch)
        self.assertEqual(compiled.dangling, ())
        self.assertEqual(len(compiled.nets), 1)
        self.assertEqual(compiled.nets[0].global_names, ("GND",))
        self.assertEqual(len(compiled.nets[0].pins), 1)

    def test_wire_and_pin_node_keys_do_not_collide_across_or_within_pages(self):
        from plaineda.core.geometry import Point
        from plaineda.schematic.connectivity import compile as compile_connectivity
        from plaineda.schematic.model import Alias, Instance, Wire
        from plaineda.symbol.model import Pin, Symbol, Unit, View

        sym1 = Symbol(
            "s1",
            "S1",
            units=(
                Unit(
                    "u1",
                    (View("normal", pins=(Pin("wires[0]", "P", 0, Point(0, 0), Point(0, 0)),)),),
                ),
            ),
        )
        cross = Schematic(
            "s",
            "S",
            (
                Page("a", "A", instances=(Instance("R1", "s1", "u1", Point(100, 100)),)),
                Page(
                    "a/pin/R1",
                    "B",
                    wires=(
                        Wire(
                            (Point(0, 0), Point(10, 0)),
                            aliases=(Alias("ISOLATED", Point(0, 0)),),
                        ),
                    ),
                ),
            ),
            symbols=(sym1,),
        )
        compiled_cross = compile_connectivity(cross)
        self.assertEqual(len(compiled_cross.dangling), 1)
        self.assertEqual(compiled_cross.nets[0].pins, ())

        sym_a = Symbol(
            "sa",
            "SA",
            units=(
                Unit(
                    "u1", (View("normal", pins=(Pin("B/C", "P1", 0, Point(0, 0), Point(0, 0)),)),)
                ),
            ),
        )
        sym_ab = Symbol(
            "sab",
            "SAB",
            units=(
                Unit("u1", (View("normal", pins=(Pin("C", "P2", 0, Point(0, 0), Point(0, 0)),)),)),
            ),
        )
        same_page = Schematic(
            "s2",
            "S2",
            (
                Page(
                    "p",
                    "P",
                    instances=(
                        Instance("A", "sa", "u1", Point(10, 10)),
                        Instance("A/B", "sab", "u1", Point(20, 20)),
                    ),
                ),
            ),
            symbols=(sym_a, sym_ab),
        )
        self.assertEqual(len(compile_connectivity(same_page).dangling), 2)

    def test_wired_global_power_pins_stay_globally_joined(self):
        from decimal import Decimal as D

        from plaineda.core.geometry import Point
        from plaineda.schematic.connectivity import compile as compile_connectivity
        from plaineda.schematic.model import Instance, Wire
        from plaineda.symbol.model import ElectricalType, Pin, Symbol, Unit, View

        ic = Symbol(
            "ic",
            "IC",
            units=(
                Unit(
                    "u1",
                    (
                        View(
                            "normal",
                            pins=(
                                Pin(
                                    "vcc",
                                    "VCC",
                                    0,
                                    Point(D(0), D(0)),
                                    Point(D(0), D(0)),
                                    electrical=ElectricalType.POWER,
                                    global_=True,
                                    visible=False,
                                ),
                            ),
                        ),
                    ),
                ),
            ),
        )
        sch = Schematic(
            "s_global",
            "SGlobal",
            (
                Page(
                    "p1",
                    "P1",
                    instances=(Instance("U1", "ic", "u1", Point(D(0), D(0))),),
                    wires=(Wire((Point(D(0), D(0)), Point(D(10), D(0)))),),
                ),
                Page(
                    "p2",
                    "P2",
                    instances=(Instance("U2", "ic", "u1", Point(D(0), D(0))),),
                    wires=(Wire((Point(D(0), D(0)), Point(D(10), D(0)))),),
                ),
            ),
            symbols=(ic,),
        )
        flat = compile_connectivity(sch).flat
        assert flat is not None
        self.assertEqual(len(flat.nets), 1)
        self.assertEqual(
            {pin.occurrence for pin in flat.nets[0].pins}, {("p1", "U1"), ("p2", "U2")}
        )

    def test_reversed_same_named_bus_does_not_short_different_members(self):
        from decimal import Decimal as D

        from plaineda.core.geometry import Point
        from plaineda.schematic.connectivity import compile as compile_connectivity
        from plaineda.schematic.model import Wire

        sch = Schematic(
            "s_bus",
            "SBus",
            (
                Page(
                    "p1",
                    "P1",
                    wires=(
                        Wire((Point(D(0), D(0)), Point(D(10), D(0))), bus=True, name="D[3..0]"),
                        Wire((Point(D(0), D(20)), Point(D(10), D(20))), bus=True, name="D[0..3]"),
                    ),
                ),
            ),
        )
        compiled = compile_connectivity(sch)
        grouped = [set(net.names) & {"D0", "D1", "D2", "D3"} for net in compiled.nets]
        self.assertEqual(
            {frozenset(names) for names in grouped if names},
            {frozenset((f"D{idx}",)) for idx in range(4)},
        )

    def test_unrelated_local_net_named_like_port_cannot_steal_port_interface(self):
        from decimal import Decimal as D

        from plaineda.core.geometry import Point
        from plaineda.schematic.connectivity import compile as compile_connectivity
        from plaineda.schematic.model import (
            Connection,
            ConnectionRole,
            Instance,
            Scene,
            Wire,
        )
        from plaineda.symbol.model import Pin, Role, Symbol, Unit, View

        pin_sig = Pin("SIG", "SIG", 0, Point(D(0), D(0)), Point(D(0), D(0)))
        pin_one = Pin("1", "1", 0, Point(D(0), D(0)), Point(D(0), D(0)))
        port_sym = Symbol(
            "port", "PORT", units=(Unit("u1", (View("normal", pins=(pin_one,)),)),), role=Role.PORT
        )
        block_sym = Symbol("blk", "BLK", units=(Unit("u1", (View("normal", pins=(pin_sig,)),)),))
        res = Symbol("res", "RES", units=(Unit("u1", (View("normal", pins=(pin_one,)),)),))
        parent = Page(
            "root-page",
            "Root",
            instances=(
                Instance("P1", "res", "u1", Point(D(0), D(0))),
                Instance("R1", "blk", "u1", Point(D(10), D(0)), contents="child", primitive=False),
            ),
            wires=(Wire((Point(D(0), D(0)), Point(D(10), D(0))), name="SIG"),),
        )
        decoy = Page(
            "a-decoy",
            "Decoy",
            wires=(Wire((Point(D(20), D(0)), Point(D(40), D(0))), name="SIG"),),
        )
        real = Page(
            "real",
            "Real",
            instances=(Instance("D1", "res", "u1", Point(D(0), D(0))),),
            wires=(Wire((Point(D(0), D(0)), Point(D(10), D(0))), name="SIG"),),
            connections=(Connection(ConnectionRole.PORT, "SIG", "port", Point(D(10), D(0))),),
        )
        sch = Schematic(
            "hierport",
            "HierPort",
            (parent, decoy, real),
            symbols=(block_sym, res, port_sym),
            scenes=(Scene("main", ("root-page",)), Scene("child", ("a-decoy", "real"))),
        )
        flat = compile_connectivity(sch).flat
        assert flat is not None
        self.assertEqual(len(flat.nets), 1)
        self.assertEqual({pin.instance for pin in flat.nets[0].pins}, {"D1", "P1"})

    def test_union_handles_deep_reverse_chains_without_recursion_error(self):
        from plaineda.schematic.connectivity import Union

        union = Union()
        for index in range(1600, 0, -1):
            union.join((f"{index:04}",), (f"{index - 1:04}",))
        self.assertEqual(union.root(("1600",)), ("0000",))

    def test_instance_keys_stay_injective_with_dots(self):
        from decimal import Decimal as D

        from plaineda.core.geometry import Point
        from plaineda.schematic.model import Instance
        from plaineda.symbol.model import Unit, View

        unit = Unit("u1", (View("normal"),))
        a = Instance("R1.A", unit, "u1", Point(D(0), D(0)), device="B")
        b = Instance("R1", unit, "u1", Point(D(1), D(0)), device="A.B")
        c = Instance("R1.A", unit, "u1", Point(D(2), D(0)))
        d = Instance("R1", unit, "u1", Point(D(3), D(0)), device="A")
        self.assertNotEqual(a.key, b.key)
        self.assertNotEqual(c.key, d.key)

    def test_same_scene_duplicate_page_names_and_cross_scene_slashes(self):
        from plaineda.core.diagnostics import PlainEDAError
        from plaineda.native.capture.schematics import read_design, write_design
        from plaineda.schematic.model import Scene
        from tests.support import temporary_directory

        with self.assertRaises(PlainEDAError) as caught:
            Schematic("s", "S", (Page("p1", "Same"), Page("p2", "Same")))
        self.assertEqual(caught.exception.diagnostic.code, "DUPLICATE_ID")

        slash_sch = Schematic(
            "s2",
            "S2",
            (Page("p1", "c"), Page("p2", "b/c")),
            root="a/b",
            scenes=(Scene("a/b", ("p1",)), Scene("a", ("p2",))),
        )
        with temporary_directory() as root:
            path = root / "design.xml"
            write_design(slash_sch, path)
            restored = read_design(path)
        self.assertEqual(len(restored.pages), 2)

    def test_page_loader_rejects_duplicate_symbol_identities(self):
        from plaineda.core.diagnostics import PlainEDAError
        from plaineda.schematic.engine import load_page
        from plaineda.symbol.engine import write_source as write_symbol
        from plaineda.symbol.model import Symbol, Unit
        from tests.support import temporary_directory

        with temporary_directory() as root:
            write_symbol(Symbol("dup", "A", (Unit("u1"),)), root / "a.toml")
            write_symbol(Symbol("dup", "B", (Unit("u1"),)), root / "b.toml")
            page = root / "page.toml"
            page.write_text(
                'schema = "plaineda/schematic-page/1"\n'
                'id = "p1"\nname = "P1"\n'
                '[[symbols]]\nschema = "plaineda/symbol/1"\nfile = "a.toml"\n'
                '[[symbols]]\nschema = "plaineda/symbol/1"\nfile = "b.toml"\n',
                encoding="utf-8",
            )
            with self.assertRaises(PlainEDAError) as caught:
                load_page(page)
            self.assertEqual(caught.exception.diagnostic.code, "DUPLICATE_ID")


if __name__ == "__main__":
    unittest.main()
