"""Techfile XML supplements ranges for already-observed STRING definitions."""

import unittest
from decimal import Decimal
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.allegro.observation import Fields, Observation
from plaineda.native.allegro.techfile_properties import (
    observe_string_ranges,
    parse_user_property_definitions,
    supplement_string_ranges,
)


def techfile(*attributes: str) -> bytes:
    rows = "".join(attributes)
    return (
        '<cft:root xmlns:cft="urn:cadence">'
        '<cft:xml-userPropertyDefinitions Name="userPropertyDefinitions">'
        '<root xmlns="http://www.cadence.com/xsd/dictionary">'
        f"{rows}"
        "</root></cft:xml-userPropertyDefinitions></cft:root>"
    ).encode()


def string_definition(
    name: str,
    *,
    storage: str = "String",
    value_type: str = "Scalar",
    range_xml: str = '<range Max="8.75" Min="-2.5"/>',
) -> str:
    return (
        f'<attribute Name="{name}"><value><data Storage="{storage}" Type="{value_type}"/>'
        f"{range_xml}</value></attribute>"
    )


def native_row(name: str, data_type: str, bounds=None, *, write=True, read_only=False):
    fields = {
        "objType": "PropDict",
        "readOnly": read_only,
        "name": name,
        "dataType": data_type,
        "objects": ("designs",),
        "range": bounds,
        "units": "",
        "useCount": 0,
        "write": write,
    }
    return tuple(value for pair in sorted(fields.items()) for value in pair)


def observation(*rows, users=()) -> Observation:
    return Observation(
        "design",
        ("PACKAGE", "Package Symbol"),
        (),
        (),
        (),
        (
            ("property_definitions", tuple(rows)),
            ("property_visibility", ()),
            ("property_user", tuple(users)),
        ),
    )


class TechfilePropertyTests(unittest.TestCase):
    def test_system_string_definition_without_user_property_skips_techfile_export(self):
        native = observation(native_row("LAST_SAVED_NAME", "STRING", write=None, read_only=True))

        observed = observe_string_ranges(
            Path("missing.dra"), Path("unused-techfile-evidence"), None, native
        )

        self.assertIs(observed, native)

    def test_user_string_definition_still_requires_a_native_dra(self):
        native = observation(native_row("PEDA_RANGE", "STRING"), users=("PEDA_RANGE",))

        with self.assertRaises(PlainEDAError) as caught:
            observe_string_ranges(
                Path("missing.dra"), Path("unused-techfile-evidence"), None, native
            )

        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_SOURCE_NOT_FOUND")

    def test_parser_preserves_exact_string_bounds(self):
        parsed = parse_user_property_definitions(techfile(string_definition("PEDA_RANGE")))

        definition = parsed["peda_range"]
        self.assertEqual(definition.name, "PEDA_RANGE")
        self.assertEqual(definition.storage, "String")
        self.assertEqual(definition.value_type, "Scalar")
        self.assertEqual(definition.bounds, (Decimal("-2.5"), Decimal("8.75")))

    def test_named_lookup_does_not_import_other_xml_definitions(self):
        parsed = parse_user_property_definitions(
            techfile(
                string_definition("PEDA_RANGE"),
                string_definition("PEDA_XML_ONLY"),
            ),
            names=("PEDA_RANGE",),
        )

        self.assertEqual(tuple(parsed), ("peda_range",))

    def test_xml_supplements_only_previously_observed_string_names(self):
        native = observation(
            native_row("PEDA_RANGE", "STRING"),
            native_row("PEDA_UNOBSERVED", "STRING"),
            native_row("LAST_SAVED_NAME", "STRING", write=None),
            native_row("PEDA_STRING_ID", "STRING_ID"),
        )
        parsed = parse_user_property_definitions(
            techfile(
                string_definition("PEDA_RANGE"),
                string_definition("PEDA_UNOBSERVED", range_xml=""),
                string_definition("PEDA_XML_ONLY"),
                string_definition("PEDA_STRING_ID"),
            )
        )

        enriched = supplement_string_ranges(native, parsed)
        records = dict(enriched.inventory)["property_definitions"]
        indexed = {Fields.from_native(row).get("name"): Fields.from_native(row) for row in records}
        self.assertEqual(indexed["PEDA_RANGE"].get("range"), (Decimal("-2.5"), Decimal("8.75")))
        self.assertIsNone(indexed["PEDA_UNOBSERVED"].get("range"))
        self.assertIsNone(indexed["LAST_SAVED_NAME"].get("range"))
        self.assertIsNone(indexed["PEDA_STRING_ID"].get("range"))
        self.assertNotIn("PEDA_XML_ONLY", indexed)

    def test_equal_native_and_xml_ranges_are_kept_without_rewriting_observation(self):
        original = observation(
            native_row("PEDA_RANGE", "STRING", (Decimal("-2.5"), Decimal("8.75")))
        )
        parsed = parse_user_property_definitions(techfile(string_definition("PEDA_RANGE")))

        self.assertIs(supplement_string_ranges(original, parsed), original)

    def test_disagreement_between_native_and_xml_range_fails_closed(self):
        original = observation(native_row("PEDA_RANGE", "STRING", (Decimal("-2"), Decimal("8.75"))))
        parsed = parse_user_property_definitions(techfile(string_definition("PEDA_RANGE")))

        with self.assertRaises(PlainEDAError) as caught:
            supplement_string_ranges(original, parsed)

        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_PROPERTY_DEFINITION_MISMATCH")
        self.assertEqual(caught.exception.diagnostic.location, "PEDA_RANGE")

    def test_xml_type_mismatch_for_observed_string_fails_closed(self):
        original = observation(native_row("PEDA_RANGE", "STRING"))
        parsed = parse_user_property_definitions(
            techfile(string_definition("PEDA_RANGE", storage="Integer"))
        )

        with self.assertRaises(PlainEDAError) as caught:
            supplement_string_ranges(original, parsed)

        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_PROPERTY_DEFINITION_MISMATCH")

    def test_authored_range_must_be_present_in_observation_and_techfile(self):
        original = observation(native_row("PEDA_RANGE", "STRING"))
        parsed = parse_user_property_definitions(techfile())

        with self.assertRaises(PlainEDAError) as caught:
            supplement_string_ranges(original, parsed, required_names=("PEDA_RANGE",))

        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_PROPERTY_DEFINITION_MISMATCH")

    def test_duplicate_names_and_malformed_ranges_are_rejected(self):
        duplicate = techfile(string_definition("PEDA_RANGE"), string_definition("peda_range"))
        invalid = techfile(string_definition("PEDA_RANGE", range_xml='<range Min="NaN"/>'))

        with self.assertRaises(PlainEDAError) as duplicate_error:
            parse_user_property_definitions(duplicate)
        with self.assertRaises(PlainEDAError) as invalid_error:
            parse_user_property_definitions(invalid)
        self.assertEqual(
            duplicate_error.exception.diagnostic.code,
            "NATIVE_PROPERTY_TECHFILE_AMBIGUOUS",
        )
        self.assertEqual(invalid_error.exception.diagnostic.code, "INVALID_NATIVE_PROPERTY")

    def test_missing_user_property_definitions_section_returns_empty_dict(self):
        xml = (
            b"<cft:root-Cadence-Allegro-Technology-File "
            b'xmlns:cft="http://www.cadence.com/xsd/wholeFile">'
            b'<cft:xml-Header Name="Header"/>'
            b"</cft:root-Cadence-Allegro-Technology-File>"
        )
        self.assertEqual(parse_user_property_definitions(xml), {})


if __name__ == "__main__":
    unittest.main()
