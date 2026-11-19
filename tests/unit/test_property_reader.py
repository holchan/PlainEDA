"""Live property semantics include unused dictionaries and reject unknown owners."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Artwork, Circle, Entity, Kind, Point
from plaineda.footprint.properties import Assignment, Definition
from plaineda.native.allegro import metadata, property_reader
from plaineda.native.allegro import properties as native_properties
from plaineda.native.allegro.observation import Fields, NativeObject, observe, read
from plaineda.native.allegro.properties import verify
from plaineda.native.allegro.property_values import decode
from tests.fixtures.native_legacy_state import encode_legacy_state
from tests.support import temporary_directory


class PropertyReaderTests(unittest.TestCase):
    def setUp(self):
        self.observation = read(ROOT / "tests/fixtures/native/properties.sexp")
        self.units = Units("mm", 4)
        self.locators = ((EntityId("art:properties"), "native:object-1"),)

    def read(self, observation=None):
        return property_reader.read(observation or self.observation, self.units, self.locators)

    def test_standalone_text_property_uses_its_ephemeral_semantic_owner(self):
        dictionary = (
            "objType", "PropDict",
            "name", "TEXT_LOCAL_TAG",
            "dataType", "STRING",
            "objects", ("texts",),
            "range", (None, None),
            "units", None,
            "useCount", 1,
            "readOnly", None,
            "write", True,
        )
        original_definitions = dict(self.observation.inventory)["property_definitions"]
        text = NativeObject(
            "native:text-owner",
            Fields((("objType", "text"),)),
            (("TEXT_LOCAL_TAG", "reference note"),),
        )
        observed = replace(
            self.observation,
            objects=(*self.observation.objects, text),
            inventory=tuple(
                (key, value)
                if key != "property_definitions"
                else (key, (*original_definitions, dictionary))
                for key, value in self.observation.inventory
            ),
        )

        decoded = property_reader.read(
            observed,
            self.units,
            (*self.locators, (EntityId("text:runtime:0"), text.locator)),
        )

        self.assertIn(
            ("text:runtime:0", "TEXT_LOCAL_TAG", "reference note"),
            tuple((item.target, item.property, item.value) for item in decoded.assignments),
        )

    def inventory(self, name, value):
        return replace(
            self.observation,
            inventory=tuple(
                (key, value if key == name else data) for key, data in self.observation.inventory
            ),
        )

    def parameter_backing(self, enabled=False, conflict=False, override=False):
        root = self.observation.object(self.observation.root)
        square, suppressed = "SHAPE_SQUARECORNERS", "DYN_SHAPE_IGNORE_PAD_SUPPRESS"
        flags = (
            (square, "1" if enabled != conflict else "0"),
            (suppressed, "1" if enabled else "0"),
        )
        dictionaries = tuple(
            tuple(
                part
                for key, value in sorted(
                    {
                        "objType": "PropDict",
                        "name": name,
                        "dataType": "INTEGER",
                        "objects": ("designs", "layouts", "shapes")
                        if name == square
                        else ("designs", "layouts"),
                        "range": (None, None),
                        "units": None,
                        "useCount": 0,
                        "readOnly": True,
                        "write": None,
                    }.items()
                )
                for part in (key, value)
            )
            for name in (square, suppressed)
        )
        observed = self.inventory(
            "property_definitions",
            (*dict(self.observation.inventory)["property_definitions"], *dictionaries),
        )
        observed = replace(
            observed,
            objects=tuple(
                replace(item, properties=(*item.properties, *flags))
                if item is root
                else replace(item, properties=(*item.properties, (square, "1")))
                if override and item.locator == self.locators[0][1]
                else item
                for item in observed.objects
            ),
        )
        shapes = read(ROOT / "tests/fixtures/native/shape-parameters-blank.sexp")
        fields = dict(shapes.parameters)["shapeDynamic"]
        fields = Fields(
            tuple(
                (name, "Square" if enabled else "Round")
                if name == "padVoidCornerStyle"
                else (name, True if enabled else None)
                if name == "voidSuppressedPads"
                else (name, value)
                for name, value in fields.entries
            )
        )
        return replace(observed, parameters=(*observed.parameters, ("shapeDynamic", fields)))

    def test_global_parameter_backing_properties_have_one_verified_owner(self):
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                live = self.read(self.parameter_backing(enabled))
                self.assertFalse(
                    any(
                        item.property in property_reader.parameter_properties.NAMES
                        for item in live.assignments
                    )
                )
                self.assertFalse(
                    any(
                        item.name in property_reader.parameter_properties.NAMES
                        for item in live.definitions
                    )
                )
                self.assertEqual(
                    sum(item.reason == "parameter-field" for item in live.classified), 2
                )
        with self.assertRaises(PlainEDAError) as caught:
            self.read(self.parameter_backing(conflict=True))
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_PARAMETER_PROPERTY_MISMATCH")
        per_object = self.read(self.parameter_backing(override=True))
        self.assertIn(
            ("art:properties", "SHAPE_SQUARECORNERS", 1),
            tuple((item.target, item.property, item.value) for item in per_object.assignments),
        )

    def test_unused_hidden_definitions_and_unit_values_have_shared_semantics(self):
        live = self.read()
        by_name = {item.name: item for item in live.definitions}
        self.assertTrue(by_name["PEDA_UNUSED"].hidden)
        self.assertEqual(by_name["PEDA_UNUSED"].data_type, "STRING_ID")
        values = {(item.target, item.property): item.value for item in live.assignments}
        self.assertEqual(values[("design", "PEDA_INTEGER")], 3)
        self.assertEqual(values[("design", "DP_PHASE_TUNE_ANG_TOL")], D("0.125"))
        self.assertNotIn(("design", "MECH_PIN_TO_CONDUCTOR_SPACING"), values)
        self.assertEqual(values[("art:properties", "PEDA_REAL")], D("1.25"))
        self.assertNotIn(("design", "PEDA_FALSE"), values)
        self.assertEqual(Definition.read_all(live.document()), live.definitions)
        self.assertEqual(Assignment.read_all(live.document()), live.assignments)
        self.assertEqual(
            {item.reason for item in live.classified},
            {
                "owned-identity",
                "native-save-version",
                "native-save-author",
                "native-edit-time",
                "factory-property-default",
            },
        )
        self.assertFalse(any(item.name.startswith("PLAINEDA_") for item in live.definitions))

    def test_default_presence_witness_never_replaces_false_changed_or_missing_native_values(self):
        frame = metadata.read(self.observation)
        self.assertIsNotNone(frame)
        frame = replace(
            frame,
            catalog=replace(
                frame.catalog, property_presence=(("design", "MECH_PIN_TO_CONDUCTOR_SPACING"),)
            ),
        )
        observed = self.inventory("plaineda_state", encode_legacy_state(frame))

        def value(state):
            return next(
                item.value
                for item in self.read(state).assignments
                if item.property == "MECH_PIN_TO_CONDUCTOR_SPACING"
            )

        self.assertEqual(value(observed), D("0.2032"))
        root = observed.object(observed.root)
        changed = replace(
            observed,
            objects=tuple(
                replace(
                    item,
                    properties=tuple(
                        (name, "0.5 MM" if name == "MECH_PIN_TO_CONDUCTOR_SPACING" else raw)
                        for name, raw in item.properties
                    ),
                )
                if item is root
                else item
                for item in observed.objects
            ),
        )
        self.assertEqual(value(changed), D("0.5"))
        for raw in (False, None):
            invalid = replace(
                observed,
                objects=tuple(
                    replace(
                        item,
                        properties=tuple(
                            (name, raw if name == "MECH_PIN_TO_CONDUCTOR_SPACING" else old)
                            for name, old in item.properties
                        ),
                    )
                    if item is root
                    else item
                    for item in observed.objects
                ),
            )
            with self.subTest(raw=raw), self.assertRaises(PlainEDAError):
                self.read(invalid)
        missing = replace(
            observed,
            objects=tuple(
                replace(
                    item,
                    properties=tuple(
                        pair
                        for pair in item.properties
                        if pair[0] != "MECH_PIN_TO_CONDUCTOR_SPACING"
                    ),
                )
                if item is root
                else item
                for item in observed.objects
            ),
        )
        with self.assertRaises(PlainEDAError) as caught:
            self.read(missing)
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_PROPERTY_PRESENCE_MISMATCH")

    def test_live_value_edits_cannot_be_replaced_by_the_identity_catalog(self):
        root = self.observation.object(self.observation.root)
        changed = replace(
            root,
            properties=tuple(
                (name, "0.5 degree" if name == "DP_PHASE_TUNE_ANG_TOL" else value)
                for name, value in root.properties
            ),
        )
        observation = replace(
            self.observation,
            objects=tuple(
                changed if item.locator == root.locator else item
                for item in self.observation.objects
            ),
        )
        live = self.read(observation)
        self.assertEqual(
            next(
                item.value for item in live.assignments if item.property == "DP_PHASE_TUNE_ANG_TOL"
            ),
            D("0.5"),
        )

    def test_missing_hidden_entries_duplicate_definitions_and_unknown_fields_fail(self):
        records = dict(self.observation.inventory)["property_definitions"]
        missing = tuple(
            row for row in records if Fields.from_native(row).get("name") != "PEDA_UNUSED"
        )
        for rows in (
            missing,
            (*records, records[0]),
            ((*records[0], "futureField", True), *records[1:]),
        ):
            with self.subTest(rows=rows), self.assertRaises(PlainEDAError):
                self.read(self.inventory("property_definitions", rows))

    def test_administrative_classification_requires_the_native_dictionary(self):
        records = dict(self.observation.inventory)["property_definitions"]
        changed = []
        for row in records:
            fields = Fields.from_native(row)
            if fields.get("name") == "VERSION_ID":
                fields = Fields(tuple(sorted(dict(fields.entries, write=True).items())))
            changed.append(tuple(value for pair in fields.entries for value in pair))
        with self.assertRaisesRegex(PlainEDAError, "Administrative property dictionary differs"):
            self.read(self.inventory("property_definitions", tuple(changed)))
        with self.assertRaisesRegex(PlainEDAError, "no semantic owner"):
            property_reader.read(self.observation, self.units, ())

    def test_existing_dictionary_reuse_must_pass_metadata_and_value_judgment(self):
        live = self.read()
        identified = {"art:properties": self.observation.object("native:object-1")}
        verify(live.definitions, live.assignments, self.units, self.observation, identified)
        definition = next(item for item in live.definitions if item.name == "PEDA_REAL")
        for invalid in (
            replace(definition, data_type="INTEGER"),
            replace(definition, units="count"),
            replace(definition, hidden=True),
            replace(definition, maximum=D(50)),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(PlainEDAError):
                verify((invalid,), (), self.units, self.observation, identified)
        assignment = next(item for item in live.assignments if item.property == "PEDA_REAL")
        with self.assertRaisesRegex(PlainEDAError, "Persisted assignment differs"):
            verify(
                (definition,),
                (replace(assignment, value=D("1.2501")),),
                self.units,
                self.observation,
                identified,
            )

    def test_string_property_range_mismatch_names_its_definition_owner(self):
        definition = Definition(
            "PEDA_STRING_RANGE", "STRING", ("designs",), True, "", D("-2.5"), D("8.75")
        )
        record = (
            "write", True,
            "useCount", 0,
            "units", None,
            "range", None,
            "objType", "PropDict",
            "objects", ("designs", "layouts"),
            "name", "PEDA_STRING_RANGE",
            "dataType", "STRING",
            "readOnly", True,
        )
        observed = self.inventory(
            "property_definitions",
            (*dict(self.observation.inventory)["property_definitions"], record),
        )
        with self.assertRaises(PlainEDAError) as caught:
            native_properties.verify((definition,), (), self.units, observed, {})
        self.assertEqual(
            caught.exception.diagnostic.code, "NATIVE_PROPERTY_DEFINITION_MISMATCH"
        )
        self.assertEqual(caught.exception.diagnostic.location, "PEDA_STRING_RANGE")

    def test_unit_reading_is_explicit_and_never_discards_unknown_suffixes(self):
        self.assertEqual(decode("10 MIL", "DESIGN_UNITS", self.units), D("0.254"))
        self.assertEqual(decode("3 count", "INTEGER", self.units, "count"), 3)
        for raw, data_type, label in (
            ("10 cm", "DESIGN_UNITS", ""),
            ("3.2 count", "INTEGER", "count"),
            ("3 volts", "REAL", "count"),
            ("3 rad", "MILDEGREE", ""),
            (False, "BOOLEAN", ""),
        ):
            with self.subTest(raw=raw), self.assertRaises(PlainEDAError):
                decode(raw, data_type, self.units, label)

    def test_artwork_values_travel_in_the_managed_object_and_have_one_owner(self):
        entity = Entity(
            EntityId("art:properties"),
            Kind.CIRCLE,
            "PACKAGE GEOMETRY/ASSEMBLY_TOP",
            Circle(Point(D(0), D(0)), D(1)),
            properties=Table((("PEDA_HIDDEN", "Private authorship"), ("PEDA_REAL", "1.25 ratio"))),
        )
        art = Artwork("artwork:fixture", self.units, (entity,))
        routed = property_reader.route_artwork(self.read(), (art,))
        self.assertEqual(routed.artworks[0].entities[0].properties.require("PEDA_REAL"), D("1.25"))
        self.assertFalse(
            any(item.target == entity.id.value for item in routed.properties.assignments)
        )
        with self.assertRaisesRegex(PlainEDAError, "no owner"):
            property_reader.route_artwork(
                self.read(),
                (replace(art, entities=(replace(entity, properties=Table((("UNKNOWN", 1),))),)),),
            )

    def test_second_observation_reads_hidden_names_and_guards_the_input_generation(self):
        records = dict(self.observation.inventory)["property_definitions"]
        first = self.inventory(
            "property_definitions",
            tuple(row for row in records if Fields.from_native(row).get("name") != "PEDA_UNUSED"),
        )
        with temporary_directory() as root:
            source = root / "input.dra"
            source.write_bytes(b"owned observation test")
            runtime = Mock()
            with patch(
                "plaineda.native.allegro.observation.read", side_effect=(first, self.observation)
            ):
                self.assertEqual(observe(source, root / "read", runtime), self.observation)
            self.assertEqual(runtime.run.call_count, 2)
            self.assertIn('"PEDA_UNUSED"', runtime.run.call_args.args[1])
            runtime.reset_mock()

            def mutate(*args, **kwargs):
                if runtime.run.call_count == 2:
                    source.write_bytes(b"changed during observation")

            runtime.run.side_effect = mutate
            with (
                patch(
                    "plaineda.native.allegro.observation.read",
                    side_effect=(first, self.observation),
                ),
                self.assertRaisesRegex(PlainEDAError, "source changed"),
            ):
                observe(source, root / "changed", runtime)


if __name__ == "__main__":
    unittest.main()
