"""Occurrence-scoped sink selection and requested offline boundary conditions."""

import shutil
import unittest
from decimal import Decimal, getcontext
from pathlib import Path

from plaineda.analysis.application import summary
from plaineda.application import Context, registry
from plaineda.core.comparison import compare
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import sequence, table
from plaineda.core.resolution import Resolver
from tests.support import temporary_directory

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/analysis/grouped-load"


def load(path):
    return registry().load(path, Context(Resolver(())), portable=True)


def replace(path, before, after):
    text = path.read_text(encoding="utf-8")
    if before not in text:
        raise ValueError(before)
    path.write_text(text.replace(before, after), encoding="utf-8")


def sink(value):
    return table(value.display.require("sink"))


def members(value, side):
    return tuple(
        dict(table(row).entries)
        for row in sequence(table(sink(value).require("resolved")).require(side))
    )


class GroupedLoadTests(unittest.TestCase):
    def test_scoped_members_requested_currents_and_human_inspection(self):
        value = load(FIXTURE / "study.toml")
        self.assertEqual(sink(value).get("source"), str((FIXTURE / "study.toml").resolve()))
        self.assertEqual(
            members(value, "positive"),
            (
                {"component": "U1", "pin": "P1", "net": "VCORE"},
                {"component": "U1", "pin": "P2", "net": "VCORE"},
            ),
        )
        self.assertEqual([row["pin"] for row in members(value, "negative")], ["G1", "G2"])
        resolved = table(sink(value).require("resolved"))
        for side, sign in (("positive", 1), ("negative", -1)):
            request = table(resolved.require(side + "_current_per_pin"))
            self.assertEqual(request.get("divisor"), 2)
            self.assertEqual(request.get("sign"), sign)
            self.assertEqual(request.get("status"), "requested")
            self.assertEqual(table(request.require("total")).get("value"), Decimal(1))
        self.assertEqual(table(value.display.require("readiness")).get("status"), "blocked")
        rows = dict(summary(value))
        self.assertIn("equal-current-per-pin", rows["Load U1"])
        self.assertIn("U1.P2", rows["Positive · VCORE"])
        self.assertIn("out of sink", rows["Negative · GND"])
        self.assertEqual(rows["Excluded"], "U1.P3 on VCORE")

    def test_located_contact_diagnostics_and_invalid_locator_forms(self):
        cases = (
            ('component = "U1"', 'component = "u1"', "CONTACT_COMPONENT_UNKNOWN"),
            ('net = "VCORE"', 'net = "vcore"', "CONTACT_NET_UNKNOWN"),
            ('exclude = ["P3"]', 'exclude = ["P4"]', "CONTACT_EXCLUSION_NOT_MEMBER"),
            ('exclude = ["P3"]', 'exclude = ["P3", "P3"]', "CONTACT_MEMBER_DUPLICATE"),
            ('exclude = ["P3"]', 'exclude = ["P1", "P2", "P3"]', "CONTACT_GROUP_EMPTY"),
            ('negative = { net = "GND" }', "negative = []", "CONTACT_GROUP_EMPTY"),
            ('negative = { net = "GND" }', 'negative = ["G1", "G1"]', "CONTACT_MEMBER_DUPLICATE"),
            ('negative = { net = "GND" }', 'negative = ["g1"]', "CONTACT_PIN_UNKNOWN"),
            ('negative = { net = "GND" }', 'negative = ["P3"]', "CONTACT_POLARITY_CONFLICT"),
            (
                'negative = { net = "GND" }',
                'negative = ["G1", "P1"]',
                "CONTACT_GROUP_MULTIPLE_NETS",
            ),
            ('distribution = "equal-current-per-pin"', "", "CONTACT_DISTRIBUTION_REQUIRED"),
            ('"equal-current-per-pin"', '"auto"', "CONTACT_DISTRIBUTION_UNSUPPORTED"),
            ('net = "GND"', 'net = "GND", except = []', "UNKNOWN_AUTHORED_FIELD"),
            (
                'positive = { net = "VCORE", exclude = ["P3"] }',
                'positive = "U1.P1"',
                "EXPECTED_ARRAY",
            ),
            ('positive = { net = "VCORE", exclude = ["P3"] }', "positive = [1]", "EXPECTED_TEXT"),
            ('component = "U1"', "", "UNKNOWN_AUTHORED_FIELD"),
        )
        for before, after, code in cases:
            with self.subTest(code=code), temporary_directory() as root:
                shutil.copytree(FIXTURE, root / "package")
                study = root / "package/study.toml"
                replace(study, before, after)
                with self.assertRaises(PlainEDAError) as error:
                    load(study)
                diagnostic = error.exception.diagnostic
                self.assertEqual(diagnostic.code, code)
                self.assertIn(str(study), diagnostic.location)
                if code.startswith("CONTACT_"):
                    self.assertTrue(diagnostic.remedy)

    def test_fixed_unassigned_and_no_connect_pins_are_refused(self):
        for no_connect in (False, True):
            with self.subTest(no_connect=no_connect), temporary_directory() as root:
                shutil.copytree(FIXTURE, root / "package")
                board, study = root / "package/board.toml", root / "package/study.toml"
                replace(board, '["U1.P4", "U10.P4"]', '["U10.P4"]')
                if no_connect:
                    replace(
                        board,
                        'refdes = "U1",',
                        'pin_overrides = [{ pin = "P4", no_connect = true }], refdes = "U1",',
                    )
                replace(study, 'negative = { net = "GND" }', 'negative = ["P4"]')
                with self.assertRaises(PlainEDAError) as error:
                    load(study)
                self.assertEqual(error.exception.diagnostic.code, "CONTACT_PIN_UNCONNECTED")

    def test_dotted_names_are_structural_and_occurrences_are_isolated(self):
        with temporary_directory() as root:
            shutil.copytree(FIXTURE, root / "package")
            board, study, foot = (
                root / "package" / name for name in ("board.toml", "study.toml", "footprint.toml")
            )
            original_foot = foot.read_bytes()
            replace(study, 'component = "U1"', 'component = "U10"')
            self.assertTrue(
                all(row["component"] == "U10" for row in members(load(study), "positive"))
            )
            self.assertEqual(foot.read_bytes(), original_foot)
            replace(foot, '"P2"', '"P.2"')
            replace(board, '.P2"', '.P.2"')
            replace(board, '"U1"', '"U.1"')
            replace(board, '"U1.', '"U.1.')
            replace(study, 'component = "U10"', 'component = "U.1"')
            replace(study, '{ net = "VCORE", exclude = ["P3"] }', '["P1", "P.2"]')
            self.assertEqual(
                members(load(study), "positive")[0],
                {"component": "U.1", "pin": "P.2", "net": "VCORE"},
            )

    def test_order_and_selector_spelling_do_not_change_electrical_semantics(self):
        with temporary_directory() as root:
            shutil.copytree(FIXTURE, root / "package")
            study = root / "package/study.toml"
            original = load(study)
            replace(study, '{ net = "VCORE", exclude = ["P3"] }', '["P2", "P1"]')
            fixed = load(study)
            self.assertEqual(original.semantic, fixed.semantic)
            replace(study, '["P2", "P1"]', '["P1", "P2"]')
            reordered = load(study)
            self.assertEqual(fixed.semantic, reordered.semantic)
            self.assertNotEqual(fixed.snapshot.digest, reordered.snapshot.digest)
            board = root / "package/board.toml"
            replace(board, '"U1.P1", "U1.P2",', '"U1.P2", "U1.P1",')
            self.assertEqual(reordered.semantic, load(study).semantic)

    def test_same_count_membership_swap_and_fixed_rail_change_are_visible(self):
        with temporary_directory() as root:
            shutil.copytree(FIXTURE, root / "package")
            board, study = root / "package/board.toml", root / "package/study.toml"
            before = load(study)
            replace(board, '"U1.P2", "U1.P3"', '"U1.P4", "U1.P3"')
            replace(board, '["U1.P4", "U10.P4"]', '["U1.P2", "U10.P4"]')
            after = load(study)
            changes = {change.path: change for change in compare(before.semantic, after.semantic)}
            removed = changes["sink.resolved.positive.U1.P2"]
            added = changes["sink.resolved.positive.U1.P4"]
            self.assertIsNone(removed.after)
            self.assertIsNone(added.before)
            self.assertEqual(members(before, "positive")[1]["pin"], "P2")
            replace(study, '{ net = "VCORE", exclude = ["P3"] }', '["P1", "P2"]')
            with self.assertRaises(PlainEDAError) as error:
                load(study)
            self.assertEqual(error.exception.diagnostic.code, "CONTACT_GROUP_MULTIPLE_NETS")
            self.assertIn("VCORE", error.exception.diagnostic.message)
            self.assertIn("VIO", error.exception.diagnostic.message)
            replace(study, '["P1", "P2"]', '["P2"]')
            vio = load(study)
            replace(board, '"U1.P4", "U1.P3"', '"U1.P4", "U1.P2", "U1.P3"')
            replace(board, '["U1.P2", "U10.P4"]', '["U10.P4"]')
            changes = compare(vio.semantic, load(study).semantic)
            net = next(
                change for change in changes if change.path == "sink.resolved.positive.U1.P2.net"
            )
            self.assertEqual((net.before, net.after), ("VIO", "VCORE"))

    def test_asymmetric_counts_remain_exact_without_decimal_rounding(self):
        with temporary_directory() as root:
            shutil.copytree(FIXTURE, root / "package")
            board, study = root / "package/board.toml", root / "package/study.toml"
            replace(board, '["U1.P4", "U10.P4"]', '["U10.P4"]')
            replace(board, '"U1.G2", "U10.G1"', '"U1.G2", "U1.P4", "U10.G1"')
            getcontext().clear_flags()
            value = load(study)
            resolved = table(sink(value).require("resolved"))
            self.assertEqual(table(resolved.require("positive_current_per_pin")).get("divisor"), 2)
            negative = table(resolved.require("negative_current_per_pin"))
            self.assertEqual(negative.get("divisor"), 3)
            self.assertEqual(table(negative.require("total")).get("value"), Decimal(1))
            self.assertFalse(any(getcontext().flags.values()))
            replace(study, '"equal-current-per-pin"', '"equipotential"')
            equipotential = load(study)
            self.assertEqual(members(value, "negative"), members(equipotential, "negative"))
            resolved = table(sink(equipotential).require("resolved"))
            self.assertEqual(resolved.get("positive_constraint"), "common-potential")
            self.assertIsNone(resolved.get("positive_current_per_pin"))
            self.assertNotEqual(value.semantic, equipotential.semantic)

    def test_empty_occurrence_intersection_and_stale_exclusion_after_board_edit(self):
        with temporary_directory() as root:
            shutil.copytree(FIXTURE, root / "package")
            board, study = root / "package/board.toml", root / "package/study.toml"
            replace(board, '"U1.P3", ', "")
            replace(board, '["U1.P4",', '["U1.P3", "U1.P4",')
            with self.assertRaises(PlainEDAError) as error:
                load(study)
            diagnostic = error.exception.diagnostic
            self.assertEqual(diagnostic.code, "CONTACT_EXCLUSION_NOT_MEMBER")
            self.assertIn("U1.P3", diagnostic.message)
            self.assertIn("VCORE", diagnostic.message)
            replace(study, 'component = "U1"', 'component = "J1"')
            replace(study, '{ net = "VCORE", exclude = ["P3"] }', '{ net = "VIO" }')
            with self.assertRaises(PlainEDAError) as error:
                load(study)
            self.assertEqual(error.exception.diagnostic.code, "CONTACT_GROUP_EMPTY")

    def test_why_resolved_members_follows_split_logical_owner_and_study(self):
        with temporary_directory() as root:
            shutil.copytree(FIXTURE, root / "package")
            board, study = root / "package/board.toml", root / "package/study.toml"
            text = board.read_text()
            head, logical = text.split("[logical]\n", 1)
            logical = logical.replace("[[logical.nets]]", "[[nets]]")
            logical_path = root / "package/rails.toml"
            logical_path.write_text(logical)
            board.write_text(head + '[logical]\nfile = "rails.toml"\n')
            value = load(study)
            origins = registry().explain(value, ("sink", "resolved", "positive"))
            self.assertEqual({Path(origin.source) for origin in origins}, {study, logical_path})
            self.assertTrue(any(origin.category == "owned-file" for origin in origins))
            self.assertTrue(any(origin.field == ("sink", "component") for origin in origins))
            self.assertTrue(any("pins" in origin.field for origin in origins))


if __name__ == "__main__":
    unittest.main()
