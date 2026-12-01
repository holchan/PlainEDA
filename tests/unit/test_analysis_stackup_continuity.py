"""Public DC/Network conductor proofs respect local stackup coverage."""

import hashlib
import json
import shutil
import tomllib
import unittest
from contextlib import redirect_stdout
from decimal import Decimal as D
from io import StringIO
from pathlib import Path

from plaineda.application import Context, registry
from plaineda.cli import main
from plaineda.core.document import canonical_json, dumps, freeze, table
from plaineda.core.resolution import Resolver
from tests.support import temporary_directory
from tests.unit.test_analysis_return_connectivity import FIXTURE, rectangle


class StackupContinuityTests(unittest.TestCase):
    def setUp(self):
        self.hashes = self.fixture_hashes()
        self.root = self.enterContext(temporary_directory()) / "coupon"
        shutil.copytree(FIXTURE, self.root)
        self.package = self.root / "board-return-connectivity"
        self.technology = self.root / "coupon/board.sources/technology.toml"
        self.write(
            self.package / "dc.toml",
            {
                "schema": "plaineda/analysis/1",
                "kind": "board-dc-drop",
                "board": "board.toml",
                "temperature": "20 degC",
                "source": {"positive": "J1.1", "negative": "J1.2", "voltage": "1 V"},
                "sink": {"positive": "J2.1", "negative": "J2.2", "current": "100 mA"},
            },
        )

    def tearDown(self):
        self.assertEqual(self.fixture_hashes(), self.hashes)

    @staticmethod
    def fixture_hashes():
        return {
            str(path.relative_to(FIXTURE)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in FIXTURE.rglob("*")
            if path.is_file()
        }

    @staticmethod
    def write(path, document):
        path.write_text(dumps(table(freeze(document))), encoding="utf-8")

    def zone(self, layers, bounds=("10", "4.5", "14", "5.6")):
        document = tomllib.loads(self.technology.read_text(encoding="utf-8"), parse_float=D)
        document["stackups"] = [document["stackups"][0], {"name": "FLEX", "layers": layers}]
        document["zones"] = [
            {"name": "FLEX_ZONE", "stackup": "FLEX", "boundary": rectangle(*bounds)}
        ]
        self.write(self.technology, document)

    def command(self, *args):
        output = StringIO()
        with redirect_stdout(output):
            code = main([str(arg) for arg in args] + ["--json"])
        self.assertEqual(code, 0, output.getvalue())
        return json.loads(output.getvalue())

    def reports(self):
        reports = []
        for name in ("board.toml", "dc.toml", "study.toml"):
            source = self.package / name
            self.command("validate", source, "--portable")
            loaded = registry().load(source, Context(Resolver(())), portable=True)
            reports.append(json.loads(canonical_json(loaded.display)))
        _, dc, network = reports
        self.assertEqual(dc["continuity"]["return_path"], network["continuity"]["return_path"])
        for report in (dc, network):
            self.assertEqual(report["readiness"]["status"], "blocked")
            self.assertEqual(report["continuity"]["status"], "unverified")
        self.assertEqual(network["output"]["status"], "unavailable")
        return dc["continuity"], network

    def coverage(self, result, owner):
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["reason"], "stackup-coverage-unverified")
        self.assertNotIn("path", result)
        self.assertTrue(
            {
                owner,
                "technology.zones[index=0].boundary",
                "technology.zones[index=0].stackup",
                'technology.stackups[name="FLEX"].layers',
            }.issubset(result["fields"])
        )

    def why_coverage(self, filename, key, owner_field, owner_file):
        reply = self.command("why", self.package / filename, f"continuity.{key}.status")
        self.assertEqual(reply["value"], "unverified")
        located = {
            (Path(row["source"]).name, row["field"]) for row in reply["origins"] if "source" in row
        }
        self.assertTrue(
            {
                (owner_file, owner_field),
                ("technology.toml", "zones[index=0].boundary"),
                ("technology.toml", "zones[index=0].stackup"),
                ("technology.toml", "stackups[index=1].layers"),
            }.issubset(located),
            located,
        )

    def test_acceptance_matrix(self):
        original, original_network = self.reports()
        self.assertEqual(original["supply_path"]["status"], "connected")
        self.assertEqual(original["return_path"]["status"], "connected")
        self.assertEqual(original_network["return_projection"]["lengths"]["covered"], 20)
        self.zone(["TOP", "BOTTOM"])
        both, network = self.reports()
        self.assertEqual(both, original)
        self.assertEqual(network["return_projection"]["lengths"]["covered"], 20)

        self.zone(["BOTTOM"])
        bottom, network = self.reports()
        self.coverage(bottom["supply_path"], "routing.routes[index=0]")
        self.assertEqual(bottom["return_path"], original["return_path"])
        self.assertEqual(network["return_projection"]["reason"], "signal-layer-absent")
        self.why_coverage("dc.toml", "supply_path", "routing.routes[index=0]", "board.toml")

        for low in ("5.0999", "5.1", "5.1001"):
            with self.subTest(lower_edge=low):
                self.zone(["BOTTOM"], ("10", low, "14", "5.6"))
                dc, network = self.reports()
                self.assertEqual(dc["return_path"], original["return_path"])
                self.assertEqual(network["return_projection"]["lengths"]["covered"], 20)
                if low == "5.1001":
                    self.assertEqual(dc["supply_path"], original["supply_path"])
                else:
                    self.coverage(dc["supply_path"], "routing.routes[index=0]")

        self.zone(["TOP"], ("10", "3", "14", "9.2"))
        dc, network = self.reports()
        self.assertEqual(dc["supply_path"], original["supply_path"])
        self.coverage(dc["return_path"], "copper.shapes[index=0]")
        self.assertEqual(
            network["return_projection"]["lengths"],
            {
                "covered": 16,
                "layer-absent": 4,
                "opening": 0,
                "uncovered": 0,
            },
        )
        for filename in ("dc.toml", "study.toml"):
            self.why_coverage(filename, "return_path", "shapes[index=0]", "copper.toml")

    def test_round_caps_and_clear_bounding_box_corners(self):
        padstack = (
            self.root
            / "coupon/board.sources/footprints/connector-2/footprint.sources"
            / "padstacks/SMD_1_0x1_2.toml"
        )
        recipe = tomllib.loads(padstack.read_text(encoding="utf-8"), parse_float=D)
        for pad in recipe["pads"]:
            if pad["category"] == "REGULAR":
                pad["width"] = D("0.1")
        self.write(padstack, recipe)
        for x, y, affected in (("22.05", "5.08", True), ("22.09", "5.09", False)):
            with self.subTest(x=x, y=y):
                self.zone(["BOTTOM"], (x, y, str(D(x) + D("0.001")), "5.095"))
                dc, _ = self.reports()
                self.assertEqual(
                    dc["supply_path"]["status"], "unverified" if affected else "connected"
                )
                self.assertEqual(
                    "routing.routes[index=0]" in dc["supply_path"].get("fields", ()), affected
                )

    def test_via_requires_both_layers(self):
        self.zone(["TOP"], ("2.7", "6.8", "2.8", "7"))
        dc, _ = self.reports()
        self.coverage(dc["return_path"], "routing.vias[index=0]")
        self.assertEqual(dc["return_path"]["terminals"][0]["vias"], [])
        self.assertEqual(dc["supply_path"]["status"], "connected")

    def test_uncertain_copper_does_not_prove_foreign_net_clearance(self):
        self.zone(["BOTTOM"])
        path = self.package / "copper.toml"
        copper = tomllib.loads(path.read_text(encoding="utf-8"), parse_float=D)
        copper["shapes"].append(
            {
                "net": "GND",
                "layer": "TOP",
                "boundary": rectangle("11", "4.9", "12", "5.1"),
            }
        )
        self.write(path, copper)
        dc, _ = self.reports()
        supply = dc["supply_path"]
        self.assertEqual(supply["status"], "unverified")
        self.assertEqual(supply["reason"], "possible-distinct-net-contact")
        self.assertIn("routing.routes[index=0]", supply["fields"])
        self.assertTrue(any("routing.routes[index=0]" in pair for pair in supply["pairs"]))

    def test_uncertain_terminal_retains_independently_proven_separation(self):
        self.zone(["BOTTOM"], ("1.4", "4.8", "2.6", "5.2"))
        board_path = self.package / "board.toml"
        board = tomllib.loads(board_path.read_text(encoding="utf-8"), parse_float=D)
        board["routing"].pop("routes")
        self.write(board_path, board)
        dc, _ = self.reports()
        self.assertEqual(dc["supply_path"]["status"], "separated")
        self.assertEqual(dc["return_path"]["status"], "connected")

    def test_foreign_uncertainty_locates_coverage_without_hiding_contact(self):
        self.zone(["TOP"], ("10", "9.2", "14", "9.8"))
        path = self.package / "copper.toml"
        copper = tomllib.loads(path.read_text(encoding="utf-8"), parse_float=D)
        copper["shapes"].append(
            {
                "net": "SIGNAL",
                "layer": "BOTTOM",
                "boundary": rectangle("11", "8.8", "12", "9.6"),
            }
        )
        self.write(path, copper)
        dc, _ = self.reports()
        result = dc["return_path"]
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["reason"], "possible-distinct-net-contact")
        self.assertIn("technology.zones[index=0].boundary", result["fields"])
        self.assertTrue(any(field.startswith("copper.shapes[") for field in result["fields"]))

    def test_foreign_omitted_span_retains_clear_supply_but_possible_short_is_unverified(self):
        path = self.package / "board.toml"
        document = tomllib.loads(path.read_text(encoding="utf-8"), parse_float=D)
        document["routing"]["vias"][0].pop("from_layer")
        document["routing"]["vias"][0].pop("to_layer")
        self.write(path, document)
        dc, _ = self.reports()
        self.assertEqual(dc["supply_path"]["status"], "connected")
        self.assertEqual(dc["return_path"]["reason"], "unresolved-span")
        # Same uncertain foreign via moved onto the supply must still withhold proof.
        document["routing"]["vias"][0]["at"] = [D("11"), D("5")]
        self.write(path, document)
        dc, _ = self.reports()
        self.assertEqual(dc["supply_path"]["status"], "unverified")
        self.assertEqual(dc["supply_path"]["reason"], "possible-distinct-net-contact")

    def test_primary_and_unassigned_stackups(self):
        original, _ = self.reports()
        document = tomllib.loads(self.technology.read_text(encoding="utf-8"), parse_float=D)
        document["stackups"].append({"name": "UNASSIGNED", "layers": ["TOP"]})
        self.write(self.technology, document)
        unchanged, _ = self.reports()
        self.assertEqual(unchanged, original)
        self.zone(["TOP", "BOTTOM"], ("0", "0", "25", "10"))
        document = tomllib.loads(self.technology.read_text(encoding="utf-8"), parse_float=D)
        document["stackups"][0]["layers"] = ["TOP", "CORE"]
        self.write(self.technology, document)
        covered, _ = self.reports()
        self.assertEqual(covered, original)


if __name__ == "__main__":
    unittest.main()
