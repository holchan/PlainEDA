"""Adversarial tests for the bounded Board-owned drawing path."""

import unittest
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.board import source
from plaineda.board.capabilities import Feature, Status
from plaineda.board.comparison import compare
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Arc, Line, Path, Point
from plaineda.core.values import EntityId, Units
from plaineda.native.allegro.board.drawing import LAYER, plan, read
from plaineda.native.allegro.board.port import PROFILE, preflight
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation


def P(x, y):
    return Point(D(x), D(y))


def board(*drawings: m.Drawing, texts: tuple[m.Text, ...] = ()) -> m.Board:
    return m.Board(
        EntityId("drawing-board"),
        "Drawing Board",
        Units("mm", 4),
        drawing=m.BoardDrawing(tuple(drawings), texts),
    )


def drawing(
    geometry: Path | None = None,
    *,
    width: D = D("0.2"),
    layer: str = LAYER,
    role: m.MechanicalRole = m.MechanicalRole.DRAWING,
    fixed: bool = False,
) -> m.Drawing:
    return m.Drawing(
        role,
        geometry or Path((Line(P("10", "10"), P("14", "12")),)),
        layer,
        width,
        fixed,
    )


def native_observation(
    *,
    layer: str = LAYER,
    width: D = D("0.2"),
    selected: bool = True,
    net=None,
) -> Observation:
    path_fields = Fields.from_native(
        (
            "objType",
            "path",
            "layer",
            layer,
            "parent",
            None,
            "isEtch",
            None,
            "net",
            net,
            "segments",
            (Foreign("segment"),),
        )
    )
    segment_fields = Fields.from_native(
        (
            "objType",
            "line",
            "startEnd",
            ((D("10"), D("10")), (D("14"), D("12"))),
            "width",
            width,
        )
    )
    objects = (
        NativeObject("design", Fields.from_native(("objType", "design")), None),
        NativeObject("path", path_fields, None),
        NativeObject("segment", segment_fields, None),
    )
    return Observation(
        "design",
        ("LAYOUT", "BOARD"),
        objects,
        (),
        (Foreign("path"),) if selected else (),
    )


class BoardDrawingTests(unittest.TestCase):
    def test_one_natural_layer_straight_path_is_planned_and_preflighted(self):
        value = board(drawing())
        self.assertEqual(source.required_features(value), (Feature.BLANK, Feature.DRAWING))
        self.assertEqual(PROFILE.gate(Feature.DRAWING).status, Status.SUPPORTED)
        program = plan(value)
        self.assertTrue(any('"BOARD GEOMETRY/OUTLINE" \'line nil' in line for line in program))
        self.assertTrue(any("(axlPathStart" in line and "0.2" in line for line in program))
        self.assertTrue(any("10 10" in line for line in program))
        preflight(value)

    def test_drawing_profile_refuses_other_owners_shapes_and_multiplicity(self):
        closed = Path(
            (
                Line(P("0", "0"), P("1", "0")),
                Line(P("1", "0"), P("0", "1")),
                Line(P("0", "1"), P("0", "0")),
            ),
            closed=True,
        )
        curved = Path((Arc(P("1", "0"), P("0", "1"), P("0", "0")),))
        text = m.Text("note", P("1", "1"), "TOP", D("0.5"))
        cases = (
            (board(drawing(), drawing()), "one Board-owned drawing path"),
            (board(texts=(text,)), "one Board-owned drawing path"),
            (board(drawing(layer="BOARD GEOMETRY/CONTOUR")), "exact native layer"),
            (
                board(drawing(role=m.MechanicalRole.DESIGN_OUTLINE, geometry=closed)),
                "exact native layer",
            ),
            (board(drawing(fixed=True)), "Fixed state"),
            (board(drawing(geometry=closed)), "straight, open drawing path"),
            (board(drawing(geometry=curved)), "straight, open drawing path"),
            (board(drawing(width=D("0"))), "positive drawing width"),
        )
        for value, message in cases:
            with self.subTest(message=message), self.assertRaises(PlainEDAError) as caught:
                plan(value)
            self.assertEqual(
                caught.exception.diagnostic.code,
                "BOARD_UNSUPPORTED_NATIVE_DRAWING",
            )
            self.assertIn(message, caught.exception.diagnostic.message)

    def test_geometry_and_width_mutations_change_plan_and_semantics(self):
        original = board(drawing())
        moved = board(
            drawing(geometry=Path((Line(P("10", "10"), P("14", "13")),)))
        )
        widened = board(drawing(width=D("0.3")))
        self.assertNotEqual(plan(original), plan(moved))
        self.assertNotEqual(plan(original), plan(widened))
        self.assertTrue(compare(original, moved))
        self.assertTrue(compare(original, widened))

    def test_reader_uses_independent_design_path_membership_and_width(self):
        observed = native_observation()
        expected = board(drawing()).drawing
        self.assertEqual(read(observed, Units("mm", 4)), expected)
        for invalid in (
            native_observation(layer="BOARD GEOMETRY/CONTOUR"),
            native_observation(width=D("0")),
            native_observation(selected=False),
            native_observation(net=Foreign("net")),
        ):
            with self.subTest(observation=invalid), self.assertRaises(PlainEDAError) as caught:
                read(invalid, Units("mm", 4))
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_NATIVE_DRAWING")


if __name__ == "__main__":
    unittest.main()
