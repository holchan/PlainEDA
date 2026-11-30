"""Derived native wire subdivisions preserve authored topology and bus member order."""

import sys
import tomllib
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import DrawingLine, Point
from plaineda.native.capture.semantics import schematic_state
from plaineda.native.capture.topology import NativeMember, NativeWire, Observation, verify
from plaineda.schematic.comparison import state as source_state
from plaineda.schematic.connectivity import compile, split_wires
from plaineda.schematic.model import (
    Alias,
    Bus,
    Connection,
    ConnectionRole,
    Instance,
    Page,
    Scene,
    Schematic,
    Wire,
)
from plaineda.schematic.source import load, write_source
from plaineda.schematic.spans import merged, overlap
from plaineda.symbol.model import Graphic, Pin, Role, Stroke, Symbol, Unit, View


def point(x, y):
    return Point(D(x), D(y))


def scene(wires):
    return Schematic("test", "Test", (Page("p", "Page", wires=wires),))


class WireSourcePresentationTests(unittest.TestCase):
    def setUp(self):
        self.wires = tuple(
            Wire(
                (point(10, index * 20), point(110, index * 20)),
                bus=bus,
                style=style,
                width=width,
            )
            for index, (bus, style, width) in enumerate(
                (bus, style, width)
                for bus in (False, True)
                for style in ("solid", "default", "dash")
                for width in range(4)
            )
        )
        self.graphic = Graphic(DrawingLine(point(10, 500), point(110, 510)))
        self.page = Page("p", "Page", wires=self.wires, graphics=(self.graphic,))

    def assert_source_roundtrip(self, *, split):
        pages = (self.page, Page("second", "Second")) if split else (self.page,)
        value = Schematic("test", "Test", pages)
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "schematic.toml"
            write_source(value, path)
            root = tomllib.loads(path.read_text(encoding="utf-8"))
            if split:
                page_path = path.parent / root["pages"][0]["file"]
                row = tomllib.loads(page_path.read_text(encoding="utf-8"))
            else:
                row = root["pages"][0]
            for wire, encoded in zip(self.wires, row["wires"], strict=True):
                with self.subTest(split=split, bus=wire.bus, style=wire.style, width=wire.width):
                    self.assertEqual("style" in encoded, wire.style != "default")
                    self.assertEqual("width" in encoded, wire.width != 3)
                    if "style" in encoded:
                        self.assertEqual(encoded["style"], wire.style)
                    if "width" in encoded:
                        self.assertEqual(encoded["width"], wire.width)
            graphic = row["graphics"][0]
            for field in ("style", "width", "fill", "hatch"):
                self.assertNotIn(field, graphic)

            reloaded = load(path).value
            self.assertEqual(reloaded.pages, value.pages)
            self.assertEqual(reloaded.pages[0].graphics[0].stroke, Stroke("solid", 0))
            self.assertEqual(schematic_state(reloaded), schematic_state(value))

            before = {file: file.read_bytes() for file in path.parent.rglob("*.toml")}
            write_source(reloaded, path)
            self.assertEqual(
                {file: file.read_bytes() for file in path.parent.rglob("*.toml")}, before
            )

    def test_inline_page_preserves_wire_defaults_independently_of_drawing_stroke(self):
        self.assert_source_roundtrip(split=False)

    def test_split_page_preserves_wire_defaults_independently_of_drawing_stroke(self):
        self.assert_source_roundtrip(split=True)

    def test_source_presentation_edits_change_capture_projection(self):
        value = Schematic("test", "Test", (self.page,))
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "schematic.toml"
            write_source(value, path)
            original = path.read_text(encoding="utf-8")
            for field, old, new in (
                ("wire style", 'style = "solid"', 'style = "default"'),
                ("wire width", "width = 0", "width = 3"),
                ("drawing stroke", "[[pages.graphics]]", "[[pages.graphics]]\nwidth = 2"),
            ):
                with self.subTest(field=field):
                    self.assertIn(old, original)
                    path.write_text(original.replace(old, new, 1), encoding="utf-8")
                    changed = load(path).value
                    if field == "wire style":
                        expected_page = replace(
                            self.page,
                            wires=(replace(self.wires[0], style="default"), *self.wires[1:]),
                        )
                    elif field == "wire width":
                        expected_page = replace(
                            self.page,
                            wires=(replace(self.wires[0], width=3), *self.wires[1:]),
                        )
                    else:
                        expected_page = replace(
                            self.page, graphics=(replace(self.graphic, stroke=Stroke(width=2)),)
                        )
                    self.assertEqual(changed.pages, (expected_page,))
                    self.assertNotEqual(schematic_state(changed), schematic_state(value))


