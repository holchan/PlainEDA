"""Occurrence-scoped sink selection and requested offline boundary conditions."""

import io
import json
import shutil
import unittest
from collections import Counter
from contextlib import redirect_stdout
from decimal import Decimal, getcontext, localcontext
from pathlib import Path
from unittest.mock import patch

from plaineda.analysis.application import summary
from plaineda.application import Context, registry
from plaineda.cli import main
from plaineda.core.comparison import compare
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import digest, sequence, table
from plaineda.core.resolution import Resolver
from plaineda.core.source_graph import SourceGraph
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


class SpecifiedCurrentTests(unittest.TestCase):
    def cli(self, *args, code=0, human=False):
        output = io.StringIO()
        with redirect_stdout(output):
            actual = main([*(() if human else ("--json",)), *map(str, args)])
        self.assertEqual(actual, code, output.getvalue())
        return output.getvalue() if human else json.loads(output.getvalue(), parse_float=Decimal)

    def package(self, root):
        shutil.copytree(FIXTURE, root / "package")
        return root / "package/specified.toml"

    def test_public_signed_requests_closure_provenance_and_relocation(self):
        with temporary_directory() as root:
            study = self.package(root)
            view = self.cli("inspect", study)
            self.assertEqual(view["sink"]["current"], {"value": Decimal(".05"), "unit": "A"})
            for side, expected in (
                ("positive", {"P1": ".05"}),
                ("negative", {"G1": "-.01", "G2": "-.04"}),
            ):
                rows = view["sink"]["resolved"][side]
                self.assertEqual(
                    {r["pin"]: r["requested_current"]["value"] for r in rows},
                    {k: Decimal(v) for k, v in expected.items()},
                )
                self.assertTrue(
                    all(
                        r["component"] == "U1" and r["requested_current"]["unit"] == "A"
                        for r in rows
                    )
                )
                self.assertTrue(all("voltage" not in r for r in rows))
            self.assertEqual(view["readiness"]["status"], "blocked")
            human = self.cli("inspect", study, human=True)
            for fragment in ("U1.P1", "U1.G1", "U1.G2", "-0.010 A", "-0.040 A"):
                self.assertIn(fragment, human)
            self.assertNotIn("common potential", human)
            graph = self.cli("graph", study)
            valid = self.cli("validate", "--portable", study)
            self.assertEqual(graph["semantic_digest"], valid["semantic_digest"])
            value = load(study)
            self.assertEqual(
                {p.path for p in value.snapshot.inputs},
                {study, study.with_name("board.toml"), study.with_name("footprint.toml")},
            )
            for field in (("sink", "resolved", "negative"), ("sink", "current")):
                origins = registry().explain(value, field)
                self.assertTrue(
                    any(
                        o.source == str(study)
                        and len(o.field) > 1
                        and o.field[0] == "sink"
                        and o.field[1].startswith("negative")
                        for o in origins
                    )
                )
            for side, count in (("positive", 1), ("negative", 2)):
                for index in range(count):
                    field = ("sink", "resolved", f"{side}[index={index}]", "requested_current")
                    origins = registry().explain(value, field)
                    self.assertTrue(
                        any(
                            o.source == str(study)
                            and o.field == ("sink", f"{side}[index={index}]", "current")
                            for o in origins
                        ),
                        origins,
                    )
                    self.cli("why", study, ".".join(field))
            why = self.cli("why", study, "sink.negative[index=0].current")
            self.assertTrue(why)
            self.cli("why", study, "sink.current")
            shutil.copytree(study.parent, root / "relocated")
            relocated = self.cli("validate", "--portable", root / "relocated/specified.toml")
            self.assertEqual(valid["semantic_digest"], relocated["semantic_digest"])

    def test_structural_pins_single_capture_and_untouched_dependencies(self):
        with temporary_directory() as root:
            study = self.package(root)
            board, foot = study.with_name("board.toml"), study.with_name("footprint.toml")
            replace(study, 'component = "U1"', 'component = "U.1"')
            replace(study, 'pin = "P1"', 'pin = "P.1"')
            replace(study, '"J1.P1"', '"J1.P.1"')
            replace(board, '"U1"', '"U.1"')
            replace(board, '"U1.', '"U.1.')
            replace(board, '.P1"', '.P.1"')
            replace(foot, '"P1"', '"P.1"')
            captured = {p: p.read_bytes() for p in (study, board, foot)}
            consumed = Counter()
            original = SourceGraph.read_bytes

            def read(graph, path, **kwargs):
                consumed[path.resolve()] += 1
                return original(graph, path, **kwargs)

            with patch.object(SourceGraph, "read_bytes", read):
                value = load(study)
            self.assertEqual(set(consumed), set(captured))
            self.assertEqual(set(consumed.values()), {1})
            self.assertEqual(members(value, "positive")[0]["pin"], "P.1")
            self.assertEqual(members(value, "positive")[0]["component"], "U.1")
            self.assertEqual(captured, {p: p.read_bytes() for p in captured})
            replace(study, '"50 mA"', '"50000 uA"')
            self.assertEqual(value.semantic, load(study).semantic)
            replace(board, '"U.1.G1", ', "")
            issue = self.cli("inspect", study, code=1)
            self.assertEqual(issue["error"], "CONTACT_PIN_UNCONNECTED")

    def test_exact_precision_and_assignment_identity(self):
        with temporary_directory() as root:
            study = self.package(root)
            original = load(study)
            replace(study, '"50 mA"', '"0.05 A"')
            self.assertEqual(original.semantic, load(study).semantic)
            replace(
                study,
                '[{ pin = "G1", current = "10 mA" }, { pin = "G2", current = "40 mA" }]',
                '[{ pin = "G2", current = "40 mA" }, { pin = "G1", current = "10 mA" }]',
            )
            self.assertEqual(original.semantic, load(study).semantic)
            origins = registry().explain(
                load(study), ("sink", "resolved", "negative[index=0]", "requested_current")
            )
            self.assertTrue(
                any(o.field == ("sink", "negative[index=1]", "current") for o in origins)
            )
            self.assertFalse(
                any(o.field == ("sink", "negative[index=0]", "current") for o in origins)
            )
            replace(study, '"40 mA"', '"30 mA"')
            replace(study, '"10 mA"', '"20 mA"')
            self.assertNotEqual(digest(original.semantic), digest(load(study).semantic))
            changed = load(study)
            replace(study, 'component = "U1"', 'component = "U10"')
            self.assertNotEqual(changed.semantic, load(study).semantic)
            replace(study, '"0.05 A"', '"50.000000000000000000000000000000001 mA"')
            self.cli("inspect", study, code=1)

    def test_high_precision_sum_survives_low_decimal_context(self):
        with temporary_directory() as root:
            study = self.package(root)
            tiny = "0." + "0" * 93 + "1 uA"
            total = "1000." + "0" * 96 + "1 mA"
            replace(
                study,
                '[{ pin = "P1", current = "50 mA" }]',
                '[{ pin = "P1", current = "1 A" }, { pin = "P2", current = "' + tiny + '" }]',
            )
            replace(
                study,
                '[{ pin = "G1", current = "10 mA" }, { pin = "G2", current = "40 mA" }]',
                '[{ pin = "G1", current = "' + total + '" }]',
            )
            with localcontext() as context:
                context.prec = 6
                context.clear_flags()
                value = load(study)
                self.assertEqual(
                    table(sink(value).require("current")).get("value"),
                    Decimal("1." + "0" * 99 + "1"),
                )
                self.assertFalse(any(context.flags.values()))
            replace(study, total, "1000 mA")
            self.cli("inspect", study, code=1)

    def test_located_refusals_through_public_cli(self):
        cases = (
            ('component = "U1"', 'component = "missing"', "sink.component"),
            (
                'distribution = "specified-current-per-pin"',
                'distribution = "specified-current-per-pin"\ncurrent = "50 mA"',
                "sink.current",
            ),
            ('positive = [{ pin = "P1", current = "50 mA" }]', "positive = []", "sink.positive"),
            (
                'positive = [{ pin = "P1", current = "50 mA" }]',
                'positive = { net = "VCORE" }',
                "sink.positive",
            ),
            ('{ pin = "G1", current = "10 mA" }', '"G1"', "sink.negative[0]"),
            (
                '{ pin = "G1", current = "10 mA" }',
                '{ pin = "G1" }',
                "sink.negative[0].current",
            ),
            ('"10 mA"', '"0 mA"', "sink.negative[0].current"),
            ('"10 mA"', '"-10 mA"', "sink.negative[0].current"),
            ('"10 mA"', '"10 mV"', "sink.negative[0].current"),
            ('"10 mA"', "0.01", "sink.negative[0].current"),
            ('pin = "G1"', 'pin = "G2"', "sink.negative[1].pin"),
            ('pin = "G1"', 'pin = "missing"', "sink.negative"),
            ('pin = "G1"', 'pin = "P2"', "sink.negative"),
            ('pin = "G1"', 'ignored = true, pin = "G1"', "sink.negative[0].ignored"),
            ('"40 mA"', '"40.000000000000000000000000000000001 mA"', "sink"),
            (
                'negative = [{ pin = "G1", current = "10 mA" }, { pin = "G2", current = "40 mA" }]',
                'negative = [{ pin = "P2", current = "50 mA" }]',
                "sink",
            ),
        )
        for before, after, field in cases:
            with self.subTest(field=field, after=after), temporary_directory() as root:
                study = self.package(root)
                replace(study, before, after)
                issue = self.cli("inspect", study, code=1)
                self.assertEqual(issue["location"], str(study) + ":" + field)
                self.assertTrue(issue["remedy"])


if __name__ == "__main__":
    unittest.main()
