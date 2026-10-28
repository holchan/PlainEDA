"""Predefined indexed pin properties rebuild through public property APIs."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import Pad, PadstackRef, Pin, PinText
from plaineda.footprint.properties import Assignment, Definition
from plaineda.native.allegro.build import build
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import verify
from plaineda.native.allegro.source_reader import read
from tests.fixtures.pad_masters import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro runtime test.")
class IndexedPinPropertyPersistenceTests(unittest.TestCase):
    def test_global_pin_clearance_thermal_pattern_and_width_survive_two_generations(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Indexed pin property evidence: {root}", flush=True)
        base = sources(Units("mil", 2))
        zero = Point(D(0), D(0))
        recipe = replace(
            base.padstacks[0], pads=(Pad("TOP", "REGULAR", "CIRCLE", D(80), D(80), zero),)
        )
        pin = Pin(
            EntityId("pin:property"),
            0,
            "NUMBERED",
            "1",
            "",
            PadstackRef(recipe.name),
            zero,
            D(0),
            False,
            PinText(1, zero, D(0), False, "CENTER"),
        )
        mechanical = Pin(
            EntityId("pin:mount"),
            1,
            "MECHANICAL",
            "",
            "",
            PadstackRef(recipe.name),
            Point(100, 0),
            D(0),
            False,
            PinText(1, zero, D(0), False, "CENTER"),
        )
        fields = (
            ("DYN_CLEARANCE_TYPE", "SCLASS_INDEX_DBREP_ARRAY", "ANTI_THERMAL"),
            ("DYN_THERMAL_CON_TYPE", "SCLASS_INDEX_DBREP_ARRAY", "DIAGONAL"),
            ("DYN_FIXED_THERM_WIDTH_ARRAY", "SCLASS_INDEX_ENUM_ARRAY", "12 MIL"),
            ("DYN_MAX_THERMAL_CONNS", "SCLASS_INDEX_VALUE_ARRAY", "4"),
        )
        authored = replace(
            base,
            masters=(),
            padstacks=(recipe,),
            pins=(pin, mechanical),
            definitions=tuple(
                Definition(name, kind, ("pins", "vias"), False, "", None, None)
                for name, kind, value in fields
            ),
            assignments=tuple(
                Assignment(pin.id.value, name, value) for name, kind, value in fields
            ),
        )
        runtime = Runtime.discover(timeout=120)
        package = authored.write(root / "sources", root / "state")
        first = build(package, root / "result.dra", root / "state", runtime)
        actual = read(
            observe(first.output, root / "independent", runtime), authored.id, authored.name
        ).sources

        def pin_state(pins):
            return tuple(
                sorted(
                    (
                        (
                            item.id,
                            item.index,
                            item.kind,
                            item.number,
                            item.name,
                            item.position,
                            item.rotation,
                            item.mirrored,
                            item.presentation,
                            item.empty_text,
                        )
                        for item in pins
                    ),
                    key=lambda state: state[0].value,
                )
            )

        self.assertEqual(pin_state(actual.pins), pin_state(authored.pins))
        self.assertEqual(
            tuple(item for item in actual.assignments if item.target == pin.id.value),
            tuple(
                sorted(
                    authored.assignments, key=lambda item: (item.target, item.property.casefold())
                )
            ),
        )
        evolved = replace(
            actual,
            pins=tuple(
                sorted(
                    (
                        replace(
                            item,
                            index=1 - item.index,
                            number="A1" if item.id == pin.id else item.number,
                        )
                        for item in actual.pins
                    ),
                    key=lambda item: item.index,
                )
            ),
        )
        relocated = evolved.write(root / "relocated/sources", root / "state")
        second = build(relocated, root / "second.dra", root / "state", runtime)
        decoded = read(
            observe(second.output, root / "second-independent", runtime), authored.id, authored.name
        ).sources
        self.assertEqual(pin_state(decoded.pins), pin_state(evolved.pins))
        self.assertEqual(verify(evolved, decoded), ())


if __name__ == "__main__":
    unittest.main()
