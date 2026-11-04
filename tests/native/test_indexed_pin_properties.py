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

from plaineda.core.document import canonical_json, load
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import (
    Drill,
    Pad,
    Padstack,
    PadstackRef,
    Pin,
    PinText,
    Via,
    contact_reference_matches,
    via_source_reference,
)
from plaineda.footprint.properties import Assignment, Definition
from plaineda.footprint.text import FontStyle, Text
from plaineda.native.allegro.build import build
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_reader import read
from tests.fixtures.pad_masters import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro runtime test.")
class IndexedPinPropertyPersistenceTests(unittest.TestCase):
    def test_global_pin_clearance_thermal_pattern_and_width_survive_two_generations(self):
        configured = os.environ.get("PLAINEDA_NATIVE_TEST_ROOT")
        evidence_root = Path(configured) if configured else ROOT / ".plaineda/native-tests"
        root = evidence_root / str(uuid4())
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
        via_recipe = Padstack(
            EntityId("padstack:task152-via"),
            "TASK152_VIA",
            "THROUGH_VIA",
            Drill("CIRCLE_DRILL", D(12), D(12), "PLATED", zero),
            (
                Pad("TOP", "REGULAR", "CIRCLE", D(48), D(48), zero),
                Pad("BOTTOM", "REGULAR", "CIRCLE", D(48), D(48), zero),
            ),
        )
        via = Via(
            EntityId("via:task152"),
            4,
            PadstackRef(via_recipe.name),
            Point(D(-20), D(-20)),
            D(45),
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
        style = FontStyle("TASK152_CONTACTS", "Arial", D("1.25"), D("1.75"), 100)
        style_text = Text(
            EntityId("text:task152-contacts"),
            0,
            "CONTACT_SOURCE_IDENTITY",
            Point(D(2), D(-2)),
            D(0),
            False,
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            None,
            font_style=style.name,
        )
        authored = replace(
            base,
            masters=(),
            padstacks=(recipe, via_recipe),
            pins=(pin, mechanical),
            vias=(via,),
            texts=(style_text,),
            font_styles=(style,),
            definitions=tuple(
                Definition(name, kind, ("pins", "vias"), False, "", None, None)
                for name, kind, value in fields
            )
            + (Definition("VIA_TAG", "STRING", ("vias",), False, "", None, None),),
            assignments=tuple(
                Assignment(pin.id.value, name, value) for name, kind, value in fields
            ) + (Assignment(via.id.value, "VIA_TAG", "retained"),),
        )
        runtime = Runtime.discover(timeout=120)
        package = authored.write(root / "sources", root / "state")
        pin_source = load(package.root / "footprint.sources" / "pins.toml")
        self.assertTrue(pin_source.get("pins"))
        self.assertTrue(
            all(
                row.get("id") is None and row.get("index") is None
                for row in pin_source.require("pins")
            )
        )
        self.assertTrue(
            all(
                row.get("id") is None and row.get("index") is None
                for row in pin_source.get("vias", ())
            )
        )
        self.assertIsNotNone(pin_source.get("vias"))
        first = build(package, root / "result.dra", root / "state", runtime)
        first_observation = observe(first.output, root / "independent", runtime)
        object_types = [item.attributes.get("objType") for item in first_observation.objects]
        self.assertEqual(object_types.count("pin"), 2)
        self.assertEqual(object_types.count("via"), 1)
        for item in first_observation.objects:
            properties = item.properties or ()
            self.assertFalse(
                any(
                    name in {"PLAINEDA_ENTITY_ID", "PLAINEDA_STATE_V1"}
                    for name, _ in properties
                )
            )
        attachments = dict(first_observation.inventory).get("attachments")
        self.assertIsInstance(attachments, tuple)
        self.assertFalse(
            any(
                name == "PLAINEDA_STATE_V1" or str(name).startswith("PLAINEDA_STATE_V1_")
                for name in attachments
            )
        )
        actual = read(first_observation, authored.id, authored.name).sources

        def pin_state(pins):
            return tuple(sorted(canonical_json(item.document()) for item in pins))

        def via_state(sources):
            names = {
                reference: recipe.name
                for recipe in sources.padstacks
                for reference in (recipe.id.value, recipe.name)
            }
            return tuple(
                sorted(
                    canonical_json(
                        item.document().with_field(
                            "padstack", names.get(item.padstack.value, item.padstack.value)
                        )
                    )
                    for item in sources.vias
                )
            )

        def owner_assignments(sources):
            result = []
            for assignment in sources.assignments:
                owners = contact_reference_matches(
                    assignment.target, sources.pins, sources.vias, sources.padstacks
                )
                if owners:
                    self.assertEqual(len(owners), 1)
                    pin_owner = next(
                        (pin for pin in sources.pins if pin.id == owners[0]), None
                    )
                    via_owner = next(
                        (item for item in sources.vias if item.id == owners[0]), None
                    )
                    if pin_owner is not None:
                        result.append(
                            ("pin", pin_owner.number, assignment.property, assignment.value)
                        )
                    elif via_owner is not None:
                        result.append(
                            (
                                "via",
                                via_source_reference(via_owner, sources.padstacks),
                                assignment.property,
                                assignment.value,
                            )
                        )
                    else:
                        self.fail("A contact owner resolved outside the observed Pin/Via set.")
            return tuple(sorted(result))

        self.assertEqual(pin_state(actual.pins), pin_state(authored.pins))
        self.assertEqual(via_state(actual), via_state(authored))
        expected_property_state = tuple(sorted(
            [("pin", "1", name, value) for name, _, value in fields]
            + [("via", via_source_reference(via, authored.padstacks), "VIA_TAG", "retained")]
        ))
        self.assertEqual(owner_assignments(actual), expected_property_state)
        evolved = replace(
            actual,
            pins=tuple(
                replace(item, number="A1") if item.kind == "NUMBERED" else item
                for item in actual.pins
            ),
        )
        relocated = evolved.write(root / "relocated/sources", root / "state")
        relocated_pin_source = load(relocated.root / "footprint.sources" / "pins.toml")
        self.assertTrue(
            all(
                row.get("id") is None and row.get("index") is None
                for row in relocated_pin_source.require("pins")
            )
        )
        second = build(relocated, root / "second.dra", root / "state", runtime)
        decoded = read(
            observe(second.output, root / "second-independent", runtime), authored.id, authored.name
        ).sources
        self.assertEqual(pin_state(decoded.pins), pin_state(evolved.pins))
        self.assertEqual(via_state(decoded), via_state(evolved))
        expected_renamed = tuple(sorted(
            [("pin", "A1", name, value) for name, _, value in fields]
            + [
                (
                    "via",
                    via_source_reference(decoded.vias[0], decoded.padstacks),
                    "VIA_TAG",
                    "retained",
                )
            ]
        ))
        self.assertEqual(owner_assignments(decoded), expected_renamed)


if __name__ == "__main__":
    unittest.main()
