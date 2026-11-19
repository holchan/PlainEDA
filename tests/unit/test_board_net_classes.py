"""NetClass membership is a direct Net-owned relationship."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from plaineda.board import engine
from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.source import blank, data, from_data, load, write_source
from plaineda.board.validation import validate
from plaineda.core.constraints import ConstraintRule, CSet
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
from plaineda.native.allegro.board.port import (
    AllegroBoardPort,
    _require_supported_electrical_netclass_profile,  # pyright: ignore[reportPrivateUsage]
    preflight,
)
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

    def two_electrical_netclass_candidate(self) -> m.Board:
        """Two direct Net owners with distinct locked class-owned CSet values."""
        base = from_data(blank(unit="mm", accuracy=4))
        return replace(
            base,
            logical=m.BoardLogical(
                nets=(
                    m.Net("NET_A", classes=m.NetClassMemberships(electrical="CLASS_A")),
                    m.Net("NET_B", classes=m.NetClassMemberships(electrical="CLASS_B")),
                )
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        "LIMIT_A",
                        "electrical",
                        (ConstraintRule("Maximum_Via_Count", 2),),
                        locked=True,
                    ),
                    CSet(
                        "LIMIT_B",
                        "electrical",
                        (ConstraintRule("Maximum_Via_Count", 3),),
                        locked=True,
                    ),
                ),
                net_classes=(
                    m.NetClass("CLASS_A", m.NetClassDomain.ELECTRICAL, "LIMIT_A"),
                    m.NetClass("CLASS_B", m.NetClassDomain.ELECTRICAL, "LIMIT_B"),
                ),
            ),
        )

    def one_electrical_netclass_proven_profile(self) -> m.Board:
        base = from_data(blank(unit="mm", accuracy=4))
        return replace(
            base,
            logical=m.BoardLogical(
                nets=(m.Net("NET_A", classes=m.NetClassMemberships(electrical="CLASS_A")),)
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        "LIMIT_A",
                        "electrical",
                        (ConstraintRule("Maximum_Via_Count", 2),),
                        locked=True,
                    ),
                ),
                net_classes=(
                    m.NetClass("CLASS_A", m.NetClassDomain.ELECTRICAL, "LIMIT_A"),
                ),
            ),
        )

    def one_electrical_netclass_two_net_candidate(self) -> m.Board:
        """One Electrical class owns two direct Nets and one locked CSet."""
        authored = self.one_electrical_netclass_proven_profile()
        return replace(
            authored,
            logical=m.BoardLogical(
                nets=(
                    m.Net("NET_A", classes=m.NetClassMemberships(electrical="CLASS_A")),
                    m.Net("NET_B", classes=m.NetClassMemberships(electrical="CLASS_A")),
                )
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
            _ = replace(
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
            )
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_NET_CLASS_DOMAIN_MISMATCH")

    def test_spacing_domain_cset_family_is_inferred_only_when_unambiguous(self):
        base = from_data(blank(unit="mm", accuracy=4))
        with self.assertRaises(PlainEDAError) as caught:
            _ = replace(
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

    def test_native_plan_builds_electrical_membership_and_class_cset(self):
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

    def test_two_electrical_classes_keep_direct_nets_and_locked_cset_owners_separate(self):
        authored = self.two_electrical_netclass_candidate()
        validate(authored)
        preflight(authored)

        reopened_source = from_data(data(authored))

        self.assertEqual(reopened_source.logical.nets[0].classes.electrical, "CLASS_A")
        self.assertEqual(reopened_source.logical.nets[1].classes.electrical, "CLASS_B")
        self.assertEqual(
            reopened_source.constraints.net_classes,
            (
                m.NetClass("CLASS_A", m.NetClassDomain.ELECTRICAL, "LIMIT_A"),
                m.NetClass("CLASS_B", m.NetClassDomain.ELECTRICAL, "LIMIT_B"),
            ),
        )
        self.assertEqual(
            reopened_source.constraints.csets,
            (
                CSet(
                    "LIMIT_A",
                    "electrical",
                    (ConstraintRule("Maximum_Via_Count", 2),),
                    locked=True,
                ),
                CSet(
                    "LIMIT_B",
                    "electrical",
                    (ConstraintRule("Maximum_Via_Count", 3),),
                    locked=True,
                ),
            ),
        )

        planned = "\n".join(net_classes_plan(reopened_source))
        self.assertIn('(axlNetClassCreate "CLASS_A" \'electrical)', planned)
        self.assertIn('(axlNetClassAdd pedaNetClass0 (pedaBoardNet "NET_A"))', planned)
        self.assertIn(
            '(axlDBAddProp (list pedaNetClass0) '
            '(list (list "ELECTRICAL_CONSTRAINT_SET" "LIMIT_A")))',
            planned,
        )
        self.assertIn('(axlNetClassCreate "CLASS_B" \'electrical)', planned)
        self.assertIn('(axlNetClassAdd pedaNetClass1 (pedaBoardNet "NET_B"))', planned)
        self.assertIn(
            '(axlDBAddProp (list pedaNetClass1) '
            '(list (list "ELECTRICAL_CONSTRAINT_SET" "LIMIT_B")))',
            planned,
        )
        self.assertNotIn('(axlNetClassAdd pedaNetClass0 (pedaBoardNet "NET_B"))', planned)
        self.assertNotIn('(axlNetClassAdd pedaNetClass1 (pedaBoardNet "NET_A"))', planned)

    def test_one_electrical_class_keeps_two_direct_net_membership_owners(self):
        authored = self.one_electrical_netclass_two_net_candidate()
        validate(authored)
        preflight(authored)

        with temporary_directory() as root:
            manifest = write_source(authored, root / "source" / "board.toml")
            reopened_source = load(manifest).value

        self.assertEqual(
            {net.name: net.classes.electrical for net in reopened_source.logical.nets},
            {"NET_A": "CLASS_A", "NET_B": "CLASS_A"},
        )
        self.assertEqual(
            reopened_source.constraints.net_classes,
            (m.NetClass("CLASS_A", m.NetClassDomain.ELECTRICAL, "LIMIT_A"),),
        )
        self.assertEqual(
            reopened_source.constraints.csets,
            (
                CSet(
                    "LIMIT_A",
                    "electrical",
                    (ConstraintRule("Maximum_Via_Count", 2),),
                    locked=True,
                ),
            ),
        )

        planned = "\n".join(net_classes_plan(reopened_source))
        self.assertEqual(planned.count('(axlNetClassCreate "CLASS_A" \'electrical)'), 1)
        self.assertEqual(
            planned.count('(axlNetClassAdd pedaNetClass0 (pedaBoardNet "NET_A"))'), 1
        )
        self.assertEqual(
            planned.count('(axlNetClassAdd pedaNetClass0 (pedaBoardNet "NET_B"))'), 1
        )
        self.assertIn(
            "(axlDBAddProp (list pedaNetClass0) "
            '(list (list "ELECTRICAL_CONSTRAINT_SET" "LIMIT_A")))',
            planned,
        )

    def test_native_read_preserves_two_members_of_one_electrical_class(self):
        root = NativeObject("root", Fields((("objType", "design"),)), None)
        net_a = NativeObject("net-a", Fields((("name", "NET_A"), ("objType", "net"))), None)
        net_b = NativeObject("net-b", Fields((("name", "NET_B"), ("objType", "net"))), None)
        net_class = NativeObject(
            "class-a",
            Fields(
                (
                    ("groupMembers", (Foreign("net-a"), Foreign("net-b"))),
                    ("name", "CLASS_A"),
                    ("objType", "group"),
                    ("type", "NETCLASS"),
                )
            ),
            (("ELECTRICAL_CONSTRAINT_SET", "LIMIT_A"),),
        )
        observed = Observation(
            "root",
            ("LAYOUT", "BOARD"),
            (root, net_a, net_b, net_class),
            (),
            (),
            (
                (
                    "board_net_classes",
                    (
                        (
                            "CLASS_A",
                            (("physical", ()), ("spacing", ()), ("electrical", ("NET_A", "NET_B"))),
                        ),
                    ),
                ),
            ),
        )

        classes, memberships = read_net_classes(observed)

        self.assertEqual(
            classes,
            (m.NetClass("CLASS_A", m.NetClassDomain.ELECTRICAL, "LIMIT_A"),),
        )
        self.assertEqual(memberships["NET_A"].electrical, "CLASS_A")
        self.assertEqual(memberships["NET_B"].electrical, "CLASS_A")

    def test_native_read_keeps_two_electrical_class_owners_distinct(self):
        root = NativeObject("root", Fields((("objType", "design"),)), None)
        net_a = NativeObject("net-a", Fields((("name", "NET_A"), ("objType", "net"))), None)
        net_b = NativeObject("net-b", Fields((("name", "NET_B"), ("objType", "net"))), None)
        class_a = NativeObject(
            "class-a",
            Fields(
                (
                    ("groupMembers", (Foreign("net-a"),)),
                    ("name", "CLASS_A"),
                    ("objType", "group"),
                    ("type", "NETCLASS"),
                )
            ),
            (("ELECTRICAL_CONSTRAINT_SET", "LIMIT_A"),),
        )
        class_b = NativeObject(
            "class-b",
            Fields(
                (
                    ("groupMembers", (Foreign("net-b"),)),
                    ("name", "CLASS_B"),
                    ("objType", "group"),
                    ("type", "NETCLASS"),
                )
            ),
            (("ELECTRICAL_CONSTRAINT_SET", "LIMIT_B"),),
        )
        observed = Observation(
            "root",
            ("LAYOUT", "BOARD"),
            (root, net_a, net_b, class_a, class_b),
            (),
            (),
            (
                (
                    "board_net_classes",
                    (
                        (
                            "CLASS_A",
                            (("physical", ()), ("spacing", ()), ("electrical", ("NET_A",))),
                        ),
                        (
                            "CLASS_B",
                            (("physical", ()), ("spacing", ()), ("electrical", ("NET_B",))),
                        ),
                    ),
                ),
            ),
        )

        classes, memberships = read_net_classes(observed)

        self.assertEqual(
            classes,
            (
                m.NetClass("CLASS_A", m.NetClassDomain.ELECTRICAL, "LIMIT_A"),
                m.NetClass("CLASS_B", m.NetClassDomain.ELECTRICAL, "LIMIT_B"),
            ),
        )
        self.assertEqual(memberships["NET_A"].electrical, "CLASS_A")
        self.assertEqual(memberships["NET_B"].electrical, "CLASS_B")

        swapped = replace(
            observed,
            objects=(
                root,
                net_a,
                net_b,
                replace(
                    class_a,
                    properties=(("ELECTRICAL_CONSTRAINT_SET", "LIMIT_B"),),
                ),
                replace(
                    class_b,
                    properties=(("ELECTRICAL_CONSTRAINT_SET", "LIMIT_A"),),
                ),
            ),
        )
        swapped_classes, _ = read_net_classes(swapped)
        self.assertNotEqual(swapped_classes, classes)

    def test_electrical_netclass_candidate_rejects_scope_and_reference_mixups(self):
        authored = self.two_electrical_netclass_candidate()
        with self.assertRaises(PlainEDAError) as wrong_domain_error:
            _ = replace(
                authored,
                constraints=replace(
                    authored.constraints,
                    net_classes=(
                        m.NetClass("CLASS_A", m.NetClassDomain.PHYSICAL),
                        authored.constraints.net_classes[1],
                    ),
                ),
            )
        self.assertEqual(
            wrong_domain_error.exception.diagnostic.code,
            "BOARD_NET_CLASS_DOMAIN_MISMATCH",
        )

        with self.assertRaises(PlainEDAError) as dangling_error:
            replace(
                authored,
                constraints=replace(
                    authored.constraints,
                    net_classes=(
                        m.NetClass("CLASS_A", m.NetClassDomain.ELECTRICAL, "MISSING_LIMIT"),
                        authored.constraints.net_classes[1],
                    ),
                ),
            )
        self.assertEqual(
            dangling_error.exception.diagnostic.code,
            "BOARD_DANGLING_CONSTRAINT_REFERENCE",
        )

        with self.assertRaises(PlainEDAError) as family_error:
            replace(
                authored,
                constraints=replace(
                    authored.constraints,
                    csets=(
                        CSet("LIMIT_A", "physical"),
                        authored.constraints.csets[1],
                    ),
                ),
            )
        self.assertEqual(
            family_error.exception.diagnostic.code,
            "BOARD_DANGLING_CONSTRAINT_REFERENCE",
        )

        with self.assertRaises(PlainEDAError) as class_error:
            replace(
                authored,
                logical=replace(
                    authored.logical,
                    nets=(
                        replace(
                            authored.logical.nets[0],
                            classes=m.NetClassMemberships(electrical="MISSING_CLASS"),
                        ),
                        authored.logical.nets[1],
                    ),
                ),
            )
        self.assertEqual(
            class_error.exception.diagnostic.code,
            "BOARD_DANGLING_NET_CLASS_REFERENCE",
        )

    def test_default_preflight_still_rejects_unlocked_electrical_cset_owner(self):
        authored = self.two_electrical_netclass_candidate()
        unsupported = replace(
            authored,
            constraints=replace(
                authored.constraints,
                csets=(
                    CSet("UNLOCKED", "electrical"),
                    authored.constraints.csets[1],
                ),
                net_classes=(
                    m.NetClass("CLASS_A", m.NetClassDomain.ELECTRICAL, "UNLOCKED"),
                    authored.constraints.net_classes[1],
                ),
            ),
        )

        with self.assertRaises(PlainEDAError) as caught:
            preflight(unsupported)

        self.assertEqual(
            caught.exception.diagnostic.code,
            "BOARD_ELECTRICAL_NET_CLASS_PROFILE_UNSUPPORTED",
        )

    def test_preflight_admits_general_direct_electrical_netclass_owners(self):
        preflight(self.one_electrical_netclass_proven_profile())
        preflight(self.one_electrical_netclass_two_net_candidate())
        preflight(self.two_electrical_netclass_candidate())

        one_class_without_cset = replace(
            self.one_electrical_netclass_proven_profile(),
            constraints=m.BoardConstraints(
                net_classes=(m.NetClass("CLASS_A", m.NetClassDomain.ELECTRICAL),)
            ),
        )
        two_classes_with_empty_member_set = replace(
            self.two_electrical_netclass_candidate(),
            logical=m.BoardLogical(
                nets=(
                    m.Net("NET_A", classes=m.NetClassMemberships(electrical="CLASS_A")),
                    m.Net("NET_B"),
                )
            ),
        )
        unassigned_electrical_cset = replace(
            self.one_electrical_netclass_proven_profile(),
            constraints=replace(
                self.one_electrical_netclass_proven_profile().constraints,
                csets=(
                    *self.one_electrical_netclass_proven_profile().constraints.csets,
                    CSet(
                        "UNASSIGNED",
                        "electrical",
                        (ConstraintRule("Maximum_Via_Count", 4),),
                        locked=True,
                    ),
                ),
            ),
        )
        third_class = self.two_electrical_netclass_candidate()
        three_classes = replace(
            third_class,
            logical=replace(
                third_class.logical,
                nets=(
                    m.Net("NET_A", classes=m.NetClassMemberships(electrical="CLASS_A")),
                    m.Net("NET_A2", classes=m.NetClassMemberships(electrical="CLASS_A")),
                    m.Net("NET_B", classes=m.NetClassMemberships(electrical="CLASS_B")),
                    m.Net("NET_C", classes=m.NetClassMemberships(electrical="CLASS_C")),
                    m.Net("NET_C2", classes=m.NetClassMemberships(electrical="CLASS_C")),
                ),
            ),
            constraints=replace(
                third_class.constraints,
                csets=(
                    *third_class.constraints.csets,
                    CSet(
                        "LIMIT_C",
                        "electrical",
                        (ConstraintRule("Maximum_Via_Count", 8),),
                        locked=True,
                    ),
                ),
                net_classes=(
                    *third_class.constraints.net_classes,
                    m.NetClass("CLASS_C", m.NetClassDomain.ELECTRICAL, "LIMIT_C"),
                ),
            ),
        )
        reused_cset_owner = replace(
            self.two_electrical_netclass_candidate(),
            constraints=replace(
                self.two_electrical_netclass_candidate().constraints,
                net_classes=(
                    m.NetClass("CLASS_A", m.NetClassDomain.ELECTRICAL, "LIMIT_A"),
                    m.NetClass("CLASS_B", m.NetClassDomain.ELECTRICAL, "LIMIT_A"),
                ),
            ),
        )
        one_class_uncharacterized_value = replace(
            self.one_electrical_netclass_proven_profile(),
            constraints=replace(
                self.one_electrical_netclass_proven_profile().constraints,
                csets=(
                    CSet(
                        "LIMIT_A",
                        "electrical",
                        (ConstraintRule("Maximum_Via_Count", 3),),
                        locked=True,
                    ),
                ),
            ),
        )
        two_classes_uncharacterized_values = replace(
            self.two_electrical_netclass_candidate(),
            constraints=replace(
                self.two_electrical_netclass_candidate().constraints,
                csets=(
                    CSet(
                        "LIMIT_A",
                        "electrical",
                        (ConstraintRule("Maximum_Via_Count", 2),),
                        locked=True,
                    ),
                    CSet(
                        "LIMIT_B",
                        "electrical",
                        (ConstraintRule("Maximum_Via_Count", 2),),
                        locked=True,
                    ),
                ),
            ),
        )
        mixed_domains = replace(
            self.two_electrical_netclass_candidate(),
            logical=m.BoardLogical(
                nets=(
                    m.Net("NET_A", classes=m.NetClassMemberships(electrical="CLASS_A")),
                    m.Net("NET_B", classes=m.NetClassMemberships(physical="CLASS_B")),
                )
            ),
            constraints=replace(
                self.two_electrical_netclass_candidate().constraints,
                csets=(
                    self.two_electrical_netclass_candidate().constraints.csets[0],
                    CSet("LIMIT_B", "physical", (ConstraintRule("width_min", D("0.2")),)),
                ),
                net_classes=(
                    m.NetClass("CLASS_A", m.NetClassDomain.ELECTRICAL, "LIMIT_A"),
                    m.NetClass("CLASS_B", m.NetClassDomain.PHYSICAL, "LIMIT_B"),
                ),
            ),
        )
        direct_and_class_owners = replace(
            self.two_electrical_netclass_candidate(),
            logical=m.BoardLogical(
                nets=(
                    replace(
                        self.two_electrical_netclass_candidate().logical.nets[0],
                        csets=m.NetCSetAssignments(electrical="DIRECT_LIMIT"),
                    ),
                    self.two_electrical_netclass_candidate().logical.nets[1],
                )
            ),
            constraints=replace(
                self.two_electrical_netclass_candidate().constraints,
                csets=(
                    *self.two_electrical_netclass_candidate().constraints.csets,
                    CSet(
                        "DIRECT_LIMIT",
                        "electrical",
                        (ConstraintRule("Maximum_Via_Count", 4),),
                        locked=True,
                    ),
                ),
            ),
        )

        rejected = (
            one_class_without_cset,
            two_classes_with_empty_member_set,
            unassigned_electrical_cset,
            reused_cset_owner,
            direct_and_class_owners,
        )
        for value in rejected:
            with self.subTest(value=value.constraints.net_classes):
                with self.assertRaises(PlainEDAError) as caught:
                    preflight(value)
                self.assertEqual(
                    caught.exception.diagnostic.code,
                    "BOARD_ELECTRICAL_NET_CLASS_PROFILE_UNSUPPORTED",
                )

        preflight(three_classes)
        preflight(one_class_uncharacterized_value)
        preflight(two_classes_uncharacterized_values)
        preflight(mixed_domains)
        with self.assertRaises(PlainEDAError) as noninteger_error:
            replace(
                self.one_electrical_netclass_proven_profile(),
                constraints=replace(
                    self.one_electrical_netclass_proven_profile().constraints,
                    csets=(
                        CSet(
                            "LIMIT_A",
                            "electrical",
                            (ConstraintRule("Maximum_Via_Count", D("2.5")),),
                            locked=True,
                        ),
                    ),
                ),
            )
        self.assertEqual(noninteger_error.exception.diagnostic.code, "INVALID_RULE_TYPE")

    def test_direct_engine_build_rejects_uncharacterized_electrical_class_before_native_run(self):
        authored = replace(
            self.one_electrical_netclass_proven_profile(),
            constraints=m.BoardConstraints(
                net_classes=(m.NetClass("CLASS_A", m.NetClassDomain.ELECTRICAL),)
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
            self.assertEqual(
                caught.exception.diagnostic.code,
                "BOARD_ELECTRICAL_NET_CLASS_PROFILE_UNSUPPORTED",
            )
            self.assertFalse(destination.exists())
            self.assertFalse(state.exists())
            self.assertEqual(content_digest(source.parent), source_digest)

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

    def test_preflight_admits_mixed_domains_with_disjoint_physical_spacing_and_electrical_classes(
        self,
    ):
        """Mixed domains with disjoint classes across physical, spacing, electrical are admitted."""
        base = from_data(blank(unit="mm", accuracy=4))
        # 1. Electrical + Physical
        elec_and_phys = replace(
            base,
            logical=m.BoardLogical(
                nets=(
                    m.Net("NET_E", classes=m.NetClassMemberships(electrical="ELEC_CLASS")),
                    m.Net("NET_P", classes=m.NetClassMemberships(physical="PHYS_CLASS")),
                )
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        "LIMIT_E",
                        "electrical",
                        (ConstraintRule("Maximum_Via_Count", 2),),
                        locked=True,
                    ),
                    CSet(
                        "LIMIT_P",
                        "physical",
                        (ConstraintRule("width_min", D("0.2")),),
                    ),
                ),
                net_classes=(
                    m.NetClass("ELEC_CLASS", m.NetClassDomain.ELECTRICAL, "LIMIT_E"),
                    m.NetClass("PHYS_CLASS", m.NetClassDomain.PHYSICAL, "LIMIT_P"),
                ),
            ),
        )
        preflight(elec_and_phys)
        _require_supported_electrical_netclass_profile(elec_and_phys)

        # 2. Electrical + Spacing
        elec_and_spacing = replace(
            base,
            logical=m.BoardLogical(
                nets=(
                    m.Net("NET_E", classes=m.NetClassMemberships(electrical="ELEC_CLASS")),
                    m.Net("NET_S", classes=m.NetClassMemberships(spacing="SPACE_CLASS")),
                )
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        "LIMIT_E",
                        "electrical",
                        (ConstraintRule("Maximum_Via_Count", 2),),
                        locked=True,
                    ),
                    CSet(
                        "LIMIT_S",
                        "spacing",
                        (ConstraintRule("shape_shape", D("0.3")),),
                    ),
                ),
                net_classes=(
                    m.NetClass("ELEC_CLASS", m.NetClassDomain.ELECTRICAL, "LIMIT_E"),
                    m.NetClass("SPACE_CLASS", m.NetClassDomain.SPACING, "LIMIT_S"),
                ),
            ),
        )
        preflight(elec_and_spacing)
        _require_supported_electrical_netclass_profile(elec_and_spacing)

        # 3. Tri-domain: Electrical + Physical + Spacing
        tri_domain = replace(
            base,
            logical=m.BoardLogical(
                nets=(
                    m.Net("NET_E", classes=m.NetClassMemberships(electrical="ELEC_CLASS")),
                    m.Net("NET_P", classes=m.NetClassMemberships(physical="PHYS_CLASS")),
                    m.Net("NET_S", classes=m.NetClassMemberships(spacing="SPACE_CLASS")),
                )
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        "LIMIT_E",
                        "electrical",
                        (ConstraintRule("Maximum_Via_Count", 2),),
                        locked=True,
                    ),
                    CSet(
                        "LIMIT_P",
                        "physical",
                        (ConstraintRule("width_min", D("0.2")),),
                    ),
                    CSet(
                        "LIMIT_S",
                        "spacing",
                        (ConstraintRule("shape_shape", D("0.3")),),
                    ),
                ),
                net_classes=(
                    m.NetClass("ELEC_CLASS", m.NetClassDomain.ELECTRICAL, "LIMIT_E"),
                    m.NetClass("PHYS_CLASS", m.NetClassDomain.PHYSICAL, "LIMIT_P"),
                    m.NetClass("SPACE_CLASS", m.NetClassDomain.SPACING, "LIMIT_S"),
                ),
            ),
        )
        preflight(tri_domain)
        _require_supported_electrical_netclass_profile(tri_domain)

        # 4. Same net belonging to disjoint classes across all three domains
        coexisting_single_net = replace(
            base,
            logical=m.BoardLogical(
                nets=(
                    m.Net(
                        "NET_SHARED",
                        classes=m.NetClassMemberships(
                            electrical="ELEC_CLASS",
                            physical="PHYS_CLASS",
                            spacing="SPACE_CLASS",
                        ),
                    ),
                )
            ),
            constraints=tri_domain.constraints,
        )
        preflight(coexisting_single_net)
        _require_supported_electrical_netclass_profile(coexisting_single_net)

        # 5. Native plan contains creations for all classes
        plan_code = "\n".join(net_classes_plan(tri_domain))
        self.assertIn('(axlNetClassCreate "ELEC_CLASS" \'electrical)', plan_code)
        self.assertIn('(axlNetClassCreate "PHYS_CLASS" \'physical)', plan_code)
        self.assertIn('(axlNetClassCreate "SPACE_CLASS" \'spacing)', plan_code)

    def test_mixed_domain_netclasses_reject_duplicate_class_names_across_domains(self):
        """Duplicate class names across domains are rejected with actionable diagnostics."""
        base = from_data(blank(unit="mm", accuracy=4))
        # Rejected at Board validation level:
        with self.assertRaises(PlainEDAError) as duplicate_key_error:
            _ = replace(
                base,
                constraints=m.BoardConstraints(
                    csets=(
                        CSet(
                            "LIMIT_A",
                            "electrical",
                            (ConstraintRule("Maximum_Via_Count", 2),),
                            locked=True,
                        ),
                        CSet(
                            "LIMIT_B",
                            "physical",
                            (ConstraintRule("width_min", D("0.2")),),
                        ),
                    ),
                    net_classes=(
                        m.NetClass("SHARED_NAME", m.NetClassDomain.ELECTRICAL, "LIMIT_A"),
                        m.NetClass("SHARED_NAME", m.NetClassDomain.PHYSICAL, "LIMIT_B"),
                    ),
                ),
            )
        self.assertEqual(
            duplicate_key_error.exception.diagnostic.code,
            "BOARD_DUPLICATE_KEY",
        )
        self.assertIn("NetClass", duplicate_key_error.exception.diagnostic.message)

        # Also verified directly against _require_supported_electrical_netclass_profile
        bypassed_board = object.__new__(m.Board)
        object.__setattr__(bypassed_board, "units", base.units)
        object.__setattr__(
            bypassed_board,
            "constraints",
            m.BoardConstraints(
                csets=(
                    CSet(
                        "LIMIT_A",
                        "electrical",
                        (ConstraintRule("Maximum_Via_Count", 2),),
                        locked=True,
                    ),
                ),
                net_classes=(
                    m.NetClass("SHARED_NAME", m.NetClassDomain.ELECTRICAL, "LIMIT_A"),
                    m.NetClass("SHARED_NAME", m.NetClassDomain.PHYSICAL, "LIMIT_A"),
                ),
            ),
        )
        object.__setattr__(
            bypassed_board,
            "logical",
            m.BoardLogical(
                nets=(
                    m.Net("NET_A", classes=m.NetClassMemberships(electrical="SHARED_NAME")),
                )
            ),
        )
        with self.assertRaises(PlainEDAError) as profile_error:
            _require_supported_electrical_netclass_profile(bypassed_board)
        self.assertEqual(
            profile_error.exception.diagnostic.code,
            "BOARD_ELECTRICAL_NET_CLASS_PROFILE_UNSUPPORTED",
        )
        self.assertIn(
            "constraints.net_classes=duplicate_name", profile_error.exception.diagnostic.location
        )

    def test_mixed_domain_netclasses_reject_electrical_class_under_physical_or_spacing_slot(
        self,
    ):
        """A net assigned to an electrical class under physical or spacing slot is rejected."""
        base = from_data(blank(unit="mm", accuracy=4))
        # 1. Electrical class under physical slot (caught by Board validation)
        with self.assertRaises(PlainEDAError) as caught_phys:
            _ = replace(
                base,
                logical=m.BoardLogical(
                    nets=(
                        m.Net("NET_A", classes=m.NetClassMemberships(physical="ELEC_CLASS")),
                    )
                ),
                constraints=m.BoardConstraints(
                    csets=(
                        CSet(
                            "LIMIT_E",
                            "electrical",
                            (ConstraintRule("Maximum_Via_Count", 2),),
                            locked=True,
                        ),
                    ),
                    net_classes=(
                        m.NetClass("ELEC_CLASS", m.NetClassDomain.ELECTRICAL, "LIMIT_E"),
                    ),
                ),
            )
        self.assertEqual(caught_phys.exception.diagnostic.code, "BOARD_NET_CLASS_DOMAIN_MISMATCH")
        self.assertIn("classes.physical", caught_phys.exception.diagnostic.location)

        # 2. Electrical class under spacing slot (caught by Board validation)
        with self.assertRaises(PlainEDAError) as caught_space:
            _ = replace(
                base,
                logical=m.BoardLogical(
                    nets=(
                        m.Net("NET_A", classes=m.NetClassMemberships(spacing="ELEC_CLASS")),
                    )
                ),
                constraints=m.BoardConstraints(
                    csets=(
                        CSet(
                            "LIMIT_E",
                            "electrical",
                            (ConstraintRule("Maximum_Via_Count", 2),),
                            locked=True,
                        ),
                    ),
                    net_classes=(
                        m.NetClass("ELEC_CLASS", m.NetClassDomain.ELECTRICAL, "LIMIT_E"),
                    ),
                ),
            )
        self.assertEqual(caught_space.exception.diagnostic.code, "BOARD_NET_CLASS_DOMAIN_MISMATCH")
        self.assertIn("classes.spacing", caught_space.exception.diagnostic.location)

        # 3. Direct verification of electrical profile for slot mismatches
        bypassed_phys = object.__new__(m.Board)
        object.__setattr__(bypassed_phys, "units", base.units)
        object.__setattr__(
            bypassed_phys,
            "constraints",
            m.BoardConstraints(
                csets=(
                    CSet(
                        "LIMIT_E",
                        "electrical",
                        (ConstraintRule("Maximum_Via_Count", 2),),
                        locked=True,
                    ),
                ),
                net_classes=(
                    m.NetClass("ELEC_CLASS", m.NetClassDomain.ELECTRICAL, "LIMIT_E"),
                ),
            ),
        )
        object.__setattr__(
            bypassed_phys,
            "logical",
            m.BoardLogical(
                nets=(
                    m.Net(
                        "NET_A",
                        classes=m.NetClassMemberships(
                            electrical="ELEC_CLASS",
                            physical="ELEC_CLASS",
                        ),
                    ),
                )
            ),
        )
        with self.assertRaises(PlainEDAError) as caught_phys_profile:
            _require_supported_electrical_netclass_profile(bypassed_phys)
        self.assertEqual(
            caught_phys_profile.exception.diagnostic.code,
            "BOARD_ELECTRICAL_NET_CLASS_PROFILE_UNSUPPORTED",
        )
        self.assertIn(
            "logical.nets[NET_A].classes.physical=ELEC_CLASS",
            caught_phys_profile.exception.diagnostic.location,
        )

        bypassed_space = object.__new__(m.Board)
        object.__setattr__(bypassed_space, "units", base.units)
        object.__setattr__(bypassed_space, "constraints", bypassed_phys.constraints)
        object.__setattr__(
            bypassed_space,
            "logical",
            m.BoardLogical(
                nets=(
                    m.Net(
                        "NET_A",
                        classes=m.NetClassMemberships(
                            electrical="ELEC_CLASS",
                            spacing="ELEC_CLASS",
                        ),
                    ),
                )
            ),
        )
        with self.assertRaises(PlainEDAError) as caught_space_profile:
            _require_supported_electrical_netclass_profile(bypassed_space)
        self.assertEqual(
            caught_space_profile.exception.diagnostic.code,
            "BOARD_ELECTRICAL_NET_CLASS_PROFILE_UNSUPPORTED",
        )
        self.assertIn(
            "logical.nets[NET_A].classes.spacing=ELEC_CLASS",
            caught_space_profile.exception.diagnostic.location,
        )

    def test_mixed_domain_netclasses_still_enforce_electrical_class_requirements(self):
        """Mixed domain boards still strictly enforce electrical profile constraints."""
        authored = self.two_electrical_netclass_candidate()
        # Add a physical class to the two electrical classes
        mixed_base = replace(
            authored,
            logical=m.BoardLogical(
                nets=(
                    *authored.logical.nets,
                    m.Net("NET_P", classes=m.NetClassMemberships(physical="CLASS_P")),
                )
            ),
            constraints=replace(
                authored.constraints,
                csets=(
                    *authored.constraints.csets,
                    CSet("LIMIT_P", "physical", (ConstraintRule("width_min", D("0.2")),)),
                ),
                net_classes=(
                    *authored.constraints.net_classes,
                    m.NetClass("CLASS_P", m.NetClassDomain.PHYSICAL, "LIMIT_P"),
                ),
            ),
        )
        preflight(mixed_base)

        # 1. Empty electrical member set in mixed domain
        empty_elec = replace(
            mixed_base,
            logical=m.BoardLogical(
                nets=(
                    m.Net("NET_A", classes=m.NetClassMemberships(electrical="CLASS_A")),
                    m.Net("NET_P", classes=m.NetClassMemberships(physical="CLASS_P")),
                )
            ),
        )
        with self.assertRaises(PlainEDAError) as caught_empty:
            preflight(empty_elec)
        self.assertEqual(
            caught_empty.exception.diagnostic.code,
            "BOARD_ELECTRICAL_NET_CLASS_PROFILE_UNSUPPORTED",
        )
        self.assertIn("empty_class", caught_empty.exception.diagnostic.location)

        # 2. Direct electrical CSet coexisting with class in mixed domain
        direct_elec = replace(
            mixed_base,
            logical=m.BoardLogical(
                nets=(
                    replace(
                        mixed_base.logical.nets[0],
                        csets=m.NetCSetAssignments(electrical="LIMIT_A"),
                    ),
                    *mixed_base.logical.nets[1:],
                )
            ),
        )
        with self.assertRaises(PlainEDAError) as caught_direct:
            preflight(direct_elec)
        self.assertEqual(
            caught_direct.exception.diagnostic.code,
            "BOARD_ELECTRICAL_NET_CLASS_PROFILE_UNSUPPORTED",
        )
        self.assertIn(
            "direct_and_class_owners_coexist", caught_direct.exception.diagnostic.location
        )

        # 3. Unlocked electrical CSet in mixed domain
        unlocked_elec = replace(
            mixed_base,
            constraints=replace(
                mixed_base.constraints,
                csets=(
                    CSet(
                        "LIMIT_A",
                        "electrical",
                        (ConstraintRule("Maximum_Via_Count", 2),),
                        locked=False,
                    ),
                    mixed_base.constraints.csets[1],
                    mixed_base.constraints.csets[2],
                ),
            ),
        )
        with self.assertRaises(PlainEDAError) as caught_unlocked:
            preflight(unlocked_elec)
        self.assertEqual(
            caught_unlocked.exception.diagnostic.code,
            "BOARD_ELECTRICAL_NET_CLASS_PROFILE_UNSUPPORTED",
        )
        self.assertIn("requires_locked_owner", caught_unlocked.exception.diagnostic.location)


if __name__ == "__main__":
    unittest.main()
