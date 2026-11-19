"""Extract an explicit Net minimum-width override equal to its inherited value."""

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
from plaineda.native.allegro.observation import NativeObject
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime


def named_net(observed, name: str) -> NativeObject:
    matches = [
        item
        for item in observed.objects
        if item.attributes.get("objType") == "net" and item.attributes.get("name") == name
    ]
    if len(matches) != 1:
        raise AssertionError(f"Expected one observed Net {name!r}, got {len(matches)}")
    return matches[0]


def local_minimum_width_rows(item: NativeObject) -> tuple[tuple[object, ...], ...]:
    raw = item.properties
    if raw is None:
        return ()
    if not isinstance(raw, tuple):
        raise AssertionError(f"Native Net properties are not a tuple: {item.locator}")
    return tuple(
        row
        for row in raw
        if isinstance(row, tuple)
        and len(row) == 2
        and row[0] == "MIN_LINE_WIDTH"
    )


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class Task179EqualMinimumExtractionTests(unittest.TestCase):
    def test_extracts_equal_local_minimum_after_independent_reopen(self):
        configured_root = Path(
            os.environ.get("PLAINEDA_NATIVE_TEST_ROOT", str(ROOT / ".plaineda/native-tests"))
        )
        root = configured_root / f"task179-equal-min-width-extract-{uuid4()}"
        root.mkdir(parents=True)
        inherited = replace(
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
                        (ConstraintRule("width_min", Decimal("0.2")),),
                    ),
                ),
                net_classes=(
                    m.NetClass("POWER_RAILS", m.NetClassDomain.PHYSICAL, "CLASS_POWER"),
                ),
            ),
        )
        expected = replace(
            inherited,
            constraints=replace(
                inherited.constraints,
                overrides=(
                    m.ConstraintOverride(
                        m.Target(net="NET_A"),
                        m.ConstraintValues(minimum_width=Decimal("0.2")),
                        m.ConstraintFamily.PHYSICAL,
                    ),
                ),
            ),
        )
        input_source = write_source(inherited, root / "authored" / "board.toml")
        source_digest = content_digest(input_source.parent)
        runtime = Runtime.discover(timeout=240)
        print(
            f"Task179 equal MIN_LINE_WIDTH extraction: Allegro {runtime.release}; "
            f"{runtime.product}; {root}",
            flush=True,
        )
        port = AllegroBoardPort(runtime)
        inherited_board = engine.build(
            input_source, root / "inherited.brd", root / "inherited-state", port
        )

        mutation = root / "add-equal-override"
        runtime.run(
            mutation,
            "\n".join(
                (
                    "(setq selected nil)",
                    "(foreach net (axlDBGetDesign)->nets "
                    '(when (equal net->name "NET_A") (setq selected net)))',
                    '(unless selected (error "NET_A_MISSING"))',
                    '(unless (axlDBAddProp (list selected) '
                    '(list (list "MIN_LINE_WIDTH" 0.2))) '
                    '(error "MIN_LINE_WIDTH_ADD_FAILED"))',
                    '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
                    '(error "SAVE_FAILED"))',
                )
            ),
            source=inherited_board,
            required=(*BASE_FUNCTIONS, "axlDBAddProp"),
        )
        edited_board = mutation / "result.brd"
        reopened = observe(edited_board, root / "independent-reopen", runtime)
        self.assertEqual(len(local_minimum_width_rows(named_net(reopened, "NET_A"))), 1)

        extracted = engine.extract(
            edited_board, root / "extracted", root / "extract-state", port
        )
        actual = load(extracted).value
        self.assertEqual(actual.constraints.overrides, expected.constraints.overrides)
        self.assertEqual(compare(expected, actual), ())
        self.assertNotEqual(compare(inherited, actual), ())
        self.assertEqual(content_digest(input_source.parent), source_digest)


if __name__ == "__main__":
    unittest.main()