"""Board experiments resolve physical contacts and exact source closure offline."""

import io
import json
import shutil
import unittest
from contextlib import redirect_stdout
from decimal import Decimal, getcontext
from pathlib import Path

from plaineda.application import Context, registry
from plaineda.cli import main
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import digest, sequence, table
from plaineda.core.resolution import Resolver
from plaineda.core.source_reference import ReferenceRequest
from tests.support import temporary_directory

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/analysis/board"
RETURN_FIXTURE = FIXTURE.parent / "board-return-projection"


def load(path):
    return registry().load(path, Context(Resolver(())), portable=True)


class BoardStudyTests(unittest.TestCase):
    def setUp(self):
        getcontext().clear_flags()

    def test_dc_signed_contacts_units_and_complete_board_closure(self):
        value = load(FIXTURE / "studies/dc-drop.toml")
        view = value.display
        source, sink = table(view.require("source")), table(view.require("sink"))
        self.assertEqual(table(source.require("voltage")).get("value"), Decimal(1))
        self.assertEqual(
            dict(table(sink.require("current")).entries), {"value": Decimal(".100"), "unit": "A"}
        )
        self.assertEqual(table(source.require("positive")).get("contact"), "J1.1")
        self.assertEqual(table(sink.require("negative")).get("contact"), "R1.1")
        self.assertEqual(table(source.require("negative")).get("members"), ("J1.2", "R1.1"))
        inputs = {item.path for item in value.snapshot.inputs}
        self.assertIn((FIXTURE / "coupon/board.toml").resolve(), inputs)
        self.assertIn((FIXTURE / "coupon/board.sources/routing.toml").resolve(), inputs)
        self.assertEqual(view.get("board_source"), str((FIXTURE / "coupon/board.toml").resolve()))
        readiness = table(view.require("readiness"))
        self.assertEqual(readiness.get("status"), "blocked")
        issues = tuple(table(row) for row in sequence(readiness.require("issues")))
        self.assertIn("RETURN_PATH_UNVERIFIED", {row.get("code") for row in issues})
        self.assertTrue(all(row.get("location") and row.get("remedy") for row in issues))
        self.assertFalse(any(getcontext().flags.values()))

    def test_network_interpolation_model_identity_and_ordered_ports(self):
        value = load(FIXTURE / "studies/channel.toml")
        view = value.display
        ports = tuple(table(port) for port in sequence(view.require("ports")))
        self.assertEqual(tuple(port.get("name") for port in ports), ("input", "output"))
        binding = table(table(view.require("materials")).require("COUPON_LAM"))
        evaluations = tuple(table(row) for row in sequence(binding.require("evaluations")))
        midpoint = next(
            row
            for row in evaluations
            if table(row.require("frequency")).get("value") == Decimal("5.5e9")
        )
        self.assertEqual(midpoint.get("relative_permittivity"), Decimal("3.9"))
        self.assertEqual(midpoint.get("loss_tangent"), Decimal(".0225"))
        self.assertEqual(midpoint.get("evaluation"), "interpolated")
        self.assertTrue(midpoint.get("basis"))
        self.assertIn(
            (FIXTURE / "studies/laminate.toml").resolve(), {i.path for i in value.snapshot.inputs}
        )
        self.assertEqual(table(view.require("output")).get("status"), "unavailable")
        self.assertFalse(any(getcontext().flags.values()))

    def test_network_return_projection_is_derived_and_keeps_evidence_gates(self):
        value = load(RETURN_FIXTURE / "study.toml")
        report = value.display
        projection = table(report.require("return_projection"))
        self.assertEqual(projection.get("status"), "described")
        self.assertEqual(projection.get("route"), "routing.routes[index=0]")
        self.assertEqual(projection.get("signal_net"), "SIGNAL")
        self.assertEqual(projection.get("signal_layer"), "TOP")
        self.assertEqual(projection.get("return_net"), "GND")
        self.assertEqual(projection.get("return_layer"), "BOTTOM")
        self.assertEqual(
            dict(table(projection.require("lengths")).entries),
            {
                "covered": Decimal(14),
                "opening": Decimal(2),
                "layer-absent": Decimal(4),
                "uncovered": Decimal(0),
            },
        )
        intervals = tuple(table(row) for row in sequence(projection.require("intervals")))
        self.assertEqual(intervals[2].get("from"), (Decimal(7), Decimal(5)))
        self.assertEqual(intervals[2].get("to"), (Decimal(8), Decimal(5)))
        self.assertEqual(intervals[2].get("copper"), ("copper.shapes[index=1]",))
        self.assertEqual(
            intervals[2].get("openings"),
            ("copper.shapes[index=0].voids[index=0]",),
        )
        self.assertEqual(intervals[4].get("stackup"), "FLEX")
        self.assertEqual(intervals[4].get("zone"), "WINDOW")
        scopes = tuple(table(row) for row in sequence(projection.require("width_scopes")))
        self.assertEqual(len(scopes), 3)
        self.assertEqual(scopes[1].get("precedence"), "unresolved")
        overlap = tuple(table(row) for row in sequence(scopes[1].require("rules")))
        self.assertEqual(tuple(row.get("region") for row in overlap), ("JOIN", "NECK"))
        self.assertEqual(tuple(row.get("below_minimum") for row in overlap), (True, False))
        self.assertIsNone(value.semantic.get("return_projection"))
        self.assertEqual(table(report.require("continuity")).get("status"), "unverified")
        self.assertEqual(table(report.require("output")).get("status"), "unavailable")
        self.assertEqual(table(report.require("readiness")).get("status"), "blocked")
        from plaineda.analysis.application import summary

        summary_rows = summary(value)
        human = dict(summary_rows)
        self.assertIn("14 mm", human["Return coverage"])
        self.assertIn("2 mm", human["Return coverage"])
        self.assertIn("4 mm", human["Return coverage"])
        summary_text = " ".join(text for _, text in summary_rows)
        self.assertTrue(
            all(name in summary_text for name in ("BOTTOM", "WINDOW", "JOIN", "NECK")),
            summary_text,
        )
        self.assertFalse(any(getcontext().flags.values()))

    def test_network_return_projection_refuses_ambiguous_geometry(self):
        cases = (
            (
                "ambiguous-route",
                "routing.routes",
                "board.toml",
                "\n[[routing.routes]]\nnet = \"SIGNAL\"\nlayer = \"TOP\"\n"
                "start_pin = \"J1.1\"\nend_pin = \"J2.1\"\nstart = [2, 5]\n"
                "width = 0.20\nsegments = [{ kind = \"line\", to = [22, 5] }]\n",
            ),
            (
                "ambiguous-stackup",
                "technology.zones",
                "technology.toml",
                "\n[[zones]]\nname = \"SECOND\"\nstackup = \"PRIMARY\"\n"
                "[zones.boundary]\ntype = \"path\"\nclosed = true\nstart = [11, 3]\n"
                "segments = [{ kind = \"line\", to = [15, 3] }, { kind = \"line\", to = [15, 7] }, "
                "{ kind = \"line\", to = [11, 7] }, { kind = \"line\", to = [11, 3] }]\n",
            ),
            (
                "ambiguous-return-layer",
                "copper.shapes",
                "copper.toml",
                "\n[[shapes]]\nnet = \"GND\"\nlayer = \"TOP\"\n[shapes.boundary]\n"
                "type = \"path\"\nclosed = true\nstart = [2, 2]\nsegments = "
                "[{ kind = \"line\", to = [3, 2] }, { kind = \"line\", to = [3, 3] }, "
                "{ kind = \"line\", to = [2, 3] }, { kind = \"line\", to = [2, 2] }]\n",
            ),
            (
                "unsupported-geometry",
                "copper.shapes[index=0].voids[index=0]",
                "copper.toml",
                "[[shapes.voids]]\ntype = \"path\"\nclosed = true\nstart = [6, 4]\nsegments = [\n"
                "  { kind = \"line\", to = [10, 4] },\n  { kind = \"line\", to = [10, 6] },\n"
                "  { kind = \"line\", to = [6, 6] },\n  { kind = \"line\", to = [6, 4] },\n]\n",
                "[[shapes.voids]]\ntype = \"circle\"\ncenter = [8, 5]\nradius = 1\n",
            ),
        )
        for reason, field, filename, append in cases[:3]:
            with self.subTest(reason=reason), temporary_directory() as root:
                package = root / "package"
                shutil.copytree(RETURN_FIXTURE, package)
                target = package / filename
                target.write_text(target.read_text() + append)
                projection = table(
                    load(package / "study.toml").display.require("return_projection")
                )
                self.assertEqual(
                    dict(projection.entries),
                    {"status": "unavailable", "reason": reason, "field": field},
                )
        reason, field, filename, old, new = cases[3]
        with self.subTest(reason=reason), temporary_directory() as root:
            package = root / "package"
            shutil.copytree(RETURN_FIXTURE, package)
            target = package / filename
            source = target.read_text()
            self.assertIn(old, source)
            target.write_text(source.replace(old, new))
            projection = table(load(package / "study.toml").display.require("return_projection"))
            self.assertEqual(
                dict(projection.entries),
                {"status": "unavailable", "reason": reason, "field": field},
            )

    def test_public_reference_blanks_and_why(self):
        for kind in ("board-dc-drop", "board-network", "dielectric-characterization"):
            with self.subTest(kind=kind):
                doc = registry().reference("analysis", ReferenceRequest(schema=kind))
                self.assertEqual(doc.get("format"), "plaineda/source-reference/1")
                types = table(doc.require("types"))
                self.assertTrue(types.entries)
                if kind in {"board-dc-drop", "board-network"}:
                    fields = {row.get("name"): row for row in sequence(doc.require("fields"))}
                    self.assertEqual(table(fields["kind"].get("type")).get("const"), kind)
                self.assertTrue(registry().reference("analysis", ReferenceRequest(blank=kind)))
        with redirect_stdout(io.StringIO()) as output:
            code = main(["--json", "why", str(FIXTURE / "studies/dc-drop.toml"), "sink.current"])
        self.assertEqual(code, 0, output.getvalue())
        facts = json.loads(output.getvalue())
        self.assertEqual(facts["value"], {"value": 0.1, "unit": "A"})
        self.assertTrue(any(row["source"].endswith("dc-drop.toml") for row in facts["origins"]))
        from plaineda.analysis.application import summary

        rows = dict(summary(load(FIXTURE / "studies/dc-drop.toml")))
        self.assertEqual(rows["Physical continuity"], "unverified")
        self.assertEqual(rows["Readiness"], "blocked")

    def test_refusals_and_coverage_issues_are_located(self):
        cases = (
            (
                "dc-drop.toml",
                "dc-drop.toml",
                'positive = "R1.2"',
                'positive = "R1.99"',
                "CONTACT_NOT_FOUND",
            ),
            (
                "dc-drop.toml",
                "dc-drop.toml",
                'negative = "R1.1"',
                'negative = "R1.2"',
                "COINCIDENT_CONTACTS",
            ),
            (
                "dc-drop.toml",
                "dc-drop.toml",
                'current = "100 mA"',
                'current = "100 V"',
                "UNIT_DIMENSION_MISMATCH",
            ),
            (
                "dc-drop.toml",
                "dc-drop.toml",
                'current = "100 mA"',
                'current = "-1 mA"',
                "CURRENT_NOT_POSITIVE",
            ),
            (
                "dc-drop.toml",
                "dc-drop.toml",
                "[sink]",
                "[sink]\nunknown = true",
                "UNKNOWN_AUTHORED_FIELD",
            ),
            (
                "channel.toml",
                "laminate.toml",
                'frequency = "10 GHz"',
                'frequency = "1000 MHz"',
                "DUPLICATE_FREQUENCY",
            ),
            (
                "channel.toml",
                "laminate.toml",
                'material = "COUPON_LAM"',
                'material = "OTHER"',
                "MATERIAL_IDENTITY_MISMATCH",
            ),
            (
                "channel.toml",
                "channel.toml",
                'sampling = "adaptive"',
                'sampling = "fixed"',
                "SAMPLING_UNSUPPORTED",
            ),
        )
        for name, filename, old, new, expected in cases:
            with self.subTest(expected=expected), temporary_directory() as root:
                shutil.copytree(FIXTURE, root / "package")
                target = root / "package/studies" / filename
                text = target.read_text()
                self.assertIn(old, text)
                target.write_text(text.replace(old, new))
                with self.assertRaises(PlainEDAError) as error:
                    load(root / "package/studies" / name)
                self.assertEqual(error.exception.diagnostic.code, expected)
                self.assertTrue(error.exception.diagnostic.location)
        with self.subTest(expected="SAME_NET_CONTACTS"), temporary_directory() as root:
            shutil.copytree(FIXTURE, root / "package")
            study = root / "package/studies/dc-drop.toml"
            study.write_text(study.read_text().replace('negative = "J1.2"', 'negative = "R1.2"'))
            with self.assertRaises(PlainEDAError) as error:
                load(study)
            self.assertEqual(error.exception.diagnostic.code, "SAME_NET_CONTACTS")
            self.assertTrue(error.exception.diagnostic.location)
        for old, new, code in (
            ("10 GHz", "12 GHz", "MODEL_OUT_OF_RANGE"),
            ("20 degC", "30 degC", "MODEL_TEMPERATURE_UNCOVERED"),
        ):
            with self.subTest(code=code), temporary_directory() as root:
                shutil.copytree(FIXTURE, root / "package")
                path = root / "package/studies/channel.toml"
                path.write_text(path.read_text().replace(old, new))
                view = load(path).display
                issues = sequence(table(view.require("readiness")).require("issues"))
                self.assertIn(code, {table(row).get("code") for row in issues})

    def test_relocation_semantics_and_input_byte_identity_are_separate(self):
        with temporary_directory() as root:
            a, b = root / "original with spaces", root / "relocated package"
            shutil.copytree(FIXTURE, a)
            shutil.copytree(FIXTURE, b)
            before = load(a / "studies/channel.toml")
            relocated = load(b / "studies/channel.toml")
            self.assertEqual(before.semantic, relocated.semantic)
            self.assertNotEqual(before.snapshot.digest, relocated.snapshot.digest)
            material = b / "studies/laminate.toml"
            material.write_text(material.read_text() + "\n# comment only\n")
            commented = load(b / "studies/channel.toml")
            self.assertEqual(relocated.semantic, commented.semantic)
            self.assertNotEqual(relocated.snapshot.digest, commented.snapshot.digest)
            material.write_text(material.read_text().replace("4.2", "4.4"))
            edited = load(b / "studies/channel.toml")
            self.assertNotEqual(digest(commented.semantic), digest(edited.semantic))
            shutil.rmtree(a)
            self.assertEqual(edited.semantic, load(b / "studies/channel.toml").semantic)

    def test_net_member_order_is_not_electrical_semantic_identity(self):
        with temporary_directory() as root:
            package = root / "package"
            shutil.copytree(FIXTURE, package)
            study = package / "studies/dc-drop.toml"
            original = load(study)
            logical = package / "coupon/board.sources/logical.toml"
            source = logical.read_text()
            logical.write_text(source.replace('["J1.2", "R1.1"]', '["R1.1", "J1.2"]'))
            reordered = load(study)
            self.assertEqual(original.semantic, reordered.semantic)
            self.assertNotEqual(original.snapshot.digest, reordered.snapshot.digest)

    def test_standalone_characterization_uses_registered_source_operations(self):
        model = load(FIXTURE / "studies/laminate.toml")
        self.assertEqual(model.display.get("schema"), "plaineda/dielectric-characterization/1")
        self.assertEqual(model.display.get("material"), "COUPON_LAM")


if __name__ == "__main__":
    unittest.main()
