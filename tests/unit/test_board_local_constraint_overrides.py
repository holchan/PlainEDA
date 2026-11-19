"""Keep the characterized Net-local Physical override owner explicit."""

import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.board.capabilities import Feature
from plaineda.board.comparison import compare
from plaineda.board.source import blank, from_data, load, required_features, write_source
from plaineda.core.constraints import ConstraintRule, CSet
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units
from plaineda.native.allegro.board import connections
from plaineda.native.allegro.board.port import PROFILE
from plaineda.native.allegro.board.routing import plan
from plaineda.native.allegro.observation import Fields, NativeObject, Observation
from tests.support import temporary_directory


def override_board(value: D = D("0.2")) -> m.Board:
    return replace(
        from_data(blank(unit="mm", accuracy=4)),
        logical=m.BoardLogical(
            nets=(
                m.Net(
                    "NET_A",
                    classes=m.NetClassMemberships(physical="POWER_RAILS"),
                ),
            )
        ),
        constraints=m.BoardConstraints(
            csets=(
                CSet(
                    "CLASS_POWER",
                    "physical",
                    (ConstraintRule("width_min", D("0.2")),),
                ),
            ),
            net_classes=(
                m.NetClass("POWER_RAILS", m.NetClassDomain.PHYSICAL, "CLASS_POWER"),
            ),
            overrides=(
                m.ConstraintOverride(
                    m.Target(net="NET_A"),
                    m.ConstraintValues(minimum_width=value),
                    m.ConstraintFamily.PHYSICAL,
                ),
            ),
        ),
    )


def maximum_override_board(value: D = D("0.45")) -> m.Board:
    board = override_board()
    return replace(
        board,
        constraints=replace(
            board.constraints,
            overrides=(
                m.ConstraintOverride(
                    m.Target(net="NET_A"),
                    m.ConstraintValues(maximum_width=value),
                    m.ConstraintFamily.PHYSICAL,
                ),
            ),
        ),
    )


