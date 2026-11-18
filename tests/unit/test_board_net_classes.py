"""NetClass membership is a direct Net-owned relationship."""

import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch

from plaineda.board import constraints as board_constraints
from plaineda.board import engine
from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.source import blank, data, from_data, load, write_source
from plaineda.board.validation import validate
from plaineda.core.constraints import ConstraintRule, CSet, CSetLayerGroup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import sequence, table
from plaineda.core.geometry import Line, Point
from plaineda.core.geometry import Path as GeometryPath
from plaineda.core.transactions import content_digest
from plaineda.native.allegro.board.connections import (
    class_pairs_plan,
    net_classes_plan,
    net_csets_plan,
    read_class_pairs,
    read_net_classes,
)
from plaineda.native.allegro.board.connections import (
    read as read_nets,
)
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.constraints import default_values
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from plaineda.native.allegro.runtime import Runtime
from tests.support import temporary_directory


class BoardNetClassTests(unittest.TestCase):
    def test_native_netclass_name_must_use_persisted_uppercase_form(self):
        base = from_data(blank(unit="mm", accuracy=4))
        with self.assertRaises(PlainEDAError) as caught:
            replace(
                base,
                logical=m.BoardLogical(
                    nets=(
                        m.Net("VCORE", classes=m.NetClassMemberships(physical="Power_Rails")),
                    )
                ),
                constraints=m.BoardConstraints(
                    net_classes=(m.NetClass("Power_Rails", m.NetClassDomain.PHYSICAL),)
                ),
            )

        self.assertEqual(caught.exception.diagnostic.code, "BOARD_NONCANONICAL_NET_CLASS_NAME")
        self.assertIn("uppercase", caught.exception.diagnostic.message)

    def class_pair_board(self) -> m.Board:
        base = from_data(blank(unit="mm", accuracy=4))
        return replace(
            base,
            logical=m.BoardLogical(
                nets=(
                    m.Net("NET_A", classes=m.NetClassMemberships(spacing="CLASS_A")),
                    m.Net("NET_B", classes=m.NetClassMemberships(spacing="CLASS_B")),
                )
            ),
            constraints=m.BoardConstraints(
                csets=(CSet("CLEARANCE", "spacing"),),
                net_classes=(
                    m.NetClass("CLASS_A", m.NetClassDomain.SPACING),
                    m.NetClass("CLASS_B", m.NetClassDomain.SPACING),
                ),
                class_pairs=(m.ClassPair(("CLASS_A", "CLASS_B"), "CLEARANCE"),),
            ),
        )

    def class_pair_self_board(self) -> m.Board:
        base = from_data(blank(unit="mm", accuracy=4))
        return replace(
            base,
            logical=m.BoardLogical(
                nets=(m.Net("NET_A", classes=m.NetClassMemberships(spacing="CLASS_A")),)
            ),
            constraints=m.BoardConstraints(
                csets=(CSet("CLEARANCE", "spacing"),),
                net_classes=(m.NetClass("CLASS_A", m.NetClassDomain.SPACING),),
                class_pairs=(m.ClassPair(("CLASS_A", "CLASS_A"), "CLEARANCE"),),
            ),
        )

    def board(self) -> m.Board:
        base = from_data(blank(unit="mm", accuracy=4))
        return replace(
            base,
            logical=m.BoardLogical(
                nets=(
                    m.Net(
                        "VCORE",
                        classes=m.NetClassMemberships(physical="POWER_RAILS"),
                        csets=m.NetCSetAssignments(physical="POWER_DIRECT"),
                    ),
                )
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet("POWER", "physical", (ConstraintRule("width_min", D("0.20")),)),
                    CSet(
                        "POWER_DIRECT",
                        "physical",
                        (ConstraintRule("width_min", D("0.25")),),
                    ),
                ),
                net_classes=(m.NetClass("POWER_RAILS", m.NetClassDomain.PHYSICAL, "POWER"),),
            ),
        )

    def test_source_roundtrip_keeps_net_owned_membership_and_class_cset(self):
        value = self.board()
        validate(value)
        reopened = from_data(data(value))
        self.assertEqual(reopened.logical.nets[0].classes.physical, "POWER_RAILS")
        self.assertEqual(reopened.logical.nets[0].csets.physical, "POWER_DIRECT")
        self.assertEqual(reopened.constraints.net_classes[0].domain, m.NetClassDomain.PHYSICAL)
        self.assertEqual(reopened.constraints.net_classes[0].cset, "POWER")

    def test_spacing_direct_and_class_csets_remain_separate_in_source_and_observation(self):
        base = from_data(blank(unit="mm", accuracy=4))
        authored = replace(
            base,
            logical=m.BoardLogical(
                nets=(
                    m.Net(
                        "SIG_A",
                        classes=m.NetClassMemberships(spacing="SIGNALS"),
                        csets=m.NetCSetAssignments(spacing="DIRECT_SPACING"),
                    ),
                )
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        "CLASS_SPACING",
                        "spacing",
                        (ConstraintRule("line_line", D("0.30")),),
                    ),
                    CSet(
                        "DIRECT_SPACING",
                        "spacing",
                        (ConstraintRule("line_line", D("0.05")),),
                    ),
                ),
                net_classes=(
                    m.NetClass("SIGNALS", m.NetClassDomain.SPACING, "CLASS_SPACING"),
                ),
            ),
        )
        validate(authored)

        class_plan = "\n".join(net_classes_plan(authored))
        direct_plan = "\n".join(net_csets_plan(authored))
        self.assertIn('"SPACING_CONSTRAINT_SET" "CLASS_SPACING"', class_plan)
        self.assertIn('"SPACING_CONSTRAINT_SET" "DIRECT_SPACING"', direct_plan)

        root = NativeObject(
            "root",
            Fields(
                (
                    ("components", ()),
                    ("nets", (Foreign("net-1"),)),
                    ("objType", "design"),
                )
            ),
            None,
        )
        net = NativeObject(
            "net-1",
            Fields((("name", "SIG_A"), ("objType", "net"))),
            (("SPACING_CONSTRAINT_SET", "DIRECT_SPACING"),),
        )
        net_class = NativeObject(
            "class-1",
            Fields(
                (
                    ("groupMembers", (Foreign("net-1"),)),
                    ("name", "SIGNALS"),
                    ("objType", "group"),
                    ("type", "NETCLASS"),
                )
            ),
            (("SPACING_CONSTRAINT_SET", "CLASS_SPACING"),),
        )
        observed = Observation(
            "root",
            ("LAYOUT", "BOARD"),
            (root, net, net_class),
            (("paramDesign", Fields((("accuracy", 4), ("units", "millimeters")))),),
            (),
            (
                (
                    "board_net_classes",
                    (("SIGNALS", (("physical", ()), ("spacing", ("SIG_A",)), ("electrical", ()))),),
                ),
            ),
        )
        native_classes, memberships = read_net_classes(observed)
        native_nets = read_nets(observed, class_memberships=memberships)
        reread = replace(
            authored,
            logical=replace(authored.logical, nets=native_nets),
            constraints=replace(authored.constraints, net_classes=native_classes),
        )
        self.assertEqual(native_classes, authored.constraints.net_classes)
        self.assertEqual(native_nets[0].classes.spacing, "SIGNALS")
        self.assertEqual(native_nets[0].csets.spacing, "DIRECT_SPACING")
        self.assertEqual(compare(authored, reread), ())

        missing_direct = replace(
            observed,
            objects=(root, replace(net, properties=()), net_class),
        )
        missing_direct_classes, missing_direct_memberships = read_net_classes(missing_direct)
        missing_direct_nets = read_nets(
            missing_direct, class_memberships=missing_direct_memberships
        )
        self.assertEqual(missing_direct_nets[0].classes.spacing, "SIGNALS")
        self.assertEqual(missing_direct_nets[0].csets.spacing, "")
        self.assertEqual(missing_direct_classes[0].cset, "CLASS_SPACING")
        self.assertNotEqual(
            compare(
                authored,
                replace(
                    authored,
                    logical=replace(authored.logical, nets=missing_direct_nets),
                    constraints=replace(
                        authored.constraints, net_classes=missing_direct_classes
                    ),
                ),
            ),
            (),
        )

        with temporary_directory() as directory:
            source_path = write_source(authored, directory / "board.toml")
            self.assertEqual(compare(authored, load(source_path).value), ())

    def test_comparison_distinguishes_explicit_cset_default_from_omission(self):
        base = from_data(blank(unit="mm", accuracy=4))
        default_width = default_values("Physical", "TOP", base.units)["width_min"]
        omitted = replace(
            base,
            constraints=m.BoardConstraints(csets=(CSet("POWER", "physical"),)),
        )
        authored_common = replace(
            base,
            constraints=m.BoardConstraints(
                csets=(
                    CSet("POWER", "physical", (ConstraintRule("width_min", default_width),)),
                )
            ),
        )
        authored_layer = replace(
            base,
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        "POWER",
                        "physical",
                        layers=(
                            CSetLayerGroup(
                                ("TOP",), (ConstraintRule("width_min", default_width),)
                            ),
                        ),
                    ),
                )
            ),
        )

        for authored in (authored_common, authored_layer):
            with self.subTest(cset=authored.constraints.csets[0]):
                self.assertNotEqual(
                    board_constraints.signature(authored),
                    board_constraints.signature(omitted),
                )
                self.assertNotEqual(compare(authored, omitted), ())

    def test_canonical_source_has_no_net_backreference_on_netclass(self):
        document = data(self.board())
        constraints = table(document.require("constraints"))
        class_row = table(sequence(constraints.require("net_classes"))[0])
        self.assertEqual(class_row.get("domain"), "physical")
        self.assertEqual(class_row.get("cset"), "POWER")
        self.assertIsNone(class_row.get("nets"))
        logical = table(document.require("logical"))
        net = table(sequence(logical.require("nets"))[0])
        self.assertEqual(table(net.require("classes")).get("physical"), "POWER_RAILS")

    def test_same_net_cset_is_net_owned_without_creating_netclass(self):
        base = from_data(blank(unit="mm", accuracy=4))
        value = replace(
            base,
            logical=m.BoardLogical(
                nets=(m.Net("VCORE", csets=m.NetCSetAssignments(same_net="LOCAL")),)
            ),
            constraints=m.BoardConstraints(
                csets=(CSet("LOCAL", "same_net", (ConstraintRule("shape_shape", D("0.20")),)),)
            ),
        )

        validate(value)
        reopened = from_data(data(value))

        self.assertEqual(reopened.logical.nets[0].csets.same_net, "LOCAL")
        self.assertEqual(reopened.logical.nets[0].classes, m.NetClassMemberships())
        self.assertEqual(reopened.constraints.net_classes, ())
        net_plan = "\n".join(net_csets_plan(reopened))
        self.assertIn('(pedaBoardNet "VCORE")', net_plan)
        self.assertIn('"SAME_NET_SPACING_CONSTRAINT_SET" "LOCAL"', net_plan)
        self.assertEqual(net_classes_plan(reopened), ())

    def test_net_membership_must_match_declared_class_domain(self):
        value = self.board()
        with self.assertRaises(PlainEDAError) as caught:
            (
                replace(
                    value,
                    logical=replace(
                        value.logical,
                        nets=(
                            replace(
                                value.logical.nets[0],
                                classes=m.NetClassMemberships(spacing="POWER_RAILS"),
                            ),
                        ),
                    ),
                ),
            )
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_NET_CLASS_DOMAIN_MISMATCH")

    def test_spacing_domain_cset_family_is_inferred_only_when_unambiguous(self):
        base = from_data(blank(unit="mm", accuracy=4))
        with self.assertRaises(PlainEDAError) as caught:
            (
                replace(
                    base,
                    constraints=m.BoardConstraints(
                        csets=(
                            CSet(
                                "CLEARANCE",
                                "spacing",
                                (ConstraintRule("shape_shape", D("0.30")),),
                            ),
                            CSet(
                                "CLEARANCE",
                                "same_net",
                                (ConstraintRule("shape_shape", D("0.25")),),
                            ),
                        ),
                        net_classes=(
                            m.NetClass("CLEARANCE_CLASS", m.NetClassDomain.SPACING, "CLEARANCE"),
                        ),
                    ),
                ),
            )
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_AMBIGUOUS_CONSTRAINT_REFERENCE")

    def test_netclass_default_cset_is_absence(self):
        value = m.NetClass("NO_OVERRIDE", m.NetClassDomain.PHYSICAL, "DEFAULT")
        self.assertEqual(value.cset, "")

    def test_native_plan_creates_class_adds_net_and_assigns_class_cset(self):
        code = "\n".join(net_classes_plan(self.board()))
        self.assertIn('(axlNetClassCreate "POWER_RAILS" \'physical)', code)
        self.assertIn('(axlNetClassAdd pedaNetClass0 (pedaBoardNet "VCORE"))', code)
        self.assertIn('"PHYSICAL_CONSTRAINT_SET" "POWER"', code)

    def test_native_plan_refuses_empty_classes(self):
        base = from_data(blank(unit="mm", accuracy=4))
        empty = replace(
            base,
            constraints=m.BoardConstraints(
                net_classes=(m.NetClass("EMPTY", m.NetClassDomain.PHYSICAL),)
            ),
        )
        with self.assertRaises(PlainEDAError) as caught:
            net_classes_plan(empty)
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_NET_CLASS_EMPTY_UNSUPPORTED")

    def test_native_plan_builds_electrical_membership_but_refuses_cset_links(self):
        base = from_data(blank(unit="mm", accuracy=4))
        electrical = replace(
            base,
            logical=m.BoardLogical(
                nets=(
                    m.Net(
                        "VCORE",
                        classes=m.NetClassMemberships(electrical="ELECTRICAL"),
                    ),
                )
            ),
            constraints=m.BoardConstraints(
                net_classes=(m.NetClass("ELECTRICAL", m.NetClassDomain.ELECTRICAL),)
            ),
        )
        validate(electrical)
        reopened_source = from_data(data(electrical))
        self.assertEqual(
            reopened_source.constraints.net_classes,
            electrical.constraints.net_classes,
        )
        self.assertEqual(reopened_source.logical.nets[0].classes.electrical, "ELECTRICAL")
        planned = "\n".join(net_classes_plan(electrical))
        self.assertIn('(axlNetClassCreate "ELECTRICAL" \'electrical)', planned)
        self.assertIn('(axlNetClassAdd pedaNetClass0 (pedaBoardNet "VCORE"))', planned)

        with_cset = replace(
            electrical,
            constraints=replace(
                electrical.constraints,
                csets=(CSet("TIMING", "electrical"),),
                net_classes=(m.NetClass("ELECTRICAL", m.NetClassDomain.ELECTRICAL, "TIMING"),),
            ),
        )
        with_cset_plan = "\n".join(net_classes_plan(with_cset))
        self.assertIn(
            '(axlDBAddProp (list pedaNetClass0) '
            '(list (list "ELECTRICAL_CONSTRAINT_SET" "TIMING")))',
            with_cset_plan,
        )

    def test_net_owned_rule_is_refused_before_native_publication(self):
        base = from_data(blank(unit="mm", accuracy=4))
        authored = replace(
            base,
            logical=m.BoardLogical(nets=(m.Net("VCORE"),)),
            constraints=m.BoardConstraints(
                sets=(
                    m.ConstraintSet(
                        name="NET_RULE",
                        family=m.ConstraintFamily.PHYSICAL,
                        minimum_width=D("0.25"),
                    ),
                ),
                assignments=(
                    m.ConstraintAssignment(
                        "NET_RULE",
                        m.Target(net="VCORE"),
                        m.ConstraintFamily.PHYSICAL,
                    ),
                ),
            ),
        )

        with temporary_directory() as root:
            source = write_source(authored, root / "source" / "board.toml")
            source_digest = content_digest(source.parent)
            destination = root / "published.brd"
            state = root / "state"
            port = AllegroBoardPort(Runtime(Path("cadence"), "Allegro_Test"))

            with (
                patch.object(Runtime, "run") as run,
                self.assertRaises(PlainEDAError) as caught,
            ):
                engine.build(source, destination, state, port)

            run.assert_not_called()
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_CAPABILITY")
            self.assertFalse(destination.exists())
            self.assertFalse(state.exists())
            self.assertEqual(content_digest(source.parent), source_digest)

    def test_native_read_uses_direct_members_and_class_owned_cset(self):
        root = NativeObject("root", Fields((("objType", "design"),)), None)
        net = NativeObject("net-1", Fields((("name", "VCORE"), ("objType", "net"))), None)
        net_class = NativeObject(
            "class-1",
            Fields(
                (
                    ("groupMembers", (Foreign("net-1"),)),
                    ("name", "POWER_RAILS"),
                    ("objType", "group"),
                    ("type", "NETCLASS"),
                )
            ),
            (("PHYSICAL_CONSTRAINT_SET", "CLASS_POWER"),),
        )
        observed = Observation(
            "root",
            ("LAYOUT", "BOARD"),
            (root, net, net_class),
            (),
            (),
            (
                (
                    "board_net_classes",
                    (
                        (
                            "POWER_RAILS",
                            (
                                ("physical", ("VCORE",)),
                                ("spacing", ()),
                                ("electrical", ()),
                            ),
                        ),
                    ),
                ),
            ),
        )
        classes, members = read_net_classes(observed)
        self.assertEqual(
            classes,
            (m.NetClass("POWER_RAILS", m.NetClassDomain.PHYSICAL, "CLASS_POWER"),),
        )
        self.assertEqual(members["VCORE"].physical, "POWER_RAILS")

    def test_native_read_preserves_direct_electrical_membership_without_cset(self):
        root = NativeObject("root", Fields((("objType", "design"),)), None)
        net = NativeObject("net-1", Fields((("name", "VCORE"), ("objType", "net"))), None)
        net_class = NativeObject(
            "class-1",
            Fields(
                (
                    ("groupMembers", (Foreign("net-1"),)),
                    ("name", "SIGNALS"),
                    ("objType", "group"),
                    ("type", "NETCLASS"),
                )
            ),
            None,
        )
        observed = Observation(
            "root",
            ("LAYOUT", "BOARD"),
            (root, net, net_class),
            (),
            (),
            (
                (
                    "board_net_classes",
                    (
                        (
                            "SIGNALS",
                            (
                                ("physical", ()),
                                ("spacing", ()),
                                ("electrical", ("VCORE",)),
                            ),
                        ),
                    ),
                ),
            ),
        )

        classes, members = read_net_classes(observed)

        self.assertEqual(classes, (m.NetClass("SIGNALS", m.NetClassDomain.ELECTRICAL),))
        self.assertEqual(members["VCORE"].electrical, "SIGNALS")

    def test_native_read_preserves_electrical_class_cset(self):
        root = NativeObject("root", Fields((("objType", "design"),)), None)
        net = NativeObject("net-1", Fields((("name", "VCORE"), ("objType", "net"))), None)
        net_class = NativeObject(
            "class-1",
            Fields(
                (
                    ("groupMembers", (Foreign("net-1"),)),
                    ("name", "SIGNALS"),
                    ("objType", "group"),
                    ("type", "NETCLASS"),
                )
            ),
            (("ELECTRICAL_CONSTRAINT_SET", "TIMING"),),
        )
        observed = Observation(
            "root",
            ("LAYOUT", "BOARD"),
            (root, net, net_class),
            (),
            (),
            (
                (
                    "board_net_classes",
                    (
                        (
                            "SIGNALS",
                            (
                                ("physical", ()),
                                ("spacing", ()),
                                ("electrical", ("VCORE",)),
                            ),
                        ),
                    ),
                ),
            ),
        )

        classes, members = read_net_classes(observed)

        self.assertEqual(
            classes,
            (m.NetClass("SIGNALS", m.NetClassDomain.ELECTRICAL, "TIMING"),),
        )
        self.assertEqual(members["VCORE"].electrical, "SIGNALS")

    def test_native_read_treats_nil_inventory_as_empty_without_classes(self):
        root = NativeObject("root", Fields((("netclass", None), ("objType", "design"))), None)
        net = NativeObject("net-1", Fields((("name", "VCORE"), ("objType", "net"))), None)
        observed = Observation(
            "root",
            ("LAYOUT", "BOARD"),
            (root, net),
            (),
            (),
            (("board_net_classes", None),),
        )

        classes, members = read_net_classes(observed)

        self.assertEqual(classes, ())
        self.assertEqual(members, {"VCORE": m.NetClassMemberships()})

    def test_native_read_rejects_nil_inventory_when_class_definition_is_observed(self):
        root = NativeObject("root", Fields((("netclass", None), ("objType", "design"))), None)
        net_class = NativeObject(
            "class-1",
            Fields((("name", "POWER_RAILS"), ("objType", "group"), ("type", "NETCLASS"))),
            None,
        )
        observed = Observation(
            "root",
            ("LAYOUT", "BOARD"),
            (root, net_class),
            (),
            (),
            (("board_net_classes", None),),
        )

        with self.assertRaises(PlainEDAError) as caught:
            read_net_classes(observed)

        self.assertEqual(caught.exception.diagnostic.code, "BOARD_NATIVE_NET_CLASS_UNCLASSIFIED")

    def test_native_read_refuses_non_net_class_members(self):
        root = NativeObject("root", Fields((("objType", "design"),)), None)
        net = NativeObject("net-1", Fields((("name", "VCORE"), ("objType", "net"))), None)
        bus = NativeObject("bus-1", Fields((("name", "CORE_BUS"), ("objType", "group"))), None)
        net_class = NativeObject(
            "class-1",
            Fields(
                (
                    ("groupMembers", (Foreign("net-1"), Foreign("bus-1"))),
                    ("name", "POWER_RAILS"),
                    ("objType", "group"),
                )
            ),
            None,
        )
        observed = Observation(
            "root",
            ("LAYOUT", "BOARD"),
            (root, net, bus, net_class),
            (),
            (),
            (
                (
                    "board_net_classes",
                    (
                        (
                            "POWER_RAILS",
                            (
                                ("physical", ("VCORE",)),
                                ("spacing", ()),
                                ("electrical", ()),
                            ),
                        ),
                    ),
                ),
            ),
        )
        with self.assertRaises(PlainEDAError) as caught:
            read_net_classes(observed)
        self.assertEqual(
            caught.exception.diagnostic.code, "BOARD_NATIVE_NET_CLASS_MEMBER_UNSUPPORTED"
        )

    def test_class_pair_plan_creates_only_the_global_spacing_owner(self):
        planned = class_pairs_plan(self.class_pair_board())
        self.assertEqual(len(planned), 2)
        self.assertIn('axlCnsClassTableSeek "CLASS_A" "CLASS_B" nil', planned[0])
        self.assertIn(
            'axlCnsClassTableCreate "CLASS_A" "CLASS_B" nil \'spacing "CLEARANCE"',
            planned[1],
        )

    def test_class_pair_plan_creates_the_global_spacing_self_owner(self):
        planned = class_pairs_plan(self.class_pair_self_board())
        self.assertEqual(len(planned), 2)
        self.assertIn('axlCnsClassTableSeek "CLASS_A" "CLASS_A" nil', planned[0])
        self.assertIn(
            'axlCnsClassTableCreate "CLASS_A" "CLASS_A" nil \'spacing "CLEARANCE"',
            planned[1],
        )

    def test_class_pair_plan_uses_named_region_scope(self):
        authored = self.class_pair_board()
        points = (
            Point(D("100"), D("100")),
            Point(D("200"), D("100")),
            Point(D("200"), D("200")),
            Point(D("100"), D("200")),
        )
        region = m.Region(
            "REGION_SCOPE",
            GeometryPath(
                tuple(
                    Line(start, end)
                    for start, end in zip(points, (*points[1:], points[0]), strict=True)
                ),
                closed=True,
            ),
            ("CONSTRAINT REGION/OUTER_LAYERS",),
        )
        scoped = replace(
            authored,
            constraints=replace(
                authored.constraints,
                class_pairs=(m.ClassPair(("CLASS_A", "CLASS_B"), "CLEARANCE", "REGION_SCOPE"),),
                regions=(region,),
            ),
        )
        planned = class_pairs_plan(scoped)
        self.assertIn('axlCnsClassTableSeek "CLASS_A" "CLASS_B" "REGION_SCOPE"', planned[0])
        self.assertIn(
            'axlCnsClassTableCreate "CLASS_A" "CLASS_B" "REGION_SCOPE" \'spacing "CLEARANCE"',
            planned[1],
        )

    def test_class_pair_reader_decodes_unordered_spacing_owner(self):
        observed = Observation(
            "root",
            ("LAYOUT", "BOARD"),
            (NativeObject("root", Fields((("objType", "design"),)), None),),
            (),
            (),
            (
                (
                    "board_class_pairs",
                    (("CLASS_B", "CLASS_A", None, None, "CLEARANCE", None),),
                ),
                ("board_class_class_region_pairs", ()),
                ("board_other_class_table_scopes", (0, 0)),
                ("board_regions", ()),
                ("board_region_class_rules", ()),
            ),
        )
        self.assertEqual(
            read_class_pairs(observed, self.class_pair_board()),
            (m.ClassPair(("CLASS_A", "CLASS_B"), "CLEARANCE"),),
        )

    def test_class_pair_reader_decodes_spacing_self_owner_and_rejects_duplicates(self):
        row = ("CLASS_A", "CLASS_A", None, None, "CLEARANCE", None)
        observed = Observation(
            "root",
            ("LAYOUT", "BOARD"),
            (NativeObject("root", Fields((("objType", "design"),)), None),),
            (),
            (),
            (
                ("board_class_pairs", (row,)),
                ("board_class_class_region_pairs", ()),
                ("board_other_class_table_scopes", (0, 0)),
                ("board_regions", ()),
                ("board_region_class_rules", ()),
            ),
        )
        self.assertEqual(
            read_class_pairs(observed, self.class_pair_self_board()),
            (m.ClassPair(("CLASS_A", "CLASS_A"), "CLEARANCE"),),
        )

        duplicate = Observation(
            "root",
            ("LAYOUT", "BOARD"),
            (NativeObject("root", Fields((("objType", "design"),)), None),),
            (),
            (),
            (
                ("board_class_pairs", (row, row)),
                ("board_class_class_region_pairs", ()),
                ("board_other_class_table_scopes", (0, 0)),
                ("board_regions", ()),
                ("board_region_class_rules", ()),
            ),
        )
        with self.assertRaises(PlainEDAError) as caught:
            read_class_pairs(duplicate, self.class_pair_self_board())
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_NATIVE_CLASS_PAIR_UNCLASSIFIED")

    def test_class_pair_reader_keeps_global_and_regional_same_pair_as_distinct_owners(self):
        authored = self.class_pair_board()
        observed = Observation(
            "root",
            ("LAYOUT", "BOARD"),
            (NativeObject("root", Fields((("objType", "design"),)), None),),
            (),
            (),
            (
                ("board_class_pairs", (("CLASS_A", "CLASS_B", None, None, "CLEARANCE", None),)),
                (
                    "board_class_class_region_pairs",
                    (("CLASS_B", "CLASS_A", "REGION_SCOPE", None, "CLEARANCE", None),),
                ),
                ("board_other_class_table_scopes", (0, 1)),
                ("board_regions", ("REGION_SCOPE",)),
                ("board_region_class_rules", ()),
            ),
        )
        self.assertEqual(
            read_class_pairs(observed, authored),
            (
                m.ClassPair(("CLASS_A", "CLASS_B"), "CLEARANCE"),
                m.ClassPair(("CLASS_A", "CLASS_B"), "CLEARANCE", "REGION_SCOPE"),
            ),
        )

    def test_class_pair_reader_rejects_dangling_region_and_scoped_duplicates(self):
        row = ("CLASS_A", "CLASS_B", "REGION_SCOPE", None, "CLEARANCE", None)
        for regions, rows in (
            (("OTHER_REGION",), (row,)),
            (
                ("REGION_SCOPE",),
                (row, ("CLASS_B", "CLASS_A", "REGION_SCOPE", None, "CLEARANCE", None)),
            ),
        ):
            with self.subTest(regions=regions, row_count=len(rows)):
                observed = Observation(
                    "root",
                    ("LAYOUT", "BOARD"),
                    (NativeObject("root", Fields((("objType", "design"),)), None),),
                    (),
                    (),
                    (
                        ("board_class_pairs", ()),
                        ("board_class_class_region_pairs", rows),
                        ("board_other_class_table_scopes", (0, len(rows))),
                        ("board_regions", regions),
                        ("board_region_class_rules", ()),
                    ),
                )
                with self.assertRaises(PlainEDAError):
                    read_class_pairs(observed, self.class_pair_board())

    def test_class_pair_reader_fails_closed_on_unknown_scope_or_owner(self):
        authored = self.class_pair_board()
        cases = (
            (
                (("CLASS_A", "CLASS_B", None, None, "CLEARANCE", None),),
                (0, 1),
                "BOARD_NATIVE_CLASS_PAIR_SCOPE_UNSUPPORTED",
            ),
            (
                (("CLASS_A", "CLASS_B", None, "PHYSICAL", "CLEARANCE", None),),
                (0, 0),
                "BOARD_NATIVE_CLASS_PAIR_UNCLASSIFIED",
            ),
            (
                (("CLASS_MISSING", "CLASS_MISSING", None, None, "CLEARANCE", None),),
                (0, 0),
                "BOARD_NATIVE_CLASS_PAIR_UNCLASSIFIED",
            ),
        )
        for rows, scopes, diagnostic in cases:
            with self.subTest(diagnostic=diagnostic, scopes=scopes):
                observed = Observation(
                    "root",
                    ("LAYOUT", "BOARD"),
                    (NativeObject("root", Fields((("objType", "design"),)), None),),
                    (),
                    (),
                    (
                        ("board_class_pairs", rows),
                        ("board_class_class_region_pairs", ()),
                        ("board_other_class_table_scopes", scopes),
                        ("board_regions", ()),
                        ("board_region_class_rules", ()),
                    ),
                )
                with self.assertRaises(PlainEDAError) as caught:
                    read_class_pairs(observed, authored)
                self.assertEqual(caught.exception.diagnostic.code, diagnostic)


if __name__ == "__main__":
    unittest.main()
