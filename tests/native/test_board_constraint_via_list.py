"""Characterize Board-specific Physical Via List persistence before opening its gate."""

import os
import unittest
from pathlib import Path
from uuid import uuid4

from plaineda.core.transactions import content_digest
from plaineda.native.allegro.board.port import bootstrap
from plaineda.native.allegro.board.routing import FUNCTIONS, plan
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.skill import parse
from tests.fixtures.board_vias import via_board

_SET_VIA_LISTS = (
    """(foreach name '("VIA_ORDER" "VIA_REPEAT" "VIA_MISSING" "VIA_EMPTY")
         (unless (axlCNSCreate 'physical name nil) (error "VIA_CSET_CREATE_FAILED")))""",
    """(unless (axlCNSSetPhysical "VIA_ORDER" "TOP" 'vias "VIA:BOARD_GENERIC:BOARD_THROUGH:")
         (error "VIA_ORDER_SET_FAILED"))""",
    r"""(printf "VIA_REPEAT_SET=%L\n" (axlCNSSetPhysical "VIA_REPEAT" "TOP" 'vias
                                      "VIA:BOARD_THROUGH:BOARD_GENERIC:BOARD_THROUGH:"))""",
    r"""(printf "VIA_MISSING_SET=%L\n" (axlCNSSetPhysical "VIA_MISSING" "TOP" 'vias
                                       "VIA:PLAINEDA_MISSING_BOARD_VIA:"))""",
    """(foreach via (axlCnsGetViaList "VIA_EMPTY")
         (unless (axlCnsDeleteVia "VIA_EMPTY" via) (error "VIA_CLEAR_FAILED")))""",
)

_READ_VIA_LISTS = r"""
(let ((facts nil) (padstacks nil) (out nil))
  (foreach name '("VIA_ORDER" "VIA_REPEAT" "VIA_MISSING" "VIA_EMPTY")
    (setq facts (cons (list name (axlCnsGetViaList name)
      (axlCNSGetPhysical name "TOP" 'vias) (axlCNSGetPhysical name "BOTTOM" 'vias)) facts)))
  (setq padstacks (foreach mapcar padstack (axlDBGetDesign)->padstacks padstack->name))
  (setq out (outfile "via-list-facts.sexp"))
  (unless out (error "VIA_LIST_FACTS_CREATE_FAILED"))
  (fprintf out "%L\n"
    (list (list (axlDesignType nil) (axlDesignType t)) (reverse facts) padstacks))
  (close out))
"""


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardConstraintViaListTests(unittest.TestCase):
    def test_physical_via_lists_reopen_with_order_duplicate_and_missing_controls(self):
        configured = os.environ.get("PLAINEDA_NATIVE_TEST_ROOT")
        base = (
            Path(configured)
            if configured
            else Path(os.environ["TEMP"]) / "plaineda-native-tests"
        )
        root = base / "board-physical-via-list" / str(uuid4())
        print(f"Board Via List characterization evidence: {root}", flush=True)
        board = via_board()
        runtime = Runtime.discover(timeout=180)
        # Match Product's stage ordering: CSet writes precede route and padstack creation.
        built = runtime.run(
            root / "build",
            bootstrap(board.units, (*_SET_VIA_LISTS, *plan(board))),
            new_name="ViaListBoard",
            new_kind="BOARD",
            required=(
                *BASE_FUNCTIONS,
                *FUNCTIONS,
                "axlDBChangeDesignExtents",
                "axlCNSCreate",
                "axlCNSSetPhysical",
                "axlCnsGetViaList",
                "axlCnsDeleteVia",
            ),
        )
        saved = built.directory / "result.brd"
        guard = content_digest(saved)
        reopened = runtime.run(
            root / "reopen",
            _READ_VIA_LISTS,
            source=saved,
            required=(*BASE_FUNCTIONS, "axlCnsGetViaList", "axlCNSGetPhysical"),
        )
        self._assert_reopened_via_list_facts(reopened.directory / "via-list-facts.sexp")
        self.assertEqual(content_digest(saved), guard)

    def _assert_reopened_via_list_facts(self, facts: Path) -> None:
        design, rows, padstacks = parse(facts.read_text(encoding="utf-8"))
        self.assertEqual(design, ("LAYOUT", "BOARD"))
        self.assertCountEqual(
            [name for name in padstacks if name.startswith("BOARD_")],
            ["BOARD_THROUGH", "BOARD_GENERIC", "BOARD_PIN"],
        )
        self.assertNotIn("PLAINEDA_MISSING_BOARD_VIA", padstacks)
        expected = (
            ("VIA_ORDER", ("BOARD_GENERIC", "BOARD_THROUGH")),
            ("VIA_REPEAT", ("BOARD_THROUGH", "BOARD_GENERIC")),
            ("VIA_MISSING", ("PLAINEDA_MISSING_BOARD_VIA",)),
            ("VIA_EMPTY", ()),
        )
        self.assertEqual(len(rows), len(expected))
        for (name, listed, top, bottom), (want_name, want_list) in zip(rows, expected, strict=True):
            with self.subTest(cset=want_name):
                self.assertEqual(name, want_name)
                # Each getter has its own native grammar. The leading VIA token
                # tags a populated list and must not count as a padstack name.
                self.assertEqual(listed, ("VIA", *want_list) if want_list else None)
                self.assertEqual(top, f"VIA:{':'.join(want_list)}:" if want_list else "")
                self.assertIsNone(bottom)
