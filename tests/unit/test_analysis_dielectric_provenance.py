"""Dielectric readings identify the authored curve and actual interpolation bracket."""

import io
import json
import shutil
import unittest
from contextlib import redirect_stdout
from decimal import ROUND_DOWN, ROUND_UP, Inexact, Rounded, localcontext
from decimal import Decimal as D
from pathlib import Path

from plaineda.application import Context, registry
from plaineda.cli import main
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import canonical_json, digest, sequence, table
from plaineda.core.resolution import Resolver
from tests.support import temporary_directory

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/analysis/board-return-connectivity"
CURVE = """schema = "plaineda/dielectric-characterization/1"
material = "COUPON_LAM"
temperature = "20 degC"
interpolation = "linear-in-frequency"

[[points]]
frequency = "2 GHz"
relative_permittivity = 4.2
loss_tangent = 0.010

[[points]]
frequency = "4000 MHz"
relative_permittivity = 4.0
loss_tangent = 0.014

[[points]]
frequency = "8 GHz"
relative_permittivity = 3.2
loss_tangent = 0.030
"""


class DielectricEvaluationSourceTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(temporary_directory()) / "board"
        shutil.copytree(FIXTURE.parent / "board", self.root)
        self.study = self.root / "studies/channel.toml"
        self.forward = self.study.with_name("laminate.toml")
        self.curve = self.study.with_name("curve.toml")
        self.original = self.forward.read_text(encoding="utf-8")
        self.api = registry()

    def load(self):
        return self.api.load(self.study, Context(Resolver(())), portable=True)

    def command(self, *args):
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(["--json", *map(str, args)])
        return code, json.loads(output.getvalue(), parse_float=D)

    def binding(self, loaded):
        return table(table(loaded.display.require("materials")).require("COUPON_LAM"))

    def assert_evaluations(self, loaded, provider, prefix="", values=None):
        binding = self.binding(loaded)
        self.assertEqual(binding.require("ref"), "laminate.toml")
        self.assertEqual(binding.require("source"), str(provider))
        rows = tuple(table(row) for row in sequence(binding.require("evaluations")))
        self.assertEqual(
            [row.require("relative_permittivity") for row in rows],
            values or [D("4.2"), D("3.9"), D("3.6")],
        )
        for row, bracket in zip(rows, ("0", "0:1", "1"), strict=True):
            self.assertEqual(row.require("source"), str(provider))
            self.assertEqual(row.require("basis"), f"{provider}:{prefix}points[{bracket}]")

    def assert_row_origins(self, loaded, provider, prefix=""):
        for index, points in ((0, (0,)), (1, (0, 1)), (2, (1,))):
            for field in ("basis", "relative_permittivity", "loss_tangent"):
                selector = f"materials.COUPON_LAM.evaluations[index={index}].{field}"
                reading = self.api.read(loaded, tuple(selector.split(".")))
                rows = {
                    event.field[-2]
                    for event in reading.origins
                    if event.source == str(provider)
                    and len(event.field) >= 2
                    and event.field[-2].startswith("points[")
                }
                self.assertEqual(rows, {f"points[index={point}]" for point in points})
                self.assertTrue(all(event.source for event in reading.origins))
                self.assertTrue(
                    all(
                        ".".join(event.field).startswith(prefix)
                        for event in reading.origins
                        if event.source == str(provider)
                    )
                )
                if field == "basis" and index == 1:
                    row = sequence(self.binding(loaded).require("evaluations"))[index]
                    selected = self.api.read(
                        loaded,
                        (
                            "materials", "COUPON_LAM",
                            "evaluations[facts=" + canonical_json(row) + "]", field,
                        ),
                    )
                    self.assertEqual(selected.value, reading.value)
                    self.assertEqual(selected.origins, reading.origins)
                if index == 1 and field != "loss_tangent":
                    code, why = self.command("why", self.study, selector)
                    self.assertEqual(code, 0, why)
                    self.assertEqual(why["value"], reading.value)
                    self.assertEqual(
                        [(event["source"], event["field"]) for event in why["origins"]],
                        [(event.source, ".".join(event.field)) for event in reading.origins],
                    )

    def test_direct_and_multiple_forwarding_refs_cite_supplier_and_compare_equal(self):
        baseline = self.root.with_name("direct")
        shutil.copytree(self.root, baseline)
        direct = self.load()
        self.assert_evaluations(direct, self.forward)
        self.assert_row_origins(direct, self.forward)
        self.curve.write_text(self.original, encoding="utf-8")
        middle = self.study.with_name("middle.toml")
        middle.write_text('ref = "curve.toml"\n', encoding="utf-8")
        self.forward.write_text('ref = "middle.toml"\n', encoding="utf-8")
        forwarded = self.load()
        self.assert_evaluations(forwarded, self.curve)
        self.assert_row_origins(forwarded, self.curve)
        self.assertEqual(direct.semantic, forwarded.semantic)
        self.assertEqual(
            self.api.diff(baseline / "studies/channel.toml", self.study, Context(Resolver(())))[2],
            (),
        )
        inputs = {item.path for item in forwarded.snapshot.inputs}
        self.assertTrue({self.forward, middle, self.curve} <= inputs)
        code, inspected = self.command("inspect", self.study)
        self.assertEqual(code, 0, inspected)
        self.assertEqual(inspected["materials"]["COUPON_LAM"]["source"], str(self.curve))
        self.assertEqual(inspected["materials"]["COUPON_LAM"]["ref"], "laminate.toml")
        self.assertEqual(
            [row["basis"] for row in inspected["materials"]["COUPON_LAM"]["evaluations"]],
            [f"{self.curve}:points[{bracket}]" for bracket in ("0", "0:1", "1")],
        )

    def catalog(self):
        catalog = self.study.with_name("catalog.toml")
        catalog.write_text(
            "[curves.laminate]\n"
            + self.original.replace("[[points]]", "[[curves.laminate.points]]")
            + "\n[curves.other]\n"
            + self.original.replace("[[points]]", "[[curves.other.points]]"),
            encoding="utf-8",
        )
        self.forward.write_text(
            'ref = "catalog.toml"\nsection = "curves.laminate"\n', encoding="utf-8"
        )
        return catalog

    def test_catalog_section_rows_snapshot_and_nearby_unselected_curve(self):
        direct = self.load()
        catalog = self.catalog()
        selected = self.load()
        self.assert_evaluations(selected, catalog, "curves.laminate.")
        self.assert_row_origins(selected, catalog, "curves.laminate.")
        self.assertEqual(direct.semantic, selected.semantic)
        code, graph = self.command("graph", self.study)
        self.assertEqual(code, 0, graph)
        for source in (catalog, self.forward):
            self.assertIn(str(source), {row["path"] for row in graph["inputs"]})
        original = catalog.read_text(encoding="utf-8")
        selected_text, other = original.split("[curves.other]", 1)
        catalog.write_text(
            selected_text + "[curves.other]" + other.replace("4.2", "4.6"), encoding="utf-8"
        )
        self.assert_evaluations(self.load(), catalog, "curves.laminate.")
        with self.assertRaises(PlainEDAError) as caught:
            self.api.read(selected, ("materials", "COUPON_LAM", "evaluations[index=1]", "basis"))
        self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
        self.assertEqual(caught.exception.diagnostic.location, str(catalog))
        catalog.write_text(original.replace("4.2", "4.6", 1), encoding="utf-8")
        self.assert_evaluations(
            self.load(), catalog, "curves.laminate.", [D("4.6"), D("4.1"), D("3.6")]
        )

    def test_parse_error_keeps_catalog_line_and_nonportable_ref_keeps_study_field(self):
        catalog = self.catalog()
        valid = catalog.read_text(encoding="utf-8")
        catalog.write_text(valid.replace("[curves.laminate]", "[curves.laminate"), encoding="utf-8")
        code, invalid = self.command("validate", self.study, "--portable")
        self.assertNotEqual(code, 0)
        self.assertEqual(invalid["error"], "INVALID_TOML")
        self.assertEqual(invalid["location"], str(catalog))
        self.assertIn("line 1", invalid["message"])
        catalog.write_text(valid, encoding="utf-8")
        self.assert_evaluations(self.load(), catalog, "curves.laminate.")
        self.study.write_text(
            self.study.read_text(encoding="utf-8").replace(
                'ref = "laminate.toml"', f"ref = {json.dumps(str(self.forward))}"
            ),
            encoding="utf-8",
        )
        with self.assertRaises(PlainEDAError) as caught:
            self.load()
        self.assertEqual(caught.exception.diagnostic.code, "NONPORTABLE_REFERENCE")
        self.assertEqual(
            caught.exception.diagnostic.location, f"{self.study}:materials.COUPON_LAM.ref"
        )
        code, invalid = self.command("validate", self.study, "--portable")
        self.assertNotEqual(code, 0)
        self.assertEqual(invalid["error"], "NONPORTABLE_REFERENCE")
        self.assertEqual(invalid["location"], f"{self.study}:materials.COUPON_LAM.ref")


class DielectricProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(temporary_directory()) / "relocated"
        shutil.copytree(FIXTURE, self.root)
        self.package = self.root / "board-return-connectivity"
        self.study = self.package / "study.toml"
        self.curve = self.package / "curve.toml"
        self.curve.write_text(CURVE, encoding="utf-8")
        source = self.study.read_text(encoding="utf-8")
        self.study.write_text(
            source.replace("../studies/laminate.toml", "curve.toml")
            .replace('start = "1 GHz"', 'start = "2 GHz"')
            .replace('stop = "10 GHz"', 'stop = "8 GHz"'),
            encoding="utf-8",
        )
        self.api = registry()

    def load(self, path=None):
        return self.api.load(path or self.study, Context(Resolver(())), portable=True)

    def replace(self, path, old, new):
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text)
        path.write_text(text.replace(old, new), encoding="utf-8")

    def rows(self, loaded):
        binding = table(table(loaded.display.require("materials")).require("COUPON_LAM"))
        return tuple(table(row) for row in sequence(binding.require("evaluations")))

    def origins(self, reading):
        return [
            (Path(event.source), ".".join(event.field), event.category) for event in reading.origins
        ]

    def expected(self, points, bounds, field, provider=None):
        provider = provider or self.curve
        result = [(self.study, "materials.COUPON_LAM.ref", "inline")]
        result.extend((self.study, f"sweep.{bound}", "inline") for bound in bounds)
        result.append((self.study, "temperature", "inline"))
        result.append((provider, "temperature", "shared-ref"))
        if len(points) > 1:
            result.append((provider, "interpolation", "shared-ref"))
        result.extend(
            (provider, f"points[index={index}].{key}", "shared-ref")
            for index in points
            for key in ("frequency", field)
        )
        return result

    def reading(self, loaded, selector="index=1", field="relative_permittivity"):
        return self.api.read(loaded, ("materials", "COUPON_LAM", f"evaluations[{selector}]", field))

    def test_standalone_normalized_frequency_and_coefficient_origins(self):
        loaded = self.load(self.curve)
        row = table(sequence(loaded.display.require("points"))[1])
        for selector in ("index=1", "facts=" + canonical_json(row)):
            for field, expected, authored in (
                (("frequency", "value"), D("4e9"), "frequency"),
                (("frequency", "unit"), "Hz", "frequency"),
                (("relative_permittivity",), D("4.0"), "relative_permittivity"),
                (("loss_tangent",), D(".014"), "loss_tangent"),
            ):
                with self.subTest(selector=selector, field=field):
                    reading = self.api.read(loaded, (f"points[{selector}]", *field))
                    self.assertEqual(reading.value, expected)
                    self.assertEqual(
                        self.origins(reading),
                        [(self.curve, f"points[index=1].{authored}", "inline")],
                    )
        temperature = self.api.read(loaded, ("temperature", "value"))
        self.assertEqual(temperature.value, D(20))
        self.assertEqual(self.origins(temperature), [(self.curve, "temperature", "inline")])
        self.assertIn('frequency = "4000 MHz"', self.curve.read_text(encoding="utf-8"))

    def test_midpoint_bracket_and_each_coefficient_writer(self):
        loaded = self.load()
        row = self.rows(loaded)[1]
        self.assertEqual(table(row.require("frequency")).require("value"), D("5e9"))
        self.assertEqual(row.require("basis"), f"{self.curve}:points[1:2]")
        for field, value in (("relative_permittivity", D("3.8")), ("loss_tangent", D(".018"))):
            for selector in ("index=1", "facts=" + canonical_json(row)):
                with self.subTest(field=field, selector=selector):
                    reading = self.reading(loaded, selector, field)
                    self.assertEqual(reading.value, value)
                    self.assertEqual(
                        self.origins(reading), self.expected((1, 2), ("start", "stop"), field)
                    )
        self.replace(self.curve, "relative_permittivity = 4.0", "relative_permittivity = 4.4")
        changed = self.rows(self.load())[1]
        self.assertEqual(changed.require("relative_permittivity"), D("4.1"))
        self.assertEqual(changed.require("loss_tangent"), D(".018"))
        self.curve.write_text(CURVE.replace("0.030", "0.046"), encoding="utf-8")
        changed = self.rows(self.load())[1]
        self.assertEqual(changed.require("relative_permittivity"), D("3.8"))
        self.assertEqual(changed.require("loss_tangent"), D(".022"))

    def test_exact_knot_uses_one_row_and_midpoint_uses_both_sweep_bounds(self):
        self.replace(self.study, 'stop = "8 GHz"', 'stop = "6 GHz"')
        loaded = self.load()
        row = self.rows(loaded)[1]
        self.assertEqual(row.require("evaluation"), "exact")
        self.assertEqual(row.require("basis"), f"{self.curve}:points[1]")
        self.assertEqual(table(row.require("frequency")).require("value"), D("4e9"))
        for field, value in (("relative_permittivity", D(4)), ("loss_tangent", D(".014"))):
            reading = self.reading(loaded, field=field)
            self.assertEqual(reading.value, value)
            self.assertEqual(self.origins(reading), self.expected((1,), ("start", "stop"), field))

    def test_uncovered_start_reindexes_displayed_midpoint_and_locates_issue(self):
        self.replace(self.study, 'start = "2 GHz"', 'start = "1 GHz"')
        loaded = self.load()
        self.assertEqual(len(self.rows(loaded)), 2)
        row = self.rows(loaded)[0]
        self.assertEqual(table(row.require("frequency")).require("value"), D("4.5e9"))
        self.assertEqual(row.require("basis"), f"{self.curve}:points[1:2]")
        reading = self.reading(loaded, "index=0")
        self.assertEqual(reading.value, D("3.9"))
        self.assertEqual(
            self.origins(reading), self.expected((1, 2), ("start", "stop"), "relative_permittivity")
        )
        issues = sequence(table(loaded.display.require("readiness")).require("issues"))
        coverage = [
            table(issue) for issue in issues if table(issue).get("code") == "MODEL_OUT_OF_RANGE"
        ]
        self.assertEqual(len(coverage), 1)
        self.assertEqual(coverage[0].require("location"), f"{self.study}:sweep")
        self.assertTrue(coverage[0].require("remedy"))

    def test_equal_provider_redirect_preserves_semantics_and_traces_actual_ref(self):
        before = self.load()
        provider = self.package / "second.toml"
        provider.write_bytes(self.curve.read_bytes())
        forward = self.package / "forward.toml"
        forward.write_text('ref = "second.toml"\n', encoding="utf-8")
        self.replace(self.study, 'ref = "curve.toml"', 'ref = "forward.toml"')
        redirected = self.load()
        self.assertEqual(digest(before.semantic), digest(redirected.semantic))
        self.assertNotEqual(before.snapshot.digest, redirected.snapshot.digest)
        inputs = {item.path for item in redirected.snapshot.inputs}
        self.assertEqual(
            inputs,
            {item.path for item in before.snapshot.inputs} - {self.curve} | {provider, forward},
        )
        self.assertTrue(
            any(
                edge.relationship == "ref" and edge.target == str(provider)
                for edge in redirected.snapshot.edges
            )
        )
        for selector in ("index=1", "facts=" + canonical_json(self.rows(redirected)[1])):
            reading = self.reading(redirected, selector)
            self.assertEqual(reading.value, D("3.8"))
            self.assertEqual(
                self.origins(reading),
                self.expected((1, 2), ("start", "stop"), "relative_permittivity", provider),
            )
        direct = self.api.read(self.load(forward), ("points[index=1]", "frequency", "value"))
        self.assertEqual(direct.value, D("4e9"))
        self.assertEqual(
            self.origins(direct), [(provider, "points[index=1].frequency", "shared-ref")]
        )

    def test_each_captured_input_guards_read_and_restoring_bytes_recovers(self):
        loaded = self.load()
        for item in loaded.snapshot.inputs:
            with self.subTest(source=item.path.relative_to(self.root)):
                original = item.path.read_bytes()
                try:
                    item.path.write_bytes(original + b"\n# changed captured source\n")
                    with self.assertRaises(PlainEDAError) as caught:
                        self.reading(loaded)
                    self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
                    self.assertEqual(caught.exception.diagnostic.location, str(item.path))
                finally:
                    item.path.write_bytes(original)
                self.assertEqual(self.reading(loaded).value, D("3.8"))

    def test_decimal_precision_does_not_change_interpolation_or_midpoint(self):
        with localcontext() as context:
            context.prec = 2
            context.clear_flags()
            loaded = self.load()
            self.assertEqual(self.reading(loaded).value, D("3.8"))
            self.assertEqual(self.reading(loaded, field="loss_tangent").value, D(".018"))

    def coupon(self):
        fixture = Path(__file__).resolve().parents[1] / "fixtures/analysis/board"
        self.package = self.root / "network-coupon"
        shutil.copytree(fixture, self.package)
        self.study = self.package / "studies/channel.toml"
        self.curve = self.package / "studies/laminate.toml"
        self.replace(self.study, 'start = "1 GHz"', 'start = "4 GHz"')

    def projection_coupon(self):
        fixture = (
            Path(__file__).resolve().parents[1]
            / "fixtures/analysis/board-return-projection"
        )
        self.package = self.root / "board-return-projection"
        shutil.copytree(fixture, self.package)
        self.study = self.package / "study.toml"
        self.curve = self.package / "studies/laminate.toml"

    def readiness_issues(self, loaded):
        readiness = table(loaded.display.require("readiness"))
        return tuple(table(issue) for issue in sequence(readiness.require("issues")))

    def test_frequency_on_unbound_material_belongs_to_board_layer(self):
        self.coupon()
        self.replace(self.study, 'start = "4 GHz"', 'start = "1 GHz"')
        technology = self.package / "coupon/board.sources/technology.toml"
        self.replace(technology, 'name = "TOP"', 'name = "TOP"\nfrequency = 1')
        loaded = self.load()
        binding = table(table(loaded.display.require("materials")).require("COUPON_LAM"))
        layers = tuple(table(layer) for layer in sequence(binding.require("layers")))
        self.assertEqual([layer.require("name") for layer in layers], ["CORE"])
        self.assertEqual(layers[0].require("function"), "dielectric")
        self.assertEqual(layers[0].require("material"), "COUPON_LAM")
        self.assertEqual(layers[0].require("board_scalar"), D("4.2"))
        self.assertEqual(layers[0].require("disposition"), "bound")
        midpoint = self.rows(loaded)[1]
        self.assertEqual(table(midpoint.require("frequency")).require("value"), D("5.5e9"))
        self.assertEqual(midpoint.require("relative_permittivity"), D("3.9"))
        issues = [
            issue for issue in self.readiness_issues(loaded)
            if issue.require("code") == "MATERIAL_LAYER_PRECEDENCE_UNDEFINED"
        ]
        self.assertEqual(len(issues), 1)
        self.assertIn("TOP", issues[0].require("message"))
        self.assertEqual(
            issues[0].require("location"), f'{technology}:layers[name="TOP"].frequency'
        )

    def test_layer_overrides_follow_shared_technology_and_temperature_independently(self):
        self.coupon()
        technology = self.package / "coupon/board.sources/technology.toml"
        self.replace(technology, 'name = "TOP"', 'name = "TOP"\nfrequency = 1')
        self.replace(technology, 'name = "CORE"', 'name = "CORE"\nfrequency = 0')
        self.replace(
            technology, '[[layers]]\nname = "TOP"',
            '[[materials]]\nname = "SECOND_LAM"\ndielectric_constant = 7.1\n\n'
            '[[layers]]\nname = "TOP"',
        )
        self.replace(
            technology, '[[stackups]]',
            '[[layers]]\nname = "SECOND_CORE"\nfunction = "dielectric"\n'
            'material = "SECOND_LAM"\nthickness = 0.1\n\n[[stackups]]',
        )
        self.replace(
            technology, '["TOP", "CORE", "BOTTOM"]',
            '["TOP", "CORE", "SECOND_CORE", "BOTTOM"]',
        )
        second_curve = self.package / "studies/second.toml"
        second_curve.write_text(
            self.curve.read_text(encoding="utf-8")
            .replace("COUPON_LAM", "SECOND_LAM")
            .replace("4.2", "7.2").replace("3.6", "6.6"), encoding="utf-8",
        )
        self.replace(
            self.study, '[[ports]]\nname = "input"',
            '[materials.SECOND_LAM]\nref = "second.toml"\n\n[[ports]]\nname = "input"',
        )
        provider = self.package / "shared/technology.toml"
        provider.parent.mkdir()
        original = technology.read_text(encoding="utf-8")
        header, layers = original.split("[[layers]]", 1)
        layer_text, stackups = layers.split("[[stackups]]", 1)
        declarations = layer_text.split("[[layers]]")
        provider.write_text(
            header + "".join("[[layers]]" + row for row in reversed(declarations))
            + "[[stackups]]" + stackups, encoding="utf-8",
        )
        self.replace(
            self.package / "coupon/board.toml",
            'file = "board.sources/technology.toml"', 'ref = "../shared/technology.toml"',
        )

        def inspect_layers():
            loaded = self.load()
            bindings = table(loaded.display.require("materials"))
            selected = {}
            for material, layer_name in (("COUPON_LAM", "CORE"), ("SECOND_LAM", "SECOND_CORE")):
                rows = sequence(table(bindings.require(material)).require("layers"))
                self.assertEqual(len(rows), 1)
                layer = table(rows[0])
                self.assertEqual(layer.require("name"), layer_name)
                selected[material] = layer
            issues = [
                issue for issue in self.readiness_issues(loaded)
                if issue.require("code") == "MATERIAL_LAYER_PRECEDENCE_UNDEFINED"
            ]
            return loaded, selected, issues

        loaded, selected, issues = inspect_layers()
        self.assertEqual(selected["COUPON_LAM"].require("frequency"), D(0))
        self.assertEqual(selected["COUPON_LAM"].require("disposition"), "override-unresolved")
        self.assertEqual(selected["SECOND_LAM"].require("disposition"), "bound")
        self.assertEqual(selected["SECOND_LAM"].require("board_scalar"), D("7.1"))
        second = table(table(loaded.display.require("materials")).require("SECOND_LAM"))
        self.assertEqual(table(sequence(second.require("evaluations"))[1]).require(
            "relative_permittivity"), D("6.8"))
        self.assertEqual(len(issues), 2)
        self.assertEqual(
            {issue.require("location") for issue in issues},
            {f'{provider}:layers[name="{name}"].frequency' for name in ("TOP", "CORE")},
        )
        for issue in issues:
            name = "TOP" if "TOP" in issue.require("location") else "CORE"
            self.assertIn(name, issue.require("message"))

        self.replace(provider, 'name = "CORE"\nfrequency = 0', 'name = "CORE"')
        _, selected, issues = inspect_layers()
        self.assertEqual(selected["COUPON_LAM"].require("disposition"), "bound")
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].require("location"), f'{provider}:layers[name="TOP"].frequency')
        self.replace(self.study, 'temperature = "20 degC"', 'temperature = "30 degC"')
        loaded, selected, issues = inspect_layers()
        self.assertEqual(selected["COUPON_LAM"].require("disposition"), "unavailable")
        self.assertEqual(self.rows(loaded), ())
        self.assertEqual(len(issues), 1)
        temperature_issues = [
            issue for issue in self.readiness_issues(loaded)
            if issue.require("code") == "MODEL_TEMPERATURE_UNCOVERED"
        ]
        self.assertEqual(len(temperature_issues), 2)
        for issue in temperature_issues:
            self.assertEqual(issue.require("location"), f"{self.study}:temperature")
        self.replace(provider, 'name = "TOP"\nfrequency = 1', 'name = "TOP"')
        _, selected, issues = inspect_layers()
        self.assertEqual(issues, [])
        self.assertEqual(selected["COUPON_LAM"].require("disposition"), "unavailable")

    def test_study_temperature_gates_evaluations_and_preserves_temperature_provenance(self):
        self.projection_coupon()
        baseline = self.load()
        self.assertEqual(
            [row.require("relative_permittivity") for row in self.rows(baseline)],
            [D("4.2"), D("3.9"), D("3.6")],
        )
        intervals = canonical_json(
            table(baseline.display.require("return_projection")).require("intervals")
        )
        self.assertNotIn(
            "MODEL_TEMPERATURE_UNCOVERED",
            {issue.require("code") for issue in self.readiness_issues(baseline)},
        )
        self.assertIn(
            "NATIVE_EXECUTION_UNQUALIFIED",
            {issue.require("code") for issue in self.readiness_issues(baseline)},
        )

        self.replace(self.study, 'temperature = "20 degC"', 'temperature = "30 degC"')
        uncovered = self.load()
        self.assertEqual(self.rows(uncovered), ())
        binding = table(table(uncovered.display.require("materials")).require("COUPON_LAM"))
        self.assertEqual(binding.require("disposition"), "unavailable")
        self.assertEqual(binding.require("board_scalar"), D("4.2"))
        model_temperature = table(table(binding.require("model")).require("temperature"))
        self.assertEqual(model_temperature.require("value"), D("20"))
        self.assertEqual(model_temperature.require("unit"), "degC")
        self.assertEqual(len(sequence(table(binding.require("model")).require("points"))), 2)
        self.assertTrue(sequence(binding.require("layers")))
        self.assertEqual(
            canonical_json(
                table(uncovered.display.require("return_projection")).require("intervals")
            ),
            intervals,
        )
        temperature_issues = [
            issue
            for issue in self.readiness_issues(uncovered)
            if issue.require("code") == "MODEL_TEMPERATURE_UNCOVERED"
        ]
        self.assertEqual(len(temperature_issues), 1)
        self.assertEqual(temperature_issues[0].require("location"), f"{self.study}:temperature")
        message = temperature_issues[0].require("message")
        self.assertIn("COUPON_LAM", message)
        self.assertIn("20 degC", message)
        self.assertIn("30 degC", message)
        self.assertIn(
            "NATIVE_EXECUTION_UNQUALIFIED",
            {issue.require("code") for issue in self.readiness_issues(uncovered)},
        )
        with self.assertRaises(PlainEDAError) as caught:
            self.reading(uncovered)
        self.assertEqual(caught.exception.diagnostic.code, "FIELD_NOT_FOUND")

        self.replace(self.curve, 'temperature = "20 degC"', 'temperature = "30 degC"')
        covered = self.load()
        self.assertEqual(
            [row.require("relative_permittivity") for row in self.rows(covered)],
            [D("4.2"), D("3.9"), D("3.6")],
        )
        self.assertNotIn(
            "MODEL_TEMPERATURE_UNCOVERED",
            {issue.require("code") for issue in self.readiness_issues(covered)},
        )
        self.assertIn(
            "NATIVE_EXECUTION_UNQUALIFIED",
            {issue.require("code") for issue in self.readiness_issues(covered)},
        )

        provider = self.package / "provider.toml"
        provider.write_bytes(self.curve.read_bytes())
        forwarding = self.package / "forward.toml"
        forwarding.write_text('ref = "provider.toml"\n', encoding="utf-8")
        self.replace(self.study, 'ref = "studies/laminate.toml"', 'ref = "forward.toml"')
        self.curve = provider
        forwarded = self.load()
        self.assertEqual(
            [row.require("relative_permittivity") for row in self.rows(forwarded)],
            [D("4.2"), D("3.9"), D("3.6")],
        )
        for field, value in (
            ("relative_permittivity", D("3.9")),
            ("rounded.relative_permittivity", False),
        ):
            path = f"materials.COUPON_LAM.evaluations[index=1].{field}"
            reading = self.api.read(forwarded, tuple(path.split(".")))
            self.assertEqual(reading.value, value)
            self.assertEqual(
                self.origins(reading),
                self.expected((0, 1), ("start", "stop"), "relative_permittivity", provider),
            )
            output = io.StringIO()
            with redirect_stdout(output):
                code = main(["--json", "why", str(self.study), path])
            self.assertEqual(code, 0, output.getvalue())
            why = json.loads(output.getvalue(), parse_float=D)
            self.assertEqual(why["value"], value)
            self.assertEqual(
                [
                    (Path(event["source"]), event["field"], event["category"])
                    for event in why["origins"]
                ],
                self.expected((0, 1), ("start", "stop"), "relative_permittivity", provider),
            )

        self.replace(self.study, 'stop = "10 GHz"', 'stop = "12 GHz"')
        partial = self.load()
        self.assertEqual(
            [table(row.require("frequency")).require("value") for row in self.rows(partial)],
            [D("1e9"), D("6.5e9")],
        )
        partial_codes = {issue.require("code") for issue in self.readiness_issues(partial)}
        self.assertIn("MODEL_OUT_OF_RANGE", partial_codes)
        self.assertNotIn("MODEL_TEMPERATURE_UNCOVERED", partial_codes)
        self.assertIn("NATIVE_EXECUTION_UNQUALIFIED", partial_codes)
        self.assertEqual(self.reading(partial, "index=0").value, D("4.2"))
        self.assertEqual(
            self.reading(partial, "index=1").value,
            D("3.8333333333333333333333333333333333333333333333333"),
        )

    def test_coupon_repeating_loss_is_reproducible_through_inspection_and_why(self):
        self.coupon()
        expected_loss = D("0.021666666666666666666666666666666666666666666666667")
        for rounding in (ROUND_UP, ROUND_DOWN):
            for trapped in (False, True):
                with self.subTest(rounding=rounding, trapped=trapped), localcontext() as context:
                    context.prec = 28
                    context.rounding = rounding
                    context.traps[Inexact] = trapped
                    context.traps[Rounded] = trapped
                    context.flags[Inexact] = trapped
                    context.flags[Rounded] = trapped
                    settings = (context.prec, context.rounding, dict(context.traps))
                    flags = dict(context.flags)
                    loaded = self.load()
                    first = self.rows(loaded)[0]
                    for field, value, rounded in (
                        ("relative_permittivity", D(4), False),
                        ("loss_tangent", expected_loss, True),
                    ):
                        self.assertEqual(first.require(field), value)
                        self.assertIs(table(first.require("rounded")).require(field), rounded)
                        for suffix, expected_value in (
                            ((field,), value), (("rounded", field), rounded)
                        ):
                            path = ("materials", "COUPON_LAM", "evaluations[index=0]", *suffix)
                            reading = self.api.read(loaded, path)
                            self.assertEqual(reading.value, expected_value)
                            self.assertEqual(
                                self.origins(reading), self.expected((0, 1), ("start",), field)
                            )
                            output = io.StringIO()
                            with redirect_stdout(output):
                                code = main(["--json", "why", str(self.study), ".".join(path)])
                            self.assertEqual(code, 0, output.getvalue())
                            why = json.loads(output.getvalue(), parse_float=D)
                            self.assertEqual(why["value"], expected_value)
                            self.assertEqual(
                                [
                                    (Path(e["source"]), e["field"], e["category"])
                                    for e in why["origins"]
                                ],
                                self.expected((0, 1), ("start",), field),
                            )
                    self.assertEqual(
                        (context.prec, context.rounding, dict(context.traps)), settings
                    )
                    self.assertEqual(dict(context.flags), flags)

    def test_coupon_cancelling_weight_preserves_long_terminating_coefficient_and_knot(self):
        self.coupon()
        upper = "4." + "0" * 59 + "3"
        expected = D("4." + "0" * 59 + "1")
        self.replace(self.curve, "relative_permittivity = 4.2", "relative_permittivity = 4.0")
        self.replace(self.curve, "relative_permittivity = 3.6", "relative_permittivity = " + upper)
        with localcontext() as context:
            context.prec = 28
            context.traps[Inexact] = True
            context.traps[Rounded] = True
            context.clear_flags()
            loaded = self.load()
            for index, value, points, bounds in (
                (0, expected, (0, 1), ("start",)),
                (2, D(upper), (1,), ("stop",)),
            ):
                row = self.rows(loaded)[index]
                for suffix, result in (
                    (("relative_permittivity",), value),
                    (("rounded", "relative_permittivity"), False),
                ):
                    reading = self.api.read(
                        loaded, ("materials", "COUPON_LAM", f"evaluations[index={index}]", *suffix)
                    )
                    self.assertEqual(reading.value, result)
                    self.assertEqual(
                        self.origins(reading),
                        self.expected(points, bounds, "relative_permittivity"),
                    )
                if index == 2:
                    self.assertFalse(table(row.require("rounded")).require("loss_tangent"))
            self.assertFalse(any(context.flags.values()))

    def test_dielectric_reference_keeps_authored_fields_and_states_rounding_policy(self):
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(
                ["--json", "reference", "analysis", "--schema", "dielectric-characterization"]
            )
        self.assertEqual(code, 0, output.getvalue())
        reference = json.loads(output.getvalue())
        self.assertEqual(
            {field["name"] for field in reference["fields"]},
            {"schema", "material", "temperature", "interpolation", "points"},
        )
        self.assertIn("50 significant digits, half-even", output.getvalue())
        self.assertIn("rounded.loss_tangent", output.getvalue())

    def test_public_why_reports_standalone_and_study_owners(self):
        for source, field, value, expected in (
            (
                self.curve,
                "points[index=1].frequency.value",
                D("4e9"),
                [(self.curve, "points[index=1].frequency", "inline")],
            ),
            (
                self.study,
                "materials.COUPON_LAM.evaluations[index=1].relative_permittivity",
                D("3.8"),
                self.expected((1, 2), ("start", "stop"), "relative_permittivity"),
            ),
        ):
            with self.subTest(source=source):
                output = io.StringIO()
                with redirect_stdout(output):
                    code = main(["--json", "why", str(source), field])
                self.assertEqual(code, 0, output.getvalue())
                result = json.loads(output.getvalue(), parse_float=D)
                self.assertEqual(result["value"], value)
                self.assertEqual(
                    [
                        (Path(event["source"]), event["field"], event["category"])
                        for event in result["origins"]
                    ],
                    expected,
                )
