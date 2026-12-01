"""Adversarial tests for the bounded Board-owned drawing path."""

import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.board import source
from plaineda.board.capabilities import Feature, Status
from plaineda.board.comparison import compare
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Line, Path, Point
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
    points: tuple[tuple[tuple[D, D], tuple[D, D]], ...] = (
        ((D("10"), D("10")), (D("14"), D("12"))),
    ),
    widths: tuple[D, ...] | None = None,
    segment_kinds: tuple[str, ...] | None = None,
) -> Observation:
    if widths is None:
        widths = (width,) * len(points)
    if segment_kinds is None:
        segment_kinds = ("line",) * len(points)
    segment_locators = tuple(f"segment-{index}" for index in range(len(points)))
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
            tuple(Foreign(locator) for locator in segment_locators),
        )
    )
    segment_objects = tuple(
        NativeObject(
            locator,
            Fields.from_native(
                (
                    "objType",
                    kind,
                    "startEnd",
                    endpoints,
                    "width",
                    segment_width,
                    "xy",
                    (D("10"), D("10")),
                    "isClockwise",
                    False,
                )
            ),
            None,
        )
        for locator, kind, endpoints, segment_width in zip(
            segment_locators, segment_kinds, points, widths, strict=True
        )
    )
    objects = (
        NativeObject("design", Fields.from_native(("objType", "design")), None),
        NativeObject("path", path_fields, None),
        *segment_objects,
    )
    return Observation(
        "design",
        ("LAYOUT", "BOARD"),
        objects,
        (),
        (Foreign("path"),) if selected else (),
    )


