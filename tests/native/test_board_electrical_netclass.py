"""Direct Electrical NetClass membership survives independent reopen and source-only G2."""

import os
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from plaineda.board import engine
from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.source import blank, from_data, load, write_source
from plaineda.core.constraints import ConstraintRule, CSet
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.runtime import Runtime
from tests.native.test_board import retire


def _electrical_netclass_board() -> m.Board:
    base = from_data(blank(unit="mm", accuracy=4))
    return replace(
        base,
        logical=m.BoardLogical(
            nets=(
                m.Net(
                    "NET_A",
                    classes=m.NetClassMemberships(electrical="SIGNALS"),
                ),
            )
        ),
        constraints=m.BoardConstraints(
            csets=(
                CSet(
                    "SIGNAL_TIMING",
                    "electrical",
                    (ConstraintRule("Maximum_Via_Count", 2),),
                    locked=True,
                ),
            ),
            net_classes=(
                m.NetClass("SIGNALS", m.NetClassDomain.ELECTRICAL, "SIGNAL_TIMING"),
            ),
        ),
    )


def _one_electrical_netclass_two_net_board() -> m.Board:
    """One directly populated Electrical class owns two named Nets."""
    base = from_data(blank(unit="mm", accuracy=4))
    return replace(
        base,
        logical=m.BoardLogical(
            nets=(
                m.Net("NET_A", classes=m.NetClassMemberships(electrical="SIGNALS")),
                m.Net("NET_B", classes=m.NetClassMemberships(electrical="SIGNALS")),
            )
        ),
        constraints=m.BoardConstraints(
            csets=(
                CSet(
                    "SIGNAL_TIMING",
                    "electrical",
                    (ConstraintRule("Maximum_Via_Count", 2),),
                    locked=True,
                ),
            ),
            net_classes=(m.NetClass("SIGNALS", m.NetClassDomain.ELECTRICAL, "SIGNAL_TIMING"),),
        ),
    )


def _two_electrical_netclass_candidate() -> m.Board:
    """Exact Task179 discriminator: two direct members and two class CSet owners."""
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


