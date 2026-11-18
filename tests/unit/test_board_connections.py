"""Terminal membership has explicit native owners and does not follow touching geometry."""

import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch

from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.ports import BoardBuildPlan
from plaineda.board.source import (
    blank,
    data as board_data,
    from_data,
    load,
    required_features,
    write_source,
)
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Line, Point
from plaineda.native.allegro.board import connections
from plaineda.native.allegro.board.audit import records
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.board.routing import plan
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.board_component import component_board
from tests.fixtures.board_connections import connected_component_board, routed_component_board
from tests.support import temporary_directory


def graph():
    def obj(key, kind, **fields):
        return NativeObject(key, Fields(tuple(sorted({"objType": kind, **fields}.items()))), None)

    return Observation(
        "root",
        ("LAYOUT", "BOARD"),
        (
            obj("root", "design", components=(Foreign("c"),), nets=(Foreign("a"), Foreign("b"))),
            obj(
                "c", "component", name="R1", symbol=Foreign("s"), pins=(Foreign("p"), Foreign("q"))
            ),
            obj(
                "s",
                "symbol",
                component=Foreign("c"),
                refdes="R1",
                pins=(Foreign("p"), Foreign("q")),
            ),
            obj("p", "pin", number="1", parent=Foreign("s"), net=Foreign("a")),
            obj("q", "pin", number="2", parent=Foreign("s"), net=Foreign("b")),
            obj("a", "net", name="NET_A"),
            obj("b", "net", name="NET_B"),
        ),
        (("paramDesign", Fields((("accuracy", 4), ("units", "millimeters")))),),
        (),
        (),
    )


def pinpair_graph():
    def obj(key, kind, **fields):
        return NativeObject(key, Fields(tuple(sorted({"objType": kind, **fields}.items()))), None)

    return Observation(
        "root",
        ("LAYOUT", "BOARD"),
        (
            obj(
                "root",
                "design",
                components=(Foreign("c"),),
                groups=(Foreign("mg"),),
                nets=(Foreign("a"), Foreign("b")),
            ),
            obj(
                "c",
                "component",
                name="R1",
                symbol=Foreign("s"),
                pins=(Foreign("p"), Foreign("q")),
            ),
            obj(
                "s",
                "symbol",
                component=Foreign("c"),
                refdes="R1",
                pins=(Foreign("p"), Foreign("q")),
            ),
            obj("p", "pin", number="1", parent=Foreign("s"), net=Foreign("a")),
            obj("q", "pin", number="2", parent=Foreign("s"), net=Foreign("a")),
            obj("a", "net", name="NET_A", xnet=Foreign("a"), pinpair=(Foreign("pp"),)),
            obj("b", "net", name="NET_B", xnet=Foreign("b")),
            obj(
                "pp",
                "group",
                type="PIN_PAIR",
                name="R1.1:R1.2",
                readOnly=True,
                ecsetDerived=None,
                parent=Foreign("a"),
                parentGroups=(Foreign("mg"),),
                groupMembers=(Foreign("q"), Foreign("p")),
                rpd=None,
            ),
            obj(
                "mg",
                "group",
                type="MATCH_GROUP",
                name="MG_PIN",
                readOnly=True,
                parentGroups=(),
                groupMembers=(Foreign("b"), Foreign("pp")),
                rpd=None,
            ),
        ),
        (("paramDesign", Fields((("accuracy", 4), ("units", "millimeters")))),),
        (),
    )


def edited(value, key, **fields):
    return replace(
        value,
        objects=tuple(
            replace(
                item,
                attributes=Fields(
                    tuple(sorted({**dict(item.attributes.entries), **fields}.items()))
                ),
            )
            if item.locator == key
            else item
            for item in value.objects
        ),
    )