class WireRulesTests(unittest.TestCase):
    def test_alias_text_position_does_not_change_explicit_wire_ownership(self):
        alias = Alias("SIGNAL", point(25, -10))
        authored = Wire((point(0, 0), point(100, 0)), aliases=(alias,))
        branch = Wire((point(50, 0), point(50, 50)))
        value = scene((authored, branch))
        net = compile(value).nets[0]
        self.assertEqual(net.names, ("SIGNAL",))
        divided = split_wires(value.pages[0], ())
        self.assertEqual(sum(len(wire.aliases) for wire in divided), 1)
        self.assertEqual(next(wire.aliases[0] for wire in divided if wire.aliases), alias)
        self.assertEqual(schematic_state(value), schematic_state(scene(divided)))

    def test_branch_endpoint_connects_to_interior_and_native_split_is_equivalent(self):
        original = scene(
            (
                Wire((point(100, 100), point(300, 100))),
                Wire((point(200, 100), point(200, 200))),
            )
        )
        divided = scene(
            (
                Wire((point(100, 100), point(200, 100))),
                Wire((point(200, 100), point(300, 100))),
                Wire((point(200, 100), point(200, 200)), junctions=(point(200, 100),)),
            )
        )
        self.assertEqual(len(compile(original).nets), 1)
        self.assertEqual(schematic_state(original), schematic_state(divided))

    def test_interior_crossing_needs_junction_and_redundant_authored_dot_is_retained(self):
        first = Wire((point(0, 10), point(20, 10)))
        second = Wire((point(10, 0), point(10, 20)))
        crossing = scene((first, second))
        joined = scene((replace(first, junctions=(point(10, 10),)), second))
        self.assertEqual(len(compile(crossing).nets), 2)
        self.assertEqual(len(compile(joined).nets), 1)
        self.assertNotEqual(schematic_state(crossing), schematic_state(joined))
        dot = scene((replace(first, junctions=(first.points[0],)),))
        self.assertNotEqual(schematic_state(scene((first,))), schematic_state(dot))

    def test_bus_endpoint_cannot_turn_a_scalar_crossing_into_a_short(self):
        at = point(200, 200)
        horizontal = Wire((point(100, 200), point(300, 200)))
        vertical = Wire((point(200, 100), point(200, 300)))
        bus = Wire((at, point(300, 300)), bus=True)
        authored = scene((horizontal, vertical, bus))
        divided = split_wires(authored.pages[0], ())
        self.assertCountEqual(divided, (horizontal, vertical, bus))
        self.assertEqual(len(compile(authored).nets), 3)
        self.assertEqual(len(compile(scene(divided)).nets), 3)

        scalar_branch = replace(bus, bus=False)
        actual_branch = scene((horizontal, vertical, scalar_branch))
        divided_branch = split_wires(actual_branch.pages[0], ())
        self.assertEqual(len(divided_branch), 5)
        self.assertEqual(len(compile(scene(divided_branch)).nets), 1)

    def test_scalar_endpoint_cannot_turn_a_bus_crossing_into_a_short(self):
        at = point(200, 200)
        horizontal = Wire((point(100, 200), point(300, 200)), bus=True)
        vertical = Wire((point(200, 100), point(200, 300)), bus=True)
        scalar = Wire((at, point(300, 300)))
        authored = scene((horizontal, vertical, scalar))
        divided = split_wires(authored.pages[0], ())
        self.assertCountEqual(divided, (horizontal, vertical, scalar))
        self.assertEqual(len(compile(authored).nets), 3)
        self.assertEqual(len(compile(scene(divided)).nets), 3)

        bus_branch = replace(scalar, bus=True)
        actual_branch = scene((horizontal, vertical, bus_branch))
        divided_branch = split_wires(actual_branch.pages[0], ())
        self.assertEqual(len(divided_branch), 5)
        self.assertEqual(len(compile(scene(divided_branch)).nets), 1)

    def test_bus_and_no_connect_pins_cannot_connect_unrelated_scalar_crossings(self):
        horizontal = Wire((point(100, 200), point(300, 200)))
        vertical = Wire((point(200, 100), point(200, 300)))
        terminal = Pin("terminal", "TERMINAL", 0, point(0, 10), point(0, 0))
        for pin in (
            replace(terminal, bus=True, name="DATA[1..0]"),
            replace(terminal, no_connect=True),
        ):
            with self.subTest(pin=pin):
                unit = Unit("local", (View("normal", (pin,)),))
                instance = Instance("U1", unit, unit.id, point(200, 200))
                page = Page("p", "Page", (instance,), (horizontal, vertical))
                self.assertCountEqual(split_wires(page, ()), (horizontal, vertical))
                expected_nets = 5 if pin.bus else 2
                design = Schematic("pin-crossing", "Pin crossing", (page,))
                self.assertEqual(len(compile(design).nets), expected_nets)

        unit = Unit("local", (View("normal", (terminal,)),))
        instance = Instance("U1", unit, unit.id, point(200, 200))
        page = Page("p", "Page", (instance,), (horizontal, vertical))
        self.assertEqual(len(split_wires(page, ())), 4)
        self.assertEqual(len(compile(Schematic("pin-branch", "Pin branch", (page,))).nets), 1)

    def test_only_electrical_connection_roles_create_wire_split_points(self):
        at = point(200, 200)
        horizontal = Wire((point(100, 200), point(300, 200)))
        vertical = Wire((point(200, 100), point(200, 300)))
        pin = Pin("pin", "PIN", 0, point(0, 0), point(0, 0))
        unit = Unit("main", (View("normal", (pin,)),))
        for connection_role, symbol_role in (
            (ConnectionRole.ERC, Role.ERC),
            (ConnectionRole.BOOKMARK, Role.BOOKMARK),
            (ConnectionRole.TITLEBLOCK, Role.TITLEBLOCK),
        ):
            with self.subTest(connection_role=connection_role):
                symbol = Symbol("special", "Special", (unit,), symbol_role)
                connection = Connection(connection_role, "MARK", symbol.id, at)
                page = Page("p", "Page", wires=(horizontal, vertical), connections=(connection,))
                self.assertCountEqual(split_wires(page, (symbol,)), (horizontal, vertical))

        port = Symbol("port", "Port", (unit,), Role.PORT)
        connection = Connection(ConnectionRole.PORT, "LOCAL", port.id, at)
        page = Page("p", "Page", wires=(horizontal, vertical), connections=(connection,))
        self.assertEqual(len(split_wires(page, (port,))), 4)
        design = Schematic("local-port", "Local port", (page,), symbols=(port,))
        self.assertEqual(len(compile(design).nets), 1)

    def test_source_and_native_comparison_retain_junction_conductor_class(self):
        at = point(200, 200)
        scalar = Wire((point(100, 200), point(300, 200)))
        bus = Wire((point(200, 100), point(200, 300)), bus=True)
        scalar_dot = scene((replace(scalar, junctions=(at,)), bus))
        bus_dot = scene((scalar, replace(bus, junctions=(at,))))
        self.assertNotEqual(source_state(scalar_dot), source_state(bus_dot))
        self.assertNotEqual(schematic_state(scalar_dot), schematic_state(bus_dot))

    def test_source_comparison_tracks_junction_location_not_wire_storage_owner(self):
        location = point(200, 100)
        horizontal_left = Wire((point(100, 100), location), junctions=(location,))
        horizontal_right = Wire((location, point(300, 100)))
        branch = Wire((location, point(200, 200)))
        authored = scene((horizontal_left, horizontal_right, branch))
        observed = scene(
            (
                replace(horizontal_left, junctions=()),
                horizontal_right,
                replace(branch, junctions=(location,)),
            )
        )
        native_g1 = scene(
            (
                horizontal_left,
                replace(horizontal_right, junctions=(location,)),
                branch,
            )
        )
        native_g2 = scene(
            (
                horizontal_left,
                horizontal_right,
                replace(branch, junctions=(location,)),
            )
        )

        self.assertEqual(source_state(authored), source_state(observed))
        self.assertEqual(source_state(native_g1), source_state(native_g2))
        moved = scene(
            (
                replace(horizontal_left, junctions=()),
                horizontal_right,
                replace(branch, junctions=(point(200, 150),)),
            )
        )
        self.assertNotEqual(source_state(authored), source_state(moved))
        removed = scene((replace(horizontal_left, junctions=()), horizontal_right, branch))
        self.assertNotEqual(source_state(authored), source_state(removed))

    def test_bus_lexeme_is_preserved_and_range_order_is_explicit(self):
        for name in ("DATA[3:0]", "DATA[3..0]"):
            bus = Bus.parse(name)
            self.assertEqual(bus.name, name)
            self.assertEqual(bus.members, ("DATA3", "DATA2", "DATA1", "DATA0"))
        self.assertEqual(Bus.parse("D[0..2]").members, ("D0", "D1", "D2"))
        for name in ("D[1]", "D[0,1]", "D[0..65536]", "D[0:1]trailing"):
            with self.assertRaises(PlainEDAError):
                Bus.parse(name)

    def test_contained_disjoint_and_overlapping_bus_sources(self):
        def members(*names):
            wire = Wire(
                (point(0, 0), point(100, 0)),
                True,
                aliases=tuple(Alias(name, point(0, 0)) for name in names),
            )
            return next(n for n in compile(scene((wire,))).nets if n.bus_members).bus_members

        self.assertEqual(members("A[0..1]", "A[0..2]"), ("A0", "A1", "A2"))
        self.assertEqual(members("A[0..1]", "A[3..5]"), ("A3", "A4", "A5", "A0", "A1"))
        self.assertEqual(members("A[0..2]", "A[1..3]"), ("A0", "A1", "A2", "A3"))
        self.assertEqual(
            members("A[0..1]", "B[2..3]", "B[0..7]"),
            ("A0", "A1", "B2", "B3", "B4", "B5", "B6", "B7"),
        )


