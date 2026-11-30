"""Board text dimensions come from the independently observed text table."""

import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Point
from plaineda.core.values import Units
from plaineda.native.allegro.board import drawing
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation

UNITS = Units("mm", 4)


def observation():
    def text(locator, block, **changes):
        fields = dict(
            objType="text",
            parent=None,
            text="Board note",
            textBlock=block,
            xy=(D(30), D(20)),
            layer="BOARD GEOMETRY/SILKSCREEN_TOP",
            rotation=D("37.5"),
            isMirrored=True,
            justify="LEFT",
            fixed=None,
            mirrorType="GEOMETRY",
            bBox=((D(30), D("19.4334")), (D("38.8288"), D("21.7"))),
        )
        fields.update(changes)
        return NativeObject(locator, Fields(tuple(fields.items())), None)

    def block(number, width, height):
        return (
            f"paramTextBlock:{number}",
            Fields(
                (
                    ("objType", "paramTextBlock"),
                    ("name", str(number)),
                    ("width", D(width)),
                    ("height", D(height)),
                    ("photoWidth", D(0)),
                    ("charSpace", D(".20319999999999999")),
                    ("lineSpace", D(".99060000000000004")),
                    ("userDefined", None),
                )
            ),
        )

    return Observation(
        "root",
        ("LAYOUT", "BOARD"),
        (
            text("note", "2"),
            text("second", "3", text="Other", width=D(99), height=D(99)),
            text("package-ref", "1", parent=Foreign("package")),
        ),
        (block(2, ".69999999999999996", "1.7"), block(3, ".6", ".7")),
        (),
        (),
    )


class BoardDrawingTextDecodeTests(unittest.TestCase):
    def test_resolves_each_measured_block_and_preserves_presentation(self):
        observed = observation()
        self.assertEqual(
            drawing.read(observed, UNITS).texts,
            (
                m.Text(
                    "Board note",
                    Point(D(30), D(20)),
                    "BOARD GEOMETRY/SILKSCREEN_TOP",
                    D("1.7"),
                    rotation=D("37.5"),
                    width=D(".7"),
                    mirrored=True,
                ),
                m.Text(
                    "Other",
                    Point(D(30), D(20)),
                    "BOARD GEOMETRY/SILKSCREEN_TOP",
                    D(".7"),
                    rotation=D("37.5"),
                    width=D(".6"),
                    mirrored=True,
                ),
            ),
        )
        self.assertEqual(observed, observation())

    def test_missing_or_invalid_measurements_refuse_instead_of_using_object_dimensions(self):
        original = observation()
        note = replace(
            original.objects[0],
            attributes=Fields(
                (*original.objects[0].attributes.entries, ("width", D(99)), ("height", D(99)))
            ),
        )
        base = replace(original, objects=(note,))
        cases = [replace(base, parameters=())]
        for value in (
            None,
            True,
            2,
            "",
            "0",
            "129",
            "2.0",
            "9" * 5000,
            chr(0xFF12),
            Foreign("block"),
        ):
            fields = dict(note.attributes.entries) | {"textBlock": value}
            cases.append(
                replace(base, objects=(replace(note, attributes=Fields(tuple(fields.items()))),))
            )
        cases.append(
            replace(
                base,
                objects=(
                    replace(
                        note,
                        attributes=Fields(
                            tuple(
                                (key, value)
                                for key, value in note.attributes.entries
                                if key != "textBlock"
                            )
                        ),
                    ),
                ),
            )
        )
        table = base.parameters[0][1]
        for field in ("width", "height"):
            for value in (None, True, "0.7", D(0), D(-1), D(".70001")):
                fields = dict(table.entries) | {field: value}
                cases.append(
                    replace(base, parameters=(("paramTextBlock:2", Fields(tuple(fields.items()))),))
                )
            cases.append(
                replace(
                    base,
                    parameters=(
                        (
                            "paramTextBlock:2",
                            Fields(
                                tuple((key, value) for key, value in table.entries if key != field)
                            ),
                        ),
                    ),
                )
            )
        for field, value in (("objType", "text"), ("name", "3")):
            fields = dict(table.entries) | {field: value}
            cases.append(
                replace(base, parameters=(("paramTextBlock:2", Fields(tuple(fields.items()))),))
            )
        for index, observed in enumerate(cases):
            with self.subTest(case=index), self.assertRaises(PlainEDAError):
                drawing.read(observed, UNITS)

    def test_package_owned_text_does_not_require_a_board_drawing_measurement(self):
        observed = observation()
        observed = replace(observed, objects=(observed.objects[-1],), parameters=())
        self.assertEqual(drawing.read(observed, UNITS), m.BoardDrawing())
