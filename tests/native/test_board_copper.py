"""Native static copper preserves independent boundary and explicit hole geometry."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from plaineda.board import engine
from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.source import load, write_source
from plaineda.core.geometry import Arc, Circle, Line, Point
from plaineda.core.geometry import Path as GeometryPath
from plaineda.core.transactions import content_digest
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.board_copper import copper_board
from tests.native.test_board import retire


def native_test_root(name: str) -> Path:
    configured = os.environ.get("PLAINEDA_NATIVE_TEST_ROOT")
    parent = Path(configured) if configured else ROOT / ".plaineda/native-tests"
    root = parent / name / str(uuid4())
    root.mkdir(parents=True)
    return root


def multilayer_arc_copper_board():
    def point(x, y):
        return Point(D(x), D(y))

    outer = GeometryPath(
        (
            Line(point(4, 18), point(16, 18)),
            Arc(point(16, 18), point(18, 16), point(16, 16), clockwise=True),
            Line(point(18, 16), point(18, 4)),
            Arc(point(18, 4), point(16, 2), point(16, 4), clockwise=True),
            Line(point(16, 2), point(4, 2)),
            Arc(point(4, 2), point(2, 4), point(4, 4), clockwise=True),
            Line(point(2, 4), point(2, 16)),
            Arc(point(2, 16), point(4, 18), point(4, 16), clockwise=True),
        ),
        closed=True,
    )
    left, right = point(8, 10), point(12, 10)
    void = GeometryPath(
        (
            Arc(left, right, point(10, 10), clockwise=True),
            Line(right, left),
        ),
        closed=True,
    )
    base = copper_board()
    return replace(
        base,
        technology=m.BoardTechnology(
            layers=(m.Layer("INNER1"),),
            stackups=(m.Stackup("PRIMARY", ("TOP", "INNER1", "BOTTOM")),),
        ),
        logical=m.BoardLogical((m.Net("INNER_NET"),)),
        copper=m.BoardCopper(
            (m.CopperShape("INNER_NET", "INNER1", outer, voids=(void,)),)
        ),
        routing=m.BoardRouting(
            (
                m.Route(
                    "INNER_NET",
                    "INNER1",
                    D(".2"),
                    (m.RouteSegment(Line(point(10, 9), point(30, 9))),),
                ),
            )
        ),
    )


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

    def test_multilayer_static_arc_boundary_and_void_two_generations(self):
        root = native_test_root("static-arc-positive")
        print(f"Board multilayer arc copper evidence: {root}", flush=True)
        authored = multilayer_arc_copper_board()
        source = write_source(authored, root / "authored/board.toml")
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "first.brd", root / "state", port)
        first_digest, source_digest = content_digest(first), content_digest(source.parent)
        initial = engine.extract(first, root / "initial", root / "state", port)
        self.assertEqual(compare(authored, load(initial).value), ())
        self.assertEqual(content_digest(first), first_digest)
        self.assertEqual(content_digest(source.parent), source_digest)
        retire(root, first, "retired-first.brd")
        retire(root, source.parent, "retired-authored")
        second = engine.build(initial, root / "second.brd", root / "state", port)
        second_digest = content_digest(second)
        repeated = engine.extract(second, root / "repeated", root / "state", port)
        self.assertEqual(compare(authored, load(repeated).value), ())
        self.assertEqual(content_digest(second), second_digest)
        retire(root, second, "retired-second.brd")

    def test_multilayer_static_arc_boundary_independent_reopen(self):
        root = native_test_root("static-arc-reopen")
        print(f"Board multilayer arc independent reopen evidence: {root}", flush=True)
        authored = multilayer_arc_copper_board()
        source = write_source(authored, root / "authored/board.toml")
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)

        first = engine.build(source, root / "first.brd", root / "state", port)
        first_digest = content_digest(first)
        reopened = engine.extract(first, root / "reopened", root / "state", port)

        self.assertEqual(compare(authored, load(reopened).value), ())
        self.assertEqual(content_digest(first), first_digest)

    def test_multilayer_static_arc_void_change_is_observed_through_generation_two(self):
        root = native_test_root("static-arc-semantic-change")
        print(f"Board multilayer arc semantic-change evidence: {root}", flush=True)
        baseline = multilayer_arc_copper_board()
        original_shape = baseline.copper.shapes[0]
        left, right = Point(D(9), D(11)), Point(D(11), D(11))
        changed_void = GeometryPath(
            (
                Arc(left, right, Point(D(10), D(11)), clockwise=True),
                Line(right, left),
            ),
            closed=True,
        )
        changed_shape = replace(original_shape, voids=(changed_void,))
        changed = replace(
            baseline,
            copper=replace(baseline.copper, shapes=(changed_shape,)),
        )
        self.assertNotEqual(compare(baseline, changed), ())

        source = write_source(changed, root / "authored/board.toml")
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "first.brd", root / "state", port)
        first_digest = content_digest(first)
        extracted = engine.extract(first, root / "extracted", root / "state", port)
        generation_one = load(extracted).value

        self.assertEqual(compare(changed, generation_one), ())
        self.assertNotEqual(compare(baseline, generation_one), ())
        self.assertEqual(content_digest(first), first_digest)

        retire(root, first, "retired-first.brd")
        retire(root, source.parent, "retired-authored")
        second = engine.build(extracted, root / "second.brd", root / "state", port)
        second_digest = content_digest(second)
        repeated = engine.extract(second, root / "repeated", root / "state", port)

        self.assertEqual(compare(changed, load(repeated).value), ())
        self.assertEqual(content_digest(second), second_digest)