class BoardConnectionTests(unittest.TestCase):
    def test_pin_anchor_requires_the_exact_origin_and_explicit_same_net_membership(self):
        with temporary_directory() as root:
            board = connected_component_board(root)
            route = m.Route(
                "NET_A",
                "TOP",
                D(".2"),
                (m.RouteSegment(Line(Point(D("19.5"), D(20)), Point(D(15), D(20)))),),
            )
            authored = replace(board, routing=m.BoardRouting(routes=(route,)))
            self.assertIn('"ETCH/TOP" "NET_A"', "\n".join(plan(authored)))
            for changed in (
                replace(route, net="NET_B"),
                replace(route, layer="BOTTOM"),
                replace(
                    route,
                    segments=(m.RouteSegment(Line(Point(D("19.6"), D(20)), Point(D(15), D(20)))),),
                ),
            ):
                with self.subTest(changed=changed), self.assertRaises(PlainEDAError):
                    plan(replace(board, routing=m.BoardRouting(routes=(changed,))))

    def test_colliding_recipe_names_refuse_before_any_native_mutation(self):
        with temporary_directory() as root:
            board = routed_component_board(root)
            collision = replace(
                board,
                padstacks=(replace(board.padstacks[0], name="R0402_PAD"),),
                routing=replace(
                    board.routing, vias=(replace(board.routing.vias[0], padstack="R0402_PAD"),)
                ),
            )
            port = AllegroBoardPort(Runtime(Path("cadence"), "Allegro_Test"))
            with patch.object(Runtime, "run") as run, self.assertRaises(PlainEDAError) as caught:
                port.materialize(
                    BoardBuildPlan(collision, "digest", required_features(collision)),
                    root / "native",
                )
            run.assert_not_called()
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_NATIVE_COMPONENT")

    def test_plan_assigns_each_declared_terminal_after_native_component_creation(self):
        with temporary_directory() as root:
            code = "\n".join(plan(connected_component_board(root)))
            self.assertIn('axlDBAssignNet (pedaBoardPin "R1" "1") "NET_A"', code)
            self.assertIn('axlDBAssignNet (pedaBoardPin "R1" "2") "NET_B"', code)
            self.assertLess(code.index("axlDBCreateComponent"), code.index('pedaBoardPin "R1" "1"'))
            self.assertNotIn("Attachment", code)

    def test_net_electrical_cset_is_read_as_a_typed_assignment(self):
        baseline = graph()
        objects = tuple(
            replace(
                item,
                properties=(("ELECTRICAL_CONSTRAINT_SET", "PAIR_TIMING"),),
            )
            if item.locator == "a"
            else item
            for item in baseline.objects
        )
        observed = replace(baseline, objects=objects)

        nets = connections.read(observed)
        self.assertEqual(nets[0].name, "NET_A")
        self.assertEqual(nets[0].csets, m.NetCSetAssignments(electrical="PAIR_TIMING"))
        self.assertEqual(nets[0].properties, ())

    def test_duplicate_net_electrical_cset_properties_are_rejected(self):
        baseline = graph()
        objects = tuple(
            replace(
                item,
                properties=(
                    ("ELECTRICAL_CONSTRAINT_SET", "PAIR_TIMING"),
                    ("ELECTRICAL_CONSTRAINT_SET", "OTHER_TIMING"),
                ),
            )
            if item.locator == "a"
            else item
            for item in baseline.objects
        )
        with self.assertRaises(PlainEDAError) as caught:
            connections.read(replace(baseline, objects=objects))
        self.assertEqual(
            caught.exception.diagnostic.code,
            "BOARD_NATIVE_CONSTRAINT_ASSIGNMENT_UNCLASSIFIED",
        )

    def test_read_uses_actual_pin_relations_and_preserves_empty_net_declarations(self):
        value = graph()
        self.assertEqual(
            connections.read(value), (m.Net("NET_A", ("R1.1",)), m.Net("NET_B", ("R1.2",)))
        )
        self.assertEqual(
            connections.read(edited(value, "q", net=None)),
            (m.Net("NET_A", ("R1.1",)), m.Net("NET_B")),
        )
        reassigned = edited(value, "p", net=Foreign("b"))
        self.assertEqual(
            connections.read(reassigned), (m.Net("NET_A"), m.Net("NET_B", ("R1.1", "R1.2")))
        )

    def test_pin_pairs_are_unordered_and_match_group_members_are_typed(self):
        pair = m.PinPair(("R1.2", "R1.1"))
        self.assertEqual(pair.pins, ("R1.1", "R1.2"))
        self.assertEqual(pair.name, "R1.1:R1.2")
        observed = pinpair_graph()
        pairs = connections.read_pin_pairs(observed)
        self.assertEqual(pairs, (m.PinPair(("R1.1", "R1.2")),))
        self.assertEqual(
            connections.read_match_groups(observed, pairs),
            (m.MatchGroup("MG_PIN", ("R1.1:R1.2",), ("NET_B",)),),
        )
        inherited = edited(observed, "pp", rpd=((Foreign("mg"), None),))
        self.assertEqual(connections.read_pin_pairs(inherited), pairs)
        rpd = edited(observed, "pp", rpd=((Foreign("mg"), "MG_PIN:G:::10 ns:5 %"),))
        with self.assertRaises(PlainEDAError) as caught:
            connections.read_pin_pairs(rpd)
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_PIN_PAIR_UNCLASSIFIED")

    def test_match_group_members_are_unordered_through_source_roundtrip(self):
        with temporary_directory() as root:
            base = component_board(root, 2)
            first_pair = m.PinPair(("R1.1", "R1.2"))
            second_pair = m.PinPair(("R2.1", "R2.2"))
            members = ("R1.1", "R1.2", "R2.1", "R2.2")
            first_order = m.MatchGroup(
                "MG_PIN",
                (second_pair.name, first_pair.name),
                ("NET_B", "NET_A"),
            )
            reverse_order = m.MatchGroup(
                "MG_PIN",
                (first_pair.name, second_pair.name),
                ("NET_A", "NET_B"),
            )
            self.assertEqual(first_order, reverse_order)

            authored = replace(
                base,
                logical=m.BoardLogical(
                    nets=(m.Net("NET_A", members), m.Net("NET_B")),
                    pin_pairs=(first_pair, second_pair),
                    match_groups=(first_order,),
                ),
            )
            reordered = replace(
                base,
                logical=m.BoardLogical(
                    nets=(m.Net("NET_A", members), m.Net("NET_B")),
                    pin_pairs=(first_pair, second_pair),
                    match_groups=(reverse_order,),
                ),
            )
            self.assertEqual(compare(authored, reordered), ())

            reopened = from_data(board_data(authored), footprints=authored.footprints)
            self.assertEqual(reopened.logical.match_groups, (first_order,))
            self.assertEqual(compare(authored, reopened), ())

            duplicates = m.MatchGroup(
                "MG_PIN",
                (first_pair.name, first_pair.name),
                ("NET_A", "NET_A"),
            )
            self.assertEqual(duplicates.pin_pairs, (first_pair.name, first_pair.name))
            self.assertEqual(duplicates.nets, ("NET_A", "NET_A"))
            with self.assertRaises(PlainEDAError) as caught:
                replace(
                    authored,
                    logical=replace(authored.logical, match_groups=(duplicates,)),
                )
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_DUPLICATE_KEY")

    def test_pin_pair_and_match_group_plan_refuses_unowned_or_unmapped_state(self):
        with temporary_directory() as root:
            board = routed_component_board(root)
            logical = replace(
                board.logical,
                nets=(m.Net("NET_A", ("R1.1", "R1.2")), m.Net("NET_B")),
                pin_pairs=(m.PinPair(("R1.2", "R1.1")),),
                match_groups=(m.MatchGroup("MG_PIN", ("R1.1:R1.2",)),),
            )
            code = "\n".join(plan(replace(board, logical=logical)))
            self.assertIn('(axlPinPair "R1.1" "R1.2")', code)
            self.assertIn('(axlMatchGroupCreate "MG_PIN")', code)
            self.assertIn("axlMatchGroupAdd pedaMatchGroup0 pedaPinPair0", code)
            self.assertLess(code.index("axlDBAssignNet"), code.index("axlPinPair"))
            self.assertLess(code.index("axlPinPair"), code.index("axlMatchGroupCreate"))

            unowned = replace(logical, match_groups=())
            with self.assertRaises(PlainEDAError) as caught:
                connections.pin_pairs_plan(replace(board, logical=unowned))
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_UNOWNED_PIN_PAIR_UNSUPPORTED")

            unsupported = replace(
                logical,
                match_groups=(m.MatchGroup("MG_PIN", ("R1.1:R1.2",), target_delay=D(10)),),
            )
            with self.assertRaises(PlainEDAError) as caught:
                connections.match_groups_plan(replace(board, logical=unsupported))
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_MATCH_GROUP_RPD_UNSUPPORTED")

    def test_wrong_owners_duplicate_terminals_and_missing_net_indexes_refuse(self):
        value = graph()
        duplicate = edited(value, "c", pins=(Foreign("p"), Foreign("p")))
        duplicate = edited(duplicate, "s", pins=(Foreign("p"), Foreign("p")))
        for candidate in (
            edited(value, "q", parent=Foreign("c")),
            edited(value, "s", component=Foreign("p")),
            edited(value, "c", objType="shape"),
            duplicate,
            edited(value, "s", pins=(Foreign("p"),)),
            edited(value, "p", net=Foreign("c")),
            edited(value, "p", number=True),
            edited(value, "a", name=True),
            edited(value, "root", nets=(Foreign("a"),)),
        ):
            with self.subTest(candidate=candidate), self.assertRaises(PlainEDAError):
                connections.read(candidate)

    def test_diff_pair_members_preserve_polarity_and_refuse_unknown_owners(self):
        pair = NativeObject(
            "pair",
            Fields(
                (
                    ("groupMembers", (Foreign("a"), Foreign("b"))),
                    ("name", "DP_AB"),
                    ("objType", "group"),
                    ("type", "DIFF_PAIR"),
                    ("userDefined", True),
                )
            ),
            None,
        )
        value = Observation(
            "root",
            ("LAYOUT", "BOARD"),
            (
                NativeObject(
                    "root",
                    Fields((
                        ("groups", (Foreign("pair"),)),
                        ("nets", (Foreign("a"), Foreign("b"))),
                        ("objType", "design"),
                    )),
                    None,
                ),
                pair,
                NativeObject("a", Fields((("name", "NET_A"), ("objType", "net"))), None),
                NativeObject("b", Fields((("name", "NET_B"), ("objType", "net"))), None),
            ),
            (),
            (),
            (),
        )
        self.assertEqual(
            connections.read_diff_pairs(value), (m.DiffPair("DP_AB", "NET_A", "NET_B"),)
        )
        reversed_pair = replace(
            pair,
            attributes=Fields(
                (
                    ("groupMembers", (Foreign("b"), Foreign("a"))),
                    ("name", "DP_AB"),
                    ("objType", "group"),
                    ("type", "DIFF_PAIR"),
                    ("userDefined", True),
                )
            ),
        )
        reversed_observation = replace(
            value,
            objects=tuple(
                reversed_pair if item.locator == "pair" else item for item in value.objects
            ),
        )
        self.assertEqual(
            connections.read_diff_pairs(reversed_observation),
            (m.DiffPair("DP_AB", "NET_B", "NET_A"),),
        )
        self.assertNotEqual(records(value), records(reversed_observation))
        self.assertEqual(connections.read_diff_pairs(edited(value, "root", groups=())), ())
        property_owner = replace(
            value,
            objects=tuple(
                replace(item, properties=(("unmodeled", "value"),))
                if item.locator == "pair"
                else item
                for item in value.objects
            ),
        )
        for candidate in (
            edited(value, "pair", userDefined=False),
            edited(value, "pair", groupMembers=(Foreign("a"),)),
            property_owner,
        ):
            with self.subTest(candidate=candidate), self.assertRaises(PlainEDAError):
                connections.read_diff_pairs(candidate)

    def test_diff_pair_plan_keeps_native_polarity_and_refuses_authored_gap_preflight(self):
        with temporary_directory() as root:
            board = routed_component_board(root)
            authored = replace(
                board,
                logical=replace(
                    board.logical,
                    diff_pairs=(m.DiffPair("DP_AB", "NET_A", "NET_B"),),
                ),
            )
            program = "\n".join(plan(authored))
            self.assertIn('(axlDiffPair "DP_AB" "NET_A" "NET_B")', program)
            self.assertLess(program.index('(axlDBCreateNet "NET_B")'), program.index("axlDiffPair"))

            authored_gap = replace(
                authored,
                logical=replace(
                    authored.logical,
                    diff_pairs=(m.DiffPair("DP_AB", "NET_A", "NET_B", D("0.2")),),
                ),
            )
            port = AllegroBoardPort(Runtime(Path("cadence"), "Allegro_Test"))
            with patch.object(Runtime, "run") as run, self.assertRaises(PlainEDAError) as caught:
                port.materialize(
                    BoardBuildPlan(authored_gap, "digest", required_features(authored_gap)),
                    root / "unused",
                )
            run.assert_not_called()
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_DIFF_PAIR_GAP_UNSUPPORTED")

    def test_case_insensitive_diff_pair_name_collision_fails_before_native_runtime(self):
        with temporary_directory() as root:
            board = routed_component_board(root)
            authored = replace(
                board,
                logical=replace(
                    board.logical,
                    diff_pairs=(
                        m.DiffPair("DP_SIGNAL", "NET_A", "NET_B"),
                        m.DiffPair("dp_signal", "NET_B", "NET_A"),
                    ),
                ),
            )
            port = AllegroBoardPort(Runtime(Path("cadence"), "Allegro_Test"))
            with patch.object(Runtime, "run") as run, self.assertRaises(PlainEDAError) as caught:
                port.materialize(
                    BoardBuildPlan(authored, "digest", required_features(authored)),
                    root / "unused",
                )
            run.assert_not_called()
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_NATIVE_GROUP_NAME_CONFLICT")

    def test_case_insensitive_net_group_and_bus_collisions_fail_before_native_runtime(self):
        with temporary_directory() as root:
            board = routed_component_board(root)
            candidates = (
                (
                    "net-groups",
                    replace(
                        board,
                        logical=replace(
                            board.logical,
                            net_groups=(
                                m.NetGroup("NG_SIGNAL", ("NET_A",)),
                                m.NetGroup("ng_signal", ("NET_B",)),
                            ),
                        ),
                    ),
                ),
                (
                    "buses",
                    replace(
                        board,
                        logical=replace(
                            board.logical,
                            buses=(
                                m.Bus("BUS_SIGNAL", ("NET_A",)),
                                m.Bus("bus_signal", ("NET_B",)),
                            ),
                        ),
                    ),
                ),
            )
            port = AllegroBoardPort(Runtime(Path("cadence"), "Allegro_Test"))
            for label, candidate in candidates:
                with (
                    self.subTest(label=label),
                    patch.object(Runtime, "run") as run,
                    self.assertRaises(PlainEDAError) as caught,
                ):
                    port.materialize(
                        BoardBuildPlan(candidate, "digest", required_features(candidate)),
                        root / label,
                    )
                run.assert_not_called()
                self.assertEqual(
                    caught.exception.diagnostic.code, "BOARD_NATIVE_GROUP_NAME_CONFLICT"
                )

    def test_net_group_membership_is_unordered_and_exactly_named(self):
        group = NativeObject(
            "net-group",
            Fields(
                tuple(
                    sorted(
                        {
                            "groupMembers": (Foreign("a"), Foreign("b")),
                            "isInterfaceTop": None,
                            "name": "NG_SIGNAL",
                            "objType": "group",
                            "parentGroups": None,
                            "prop": None,
                            "readOnly": True,
                            "type": "NET_GROUP",
                        }.items()
                    )
                )
            ),
            None,
        )
        value = Observation(
            "root",
            ("LAYOUT", "BOARD"),
            (
                NativeObject(
                    "root",
                    Fields(
                        tuple(
                            sorted(
                                {
                                    "groups": (Foreign("net-group"),),
                                    "netGroup": (Foreign("net-group"),),
                                    "nets": (Foreign("a"), Foreign("b")),
                                    "objType": "design",
                                }.items()
                            )
                        )
                    ),
                    None,
                ),
                group,
                NativeObject("a", Fields((("name", "NET_A"), ("objType", "net"))), None),
                NativeObject("b", Fields((("name", "NET_B"), ("objType", "net"))), None),
            ),
            (),
            (),
            (),
        )
        expected = (m.NetGroup("NG_SIGNAL", ("NET_A", "NET_B")),)
        self.assertEqual(connections.read_net_groups(value), expected)
        reversed_group = replace(
            group,
            attributes=Fields(
                tuple(
                    sorted(
                        {
                            **dict(group.attributes.entries),
                            "groupMembers": (Foreign("b"), Foreign("a")),
                        }.items()
                    )
                )
            ),
        )
        reversed_observation = replace(
            value,
            objects=tuple(
                reversed_group if item.locator == "net-group" else item for item in value.objects
            ),
        )
        self.assertEqual(connections.read_net_groups(reversed_observation), expected)
        self.assertEqual(records(value), records(reversed_observation))

    def test_net_group_members_are_unordered_through_source_roundtrip(self):
        base = from_data(blank("NetGroup membership", "net-group-membership"))
        members = ("NET_A", "NET_B")
        authored = replace(
            base,
            logical=m.BoardLogical(
                nets=(m.Net("NET_A"), m.Net("NET_B")),
                net_groups=(m.NetGroup("NG_SIGNAL", ("NET_B", "NET_A")),),
            ),
        )
        reordered = replace(
            base,
            logical=m.BoardLogical(
                nets=(m.Net("NET_A"), m.Net("NET_B")),
                net_groups=(m.NetGroup("NG_SIGNAL", members),),
            ),
        )
        self.assertEqual(authored.logical.net_groups, reordered.logical.net_groups)
        self.assertEqual(compare(authored, reordered), ())

        reopened = from_data(board_data(authored))
        self.assertEqual(reopened.logical.net_groups, (m.NetGroup("NG_SIGNAL", members),))
        self.assertEqual(compare(authored, reopened), ())

        duplicate = m.NetGroup("NG_SIGNAL", ("NET_A", "NET_A"))
        self.assertEqual(duplicate.nets, ("NET_A", "NET_A"))
        with self.assertRaises(PlainEDAError) as caught:
            replace(
                authored,
                logical=replace(authored.logical, net_groups=(duplicate,)),
            )
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_DUPLICATE_KEY")

    def test_net_group_plan_refuses_empty_overlap_and_name_collision_before_native_work(self):
        with temporary_directory() as root:
            board = routed_component_board(root)
            group = m.NetGroup("NG_SIGNAL", ("NET_A", "NET_B"))
            authored = replace(board, logical=replace(board.logical, net_groups=(group,)))
            program = "\n".join(plan(authored))
            self.assertIn(
                '(axlDBCreateGroup "NG_SIGNAL" "net_group" '
                '(list (pedaBoardNet "NET_A") (pedaBoardNet "NET_B")))',
                program,
            )
            self.assertLess(
                program.index('(axlDBCreateNet "NET_B")'), program.index("axlDBCreateGroup")
            )

            candidates = (
                (
                    replace(
                        authored,
                        logical=replace(
                            authored.logical,
                            net_groups=(m.NetGroup("NG_EMPTY", ()),),
                        ),
                    ),
                    "BOARD_NET_GROUP_EMPTY_UNSUPPORTED",
                ),
                (
                    replace(
                        authored,
                        logical=replace(
                            authored.logical,
                            net_groups=(
                                m.NetGroup("NG_ONE", ("NET_A",)),
                                m.NetGroup("NG_TWO", ("NET_A", "NET_B")),
                            ),
                        ),
                    ),
                    "BOARD_NET_GROUP_OVERLAP_UNSUPPORTED",
                ),
                (
                    replace(
                        authored,
                        logical=replace(
                            authored.logical,
                            diff_pairs=(m.DiffPair("NG_SIGNAL", "NET_A", "NET_B"),),
                        ),
                    ),
                    "BOARD_NATIVE_GROUP_NAME_CONFLICT",
                ),
            )
            port = AllegroBoardPort(Runtime(Path("cadence"), "Allegro_Test"))
            for candidate, code in candidates:
                with (
                    self.subTest(code=code),
                    patch.object(Runtime, "run") as run,
                    self.assertRaises(PlainEDAError) as caught,
                ):
                    port.materialize(
                        BoardBuildPlan(candidate, "digest", required_features(candidate)),
                        root / code,
                    )
                run.assert_not_called()
                self.assertEqual(caught.exception.diagnostic.code, code)

    def test_bus_members_preserve_native_order_and_require_design_index(self):
        bus = NativeObject(
            "bus",
            Fields(
                tuple(
                    sorted(
                        {
                            "groupMembers": (Foreign("a"), Foreign("b")),
                            "locked": None,
                            "name": "DATA[1:0]",
                            "objType": "group",
                            "parentGroups": None,
                            "readOnly": True,
                            "type": "BUS",
                        }.items()
                    )
                )
            ),
            None,
        )
        value = Observation(
            "root",
            ("LAYOUT", "BOARD"),
            (
                NativeObject(
                    "root",
                    Fields(
                        tuple(
                            sorted(
                                {
                                    "bus": (Foreign("bus"),),
                                    "groups": (Foreign("bus"),),
                                    "nets": (Foreign("a"), Foreign("b")),
                                    "objType": "design",
                                }.items()
                            )
                        )
                    ),
                    None,
                ),
                bus,
                NativeObject("a", Fields((("name", "DATA[1]"), ("objType", "net"))), None),
                NativeObject("b", Fields((("name", "DATA[0]"), ("objType", "net"))), None),
            ),
            (),
            (),
            (),
        )
        expected = (m.Bus("DATA[1:0]", ("DATA[1]", "DATA[0]")),)
        self.assertEqual(connections.read_buses(value), expected)
        reversed_bus = edited(value, "bus", groupMembers=(Foreign("b"), Foreign("a")))
        self.assertEqual(
            connections.read_buses(reversed_bus), (m.Bus("DATA[1:0]", ("DATA[0]", "DATA[1]")),)
        )
        self.assertNotEqual(records(value), records(reversed_bus))
        second_bus = NativeObject(
            "second_bus",
            Fields(
                tuple(
                    sorted(
                        {
                            "groupMembers": (Foreign("a"),),
                            "locked": None,
                            "name": "ANOTHER_BUS",
                            "objType": "group",
                            "parentGroups": None,
                            "readOnly": True,
                            "type": "BUS",
                        }.items()
                    )
                )
            ),
            None,
        )
        overlapping = replace(value, objects=(*value.objects, second_bus))
        overlapping = edited(
            overlapping,
            "root",
            bus=(Foreign("bus"), Foreign("second_bus")),
            groups=(Foreign("bus"), Foreign("second_bus")),
        )
        for candidate in (
            edited(value, "root", bus=()),
            edited(value, "bus", locked=True),
            overlapping,
            replace(
                value,
                objects=tuple(
                    replace(item, attributes=Fields((("name", "XNET"), ("objType", "xnet"))))
                    if item.locator == "a"
                    else item
                    for item in value.objects
                ),
            ),
        ):
            with self.subTest(candidate=candidate), self.assertRaises(PlainEDAError):
                connections.read_buses(candidate)

    def test_bus_plan_preserves_lexical_name_and_member_order_and_refuses_unproved_shapes(self):
        with temporary_directory() as root:
            base = routed_component_board(root)
            data_nets = tuple(m.Net(f"DATA[{index}]") for index in range(4))
            authored = replace(
                base,
                logical=replace(
                    base.logical,
                    nets=(*base.logical.nets, *data_nets, m.Net("NET_OTHER")),
                    buses=(
                        m.Bus("BUS_SIGNAL", ("NET_A", "NET_OTHER")),
                        m.Bus("DATA[3:0]", tuple(f"DATA[{index}]" for index in (3, 2, 1, 0))),
                    ),
                ),
            )
            program = "\n".join(plan(authored))
            self.assertIn(
                '(axlDBCreateGroup "DATA[3:0]" "bus" '
                '(list (pedaBoardNet "DATA[3]") (pedaBoardNet "DATA[2]") '
                '(pedaBoardNet "DATA[1]") (pedaBoardNet "DATA[0]")))',
                program,
            )
            self.assertLess(
                program.index('(axlDBCreateNet "DATA[3]")'),
                program.index('(axlDBCreateGroup "DATA[3:0]"'),
            )

            candidates = (
                (
                    replace(
                        authored,
                        logical=replace(authored.logical, buses=(m.Bus("EMPTY", ()),)),
                    ),
                    "BOARD_BUS_EMPTY_UNSUPPORTED",
                ),
                (
                    replace(
                        authored,
                        logical=replace(
                            authored.logical,
                            buses=(m.Bus("BUS_A", ("NET_A",)), m.Bus("BUS_B", ("NET_A",))),
                        ),
                    ),
                    "BOARD_BUS_OVERLAP_UNSUPPORTED",
                ),
                (
                    replace(
                        authored,
                        logical=replace(
                            authored.logical,
                            diff_pairs=(m.DiffPair("BUS_SIGNAL", "NET_A", "NET_B"),),
                        ),
                    ),
                    "BOARD_NATIVE_GROUP_NAME_CONFLICT",
                ),
            )
            port = AllegroBoardPort(Runtime(Path("cadence"), "Allegro_Test"))
            for candidate, code in candidates:
                with (
                    self.subTest(code=code),
                    patch.object(Runtime, "run") as run,
                    self.assertRaises(PlainEDAError) as caught,
                ):
                    port.materialize(
                        BoardBuildPlan(candidate, "digest", required_features(candidate)),
                        root / code,
                    )
                run.assert_not_called()
                self.assertEqual(caught.exception.diagnostic.code, code)

    def test_xnet_source_order_is_retained_but_native_materialization_stays_refused(self):
        with temporary_directory() as root:
            base = routed_component_board(root)
            authored = replace(
                base,
                logical=replace(
                    base.logical,
                    xnets=(m.XNet("XNET_AB", ("NET_B", "NET_A"), ("R1.2", "R1.1")),),
                ),
            )
            source = write_source(authored, root / "board.toml")
            self.assertEqual(load(source).value.logical.xnets, authored.logical.xnets)
            port = AllegroBoardPort(Runtime(Path("cadence"), "Allegro_Test"))
            with (
                patch.object(Runtime, "run") as run,
                self.assertRaises(PlainEDAError) as caught,
            ):
                port.materialize(
                    BoardBuildPlan(authored, "digest", required_features(authored)), root / "build"
                )
            run.assert_not_called()
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_NATIVE_SLICE")

    def test_schedule_readback_retains_order_and_refuses_derived_or_partial_sequences(self):
        root = NativeObject(
            "root",
            Fields(
                tuple(
                    sorted(
                        {
                            "nets": (Foreign("net"),),
                            "objType": "design",
                        }.items()
                    )
                )
            ),
            None,
        )
        native_net = NativeObject(
            "net",
            Fields(
                tuple(
                    sorted(
                        {
                            "name": "NET_A",
                            "objType": "net",
                            "xnet": Foreign("net"),
                        }.items()
                    )
                )
            ),
            None,
        )
        observed = Observation(
            "root",
            ("LAYOUT", "BOARD"),
            (root, native_net),
            (),
            (),
            (("board_schedules", (("NET_A", "R1.2 R1.1 "),)),),
        )
        nets = (m.Net("NET_A", ("R1.1", "R1.2")),)
        self.assertEqual(
            connections.read_schedules(
                replace(observed, inventory=(("board_schedules", None),)), nets
            ),
            (),
        )
        self.assertEqual(
            connections.read_schedules(observed, nets),
            (m.Schedule("NET_A", ("R1.2", "R1.1")),),
        )
        reversed_value = replace(
            observed, inventory=(("board_schedules", (("NET_A", "R1.1 R1.2"),)),)
        )
        self.assertEqual(
            connections.read_schedules(reversed_value, nets),
            (m.Schedule("NET_A", ("R1.1", "R1.2")),),
        )
        singleton_native_default = replace(
            observed, inventory=(("board_schedules", (("NET_A", "R1.1 "),)),)
        )
        self.assertEqual(
            connections.read_schedules(singleton_native_default, (m.Net("NET_A", ("R1.1",)),)),
            (),
        )
        for invalid in (
            replace(observed, inventory=(("board_schedules", (("NET_A", "R1.1 *R1.2"),)),)),
            replace(observed, inventory=(("board_schedules", (("NET_A", "R1.1"),)),)),
            edited(observed, "net", xnet=Foreign("xnet")),
            replace(observed, inventory=()),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(PlainEDAError):
                connections.read_schedules(invalid, nets)

    def test_schedule_plan_reverses_native_input_and_requires_a_complete_net_order(self):
        with temporary_directory() as root:
            board = routed_component_board(root)
            authored = replace(
                board,
                logical=replace(
                    board.logical,
                    nets=(m.Net("NET_A", ("R1.1", "R1.2")), m.Net("NET_B")),
                    schedules=(m.Schedule("NET_A", ("R1.1", "R1.2")),),
                ),
            )
            program = "\n".join(plan(authored))
            self.assertIn(
                '(axlScheduleNet (pedaBoardNet "NET_A") "R1.2 R1.1")', program
            )
            partial = replace(
                authored,
                logical=replace(
                    authored.logical,
                    schedules=(m.Schedule("NET_A", ("R1.1",)),),
                ),
            )
            with self.assertRaises(PlainEDAError) as caught:
                plan(partial)
            self.assertEqual(
                caught.exception.diagnostic.code, "BOARD_SCHEDULE_PARTIAL_UNSUPPORTED"
            )
