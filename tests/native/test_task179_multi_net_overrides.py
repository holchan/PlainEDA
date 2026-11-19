import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal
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
from plaineda.core.transactions import content_digest
from plaineda.native.allegro.board.observation import observe
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.runtime import Runtime
from tests.native.test_board import retire
from tests.native.test_task179_rel1_017_probe import design_value, net_observation, property_rows


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class Task179MultiNetOverrideTests(unittest.TestCase):
    def test_three_net_minimum_width_overrides_reopen_extract_source_only_generation_two(self):
        """Exercise per-Net width ownership beyond the former two-owner cap."""
        configured_root = Path(
            os.environ.get("PLAINEDA_NATIVE_TEST_ROOT", str(ROOT / ".plaineda/native-tests"))
        )
        root = configured_root / f"task179-three-net-width-overrides-{uuid4()}"
        root.mkdir(parents=True)
        names_and_values = (
            ("NET_A", Decimal("0.2")),
            ("NET_B", Decimal("0.35")),
            ("NET_C", Decimal("0.4")),
        )
        authored = replace(
            from_data(blank(unit="mm", accuracy=4)),
            logical=m.BoardLogical(
                nets=tuple(
                    m.Net(name, classes=m.NetClassMemberships(physical="POWER_RAILS"))
                    for name, _ in names_and_values
                )
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        "CLASS_POWER",
                        "physical",
                        (ConstraintRule("width_min", Decimal("0.2")),),
                    ),
                ),
                net_classes=(
                    m.NetClass("POWER_RAILS", m.NetClassDomain.PHYSICAL, "CLASS_POWER"),
                ),
                overrides=tuple(
                    m.ConstraintOverride(
                        m.Target(net=name),
                        m.ConstraintValues(minimum_width=value),
                        m.ConstraintFamily.PHYSICAL,
                    )
                    for name, value in names_and_values
                ),
            ),
        )
        source = write_source(authored, root / "authored" / "board.toml")
        source_guard = content_digest(source.parent)
        runtime = Runtime.discover(timeout=240)
        self.assertEqual(runtime.release, "25.1")
        print(
            f"Task179 three-Net local minimum-width overrides: Allegro {runtime.release} S010; "
            f"{runtime.product}; {root}",
            flush=True,
        )
        port = AllegroBoardPort(runtime)

        def assert_native_widths(board_path: Path, label: str) -> None:
            observed = observe(board_path, root / label, runtime)
            for name, expected in names_and_values:
                net = net_observation(observed, name)
                rows = property_rows(net, "MIN_LINE_WIDTH")
                self.assertEqual(len(rows), 1, name)
                self.assertEqual(design_value(rows[0]), expected, name)

        first = engine.build(source, root / "first.brd", root / "first-state", port)
        assert_native_widths(first, "first-independent-reopen")
        generation_one = engine.extract(first, root / "generation-one", root / "first-state", port)
        first_source = load(generation_one).value
        self.assertEqual(first_source.constraints.overrides, authored.constraints.overrides)
        self.assertEqual(compare(authored, first_source), ())
        self.assertEqual(content_digest(source.parent), source_guard)

        retire(root, first, "retired-first.brd")
        retire(root, source.parent, "retired-authored")
        second = engine.build(generation_one, root / "second.brd", root / "second-state", port)
        assert_native_widths(second, "second-independent-reopen")
        generation_two = engine.extract(
            second, root / "generation-two", root / "second-state", port
        )
        second_source = load(generation_two).value
        self.assertEqual(second_source.constraints.overrides, authored.constraints.overrides)
        self.assertEqual(compare(authored, second_source), ())


if __name__ == "__main__":
    unittest.main()
