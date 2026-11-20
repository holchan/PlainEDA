"""Footprint parameter and text-block dimensions follow extracted units."""

from __future__ import annotations

import sys
import unittest
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId, QuantizationPolicy, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.grids import Grid, Grids, LayerGrid
from plaineda.footprint.parameters import (
    Settings,
    Smoothing,
    TextBlock,
    convert_parameter_units,
)
from plaineda.footprint.shape_parameters import DynamicShapes, Hatch, Shapes


class FootprintParameterUnitTests(unittest.TestCase):
    def test_converts_dimensioned_settings_and_text_blocks_but_preserves_angles(self):
        settings = Settings(
            smoothing=Smoothing(minimum_pad_entry_length=D("2.54")),
            shapes=Shapes(
                dynamic=DynamicShapes(
                    hatch=Hatch(
                        line_width_1=D("0.254"),
                        line_spacing_1=D("0.508"),
                        line_angle_1=D("45"),
                        origin=Point(D("25.4"), D("-25.4")),
                    )
                )
            ),
            grids=Grids(
                non_etch=Grid(
                    origin_x=D("25.4"),
                    origin_y=D("-25.4"),
                    x_spacing=(D("2.54"),),
                    y_spacing=(D("1.27"),),
                ),
                layers=(
                    LayerGrid(
                        "ETCH/TOP",
                        Grid(
                            origin_x=D("25.4"),
                            origin_y=D("-25.4"),
                            x_spacing=(D("2.54"), D("5.08")),
                            y_spacing=(D("1.27"),),
                        ),
                    ),
                ),
            ),
        )
        block = TextBlock(
            EntityId("text-block:1"), 1, D("2.54"), D("1.27"), D("0.254"), D("0.127"), D("1.27")
        )

        converted, blocks, report = convert_parameter_units(
            settings, (block,), Units("mm", 3), Units("in", 4)
        )

        assert converted.smoothing is not None
        assert converted.shapes is not None and converted.shapes.dynamic is not None
        assert converted.shapes.dynamic.hatch is not None
        assert converted.grids is not None and converted.grids.non_etch is not None
        hatch = converted.shapes.dynamic.hatch
        grid = converted.grids.non_etch
        self.assertEqual(converted.smoothing.minimum_pad_entry_length, D("0.1000"))
        self.assertEqual(hatch.line_width_1, D("0.0100"))
        self.assertEqual(hatch.line_spacing_1, D("0.0200"))
        self.assertEqual(hatch.line_angle_1, D("45"))
        self.assertEqual(hatch.origin, Point(D("1.0000"), D("-1.0000")))
        self.assertEqual(grid.origin_x, D("1.0000"))
        self.assertEqual(grid.x_spacing, (D("0.1000"),))
        self.assertEqual(grid.y_spacing, (D("0.0500"),))
        assert converted.grids.layers
        self.assertEqual(converted.grids.layers[0].grid.x_spacing, (D("0.1000"), D("0.2000")))
        self.assertEqual(
            (blocks[0].width, blocks[0].height, blocks[0].line_width),
            (D("0.1000"), D("0.0500"), D("0.0100")),
        )
        self.assertEqual(blocks[0].index, block.index)
        self.assertEqual(len(report), 19)
        self.assertTrue(all(not row.quantized for row in report))

    def test_off_grid_parameter_conversion_refuses_without_field_evidence(self):
        settings = Settings(smoothing=Smoothing(minimum_pad_entry_length=D("1.115")))
        with self.assertRaises(PlainEDAError) as caught:
            convert_parameter_units(settings, (), Units("mil", 3), Units("mm", 4))
        self.assertEqual(caught.exception.diagnostic.code, "UNCHARACTERIZED_QUANTIZATION")
        self.assertEqual(
            caught.exception.diagnostic.location,
            "parameters.settings.smoothing.minimum_pad_entry_length",
        )

    def test_stale_parameter_policy_is_rejected(self):
        with self.assertRaises(PlainEDAError) as caught:
            convert_parameter_units(
                Settings(),
                (),
                Units("mm", 3),
                Units("in", 4),
                policies={
                    (
                        "parameters",
                        "settings.smoothing.minimum_pad_entry_length",
                    ): QuantizationPolicy("ROUND_HALF_EVEN", "native-evidence:stale-route")
                },
            )
        self.assertEqual(caught.exception.diagnostic.code, "UNUSED_QUANTIZATION_POLICY")


if __name__ == "__main__":
    unittest.main()
