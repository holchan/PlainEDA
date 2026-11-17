import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import engine
from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.source import load, write_source
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units
from plaineda.native.allegro.board import copper, property_dictionary
from plaineda.native.allegro.board.port import PROFILE as TASK138_PROFILE
from plaineda.native.allegro.board.routing import plan
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from tests.fixtures.board_components_regions import two_component_routed_region_board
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

    def test_real_shape_properties_preserve_decimal_and_refuse_uncharacterized_forms(self):
        board = copper_board()
        value = D("1.23456789")
        shape = replace(
            board.copper.shapes[0],
            properties=(m.Property("COPPER_FACTOR", value),),
        )
        definition = m.PropertyDefinition("COPPER_FACTOR", "REAL", ("shapes",))
        authored = replace(
            board,
            copper=replace(board.copper, shapes=(shape, *board.copper.shapes[1:])),
            properties=m.BoardProperties(definitions=(definition,)),
        )

        code = "\n".join(plan(authored))

        self.assertTrue(property_dictionary.supported_declaration("REAL", ("shapes",)))
        self.assertTrue(property_dictionary.supported_declaration("REAL", ("nets",)))
        self.assertTrue(property_dictionary.supported_declaration("REAL", ("symbols",)))
        for scope in (("pins",), ("vias",), ("footprints",)):
            with self.subTest(scope=scope):
                self.assertFalse(property_dictionary.supported_declaration("REAL", scope))
        self.assertIn('(axlDBCreatePropDictEntry "COPPER_FACTOR" "REAL" (list "shapes")', code)
        self.assertIn('(list (list "COPPER_FACTOR" 1.23456789))', code)
        self.assertNotIn('"1.23456789"', code)
        self.assertNotIn("1.2346", code)
        self.assertTrue(property_dictionary.value_matches("REAL", value))
        self.assertFalse(property_dictionary.value_matches("REAL", 5))
        self.assertFalse(property_dictionary.value_matches("REAL", 1.23456789))
        self.assertFalse(property_dictionary.value_matches("REAL", True))
        self.assertFalse(property_dictionary.value_matches("REAL", D("NaN")))
        self.assertFalse(property_dictionary.value_matches("REAL", D("1e101")))

        for invalid in (
            replace(definition, units="mm"),
            replace(definition, minimum=D("0")),
            replace(definition, maximum=D("2")),
            replace(definition, hidden=True),
        ):
            with self.subTest(definition=invalid), self.assertRaises(PlainEDAError):
                copper.validate(shape, copper.conductor_layers(board.technology), (invalid,))

        wrong_owner = replace(definition, objects=("symbols",))
        with self.assertRaises(PlainEDAError):
            copper.validate(shape, copper.conductor_layers(board.technology), (wrong_owner,))

    def test_real_shape_assignment_reader_returns_exact_decimal_only_for_shape_owner(self):
        definitions = (m.PropertyDefinition("COPPER_FACTOR", "REAL", ("shapes",)),)

        decoded = property_dictionary.read_assignments(
            (("COPPER_FACTOR", "1.23456789"),),
            definitions,
            Units("mm", 4),
            "shapes",
            "copper.shapes[TOP_NET,TOP]",
        )

        self.assertEqual(decoded, (m.Property("COPPER_FACTOR", D("1.23456789")),))
        with self.assertRaises(PlainEDAError) as caught:
            property_dictionary.read_assignments(
                (("COPPER_FACTOR", "1.23456789"),),
                definitions,
                Units("mm", 4),
                "nets",
                "nets[TOP_NET]",
            )
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_NATIVE_PROPERTIES_UNCLASSIFIED")

    def test_existing_real_net_declarations_and_assignments_remain_supported(self):
        definition = m.PropertyDefinition("NET_FACTOR", "REAL", ("nets",))

        self.assertIn(
            '(axlDBCreatePropDictEntry "NET_FACTOR" "REAL" (list "nets")',
            "\n".join(property_dictionary.plan((definition,))),
        )
        self.assertEqual(
            property_dictionary.read_assignments(
                (("NET_FACTOR", "1.23456789"),),
                (definition,),
                Units("mm", 4),
                "nets",
                "nets[NET_A]",
            ),
            (m.Property("NET_FACTOR", D("1.23456789")),),
        )

    def test_board_debug_preflight_accepts_scalar_real_only_for_shapes(self):
        with temporary_directory() as root:
            base = two_component_routed_region_board(root)
            shape = replace(
                base.copper.shapes[0],
                properties=(m.Property("COPPER_FACTOR", D("1.23456789")),),
            )
            authored = replace(
                base,
                copper=replace(base.copper, shapes=(shape, *base.copper.shapes[1:])),
                properties=m.BoardProperties(
                    definitions=(m.PropertyDefinition("COPPER_FACTOR", "REAL", ("shapes",)),)
                ),
            )
            port = type("ProfilePort", (), {"profile": TASK138_PROFILE})()
            engine._require_board_debug_scope(authored, port)

            invalid_value = replace(
                authored,
                copper=replace(
                    authored.copper,
                    shapes=(
                        replace(shape, properties=(m.Property("COPPER_FACTOR", 1.2),)),
                        *authored.copper.shapes[1:],
                    ),
                ),
            )
            with self.assertRaises(PlainEDAError) as caught:
                engine._require_board_debug_scope(invalid_value, port)
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_DEBUG_PROFILE_UNSUPPORTED")
            self.assertIn(
                "copper_shape_properties=NET_A/TOP:uncharacterized_value",
                caught.exception.diagnostic.location,
            )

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
            properties=(
                m.Property("COPPER_NOTE", "outer pour"),
                m.Property("COPPER_FACTOR", D("1.23456789")),
            ),
        )
        authored = replace(
            board,
            copper=replace(board.copper, shapes=(shape, *board.copper.shapes[1:])),
            properties=m.BoardProperties(
                definitions=(
                    m.PropertyDefinition("COPPER_NOTE", "STRING", ("shapes",)),
                    m.PropertyDefinition("COPPER_FACTOR", "REAL", ("shapes",)),
                )
            ),
        )
        changed = replace(
            authored,
            copper=replace(
                authored.copper,
                shapes=(
                    replace(
                        shape,
                        properties=(
                            m.Property("COPPER_NOTE", "outer pour"),
                            m.Property("COPPER_FACTOR", D("1.23456790")),
                        ),
                    ),
                    *authored.copper.shapes[1:],
                ),
            ),
        )

        with temporary_directory() as root:
            source = write_source(authored, root / "board.toml")
            loaded = load(source).value

        self.assertEqual(compare(authored, loaded), ())
        loaded_top = next(item for item in loaded.copper.shapes if item.net == shape.net)
        self.assertEqual(
            {item.name: item.value for item in loaded_top.properties},
            {
                "COPPER_NOTE": "outer pour",
                "COPPER_FACTOR": D("1.23456789"),
            },
        )
        self.assertNotEqual(compare(authored, changed), ())
