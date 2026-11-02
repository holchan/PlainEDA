"""Typed source and fail-closed preflight for the characterized Region slice."""

from __future__ import annotations

import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.board import source
from plaineda.board.capabilities import Feature
from plaineda.core.constraints import ConstraintRule, CSet
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Line, Path
from plaineda.core.values import EntityId, Units
from plaineda.native.allegro.board.connections import regions_plan
from plaineda.native.allegro.board.port import preflight
from tests.support import temporary_directory

LAYER = "CONSTRAINT REGION/OUTER_LAYERS"


def rectangle() -> Path:
    points = ((D("100"), D("100")), (D("200"), D("100")),
              (D("200"), D("200")), (D("100"), D("200")))
    return Path(
        tuple(
            Line(m.Point(*start), m.Point(*end))
            for start, end in zip(points, (*points[1:], points[0]), strict=True)
        ),
        closed=True,
    )


def board(*, domain: m.NetClassDomain = m.NetClassDomain.PHYSICAL) -> m.Board:
    class_name = "POWER"
    family = "physical" if domain is m.NetClassDomain.PHYSICAL else "spacing"
    rule = "width_min" if family == "physical" else "shape_shape"
    constraints = m.BoardConstraints(
        csets=(CSet("REGION_CSET", family, (ConstraintRule(rule, D("0.2")),)),),
        net_classes=(m.NetClass(class_name, domain),),
        regions=(
            m.Region(
                "REGION_A",
                rectangle(),
                (LAYER,),
                (m.RegionClassRule(domain, class_name, "REGION_CSET"),),
            ),
        ),
    )
    return m.Board(
        EntityId("board-region-test"),
        "Region test",
        Units("mm", 4),
        logical=m.BoardLogical(
            nets=(
                m.Net(
                    "N_POWER",
                    classes=m.NetClassMemberships(**{domain.value: class_name}),
                ),
            )
        ),
        constraints=constraints,
    )


class BoardRegionTests(unittest.TestCase):
    def test_region_and_region_class_have_readable_source_and_roundtrip(self):
        authored = board()
        with temporary_directory() as root:
            manifest = source.write_source(authored, root / "board" / "board.toml")
            loaded = source.load(manifest)
            self.assertEqual(source.data(loaded.value), source.data(authored))
            self.assertEqual(loaded.document, source.data(authored))
            text = (manifest.parent / "board.sources" / "constraints.toml").read_text(
                encoding="utf-8"
            )
            self.assertIn('name = "REGION_A"', text)
            self.assertIn('class = "POWER"', text)
            self.assertNotIn("class_name", text)
        self.assertIn(Feature.REGIONS, source.required_features(authored))
        self.assertIn('(axlRegionCreate "REGION_A")', "\n".join(regions_plan(authored)))
        self.assertIn("axlDBCreateRectangle", "\n".join(regions_plan(authored)))
        self.assertIn("'physical", "\n".join(regions_plan(authored)))

    def test_region_class_rejects_dangling_class_and_cset(self):
        authored = board()
        with self.assertRaises(PlainEDAError) as missing_class:
            source.from_data(
                source.data(
                    replace(
                        authored,
                        constraints=replace(
                            authored.constraints,
                            regions=(
                                replace(
                                    authored.constraints.regions[0],
                                    class_rules=(
                                        replace(
                                            authored.constraints.regions[0].class_rules[0],
                                            class_name="MISSING",
                                        ),
                                    ),
                                ),
                            ),
                        ),
                    )
                )
            )
        self.assertEqual(
            missing_class.exception.diagnostic.code,
            "BOARD_DANGLING_REGION_CLASS_REFERENCE",
        )

        with self.assertRaises(PlainEDAError) as missing_cset:
            preflight(
                replace(
                    authored,
                    constraints=replace(
                        authored.constraints,
                        regions=(
                            replace(
                                authored.constraints.regions[0],
                                class_rules=(
                                    replace(
                                        authored.constraints.regions[0].class_rules[0],
                                        cset="MISSING",
                                    ),
                                ),
                            ),
                        ),
                    ),
                )
            )
        self.assertEqual(
            missing_cset.exception.diagnostic.code,
            "BOARD_DANGLING_REGION_CSET_REFERENCE",
        )

    def test_only_observed_physical_region_relation_and_layer_are_supported(self):
        with self.assertRaises(PlainEDAError) as domain:
            preflight(board(domain=m.NetClassDomain.SPACING))
        self.assertEqual(
            domain.exception.diagnostic.code, "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED"
        )

        authored = board()
        with self.assertRaises(PlainEDAError) as layer:
            preflight(
                replace(
                    authored,
                    constraints=replace(
                        authored.constraints,
                        regions=(replace(authored.constraints.regions[0], layers=("TOP",)),),
                    ),
                )
            )
        self.assertEqual(
            layer.exception.diagnostic.code, "BOARD_UNSUPPORTED_REGION_LAYER"
        )


if __name__ == "__main__":
    unittest.main()
