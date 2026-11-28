"""Scalar regulator feedback preserves authorship and force-only continuity."""

import json
import shutil
import tomllib
import unittest
from decimal import Decimal

from plaineda.analysis.application import summary
from plaineda.application import Context, registry
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import canonical_json, dumps, freeze, sequence, table
from plaineda.core.resolution import Resolver
from plaineda.core.source_reference import ReferenceRequest
from tests.support import temporary_directory
from tests.unit import test_analysis_dc_continuity as dc


class SenseTests(unittest.TestCase):
    setUp = dc.DcContinuityTests.setUp
    write = dc.DcContinuityTests.write
    edit = dc.DcContinuityTests.edit
    inspect = dc.DcContinuityTests.inspect

    def select(self, positive, negative):
        self.edit(
            "study.toml",
            lambda d: d["source"].update(sense={"positive": positive, "negative": negative}),
        )

    def test_public_reference_requires_both_optional_sense_leads(self):
        reference = registry().reference("analysis", ReferenceRequest(schema="board-dc-drop"))
        types = table(reference.require("types"))
        fields = {
            table(row).require("name"): table(row)
            for row in sequence(table(types.require("VoltageSource")).require("fields"))
        }
        self.assertFalse(fields["sense"].require("required"))
        sense_type = table(fields["sense"].require("type")).require("ref")
        leads = sequence(table(types.require(str(sense_type))).require("fields"))
        self.assertEqual({table(lead).require("name") for lead in leads}, {"positive", "negative"})
        for lead in map(table, leads):
            self.assertTrue(lead.require("required"))
            self.assertEqual(
                table(lead.require("type")).require("format"), "component.physical-pin"
            )

    def test_omission_explicit_local_remote_and_mixed_ownership(self):
        omitted, original = self.inspect()
        inherited = omitted["source"]["sense"]
        self.assertEqual(inherited["selection"], "force-contacts")
        for side in ("positive", "negative"):
            self.assertEqual(inherited[side], omitted["source"][side])
            origins = registry().explain(original, ("source", "sense", side))
            self.assertEqual(origins[-1].field, ("source", side))
            self.assertEqual(origins[-1].source, str(self.package / "study.toml"))
        semantics = [original.semantic]
        for positive, negative in (
            ("J1.1", "J1.2"),
            ("J2.1", "J2.2"),
            ("J2.1", "J1.2"),
            ("J1.1", "J2.2"),
            ("J2.2", "J2.1"),
        ):
            with self.subTest(positive=positive, negative=negative):
                self.select(positive, negative)
                report, loaded = self.inspect()
                sense = report["source"]["sense"]
                self.assertEqual(sense["selection"], "explicit")
                for side, contact in (("positive", positive), ("negative", negative)):
                    self.assertEqual(sense[side]["contact"], contact)
                    origins = registry().explain(loaded, ("source", "sense", side))
                    self.assertEqual(origins[-1].field, ("source", "sense", side))
                self.assertEqual(report["continuity"], omitted["continuity"])
                self.assertEqual(report["sink"], omitted["sink"])
                self.assertEqual(report["source"]["voltage"], omitted["source"]["voltage"])
                self.assertIn(positive, dict(summary(loaded))["Sense"])
                self.assertIn(negative, dict(summary(loaded))["Sense"])
                self.assertNotIn(loaded.semantic, semantics)
                semantics.append(loaded.semantic)
        self.edit("study.toml", lambda d: d["source"].pop("sense"))
        self.assertEqual(self.inspect()[1].semantic, original.semantic)

    def test_force_edits_inherit_only_when_omitted(self):
        for explicit in (False, True):
            with self.subTest(explicit=explicit):
                self.edit(
                    "study.toml", lambda d: d["source"].update(positive="J1.1", negative="J1.2")
                )
                if explicit:
                    self.select("J1.1", "J1.2")
                before, _ = self.inspect()
                self.edit(
                    "study.toml", lambda d: d["source"].update(positive="J2.1", negative="J2.2")
                )
                after, loaded = self.inspect()
                for side, pin in (("positive", "1"), ("negative", "2")):
                    expected = "J1." + pin if explicit else "J2." + pin
                    self.assertEqual(after["source"]["sense"][side]["contact"], expected)
                self.assertEqual(after["continuity"]["supply_path"]["contacts"][0], "J2.1")
                self.assertNotEqual(before["continuity"], after["continuity"])
                origins = registry().explain(loaded, ("source", "voltage"))
                self.assertEqual(origins[-1].field, ("source", "voltage"))

    def test_located_refusals(self):
        for value, code, suffix in (
            ("local", "EXPECTED_TABLE", ""),
            ({}, "MISSING_FIELD", ".positive"),
            ({"positive": "J1.1"}, "MISSING_FIELD", ".negative"),
            ({"positive": 1, "negative": "J1.2"}, "EXPECTED_TEXT", ".positive"),
            ({"positive": "J1.1", "negative": []}, "EXPECTED_TEXT", ".negative"),
            (
                {"positive": "J1.1", "negative": "J1.2", "ratio": 1},
                "UNKNOWN_AUTHORED_FIELD",
                ".ratio",
            ),
            ({"positive": "layout-node", "negative": "J1.2"}, "CONTACT_NOT_FOUND", ".positive"),
            ({"positive": "J1.1", "negative": "J9.2"}, "CONTACT_NOT_FOUND", ".negative"),
            ({"positive": "J1.1", "negative": "J1.1"}, "COINCIDENT_CONTACTS", ""),
            ({"positive": "J1.1", "negative": "J2.1"}, "SAME_NET_CONTACTS", ""),
        ):
            with self.subTest(value=value):
                self.edit("study.toml", lambda d, value=value: d["source"].update(sense=value))
                with self.assertRaises(PlainEDAError) as caught:
                    self.inspect()
                self.assertEqual(caught.exception.diagnostic.code, code)
                self.assertEqual(
                    caught.exception.diagnostic.location,
                    f"{self.package / 'study.toml'}:source.sense{suffix}",
                )

    def test_third_net_unconnected_and_textual_rename(self):
        self.edit(
            "board.toml",
            lambda d: d["placement"]["components"].append(
                {"refdes": "J3", "footprint": "connector-2", "at": [30, 5]}
            ),
        )
        self.edit(
            "board.toml",
            lambda d: d["logical"]["nets"].append({"name": "FEEDBACK", "pins": ["J3.1"]}),
        )
        self.select("J3.1", "J1.2")
        report, _ = self.inspect()
        self.assertEqual(report["source"]["sense"]["positive"]["net"], "FEEDBACK")
        self.assertEqual(report["continuity"]["supply_path"]["contacts"], ["J1.1", "J2.1"])
        self.select("J3.2", "J1.2")
        with self.assertRaises(PlainEDAError) as caught:
            self.inspect()
        self.assertEqual(caught.exception.diagnostic.code, "CONTACT_NOT_CONNECTED")
        self.select("J3.1", "J1.2")
        board = self.package / "board.toml"
        board.write_text(board.read_text().replace('"J3"', '"FB"').replace('"J3.1"', '"FB.1"'))
        with self.assertRaises(PlainEDAError) as caught:
            self.inspect()
        self.assertEqual(caught.exception.diagnostic.code, "CONTACT_NOT_FOUND")
        self.select("FB.1", "J1.2")
        self.assertEqual(self.inspect()[0]["source"]["sense"]["positive"]["refdes"], "FB")

    def test_relocated_closure_and_snapshot_guard(self):
        self.select("J2.1", "J2.2")
        _, original = self.inspect()
        relocated = self.root / "second"
        shutil.copytree(
            self.root / "board-return-connectivity", relocated / "board-return-connectivity"
        )
        shutil.copytree(self.root / "coupon", relocated / "coupon")
        loaded = registry().load(
            relocated / "board-return-connectivity/study.toml", Context(Resolver(())), portable=True
        )
        self.assertEqual(loaded.semantic, original.semantic)
        self.assertEqual(
            {i.path.relative_to(relocated): i.digest for i in loaded.snapshot.inputs},
            {i.path.relative_to(self.root): i.digest for i in original.snapshot.inputs},
        )
        copper = self.package / "copper.toml"
        raw = copper.read_bytes()
        copper.write_bytes(raw + b"\n# changed captured copper\n")
        with self.assertRaises(PlainEDAError) as caught:
            original.snapshot.verify()
        self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
        self.assertEqual(caught.exception.diagnostic.location, str(copper))
        copper.write_bytes(raw)
        original.snapshot.verify()

    def test_grouped_and_occurrence_contracts_keep_omission_and_refuse_explicit(self):
        for fixture in ("grouped-load", "occurrence-contact"):
            with self.subTest(fixture=fixture), temporary_directory() as root:
                shutil.copytree(dc.FIXTURE.parent / fixture, root / "design")
                study = root / "design/study.toml"
                original = registry().load(study, Context(Resolver(())), portable=True)
                doc = tomllib.loads(study.read_text(), parse_float=Decimal)
                doc["source"]["sense"] = {
                    sign: doc["source"][sign] for sign in ("positive", "negative")
                }
                study.write_text(dumps(table(freeze(doc))))
                with self.assertRaises(PlainEDAError) as caught:
                    registry().load(study, Context(Resolver(())), portable=True)
                self.assertEqual(caught.exception.diagnostic.code, "UNSUPPORTED_SENSE_CONTACTS")
                self.assertEqual(caught.exception.diagnostic.location, f"{study}:source.sense")
                self.assertEqual(
                    json.loads(canonical_json(original.display))["source"]["sense"]["selection"],
                    "force-contacts",
                )
