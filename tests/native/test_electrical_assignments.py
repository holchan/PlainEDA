"""Characterize native Footprint pin-to-net assignment persistence boundaries."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path as FilePath
from uuid import uuid4

ROOT = FilePath(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import Drill, Pad, Padstack, PadstackRef, Pin, PinText
from plaineda.footprint.electrical import Electrical, Net
from plaineda.native.allegro.build import build
from plaineda.native.allegro.electrical import verify as verify_electrical
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_reader import read
from tests.fixtures.pad_masters import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeElectricalAssignmentTests(unittest.TestCase):
    def test_assignnet_success_does_not_persist_on_a_standalone_package_pin(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Footprint pin-net assignment refusal evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=120)
        units = Units("mm", 4)
        origin = Point(D(0), D(0))
        recipe = Padstack(
            EntityId("padstack:assignment"),
            "ASSIGNMENT_PIN",
            "THROUGH_PIN",
            Drill("CIRCLE_DRILL", D("0.5"), D("0.5"), "PLATED", origin),
            tuple(
                Pad(layer, "REGULAR", "CIRCLE", D("1.5"), D("1.5"), origin)
                for layer in ("BOTTOM", "TOP")
            ),
        )
        pin = Pin(
            EntityId("pin:assignment"),
            0,
            "NUMBERED",
            "1",
            "",
            PadstackRef(recipe.name),
            origin,
            D(0),
            False,
            PinText(1, origin, D(0), False, "CENTER"),
        )
        net = Net(EntityId("net:supply"), "SUPPLY")
        expected = replace(
            sources(units),
            masters=(),
            padstacks=(recipe,),
            pins=(pin,),
            electrical=Electrical((net,), ()),
        )

        package = expected.write(root / "source", root / "state")
        first = build(package, root / "first.dra", root / "state", runtime)
        native = root / "api-edit"
        runtime.run(
            native,
            """
(setq pedaPin (car (axlDBGetDesign)->pins))
(setq pedaNet (car (axlDBGetDesign)->nets))
(unless (and pedaPin pedaNet) (error "PIN_OR_NET_MISSING"))
(setq pedaAssignmentResult (axlDBAssignNet pedaPin pedaNet))
(unless pedaAssignmentResult (error "ASSIGNMENT_API_RETURNED_NIL"))
(setq pedaResultPort (outfile "assignment-result.txt"))
(unless pedaResultPort (error "ASSIGNMENT_RESULT_UNAVAILABLE"))
(fprintf pedaResultPort "%L\n" pedaAssignmentResult)
(close pedaResultPort)
(unless (axlSaveDesign ?design "result.dra" ?noMru t ?noConfirm t)
 (error "SAVE_FAILED"))
""",
            source=first.output,
            required=("axlDBAssignNet", "axlSaveDesign"),
        )
        self.assertEqual(
            (native / "assignment-result.txt").read_text(encoding="utf-8").strip(), "t"
        )

        observed = observe(native / "result.dra", root / "independent", runtime)
        native_pin = next(
            item
            for item in observed.objects
            if item.attributes.get("objType") == "pin"
            and item.properties is not None
            and any(pair == ("PLAINEDA_ENTITY_ID", pin.id.value) for pair in item.properties)
        )
        self.assertIsNone(native_pin.attributes.get("net"))
        branch = native_pin.attributes.get("branch")
        self.assertIsNotNone(branch)
        native_net = next(
            item
            for item in observed.objects
            if item.attributes.get("objType") == "net" and item.attributes.get("name") == net.name
        )
        self.assertEqual(native_net.attributes.get("nBranches"), 0)
        decoded = verify_electrical(
            expected.electrical, observed, ((pin.id, native_pin.locator),), ()
        )
        self.assertEqual(decoded.state, expected.electrical)

        extracted = read(observed, expected.id, expected.name).sources
        self.assertEqual(extracted.electrical, expected.electrical)
        relocated = extracted.write(root / "relocated/source", root / "state")
        second = build(relocated, root / "second.dra", root / "state", runtime)
        rebuilt = read(
            observe(second.output, root / "second-independent", runtime),
            extracted.id,
            extracted.name,
        ).sources
        self.assertEqual(rebuilt.electrical, extracted.electrical)
