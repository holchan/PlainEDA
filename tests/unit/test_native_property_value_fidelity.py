"""Native property decoding preserves exact values or refuses unrepresentable units."""

import unittest
from dataclasses import replace
from decimal import ROUND_UP, Decimal, Inexact, Rounded, localcontext
from fractions import Fraction
from pathlib import Path

from plaineda.board import model as board
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, load
from plaineda.core.values import EntityId, Units
from plaineda.footprint.properties import Assignment, Definition
from plaineda.native.allegro import property_reader
from plaineda.native.allegro.board import property_dictionary
from plaineda.native.allegro.observation import read
from plaineda.native.allegro.properties import verify
from plaineda.native.allegro.property_values import decode
from tests.support import temporary_directory

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/native/properties.sexp"


class NativePropertyValueFidelityTests(unittest.TestCase):
    def test_design_unit_conversions_are_exact_or_explicitly_refused(self):
        scales = {"mm": "1", "mil": "0.0254", "in": "25.4", "um": "0.001"}
        scalar = "123456789.0000000000000000000000000001"
        for source, scale in scales.items():
            for target, target_scale in scales.items():
                exact = Fraction(scalar) * Fraction(scale) / Fraction(target_scale)
                denominator = exact.denominator
                for factor in (2, 5):
                    while denominator % factor == 0:
                        denominator //= factor
                for precision in (3, 28, 128):
                    with (
                        self.subTest(source=source, target=target, precision=precision),
                        localcontext() as context,
                    ):
                        context.prec = precision
                        context.rounding = ROUND_UP
                        context.traps[Inexact] = True
                        context.traps[Rounded] = True
                        context.clear_flags()
                        if denominator != 1:
                            with self.assertRaises(PlainEDAError) as caught:
                                decode(scalar + " " + source, "DESIGN_UNITS", Units(target, 0))
                            self.assertEqual(
                                caught.exception.diagnostic.code, "NON_TERMINATING_DECIMAL"
                            )
                        else:
                            value = decode(scalar + " " + source, "DESIGN_UNITS", Units(target, 0))
                            self.assertEqual(Fraction(value), exact)
                        self.assertFalse(context.flags[Inexact])
                        self.assertFalse(context.flags[Rounded])

    def test_terminating_conversion_beyond_number_bound_refuses_without_rounding(self):
        raw = "1." + "0" * 126 + "1"
        with self.assertRaises(PlainEDAError) as caught:
            decode(raw + " MIL", "DESIGN_UNITS", Units("mm", 4))
        self.assertEqual(caught.exception.diagnostic.code, "INVALID_NUMBER")

    def test_native_length_aliases_and_off_grid_values_remain_exact(self):
        for spelling in ("mil", "MIL", "mils", "MiLs"):
            with self.subTest(spelling=spelling):
                self.assertEqual(
                    decode("10 " + spelling, "DESIGN_UNITS", Units("mm", 0)),
                    Decimal("0.254"),
                )
        for spelling in ("mm", "MM"):
            self.assertEqual(
                decode("0.00001 " + spelling, "DESIGN_UNITS", Units("mm", 0)),
                Decimal("0.00001"),
            )
        for raw in ("1", "1 cm", "1 MM extra", ""):
            with self.subTest(raw=raw), self.assertRaises(PlainEDAError):
                decode(raw, "DESIGN_UNITS", Units("mm", 4))

    def test_mildegree_numeric_labels_boolean_presence_and_literal_strings(self):
        with localcontext() as context:
            context.prec = 3
            context.traps[Inexact] = True
            context.traps[Rounded] = True
            for suffix in ("degree", "degrees", "deg", "DEG"):
                self.assertEqual(
                    decode("0.123456789 " + suffix, "MILDEGREE", Units("mm", 4)),
                    Decimal("0.123456789"),
                )
            self.assertEqual(decode("0 count", "INTEGER", Units("mm", 4), "count"), 0)
            self.assertEqual(
                decode("1.23456789 ratio", "REAL", Units("mm", 4), "ratio"),
                Decimal("1.23456789"),
            )
            self.assertIs(decode(True, "BOOLEAN", Units("mm", 4)), True)
            for raw in ("", "  ", '001\n"quoted"\\literal', "1 MM", "false", "Ω"):
                for data_type in ("STRING", "STRING_ID", "NAME"):
                    self.assertEqual(decode(raw, data_type, Units("mm", 4)), raw)
        for raw, data_type, label in (
            ("0.1", "MILDEGREE", ""),
            ("1 rad", "MILDEGREE", ""),
            ("3.0001 count", "INTEGER", "count"),
            ("3 COUNT", "INTEGER", "count"),
            ("1.25 volts", "REAL", "ratio"),
            ("1.25", "REAL", "ratio"),
            (False, "BOOLEAN", ""),
            (None, "BOOLEAN", ""),
            (1, "BOOLEAN", ""),
            (0, "STRING", ""),
        ):
            with self.subTest(raw=raw, data_type=data_type), self.assertRaises(PlainEDAError):
                decode(raw, data_type, Units("mm", 4), label)

    def test_retained_dictionary_reader_refuses_nonterminating_length(self):
        observed = read(FIXTURE)
        root = replace(
            observed.object(observed.root),
            properties=(("MECH_PIN_TO_CONDUCTOR_SPACING", "1 MM"),),
        )
        with self.assertRaises(PlainEDAError) as caught:
            property_reader.read(replace(observed, objects=(root,)), Units("mil", 4), ())
        self.assertEqual(caught.exception.diagnostic.code, "NON_TERMINATING_DECIMAL")

        exact = replace(root, properties=(("MECH_PIN_TO_CONDUCTOR_SPACING", "10 MIL"),))
        decoded = property_reader.read(replace(observed, objects=(exact,)), Units("mm", 4), ())
        self.assertIn(
            Assignment("design", "MECH_PIN_TO_CONDUCTOR_SPACING", Decimal("0.254")),
            decoded.assignments,
        )

    def test_scoped_empty_literals_and_declared_units_survive_relocated_source(self):
        observed = read(FIXTURE)
        root = observed.object(observed.root)
        artwork = observed.object("native:object-1")
        observed = replace(
            observed,
            objects=(
                replace(root, properties=(*root.properties, ("peda_hidden", ""))),
                replace(
                    artwork, properties=(("PEDA_HIDDEN", "literal "), ("PEDA_REAL", "0 ratio"))
                ),
                replace(
                    artwork,
                    locator="native:object-2",
                    properties=(("PEDA_REAL", "1.25000001 ratio"),),
                ),
            ),
        )
        locators = (
            (EntityId("art:properties"), artwork.locator),
            (EntityId("art:other"), "native:object-2"),
        )
        decoded = property_reader.read(observed, Units("mm", 4), locators)
        assignments = {(row.target, row.property): row.value for row in decoded.assignments}
        self.assertEqual(assignments["design", "PEDA_HIDDEN"], "")
        self.assertEqual(assignments["art:properties", "PEDA_HIDDEN"], "literal ")
        self.assertEqual(assignments["art:properties", "PEDA_REAL"], Decimal(0))
        self.assertEqual(assignments["art:other", "PEDA_REAL"], Decimal("1.25000001"))
        self.assertEqual(
            next(row.units for row in decoded.definitions if row.name == "PEDA_REAL"), "ratio"
        )
        verify(
            decoded.definitions,
            decoded.assignments,
            Units("mm", 4),
            observed,
            {
                "art:properties": observed.object(artwork.locator),
                "art:other": observed.object("native:object-2"),
            },
        )
        with temporary_directory() as temporary:
            original = Path(temporary) / "original.toml"
            relocated = Path(temporary) / "relocated" / "properties.toml"
            original.write_text(dumps(decoded.document()), encoding="utf-8")
            relocated.parent.mkdir()
            original.rename(relocated)
            restored = load(relocated)
            self.assertEqual(Definition.read_all(restored), decoded.definitions)
            self.assertEqual(Assignment.read_all(restored), decoded.assignments)
            self.assertEqual(dumps(restored), dumps(decoded.document()))
        for definition in decoded.definitions:
            if definition.name == "PEDA_REAL":
                with self.assertRaises(PlainEDAError):
                    verify((replace(definition, units="other"),), (), Units("mm", 4), observed, {})
        duplicate = replace(
            root, properties=(("PEDA_INTEGER", "1 count"), ("peda_integer", "2 count"))
        )
        with self.assertRaises(PlainEDAError):
            property_reader.read(replace(observed, objects=(duplicate,)), Units("mm", 4), ())

    def test_board_custom_dictionary_gates_are_not_widened(self):
        base = board.PropertyDefinition("CUSTOM_NOTE", "STRING", ("shapes",))
        self.assertTrue(property_dictionary.plan((base,)))
        for unsupported in (
            replace(base, hidden=True),
            replace(base, units="label"),
            replace(base, minimum=Decimal(0)),
            replace(base, maximum=Decimal(10)),
        ):
            with self.subTest(definition=unsupported), self.assertRaises(PlainEDAError):
                property_dictionary.plan((unsupported,))


if __name__ == "__main__":
    unittest.main()
