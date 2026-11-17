"""Typed Board REAL properties have a bounded placed-symbol owner route."""

import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

from plaineda.board import model as m
from plaineda.board.capabilities import Feature
from plaineda.board.comparison import compare
from plaineda.board.source import load, required_features, write_source
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units
from plaineda.native.allegro.board import components, property_dictionary
from plaineda.native.allegro.board.routing import plan
from plaineda.native.allegro.observation import Observation
from tests.fixtures.board_component import component_board
from tests.support import temporary_directory


def authored(root: Path, value: object = D("1.23457")) -> m.Board:
    board = component_board(root, 2)
    first, second = board.placement.components
    return replace(
        board,
        properties=m.BoardProperties(
            definitions=(m.PropertyDefinition("BOARD_SYMBOL_RATIO", "REAL", ("symbols",)),)
        ),
        placement=m.BoardPlacement(
            (
                replace(first, properties=(m.Property("BOARD_SYMBOL_RATIO", value),)),
                second,
            )
        ),
    )


def dictionary_observation(data_type="REAL", objects=("symbols",)) -> Observation:
    record = (
        "objType",
        "PropDict",
        "name",
        "BOARD_SYMBOL_RATIO",
        "dataType",
        data_type,
        "objects",
        objects,
        "range",
        (None, None),
        "units",
        None,
        "readOnly",
        True,
        "write",
        True,
        "useCount",
        1,
    )
    return Observation(
        "design",
        ("LAYOUT", "BOARD"),
        (),
        (),
        (),
        (
            ("property_user", ("BOARD_SYMBOL_RATIO",)),
            ("property_visibility", ("BOARD_SYMBOL_RATIO",)),
            ("property_definitions", (record,)),
        ),
    )


class BoardRealSymbolPropertyTests(unittest.TestCase):
    def test_exact_decimal_source_and_builder_value_are_not_unit_quantized(self):
        with temporary_directory() as root:
            expected = authored(Path(root), D("1.23456789"))
            manifest = write_source(expected, Path(root) / "board.toml")
            restored = load(manifest).value
            self.assertEqual(compare(expected, restored), ())
            self.assertEqual(
                restored.placement.components[0].properties,
                (m.Property("BOARD_SYMBOL_RATIO", D("1.23456789")),),
            )

            code = "\n".join(plan(expected))
            self.assertIn('axlDBCreatePropDictEntry "BOARD_SYMBOL_RATIO" "REAL"', code)
            self.assertIn('(list "BOARD_SYMBOL_RATIO" 1.23456789)', code)
            self.assertEqual(
                set(required_features(expected)),
                {
                    Feature.BLANK,
                    Feature.PLACEMENT,
                    Feature.PROPERTY_DICTIONARY,
                },
            )

    def test_reader_decodes_symbol_real_as_decimal_and_preserves_owner_scope(self):
        with temporary_directory() as root:
            board = authored(Path(root))
            definitions = property_dictionary.read(dictionary_observation(), board)
            self.assertEqual(
                definitions,
                (m.PropertyDefinition("BOARD_SYMBOL_RATIO", "REAL", ("symbols",)),),
            )
            self.assertEqual(
                components.read_symbol_properties(
                    (("BOARD_SYMBOL_RATIO", "1.23457"),),
                    {"board_symbol_ratio": definitions[0]},
                    Units("mm", 4),
                ),
                (m.Property("BOARD_SYMBOL_RATIO", D("1.23457")),),
            )
            self.assertEqual(
                property_dictionary.read_assignments(
                    (("BOARD_SYMBOL_RATIO", "1.23457"),),
                    definitions,
                    Units("mm", 4),
                    "symbols",
                    "R1",
                ),
                (m.Property("BOARD_SYMBOL_RATIO", D("1.23457")),),
            )
            with self.assertRaises(PlainEDAError):
                components.read_symbol_properties(
                    (("BOARD_SYMBOL_RATIO", "1.23457"),),
                    {"board_symbol_ratio": replace(definitions[0], objects=("pins",))},
                    Units("mm", 4),
                )

    def test_symbol_real_definition_is_not_accepted_for_pin_owner(self):
        with self.assertRaises(PlainEDAError):
            components.read_symbol_properties(
                (("BOARD_SYMBOL_RATIO", "1.23457"),),
                {
                    "board_symbol_ratio": m.PropertyDefinition(
                        "BOARD_SYMBOL_RATIO", "REAL", ("pins",)
                    )
                },
                Units("mm", 4),
            )

    def test_symbol_real_rejects_wrong_values_ranges_units_and_pin_owners(self):
        for value in (1, True, "1.23457", D("NaN")):
            with (
                self.subTest(value=value),
                temporary_directory() as root,
                self.assertRaises(PlainEDAError),
            ):
                plan(authored(Path(root), value))

        with self.assertRaises(PlainEDAError):
            property_dictionary.plan(
                (m.PropertyDefinition("BOARD_SYMBOL_RATIO", "REAL", ("pins",)),)
            )
        for definition in (
            m.PropertyDefinition("BOARD_SYMBOL_RATIO", "REAL", ("symbols",), units="ratio"),
            m.PropertyDefinition("BOARD_SYMBOL_RATIO", "REAL", ("symbols",), minimum=D(0)),
        ):
            with self.subTest(definition=definition), self.assertRaises(PlainEDAError):
                property_dictionary.plan((definition,))


if __name__ == "__main__":
    unittest.main()