class BoardDrawingTests(unittest.TestCase):
    def test_text_reader_refuses_unrepresented_native_metadata(self):
        root = NativeObject("design", Fields((("objType", "design"),)), None)
        fields = Fields(
            (
                ("objType", "text"),
                ("layer", "BOARD GEOMETRY/SILKSCREEN_TOP"),
                ("text", "REV A"),
                ("xy", (D("10"), D("12"))),
                ("textBlock", "1"),
                ("height", D("1.2")),
            )
        )
        text = NativeObject("text", fields, None)
        block = Fields(
            (
                ("objType", "paramTextBlock"),
                ("name", "1"),
                ("width", D("0.8")),
                ("height", D("1.2")),
            )
        )
        observed = Observation(
            "design", ("LAYOUT", "BOARD"), (root, text), (("paramTextBlock:1", block),), ()
        )
        expected = m.BoardDrawing(
            texts=(
                m.Text(
                    "REV A",
                    P("10", "12"),
                    "BOARD GEOMETRY/SILKSCREEN_TOP",
                    D("1.2"),
                    width=D("0.8"),
                ),
            )
        )
        self.assertEqual(read(observed, Units("mm", 4)), expected)
        for properties in (None, ()):
            for fixed in (None, False):
                with self.subTest(properties=properties, fixed=fixed):
                    candidate = replace(
                        text,
                        properties=properties,
                        attributes=Fields((*fields.entries, ("fixed", fixed))),
                    )
                    self.assertEqual(
                        read(replace(observed, objects=(root, candidate)), Units("mm", 4)),
                        expected,
                    )
        candidates = (
            replace(text, properties=(("FIXED", True),)),
            replace(text, properties=(("USER_NOTE", "retained native value"),)),
            *(
                replace(text, attributes=Fields((*fields.entries, ("fixed", value))))
                for value in (True, 0, 1, "invalid")
            ),
        )
        for candidate in candidates:
            with self.subTest(candidate=candidate):
                with self.assertRaises(PlainEDAError) as caught:
                    read(replace(observed, objects=(root, candidate)), Units("mm", 4))
                self.assertEqual(
                    caught.exception.diagnostic.code, "BOARD_NATIVE_DRAWING_UNCLASSIFIED"
                )

    def test_multiple_ordinary_paths_preserve_cardinality_and_independent_widths(self):
        first = drawing()
        second = drawing(Path((Line(P("20", "15"), P("23", "17")),)), width=D("0.35"))
        value = board(first, second)
        preflight(value)
        program = plan(value)
        self.assertEqual(sum("axlDBCreatePath" in line for line in program), 2)
        self.assertEqual(compare(value, board(second, first)), ())
        self.assertEqual(compare(value, source.from_data(source.data(value))), ())
        for changed in (
            board(first),
            board(first, second, second),
            board(first, replace(second, width=D("0.2"))),
        ):
            with self.subTest(changed=changed):
                self.assertTrue(compare(value, changed))

    def test_multiple_native_paths_use_separate_membership_and_segment_widths(self):
        first = native_observation()
        second = native_observation(width=D("0.35"))
        renamed = tuple(
            replace(
                item,
                locator="second-" + item.locator,
                attributes=Fields(tuple(
                    (key, tuple(Foreign("second-" + ref.representation) for ref in value))
                    if key == "segments" else (key, value)
                    for key, value in item.attributes.entries
                )),
            )
            for item in second.objects if item.locator != "design"
        )
        observed = replace(
            first,
            objects=(*first.objects, *renamed),
            selected=(*first.selected, Foreign("second-path")),
        )
        recovered = read(observed, Units("mm", 4))
        self.assertEqual(len(recovered.geometry), 2)
        self.assertEqual(tuple(item.width for item in recovered.geometry), (D("0.2"), D("0.35")))
        with self.assertRaises(PlainEDAError):
            read(replace(observed, selected=first.selected), Units("mm", 4))

    def test_one_natural_layer_straight_path_is_planned_and_preflighted(self):
        value = board(drawing())
        self.assertEqual(source.required_features(value), (Feature.BLANK, Feature.DRAWING))
        self.assertEqual(PROFILE.gate(Feature.DRAWING).status, Status.SUPPORTED)
        program = plan(value)
        self.assertTrue(any('"BOARD GEOMETRY/OUTLINE" \'line nil' in line for line in program))
        self.assertTrue(any("(axlPathStart" in line and "0.2" in line for line in program))
        self.assertTrue(any("10 10" in line for line in program))
        preflight(value)

    def test_multisegment_chain_is_profile_supported_and_plans_as_one_path(self):
        geometry = Path(
            (
                Line(P("10", "10"), P("12", "10")),
                Line(P("12", "10"), P("14", "12")),
            )
        )
        value = board(drawing(geometry))
        self.assertEqual(
            source.required_features(value),
            (Feature.BLANK, Feature.DRAWING, Feature.DRAWING_MULTI_SEGMENT),
        )
        self.assertEqual(compare(value, source.from_data(source.data(value))), ())
        self.assertEqual(PROFILE.gate(Feature.DRAWING_MULTI_SEGMENT).status, Status.SUPPORTED)
        preflight(value)
        with self.assertRaises(PlainEDAError):
            plan(value)

        program = plan(value, allow_multisegment=True)
        self.assertEqual(sum("(axlPathStart" in line for line in program), 1)
        self.assertEqual(sum("axlPathLine pedaPath" in line for line in program), 2)
        self.assertEqual(sum("axlDBCreatePath" in line for line in program), 1)
        loop = Path(
            (
                Line(P("10", "10"), P("12", "10")),
                Line(P("12", "10"), P("10", "10")),
            )
        )
        with self.assertRaises(PlainEDAError):
            plan(board(drawing(loop)), allow_multisegment=True)

    def test_drawing_profile_refuses_unrecognized_layers_fixed_state_and_zero_width(self):
        cases = (
            (board(drawing(layer="BOARD GEOMETRY/CONTOUR")), "exact native layer"),
            (board(drawing(fixed=True)), "Fixed state"),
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
        moved = board(drawing(geometry=Path((Line(P("10", "10"), P("14", "13")),))))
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

    def test_multisegment_reader_recovers_open_chain_and_rejects_unproved_or_ambiguous_state(self):
        points = (
            ((D("10"), D("10")), (D("12"), D("10"))),
            ((D("12"), D("10")), (D("14"), D("12"))),
        )
        observed = native_observation(points=points)
        expected = drawing(
            Path(
                (
                    Line(P("10", "10"), P("12", "10")),
                    Line(P("12", "10"), P("14", "12")),
                )
            )
        )
        with self.assertRaises(PlainEDAError):
            read(observed, Units("mm", 4))
        recovered = read(observed, Units("mm", 4), allow_multisegment=True)
        self.assertEqual(recovered.geometry, (expected,))

        cases = (
            native_observation(
                points=(
                    ((D("10"), D("10")), (D("12"), D("10"))),
                    ((D("12.0001"), D("10")), (D("14"), D("12"))),
                )
            ),
            native_observation(points=points, widths=(D("0.2"), D("0.3"))),
            native_observation(points=points, layer="BOARD GEOMETRY/CONTOUR"),
            native_observation(points=points, selected=False),
        )
        for invalid in cases:
            with self.subTest(observation=invalid), self.assertRaises(PlainEDAError):
                read(invalid, Units("mm", 4), allow_multisegment=True)


if __name__ == "__main__":
    unittest.main()