class BoardLocalConstraintOverrideTests(unittest.TestCase):
    def test_equal_local_value_remains_present_in_source_comparison_and_native_plan(self):
        value = override_board()
        features = required_features(value)
        self.assertIn(Feature.CONSTRAINT_OVERRIDES, features)
        self.assertNotIn(Feature.CONSTRAINTS, features)
        PROFILE.require(features)

        code = "\n".join(plan(value, include_setup=False))
        self.assertIn('(list "MIN_LINE_WIDTH" 0.2)', code)
        self.assertIn('(list "PHYSICAL_CONSTRAINT_SET" "CLASS_POWER")', code)
        self.assertNotEqual(
            compare(value, replace(value, constraints=replace(value.constraints, overrides=()))),
            (),
        )

    def test_native_read_preserves_equal_value_local_owner_with_units(self):
        observed = Observation(
            "net",
            ("LAYOUT", "BOARD"),
            (
                NativeObject(
                    "net",
                    Fields((("name", "NET_A"), ("objType", "net"))),
                    (("MIN_LINE_WIDTH", "0.2 MM"),),
                ),
            ),
            (),
            (),
        )
        self.assertEqual(
            connections.read_net_overrides(observed, Units("mm", 4)),
            (
                m.ConstraintOverride(
                    m.Target(net="NET_A"),
                    m.ConstraintValues(minimum_width=D("0.2")),
                    m.ConstraintFamily.PHYSICAL,
                ),
            ),
        )

    def test_maximum_width_override_roundtrips_source_and_writes_native_property(self):
        value = maximum_override_board()
        features = required_features(value)
        self.assertIn(Feature.CONSTRAINT_OVERRIDES, features)
        PROFILE.require(features)

        code = "\n".join(plan(value, include_setup=False))
        self.assertIn('(list "MAX_LINE_WIDTH" 0.45)', code)
        self.assertNotIn('(list "MIN_LINE_WIDTH"', code)
        self.assertNotEqual(
            compare(value, replace(value, constraints=replace(value.constraints, overrides=()))),
            (),
        )

        with temporary_directory() as temporary:
            source = write_source(value, temporary / "source" / "board.toml")
            loaded = load(source).value
        self.assertEqual(loaded.constraints.overrides, value.constraints.overrides)
        self.assertEqual(compare(value, loaded), ())

    def test_native_read_preserves_maximum_width_with_design_units(self):
        observed = Observation(
            "net",
            ("LAYOUT", "BOARD"),
            (
                NativeObject(
                    "net",
                    Fields((("name", "NET_A"), ("objType", "net"))),
                    (("MAX_LINE_WIDTH", "0.45 MM"),),
                ),
            ),
            (),
            (),
        )
        self.assertEqual(
            connections.read_net_overrides(observed, Units("mm", 4)),
            (
                m.ConstraintOverride(
                    m.Target(net="NET_A"),
                    m.ConstraintValues(maximum_width=D("0.45")),
                    m.ConstraintFamily.PHYSICAL,
                ),
            ),
        )

    def test_native_read_preserves_both_observed_width_properties(self):
        observed = Observation(
            "net",
            ("LAYOUT", "BOARD"),
            (
                NativeObject(
                    "net",
                    Fields((("name", "NET_A"), ("objType", "net"))),
                    (("MIN_LINE_WIDTH", "0.2 MM"), ("MAX_LINE_WIDTH", "0.45 MM")),
                ),
            ),
            (),
            (),
        )
        self.assertEqual(
            connections.read_net_overrides(observed, Units("mm", 4)),
            (
                m.ConstraintOverride(
                    m.Target(net="NET_A"),
                    m.ConstraintValues(minimum_width=D("0.2"), maximum_width=D("0.45")),
                    m.ConstraintFamily.PHYSICAL,
                ),
            ),
        )

    def test_native_read_does_not_leak_width_owners_between_nets(self):
        min_net = NativeObject(
            "net:NET_A",
            Fields((("name", "NET_A"), ("objType", "net"))),
            (("MIN_LINE_WIDTH", "0.2 MM"),),
        )
        max_net = NativeObject(
            "net:NET_B",
            Fields((("name", "NET_B"), ("objType", "net"))),
            (("MAX_LINE_WIDTH", "0.45 MM"),),
        )
        for objects in ((min_net, max_net), (max_net, min_net)):
            observed = Observation("net", ("LAYOUT", "BOARD"), objects, (), ())
            expected_by_locator = {
                min_net.locator: m.ConstraintOverride(
                    m.Target(net="NET_A"),
                    m.ConstraintValues(minimum_width=D("0.2")),
                    m.ConstraintFamily.PHYSICAL,
                ),
                max_net.locator: m.ConstraintOverride(
                    m.Target(net="NET_B"),
                    m.ConstraintValues(maximum_width=D("0.45")),
                    m.ConstraintFamily.PHYSICAL,
                ),
            }
            expected = tuple(
                sorted(expected_by_locator.values(), key=lambda item: item.target.net.casefold())
            )
            self.assertEqual(
                connections.read_net_overrides(observed, Units("mm", 4)),
                expected,
            )

    def test_unsupported_family_or_rule_fails_before_native_materialization(self):
        board = override_board()
        wrong_family = replace(
            board.constraints.overrides[0], family=m.ConstraintFamily.SPACING
        )
        rejected = replace(
            board,
            constraints=replace(board.constraints, overrides=(wrong_family,)),
        )
        with self.assertRaises(PlainEDAError) as caught:
            connections.net_overrides_plan(rejected)
        self.assertIn(
            "one or both positive width values",
            caught.exception.diagnostic.message,
        )

    def test_combined_width_properties_roundtrip_and_write_together(self):
        board = override_board()
        combined = replace(
            board.constraints.overrides[0],
            values=m.ConstraintValues(minimum_width=D("0.25"), maximum_width=D("0.45")),
        )
        authored = replace(
            board,
            constraints=replace(board.constraints, overrides=(combined,)),
        )

        code = "\n".join(plan(authored, include_setup=False))
        self.assertIn(
            '(list (list "MIN_LINE_WIDTH" 0.25) (list "MAX_LINE_WIDTH" 0.45))',
            code,
        )
        with temporary_directory() as root:
            loaded = load(write_source(authored, root / "board.toml")).value
        self.assertEqual(loaded.constraints.overrides, authored.constraints.overrides)
        self.assertNotEqual(
            compare(
                authored,
                replace(
                    authored,
                    constraints=replace(authored.constraints, overrides=()),
                ),
            ),
            (),
        )

    def test_maximum_width_must_exceed_inherited_minimum_and_remains_typed(self):
        too_small = maximum_override_board(D("0.2"))
        with self.assertRaises(PlainEDAError) as caught:
            plan(too_small, include_setup=False)
        self.assertIn(
            "greater than the inherited Physical width_min",
            caught.exception.diagnostic.message,
        )

        board = maximum_override_board()
        net = replace(
            board.logical.nets[0],
            properties=(m.Property("MAX_LINE_WIDTH", "0.45"),),
        )
        generic_property = replace(board, logical=replace(board.logical, nets=(net,)))
        with self.assertRaises(PlainEDAError) as caught:
            plan(generic_property, include_setup=False)
        self.assertIn("typed local constraint overrides", caught.exception.diagnostic.message)

    def test_combined_widths_remain_refused_with_region_precedence(self):
        board = override_board()
        combined = replace(
            board.constraints.overrides[0],
            values=m.ConstraintValues(minimum_width=D("0.25"), maximum_width=D("0.45")),
        )
        boundary = m.Path(
            (
                m.Line(m.Point(D("100"), D("100")), m.Point(D("200"), D("100"))),
                m.Line(m.Point(D("200"), D("100")), m.Point(D("200"), D("200"))),
                m.Line(m.Point(D("200"), D("200")), m.Point(D("100"), D("200"))),
                m.Line(m.Point(D("100"), D("200")), m.Point(D("100"), D("100"))),
            ),
            closed=True,
        )
        region = m.Region("REGION_A", boundary, ("CONSTRAINT REGION/OUTER_LAYERS",))
        with_region = replace(
            board,
            constraints=replace(
                board.constraints,
                overrides=(combined,),
                regions=(region,),
            ),
        )

        with self.assertRaises(PlainEDAError) as caught:
            plan(with_region, include_setup=False)

        self.assertIn("uncharacterized precedence", caught.exception.diagnostic.message)

    def test_two_distinct_net_overrides_roundtrip_equal_and_distinct_values(self):
        board = override_board()
        second_net = m.Net(
            "NET_B",
            classes=m.NetClassMemberships(physical="POWER_RAILS"),
        )
        second_override = m.ConstraintOverride(
            m.Target(net="NET_B"),
            m.ConstraintValues(minimum_width=D("0.35")),
            m.ConstraintFamily.PHYSICAL,
        )
        authored = replace(
            board,
            logical=replace(board.logical, nets=(*board.logical.nets, second_net)),
            constraints=replace(
                board.constraints,
                overrides=(*board.constraints.overrides, second_override),
            ),
        )

        code = "\n".join(plan(authored, include_setup=False))
        self.assertIn('(pedaBoardNet "NET_A")', code)
        self.assertIn('(pedaBoardNet "NET_B")', code)
        self.assertIn('(list "MIN_LINE_WIDTH" 0.2)', code)
        self.assertIn('(list "MIN_LINE_WIDTH" 0.35)', code)

        with temporary_directory() as temporary:
            loaded = load(write_source(authored, temporary / "board.toml")).value
        self.assertEqual(loaded.constraints.overrides, authored.constraints.overrides)
        self.assertEqual(compare(authored, loaded), ())
        without_first = replace(
            authored,
            constraints=replace(
                authored.constraints,
                overrides=authored.constraints.overrides[1:],
            ),
        )
        self.assertNotEqual(compare(authored, without_first), ())

    def test_duplicate_override_owner_and_unknown_net_refuse_before_writing(self):
        board = override_board()
        duplicate = replace(
            board,
            constraints=replace(
                board.constraints,
                overrides=(board.constraints.overrides[0], board.constraints.overrides[0]),
            ),
        )
        for operation in (lambda: plan(duplicate, include_setup=False),
                          lambda: connections.net_overrides_plan(duplicate)):
            with self.subTest(operation=operation):
                with self.assertRaises(PlainEDAError) as caught:
                    operation()
                self.assertIn(
                    "one characterized local override", caught.exception.diagnostic.message
                )

        with temporary_directory() as temporary:
            source = write_source(board, temporary / "board.toml")
            constraint_source = next(
                path
                for path in source.parent.rglob("*.toml")
                if "minimum_width = 0.2" in path.read_text(encoding="utf-8")
                and "NET_A" in path.read_text(encoding="utf-8")
            )
            text = constraint_source.read_text(encoding="utf-8")
            self.assertIn("[overrides", text)
            constraint_source.write_text(text.replace("NET_A", "NET_MISSING", 1), encoding="utf-8")
            with self.assertRaises(PlainEDAError) as caught:
                load(source)
        self.assertIn("Semantic target is not declared", caught.exception.diagnostic.message)

    def test_two_net_profile_refuses_uncharacterized_maximum_width_fields(self):
        board = override_board()
        second_net = m.Net(
            "NET_B",
            classes=m.NetClassMemberships(physical="POWER_RAILS"),
        )
        second_override = m.ConstraintOverride(
            m.Target(net="NET_B"),
            m.ConstraintValues(maximum_width=D("0.45")),
            m.ConstraintFamily.PHYSICAL,
        )
        two_net_maximum = replace(
            board,
            logical=replace(board.logical, nets=(*board.logical.nets, second_net)),
            constraints=replace(
                board.constraints,
                overrides=(*board.constraints.overrides, second_override),
            ),
        )
        for operation in (
            lambda: plan(two_net_maximum, include_setup=False),
            lambda: connections.net_overrides_plan(two_net_maximum),
        ):
            with self.subTest(operation=operation):
                with self.assertRaises(PlainEDAError) as caught:
                    operation()
                self.assertIn(
                    "Multiple local Net overrides are characterized only for minimum_width",
                    caught.exception.diagnostic.message,
                )

    def test_three_distinct_net_minimum_width_overrides_are_planned_and_source_roundtrip(self):
        board = override_board()
        names_and_values = (
            ("NET_A", D("0.2")),
            ("NET_B", D("0.35")),
            ("NET_C", D("0.4")),
        )
        additional_nets = tuple(
            m.Net(name, classes=m.NetClassMemberships(physical="POWER_RAILS"))
            for name in ("NET_B", "NET_C")
        )
        additional_overrides = tuple(
            m.ConstraintOverride(
                m.Target(net=name),
                m.ConstraintValues(minimum_width=value),
                m.ConstraintFamily.PHYSICAL,
            )
            for name, value in (("NET_B", D("0.35")), ("NET_C", D("0.4")))
        )
        third = replace(
            board,
            logical=replace(board.logical, nets=(*board.logical.nets, *additional_nets)),
            constraints=replace(
                board.constraints,
                overrides=(*board.constraints.overrides, *additional_overrides),
            ),
        )
        planned = "\n".join(plan(third, include_setup=False))
        self.assertEqual(planned.count("BOARD_NET_OVERRIDE_FAILED"), 3)
        self.assertIn('(pedaBoardNet "NET_A")', planned)
        self.assertIn('(pedaBoardNet "NET_B")', planned)
        self.assertIn('(pedaBoardNet "NET_C")', planned)
        self.assertEqual(
            "\n".join(connections.net_overrides_plan(third)).count("BOARD_NET_OVERRIDE_FAILED"),
            3,
        )
        with temporary_directory() as temporary:
            loaded = load(write_source(third, temporary / "source" / "board.toml")).value
        self.assertEqual(loaded.constraints.overrides, third.constraints.overrides)
        self.assertEqual(compare(third, loaded), ())

        observed_nets = tuple(
            NativeObject(
                f"net:{name}",
                Fields(( ("name", name), ("objType", "net") )),
                (("MIN_LINE_WIDTH", f"{value} MM"),),
            )
            for name, value in names_and_values
        )
        observed_overrides = connections.read_net_overrides(
            Observation("net", ("LAYOUT", "BOARD"), observed_nets, (), ()),
            Units("mm", 4),
        )
        self.assertEqual(len(observed_overrides), 3)
        self.assertEqual(
            {item.target.net: item.values.minimum_width for item in observed_overrides},
            {name: value for name, value in names_and_values},
        )

        changed = replace(
            third,
            constraints=replace(
                third.constraints,
                overrides=(
                    third.constraints.overrides[0],
                    third.constraints.overrides[1],
                    replace(
                        third.constraints.overrides[2],
                        values=m.ConstraintValues(minimum_width=D("0.41")),
                    ),
                ),
            ),
        )
        self.assertNotEqual(compare(third, changed), ())

    def test_multiple_net_overrides_still_refuse_maximum_width(self):
        board = override_board()
        second_net = m.Net(
            "NET_B",
            classes=m.NetClassMemberships(physical="POWER_RAILS"),
        )
        second_override = m.ConstraintOverride(
            m.Target(net="NET_B"),
            m.ConstraintValues(maximum_width=D("0.45")),
            m.ConstraintFamily.PHYSICAL,
        )
        multiple_maximum = replace(
            board,
            logical=replace(board.logical, nets=(*board.logical.nets, second_net)),
            constraints=replace(
                board.constraints,
                overrides=(*board.constraints.overrides, second_override),
            ),
        )
        for operation in (
            lambda: plan(multiple_maximum, include_setup=False),
            lambda: connections.net_overrides_plan(multiple_maximum),
        ):
            with self.subTest(operation=operation):
                with self.assertRaises(PlainEDAError) as caught:
                    operation()
                self.assertIn(
                    "Multiple local Net overrides are characterized only for minimum_width",
                    caught.exception.diagnostic.message,
                )

    def test_two_net_overrides_require_one_shared_netclass_and_cset(self):
        board = override_board()
        second_net = m.Net(
            "NET_B",
            classes=m.NetClassMemberships(physical="OTHER_RAILS"),
        )
        second_override = m.ConstraintOverride(
            m.Target(net="NET_B"),
            m.ConstraintValues(minimum_width=D("0.35")),
            m.ConstraintFamily.PHYSICAL,
        )
        with_other_class = replace(
            board,
            logical=replace(board.logical, nets=(*board.logical.nets, second_net)),
            constraints=replace(
                board.constraints,
                csets=(
                    *board.constraints.csets,
                    CSet("CLASS_OTHER", "physical", (ConstraintRule("width_min", D("0.2")),)),
                ),
                net_classes=(
                    *board.constraints.net_classes,
                    m.NetClass("OTHER_RAILS", m.NetClassDomain.PHYSICAL, "CLASS_OTHER"),
                ),
                overrides=(*board.constraints.overrides, second_override),
            ),
        )
        with self.assertRaises(PlainEDAError) as caught:
            plan(with_other_class, include_setup=False)
        self.assertIn("must share one Physical NetClass", caught.exception.diagnostic.message)

    def test_case_ambiguous_net_names_refuse_local_overrides(self):
        board = override_board()
        duplicate_name = m.Net(
            "net_a",
            classes=m.NetClassMemberships(physical="POWER_RAILS"),
        )
        ambiguous = replace(
            board,
            logical=replace(board.logical, nets=(*board.logical.nets, duplicate_name)),
        )
        with self.assertRaises(PlainEDAError) as caught:
            plan(ambiguous, include_setup=False)
        self.assertIn("ambiguous native names", caught.exception.diagnostic.message)


if __name__ == "__main__":
    unittest.main()
