"""Contacts must retain physical, recipe, and presentation semantics separately."""

import os
import subprocess
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import freeze, table
from plaineda.core.values import EntityId, QuantizationPolicy, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import (
    STANDARD_MASKS,
    CornerFigure,
    DonutFigure,
    Drill,
    Pad,
    PadContext,
    Padstack,
    Pin,
    PinText,
    Via,
    convert_contact_units,
    pad_slots,
)
from plaineda.footprint.drilling import (
    ActualHole,
    Backdrill,
    Counterbore,
    DrillSymbol,
    Manufacturing,
    Multidrill,
    Tolerance,
)
from plaineda.footprint.package import DOMAINS, blank
from plaineda.footprint.parameters import TextBlock
from plaineda.footprint.schema import validate
from plaineda.native.allegro import textblocks
from plaineda.native.allegro.contacts import plan, verify, verify_recipes
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from plaineda.native.allegro.session import session
from tests.support import temporary_directory


def fields(**values):
    return Fields(tuple(sorted(values.items())))


class ContactTests(unittest.TestCase):
    def test_contact_unit_conversion_covers_recipes_holes_pins_and_vias(self):
        tolerance = Tolerance(D(10), D(20))
        symbol = DrillSymbol("RECTANGLE", D(70), D(80), "DRL")
        manufacturing = Manufacturing(
            tolerance=tolerance,
            tolerance_y=Tolerance(D(30), D(40)),
            actual=ActualHole(D(50), D(60), Tolerance(D(10), D(20)), Tolerance(D(30), D(40))),
            symbol=symbol,
            counter=Counterbore(D(90), D(100), tolerance, False),
            backdrill=Backdrill(D(110), DrillSymbol("CIRCLE", D(120), D(120))),
            multidrill=Multidrill(2, 2, D(130), D(140), False),
        )
        recipe = Padstack(
            EntityId("padstack:test"),
            "TEST",
            "THROUGH",
            Drill("CIRCLE_DRILL", D(150), D(150), "PLATED", Point(D(160), D(-170)), manufacturing),
            (
                Pad(
                    "TOP",
                    "REGULAR",
                    "ROUNDED_RECTANGLE",
                    D(100),
                    D(80),
                    Point(D(10), D(-20)),
                    CornerFigure(D(30), ("UR",)),
                ),
                Pad(
                    "BOTTOM",
                    "ANTIPAD",
                    "DONUT",
                    D(100),
                    D(100),
                    Point(D(40), D(50)),
                    DonutFigure(D(60)),
                ),
            ),
        )
        pin = Pin(
            EntityId("pin:test"),
            1,
            "NUMBERED",
            "1",
            "",
            recipe.id,
            Point(D(170), D(-180)),
            D(90),
            False,
            PinText(1, Point(D(190), D(-200)), D(0), False, "CENTER"),
        )
        via = Via(EntityId("via:test"), 2, recipe.id, Point(D(210), D(-220)))

        recipes, pins, vias, reports = convert_contact_units(
            (recipe,), (pin,), (via,), Units("mil", 3), Units("mm", 4)
        )

        converted = recipes[0]
        self.assertEqual(converted.drill.width, D("3.81"))
        self.assertEqual(converted.drill.offset, Point(D("4.064"), D("-4.318")))
        self.assertEqual(converted.drill.manufacturing.actual.width, D("1.27"))
        self.assertEqual(converted.drill.manufacturing.counter.depth, D("2.54"))
        self.assertEqual(converted.drill.manufacturing.backdrill.diameter, D("2.794"))
        self.assertEqual(converted.drill.manufacturing.multidrill.clearance_y, D("3.556"))
        self.assertEqual(converted.pads[0].detail.radius, D("0.762"))
        self.assertEqual(converted.pads[1].detail.inside, D("1.524"))
        self.assertEqual(pins[0].position, Point(D("4.318"), D("-4.572")))
        self.assertEqual(pins[0].presentation.offset, Point(D("4.826"), D("-5.08")))
        self.assertEqual(vias[0].position, Point(D("5.334"), D("-5.588")))
        self.assertTrue(reports)
        self.assertTrue(all(row.difference_mm == 0 for row in reports))
        self.assertEqual(recipe.id, converted.id)
        self.assertEqual(pin.rotation, pins[0].rotation)
        self.assertEqual(via.padstack, vias[0].padstack)

    def test_contact_unit_conversion_requires_field_evidence_for_grid_loss(self):
        recipe, pin, _ = self.fixture()
        recipe = replace(
            recipe,
            pads=(replace(recipe.pads[0], width=D("1.115"), height=D("0.8")),),
        )
        with self.assertRaises(PlainEDAError) as caught:
            convert_contact_units((recipe,), (pin,), (), Units("mil", 3), Units("mm", 4))
        self.assertEqual(caught.exception.diagnostic.code, "UNCHARACTERIZED_QUANTIZATION")
        self.assertIn("pads[TOP:REGULAR].width", caught.exception.diagnostic.location)

    def test_contact_unit_conversion_rejects_a_stale_policy(self):
        recipe, pin, _ = self.fixture()
        with self.assertRaises(PlainEDAError) as caught:
            convert_contact_units(
                (recipe,),
                (pin,),
                (),
                Units("mil", 3),
                Units("mil", 3),
                policies={
                    ("padstack[name=Rect]", "pads[TOP:REGULAR].widht"): QuantizationPolicy(
                        "ROUND_HALF_UP", "fixture:stale-contact-policy"
                    )
                },
            )
        self.assertEqual(caught.exception.diagnostic.code, "UNUSED_QUANTIZATION_POLICY")

    def test_single_layer_native_recipe_requires_one_regular_conductor_pad(self):
        recipe, _, _ = self.fixture()
        for pads in ((), (*recipe.pads, replace(recipe.pads[0], selector="BOTTOM"))):
            with self.subTest(pads=pads), self.assertRaises(PlainEDAError) as caught:
                plan((replace(recipe, pads=pads),), (), Units("mm", 4))
            self.assertEqual(caught.exception.diagnostic.code, "NATIVE_CAPABILITY_UNAVAILABLE")
            self.assertEqual(caught.exception.diagnostic.location, recipe.id.value)

    def test_text_block_judge_checks_all_authored_dimensions_and_spacing(self):
        block = TextBlock(EntityId("textblock:tiny"), 20, D(1), D(2), D("0.1"), D("0.2"), D(3))
        values = dict(
            width=D(1), height=D(2), photoWidth=D("0.1"), charSpace=D("0.2"), lineSpace=D(3)
        )
        observation = Observation(
            "root", ("SYMBOL", "PACKAGE"), (), (("paramTextBlock:21", fields(**values)),), ()
        )
        textblocks.verify((block,), Units("mm", 4), observation)
        for field, value in values.items():
            with self.subTest(field=field), self.assertRaises(PlainEDAError):
                textblocks.verify(
                    (block,),
                    Units("mm", 4),
                    replace(
                        observation,
                        parameters=(
                            ("paramTextBlock:21", fields(**values | {field: value + D("0.1")})),
                        ),
                    ),
                )
        with self.assertRaises(PlainEDAError):
            textblocks.verify((block,), Units("mm", 4), replace(observation, parameters=()))

    def fixture(self):
        zero = Point(D(0), D(0))
        recipe = Padstack(
            EntityId("padstack:rect"),
            "Rect",
            "SMD",
            Drill("NONE", D(0), D(0), "", zero),
            (Pad("TOP", "REGULAR", "RECTANGLE", D("1.2"), D("0.8"), Point(D("0.1"), D("-0.2"))),),
        )
        pin = Pin(
            EntityId("pin:a"),
            0,
            "NUMBERED",
            "A1",
            "",
            recipe.id,
            Point(D(1), D(2)),
            D(90),
            False,
            PinText(2, Point(D("0.2"), D("0.3")), D(0), True, "LEFT"),
        )
        root = NativeObject(
            "root", fields(pins=(Foreign("pin"),), padstacks=(Foreign("stack"),)), None
        )
        stack = NativeObject(
            "stack",
            fields(
                name="RECT",
                holeType="none",
                usage="Smd",
                type="smd",
                startEnd=("ETCH/TOP", "ETCH/TOP"),
                padSuppresion=True,
                spanLockCount=0,
                pluralVia=None,
                uvia=None,
                drillDiameter=D(0),
                drillOffset=(D(0), D(0)),
                pads=(Foreign("pad"),),
                drillToolSize="",
                holeTolerance=(D(0), D(0)),
                holeToleranceY=(D(0), D(0)),
                drillNonStandard=None,
                drillFigureName="NULL",
                drillFigureWidth=D(0),
                drillFigureHeight=D(0),
                drillChar="",
                actualHoleDiameter=None,
                actualHoleTolerance=None,
                actualSlotWidth=None,
                actualSlotHeight=None,
                actualSlotHeightTolerance=None,
                holeCounterType=None,
                holeCounterAngle=0,
                holeCounterDepth=D(0),
                holeCounterDiameter=D(0),
                holeCounterFromBottom=None,
                holeCounterTolerance=(D(0), D(0)),
                backdrillDiameter=None,
                backdrillFigureName=None,
                backdrillFigureChar=None,
                backdrillFigureWidth=None,
                backdrillFigureHeight=None,
                multiDrillData=None,
            ),
            None,
        )
        pad = NativeObject(
            "pad",
            fields(
                figureName="RECTANGLE",
                layer="ETCH/TOP",
                type="REGULAR",
                bBox=((D("-0.6"), D("-0.4")), (D("0.6"), D("0.4"))),
                offset=(D("0.1"), D("-0.2")),
                radius=D(0),
                corners=None,
                inside=D(0),
                sides=0,
            ),
            None,
        )
        native_pin = NativeObject(
            "pin",
            fields(
                objType="pin",
                number="A1",
                definition=Foreign("stack"),
                xy=(D(1), D(2)),
                rotation=D(90),
                isMech=None,
                isMirrored=None,
            ),
            None,
        )
        text = NativeObject(
            "text",
            fields(
                text="A1",
                textBlock="2",
                xy=(D("1.2"), D("2.3")),
                rotation=D(0),
                isMirrored=True,
                justify="LEFT",
            ),
            None,
        )
        observation = Observation(
            "root",
            ("SYMBOL", "PACKAGE"),
            (root, stack, pad, native_pin, text),
            (),
            (),
            (
                (
                    "pad_queries",
                    (
                        (
                            Foreign("stack"),
                            tuple(
                                (
                                    selector,
                                    category,
                                    Foreign("pad")
                                    if selector == "ETCH/TOP" and category == "REGULAR"
                                    else None,
                                )
                                for selector in (
                                    "ETCH/TOP",
                                    "ETCH/BOTTOM",
                                    *(
                                        "PIN/" + name if not name.startswith("COVERLAY") else name
                                        for name in STANDARD_MASKS
                                    ),
                                    "internal",
                                    "adjacent",
                                    "backdrillStart",
                                    "backdrillClearance",
                                    "backdrillSoldermask",
                                )
                                for category in ("REGULAR", "ANTI", "THERMAL", "KEEPOUT")
                            ),
                        ),
                    ),
                ),
                ("pin_text", ((Foreign("pin"), (Foreign("text"),)),)),
                ("layers", (("ETCH", ("TOP", "BOTTOM"), None),)),
                ("user_masks", None),
            ),
        )
        return recipe, pin, observation

    def test_logical_pin_names_cannot_be_discarded_when_equal_to_the_number(self):
        recipe, pin, observed = self.fixture()
        for name in (pin.number, "GPIO_1"):
            named = replace(pin, name=name)
            for operation in (
                lambda named=named: plan((recipe,), (named,), Units("mm", 4)),
                lambda named=named: verify(
                    (recipe,),
                    (named,),
                    Units("mm", 4),
                    observed,
                    {pin.id.value: observed.object("pin")},
                ),
            ):
                with self.subTest(name=name), self.assertRaises(PlainEDAError) as caught:
                    operation()
                self.assertEqual(caught.exception.diagnostic.code, "NATIVE_CAPABILITY_UNAVAILABLE")
                self.assertEqual(caught.exception.diagnostic.location, pin.id.value + ".name")

    def test_no_hole_compatibility_alias_cannot_hide_usage_span_or_through_state(self):
        recipe, _, observed = self.fixture()
        recipe = replace(recipe, usage="BBVIA")

        def changed(**values):
            stack = observed.object("stack")
            stack = replace(
                stack,
                attributes=fields(
                    **dict(stack.attributes.entries)
                    | {"usage": "Bbvia", "type": "smd", "isThrough": None}
                    | values
                ),
            )
            return replace(
                observed,
                objects=tuple(
                    stack if item.locator == "stack" else item for item in observed.objects
                ),
            )

        for compatibility in ("smd", "bbvia"):
            verify_recipes((recipe,), Units("mm", 4), changed(type=compatibility))
        for values in (
            {"usage": "Smd"},
            {"type": "uvia"},
            {"isThrough": True},
            {"startEnd": ("ETCH/TOP", "ETCH/BOTTOM")},
        ):
            with self.subTest(fields=values), self.assertRaises(PlainEDAError):
                verify_recipes((recipe,), Units("mm", 4), changed(**values))

    def test_every_empty_section_is_schema_valid(self):
        for domain in DOMAINS:
            with self.subTest(domain=domain):
                validate(blank(domain))

    def test_contact_judge_rejects_recipe_pin_and_text_mutations(self):
        recipe, pin, observation = self.fixture()

        def judge(observed):
            verify(
                (recipe,), (pin,), Units("mm", 4), observed, {pin.id.value: observed.object("pin")}
            )

        judge(observation)
        for locator, field, value in (
            ("pad", "figureName", "CIRCLE"),
            ("pad", "bBox", ((D("-0.5"), D("-0.4")), (D("0.5"), D("0.4")))),
            ("pad", "offset", (D(0), D(0))),
            ("pad", "radius", D("0.1")),
            ("pad", "inside", D("0.1")),
            ("pad", "corners", "UR"),
            ("pad", "sides", 10),
            ("stack", "holeType", "circle"),
            ("stack", "padSuppresion", None),
            ("stack", "spanLockCount", 1),
            ("stack", "pluralVia", True),
            ("stack", "uvia", True),
            ("pin", "number", "A2"),
            ("pin", "rotation", D(0)),
            ("pin", "xy", (D(2), D(1))),
            ("pin", "definition", Foreign("other")),
            ("pin", "isMech", True),
            ("text", "textBlock", "1"),
            ("text", "xy", (D(1), D(2))),
            ("text", "rotation", D(90)),
            ("text", "isMirrored", None),
            ("text", "justify", "CENTER"),
        ):
            changed = replace(
                observation.object(locator),
                attributes=fields(
                    **dict(observation.object(locator).attributes.entries) | {field: value}
                ),
            )
            mutated = replace(
                observation,
                objects=tuple(
                    changed if item.locator == locator else item for item in observation.objects
                ),
            )
            with self.subTest(locator=locator, field=field), self.assertRaises(PlainEDAError):
                judge(mutated)
        with self.assertRaises(PlainEDAError):
            judge(replace(observation, inventory=()))

    def test_missing_null_queries_cannot_masquerade_as_complete_observation(self):
        recipe, pin, observation = self.fixture()
        inventory = dict(observation.inventory)
        stack, queries = inventory["pad_queries"][0]
        inventory["pad_queries"] = ((stack, queries[:-1]),)
        with self.assertRaises(PlainEDAError):
            verify(
                (recipe,),
                (pin,),
                Units("mm", 4),
                replace(observation, inventory=tuple(inventory.items())),
                {pin.id.value: observation.object("pin")},
            )

    def test_default_resolution_preserves_null_overrides_and_layer_specific_values(self):
        recipe, _, _ = self.fixture()
        circle = Pad("TOP", "REGULAR", "CIRCLE", D(1), D(1), Point(D(0), D(0)))
        recipe = replace(
            recipe,
            pads=(
                circle,
                replace(circle, selector="BOTTOM"),
                replace(circle, selector="DEFAULT_INTERNAL"),
                replace(circle, selector="L2", shape="NULL", width=D(0), height=D(0)),
                replace(circle, selector="L3", width=D(2), height=D(2)),
            ),
        )
        slots = {
            (selector, category): pad
            for selector, category, pad in pad_slots(
                recipe, PadContext(("TOP", "L2", "L3", "L4", "BOTTOM"))
            )
        }
        self.assertIsNone(slots["L2", "REGULAR"])
        self.assertEqual(slots["L3", "REGULAR"].width, D(2))
        self.assertEqual(slots["L4", "REGULAR"].width, D(1))
        self.assertEqual(slots["DEFAULT_INTERNAL", "REGULAR"].width, D(1))
        for selector, category in (
            ("UNKNOWN", "REGULAR"),
            ("ADJACENT", "REGULAR"),
            ("SOLDERMASK_TOP", "REGULAR"),
        ):
            with self.subTest(selector=selector), self.assertRaises(PlainEDAError):
                pad_slots(
                    replace(recipe, pads=(replace(circle, selector=selector, category=category),)),
                    PadContext(("TOP", "BOTTOM")),
                )

    def test_thermal_aperture_flash_is_serialized_and_reconstructed_by_native_plan(self):
        recipe, pin, _ = self.fixture()
        thermal = Pad(
            "TOP", "THERMAL", "CIRCLE", D(50), D(50), Point(D(0), D(0)), flash="TR30_20"
        )
        recipe = replace(recipe, pads=(*recipe.pads, thermal))
        source = Padstack.read(recipe.document())
        restored = next(pad for pad in source.pads if pad.category == "THERMAL")
        declared = next(
            row for row in source.document().get("pads") if row.get("category") == "THERMAL"
        )
        self.assertEqual(restored.flash, "TR30_20")
        self.assertEqual(declared.get("flash"), "TR30_20")

        native_plan = "\n".join(plan((recipe,), (pin,), Units("mil", 4)))
        self.assertIn('?figure \'CIRCLE ?flash "TR30_20"', native_plan)

    def test_flash_reference_rejects_nonlocal_symbol_names(self):
        for value in ("", "subdir/TR30_20", "TR30_20.fsm"):
            with self.subTest(value=value), self.assertRaises(PlainEDAError):
                Pad("TOP", "THERMAL", "CIRCLE", D(50), D(50), Point(D(0), D(0)), flash=value)

    def test_native_preflight_rejects_unsupported_contact_semantics(self):
        recipe, pin, _ = self.fixture()
        program = "\n".join(plan((recipe,), (pin,), Units("mm", 4)))
        self.assertNotIn("PLAINEDA_ENTITY_ID", program)
        self.assertIn(f'(setarray pedaEntities "{pin.id.value}" pedaObject)', program)
        for altered_recipe, altered_pin in (
            (replace(recipe, usage="MECHANICAL"), pin),
            (recipe, replace(pin, mirrored=True)),
            (recipe, replace(pin, name="POWER")),
            (recipe, replace(pin, rotation=D("0.00001"))),
            (replace(recipe, pads=(replace(recipe.pads[0], width=D("1.00001")),)), pin),
        ):
            with (
                self.subTest(recipe=altered_recipe, pin=altered_pin),
                self.assertRaises(PlainEDAError),
            ):
                plan((altered_recipe,), (altered_pin,), Units("mm", 4))

    def test_schema_boundary_rejects_duplicate_selectors_and_mechanical_number_text(self):
        pad = {
            "selector": "TOP",
            "category": "REGULAR",
            "shape": "CIRCLE",
            "diameter": 1,
            "offset_x": 0,
            "offset_y": 0,
        }
        document = table(
            freeze(
                {
                    "schema": "plaineda/footprint-padstack/1",
                    "id": "padstack:a",
                    "name": "A",
                    "usage": "SMD",
                    "drill": {"kind": "NONE"},
                    "pads": [pad, pad | {"selector": "top"}],
                }
            )
        )
        with self.assertRaisesRegex(PlainEDAError, "Duplicate pad selector"):
            Padstack.read(document)
        document = blank("pins").with_field(
            "pins",
            (
                table(
                    freeze(
                        {
                            "id": "pin:m",
                            "index": 0,
                            "kind": "MECHANICAL",
                            "number": "1",
                            "padstack": "padstack:a",
                            "x": 0,
                            "y": 0,
                            "rotation": 0,
                            "mirrored": False,
                        }
                    )
                ),
            ),
        )
        with self.assertRaisesRegex(PlainEDAError, "mechanical pin"):
            Pin.read_all(document)

    def test_advanced_figures_refuse_controls_that_native_constructors_would_normalize(self):
        base = {
            "selector": "TOP",
            "category": "REGULAR",
            "offset_x": 0,
            "offset_y": 0,
        }

        def document(pad):
            return table(
                freeze(
                    {
                        "schema": "plaineda/footprint-padstack/1",
                        "id": "padstack:advanced",
                        "name": "Advanced",
                        "usage": "SMD",
                        "drill": {"kind": "NONE"},
                        "pads": [base | pad],
                    }
                )
            )

        valid = {
            "shape": "ROUNDED_RECTANGLE",
            "width": 2,
            "height": 1,
            "radius": D("0.2"),
            "corners": ["UR", "LL"],
        }
        self.assertEqual(Padstack.read(document(valid)).pads[0].shape, "ROUNDED_RECTANGLE")
        for pad in (
            valid | {"radius": 0},
            valid | {"radius": 1},
            valid | {"corners": []},
            valid | {"corners": ["UR", "UR"]},
            valid | {"diameter": 1},
            {"shape": "DONUT", "diameter": 1, "inside": 1},
            {"shape": "N_SIDED_POLY", "diameter": 1, "sides": 7},
            {"shape": "N_SIDED_POLY", "diameter": 1, "sides": 4},
            {"shape": "OBLONG_X", "width": 1, "height": 2},
            {"shape": "OBLONG_Y", "width": 2, "height": 1},
            {"shape": "SQUARE", "width": 1, "height": 1},
        ):
            with self.subTest(pad=pad), self.assertRaises(PlainEDAError):
                Padstack.read(document(pad))
        equal = Padstack.read(document({"shape": "OBLONG_X", "width": 1, "height": 1}))
        self.assertEqual(equal.pads[0].shape, "OBLONG_X")

    def test_native_session_excludes_other_process_and_releases_after_exception(self):
        with temporary_directory() as root:
            code = """from pathlib import Path
import sys
from plaineda.native.allegro.session import session
from plaineda.core.diagnostics import PlainEDAError
try:
    with session(Path(sys.argv[1]), 0):
        print('acquired')
except PlainEDAError as exc:
    print(exc.diagnostic.code)
"""
            env = os.environ | {"PYTHONPATH": str(ROOT / "src")}

            def child():
                return subprocess.run(
                    [sys.executable, "-P", "-c", code, str(root)],
                    env=env,
                    capture_output=True,
                    text=True,
                    check=True,
                ).stdout.strip()

            with self.assertRaisesRegex(RuntimeError, "deliberate"), session(root, 1):
                self.assertEqual(child(), "NATIVE_SESSION_BUSY")
                raise RuntimeError("deliberate")
            self.assertEqual(child(), "acquired")


if __name__ == "__main__":
    unittest.main()
