"""Native static copper preserves independent boundary and explicit hole geometry."""

import os
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

from plaineda.board import engine
from plaineda.board.comparison import compare
from plaineda.board.source import load, write_source
from plaineda.core.geometry import Circle, Point
from plaineda.core.transactions import content_digest
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.board_copper import copper_board
from tests.native.test_board import retire

ROOT = Path(__file__).resolve().parents[2]


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardCopperTests(unittest.TestCase):
    def test_static_polygon_and_circle_with_voids_and_native_edit_two_generations(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board static copper evidence: {root}", flush=True)
        authored = copper_board()
        source = write_source(authored, root / "authored/board.toml")
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "first.brd", root / "state", port)
        first_guard, source_guard = content_digest(first), content_digest(source.parent)
        initial = engine.extract(first, root / "initial", root / "state", port)
        self.assertEqual(compare(authored, load(initial).value), ())
        runtime.run(
            root / "native-edit",
            "(setq selected nil)\n"
            "(foreach net (axlDBGetDesign()->nets)\n"
            ' (when (equal net->name "TOP_NET")\n'
            "  (foreach branch net->branches\n"
            "   (foreach child branch->children\n"
            '    (when (equal child->objType "shape")\n'
            "     (foreach hole child->voids\n"
            "      (when (equal hole->bBox (list (list 2.0 2.0) (list 4.0 4.0))) "
            "(setq selected hole))))))))\n"
            '(unless selected (error "VOID_MISSING"))\n'
            "(setq owner (axlDBOpenShape selected->parent nil nil))\n"
            '(unless owner (error "SHAPE_OPEN_FAILED"))\n'
            '(unless (axlShapeDeleteVoids selected) (error "VOID_DELETE_FAILED"))\n'
            "(setq selected (axlDBCreateVoidCircle owner (list (list 4 3) 1) 0.0))\n"
            '(unless selected (error "VOID_CREATE_FAILED"))\n'
            "(setq owner (car (axlDBCreateCloseShape owner t)))\n"
            "(unless (and owner (equal (length owner->voids) 2) (member selected owner->voids)) "
            '(error "VOID_MEMBERSHIP_NOT_OBSERVED"))\n'
            "(unless (equal selected->bBox (list (list 3.0 2.0) (list 5.0 4.0))) "
            '(error "VOID_MOVE_NOT_OBSERVED"))\n'
            '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
            '(error "SAVE_FAILED"))',
            source=first,
            required=(
                *BASE_FUNCTIONS,
                "axlDBOpenShape",
                "axlShapeDeleteVoids",
                "axlDBCreateVoidCircle",
                "axlDBCreateCloseShape",
            ),
        )
        edited = root / "native-edit/result.brd"
        shape = authored.copper.shapes[0]
        expected = replace(
            authored,
            copper=replace(
                authored.copper,
                shapes=(
                    replace(shape, voids=(Circle(Point(D(4), D(3)), D(1)), shape.voids[1])),
                    authored.copper.shapes[1],
                ),
            ),
        )
        extracted = engine.extract(edited, root / "extracted", root / "state", port)
        self.assertEqual(compare(expected, load(extracted).value), ())
        self.assertEqual(content_digest(first), first_guard)
        self.assertEqual(content_digest(source.parent), source_guard)
        retire(root, first, "retired-first.brd")
        retire(root, edited, "retired-edited.brd")
        retire(root, source.parent, "retired-authored")
        second = engine.build(extracted, root / "second.brd", root / "state", port)
        repeated = engine.extract(second, root / "repeated", root / "state", port)
        self.assertEqual(compare(expected, load(repeated).value), ())
