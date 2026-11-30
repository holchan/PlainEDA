"""Hierarchy expansion is checked against independently supplied native FlatNet facts."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.geometry import Point
from plaineda.native.capture.flat import Observation, Occurrence, decode, verify
from plaineda.native.capture.flat import Pin as NativePin
from plaineda.schematic.connectivity import compile
from plaineda.schematic.hierarchy import data as flat_data
from plaineda.schematic.hierarchy import occurrence_paths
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
    data,
    from_data,
)
from plaineda.schematic.source import load, write_source
from plaineda.symbol.model import PhysicalMapping, Pin, Role, Symbol, Unit, View
from tests.fixtures.capture_global_scope import scenario


def p(x, y):
    return Point(D(x), D(y))


class FlatHierarchyTests(unittest.TestCase):
    def test_explicit_connectors_isolate_globals_at_their_whole_scene_net(self):
        cases = (
            (scenario(), (("R1",), ("R2", "R3"))),
            (scenario(name="VDD"), (("R1",), ("R2", "R3"))),
            (scenario(second_page=True), (("R1",), ("R2", "R3", "R4"))),
            (scenario(ConnectionRole.OFFPAGE), (("R1",), ("R2",), ("R3",))),
            (scenario(None), (("R1", "R3"), ("R2",))),
            (scenario(None, alias=True), (("R1", "R3"), ("R2",))),
        )
        for value, expected in cases:
            with self.subTest(expected=expected, pages=len(value.pages)):
                flat = compile(value).flat
                self.assertIsNotNone(flat)
                self.assertEqual(
                    tuple(
                        sorted(tuple(sorted(pin.instance for pin in net.pins)) for net in flat.nets)
                    ),
                    expected,
                )

    def setUp(self):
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
                        ),
                    ),
                ),
            ),
            mappings=(PhysicalMapping("main", ((0, "1"), (1, "2"))),),
        )
        port = Symbol(
            "port",
            "Port",
            (Unit("main", (View("normal", (Pin("port", "port", 0, p(0, 0), p(0, 0)),)),)),),
            Role.PORT,
        )
        local = Unit("local", (View("normal", (Pin("IN", "IN", 0, p(0, 0), p(0, 0)),)),))
        self.first = Instance("X1", local, "local", p(100, 100), primitive=False, contents="child")
        second = replace(self.first, reference="X2", at=p(300, 100))
        parent = Page(
            "parent",
            "Parent",
            (
                Instance("D1", "leaf", "main", p(100, 100)),
                self.first,
                Instance("D2", "leaf", "main", p(300, 100)),
                second,
            ),
        )
        child = Page(
            "child-page",
            "Child",
            (Instance("R1", "leaf", "main", p(0, 0)),),
            connections=(Connection(ConnectionRole.PORT, "IN", "port", p(0, 0)),),
        )
        self.value = Schematic(
            "s",
            "S",
            (parent, child),
            (leaf, port),
            scenes=(Scene("main", ("parent",)), Scene("child", ("child-page",))),
        )
        occurrences = (
            Occurrence("root", "", "main", "", "", "", False),
            Occurrence("d1", "root", "main", "Parent", "D1", "", True),
            Occurrence("x1", "root", "main", "Parent", "X1", "", False),
            Occurrence("r1a", "x1", "child", "Child", "R1", "", True),
            Occurrence("d2", "root", "main", "Parent", "D2", "", True),
            Occurrence("x2", "root", "main", "Parent", "X2", "", False),
            Occurrence("r1b", "x2", "child", "Child", "R1", "", True),
        )
        pins = tuple(
            NativePin(owner, position, name, str(position + 1), "", False)
            for owner in ("d1", "r1a", "d2", "r1b")
            for position, name in enumerate(("P", "GND"))
        )
        joins = tuple(
            replace(
                pin,
                group="ground"
                if pin.name == "GND"
                else "first"
                if pin.owner in {"d1", "r1a"}
                else "second",
            )
            for pin in pins
        )
        self.actual = Observation(occurrences, pins, joins)

    def test_repeated_child_occurrences_keep_signals_separate_and_share_globals(self):
        flat = compile(self.value).flat
        self.assertIsNotNone(flat)
        self.assertEqual(sorted(len(net.pins) for net in flat.nets), [2, 2, 4])
        verify(self.value, self.actual)

    def test_missing_duplicate_reparented_and_wrong_primitive_occurrences_fail(self):
        for occurrences in (
            self.actual.occurrences[:-1],
            (*self.actual.occurrences, replace(self.actual.occurrences[-1], id="duplicate")),
            (*self.actual.occurrences[:-1], replace(self.actual.occurrences[-1], parent="x1")),
            (
                *self.actual.occurrences[:2],
                replace(self.actual.occurrences[2], primitive=True),
                *self.actual.occurrences[3:],
            ),
        ):
            with self.assertRaises(PlainEDAError):
                verify(self.value, replace(self.actual, occurrences=occurrences))

    def test_cross_occurrence_short_disconnect_and_changed_leaf_facts_fail(self):
        for joins in (
            tuple(
                replace(pin, group="first") if pin.name == "P" else pin for pin in self.actual.joins
            ),
            tuple(pin for pin in self.actual.joins if not (pin.owner == "r1a" and pin.name == "P")),
        ):
            with self.assertRaises(PlainEDAError):
                verify(self.value, replace(self.actual, joins=joins))
        with self.assertRaises(PlainEDAError):
            verify(
                self.value,
                replace(
                    self.actual,
                    pins=(replace(self.actual.pins[0], number="99"), *self.actual.pins[1:]),
                ),
            )

    def test_default_primitive_inherits_owner_and_explicit_true_stops_expansion(self):
        parent = replace(
            self.value.pages[0],
            instances=(
                self.value.pages[0].instances[0],
                replace(self.first, primitive=None),
                *self.value.pages[0].instances[2:],
            ),
        )
        inherited = replace(
            self.value,
            pages=(parent, self.value.pages[1]),
            defaults=Table((("drawn_primitive", False),)),
        )
        self.assertIn(("parent", "X1", "child-page", "R1"), occurrence_paths(inherited))
        primitive = replace(
            parent,
            instances=(
                parent.instances[0],
                replace(self.first, primitive=True),
                *parent.instances[2:],
            ),
        )
        self.assertNotIn(
            ("parent", "X1", "child-page", "R1"),
            occurrence_paths(replace(inherited, pages=(primitive, self.value.pages[1]))),
        )

    def test_terminal_occurrence_override_is_sparse_and_checks_effective_native_facts(self):
        override = OccurrenceOverride(
            ("parent", "X1", "child-page", "R1"),
            Table(),
            (
                TerminalOccurrenceOverride(
                    "P", Table((("BiasValue Current", " 0A "),)), name="EDITED", number="77"
                ),
            ),
        )
        value = replace(self.value, occurrence_overrides=(override,))
        self.assertEqual(from_data(data(value)), value)
        flat = compile(value).flat
        selected = [pin for net in flat.nets for pin in net.pins if pin.name == "EDITED"]
        self.assertEqual(len(selected), 1)
        self.assertEqual((selected[0].occurrence, selected[0].number), (override.path, "77"))

        def edited(pin):
            return (
                replace(pin, name="EDITED", number="77")
                if pin.owner == "r1a" and pin.position == 0
                else pin
            )

        actual = replace(
            self.actual,
            pins=tuple(map(edited, self.actual.pins)),
            joins=tuple(map(edited, self.actual.joins)),
        )
        verify(value, actual)
        with self.assertRaises(PlainEDAError):
            verify(value, self.actual)

    def test_occurrence_terminal_relations_reject_unknown_owner_pin_and_bus_member(self):
        path = ("parent", "X1", "child-page", "R1")
        for override in (
            OccurrenceOverride(("missing", "X1"), Table()),
            OccurrenceOverride((), Table(), (TerminalOccurrenceOverride("P"),)),
            OccurrenceOverride(path, Table(), (TerminalOccurrenceOverride("missing"),)),
            OccurrenceOverride(path, Table(), (TerminalOccurrenceOverride("P", member=0),)),
        ):
            with self.assertRaises(PlainEDAError):
                compile(replace(self.value, occurrence_overrides=(override,)))

    def test_flat_join_contradictions_and_nonempty_pin_group_fail(self):
        with self.assertRaises(PlainEDAError) as caught:
            verify(
                self.value,
                replace(
                    self.actual,
                    pins=(replace(self.actual.pins[0], group="GHOST"), *self.actual.pins[1:]),
                ),
            )
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_FLAT_MISMATCH")

        for field, bad_value in (
            ("name", "WRONG_NAME"),
            ("number", "99"),
            ("member", "M0"),
            ("no_connect", True),
        ):
            with self.subTest(field=field):
                contradictory = replace(
                    self.actual,
                    joins=(
                        replace(self.actual.joins[0], **{field: bad_value}),
                        *self.actual.joins[1:],
                    ),
                )
                with self.assertRaises(PlainEDAError) as join_err:
                    verify(self.value, contradictory)
                self.assertEqual(join_err.exception.diagnostic.code, "NATIVE_FLAT_MISMATCH")

    def test_global_no_connect_joins_matching_global_flatnet_while_ordinary_nc_refuses_join(self):
        from plaineda.schematic.model import PinOverride

        d1 = replace(self.value.pages[0].instances[0], pins=(PinOverride("GND", True),))
        global_nc_value = replace(
            self.value,
            pages=(
                replace(
                    self.value.pages[0],
                    instances=(d1, *self.value.pages[0].instances[1:]),
                ),
                self.value.pages[1],
            ),
        )
        d1_gnd_pin = next(p for p in self.actual.pins if p.owner == "d1" and p.position == 1)
        d1_gnd_join = next(j for j in self.actual.joins if j.owner == "d1" and j.position == 1)
        global_nc_actual = replace(
            self.actual,
            pins=tuple(
                replace(p, no_connect=True) if p == d1_gnd_pin else p for p in self.actual.pins
            ),
            joins=tuple(
                replace(j, no_connect=True) if j == d1_gnd_join else j for j in self.actual.joins
            ),
        )
        verify(global_nc_value, global_nc_actual)

        # Negative control 1: global NC missing its native FlatNet JOIN must fail.
        with self.assertRaises(PlainEDAError) as missing_join:
            verify(
                global_nc_value,
                replace(
                    global_nc_actual,
                    joins=tuple(
                        j for j in global_nc_actual.joins if j.owner != "d1" or j.position != 1
                    ),
                ),
            )
        self.assertEqual(missing_join.exception.diagnostic.code, "NATIVE_FLAT_MISMATCH")

        # Negative control 2: global NC in the wrong FlatNet group must fail.
        with self.assertRaises(PlainEDAError) as wrong_group:
            verify(
                global_nc_value,
                replace(
                    global_nc_actual,
                    joins=tuple(
                        replace(j, group="WRONG_GROUP")
                        if j.owner == "d1" and j.position == 1
                        else j
                        for j in global_nc_actual.joins
                    ),
                ),
            )
        self.assertEqual(wrong_group.exception.diagnostic.code, "NATIVE_FLAT_MISMATCH")

        # Negative control 3: ordinary (non-global) NC pin with a JOIN must still fail.
        d1_p_nc = replace(self.value.pages[0].instances[0], pins=(PinOverride("P", True),))
        ordinary_nc_value = replace(
            self.value,
            pages=(
                replace(
                    self.value.pages[0],
                    instances=(d1_p_nc, *self.value.pages[0].instances[1:]),
                ),
                self.value.pages[1],
            ),
        )
        d1_p_pin = next(p for p in self.actual.pins if p.owner == "d1" and p.position == 0)
        d1_p_join = next(j for j in self.actual.joins if j.owner == "d1" and j.position == 0)
        ordinary_nc_actual = replace(
            self.actual,
            pins=tuple(
                replace(p, no_connect=True) if p == d1_p_pin else p for p in self.actual.pins
            ),
            joins=tuple(
                replace(j, no_connect=True) if j == d1_p_join else j for j in self.actual.joins
            ),
        )
        with self.assertRaises(PlainEDAError) as ordinary_join:
            verify(ordinary_nc_value, ordinary_nc_actual)
        self.assertEqual(ordinary_join.exception.diagnostic.code, "NATIVE_FLAT_MISMATCH")

    def test_global_only_nc_requires_source_derived_join_and_partition(self):
        gnc_symbol = Symbol(
            "gnc",
            "GNC",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            (
                                Pin(
                                    "GND",
                                    "GND",
                                    0,
                                    p(0, 0),
                                    p(0, 0),
                                    visible=False,
                                    global_=True,
                                    no_connect=True,
                                ),
                            ),
                        ),
                    ),
                ),
            ),
            mappings=(PhysicalMapping("main", ((0, "1"),)),),
        )
        # 1. Single global-only NC: must have JOIN; absent JOIN fails.
        single_sch = Schematic(
            "one",
            "One",
            (Page("p", "Page", (Instance("U1", "gnc", "main", p(100, 100)),)),),
            (gnc_symbol,),
        )
        single_occs = (
            Occurrence("root", "", "main", "", "", "", False),
            Occurrence("u1", "root", "main", "Page", "U1", "", True),
        )
        single_pins = (NativePin("u1", 0, "GND", "1", "", True),)
        single_join = (NativePin("u1", 0, "GND", "1", "", True, "_flat_gnd"),)
        verify(single_sch, Observation(single_occs, single_pins, single_join))
        with self.assertRaises(PlainEDAError) as missing_single:
            verify(single_sch, Observation(single_occs, single_pins, ()))
        self.assertEqual(missing_single.exception.diagnostic.code, "NATIVE_FLAT_MISMATCH")

        # 2. Two same-name global NCs: must share one JOIN group; split or wrong-name fails.
        two_sch = Schematic(
            "two",
            "Two",
            (
                Page(
                    "p",
                    "Page",
                    (
                        Instance("U1", "gnc", "main", p(100, 100)),
                        Instance("U2", "gnc", "main", p(200, 100)),
                    ),
                ),
            ),
            (gnc_symbol,),
        )
        two_occs = (
            *single_occs,
            Occurrence("u2", "root", "main", "Page", "U2", "", True),
        )
        two_pins = (
            NativePin("u1", 0, "GND", "1", "", True),
            NativePin("u2", 0, "GND", "1", "", True),
        )
        two_joins = (
            NativePin("u1", 0, "GND", "1", "", True, "_flat_gnd"),
            NativePin("u2", 0, "GND", "1", "", True, "_flat_gnd"),
        )
        verify(two_sch, Observation(two_occs, two_pins, two_joins))
        for bad_obs in (
            Observation(two_occs, two_pins, two_joins[:1]),
            Observation(
                two_occs,
                two_pins,
                (
                    two_joins[0],
                    NativePin("u2", 0, "GND", "1", "", True, "_split_gnd"),
                ),
            ),
            Observation(
                two_occs,
                (two_pins[0], NativePin("u2", 0, "VCC", "1", "", True)),
                (two_joins[0], NativePin("u2", 0, "VCC", "1", "", True, "_flat_gnd")),
            ),
        ):
            with self.subTest(bad_obs=bad_obs), self.assertRaises(PlainEDAError) as caught:
                verify(two_sch, bad_obs)
            self.assertEqual(caught.exception.diagnostic.code, "NATIVE_FLAT_MISMATCH")

    def test_global_nc_source_contract_distinct_clear_and_crossing_isolation(self):
        from plaineda.schematic.model import Alias, PinOverride, Wire

        # Distinct globals (GND vs VCC), mixed marked/unmarked, and clearing marker
        sym = Symbol(
            "dual",
            "Dual",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            (
                                Pin(
                                    "gnd",
                                    "GND",
                                    0,
                                    p(0, 0),
                                    p(0, 0),
                                    visible=False,
                                    global_=True,
                                    no_connect=True,
                                ),
                                Pin(
                                    "vcc",
                                    "VCC",
                                    1,
                                    p(20, 0),
                                    p(20, 0),
                                    visible=False,
                                    global_=True,
                                    no_connect=True,
                                ),
                            ),
                        ),
                    ),
                ),
            ),
            mappings=(PhysicalMapping("main", ((0, "1"), (1, "2"))),),
        )
        sch = Schematic(
            "distinct",
            "Distinct",
            (
                Page(
                    "p",
                    "Page",
                    (
                        Instance("U1", "dual", "main", p(0, 0)),
                        Instance(
                            "U2",
                            "dual",
                            "main",
                            p(100, 0),
                            pins=(PinOverride("gnd", False),),
                        ),
                    ),
                ),
            ),
            (sym,),
            scenes=(Scene("main", ("p",)),),
        )
        compiled = compile(sch)
        assert compiled.flat is not None
        self.assertEqual(
            sorted(
                (n.global_names, sorted(pin.instance for pin in n.pins)) for n in compiled.flat.nets
            ),
            [(("GND",), ["U1", "U2"]), (("VCC",), ["U1", "U2"])],
        )
        self.assertEqual(
            sorted((pin.instance, pin.pin) for pin in compiled.flat.no_connect),
            [("U1", "gnd"), ("U1", "vcc"), ("U2", "vcc")],
        )
        self.assertEqual(from_data(data(sch)), sch)

        # Marked visible global at unjoined scalar crossing creates no wire split or contact
        vis_sym = Symbol(
            "vis",
            "Vis",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            (
                                Pin(
                                    "gnd",
                                    "GND",
                                    0,
                                    p(20, 0),
                                    p(20, 0),
                                    visible=True,
                                    global_=True,
                                    no_connect=True,
                                ),
                            ),
                        ),
                    ),
                ),
            ),
            mappings=(PhysicalMapping("main", ((0, "1"),)),),
        )
        cross_sch = Schematic(
            "cross",
            "Cross",
            (
                Page(
                    "p",
                    "Page",
                    (Instance("U1", "vis", "main", p(0, 0)),),
                    wires=(
                        Wire((p(0, 0), p(40, 0)), aliases=(Alias("A", p(0, 0)),)),
                        Wire((p(20, -20), p(20, 20)), aliases=(Alias("B", p(20, -20)),)),
                    ),
                ),
            ),
            (vis_sym,),
        )
        cross_compiled = compile(cross_sch)
        self.assertEqual(
            sorted(sorted(n.names) for n in cross_compiled.nets),
            [["A"], ["B"], ["GND"]],
        )


class FlatBusMemberTests(unittest.TestCase):
    def source(self, *, renamed=True, collision=False, scalar_only=False, connected=False):
        pins = () if scalar_only else (Pin("data", "D[1..0]", 0, p(0, 0), p(0, 0), bus=True),)
        if collision or scalar_only:
            pins += (Pin("data/member-0", "SCALAR", 1, p(0, 20), p(0, 20)),)
        symbol = Symbol("bus", "Bus", (Unit("main", (View("normal", pins),)),))
        overrides = (
            ()
            if scalar_only
            else (PinOverride("data", not connected, name="RENAMED[3..0]" if renamed else None),)
        )
        if collision or scalar_only:
            overrides += (PinOverride("data/member-0", True),)
        instances = (Instance("U1", "bus", "main", p(0, 0), pins=overrides),)
        if connected:
            instances += (replace(instances[0], reference="U2", at=p(100, 0)),)
        value = Schematic(
            "s",
            "S",
            (
                Page(
                    "p",
                    "Page",
                    instances,
                    wires=(Wire((p(0, 0), p(100, 0)), True, "RENAMED[3..0]"),) if connected else (),
                ),
            ),
            (symbol,),
            occurrence_overrides=(
                OccurrenceOverride(
                    ("p", "U1"),
                    Table(),
                    (
                        TerminalOccurrenceOverride(
                            "data", Table(), member=3, name="AUX", number="7"
                        ),
                    ),
                ),
            )
            if renamed and not scalar_only and not connected
            else (),
        )
        with TemporaryDirectory() as directory:
            return load(write_source(value, Path(directory) / "schematic.toml")).value

    def observation(self, pins, joins=(), *, connected=False):
        occurrences = (
            Occurrence("root", "", "main", "", "", "", False),
            Occurrence("u1", "root", "main", "Page", "U1", "", True),
        )
        if connected:
            occurrences += (Occurrence("u2", "root", "main", "Page", "U2", "", True),)
        rows = [
            ("OCC", (o.id, o.parent, o.scene, o.page, o.reference, o.device, str(int(o.primitive))))
            for o in occurrences
        ]
        rows += [
            (
                kind,
                (
                    pin.owner,
                    str(pin.position),
                    pin.name,
                    pin.number,
                    pin.member,
                    str(int(pin.no_connect)),
                    pin.group,
                ),
            )
            for kind, items in (("PIN", pins), ("JOIN", joins))
            for pin in items
        ]
        with TemporaryDirectory() as directory:
            path = Path(directory) / "flat.txt"
            path.write_text(
                "\n".join(
                    "PLAINEDA_FLAT\t"
                    + kind
                    + "\t"
                    + "\t".join(field.encode("utf-8").hex() for field in fields)
                    for kind, fields in rows
                ),
                encoding="utf-8",
            )
            return decode(path.read_text(encoding="utf-8"))

    def mismatch(self, value, actual):
        with self.assertRaises(PlainEDAError) as caught:
            verify(value, actual)
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_FLAT_MISMATCH")
        return caught.exception.diagnostic

    def test_effective_range_and_sparse_display_are_independent(self):
        value = self.source()
        flat = compile(value).flat
        self.assertEqual(
            [
                (
                    terminal.occurrence,
                    terminal.position,
                    terminal.member,
                    terminal.member_name,
                    terminal.pin,
                )
                for terminal in flat.terminals
            ],
            [
                (("p", "U1"), 0, ordinal, member, f"data/member-{ordinal}")
                for ordinal, member in enumerate(("RENAMED3", "RENAMED2", "RENAMED1", "RENAMED0"))
            ],
        )
        self.assertEqual(
            {key for key, _ in flat_data(flat).entries},
            {"nets", "no_connect", "occurrences", "unbound"},
        )
        pins = tuple(
            NativePin("u1", 0, name, number, member, True)
            for member, name, number in (
                ("RENAMED0", "AUX", "7"),
                ("RENAMED2", "RENAMED2", ""),
                ("RENAMED3", "RENAMED3", ""),
                ("RENAMED1", "RENAMED1", ""),
            )
        )
        actual = self.observation(pins)
        verify(value, actual)
        for field, wrong in (
            ("member", "D0"),
            ("member", "AUX"),
            ("name", "RENAMED0"),
            ("number", ""),
            ("no_connect", False),
        ):
            with self.subTest(field=field, wrong=wrong):
                diagnostic = self.mismatch(
                    value, replace(actual, pins=(replace(pins[0], **{field: wrong}), *pins[1:]))
                )
                if field == "member":
                    self.assertIn("p", diagnostic.location)
                    self.assertIn("U1", diagnostic.location)
                    self.assertIn("0", diagnostic.location)
                    self.assertIn(repr(wrong), diagnostic.message)
        for inventory in (pins[:-1], (*pins, pins[0])):
            self.mismatch(value, replace(actual, pins=inventory))
        self.mismatch(value, replace(actual, joins=(replace(pins[0], group="unexpected"),)))

    def test_flat_id_collision_preserves_scalar_and_bus_identity(self):
        value = self.source(renamed=False, collision=True)
        flat = compile(value).flat
        self.assertEqual(
            {(pin.pin, pin.name) for pin in flat.no_connect},
            {("data/member-0", "SCALAR"), ("data/member-0#1", "D1"), ("data/member-1", "D0")},
        )
        pins = (
            NativePin("u1", 1, "SCALAR", "", "", True),
            NativePin("u1", 0, "D0", "", "D0", True),
            NativePin("u1", 0, "D1", "", "D1", True),
        )
        verify(value, self.observation(pins))
        self.mismatch(value, self.observation((replace(pins[0], member="D1"), *pins[1:])))

    def test_scalar_literal_member_id_requires_empty_native_member(self):
        value = self.source(scalar_only=True)
        pin = NativePin("u1", 1, "SCALAR", "", "", True)
        verify(value, self.observation((pin,)))
        diagnostic = self.mismatch(value, self.observation((replace(pin, member="GHOST"),)))
        self.assertIn("U1", diagnostic.location)
        self.assertIn("1", diagnostic.location)
        self.assertIn("GHOST", diagnostic.message)

    def test_selected_view_position_mapping_and_effective_leaf_fields(self):
        symbol = Symbol(
            "bus",
            "Bus",
            (
                Unit(
                    "main",
                    (
                        View("normal", (Pin("data", "D[1..0]", 0, p(0, 0), p(0, 0), bus=True),)),
                        View("convert", (Pin("data", "D[1..0]", 4, p(0, 0), p(0, 0), bus=True),)),
                    ),
                ),
            ),
            mappings=(PhysicalMapping("main", ((0, "1"), (4, "9"))),),
        )
        instance = Instance(
            "U1",
            "bus",
            "main",
            p(0, 0),
            view="convert",
            pins=(PinOverride("data", True, name="R[0..1]"),),
        )
        value = Schematic(
            "s",
            "S",
            (Page("p", "Page", (instance,)),),
            (symbol,),
            occurrence_overrides=(
                OccurrenceOverride(
                    ("p", "U1"),
                    pins=(
                        TerminalOccurrenceOverride("data", name="WHOLE", number=""),
                        TerminalOccurrenceOverride("data", member=1, name="AUX", number="7"),
                    ),
                ),
            ),
        )
        with TemporaryDirectory() as directory:
            value = load(write_source(value, Path(directory) / "schematic.toml")).value
        pins = (
            NativePin("u1", 4, "WHOLE", "", "R0", True),
            NativePin("u1", 4, "AUX", "7", "R1", True),
        )
        actual = self.observation(pins)
        verify(value, actual)
        for field, wrong in (
            ("position", 0),
            ("name", "R0"),
            ("number", "9"),
            ("member", "D1"),
            ("member", "WHOLE"),
            ("member", "r0"),
        ):
            with self.subTest(field=field, wrong=wrong):
                self.mismatch(
                    value, replace(actual, pins=(replace(pins[0], **{field: wrong}), pins[1]))
                )

    def test_connected_effective_bus_requires_matching_join_partition_and_fields(self):
        value = self.source(connected=True)
        exported = flat_data(compile(value).flat)
        self.assertEqual(len(exported.require("nets")), 4)
        self.assertEqual(exported.require("no_connect"), ())
        members = ("RENAMED3", "RENAMED2", "RENAMED1", "RENAMED0")
        pins = tuple(
            NativePin(owner, 0, member, "", member, False)
            for owner in ("u2", "u1")
            for member in members
        )
        joins = tuple(replace(pin, group="group-" + pin.member) for pin in reversed(pins))
        actual = self.observation(pins, joins, connected=True)
        verify(value, actual)
        self.mismatch(value, replace(actual, joins=joins[:-1]))
        self.mismatch(
            value,
            replace(
                actual,
                joins=tuple(
                    replace(
                        pin,
                        group="group-"
                        + {"RENAMED0": "RENAMED1", "RENAMED1": "RENAMED0"}[pin.member],
                    )
                    if pin.owner == "u1" and pin.member in {"RENAMED0", "RENAMED1"}
                    else pin
                    for pin in joins
                ),
            ),
        )
        for field, wrong in (
            ("name", "AUX"),
            ("number", "7"),
            ("no_connect", True),
            ("member", "D0"),
            ("position", 1),
        ):
            with self.subTest(field=field):
                self.mismatch(
                    value, replace(actual, joins=(replace(joins[0], **{field: wrong}), *joins[1:]))
                )


if __name__ == "__main__":
    unittest.main()
