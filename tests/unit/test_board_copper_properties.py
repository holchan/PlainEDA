import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.source import load, write_source
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units
from plaineda.native.allegro.board import copper, property_dictionary
from plaineda.native.allegro.board.routing import plan
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from tests.fixtures.board_copper import copper_board
from tests.support import temporary_directory


class BoardCopperPropertyTests(unittest.TestCase):
    def test_static_shape_property_is_typed_and_written_to_the_closed_shape_owner(self):
        board = copper_board()
        definition = m.PropertyDefinition("COPPER_NOTE", "STRING", ("shapes",))
        shape = replace(
            board.copper.shapes[0],
            properties=(m.Property("COPPER_NOTE", "outer pour"),),
        )
        authored = replace(
            board,
            copper=replace(board.copper, shapes=(shape, *board.copper.shapes[1:])),
            properties=m.BoardProperties(definitions=(definition,)),
        )

        code = "\n".join(plan(authored))

        self.assertIn('(axlDBCreatePropDictEntry "COPPER_NOTE" "STRING" (list "shapes")', code)
        self.assertIn("(setq pedaClosedShapeResult (axlDBCreateCloseShape pedaOpenShape t))", code)
        self.assertIn(
            "(axlDBAddProp (list (car pedaClosedShapeResult)) "
            '(list (list "COPPER_NOTE" "outer pour")))',
            code,
        )
        self.assertTrue(property_dictionary.supported_declaration("STRING", ("shapes",)))

    def test_static_shape_property_rejects_wrong_owner_type_or_value_before_plan(self):
        board = copper_board()
        shape = replace(
            board.copper.shapes[0],
            properties=(m.Property("COPPER_NOTE", "outer pour"),),
        )
        cases = (
            (
                m.PropertyDefinition("COPPER_NOTE", "STRING", ("nets",)),
                "BOARD_PROPERTY_DEFINITION_UNSUPPORTED",
            ),
            (
                m.PropertyDefinition("COPPER_NOTE", "REAL", ("shapes",)),
                "BOARD_PROPERTY_DEFINITION_UNSUPPORTED",
            ),
            (
                m.PropertyDefinition("COPPER_NOTE", "STRING", ("shapes",), hidden=True),
                "BOARD_PROPERTY_DEFINITION_UNSUPPORTED",
            ),
            (None, "BOARD_PROPERTY_DEFINITION_UNSUPPORTED"),
        )
        for definition, expected in cases:
            with self.subTest(definition=definition), self.assertRaises(PlainEDAError) as caught:
                copper.validate(
                    shape,
                    copper.conductor_layers(board.technology),
                    () if definition is None else (definition,),
                )
            self.assertEqual(caught.exception.diagnostic.code, expected)

        integer = replace(shape, properties=(m.Property("COPPER_NOTE", "not integer"),))
        with self.assertRaises(PlainEDAError) as caught:
            copper.validate(
                integer,
                copper.conductor_layers(board.technology),
                (m.PropertyDefinition("COPPER_NOTE", "INTEGER", ("shapes",)),),
            )
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_PROPERTY_DEFINITION_UNSUPPORTED")

    def test_static_shape_reader_recovers_property_from_observed_shape_owner(self):
        root = NativeObject("dbid:design", Fields((("objType", "design"),)), None)
        net = NativeObject("dbid:net", Fields((("name", "NET_A"), ("objType", "net"))), None)
        circle = NativeObject(
            "dbid:circle",
            Fields(
                (
                    ("isCircle", True),
                    ("objType", "arc"),
                    ("radius", D(1)),
                    ("xy", (D(2), D(3))),
                )
            ),
            None,
        )
        shape = NativeObject(
            "dbid:shape",
            Fields(
                (
                    ("layer", "ETCH/TOP"),
                    ("net", Foreign("dbid:net")),
                    ("objType", "shape"),
                    ("segments", (Foreign("dbid:circle"),)),
                    ("voids", None),
                )
            ),
            (("COPPER_NOTE", "outer pour"),),
        )
        observed = Observation(
            "dbid:design",
            ("LAYOUT", "BOARD"),
            (root, net, circle, shape),
            (),
            (),
        )

        decoded = copper.read(
            shape,
            observed,
            Units("mm", 4),
            "NET_A",
            frozenset({"TOP"}),
            (m.PropertyDefinition("COPPER_NOTE", "STRING", ("shapes",)),),
        )

        self.assertEqual(decoded.properties, (m.Property("COPPER_NOTE", "outer pour"),))

        with self.assertRaises(PlainEDAError) as caught:
            copper.read(
                shape,
                observed,
                Units("mm", 4),
                "NET_A",
                frozenset({"TOP"}),
                (m.PropertyDefinition("COPPER_NOTE", "STRING", ("nets",)),),
            )
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_NATIVE_PROPERTIES_UNCLASSIFIED")

    def test_static_shape_property_is_canonical_source_and_semantic_comparison_fact(self):
        board = copper_board()
        shape = replace(
            board.copper.shapes[0],
            properties=(m.Property("COPPER_NOTE", "outer pour"),),
        )
        authored = replace(
            board,
            copper=replace(board.copper, shapes=(shape, *board.copper.shapes[1:])),
            properties=m.BoardProperties(
                definitions=(m.PropertyDefinition("COPPER_NOTE", "STRING", ("shapes",)),)
            ),
        )
        changed = replace(
            authored,
            copper=replace(
                authored.copper,
                shapes=(
                    replace(shape, properties=(m.Property("COPPER_NOTE", "changed"),)),
                    *authored.copper.shapes[1:],
                ),
            ),
        )

        with temporary_directory() as root:
            source = write_source(authored, root / "board.toml")
            loaded = load(source).value

        self.assertEqual(compare(authored, loaded), ())
        loaded_top = next(item for item in loaded.copper.shapes if item.net == shape.net)
        self.assertEqual(loaded_top.properties, shape.properties)
        self.assertNotEqual(compare(authored, changed), ())
