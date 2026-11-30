"""Thermal density ranking stays exact across display rounding and Decimal contexts."""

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
from plaineda.core.resolution import Resolver
from tests.support import temporary_directory

EXAMPLE = Path(__file__).resolve().parents[2] / "docs/examples/analysis/thermal-power-map"


class ThermalDensityTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(temporary_directory()) / "thermal"
        shutil.copytree(EXAMPLE, self.root)
        self.study = self.root / "study.toml"
        self.power_map = self.root / "power-map.toml"
        self.api = registry()

    def write_map(self, length_unit, power_unit, blocks):
        lines = [
            'schema = "plaineda/power-map/1"',
            '',
            'footprint = "six-contact"',
            'frame = "footprint-xy"',
            f'length_unit = "{length_unit}"',
            f'power_unit = "{power_unit}"',
            '',
        ]
        for name, origin, size, power in blocks:
            lines.extend(
                [
                    "[[blocks]]",
                    f'name = "{name}"',
                    f"origin = [{origin[0]}, {origin[1]}]",
                    f"power = {power}",
                    f"size = [{size[0]}, {size[1]}]",
                    "",
                ]
            )
        self.power_map.write_text("\n".join(lines), encoding="utf-8")

    def cli(self, *args):
        output = io.StringIO()
        with redirect_stdout(output):
            status = main(["--json", *map(str, args)])
        self.assertEqual(status, 0, output.getvalue())
        return json.loads(output.getvalue(), parse_float=Decimal)

    def inspection(self):
        return self.cli("inspect", self.study)["power_map"]

    def digest(self):
        return self.cli("graph", self.study)["semantic_digest"]

    def load(self):
        return self.api.load(self.study, Context(Resolver(())), portable=True)

    @staticmethod
    def block_rows(power_map):
        return {row["name"]: row for row in power_map["blocks"]}

    def test_total_watts_and_readings_are_exact_across_orders_and_contexts(self):
        for powers, total, precisions in (
            (("6.51", "6.51", "0.08"), "13.10", (3, 28)),
            (
                ("6.000000000000000000000000001",) * 2
                + ("0.000000000000000000000000008",),
                "12.00000000000000000000000001",
                (28,),
            ),
        ):
            blocks = [
                (name, (2 * index, 0), (1, 1), power)
                for index, (name, power) in enumerate(zip(("a", "b", "c"), powers, strict=True))
            ]
            self.write_map("mm", "W", blocks)
            expected = self.inspection()
            expected_digest = self.digest()
            for order in (blocks, [blocks[0], blocks[2], blocks[1]]):
                self.write_map("mm", "W", order)
                for precision in precisions:
                    for trapped in (False, True):
                        with (
                            self.subTest(powers=powers, precision=precision, trapped=trapped),
                            localcontext() as context,
                        ):
                            context.prec = precision
                            context.traps[Inexact] = trapped
                            context.traps[Rounded] = trapped
                            context.flags[Inexact] = trapped
                            context.flags[Rounded] = trapped
                            flags = context.flags.copy()
                            result = self.inspection()
                            self.assertEqual(result["total_power"], Decimal(total))
                            self.assertEqual(
                                {
                                    name: row["power"]
                                    for name, row in self.block_rows(result).items()
                                },
                                {name: Decimal(power) for name, _, _, power in blocks},
                            )
                            self.assertEqual(result, expected)
                            self.assertEqual(self.digest(), expected_digest)
                            self.assertEqual(context.flags, flags)

    def test_exact_bounds_refuse_overlap_and_project_shared_edges(self):
        for precision in (3, 28):
            for second_x in ("13.01", "13.02"):
                self.write_map(
                    "mm", "W",
                    [
                        ("first", ("6.51", 0), ("6.51", 1), "1"),
                        ("second", (second_x, 0), (1, 1), "1"),
                    ],
                )
                with self.subTest(precision=precision, second_x=second_x), localcontext() as ctx:
                    ctx.prec = precision
                    ctx.traps[Inexact] = True
                    ctx.traps[Rounded] = True
                    flags = ctx.flags.copy()
                    if second_x == "13.01":
                        with self.assertRaises(PlainEDAError) as caught:
                            self.load()
                        diagnostic = caught.exception.diagnostic
                        self.assertEqual(diagnostic.code, "POWER_BLOCK_OVERLAP")
                        self.assertEqual(
                            diagnostic.location, f"{self.power_map}:blocks[1].origin"
                        )
                    else:
                        self.cli("validate", "--portable", self.study)
                        rows = self.block_rows(self.inspection())
                        shared = [Decimal("10"), Decimal("18.02")]
                        self.assertEqual(rows["first"]["corners"][1], shared)
                        self.assertEqual(rows["second"]["corners"][0], shared)
                        self.assertEqual(rows["first"]["area"], Decimal("6.51"))
                        self.assertEqual(
                            rows["first"]["center"], [Decimal("9.5"), Decimal("14.765")]
                        )
                    self.assertEqual(ctx.flags, flags)

    def test_watts_ignore_caller_exponent_limits_and_preserve_flags(self):
        self.write_map(
            "mm", "W",
            [("large", (0, 0), (1, 1), "1e10"), ("small", (2, 0), (1, 1), "1")],
        )
        with localcontext() as context:
            context.Emax = 9
            context.Emin = -9
            context.prec = 3
            context.traps[Inexact] = True
            context.traps[Rounded] = True
            flags = context.flags.copy()
            self.assertEqual(self.inspection()["total_power"], Decimal("10000000001"))
            self.assertEqual(context.flags, flags)

    def test_total_power_overflow_is_located_at_map_blocks(self):
        self.write_map(
            "mm", "W",
            [("a", (0, 0), (1, 1), "9e100"), ("b", (2, 0), (1, 1), "9e100")],
        )
        with self.assertRaises(PlainEDAError) as caught:
            self.load()
        diagnostic = caught.exception.diagnostic
        self.assertEqual(diagnostic.code, "INVALID_NUMBER")
        self.assertEqual(diagnostic.location, f"{self.power_map}:blocks")
        self.assertIn("total power", diagnostic.message)

    def test_length_power_area_and_centers_normalize_exactly_in_all_map_units(self):
        expected_digest = None
        for unit, size in (
            ("mm", ("25.4", "2.54")),
            ("cm", ("2.54", "0.254")),
            ("um", (25400, 2540)),
            ("mil", (1000, 100)),
            ("in", (1, "0.1")),
        ):
            self.write_map(unit, "mW", [("core", (0, 0), size, "64516")])
            with self.subTest(unit=unit), localcontext() as context:
                context.prec = 3
                context.traps[Inexact] = True
                context.traps[Rounded] = True
                flags = context.flags.copy()
                result = self.inspection()
                row = self.block_rows(result)["core"]
                self.assertEqual(row["power"], Decimal("64.516"))
                self.assertEqual(row["area"], Decimal("64.516"))
                self.assertEqual(row["density"], Decimal(1))
                self.assertEqual(row["center"], [Decimal("8.73"), Decimal("17.7")])
                digest = self.digest()
                if expected_digest is None:
                    expected_digest = digest
                self.assertEqual(digest, expected_digest)
                self.assertEqual(context.flags, flags)

        self.write_map("mm", "uW", [("tiny", (0, 0), (1, 1), "1e-10")])
        with localcontext() as context:
            context.prec = 3
            context.Emin = -9
            context.traps[Inexact] = True
            context.traps[Rounded] = True
            flags = context.flags.copy()
            self.assertEqual(self.inspection()["total_power"], Decimal("1e-16"))
            self.assertEqual(context.flags, flags)

    def test_invalid_individual_values_keep_their_field_diagnostics(self):
        for unit, origin, size, power, field in (
            ("mm", (0, 0), ("0.1", 1), "9e100", "power"),
            ("cm", ("1e100", 0), (1, 1), "1", "origin"),
            ("cm", (0, 0), ("1e100", 1), "1", "size"),
            ("mm", (0, 0), ("1e60", "1e60"), "1", "size"),
            ("mm", ("9" * 100 + "6", 0), (1, 1), "1", "origin"),
        ):
            self.write_map(unit, "W", [("invalid", origin, size, power)])
            with self.subTest(field=field, size=size), self.assertRaises(PlainEDAError) as caught:
                self.load()
            diagnostic = caught.exception.diagnostic
            self.assertEqual(diagnostic.code, "INVALID_NUMBER")
            self.assertEqual(diagnostic.location, f"{self.power_map}:blocks[0].{field}")

    def test_repeating_densities_rank_exactly_under_caller_contexts_and_reordering(self):
        higher = "1." + "0" * 59 + "1"
        blocks = [
            ("zeta", (3, 0), (3, 1), higher),
            ("alpha", (0, 0), (3, 1), "1"),
        ]
        self.write_map("mm", "W", blocks)
        expected_digest = self.digest()
        expected_rows = None

        for declarations in (blocks, list(reversed(blocks))):
            self.write_map("mm", "W", declarations)
            for precision in (6, 80):
                for rounding in (ROUND_UP, ROUND_DOWN):
                    with (
                        self.subTest(precision=precision, rounding=rounding),
                        localcontext() as context,
                    ):
                        context.prec = precision
                        context.rounding = rounding
                        context.traps[Inexact] = True
                        context.traps[Rounded] = True
                        result = self.inspection()
                        rows = self.block_rows(result)
                        self.assertEqual(result["peak_blocks"], ["zeta"])
                        self.assertEqual(rows["alpha"]["density"], rows["zeta"]["density"])
                        self.assertTrue(rows["alpha"]["density_rounded"])
                        self.assertTrue(rows["zeta"]["density_rounded"])
                        if expected_rows is None:
                            expected_rows = rows
                        else:
                            self.assertEqual(
                                {name: row["density"] for name, row in rows.items()},
                                {name: row["density"] for name, row in expected_rows.items()},
                            )
                        self.assertEqual(self.digest(), expected_digest)

        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["inspect", str(self.study)]), 0)
        self.assertIn("Peak blocks: zeta", output.getvalue())

    def test_exact_ties_are_name_sorted_across_equivalent_units_and_zero(self):
        metric = [
            ("zeta", (3, 0), (6, 1), "2"),
            ("alpha", (0, 0), (3, 1), "1"),
        ]
        self.write_map("mm", "W", metric)
        metric_result = self.inspection()
        metric_digest = self.digest()
        self.assertEqual(metric_result["peak_blocks"], ["alpha", "zeta"])
        self.assertEqual(
            metric_result["peak_density"], self.block_rows(metric_result)["alpha"]["density"]
        )

        micro = [
            ("zeta", (3000, 0), (6000, 1000), "2000"),
            ("alpha", (0, 0), (3000, 1000), "1000"),
        ]
        self.write_map("um", "mW", micro)
        micro_result = self.inspection()
        self.assertEqual(micro_result["peak_blocks"], ["alpha", "zeta"])
        self.assertEqual(micro_result["peak_density"], metric_result["peak_density"])
        self.assertEqual(self.digest(), metric_digest)

        zero = [("zeta", (3, 0), (3, 1), "0"), ("alpha", (0, 0), (3, 1), "0")]
        self.write_map("mm", "W", zero)
        zero_result = self.inspection()
        self.assertEqual(zero_result["peak_density"], Decimal(0))
        self.assertEqual(zero_result["peak_blocks"], [])

    def test_terminating_values_provenance_and_over_limit_density_readings(self):
        higher = "1." + "0" * 59 + "1"
        self.write_map("mm", "W", [("core", (0, 0), (1, 1), higher)])
        exact = self.block_rows(self.inspection())["core"]
        self.assertEqual(exact["density"], Decimal(higher))
        self.assertFalse(exact["density_rounded"])

        self.write_map("mm", "W", [("core", (0, 0), (3, 1), higher)])
        repeating = self.block_rows(self.inspection())["core"]
        self.assertTrue(repeating["density_rounded"])
        loaded = self.load()
        density = self.api.read(
            loaded, ("power_map", "blocks[name=core]", "density")
        )
        rounded = self.api.read(
            loaded, ("power_map", "blocks[name=core]", "density_rounded")
        )
        self.assertEqual(density.origins, rounded.origins)
        self.assertEqual(
            {(Path(item.source).name, ".".join(item.field)) for item in density.origins},
            {
                ("power-map.toml", 'blocks[name="core"].power'),
                ("power-map.toml", 'blocks[name="core"].size'),
                ("power-map.toml", "power_unit"),
                ("power-map.toml", "length_unit"),
            },
        )

        two_to_200 = 1606938044258990275541962092341162602522202993782792835301376
        self.write_map("mm", "W", [("broad", (0, 0), (two_to_200, 1), "1")])
        broad = self.block_rows(self.inspection())["broad"]
        self.assertTrue(broad["density"].is_finite())
        self.assertEqual(len(broad["density"].as_tuple().digits), 50)
        self.assertTrue(broad["density_rounded"])

    def test_large_and_tiny_finite_power_maps_remain_readable(self):
        self.write_map(
            "mm",
            "W",
            [
                ("large", (0, 0), ("1e30", "1e30"), "1e60"),
                ("tiny", ("1e30", 0), ("1e-30", "1e-30"), "1e-60"),
            ],
        )
        result = self.inspection()
        rows = self.block_rows(result)
        self.assertEqual(rows["large"]["density"], Decimal(1))
        self.assertEqual(rows["tiny"]["density"], Decimal(1))
        self.assertFalse(rows["large"]["density_rounded"])
        self.assertFalse(rows["tiny"]["density_rounded"])


if __name__ == "__main__":
    unittest.main()
