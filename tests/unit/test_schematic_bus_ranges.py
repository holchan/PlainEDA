"""Documented bus range spellings retain exact ordered electrical membership."""

import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Point
from plaineda.native.capture.schematics import read_design, write_design
from plaineda.native.capture.semantics import schematic_state
from plaineda.native.capture.topology import NativeMember, NativeWire, Observation, verify
from plaineda.schematic.connectivity import compile
from plaineda.schematic.engine import load, write_sources
from plaineda.schematic.model import Alias, Bus, BusEntry, Page, Schematic, Wire


def scene():
    return Schematic(
        "ranges",
        "Ranges",
        (
            Page(
                "p",
                "Page",
                wires=(
                    Wire(
                        (Point(100, 100), Point(300, 100)),
                        True,
                        aliases=(Alias("DATA[3-0]", Point(100, 100)),),
                    ),
                    Wire(
                        (Point(200, 110), Point(200, 200)),
                        aliases=(Alias("DATA1", Point(200, 200)),),
                    ),
                ),
                bus_entries=(BusEntry(Point(190, 100), Point(200, 110)),),
            ),
        ),
    )


class BusRangeSpellingTests(unittest.TestCase):
    def test_hyphen_ranges_preserve_lexeme_and_order(self):
        for name, members in (
            ("DATA[3-0]", ("DATA3", "DATA2", "DATA1", "DATA0")),
            ("DATA[0-3]", ("DATA0", "DATA1", "DATA2", "DATA3")),
            ("DATA[2-2]", ("DATA2",)),
        ):
            with self.subTest(name=name):
                value = Bus.parse(name)
                self.assertEqual(value.name, name)
                self.assertEqual(value.members, members)
                self.assertEqual(Bus.recognize(name), value)

    def test_existing_signed_ranges_and_invalid_hyphen_forms(self):
        for name in ("D[-2..1]", "D[-2:1]"):
            self.assertEqual(Bus.parse(name).members, ("D-2", "D-1", "D0", "D1"))
        for name in ("D[3-]", "D[3-0-1]", "D[0-65536]", "D[3 -0]", "D[-2--1]"):
            with self.subTest(name=name), self.assertRaises(PlainEDAError):
                Bus.parse(name)

    def test_source_and_native_plan_fixed_points_keep_authored_range(self):
        value = scene()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = write_sources(value, root / "first")
            decoded = load(source).value
            rewritten = write_sources(decoded, root / "second")
            first = {
                p.relative_to(source.parent): p.read_bytes()
                for p in source.parent.rglob("*")
                if p.is_file()
            }
            second = {
                p.relative_to(rewritten.parent): p.read_bytes()
                for p in rewritten.parent.rglob("*")
                if p.is_file()
            }
            self.assertEqual(first, second)
            plan = root / "plan.xml"
            write_design(decoded, plan)
            observed = read_design(plan)
            self.assertEqual(schematic_state(decoded), schematic_state(observed))
            self.assertIn('name="DATA[3-0]"', plan.read_text(encoding="utf-8"))

    def test_independent_order_and_exact_scalar_membership_are_still_required(self):
        value = scene()
        bus = NativeWire(
            "main",
            "Page",
            Point(100, 100),
            Point(300, 100),
            1,
            "DATA[3-0]",
            "",
            "DATA[3-0]",
            False,
            True,
        )
        scalar = NativeWire(
            "main", "Page", Point(200, 110), Point(200, 200), 4, "DATA1", "", "DATA1", False
        )
        members = tuple(
            NativeMember(
                "main", "Page", bus.start, bus.end, index, index + 2, name, "", name, False
            )
            for index, name in enumerate(("DATA3", "DATA2", "DATA1", "DATA0"))
        )
        observation = Observation((), (bus, scalar), members)
        verify(value, observation)
        net = next(net for net in compile(value).nets if net.bus_members)
        self.assertEqual(net.bus_members, ("DATA3", "DATA2", "DATA1", "DATA0"))
        for changed in (
            members[:-1],
            tuple(replace(member, index=3 - member.index) for member in members),
            (*members[:2], replace(members[2], group=99), members[3]),
        ):
            with self.subTest(members=changed), self.assertRaises(PlainEDAError):
                verify(value, replace(observation, members=changed))


if __name__ == "__main__":
    unittest.main()
