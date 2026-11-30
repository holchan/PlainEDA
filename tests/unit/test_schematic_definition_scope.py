"""Schematic Pages only resolve root or locally owned Symbol definitions."""

import io
import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps
from plaineda.core.geometry import Point
from plaineda.schematic.connectivity import compile, split_wires
from plaineda.schematic.model import (
    SCHEMA,
    Connection,
    ConnectionRole,
    Instance,
    Page,
    Schematic,
    Wire,
    wire_selector,
)
from plaineda.schematic.source import load, load_page, page_source_data, write_source
from plaineda.symbol.model import PhysicalMapping, Pin, Role, Symbol, Unit, View
from plaineda.symbol.source import source_data as symbol_source_data
from tests.support import temporary_directory


def point(x, y):
    return Point(Decimal(x), Decimal(y))


def connector_page(
    *,
    count=1,
    role=ConnectionRole.PORT,
    hotspot=(0, 0),
    bus=False,
    name=None,
    rotation=0,
    mirror=False,
):
    pins = tuple(
        Pin(
            f"pin-{index}",
            "",
            index,
            point(-10, index * 10),
            point(hotspot[0] + index * 10, hotspot[1]),
            bus=bus,
        )
        for index in range(count)
    )
    definition = Symbol(
        "contact", "Contact", (Unit("main", (View("normal", pins),)),), role=Role(role.value)
    )
    connection = Connection(
        role,
        name if name is not None else ("D[1..0]" if bus else "IO"),
        definition.id,
        point(100, 100),
        rotation=rotation,
        mirror=mirror,
    )
    return Page(
        "p",
        "Page",
        wires=(Wire((point(90, 100), point(130, 100)), bus=bus),),
        connections=(connection,),
        symbols=(definition,),
    )


def write_pair(root, page, *, root_symbol=False):
    definitions = page.symbols if root_symbol else ()
    if root_symbol:
        page = replace(page, symbols=())
    page_path = root / "page.toml"
    page_path.write_text(dumps(page_source_data(page)), encoding="utf-8")
    schematic = Table(
        (
            ("id", "design"),
            ("name", "Design"),
            ("pages", (Table((("file", "page.toml"),)),)),
            ("schema", SCHEMA),
            ("symbols", tuple(symbol_source_data(symbol) for symbol in definitions)),
        )
    )
    path = root / "schematic.toml"
    path.write_text(dumps(schematic), encoding="utf-8")
    return page_path, path


def validate(path):
    from plaineda.cli import main

    output, errors = io.StringIO(), io.StringIO()
    with redirect_stdout(output), redirect_stderr(errors):
        status = main(["validate", "--portable", str(path), "--json"])
    return status, json.loads(output.getvalue())