class NativeBusComparisonTests(unittest.TestCase):
    def test_same_named_bus_on_pages_in_one_scene_stays_page_local(self):
        bus = Wire(
            (point(0, 0), point(100, 0)),
            True,
            aliases=(Alias("D[1..0]", point(0, 0)),),
        )
        value = Schematic(
            "scope",
            "Scope",
            (Page("first", "First", wires=(bus,)), Page("second", "Second", wires=(bus,))),
            root="same",
            scenes=(Scene("same", ("first", "second")),),
        )

        nets = compile(value).nets
        buses = tuple(net for net in nets if net.bus_members)
        member_names = tuple(net.names[0] for net in nets if not net.bus_members and net.names)

        self.assertEqual(len(buses), 2)
        self.assertEqual({net.wires[0][0] for net in buses}, {"first", "second"})
        self.assertEqual(len(nets), 6)
        self.assertCountEqual(member_names, ("D1", "D0", "D1", "D0"))

    def setUp(self):
        self.value = scene(
            (
                Wire(
                    (point(0, 0), point(100, 0)),
                    True,
                    aliases=(Alias("D[1..0]", point(0, 0)),),
                ),
                Wire((point(200, 0), point(250, 0)), aliases=(Alias("D0", point(200, 0)),)),
            )
        )
        self.bus = NativeWire(
            "main", "Page", point(0, 0), point(100, 0), 1, "D[1..0]", "", "D[1..0]", False, True
        )
        scalar = NativeWire("main", "Page", point(200, 0), point(250, 0), 3, "D0", "", "D0", False)
        self.members = tuple(
            NativeMember(
                "main", "Page", point(0, 0), point(100, 0), index, index + 2, name, "", name, False
            )
            for index, name in enumerate(("D1", "D0"))
        )
        self.observation = Observation((), (self.bus, scalar), self.members)

    def test_independent_member_order_and_scalar_association_pass(self):
        verify(self.value, self.observation)

    def test_missing_swapped_named_and_disconnected_members_fail(self):
        for members in (
            self.members[:1],
            tuple(replace(m, index=1 - m.index) for m in self.members),
            (replace(self.members[0], effective_name="OTHER"), self.members[1]),
            (self.members[0], replace(self.members[1], group=99)),
            (replace(self.members[0], authored_name="OTHER"), self.members[1]),
        ):
            with self.assertRaises(PlainEDAError):
                verify(self.value, replace(self.observation, members=members))
        with self.assertRaises(PlainEDAError):
            verify(
                self.value,
                replace(
                    self.observation,
                    wires=(
                        replace(self.bus, bus=False),
                        self.observation.wires[1],
                    ),
                ),
            )


