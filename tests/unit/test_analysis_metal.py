"""Public DC metal characterization preserves source ownership and solver gates."""

import io
import json
import shutil
import unittest
from contextlib import redirect_stdout
from decimal import ROUND_DOWN, ROUND_UP, Decimal, Inexact, Rounded, localcontext
from pathlib import Path

from plaineda.analysis.application import resolve_study
from plaineda.application import Context, registry
from plaineda.board import source as board_source
from plaineda.board.unit_conversion import convert_board_units
from plaineda.cli import main
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import sequence, table
from plaineda.core.resolution import Resolver
from plaineda.core.transactions import Publication
from plaineda.core.values import Units
from tests.support import temporary_directory

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/analysis/board"


def load(path):
    return registry().load(path, Context(Resolver(())), portable=True)


class MetalStudyTests(unittest.TestCase):
    def package(self, root):
        target = root / "sources"
        shutil.copytree(FIXTURE, target)
        return target / "studies/dc-metal.toml", target / "studies/copper.toml"

    def edit(self, path, old, new):
        text = path.read_text("utf-8")
        self.assertIn(old, text)
        path.write_text(text.replace(old, new), "utf-8")

    def cli(self, *args):
        output = io.StringIO()
        with redirect_stdout(output):
            status = main(["--json", *map(str, args)])
        self.assertEqual(status, 0, output.getvalue())
        return json.loads(output.getvalue(), parse_float=Decimal)

    def binding(self, loaded):
        return table(table(loaded.display.require("materials")).require("COUPON_CU"))

    def test_public_inspection_graph_validation_and_provenance_after_relocation(self):
        with temporary_directory() as root:
            study, library = self.package(root)
            self.edit(study, "copper.toml", "forward.toml")
            (study.parent / "forward.toml").write_text('ref = "copper.toml"\n', "utf-8")
            view = self.cli("inspect", study)
            binding = view["materials"]["COUPON_CU"]
            evaluation = binding["evaluations"][0]
            self.assertEqual(evaluation["conductivity"], {"value": 53422330, "unit": "S/m"})
            self.assertEqual(evaluation["rows"], [2, 3])
            self.assertEqual(binding["board_scalar"], {"value": 580000, "unit": "mho/cm"})
            self.assertEqual(binding["source"], str(library))
            self.assertEqual({row["disposition"] for row in binding["layers"]}, {"bound"})
            self.assertEqual(view["readiness"]["status"], "blocked")
            self.assertEqual(
                {row["code"] for row in view["readiness"]["issues"]},
                {"NATIVE_EXECUTION_UNQUALIFIED", "RETURN_PATH_UNVERIFIED"},
            )
            graph = self.cli("graph", study)
            self.assertIn(str(library), {row["path"] for row in graph["inputs"]})
            valid = self.cli("validate", "--portable", study)
            self.assertEqual(valid["semantic_digest"], graph["semantic_digest"])
            why = self.cli(
                "why", study, "materials.COUPON_CU.evaluations[index=0].conductivity.value"
            )
            self.assertIn(str(library), {row["source"] for row in why["origins"]})
            self.assertTrue(any(row["field"] == "temperature" for row in why["origins"]))
            relocated = root / "relocated"
            shutil.copytree(study.parent.parent, relocated)
            self.assertEqual(
                load(study).semantic, load(relocated / "studies/dc-metal.toml").semantic
            )

    def test_complete_curve_snapshot_guards_publication_and_semantic_comparison(self):
        with temporary_directory() as root:
            study, library = self.package(root)
            captured = load(study)
            snapshot = captured.snapshot
            destination = root / "report.txt"
            destination.write_text("previous", "utf-8")
            with (
                self.assertRaises(PlainEDAError) as raised,
                Publication(
                    destination,
                    root / "state",
                    replace=True,
                    inputs=snapshot.publication_inputs,
                    input_guard=snapshot.verify_bindings,
                ) as publication,
            ):
                publication.staged.write_text("candidate", "utf-8")
                self.edit(library, "40599460", "40000000")
                publication.commit(lambda _: None)
            self.assertEqual(raised.exception.diagnostic.code, "INPUT_CHANGED")
            self.assertEqual(destination.read_text("utf-8"), "previous")
            changed = load(study)
            self.assertNotEqual(captured.semantic, changed.semantic)
            self.assertEqual(
                self.binding(captured).require("evaluations"),
                self.binding(changed).require("evaluations"),
            )

    def test_equal_layer_override_remains_unresolved_and_other_layer_bound(self):
        with temporary_directory() as root:
            study, _ = self.package(root)
            tech = study.parent.parent / "coupon/board.sources/technology.toml"
            self.edit(tech, 'name = "TOP"', 'name = "TOP"\nconductivity = 580000')
            view = load(study).display
            layers = {
                table(row).require("name"): table(row)
                for row in sequence(self.binding(load(study)).require("layers"))
            }
            self.assertEqual(layers["TOP"].get("disposition"), "override-unresolved")
            self.assertIsNone(layers["TOP"].get("effective_conductivity"))
            self.assertEqual(layers["BOTTOM"].get("disposition"), "bound")
            issues = sequence(table(view.require("readiness")).require("issues"))
            issue = next(
                table(row)
                for row in issues
                if table(row).get("code") == "MATERIAL_LAYER_PRECEDENCE_UNDEFINED"
            )
            self.assertTrue(str(issue.require("location")).startswith(str(tech) + ":"))

    def test_repeating_interpolation_is_half_even_without_decimal_context_leak(self):
        with temporary_directory() as root:
            study, _ = self.package(root)
            self.edit(study, "50 degC", "30 degC")
            for rounding in (ROUND_UP, ROUND_DOWN):
                with self.subTest(rounding=rounding), localcontext() as context:
                    context.prec = 2
                    context.rounding = rounding
                    context.traps[Inexact] = True
                    context.traps[Rounded] = True
                    context.flags[Inexact] = True
                    settings = (context.prec, context.rounding, dict(context.traps))
                    flags = dict(context.flags)
                    row = table(sequence(self.binding(load(study)).require("evaluations"))[0])
                    self.assertEqual(
                        table(row.require("conductivity")).get("value"),
                        Decimal("57095856.666666666666666666666666666666666666666667"),
                    )
                    self.assertIs(row.get("rounded"), True)
                    self.assertEqual(sequence(row.require("rows")), (1, 2))
                    self.assertEqual(
                        (context.prec, context.rounding, dict(context.traps)), settings
                    )
                    self.assertEqual(dict(context.flags), flags)

    def test_sheet_resistance_uses_exact_interpolation_and_tracks_forwarded_sources(self):
        with temporary_directory() as root:
            study, library = self.package(root)
            tech = study.parent.parent / "coupon/board.sources/technology.toml"
            self.edit(study, "50 degC", "21 degC")
            self.edit(
                library,
                "rows = [[20, 59600000], [25, 58000000], [40, 55287570], "
                "[60, 51557090], [140, 40599460]]",
                "rows = [[20, 1000000], [23, 2000000]]",
            )
            self.edit(tech, 'name = "TOP"\nfunction = "signal"\nmaterial = "COUPON_CU"\n'
                      'thickness = 0.035',
                      'name = "TOP"\nfunction = "signal"\nmaterial = "COUPON_CU"\n'
                      'thickness = 0.05')
            self.edit(tech, 'name = "BOTTOM"\nfunction = "signal"\nmaterial = "COUPON_CU"\n'
                      'thickness = 0.035',
                      'name = "BOTTOM"\nfunction = "signal"\nmaterial = "COUPON_CU"\n'
                      'thickness = 0.025')

            initial = self.cli("inspect", study)["materials"]["COUPON_CU"]["layers"]
            initial_readings = {
                row["name"]: row["sheet_resistance"] for row in initial
            }
            self.edit(library, "[[20, 1000000], [23, 2000000]]", "[[23, 2000000], [20, 1000000]]")
            self.edit(study, 'ref = "copper.toml"', 'ref = "forward.toml"')
            (study.parent / "forward.toml").write_text('ref = "copper.toml"\n', "utf-8")

            view = self.cli("inspect", study)
            binding = view["materials"]["COUPON_CU"]
            evaluation = binding["evaluations"][0]
            self.assertEqual(evaluation["rows"], [1, 0])
            self.assertTrue(evaluation["rounded"])
            layers = {row["name"]: row for row in binding["layers"]}
            self.assertEqual(layers["TOP"]["sheet_resistance"],
                             {"value": Decimal("0.015"), "unit": "ohm/sq"})
            self.assertEqual(layers["BOTTOM"]["sheet_resistance"],
                             {"value": Decimal("0.03"), "unit": "ohm/sq"})
            self.assertEqual(
                {name: row["sheet_resistance"] for name, row in layers.items()}, initial_readings
            )
            self.assertFalse(layers["TOP"]["rounded"])
            self.assertFalse(layers["BOTTOM"]["rounded"])
            self.assertEqual(view["readiness"]["status"], "blocked")

            why = self.cli(
                "why", study,
                "materials.COUPON_CU.layers[name=TOP].sheet_resistance.value",
            )
            origins = why["origins"]
            self.assertTrue(any(row["source"] == str(library) and ".rows[index=" in row["field"]
                                for row in origins))
            self.assertTrue(any(row["source"].endswith("technology.toml")
                                and 'layers[name="TOP"].thickness' in row["field"]
                                for row in origins), repr(origins))
            self.assertTrue(any(row["field"] == "units" for row in origins))
            self.assertTrue(any(row["field"].endswith("materials.COUPON_CU.ref")
                                for row in origins))
            self.assertTrue(any(row["field"] == "temperature" for row in origins))
            self.assertTrue(any(row["field"].endswith("materials.COUPON_CU.interpolation")
                                for row in origins))
            why_flag = self.cli(
                "why", study, "materials.COUPON_CU.layers[name=TOP].rounded"
            )
            self.assertEqual(why_flag["origins"], origins)

            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(main(["inspect", str(study)]), 0)
            self.assertIn("Sheet resistance TOP", output.getvalue())
            self.assertIn("0.015 ohm/sq", output.getvalue())

    def test_sheet_resistance_rounds_once_and_is_independent_of_decimal_context_and_units(self):
        expected = Decimal("0." + "3" * 50)
        with temporary_directory() as root:
            study, library = self.package(root)
            tech = study.parent.parent / "coupon/board.sources/technology.toml"
            self.edit(study, "50 degC", "20 degC")
            self.edit(
                library,
                "rows = [[20, 59600000], [25, 58000000], [40, 55287570], "
                "[60, 51557090], [140, 40599460]]",
                "rows = [[20, 1000000]]",
            )
            self.edit(tech, 'name = "TOP"\nfunction = "signal"\nmaterial = "COUPON_CU"\n'
                      'thickness = 0.035',
                      'name = "TOP"\nfunction = "signal"\nmaterial = "COUPON_CU"\n'
                      'thickness = 0.003')
            normal = self.cli("inspect", study)["materials"]["COUPON_CU"]["layers"][0]
            self.assertEqual(normal["sheet_resistance"], {"value": expected, "unit": "ohm/sq"})
            self.assertTrue(normal["rounded"])

            with localcontext() as context:
                context.prec = 2
                context.traps[Inexact] = True
                context.traps[Rounded] = True
                context.flags[Inexact] = True
                context.flags[Rounded] = True
                settings = (context.prec, context.rounding, dict(context.traps))
                flags = dict(context.flags)
                constrained = load(study).display
                selected = {
                    table(row).require("name"): table(row)
                    for row in sequence(table(table(constrained.require("materials")).require(
                        "COUPON_CU")).require("layers"))
                }["TOP"]
                self.assertEqual(
                    table(selected.require("sheet_resistance")).require("value"), expected
                )
                self.assertIs(selected.require("rounded"), True)
                self.assertEqual((context.prec, context.rounding, dict(context.traps)), settings)
                self.assertEqual(dict(context.flags), flags)

            unit_root = root / "um-case"
            unit_root.mkdir()
            unit_study, unit_library = self.package(unit_root)
            unit_tech = unit_study.parent.parent / "coupon/board.sources/technology.toml"
            self.edit(unit_study, "50 degC", "20 degC")
            self.edit(
                unit_library,
                "rows = [[20, 59600000], [25, 58000000], [40, 55287570], "
                "[60, 51557090], [140, 40599460]]",
                "rows = [[20, 1000000]]",
            )
            self.edit(
                unit_tech,
                'name = "TOP"\nfunction = "signal"\nmaterial = "COUPON_CU"\n'
                "thickness = 0.035",
                'name = "TOP"\nfunction = "signal"\nmaterial = "COUPON_CU"\n'
                "thickness = 0.003",
            )
            loaded = load(unit_study)
            study_model = resolve_study(unit_study, loaded.graph)
            converted = convert_board_units(study_model.board, Units("um", 4), source_only=True)
            converted_board = unit_root / "um-board" / "board.toml"
            board_source.write_source(converted.board, converted_board)
            self.edit(
                unit_study,
                'board = "../coupon/board.toml"',
                'board = "../../um-board/board.toml"',
            )
            unit_layers = {row["name"]: row for row in self.cli("inspect", unit_study)[
                "materials"]["COUPON_CU"]["layers"]}
            self.assertEqual(
                unit_layers["TOP"]["sheet_resistance"]["value"], expected
            )

    def test_sheet_resistance_limitations_preserve_layer_and_study_dispositions(self):
        with temporary_directory() as root:
            study, _ = self.package(root)
            tech = study.parent.parent / "coupon/board.sources/technology.toml"
            top = 'name = "TOP"\nfunction = "signal"\nmaterial = "COUPON_CU"\n'
            self.edit(tech, top + 'thickness = 0.035', top.rstrip())
            layers = {
                row["name"]: row
                for row in self.cli("inspect", study)["materials"]["COUPON_CU"]["layers"]
            }
            self.assertEqual(
                layers["TOP"]["sheet_resistance_limitation"]["reason"], "missing-thickness"
            )
            self.assertIn("sheet_resistance", layers["BOTTOM"])
            self.edit(tech, top, top + "thickness = 0\n")
            layers = {
                row["name"]: row
                for row in self.cli("inspect", study)["materials"]["COUPON_CU"]["layers"]
            }
            self.assertEqual(
                layers["TOP"]["sheet_resistance_limitation"]["reason"], "zero-thickness"
            )
            self.assertIn("sheet_resistance", layers["BOTTOM"])

            self.edit(tech, top + "thickness = 0\n", top + "thickness = 0.003\n")
            self.edit(
                tech,
                top + "thickness = 0.003",
                top + "thickness = 0.003\nconductivity = 580000",
            )
            layers = {
                row["name"]: row
                for row in self.cli("inspect", study)["materials"]["COUPON_CU"]["layers"]
            }
            self.assertEqual(layers["TOP"]["disposition"], "override-unresolved")
            self.assertNotIn("sheet_resistance", layers["TOP"])
            self.assertIn("sheet_resistance", layers["BOTTOM"])

            self.edit(study, "50 degC", "200 degC")
            view = self.cli("inspect", study)
            layers = {row["name"]: row for row in view["materials"]["COUPON_CU"]["layers"]}
            self.assertNotIn("sheet_resistance", layers["TOP"])
            self.assertNotIn("sheet_resistance", layers["BOTTOM"])
            self.assertEqual(layers["TOP"]["disposition"], "override-unresolved")
            self.assertEqual(layers["BOTTOM"]["disposition"], "unavailable")
            self.assertIn(
                "MODEL_TEMPERATURE_UNCOVERED",
                {row["code"] for row in view["readiness"]["issues"]},
            )

    def test_sheet_resistance_out_of_product_bounds_keeps_conductivity_and_validity(self):
        with temporary_directory() as root:
            study, library = self.package(root)
            tech = study.parent.parent / "coupon/board.sources/technology.toml"
            self.edit(study, "50 degC", "20 degC")
            self.edit(
                library,
                "rows = [[20, 59600000], [25, 58000000], [40, 55287570], "
                "[60, 51557090], [140, 40599460]]",
                "rows = [[20, 1e-100]]",
            )
            self.edit(tech, 'name = "TOP"\nfunction = "signal"\nmaterial = "COUPON_CU"\n'
                      'thickness = 0.035',
                      'name = "TOP"\nfunction = "signal"\nmaterial = "COUPON_CU"\n'
                      'thickness = 0.001')
            view = self.cli("inspect", study)
            binding = view["materials"]["COUPON_CU"]
            self.assertEqual(binding["evaluations"][0]["conductivity"]["value"], Decimal("1e-100"))
            top = next(row for row in binding["layers"] if row["name"] == "TOP")
            self.assertEqual(
                top["sheet_resistance_limitation"]["reason"], "product-number-bounds"
            )
            self.assertNotIn("sheet_resistance", top)
            self.assertTrue(self.cli("validate", "--portable", study)["semantic_digest"])

    def test_multiple_bindings_quoted_rename_and_case_insensitive_member(self):
        with temporary_directory() as root:
            study, _ = self.package(root)
            tech = study.parent.parent / "coupon/board.sources/technology.toml"
            self.edit(tech, "COUPON_CU", "1 Cu.layer")
            self.edit(study, "materials.COUPON_CU", 'materials."1 Cu.layer"')
            self.edit(study, 'material = "copper"', 'material = "COPPER"')
            self.edit(
                tech,
                '[[layers]]\nname = "TOP"',
                '[[materials]]\nname = "INNER"\nconductivity = 580000\n\n[[layers]]\nname = "TOP"',
            )
            self.edit(
                tech,
                'name = "BOTTOM"\nfunction = "signal"\nmaterial = "1 Cu.layer"',
                'name = "BOTTOM"\nfunction = "plane"\nmaterial = "INNER"',
            )
            self.edit(
                study,
                "[source]",
                '[materials.INNER]\nref = "copper.toml"\nmaterial = "copper"\n'
                'interpolation = "linear-in-temperature"\n\n[source]',
            )
            view = self.cli("inspect", study)
            bindings = view["materials"]
            self.assertEqual(set(bindings), {"1 Cu.layer", "INNER"})
            self.assertEqual([row["name"] for row in bindings["1 Cu.layer"]["layers"]], ["TOP"])
            self.assertEqual([row["name"] for row in bindings["INNER"]["layers"]], ["BOTTOM"])
            why = self.cli(
                "why", study, 'materials."1 Cu.layer".evaluations[index=0].conductivity.value'
            )
            self.assertEqual(why["value"], 53422330)
            self.edit(study, 'material = "COPPER"', 'material = "renamed"')
            with self.assertRaises(PlainEDAError) as raised:
                load(study)
            self.assertEqual(raised.exception.diagnostic.code, "MATERIAL_MEMBER_NOT_FOUND")

    def test_refusals_are_located_and_unused_negative_rows_are_not_ignored(self):
        cases = (
            ("study", 'material = "copper"', 'material = "missing"', "MATERIAL_MEMBER_NOT_FOUND"),
            ("study", "linear-in-temperature", "nearest", "INTERPOLATION_UNSUPPORTED"),
            ("study", "COUPON_CU", "coupon_cu", "MATERIAL_IDENTITY_NOT_FOUND"),
            ("library", "[140, 40599460]", "[140, 0]", "CONDUCTIVITY_NOT_POSITIVE"),
            ("library", "[140, 40599460]", "[25, 40599460]", "DUPLICATE_MATERIAL_COORDINATE"),
        )
        for target, before, after, code in cases:
            with self.subTest(code=code), temporary_directory() as root:
                study, library = self.package(root)
                owner = study if target == "study" else library
                self.edit(owner, before, after)
                with self.assertRaises(PlainEDAError) as raised:
                    load(study)
                self.assertEqual(raised.exception.diagnostic.code, code)
                self.assertTrue(raised.exception.diagnostic.location.startswith(str(owner) + ":"))
