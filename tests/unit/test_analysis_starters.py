"""Printed Analysis blanks lead to useful studies through the public CLI."""

import io
import json
import shutil
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from plaineda.cli import main
from tests.support import temporary_directory

ROOT = Path(__file__).resolve().parents[2]


class AnalysisStarterTests(unittest.TestCase):
    def cli(self, *args, status=0):
        output = io.StringIO()
        with redirect_stdout(output):
            actual = main(["--json", *map(str, args)])
        self.assertEqual(actual, status, output.getvalue())
        return json.loads(output.getvalue())

    def blank(self, kind):
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["reference", "analysis", "--blank", kind]), 0)
        return output.getvalue()

    def test_scalar_blank_and_design_locator_refusals(self):
        with temporary_directory() as root:
            shutil.copytree(
                ROOT / "docs/examples/board/two-components-routed", root, dirs_exist_ok=True
            )
            study = root / "study.toml"
            blank = self.blank("board-dc-drop")
            study.write_text(blank, encoding="utf-8")
            self.cli("validate", "--portable", study)
            value = self.cli("inspect", study)
            self.assertEqual(value["continuity"]["supply_path"]["status"], "connected")
            self.assertEqual(value["continuity"]["return_path"]["status"], "separated")
            self.assertEqual(value["continuity"]["status"], "unverified")
            self.assertEqual(value["readiness"]["status"], "blocked")
            self.assertEqual(value["continuity"]["supply_path"]["contacts"], ["J1.1", "R1.2"])
            self.assertEqual(value["continuity"]["return_path"]["contacts"], ["J1.2", "R1.1"])
            why = self.cli("why", study, "source.sense.positive")
            self.assertEqual(why["value"]["contact"], "J1.1")
            self.assertIn("source.positive", {origin["field"] for origin in why["origins"]})
            for source, code, field in (
                (
                    blank.replace(
                        'board = "board.toml"', 'board = "board.toml"\nproject = "project.toml"'
                    ),
                    "STUDY_DESIGN_AMBIGUOUS",
                    "project",
                ),
                (blank.replace('board = "board.toml"', ""), "MISSING_FIELD", "board"),
            ):
                study.write_text(source, encoding="utf-8")
                reply = self.cli("validate", "--portable", study, status=1)
                self.assertIn(code, json.dumps(reply))
                self.assertTrue(reply["location"].endswith(f":{field}"))
                self.assertTrue(reply["remedy"])

    def test_thermal_blank_matching_identity_and_placed_readings(self):
        with temporary_directory() as root:
            shutil.copytree(
                ROOT / "docs/examples/analysis/thermal-power-map", root, dirs_exist_ok=True
            )
            study = root / "starter.toml"
            power_map = root / "starter-map.toml"
            study.write_text(
                self.blank("thermal-power-map")
                .replace('"board.toml"', '"board/board.toml"')
                .replace('"power-map.toml"', '"starter-map.toml"'),
                encoding="utf-8",
            )
            blank = self.blank("power-map")
            power_map.write_text(blank, encoding="utf-8")
            refused = self.cli("validate", "--portable", study, status=1)
            self.assertIn("REFERENCE_ID_MISMATCH", json.dumps(refused))
            power_map.write_text(blank.replace('"package-id"', '"six-contact"'), encoding="utf-8")
            self.cli("validate", "--portable", study)
            block = self.cli("inspect", study)["power_map"]["blocks"][0]
            self.assertEqual(block["center"], [9.5, 5.5])
            self.assertEqual(block["density"], 1)
            why = self.cli("why", study, "power_map.blocks[name=core].center")
            self.assertEqual(why["value"], [9.5, 5.5])
            origins = {(Path(o.get("source", "")).name, o["field"]) for o in why["origins"]}
            for origin in (
                ("starter-map.toml", 'blocks[name="core"].origin'),
                ("starter-map.toml", 'blocks[name="core"].size'),
                ("starter-map.toml", "length_unit"),
                ("placement.toml", 'components[refdes="U1"].at'),
                ("placement.toml", 'components[refdes="U1"].rotation'),
            ):
                self.assertIn(origin, origins)
            density = self.cli("why", study, "power_map.blocks[name=core].density")
            self.assertEqual(density["value"], 1)

    def test_project_blank_occurrence_discovery_and_scalar_controls(self):
        with temporary_directory() as root:
            shutil.copytree(
                ROOT / "tests/fixtures/analysis/occurrence-contact", root, dirs_exist_ok=True
            )
            study = root / "starter.toml"
            physical = (
                self.blank("board-dc-drop")
                .replace('board = "board.toml"', 'project = "assembly/project.toml"')
                .replace('"R1.2"', '"R201.1"')
                .replace('"R1.1"', '"R201.2"')
            )
            logical = (
                physical.replace("[sink]", '[sink]\noccurrence = ["top", "X2", "channel", "R1"]')
                .replace('"R201.1"', '"hi"')
                .replace('"R201.2"', '"lo"')
            )
            schematic = self.cli("inspect", root / "assembly/schematic.toml")
            self.assertIn("occurrence_overrides", schematic)
            symbol = self.cli("inspect", root / "assembly/resistor.toml")
            self.assertIn('"hi"', json.dumps(symbol))
            for channel, refdes in (("X2", "R201"), ("X1", "R101")):
                study.write_text(logical.replace('"X2"', f'"{channel}"'), encoding="utf-8")
                self.cli("validate", "--portable", study)
                sink = self.cli("inspect", study)["sink"]
                for side, number, net in (("positive", "1", "VDD"), ("negative", "2", "GND")):
                    self.assertEqual(sink[side]["contact"], f"{refdes}.{number}")
                    self.assertEqual(sink[side]["net"], net)
                    why = self.cli("why", study, f"sink.{side}")
                    origins = {(Path(o["source"]).name, o["field"]) for o in why["origins"]}
                    annotation = 1 if channel == "X2" else 0
                    mapping = int(number) - 1
                    for origin in (
                        ("starter.toml", "sink.occurrence"),
                        ("starter.toml", f"sink.{side}"),
                        ("schematic.toml", f"occurrence_overrides[index={annotation}].reference"),
                        ("resistor.toml", f"mappings[index=0].numbers[index={mapping}].number"),
                        ("board.toml", f'logical.nets[name="{net}"].pins'),
                    ):
                        self.assertIn(origin, origins)
                if channel == "X2":
                    diff = self.cli("diff", study, root / "study.toml")
                    self.assertTrue(diff["equivalent"])
            study.write_text(physical, encoding="utf-8")
            self.cli("validate", "--portable", study)
            for alias in ("R201.1", "P", "1"):
                study.write_text(logical.replace('"hi"', f'"{alias}"'), encoding="utf-8")
                reply = json.dumps(self.cli("validate", "--portable", study, status=1))
                self.assertIn("CONTACT_PIN_UNKNOWN", reply)
                self.assertIn("sink.positive", reply)
            study.write_text(logical.replace('"J1.1"', '"hi"'), encoding="utf-8")
            reply = json.dumps(self.cli("validate", "--portable", study, status=1))
            self.assertIn("source.positive", reply)