class SchematicDefinitionScopeTests(unittest.TestCase):
    def test_page_local_definition_is_available_to_its_own_instances(self):
        local = Symbol("local", "Local", (Unit("main"),))
        owner = Page(
            "owner",
            "Owner",
            (Instance("U1", "local", "main", Point(0, 0)),),
            symbols=(local,),
        )

        value = Schematic("design", "Design", (owner,))

        self.assertEqual(value.pages[0].symbols, (local,))

    def test_root_definition_is_available_to_instances_on_each_page(self):
        shared = Symbol("shared", "Shared", (Unit("main"),))
        pages = tuple(
            Page(
                key,
                name,
                (Instance(f"U{index}", "shared", "main", Point(0, 0)),),
            )
            for index, (key, name) in enumerate((("one", "One"), ("two", "Two")), start=1)
        )

        value = Schematic("design", "Design", pages, symbols=(shared,))

        self.assertEqual(value.definitions, (shared,))

    def test_page_cannot_resolve_a_sibling_pages_private_definition(self):
        private = Symbol("private", "Private", (Unit("main"),))
        owner = Page("owner", "Owner", symbols=(private,))
        consumer = Page(
            "consumer",
            "Consumer",
            (Instance("U1", "private", "main", Point(0, 0)),),
        )

        with self.assertRaises(PlainEDAError) as caught:
            Schematic("design", "Design", (owner, consumer))

        self.assertEqual(caught.exception.diagnostic.code, "REFERENCE_NOT_FOUND")
        self.assertEqual(caught.exception.diagnostic.location, "U1")

    def test_connection_definition_role_must_match_its_special_connection_role(self):
        roles = (
            (ConnectionRole.GLOBAL, Role.GLOBAL),
            (ConnectionRole.OFFPAGE, Role.OFFPAGE),
            (ConnectionRole.PORT, Role.PORT),
            (ConnectionRole.ERC, Role.ERC),
            (ConnectionRole.BOOKMARK, Role.BOOKMARK),
            (ConnectionRole.TITLEBLOCK, Role.TITLEBLOCK),
        )
        symbols = tuple(
            Symbol(
                f"symbol-{index}",
                f"Symbol {index}",
                (Unit("main", (View("normal", (Pin("p", "", 0, point(0, 0), point(0, 0)),)),)),),
                role=symbol_role,
            )
            for index, (_, symbol_role) in enumerate(roles)
        )
        connections = tuple(
            Connection(connection_role, f"CONNECTION_{index}", symbol.id, Point(0, 0))
            for index, ((connection_role, _), symbol) in enumerate(zip(roles, symbols, strict=True))
        )

        Schematic(
            "design",
            "Design",
            (Page("page", "Page", connections=connections),),
            symbols=symbols,
        )

        for connection_role, _ in roles:
            with self.subTest(connection_role=connection_role):
                wrong = Symbol("wrong", "Wrong", role=Role.PIN_SHAPE)
                connection = Connection(connection_role, "CONNECTION", wrong.id, Point(0, 0))
                with self.assertRaises(PlainEDAError) as caught:
                    Schematic(
                        "design",
                        "Design",
                        (Page("page", "Page", connections=(connection,)),),
                        symbols=(wrong,),
                    )

                self.assertEqual(
                    caught.exception.diagnostic.code, "CONNECTION_SYMBOL_ROLE_MISMATCH"
                )
                self.assertEqual(caught.exception.diagnostic.location, "page/connections[0]")

    def test_source_roundtrip_keeps_page_private_symbol_private(self):
        from decimal import Decimal as D

        from plaineda.schematic.comparison import state as schematic_state
        from plaineda.schematic.engine import load, write_source
        from tests.support import temporary_directory

        private = Symbol("private", "Private", (Unit("main"),))
        owner = Page(
            "owner",
            "Owner",
            (Instance("U1", "private", "main", Point(D(0), D(0))),),
            symbols=(private,),
        )
        consumer = Page("consumer", "Consumer")
        original = Schematic("scoped", "Scoped", (owner, consumer))
        with temporary_directory() as root:
            restored = load(write_source(original, root / "schematic.toml")).value
        self.assertEqual(restored.symbols, ())
        self.assertEqual(restored.pages[0].symbols, original.pages[0].symbols)

        promoted = Schematic(
            "scoped",
            "Scoped",
            (
                Page("owner", "Owner", (Instance("U1", "private", "main", Point(D(0), D(0))),)),
                consumer,
            ),
            symbols=(private,),
        )
        self.assertNotEqual(schematic_state(original), schematic_state(promoted))

    def test_connector_hotspot_selects_wire_and_split(self):
        for hotspot, selected in (((0, 0), 0), ((0, 10), 1)):
            with self.subTest(hotspot=hotspot), temporary_directory() as root:
                page = connector_page(hotspot=hotspot)
                page = replace(page, wires=(*page.wires, Wire((point(90, 110), point(130, 110)))))
                paths = write_pair(root, page)
                for path in paths:
                    self.assertEqual(validate(path)[0], 0)
                self.assertEqual(load_page(paths[0]).value, page)
                design = load(paths[1]).value
                nets = compile(design).nets
                for index in range(2):
                    net = next(net for net in nets if ("p", wire_selector(index)) in net.wires)
                    self.assertEqual("IO" in net.names, index == selected)
                segments = split_wires(page, page.symbols)
                contact = point(100, 100 + selected * 10)
                self.assertEqual(len(segments), 3)
                self.assertEqual(sum(contact in wire.points for wire in segments), 2)
                self.assertIn(page.wires[1 - selected], segments)
                restored = load(write_source(design, root / "copy.toml")).value
                self.assertEqual(compile(restored), compile(design))

    def test_zero_and_multiple_pins_are_located_and_refused_everywhere(self):
        for role in (ConnectionRole.PORT, ConnectionRole.GLOBAL, ConnectionRole.OFFPAGE):
            for count in (0, 2):
                with self.subTest(role=role, count=count), temporary_directory() as root:
                    page = connector_page(count=count, role=role)
                    paths = write_pair(root, page)
                    for path in paths:
                        status, result = validate(path)
                        self.assertEqual(status, 1, result)
                        diagnostic = result
                        self.assertEqual(diagnostic["error"], "CONNECTION_INTERFACE_UNSUPPORTED")
                        self.assertIn(str(paths[0]), diagnostic["location"])
                        self.assertIn("connections[0]", diagnostic["location"])
                        self.assertIn("contact", diagnostic["message"])
                        self.assertIn(f"{count} pins", diagnostic["message"])
                        self.assertIn("exactly one pin", diagnostic["remedy"])
                    for operation in (
                        lambda paths=paths: load_page(paths[0]),
                        lambda paths=paths: load(paths[0]),
                        lambda paths=paths: load(paths[1]),
                        lambda page=page: compile(Schematic("design", "Design", (page,))),
                        lambda page=page: split_wires(page, page.symbols),
                        lambda page=page, root=root: write_source(
                            Schematic("design", "Design", (page,)), root / "out.toml"
                        ),
                    ):
                        with self.assertRaises(PlainEDAError) as caught:
                            operation()
                        self.assertEqual(
                            caught.exception.diagnostic.code, "CONNECTION_INTERFACE_UNSUPPORTED"
                        )
                    self.assertFalse((root / "out.toml").exists())

    def test_nonelectrical_roles_keep_role_checks_without_wire_contacts(self):
        for role in (ConnectionRole.BOOKMARK, ConnectionRole.ERC, ConnectionRole.TITLEBLOCK):
            with self.subTest(role=role), temporary_directory() as root:
                page = connector_page(count=0, role=role)
                for path in write_pair(root, page):
                    self.assertEqual(validate(path)[0], 0)
                self.assertEqual(split_wires(page, page.symbols), page.wires)
                self.assertTrue(
                    all("IO" not in net.names for net in compile(load(path).value).nets)
                )

    def test_root_scope_and_scalar_or_bus_interfaces(self):
        for role in (ConnectionRole.PORT, ConnectionRole.GLOBAL, ConnectionRole.OFFPAGE):
            for bus in (False, True):
                with self.subTest(role=role, bus=bus), temporary_directory() as root:
                    page = connector_page(role=role, bus=bus)
                    standalone, containing = write_pair(root, page, root_symbol=True)
                    self.assertEqual(validate(containing)[0], 0)
                    status, result = validate(standalone)
                    self.assertEqual(status, 1)
                    self.assertEqual(result["error"], "REFERENCE_NOT_FOUND")
                    design = load(containing).value
                    graph = compile(design)
                    if bus:
                        self.assertEqual(
                            set(graph.bus_wire_nets),
                            {("p", wire_selector(0), 0), ("p", wire_selector(0), 1)},
                        )
                    else:
                        self.assertIn("IO", graph.nets[0].names)
                    self.assertEqual(len(split_wires(design.pages[0], design.symbols)), 2)

    def test_bus_scalar_and_role_diagnostics_remain_distinct(self):
        for bus, name in ((False, "D[1..0]"), (True, "IO")):
            with self.subTest(bus=bus), temporary_directory() as root:
                page = connector_page(bus=bus, name=name)
                for path in write_pair(root, page):
                    status, result = validate(path)
                    self.assertEqual(status, 1)
                    self.assertEqual(result["error"], "CONNECTION_BUS_SCALAR_MISMATCH")
                with self.assertRaises(PlainEDAError) as caught:
                    split_wires(page, page.symbols)
                self.assertEqual(caught.exception.diagnostic.code, "CONNECTION_BUS_SCALAR_MISMATCH")
        with temporary_directory() as root:
            page = connector_page()
            page = replace(page, symbols=(replace(page.symbols[0], role=Role.BOOKMARK),))
            for path in write_pair(root, page):
                status, result = validate(path)
                self.assertEqual(status, 1)
                self.assertEqual(result["error"], "CONNECTION_SYMBOL_ROLE_MISMATCH")

    def test_transformed_hotspot_splits_only_its_conductor_class(self):
        poses = (
            (0, False, (105, 110)),
            (90, False, (110, 135)),
            (180, False, (135, 120)),
            (270, False, (120, 105)),
            (0, True, (135, 110)),
            (90, True, (110, 105)),
            (180, True, (105, 120)),
            (270, True, (120, 135)),
        )
        for bus in (False, True):
            for rotation, mirror, expected in poses:
                with (
                    self.subTest(bus=bus, rotation=rotation, mirror=mirror),
                    temporary_directory() as root,
                ):
                    page = connector_page(
                        bus=bus, hotspot=(5, 10), rotation=rotation, mirror=mirror
                    )
                    symbol = page.symbols[0]
                    view = replace(
                        symbol.units[0].views[0], bounds=(point(0, 0), point(40, 30))
                    )
                    symbol = replace(symbol, units=(Unit("main", (view,)),))
                    at = point(*expected)
                    wire = Wire((point(at.x - 10, at.y), point(at.x + 10, at.y)), bus=bus)
                    other_class = replace(wire, bus=not bus)
                    page = replace(page, wires=(wire, other_class), symbols=(symbol,))
                    page_path, path = write_pair(root, page)
                    self.assertEqual(validate(page_path)[0], 0)
                    design = load(path).value
                    graph = compile(design)
                    if bus:
                        self.assertEqual(
                            set(graph.bus_wire_nets),
                            {("p", wire_selector(0), 0), ("p", wire_selector(0), 1)},
                        )
                        scalar = next(
                            net for net in graph.nets if ("p", wire_selector(1)) in net.wires
                        )
                        self.assertFalse(scalar.names)
                    else:
                        scalar = next(
                            net for net in graph.nets if ("p", wire_selector(0)) in net.wires
                        )
                        self.assertIn("IO", scalar.names)
                        self.assertFalse(graph.bus_wire_nets)
                    segments = split_wires(design.pages[0], design.pages[0].symbols)
                    self.assertEqual(len(segments), 3)
                    self.assertIn(other_class, segments)
                    self.assertEqual(sum(at in segment.points for segment in segments), 2)

    def test_only_first_unit_normal_view_defines_connector_interface(self):
        for count in (0, 1, 2):
            with self.subTest(count=count), temporary_directory() as root:
                page = connector_page(count=count)
                valid_pins = connector_page().symbols[0].units[0].views[0].pins
                symbol = page.symbols[0]
                first = replace(
                    symbol.units[0], views=(symbol.units[0].views[0], View("convert", valid_pins))
                )
                second = Unit("second", (View("normal", valid_pins),))
                page = replace(
                    page,
                    symbols=(
                        replace(
                            symbol,
                            units=(first, second),
                            mappings=(PhysicalMapping(first.id), PhysicalMapping(second.id)),
                        ),
                    ),
                )
                for path in write_pair(root, page):
                    status, result = validate(path)
                    self.assertEqual(status, 0 if count == 1 else 1)
                    if count != 1:
                        self.assertEqual(result["error"], "CONNECTION_INTERFACE_UNSUPPORTED")
                if count == 1:
                    self.assertEqual(len(split_wires(page, page.symbols)), 2)

    def test_forwarded_page_diagnostic_names_declaring_file(self):
        with temporary_directory() as root:
            page_path, schematic_path = write_pair(root, connector_page(count=2))
            directory = root / "declared"
            directory.mkdir()
            declaring = directory / "page.toml"
            declaring.write_bytes(page_path.read_bytes())
            page_path.write_text('file = "declared/page.toml"\n', encoding="utf-8")
            for path in (page_path, schematic_path):
                status, result = validate(path)
                self.assertEqual(status, 1)
                self.assertEqual(result["error"], "CONNECTION_INTERFACE_UNSUPPORTED")
                self.assertEqual(result["location"], f"{declaring}: p/connections[0]")


if __name__ == "__main__":
    unittest.main()
