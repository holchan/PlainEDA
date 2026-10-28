"""Fillet sources retain sparse intent and refuse lossy native reinterpretation."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, table
from plaineda.core.values import Units
from plaineda.footprint.fillets import FilletContact, Fillets, Taper
from plaineda.footprint.parameters import Settings
from plaineda.native.allegro import fillet_parameters
from plaineda.native.allegro.observation import Fields, Observation
from plaineda.native.allegro.skill import parse


class FilletTests(unittest.TestCase):
    def setUp(self):
        self.units = Units("mm", 4)
        record = Fields.decode(
            parse((ROOT / "tests/fixtures/native/fillet-controls.sexp").read_text(encoding="utf-8"))
        )
        self.observed = Observation("design", ("SYMBOL", "PACKAGE"), (), (("fillet", record),), ())

    def change(self, **changes):
        original = dict(dict(self.observed.parameters)["fillet"].entries)
        return replace(
            self.observed,
            parameters=(("fillet", Fields(tuple(sorted({**original, **changes}.items())))),),
        )

    def test_observed_controls_keep_inactive_amounts_and_explicit_false(self):
        live = fillet_parameters.read(self.observed, self.units)
        self.assertFalse(live.pins.enabled)
        self.assertTrue(live.vias.enabled)
        self.assertFalse(live.junctions.enabled)
        self.assertFalse(live.pads.round.enabled)
        self.assertEqual(live.pads.round.minimum_size, D("0.0678"))
        self.assertEqual(live.pins.minimum_arc_offset, D("0.0234"))
        self.assertEqual(live.taper.angle, 55)
        self.assertEqual(Settings.read(Settings(fillets=live).document()).fillets, live)
        fillet_parameters.verify(live, self.observed, self.units)

    def test_sparse_false_and_zero_are_not_inheritance(self):
        requested = Fillets(
            dynamic=False, pins=FilletContact(enabled=False), taper=Taper(False, 0, D(0))
        )
        doc = Settings(fillets=requested).document()
        self.assertEqual(Settings.read(doc).fillets, requested)
        source = dumps(doc)
        self.assertIn("dynamic = false", source)
        self.assertIn("maximum_offset = 0", source)
        self.assertNotIn("maximum_line_width", source)
        fillet_parameters.verify(
            requested,
            self.change(dynamic=None, pin=None, taper=None, taperAngle=0, taperMaxOffset=D(0)),
            self.units,
        )
        with self.assertRaises(PlainEDAError) as caught:
            fillet_parameters.verify(requested, self.observed, self.units)
        self.assertEqual(caught.exception.diagnostic.location, "fillets.dynamic")

    def test_invalid_source_states_are_rejected_before_planning(self):
        for controls in (
            {"unknown": True},
            {"dynamic": 0},
            {"curved": "true"},
            {"pins": {"desired_angle": True}},
            {"pins": {"maximum_angle": 100}},
            {"pins": {"desired_angle": D("45.1")}},
            {"pins": {"minimum_line_width": -1}},
            {"pins": {"minimum_line_width": 2, "maximum_line_width": 1}},
            {"vias": {"minimum_arc_offset": 2, "maximum_arc_offset": 1}},
            {"junctions": {"minimum_arc_offset": 0}},
            {"pads": {"round": {"minimum_size": -1}}},
        ):
            with self.subTest(controls=controls), self.assertRaises(PlainEDAError):
                Settings.read(Settings().document().with_field("fillets", table(freeze(controls))))
        with self.assertRaises(PlainEDAError):
            fillet_parameters.plan(Fillets(taper=Taper(maximum_offset=D("0.00001"))), self.units)

    def test_reader_rejects_missing_unknown_and_invalid_native_state(self):
        for changes in (
            {"newField": 1},
            {"objType": "other"},
            {"dynamic": 1},
            {"taperAngle": D(55)},
            {"pinDesiredAngle": True},
            {"pinMaxAngle": 100},
            {"pinMinLineWidth": D("0.2346")},
            {"viaMinArcOffset": D("0.1235")},
            {"sizeRound": D("0.06781")},
        ):
            with self.subTest(changes=changes), self.assertRaises(PlainEDAError):
                fillet_parameters.read(self.change(**changes), self.units)
        with self.assertRaises(PlainEDAError):
            fillet_parameters.read(replace(self.observed, parameters=()), self.units)
        with self.assertRaises(PlainEDAError) as caught:
            fillet_parameters.read(
                replace(self.observed, parameters=(("fillet", Fields(())),)), self.units
            )
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_PARAMETER_UNCLASSIFIED")

    def test_inherited_ranges_are_checked_before_proxy_assignment_can_change_them(self):
        code = "\n".join(
            fillet_parameters.plan(
                Fillets(pins=FilletContact(minimum_line_width=D(9999))), self.units
            )
        )
        guard = "(when (9999.0 > pedaParameter->pinMaxLineWidth)"
        update = "pedaParameter->pinMinLineWidth = 9999.0"
        self.assertLess(code.index(guard), code.index(update))
        self.assertNotIn("pedaParameter->pinMaxLineWidth =", code)
        both = "\n".join(
            fillet_parameters.plan(
                Fillets(
                    pins=FilletContact(minimum_line_width=D(9999), maximum_line_width=D(10000))
                ),
                self.units,
            )
        )
        self.assertIn("(when (9999.0 > 10000.0)", both)

    def test_independent_judge_rejects_real_changes_even_when_control_is_inactive(self):
        expected = fillet_parameters.read(self.observed, self.units)
        for field, value, location in (
            ("pin", True, "fillets.pins.enabled"),
            ("pinMinArcOffset", D("0.0235"), "fillets.pins.minimum_arc_offset"),
            ("sizeRound", D("0.0679"), "fillets.pads.round.minimum_size"),
            ("taperAngle", 56, "fillets.taper.angle"),
        ):
            with self.subTest(field=field), self.assertRaises(PlainEDAError) as caught:
                fillet_parameters.verify(expected, self.change(**{field: value}), self.units)
            self.assertEqual(caught.exception.diagnostic.location, location)
        # Unrequested fields remain the blank's responsibility.
        fillet_parameters.verify(Fillets(dynamic=True), self.change(pin=None), self.units)


if __name__ == "__main__":
    unittest.main()