def _three_electrical_netclasses_with_multiple_members() -> m.Board:
    """Distinguish generic class/member cardinality and per-class CSet values."""
    base = from_data(blank(unit="mm", accuracy=4))
    return replace(
        base,
        logical=m.BoardLogical(
            nets=(
                m.Net("NET_A", classes=m.NetClassMemberships(electrical="CLASS_A")),
                m.Net("NET_A2", classes=m.NetClassMemberships(electrical="CLASS_A")),
                m.Net("NET_A3", classes=m.NetClassMemberships(electrical="CLASS_A")),
                m.Net("NET_B", classes=m.NetClassMemberships(electrical="CLASS_B")),
                m.Net("NET_B2", classes=m.NetClassMemberships(electrical="CLASS_B")),
                m.Net("NET_C", classes=m.NetClassMemberships(electrical="CLASS_C")),
            )
        ),
        constraints=m.BoardConstraints(
            csets=(
                CSet(
                    "LIMIT_A", "electrical", (ConstraintRule("Maximum_Via_Count", 4),), locked=True
                ),
                CSet(
                    "LIMIT_B", "electrical", (ConstraintRule("Maximum_Via_Count", 7),), locked=True
                ),
                CSet(
                    "LIMIT_C", "electrical", (ConstraintRule("Maximum_Via_Count", 11),), locked=True
                ),
            ),
            net_classes=(
                m.NetClass("CLASS_A", m.NetClassDomain.ELECTRICAL, "LIMIT_A"),
                m.NetClass("CLASS_B", m.NetClassDomain.ELECTRICAL, "LIMIT_B"),
                m.NetClass("CLASS_C", m.NetClassDomain.ELECTRICAL, "LIMIT_C"),
            ),
        ),
    )


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardElectricalNetClassTests(unittest.TestCase):
    def test_three_electrical_netclasses_and_six_direct_nets_survive_generation_two(self):
        configured_root = os.environ.get("PLAINEDA_TASK179_CONSTRAINT_EVIDENCE_ROOT")
        if configured_root is None:
            configured_root = os.environ.get(
                "PLAINEDA_NATIVE_TEST_ROOT", str(ROOT / ".plaineda/native-tests")
            )
        root = Path(configured_root) / "task179-three-electrical-netclasses" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Task179 three Electrical NetClasses/six Nets evidence: {root}", flush=True)
        authored = _three_electrical_netclasses_with_multiple_members()
        source = write_source(authored, root / "authored/board.toml")
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)

        expected_classes = (
            m.NetClass("CLASS_A", m.NetClassDomain.ELECTRICAL, "LIMIT_A"),
            m.NetClass("CLASS_B", m.NetClassDomain.ELECTRICAL, "LIMIT_B"),
            m.NetClass("CLASS_C", m.NetClassDomain.ELECTRICAL, "LIMIT_C"),
        )
        expected_csets = (
            CSet(
                "LIMIT_A", "electrical", (ConstraintRule("Maximum_Via_Count", 4),), locked=True
            ),
            CSet(
                "LIMIT_B", "electrical", (ConstraintRule("Maximum_Via_Count", 7),), locked=True
            ),
            CSet(
                "LIMIT_C", "electrical", (ConstraintRule("Maximum_Via_Count", 11),), locked=True
            ),
        )
        expected_membership = {
            "NET_A": "CLASS_A",
            "NET_A2": "CLASS_A",
            "NET_A3": "CLASS_A",
            "NET_B": "CLASS_B",
            "NET_B2": "CLASS_B",
            "NET_C": "CLASS_C",
        }

        def assert_native_state(path: Path, label: str) -> None:
            reopened = port.observe_reopened(path, root / f"{label}-reopen")
            self.assertEqual(reopened.unknowns, ())
            self.assertEqual(reopened.board.constraints.net_classes, expected_classes)
            self.assertEqual(reopened.board.constraints.csets, expected_csets)
            self.assertEqual(
                {net.name: net.classes.electrical for net in reopened.board.logical.nets},
                expected_membership,
            )
            self.assertEqual(compare(authored, reopened.board), ())

        first = engine.build(source, root / "first.brd", root / "state", port)
        assert_native_state(first, "generation-one")
        extracted = engine.extract(first, root / "generation-one-source", root / "state", port)
        self.assertEqual(compare(authored, load(extracted).value), ())

        retire(root, first, "retired-first.brd")
        retire(root, source.parent, "retired-authored")
        second = engine.build(extracted, root / "second.brd", root / "state", port)
        assert_native_state(second, "generation-two")
        repeated = engine.extract(second, root / "generation-two-source", root / "state", port)
        self.assertEqual(compare(authored, load(repeated).value), ())

    def test_one_electrical_netclass_with_two_direct_nets_survives_generation_two(self):
        configured_root = os.environ.get("PLAINEDA_TASK179_CONSTRAINT_EVIDENCE_ROOT")
        if configured_root is None:
            configured_root = os.environ.get(
                "PLAINEDA_NATIVE_TEST_ROOT", str(ROOT / ".plaineda/native-tests")
            )
        root = Path(configured_root) / "task179-one-electrical-netclass-two-nets" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Task179 one Electrical NetClass/two Nets evidence: {root}", flush=True)
        authored = _one_electrical_netclass_two_net_board()
        source = write_source(authored, root / "authored/board.toml")
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)

        def assert_native_state(path: Path, label: str) -> None:
            reopened = port.observe_reopened(path, root / f"{label}-reopen")
            self.assertEqual(reopened.unknowns, ())
            self.assertEqual(
                reopened.board.constraints.net_classes,
                (m.NetClass("SIGNALS", m.NetClassDomain.ELECTRICAL, "SIGNAL_TIMING"),),
            )
            self.assertEqual(
                reopened.board.constraints.csets,
                (
                    CSet(
                        "SIGNAL_TIMING",
                        "electrical",
                        (ConstraintRule("Maximum_Via_Count", 2),),
                        locked=True,
                    ),
                ),
            )
            self.assertEqual(
                {net.name: net.classes.electrical for net in reopened.board.logical.nets},
                {"NET_A": "SIGNALS", "NET_B": "SIGNALS"},
            )
            self.assertEqual(compare(authored, reopened.board), ())

        first = engine.build(source, root / "first.brd", root / "state", port)
        assert_native_state(first, "generation-one")
        extracted = engine.extract(first, root / "generation-one-source", root / "state", port)
        self.assertEqual(compare(authored, load(extracted).value), ())

        retire(root, first, "retired-first.brd")
        retire(root, source.parent, "retired-authored")
        second = engine.build(extracted, root / "second.brd", root / "state", port)
        assert_native_state(second, "generation-two")
        repeated = engine.extract(second, root / "generation-two-source", root / "state", port)
        self.assertEqual(compare(authored, load(repeated).value), ())

    def test_direct_electrical_netclass_membership_survives_generation_two(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Board Electrical NetClass evidence: {root}", flush=True)
        authored = _electrical_netclass_board()
        source = write_source(authored, root / "authored/board.toml")
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)

        def assert_native_membership(path: Path, label: str) -> None:
            reopened = port.observe_reopened(path, root / f"{label}-reopen")
            self.assertEqual(reopened.unknowns, ())
            self.assertEqual(
                reopened.board.constraints.net_classes,
                (m.NetClass("SIGNALS", m.NetClassDomain.ELECTRICAL, "SIGNAL_TIMING"),),
            )
            self.assertEqual(
                reopened.board.constraints.csets,
                (
                    CSet(
                        "SIGNAL_TIMING",
                        "electrical",
                        (ConstraintRule("Maximum_Via_Count", 2),),
                        locked=True,
                    ),
                ),
            )
            self.assertEqual(
                reopened.board.logical.nets[0].classes.electrical,
                "SIGNALS",
            )
            self.assertEqual(compare(authored, reopened.board), ())

        first = engine.build(source, root / "first.brd", root / "state", port)
        assert_native_membership(first, "generation-one")
        extracted = engine.extract(first, root / "generation-one-source", root / "state", port)
        self.assertEqual(compare(authored, load(extracted).value), ())

        retire(root, first, "retired-first.brd")
        retire(root, source.parent, "retired-authored")
        second = engine.build(extracted, root / "second.brd", root / "state", port)
        assert_native_membership(second, "generation-two")
        repeated = engine.extract(second, root / "generation-two-source", root / "state", port)
        self.assertEqual(compare(authored, load(repeated).value), ())

    def test_two_electrical_netclasses_keep_distinct_csets_through_source_only_generation_two(self):
        configured_root = os.environ.get("PLAINEDA_TASK179_CONSTRAINT_EVIDENCE_ROOT")
        if configured_root is None:
            configured_root = os.environ.get(
                "PLAINEDA_NATIVE_TEST_ROOT", str(ROOT / ".plaineda/native-tests")
            )
        root = Path(configured_root) / "task179-two-electrical-netclasses" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Task179 two Electrical NetClass evidence: {root}", flush=True)
        authored = _two_electrical_netclass_candidate()
        source = write_source(authored, root / "authored/board.toml")
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)

        def assert_native_state(path: Path, label: str) -> None:
            reopened = port.observe_reopened(path, root / f"{label}-reopen")
            self.assertEqual(reopened.unknowns, ())
            self.assertEqual(
                reopened.board.constraints.net_classes,
                (
                    m.NetClass("CLASS_A", m.NetClassDomain.ELECTRICAL, "LIMIT_A"),
                    m.NetClass("CLASS_B", m.NetClassDomain.ELECTRICAL, "LIMIT_B"),
                ),
            )
            self.assertEqual(
                reopened.board.constraints.csets,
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
            membership = {
                net.name: net.classes.electrical for net in reopened.board.logical.nets
            }
            self.assertEqual(membership, {"NET_A": "CLASS_A", "NET_B": "CLASS_B"})
            self.assertEqual(compare(authored, reopened.board), ())

        first = engine.build(source, root / "first.brd", root / "state", port)
        assert_native_state(first, "generation-one")
        extracted = engine.extract(
            first, root / "generation-one-source", root / "state", port
        )
        self.assertEqual(compare(authored, load(extracted).value), ())

        retire(root, first, "retired-first.brd")
        retire(root, source.parent, "retired-authored")
        second = engine.build(extracted, root / "second.brd", root / "state", port)
        assert_native_state(second, "generation-two")
        repeated = engine.extract(
            second, root / "generation-two-source", root / "state", port
        )
        self.assertEqual(compare(authored, load(repeated).value), ())


if __name__ == "__main__":
    unittest.main()
