"""Adversarial checks for the isolated DRA definition-to-TOML reconstruction probe."""

import sys
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "src"))

from dra_property_dictionary_rebuild_probe import (  # noqa: E402
    compare_definitions,
    definitions_from_observation,
    source_document,
)

from plaineda.core.diagnostics import PlainEDAError  # noqa: E402
from plaineda.core.document import dumps  # noqa: E402
from plaineda.native.allegro.observation import (  # noqa: E402
    Fields,
    NativeObject,
    NativeValue,
    Observation,
)


def record(
    name: str = "PEDA_UNUSED",
    *,
    data_type: str = "STRING_ID",
    objects: tuple[str, ...] = ("designs", "layouts"),
    hidden: bool = True,
    units: str | None = None,
    range_value: tuple[NativeValue, NativeValue] | None = None,
    use_count: int = 0,
    extra: tuple[tuple[str, NativeValue], ...] = (),
) -> NativeValue:
    values: list[NativeValue] = [
        "dataType", data_type,
        "name", name,
        "objType", "PropDict",
        "objects", objects,
        "range", range_value,
        "readOnly", True,
        "units", units,
        "useCount", use_count,
        "write", True,
    ]
    for key, value in extra:
        values.extend((key, value))
    return tuple(values)


def observation(
    rows: tuple[NativeValue, ...],
    *,
    visible: tuple[str, ...] = (),
    user: tuple[str, ...] = (),
) -> Observation:
    return Observation(
        "root",
        ("Symbol", "Footprint"),
        (NativeObject("root", Fields(()), None),),
        (),
        (),
        (
            ("property_definitions", rows),
            ("property_visibility", visible),
            ("property_user", user),
        ),
    )


class DRAPropertyDictionaryRebuildProbeTests(unittest.TestCase):
    def test_hidden_unused_string_id_converts_to_existing_toml_model(self):
        observed = observation((record(),))
        before = observed.inventory
        definitions = definitions_from_observation(observed, ("PEDA_UNUSED",))
        item = definitions[0]
        self.assertEqual(item.definition.name, "PEDA_UNUSED")
        self.assertEqual(item.definition.data_type, "STRING_ID")
        self.assertEqual(item.definition.objects, ("designs", "layouts"))
        self.assertTrue(item.definition.hidden)
        self.assertEqual(item.definition.units, "")
        self.assertIsNone(item.definition.minimum)
        self.assertIsNone(item.definition.maximum)
        self.assertEqual(item.use_count, 0)
        self.assertEqual(item.object_type, "PropDict")
        self.assertTrue(item.read_only)
        self.assertTrue(item.writable)

        document = source_document(definitions)
        self.assertEqual(dumps(document), dumps(source_document(definitions)))
        self.assertEqual(observed.inventory, before)
        definition_rows = document.require("definitions")
        self.assertNotIn("useCount", dumps(document))
        self.assertNotIn("readOnly", dumps(document))
        self.assertEqual(len(definition_rows), 1)

    def test_visible_user_definition_missing_from_binary_set_is_refused(self):
        observed = observation((record(),), user=("OTHER_VISIBLE",))
        with self.assertRaisesRegex(PlainEDAError, "not present in the binary-discovered"):
            definitions_from_observation(observed, ("PEDA_UNUSED",))

    def test_discovered_name_without_native_definition_is_refused(self):
        observed = observation(())
        with self.assertRaisesRegex(PlainEDAError, "could not be queried natively"):
            definitions_from_observation(observed, ("PEDA_UNUSED",))

    def test_unrelated_native_dictionary_rows_are_not_added_to_source(self):
        observed = observation(
            (
                record(),
                record(
                    "PACKAGE_HEIGHT_MAX",
                    data_type="REAL",
                    objects=("designs",),
                    hidden=False,
                    units="mm",
                    use_count=1,
                ),
            ),
            visible=("PACKAGE_HEIGHT_MAX",),
        )
        definitions = definitions_from_observation(observed, ("PEDA_UNUSED",))
        self.assertEqual(tuple(item.definition.name for item in definitions), ("PEDA_UNUSED",))
        self.assertEqual(len(source_document(definitions).require("definitions")), 1)

    def test_unknown_native_attribute_is_not_dropped_into_toml(self):
        observed = observation((record(extra=(("futureField", "opaque"),)),))
        with self.assertRaisesRegex(PlainEDAError, "cannot be represented without loss"):
            definitions_from_observation(observed, ("PEDA_UNUSED",))

    def test_missing_native_field_is_not_inferred(self):
        raw = list(record())
        index = raw.index("range")
        del raw[index : index + 2]
        observed = observation((tuple(raw),))
        with self.assertRaisesRegex(PlainEDAError, "cannot be represented without loss"):
            definitions_from_observation(observed, ("PEDA_UNUSED",))

    def test_duplicate_discovered_or_native_names_are_refused(self):
        with self.assertRaisesRegex(PlainEDAError, "empty or duplicated"):
            definitions_from_observation(observation((record(),)), ("PEDA_UNUSED", "peda_unused"))
        with self.assertRaisesRegex(PlainEDAError, "duplicated"):
            definitions_from_observation(
                observation((record(), record())), ("PEDA_UNUSED",)
            )

    def test_range_and_type_values_must_be_representable(self):
        observed = observation((record(range_value=(Decimal("1"), "bad")),))
        with self.assertRaises(PlainEDAError):
            definitions_from_observation(observed, ("PEDA_UNUSED",))
        observed = observation((record(data_type="UNKNOWN_NATIVE_TYPE"),))
        definitions = definitions_from_observation(observed, ("PEDA_UNUSED",))
        self.assertEqual(definitions[0].definition.data_type, "UNKNOWN_NATIVE_TYPE")
        with self.assertRaises(PlainEDAError):
            source_document(definitions)

    def test_semantic_mismatch_and_nonzero_unused_count_are_refused(self):
        expected = definitions_from_observation(observation((record(),)), ("PEDA_UNUSED",))
        actual = definitions_from_observation(
            observation((record(data_type="STRING"),)), ("PEDA_UNUSED",)
        )
        with self.assertRaisesRegex(PlainEDAError, "attributes differ"):
            compare_definitions(expected, actual, require_zero_use=frozenset({"PEDA_UNUSED"}))

        used = definitions_from_observation(
            observation((record(use_count=1),)), ("PEDA_UNUSED",)
        )
        with self.assertRaisesRegex(PlainEDAError, "nonzero useCount"):
            compare_definitions(expected, used, require_zero_use=frozenset({"PEDA_UNUSED"}))

    def test_use_count_for_other_properties_is_observed_but_not_definition_semantics(self):
        before = definitions_from_observation(
            observation((record("PEDA_USED", data_type="STRING", hidden=False, use_count=1),),
                        visible=("PEDA_USED",), user=("PEDA_USED",)),
            ("PEDA_USED",),
        )
        after = definitions_from_observation(
            observation((record("PEDA_USED", data_type="STRING", hidden=False, use_count=0),),
                        visible=("PEDA_USED",), user=("PEDA_USED",)),
            ("PEDA_USED",),
        )
        compare_definitions(before, after)
        self.assertEqual(before[0].use_count, 1)
        self.assertEqual(after[0].use_count, 0)


if __name__ == "__main__":
    unittest.main()
