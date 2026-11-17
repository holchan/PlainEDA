"""Typed Board Net-owned REAL properties stay within their characterized scope."""

import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

from plaineda.board import model as m
from plaineda.board.capabilities import Feature
from plaineda.board.comparison import compare
from plaineda.board.source import blank, from_data, load, required_features, write_source
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units
from plaineda.native.allegro.board import property_dictionary
from plaineda.native.allegro.board.routing import plan
from plaineda.native.allegro.observation import Observation
from tests.support import temporary_directory


def authored(value: object = D("1.25"), objects: tuple[str, ...] = ("nets",)) -> m.Board:
    return replace(
        from_data(blank()),
        logical=m.BoardLogical(
            (m.Net("NET_A", properties=(m.Property("BOARD_NET_RATIO", value),)),)
        ),
        properties=m.BoardProperties(
            definitions=(m.PropertyDefinition("BOARD_NET_RATIO", "REAL", objects),)
        ),
    )


def dictionary_observation(data_type="REAL", objects=("nets",)) -> Observation:
    record = (
        "objType",
        "PropDict",
        "name",
        "BOARD_NET_RATIO",
        "dataType",
        data_type,
        "objects",
        objects,
        "range",
        None,
        "units",
        "",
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
            ("property_user", ("BOARD_NET_RATIO",)),
            ("property_visibility", ("BOARD_NET_RATIO",)),
            ("property_definitions", (record,)),
        ),
    )


class BoardRealNetPropertyTests(unittest.TestCase):
    def test_source_roundtrip_and_comparison_preserve_exact_real_value(self):
        expected = authored()
        changed = authored(D("2.5"))
        self.assertTrue(compare(expected, changed))
        with temporary_directory() as root:
            manifest = write_source(expected, Path(root) / "board.toml")
            restored = load(manifest).value
        self.assertEqual(compare(expected, restored), ())
        self.assertEqual(
            restored.logical.nets[0].properties,
            (m.Property("BOARD_NET_RATIO", D("1.25")),),
        )
        self.assertEqual(
            restored.properties.definitions,
            (m.PropertyDefinition("BOARD_NET_RATIO", "REAL", ("nets",)),),
        )

    def test_native_definition_is_limited_to_scalar_visible_net_scope(self):
        self.assertTrue(property_dictionary.plan(authored().properties.definitions))
        invalid_definitions = (
            m.PropertyDefinition("BOARD_NET_RATIO", "REAL", ("symbols",)),
            m.PropertyDefinition("BOARD_NET_RATIO", "REAL", ("pins",)),
            m.PropertyDefinition("BOARD_NET_RATIO", "REAL", ("vias",)),
            m.PropertyDefinition("BOARD_NET_RATIO", "REAL", ("nets", "pins")),
            m.PropertyDefinition("BOARD_NET_RATIO", "STRING_ID", ("nets",)),
            m.PropertyDefinition("BOARD_NET_RATIO", "REAL", ("nets",), hidden=True),
            m.PropertyDefinition("BOARD_NET_RATIO", "REAL", ("nets",), units="ratio"),
            m.PropertyDefinition("BOARD_NET_RATIO", "REAL", ("nets",), minimum=D("0")),
            m.PropertyDefinition("BOARD_NET_RATIO", "REAL", ("nets",), maximum=D("2")),
        )
        for definition in invalid_definitions:
            with self.subTest(definition=definition), self.assertRaises(PlainEDAError):
                property_dictionary.plan((definition,))

    def test_reader_enforces_real_declaration_and_exact_owner(self):
        definitions = property_dictionary.read(
            dictionary_observation(), from_data(blank())
        )
        self.assertEqual(definitions, (m.PropertyDefinition("BOARD_NET_RATIO", "REAL", ("nets",)),))
        assignment = property_dictionary.read_assignments(
            (("BOARD_NET_RATIO", "1.25"),), definitions, Units("mm", 4), "nets", "NET_A"
        )
        self.assertEqual(assignment, (m.Property("BOARD_NET_RATIO", D("1.25")),))

        for data_type, objects in (("REAL", ("symbols",)), ("BOOLEAN", ("nets",))):
            with self.subTest(data_type=data_type, objects=objects), self.assertRaises(
                PlainEDAError
            ):
                property_dictionary.read(
                    dictionary_observation(data_type, objects), from_data(blank())
                )
        for target_scope in ("symbols", "pins"):
            with self.subTest(target_scope=target_scope), self.assertRaises(PlainEDAError):
                property_dictionary.read_assignments(
                    (("BOARD_NET_RATIO", "1.25"),),
                    definitions,
                    Units("mm", 4),
                    target_scope,
                    "wrong-owner",
                )
        with self.assertRaises(PlainEDAError):
            property_dictionary.read_assignments(
                (("BOARD_NET_RATIO", True),), definitions, Units("mm", 4), "nets", "NET_A"
            )

    def test_builder_uses_real_scalar_and_rejects_mismatched_values_or_owners(self):
        code = "\n".join(plan(authored()))
        self.assertIn('"BOARD_NET_RATIO" "REAL"', code)
        self.assertIn('"BOARD_NET_RATIO" 1.25', code)
        self.assertEqual(
            set(required_features(authored())),
            {Feature.BLANK, Feature.LOGICAL, Feature.PROPERTY_DICTIONARY},
        )

        for value in (1, True, "1.25", D("NaN")):
            with self.subTest(value=value), self.assertRaises(PlainEDAError):
                plan(authored(value))
        for objects in (("symbols",), ("pins",)):
            with self.subTest(objects=objects), self.assertRaises(PlainEDAError):
                plan(authored(objects=objects))


if __name__ == "__main__":
    unittest.main()
