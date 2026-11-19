"""Characterize Board-specific Physical Via List persistence before opening its gate."""

import os
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from plaineda.board import engine, source
from plaineda.board.capabilities import Feature, Profile, Status
from plaineda.board.comparison import compare
from plaineda.core.constraints import ConstraintRule, CSet
from plaineda.core.transactions import content_digest
from plaineda.footprint.constraints import cset_catalog
from plaineda.native.allegro.board.port import PROFILE, AllegroBoardPort, bootstrap
from plaineda.native.allegro.board.routing import FUNCTIONS, plan
from plaineda.native.allegro.constraints import clear_via_list_plan
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.skill import parse
from tests.fixtures.board_vias import via_board
from tests.native.test_board import retire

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


class _ExperimentalViaListPort(AllegroBoardPort):
    @property
    def profile(self) -> Profile:
        return replace(
            PROFILE,
            name=f"{PROFILE.name}-test-only-physical-via-list",
            gates=tuple(
                replace(gate, status=Status.SUPPORTED, reason="Explicit native test override.")
                if gate.feature == Feature.CONSTRAINT_VIA_LIST
                else gate
                for gate in PROFILE.gates
            ),
        )


def _evidence_root(label: str) -> Path:
    configured = os.environ.get("PLAINEDA_NATIVE_TEST_ROOT")
    base = Path(configured) if configured else Path(os.environ["TEMP"])
    root = base / label / str(uuid4())
    print(f"Board Via List evidence: {root}", flush=True)
    return root


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardConstraintViaListTests(unittest.TestCase):
    def test_physical_via_lists_reopen_with_order_duplicate_and_missing_controls(self):
        root = _evidence_root("board-physical-via-list")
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

    def test_physical_via_list_product_roundtrip_and_clear_preserve_global_owner(self):
        root = _evidence_root("board-physical-via-list-product")
        board = via_board()
        names = ("BOARD_GENERIC", "PLAINEDA_MISSING_BOARD_VIA", "BOARD_THROUGH")
        authored = replace(
            board,
            constraints=replace(
                board.constraints,
                csets=(
                    CSet("VIA_OWNER", "physical", (ConstraintRule("vias", names),)),
                    CSet("VIA_EMPTY", "physical", (ConstraintRule("vias", ()),)),
                ),
            ),
        )
        manifest = source.write_source(authored, root / "authored" / "board.toml")
        source_guard = content_digest(manifest.parent)
        runtime = Runtime.discover(timeout=180)
        port = _ExperimentalViaListPort(runtime)
        first = engine.build(manifest, root / "first.brd", root / "state", port)
        first_guard = content_digest(first)
        extracted = engine.extract(first, root / "extracted", root / "state", port)
        selected = source.load(extracted).value
        owner = next(cset for cset in selected.constraints.csets if cset.name == "VIA_OWNER")
        self.assertEqual(owner.rules, (ConstraintRule("vias", names),))
        self.assertEqual(owner.layers, ())
        self.assertNotIn(
            "PLAINEDA_MISSING_BOARD_VIA", {recipe.name for recipe in selected.padstacks}
        )
        self.assertEqual(compare(authored, selected), ())
        self.assertEqual(content_digest(manifest.parent), source_guard)
        self.assertEqual(content_digest(first), first_guard)

        retire(root, first, "retired-first.brd")
        retire(root, manifest.parent, "retired-authored")
        second = engine.build(extracted, root / "second.brd", root / "g2-state", port)
        second_guard = content_digest(second)
        reopened = port.observe_reopened(second, root / "g2-reopen")
        self.assertEqual(reopened.unknowns, ())
        self.assertEqual(compare(authored, reopened.board), ())

        # Reuse the real writer's clear operation against the populated G2 CSet.
        spec = cset_catalog().find("physical", "vias")
        clear = clear_via_list_plan("VIA_OWNER", spec)
        edit = runtime.run(
            root / "clear",
            "\n".join(
                (*clear, '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
                 '(error "VIA_CLEAR_SAVE_FAILED"))')
            ),
            source=second,
            required=(*BASE_FUNCTIONS, "axlCnsGetViaList", "axlCnsDeleteVia", "axlCNSGetPhysical"),
        )
        cleared = port.observe_reopened(edit.directory / "result.brd", root / "clear-reopen")
        expected = replace(
            authored,
            constraints=replace(
                authored.constraints,
                csets=tuple(
                    replace(cset, rules=(ConstraintRule("vias", ()),))
                    if cset.name == "VIA_OWNER"
                    else cset
                    for cset in authored.constraints.csets
                ),
            ),
        )
        self.assertEqual(cleared.unknowns, ())
        self.assertEqual(compare(expected, cleared.board), ())
        self.assertNotEqual(compare(authored, cleared.board), ())
        self.assertEqual(content_digest(second), second_guard)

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