class NativeMergedSpanTests(unittest.TestCase):
    def setUp(self):
        self.value = scene(
            (
                Wire((point(0, 0), point(50, 0))),
                Wire((point(50, 0), point(100, 0))),
            )
        )
        self.fact = NativeWire("main", "Page", point(0, 0), point(100, 0), 1, "N1", "", "N1", False)

    def test_native_merged_span_preserves_exact_geometry_and_field_payloads(self):
        verify(self.value, Observation((), (self.fact,)))
        combined = scene((Wire((point(0, 0), point(100, 0))),))
        self.assertEqual(schematic_state(self.value), schematic_state(combined))
        changed = replace(self.value.pages[0].wires[1], width=2)
        self.assertNotEqual(
            schematic_state(self.value),
            schematic_state(
                scene(
                    (
                        self.value.pages[0].wires[0],
                        changed,
                    )
                )
            ),
        )

    def test_merged_observation_cannot_hide_gap_short_extra_extent_or_wrong_class(self):
        gap = scene((Wire((point(0, 0), point(40, 0))), Wire((point(60, 0), point(100, 0)))))
        with self.assertRaises(PlainEDAError):
            verify(gap, Observation((), (self.fact,)))
        for fact in (
            replace(self.fact, end=point(110, 0)),
            replace(self.fact, end=point(90, 0)),
            replace(self.fact, end=point(0, 0)),
            replace(self.fact, bus=True),
        ):
            with self.assertRaises(PlainEDAError):
                verify(self.value, Observation((), (fact,)))

    def test_span_union_uses_exact_decimal_lines(self):
        first = (point("0", "0"), point("0.3", "0.1"))
        second = (first[1], point("0.9", "0.3"))
        self.assertEqual(merged((first, second)), ((first[0], second[1]),))
        changed = (second[0], point("0.9", "0.30000000000000000001"))
        self.assertEqual(len(merged((first, changed))), 2)
        self.assertIsNone(overlap(first, changed))

    def test_alias_transfer_and_bus_member_partial_or_conflicting_spans_fail(self):
        wire_a = Wire((point(0, 0), point(10, 0)), aliases=(Alias("POWER", point(50, 50)),))
        wire_b = Wire((point(0, 10), point(10, 10)))
        first = scene((wire_a, wire_b))
        moved = scene(
            (
                Wire((point(0, 0), point(10, 0))),
                Wire((point(0, 10), point(10, 10)), aliases=(Alias("POWER", point(50, 50)),)),
            )
        )
        self.assertNotEqual(schematic_state(first), schematic_state(moved))

        obs_moved = Observation(
            (),
            (
                NativeWire("main", "Page", point(0, 0), point(10, 0), 1, "N1", "", "N1", False),
                NativeWire(
                    "main", "Page", point(0, 10), point(10, 10), 2, "POWER", "", "POWER", False
                ),
            ),
        )
        with self.assertRaises(PlainEDAError):
            verify(first, obs_moved)

        # Conflicting coincident wire groups fail closed.
        single = scene((Wire((point(0, 0), point(100, 0))),))
        with self.assertRaises(PlainEDAError):
            verify(single, Observation((), (self.fact, replace(self.fact, group=2))))

        # Partial or overextended bus member fragments fail; split full coverage passes.
        bus_design = scene(
            (
                Wire((point(0, 0), point(100, 0)), True, aliases=(Alias("D[1..0]", point(0, 0)),)),
            )
        )
        bus_wire = NativeWire(
            "main", "Page", point(0, 0), point(100, 0), 1, "D[1..0]", "", "D[1..0]", False, True
        )
        full_members = (
            NativeMember("main", "Page", point(0, 0), point(100, 0), 0, 2, "D1", "", "D1", False),
            NativeMember("main", "Page", point(0, 0), point(100, 0), 1, 3, "D0", "", "D0", False),
        )
        verify(bus_design, Observation((), (bus_wire,), full_members))
        split_members = (
            NativeMember("main", "Page", point(0, 0), point(40, 0), 0, 2, "D1", "", "D1", False),
            NativeMember("main", "Page", point(40, 0), point(100, 0), 0, 2, "D1", "", "D1", False),
            full_members[1],
        )
        verify(bus_design, Observation((), (bus_wire,), split_members))
        for bad_members in (
            (replace(full_members[0], end=point(50, 0)), full_members[1]),
            (replace(full_members[0], end=point(120, 0)), full_members[1]),
        ):
            with self.assertRaises(PlainEDAError):
                verify(bus_design, Observation((), (bus_wire,), bad_members))


if __name__ == "__main__":
    unittest.main()
