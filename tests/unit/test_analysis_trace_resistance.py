"""Real-file strip estimates preserve exact inputs, segment order and source ownership."""

import io
import json
import shutil
import unittest
from contextlib import redirect_stdout
from decimal import Context, Decimal, Inexact, Rounded, localcontext
from pathlib import Path

from plaineda.analysis.application import resolve_study
from plaineda.application import Context as ApplicationContext
from plaineda.application import registry
from plaineda.board import source as board_source
from plaineda.board.unit_conversion import convert_board_units
from plaineda.cli import main
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.resolution import Resolver
from plaineda.core.values import Units
from tests.support import temporary_directory

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/analysis/board"
CURVE = "rows = [[20, 59600000], [25, 58000000], [40, 55287570], [60, 51557090], [140, 40599460]]"
PREFIX = "materials.COUPON_CU.layers[name=TOP].trace_segments"


class TraceResistanceTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(temporary_directory()) / "sources"
        shutil.copytree(FIXTURE, self.root)
        self.study = self.root / "studies/dc-metal.toml"
        self.library = self.root / "studies/copper.toml"
        self.routing = self.root / "coupon/board.sources/routing.toml"
        self.technology = self.root / "coupon/board.sources/technology.toml"
        self.api = registry()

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

    def view(self):
        return self.cli("inspect", self.study)

    def layers(self):
        return {row["name"]: row for row in self.view()["materials"]["COUPON_CU"]["layers"]}

    def segments(self):
        return self.layers()["TOP"]["trace_segments"]

    def why(self, index, field="resistance.value"):
        return self.cli("why", self.study, f"{PREFIX}[index={index}].{field}")

    def exact_case(self):
        self.edit(self.technology, "thickness = 0.035", "thickness = 0.003")
        self.edit(self.library, CURVE, "rows = [[50, 1000000]]")

    def add_line(self, start, end, extra=""):
        with self.routing.open("a", encoding="utf-8") as stream:
            stream.write(
                '\n[[routes]]\nnet = "SIGNAL"\nlayer = "TOP"\n'
                f"start = {start}\nwidth = 0.50\n{extra}\n"
                f'[[routes.segments]]\nkind = "line"\nto = {end}\n'
            )

    def test_coupon_width_edit_is_local_and_public_summary_keeps_readiness_blocked(self):
        layers = self.layers()
        self.assertEqual(layers["BOTTOM"]["trace_segments"], [])
        rows = layers["TOP"]["trace_segments"]
        self.assertEqual(len(rows), 6)
        self.assertEqual(
            [row["squares"]["value"] for row in rows[:3]], [Decimal("20.25"), 8, Decimal("20.25")]
        )
        self.assertEqual(rows[1]["from"], [15, 2])
        self.assertEqual(rows[1]["to"], [15, 4])
        self.assertEqual(rows[1]["width"], Decimal("0.25"))
        self.assertEqual(rows[1]["unit"], "mm")
        with localcontext(Context(prec=50)):
            expected = Decimal(160000) / Decimal(37395631)
            half = Decimal(80000) / Decimal(37395631)
        self.assertEqual(rows[1]["resistance"], {"value": expected, "unit": "ohm", "rounded": True})
        self.assertFalse(rows[1]["squares"]["rounded"])
        self.edit(self.routing, "width = 0.25", "width = 0.50")
        changed = self.segments()
        self.assertEqual(changed[1]["squares"], {"value": 4, "rounded": False})
        self.assertEqual(changed[1]["resistance"]["value"], half)
        self.assertEqual(changed[0], rows[0])
        self.assertEqual(changed[2:], rows[2:])
        self.assertEqual(self.view()["readiness"]["status"], "blocked")
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["inspect", str(self.study)]), 0)
        self.assertIn("Trace segments TOP", output.getvalue())
        self.assertIn("6 measured, 0 limited", output.getvalue())

    def test_exact_diagonal_and_irrational_readings_round_from_independent_inputs(self):
        self.exact_case()
        self.add_line("[30, 10]", "[30.90, 11.20]")
        layer = self.layers()["TOP"]
        self.assertTrue(layer["rounded"])
        self.assertEqual(layer["sheet_resistance"]["value"], Decimal("0." + "3" * 50))
        row = layer["trace_segments"][-1]
        self.assertEqual(row["squares"], {"value": 3, "rounded": False})
        self.assertEqual(row["resistance"], {"value": 1, "unit": "ohm", "rounded": False})
        self.edit(self.routing, "to = [30.90, 11.20]", "to = [30.50, 10.50]")
        row = self.segments()[-1]
        self.assertEqual(
            row["squares"],
            {
                "value": Decimal("1.4142135623730950488016887242096980785696718753769"),
                "rounded": True,
            },
        )
        self.assertEqual(
            row["resistance"],
            {
                "value": Decimal("0.47140452079103168293389624140323269285655729179232"),
                "unit": "ohm",
                "rounded": True,
            },
        )
        self.edit(self.routing, "start = [30, 10]", "start = [30.50, 10.50]")
        self.edit(self.routing, "to = [30.50, 10.50]", "to = [30, 10]")
        reverse = self.segments()[-1]
        self.assertEqual(reverse["squares"], row["squares"])
        self.assertEqual(reverse["resistance"], row["resistance"])

    def test_provenance_tracks_authored_rows_after_route_reorder_and_forwarding(self):
        self.edit(self.study, 'ref = "copper.toml"', 'ref = "forward.toml"')
        (self.study.parent / "forward.toml").write_text('ref = "copper.toml"\n', "utf-8")
        for reordered in (False, True):
            if reordered:
                text = self.routing.read_text("utf-8")
                head, signal, ground = text.split("[[routes]]")
                self.routing.write_text(
                    head + "[[routes]]" + ground + "\n[[routes]]" + signal, "utf-8"
                )
            route_index = 1 if reordered else 0
            segment_index = 4 if reordered else 1
            why = self.why(segment_index)
            owners = {(Path(row["source"]).name, row["field"]) for row in why["origins"]}
            for field in (
                f"routes[index={route_index}].segments[index=0].to",
                f"routes[index={route_index}].segments[index=1].to",
                f"routes[index={route_index}].segments[index=1].width",
                f"routes[index={route_index}].layer",
            ):
                self.assertIn(("routing.toml", field), owners)
            self.assertTrue(
                any(
                    name == "technology.toml" and field.endswith(".thickness")
                    for name, field in owners
                )
            )
            for index in (2, 3):
                self.assertTrue(
                    any(
                        name == "copper.toml" and f"rows[index={index}]" in field
                        for name, field in owners
                    )
                )
            self.assertIn("temperature", {field for _, field in owners})
            graph = self.cli("graph", self.study)
            self.assertIn(
                str(self.study.parent / "forward.toml"), {row["path"] for row in graph["inputs"]}
            )
            squares = self.why(segment_index, "squares.value")["origins"]
            self.assertFalse(any(row["source"] == str(self.library) for row in squares))
            first = self.why(3 if reordered else 0)["origins"]
            fields = {row["field"] for row in first if row["source"] == str(self.routing)}
            self.assertIn(f"routes[index={route_index}].start", fields)
            self.assertIn(f"routes[index={route_index}].width", fields)

    def test_missing_zero_and_unresolved_inputs_keep_squares_and_refuse_resistance_query(self):
        for replacement, reason in (
            ("", "missing-thickness"),
            ("thickness = 0", "zero-thickness"),
            ("thickness = 0.035\nconductivity = 580000", "override-unresolved"),
        ):
            with self.subTest(reason=reason):
                original = self.technology.read_text("utf-8")
                self.edit(self.technology, "thickness = 0.035", replacement)
                row = self.segments()[1]
                self.assertEqual(row["squares"]["value"], 8)
                self.assertEqual(row["resistance_limitation"]["reason"], reason)
                self.assertNotIn("resistance", row)
                loaded = self.api.load(self.study, ApplicationContext(Resolver(())), portable=True)
                with self.assertRaises(PlainEDAError) as caught:
                    self.api.read(
                        loaded,
                        (
                            "materials",
                            "COUPON_CU",
                            "layers[name=TOP]",
                            "trace_segments[index=1]",
                            "resistance",
                            "value",
                        ),
                    )
                self.assertEqual(caught.exception.diagnostic.code, "FIELD_NOT_FOUND")
                self.technology.write_text(original, "utf-8")
        self.edit(self.study, "50 degC", "200 degC")
        row = self.segments()[1]
        self.assertEqual(row["squares"]["value"], 8)
        self.assertEqual(row["resistance_limitation"]["reason"], "unavailable")

    def test_taper_is_local_equal_width_taper_is_uniform_and_parallel_trace_is_independent(self):
        baseline = self.segments()
        self.edit(self.routing, "width = 0.25", "width = 0.25\ntaper = { end_width = 0.10 }")
        rows = self.segments()
        self.assertNotIn("resistance", rows[1])
        self.assertNotIn("squares", rows[1])
        self.assertEqual(rows[1]["geometry_limitation"]["reason"], "variable-width")
        self.assertIn(str(self.routing), rows[1]["geometry_limitation"]["location"])
        self.assertIn("segments[index=1].taper", rows[1]["geometry_limitation"]["field"])
        self.assertEqual(rows[0], baseline[0])
        self.assertEqual(rows[2:], baseline[2:])
        self.edit(self.routing, "end_width = 0.10", "end_width = 0.25")
        self.assertEqual(self.segments(), baseline)
        self.add_line("[15.50, 2]", "[15.50, 4]")
        self.assertEqual(self.segments()[:6], baseline)
        self.assertEqual(len(self.segments()), 7)

    def test_unused_stackup_has_no_effect_but_every_assigned_stackup_must_cover_layer(self):
        baseline = self.segments()
        with self.technology.open("a", encoding="utf-8") as stream:
            stream.write('\n[[stackups]]\nname = "FLEX"\nlayers = ["BOTTOM"]\n')
        self.assertEqual(self.segments(), baseline)
        with self.technology.open("a", encoding="utf-8") as stream:
            stream.write(
                '\n[[zones]]\nname = "FLEX_ZONE"\nstackup = "FLEX"\n'
                'boundary = { type = "path", start = [14, 1], closed = true, segments = ['
                '{ kind = "line", to = [16, 1] }, { kind = "line", to = [16, 5] }, '
                '{ kind = "line", to = [14, 5] }, { kind = "line", to = [14, 1] }] }\n'
            )
        row = self.segments()[1]
        self.assertEqual(row["squares"]["value"], 8)
        self.assertEqual(row["resistance_limitation"]["reason"], "stackup-coverage-unverified")
        self.edit(self.technology, 'layers = ["BOTTOM"]', 'layers = ["TOP", "BOTTOM"]')
        self.assertEqual(self.segments(), baseline)
        self.edit(
            self.technology, 'layers = ["TOP", "CORE", "BOTTOM"]', 'layers = ["CORE", "BOTTOM"]'
        )
        self.assertEqual(
            self.segments()[1]["resistance_limitation"]["reason"], "stackup-coverage-unverified"
        )

    def test_repeated_geometry_is_not_deduplicated(self):
        self.add_line("[30, 10]", "[30.90, 11.20]")
        self.add_line("[30, 10]", "[30.90, 11.20]")
        rows = self.segments()
        self.assertEqual(len(rows), 8)
        self.assertEqual(rows[-1], rows[-2])

    def test_decimal_context_and_unit_conversion_preserve_readings(self):
        self.exact_case()
        self.add_line("[30, 10]", "[30.50, 10.50]")
        expected = self.segments()
        with localcontext() as context:
            context.prec = 2
            context.traps[Inexact] = context.traps[Rounded] = True
            context.flags[Inexact] = context.flags[Rounded] = True
            before = (context.copy(), dict(context.flags))
            loaded = self.api.load(self.study, ApplicationContext(Resolver(())), portable=True)
            for field in ("squares", "resistance"):
                reading = self.api.read(
                    loaded,
                    (
                        "materials",
                        "COUPON_CU",
                        "layers[name=TOP]",
                        "trace_segments[index=6]",
                        field,
                        "value",
                    ),
                )
                self.assertEqual(reading.value, expected[-1][field]["value"])
            self.assertEqual(dict(context.flags), before[1])
            self.assertEqual(context.prec, before[0].prec)
            self.assertEqual(context.traps, before[0].traps)
        model = resolve_study(self.study, loaded.graph)
        converted = convert_board_units(model.board, Units("um", 4), source_only=True)
        destination = self.root / "converted/board.toml"
        board_source.write_source(converted.board, destination)
        self.edit(self.study, "../coupon/board.toml", "../converted/board.toml")
        rows = self.segments()
        for old, new in zip(expected, rows, strict=True):
            self.assertEqual(old["squares"], new["squares"])
            self.assertEqual(old["resistance"], new["resistance"])
            self.assertEqual(new["unit"], "um")

    def test_geometry_limitations_include_arcs_tabs_and_active_fillet_policies(self):
        baseline = self.segments()
        original = self.routing.read_text("utf-8")
        variants = (
            (
                'kind = "line"\nto = [15, 4]',
                'kind = "arc"\nto = [15, 4]\ncenter = [15, 3]\nclockwise = false',
                "arc",
            ),
            ("width = 0.25", "width = 0.25\nstatic_fillet = { radius = 0.1 }", "active-fillet"),
            ("width = 0.25", 'width = 0.25\nroute_tab = { graft = "tab" }', "route-tab"),
        )
        for old, new, reason in variants:
            with self.subTest(reason=reason):
                self.edit(self.routing, old, new)
                rows = self.segments()
                self.assertEqual(rows[1]["geometry_limitation"]["reason"], reason)
                self.assertEqual(rows[0], baseline[0])
                self.assertEqual(rows[2:], baseline[2:])
                self.routing.write_text(original, "utf-8")
        self.edit(
            self.routing, "width = 0.2\n", "width = 0.2\ndynamic_fillet = { enabled = true }\n"
        )
        rows = self.segments()
        self.assertTrue(
            all(row["geometry_limitation"]["reason"] == "active-fillet" for row in rows[:3])
        )
        self.assertEqual(rows[3:], baseline[3:])
        self.edit(self.routing, "enabled = true", "enabled = false")
        self.assertEqual(self.segments(), baseline)

    def test_resistance_bounds_do_not_suppress_independent_square_count(self):
        self.edit(self.library, CURVE, "rows = [[50, 1e-100]]")
        row = self.segments()[1]
        self.assertEqual(row["squares"], {"value": 8, "rounded": False})
        self.assertEqual(row["resistance_limitation"]["reason"], "product-number-bounds")
        self.assertNotIn("resistance", row)
        self.edit(self.library, "1e-100", "1e-90")
        self.assertIn("resistance", self.segments()[1])

    def test_repeating_interpolated_conductivity_can_give_exact_segment_resistance(self):
        self.edit(self.technology, "thickness = 0.035", "thickness = 0.003")
        self.edit(self.study, "50 degC", "21 degC")
        self.edit(self.library, CURVE, "rows = [[20, 1000000], [23, 2000000]]")
        self.add_line("[30, 10]", "[30.90, 11.20]")
        binding = self.view()["materials"]["COUPON_CU"]
        self.assertTrue(binding["evaluations"][0]["rounded"])
        row = binding["layers"][0]["trace_segments"][-1]
        self.assertEqual(row["squares"], {"value": 3, "rounded": False})
        self.assertEqual(
            row["resistance"], {"value": Decimal("0.75"), "unit": "ohm", "rounded": False}
        )

    def test_long_terminating_resistance_stays_exact_and_plane_layers_are_included(self):
        self.exact_case()
        self.edit(self.technology, 'function = "signal"', 'function = "plane"')
        self.edit(self.library, "rows = [[50, 1000000]]", f"rows = [[50, {2**100 * 1000000}]]")
        self.add_line("[30, 10]", "[30.90, 11.20]")
        row = self.segments()[-1]
        with localcontext(Context(prec=128)):
            resistance = Decimal(1) / Decimal(2) ** 100
        self.assertGreater(len(resistance.as_tuple().digits), 50)
        self.assertEqual(row["squares"], {"value": 3, "rounded": False})
        self.assertEqual(row["resistance"], {"value": resistance, "unit": "ohm", "rounded": False})
        self.edit(self.technology, 'material = "COUPON_CU"\n', "")
        self.assertEqual(self.view()["materials"]["COUPON_CU"]["layers"], [])

    def test_board_fillet_policy_is_inherited_and_explicit_false_restores_only_one_route(self):
        baseline = self.segments()
        self.edit(
            self.technology,
            'schema = "plaineda/board-technology/1"',
            'schema = "plaineda/board-technology/1"\ndynamic_fillet = { enabled = true }',
        )
        rows = self.segments()
        self.assertTrue(
            all(row["geometry_limitation"]["reason"] == "active-fillet" for row in rows)
        )
        self.assertIn(str(self.technology), rows[1]["geometry_limitation"]["location"])
        self.edit(
            self.routing, "width = 0.2\n", "width = 0.2\ndynamic_fillet = { enabled = false }\n"
        )
        rows = self.segments()
        self.assertEqual(rows[:3], baseline[:3])
        self.assertTrue(all("geometry_limitation" in row for row in rows[3:]))
