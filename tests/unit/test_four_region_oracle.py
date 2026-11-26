"""Four independent Region owners retain distinct geometry and Physical values."""

import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import source
from plaineda.board.comparison import compare
from plaineda.core.constraints import ConstraintRule
from tests.fixtures.board_regions import four_region_class_board
from tests.support import temporary_directory


class FourRegionOracleTests(unittest.TestCase):
    def test_fixture_roundtrips_with_four_distinct_widths_and_source_fixed_points(self):
        expected = four_region_class_board()
        self.assertEqual(
            tuple(c.rules[0].value for c in expected.constraints.csets),
            tuple(map(D, ("0.21", "0.29", "0.37", "0.43"))),
        )
        with temporary_directory() as root:
            first = source.write_source(expected, root / "first/board.toml")
            loaded = source.load(first).value
            second = source.write_source(loaded, root / "second/board.toml")
            self.assertEqual(compare(expected, loaded), ())
            self.assertEqual(
                {p.relative_to(first.parent): p.read_bytes() for p in first.parent.rglob("*.toml")},
                {
                    p.relative_to(second.parent): p.read_bytes()
                    for p in second.parent.rglob("*.toml")
                },
            )

    def test_comparison_rejects_missing_region_changed_owner_and_changed_width(self):
        expected = four_region_class_board()
        constraints = expected.constraints
        first, second, *rest = constraints.regions
        cases = (
            replace(expected, constraints=replace(constraints, regions=(first, second, rest[0]))),
            replace(
                expected,
                constraints=replace(
                    constraints,
                    regions=(replace(first, class_rules=second.class_rules), second, *rest),
                ),
            ),
            replace(
                expected,
                constraints=replace(
                    constraints,
                    csets=(
                        replace(
                            constraints.csets[0], rules=(ConstraintRule("width_min", D("0.22")),)
                        ),
                        *constraints.csets[1:],
                    ),
                ),
            ),
            replace(
                expected,
                constraints=replace(
                    constraints, regions=(replace(first, shapes=second.shapes), second, *rest)
                ),
            ),
        )
        for changed in cases:
            with self.subTest(changed=changed.constraints):
                self.assertTrue(compare(expected, changed))
