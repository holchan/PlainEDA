"""Dielectric readings identify the authored curve and actual interpolation bracket."""

import io
import json
import shutil
import unittest
from contextlib import redirect_stdout
from decimal import Decimal as D
from decimal import localcontext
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
