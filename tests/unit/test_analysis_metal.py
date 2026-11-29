"""Public DC metal characterization preserves source ownership and solver gates."""

import io
import json
import shutil
import unittest
from contextlib import redirect_stdout
from decimal import ROUND_DOWN, ROUND_UP, Decimal, Inexact, Rounded, localcontext
from pathlib import Path

from plaineda.application import Context, registry
from plaineda.cli import main
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import sequence, table
from plaineda.core.resolution import Resolver
from plaineda.core.transactions import Publication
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
