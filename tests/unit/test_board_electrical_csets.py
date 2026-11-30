"""Bounded Board Electrical CSet definitions preserve native name and lock intent."""

import unittest
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

from plaineda.board import model, source
from plaineda.board.source import blank, from_data
from plaineda.core.constraints import ConstraintRule, CSet
from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.allegro.board import constraints
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation


class BoardElectricalCSetTests(unittest.TestCase):
    def board(self, cset: CSet) -> model.Board:
        return replace(
            from_data(blank(unit="mm", accuracy=4)),
            constraints=model.BoardConstraints(csets=(cset,)),
        )

    def test_empty_electrical_definition_and_lock_roundtrip_in_source_and_plan(self):
        authored = self.board(CSet("TIMING", "electrical", locked=True))

        reopened = source.from_data(source.data(authored))

        self.assertEqual(reopened.constraints.csets, authored.constraints.csets)
        plan = constraints.plan(authored)
        self.assertIn(
            '(setq pedaConstraint (axlCNSEcsetCreate "TIMING"))',
            plan,
        )
        self.assertIn(
            '(unless (axlCNSCsetLock \'electrical "TIMING" t) (error "CONSTRAINT_LOCK_FAILED"))',
            plan,
        )
        self.assertEqual(
            constraints.signature(authored),
            (("Electrical", "TIMING", True, ()),),
        )

    def test_electrical_values_remain_fail_closed_without_a_rule_catalog(self):
        invalid = CSet(
            "TIMING",
            "electrical",
            (ConstraintRule("unclassified_value", Decimal("1")),),
            locked=True,
        )

        with self.assertRaises(PlainEDAError) as caught:
            constraints.cset_state(SimpleNamespace(constraints=SimpleNamespace(csets=(invalid,))))

        self.assertEqual(
            caught.exception.diagnostic.code,
            "BOARD_ELECTRICAL_CSET_VALUES_UNSUPPORTED",
        )

    def test_native_reader_preserves_empty_electrical_definition_and_lock(self):
        root = NativeObject(
            "design",
            Fields((("ecsets", (Foreign("ecset"),)),)),
            None,
        )
        electrical = NativeObject("ecset", Fields((("name", "TIMING"),)), None)
        observed = Observation(
            "design",
            ("LAYOUT", "BOARD"),
            (root, electrical),
            (),
            (),
            (("electrical_constraints", ((Foreign("ecset"), "TIMING", True, ()),)),),
        )
        authored = from_data(blank(unit="mm", accuracy=4))

        decoded = constraints.read_state(observed, authored.units, authored)

        self.assertEqual(
            decoded.csets,
            (CSet("TIMING", "electrical", locked=True),),
        )

    def test_native_reader_refuses_unmodeled_electrical_values(self):
        root = NativeObject(
            "design",
            Fields((("ecsets", (Foreign("ecset"),)),)),
            None,
        )
        electrical = NativeObject("ecset", Fields((("name", "TIMING"),)), None)
        observed = Observation(
            "design",
            ("LAYOUT", "BOARD"),
            (root, electrical),
            (),
            (),
            (
                (
                    "electrical_constraints",
                    ((Foreign("ecset"), "TIMING", True, (("Unknown_Rule", 1),)),),
                ),
            ),
        )
        authored = from_data(blank(unit="mm", accuracy=4))

        with self.assertRaises(PlainEDAError) as caught:
            constraints.read_state(observed, authored.units, authored)

        self.assertEqual(
            caught.exception.diagnostic.code,
            "BOARD_NATIVE_ELECTRICAL_CSET_UNCLASSIFIED",
        )


if __name__ == "__main__":
    unittest.main()


def test_count_zero_and_empty_via_list_boundaries():
    from plaineda.core.document import loads
    from plaineda.footprint.constraints import Constraints

    def read_rule(family, rule, value):
        return Constraints.read(
            loads(
                'schema = "plaineda/constraints/1"\n'
                f'[[csets]]\nname = "LIMIT"\nfamily = "{family}"\nlocked = true\n'
                f"[csets.rules]\n{rule} = {value}\n"
            )
        )

    def board(state):
        return replace(
            from_data(blank(unit="mm", accuracy=4)),
            constraints=model.BoardConstraints(csets=state.csets),
        )

    for count in (0, 2):
        state = read_rule("electrical", "Maximum_Via_Count", str(count))
        assert state.csets[0].rules[0].value == count
        assert f"'Maximum_Via_Count {count})" in "\n".join(constraints.plan(board(state)))
    for invalid in ("-1", "2.0", "true"):
        with unittest.TestCase().assertRaises(PlainEDAError) as caught:
            read_rule("electrical", "Maximum_Via_Count", invalid)
        assert caught.exception.diagnostic.code == "INVALID_RULE_TYPE"
    zero = read_rule("physical", "width_max", "0")
    assert zero.csets[0].rules[0].value == 0
    with unittest.TestCase().assertRaises(PlainEDAError) as caught:
        constraints.plan(board(zero))
    assert caught.exception.diagnostic.code == "BOARD_CSET_ZERO_SEMANTICS_UNVERIFIED"
    empty = read_rule("physical", "vias", "[]")
    assert empty.csets[0].rules[0].value == ()
    with unittest.TestCase().assertRaises(PlainEDAError) as caught:
        constraints.plan(board(empty))
    assert caught.exception.diagnostic.code == "BOARD_CSET_RULE_UNVERIFIED"
    code = "\n".join(constraints.plan(board(empty), allow_physical_via_lists=True))
    assert '(axlCnsDeleteVia "LIMIT" pedaViaName)' in code
    assert "CONSTRAINT_VIA_CLEAR_FAILED" in code
