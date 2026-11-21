"""Hierarchy expansion is checked against independently supplied native FlatNet facts."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.geometry import Point
from plaineda.native.capture.flat import Observation, Occurrence, verify
from plaineda.native.capture.flat import Pin as NativePin
from plaineda.schematic.connectivity import compile
from plaineda.schematic.hierarchy import occurrence_paths
from plaineda.schematic.model import (
    Connection,
    ConnectionRole,
    Instance,
    OccurrenceOverride,
    Page,
    Scene,
    Schematic,
    TerminalOccurrenceOverride,
    data,
    from_data,
)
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


if __name__ == "__main__":
    unittest.main()
