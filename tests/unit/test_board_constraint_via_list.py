"""Physical Via List keeps one global ordered owner in the Board source."""

import unittest
from dataclasses import replace

from plaineda.board import source
from plaineda.board.capabilities import Feature, Status
from plaineda.board.comparison import compare
from plaineda.core.constraints import ConstraintRule, CSet
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units
from plaineda.native.allegro import constraints as native_constraints
from plaineda.native.allegro.board import constraints
from plaineda.native.allegro.board.port import PROFILE
from plaineda.native.allegro.observation import Fields, NativeObject, Observation
from tests.fixtures.board_vias import via_board


def _board(names: tuple[str, ...]):
    board = via_board()
    state = replace(
        board.constraints,
        csets=(CSet("VIA_OWNER", "physical", (ConstraintRule("vias", names),)),),
    )
    return replace(board, constraints=state)


class BoardConstraintViaListTests(unittest.TestCase):
    def test_public_profile_keeps_characterized_via_list_experimental(self):
        self.assertEqual(PROFILE.gate(Feature.CONSTRAINT_VIA_LIST).status, Status.EXPERIMENTAL)

    def test_native_reader_preserves_order_missing_names_and_empty_lists(self):
        expected_values = {
            "VIA_ORDER": ("BOARD_GENERIC", "PLAINEDA_MISSING_BOARD_VIA", "BOARD_THROUGH"),
            "VIA_REPEAT": ("BOARD_THROUGH", "BOARD_GENERIC"),
            "VIA_MISSING": ("PLAINEDA_MISSING_BOARD_VIA",),
            "VIA_EMPTY": (),
        }
        physical = tuple(
            (
                name,
                None,
                (
                    (
                        "TOP",
                        tuple(
                            {
                                **native_constraints.default_values(
                                    "Physical", "TOP", Units("mm", 4)
                                ),
                                "vias": "VIA:" + ":".join(names) + ":" if names else "",
                            }.items()
                        ),
                    ),
                ),
            )
            for name, names in expected_values.items()
        )
        generic = (
            ("physical", physical),
            ("spacing", ()),
            ("sameNet", ()),
        )
        mode_groups: dict[str, list[tuple[str, str]]] = {}
        for (family, name), value in native_constraints.generic_modes().items():
            assert isinstance(value, str)
            mode_groups.setdefault(family, []).append((name, value))
        root = NativeObject("design", Fields((("objType", "design"),)), None)
        observed = Observation(
            "design",
            ("LAYOUT", "BOARD"),
            (root,),
            (),
            (),
            (
                ("generic_constraints", generic),
                (
                    "generic_constraint_modes",
                    tuple((family, tuple(rows)) for family, rows in mode_groups.items()),
                ),
            ),
        )
        board = via_board()
        decoded = constraints.read_state(observed, board.units, board)
        expected = replace(
            board,
            constraints=replace(
                board.constraints,
                csets=tuple(
                    CSet(name, "physical", (ConstraintRule("vias", names),))
                    for name, names in expected_values.items()
                ),
            ),
        )
        actual = replace(
            board,
            constraints=replace(
                board.constraints,
                csets=decoded.csets,
                modes=decoded.modes,
            ),
        )

        self.assertEqual(
            {cset.name: cset.rules[0].value for cset in decoded.csets}, expected_values
        )
        self.assertEqual(compare(expected, actual), ())

    def test_order_and_missing_name_are_preserved_by_the_opt_in_writer(self):
        names = ("BOARD_GENERIC", "PLAINEDA_MISSING_BOARD_VIA", "BOARD_THROUGH")
        board = _board(names)
        parsed = source.from_data(source.data(board))
        self.assertIn(Feature.CONSTRAINT_VIA_LIST, source.required_features(parsed))
        self.assertEqual(parsed.constraints.csets[0].rules[0].value, names)
        self.assertNotIn("PLAINEDA_MISSING_BOARD_VIA", {recipe.name for recipe in parsed.padstacks})
        self.assertNotEqual(compare(parsed, _board(tuple(reversed(names)))), ())
        plan = "\n".join(constraints.plan(parsed, allow_physical_via_lists=True))
        self.assertIn(
            """axlCNSSetPhysical "VIA_OWNER" "TOP" 'vias """
            '"VIA:BOARD_GENERIC:PLAINEDA_MISSING_BOARD_VIA:BOARD_THROUGH:"',
            plan,
        )
        self.assertNotIn('"BOTTOM" \'vias', plan)
        self.assertNotIn("axlDBCreatePadStack", plan)

    def test_lossy_duplicate_is_preserved_in_source_and_refused_by_writer(self):
        duplicate_names = ("BOARD_GENERIC", "BOARD_THROUGH", "BOARD_GENERIC")
        board = _board(duplicate_names)
        parsed = source.from_data(source.data(board))
        self.assertEqual(parsed.constraints.csets[0].rules[0].value, duplicate_names)
        with self.assertRaisesRegex(PlainEDAError, "removes repeated identical"):
            constraints.plan(parsed, allow_physical_via_lists=True)

    def test_native_separator_in_a_name_is_refused(self):
        with self.assertRaisesRegex(PlainEDAError, "native ':' separator"):
            constraints.plan(_board(("VIA:BOARD_GENERIC",)), allow_physical_via_lists=True)

    def test_empty_default_deletes_the_complete_getter_list_and_checks_empty_readback(self):
        self.assertEqual(constraints._vias("VIA:", "vias"), ())
        plan = "\n".join(constraints.plan(_board(()), allow_physical_via_lists=True))
        self.assertIn('(foreach pedaViaName (axlCnsGetViaList "VIA_OWNER")', plan)
        self.assertIn('(axlCnsDeleteVia "VIA_OWNER" pedaViaName)', plan)
        self.assertNotIn('(equal (car pedaViaMembers) "VIA")', plan)
        self.assertNotIn("(setq pedaViaMembers (cdr pedaViaMembers))", plan)
        self.assertIn("""(equal (axlCNSGetPhysical "VIA_OWNER" "TOP" 'vias) "")""", plan)
