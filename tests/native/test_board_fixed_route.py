"""Discriminate independent CLINE FIXED ownership and source-only replay."""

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
from plaineda.board.model import Board
from plaineda.core.transactions import content_digest
from plaineda.native.allegro.board.observation import observe
from plaineda.native.allegro.board.port import PROFILE, AllegroBoardPort
from plaineda.native.allegro.board.routing import read
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.board_fixed_route import fixed_route_board
from tests.native.test_board import retire

_REMOVE_FIXED = """
(defun pedaClineFixedProperty (object)
  (let ((result nil) (key nil))
    (foreach row (axlDBGetProperties object)
      (setq key (car row))
      (when (symbolp key) (setq key (get_pname key)))
      (when (equal key "FIXED")
        (when result (error "DUPLICATE_FIXED_PROPERTY"))
        (setq result row)))
    result))
(let ((net (axlDBFindByName 'net "SIG_A")) (paths nil) (fixed nil))
  (unless net (error "CLINE_NET_MISSING"))
  (foreach branch net->branches
    (foreach child branch->children
      (when (and (equal child->objType "path") child->isEtch)
        (setq paths (cons child paths))
        (when (equal (cadr (pedaClineFixedProperty child)) t)
          (setq fixed (cons child fixed))))))
  (printf "CLINE_FIXED_FACTS paths=%d directFixed=%d\\n" (length paths) (length fixed))
  (unless (and (equal (length paths) 2) (equal (length fixed) 1))
    (error "CLINE_FIXED_OWNER_CARDINALITY"))
  (when (pedaClineFixedProperty net) (error "FIXED_WRONG_NET_OWNER"))
  (unless (car (axlDBDeleteProp fixed "FIXED")) (error "CLINE_FIXED_DELETE_FAILED")))
(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t)
  (error "CLINE_FIXED_EDIT_SAVE_FAILED"))
"""


class _ExperimentalFixedClinePort(AllegroBoardPort):
    @property
    def profile(self) -> Profile:
        return replace(
            PROFILE,
            name=f"{PROFILE.name}-test-only-fixed-cline",
            gates=tuple(
                replace(gate, status=Status.SUPPORTED, reason="Explicit native test override.")
                if gate.feature == Feature.ROUTE_FIXED
                else gate
                for gate in PROFILE.gates
            ),
        )


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardFixedRouteTests(unittest.TestCase):
    def test_direct_cline_fixed_persists_and_a_native_removal_changes_only_its_owner(self):
        configured = os.environ.get("PLAINEDA_NATIVE_TEST_ROOT")
        base = (
            Path(configured)
            if configured
            else Path(os.environ["TEMP"]) / "plaineda-native-tests"
        )
        root = base / "board-fixed-cline" / str(uuid4())
        print(f"Board fixed CLINE evidence: {root}", flush=True)
        authored = source.from_data(source.data(fixed_route_board()))
        manifest = source.write_source(authored, root / "authored" / "board.toml")
        source_guard = content_digest(manifest.parent)
        runtime = Runtime.discover(timeout=180)
        port = _ExperimentalFixedClinePort(runtime)
        first = engine.build(manifest, root / "first.brd", root / "g1-state", port)
        first_guard = content_digest(first)
        reopened = port.observe_reopened(first, root / "g1-reopen")
        self.assertEqual(reopened.unknowns, ())
        self.assertEqual(compare(authored, reopened.board), ())
        self.assertEqual(
            sorted(route.fixed for route in reopened.board.routing.routes), [False, True]
        )
        extracted = engine.extract(first, root / "extracted", root / "g1-state", port)
        self.assertEqual(compare(authored, source.load(extracted).value), ())
        self.assertEqual(content_digest(manifest.parent), source_guard)
        self.assertEqual(content_digest(first), first_guard)

        retire(root, first, "retired-first.brd")
        retire(root, manifest.parent, "retired-authored")
        second = engine.build(extracted, root / "second.brd", root / "g2-state", port)
        reopened = port.observe_reopened(second, root / "g2-reopen")
        self.assertEqual(reopened.unknowns, ())
        self.assertEqual(compare(authored, reopened.board), ())
        self._assert_native_removal(root, runtime, second, authored)
        self.assertEqual(content_digest(root / "retired-first.brd"), first_guard)

    def _assert_native_removal(
        self, root: Path, runtime: Runtime, second: Path, authored: Board
    ) -> None:
        second_guard = content_digest(second)
        runtime.run(
            root / "native-remove-fixed",
            _REMOVE_FIXED,
            source=second,
            required=(*BASE_FUNCTIONS, "axlDBFindByName", "axlDBGetProperties", "axlDBDeleteProp"),
        )
        edited = root / "native-remove-fixed" / "result.brd"
        edited_guard = content_digest(edited)
        edited_observation = observe(edited, root / "edit-reopen", runtime)
        expected = replace(
            authored,
            routing=replace(
                authored.routing,
                routes=tuple(replace(route, fixed=False) for route in authored.routing.routes),
            ),
        )
        # A CLINE may be repartitioned natively after removing its property.
        # Compare the freshly decoded routing semantics, including local state.
        observed = replace(authored, routing=read(edited_observation).routing)
        self.assertEqual(compare(expected, observed), ())
        self.assertNotEqual(compare(authored, observed), ())
        self.assertEqual(content_digest(edited), edited_guard)
        self.assertEqual(content_digest(second), second_guard)
