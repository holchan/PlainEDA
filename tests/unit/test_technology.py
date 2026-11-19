"""Typed stackup and mutation tests against a public native regression oracle."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import freeze, table
from plaineda.core.values import EntityId, Units
from plaineda.footprint.technology import Technology, convert_technology_units
from plaineda.native.allegro import technology
from plaineda.native.allegro.observation import Fields, read


class TechnologyTests(unittest.TestCase):
    def setUp(self):
        self.observation = read(ROOT / "tests/fixtures/native/technology.sexp")
        self.units = Units("mm", 4)
        self.artifact = EntityId("footprint:technology-fixture")
        self.model = technology.read(self.observation, self.units, self.artifact)

    def mutate(self, ordinal, field, value):
        locator = f"native:layer-{ordinal}"
        objects = []
        for item in self.observation.objects:
            if item.locator == locator:
                values = dict(item.attributes.entries)
                values[field] = value
                item = replace(item, attributes=Fields(tuple(sorted(values.items()))))
            objects.append(item)
        return replace(self.observation, objects=tuple(objects))

    def test_native_oracle_preserves_stackup_ids_aliases_precision_and_layer_ownership(self):
        self.assertEqual(len(self.model.stackup), 10)
        self.assertEqual(
            self.model.layers[0].id.value,
            "layer:layers:2af3785e86aa522cf7c68e6b8844de5d10735cea755aba0b44cb4dd71603e573",
        )
        self.assertEqual(self.model.stackup[4].embedded, "BODY_UP")
        self.assertEqual(self.model.stackup[6].constraint, "RF_REFERENCE")
        self.assertEqual(self.model.stackup[1].thickness, D("0.01234568"))
        self.assertEqual(Technology.read(self.model.document()).document(), self.model.document())
        self.assertEqual(
            Technology.read(self.model.document(compact=False)).document(compact=False),
            self.model.document(compact=False),
        )
        technology.verify(self.model, self.units, self.observation)

    def test_stackup_plan_uses_no_persisted_identity_and_binds_by_name_and_order(self):
        program = "\n".join(technology.plan(self.model))
        self.assertNotIn("PLAINEDA_ENTITY_ID", program)
        self.assertIn("setarray pedaEntities", program)

        markerless = replace(
            self.observation,
            objects=tuple(
                replace(item, properties=None)
                if item.attributes.get("objType") == "xsection"
                else item
                for item in self.observation.objects
            ),
        )
        technology.verify(self.model, self.units, markerless)
        owners = technology.identity_owners(self.model, markerless)
        self.assertEqual(
            tuple(identity for identity, _ in owners),
            tuple(layer.id for layer in self.model.stackup),
        )
        self.assertEqual(
            tuple(dict(item.attributes.entries).get("name") or "" for _, item in owners),
            tuple(layer.name for layer in self.model.stackup),
        )

    def test_judge_rejects_geometry_electrical_flags_functions_names_and_labels(self):
        for ordinal, field, value in (
            (1, "thickness", D("0.01234569")),
            (2, "tolMinus", D("0.003")),
            (2, "dielectricConst", "2.9"),
            (2, "conductivity", "540000 mho/cm"),
            (2, "diffSpacing", D("0.3")),
            (4, "embeddedAttach", "INDIRECT_ATTACH"),
            (4, "unusedPin", None),
            (4, "etchFactor", 226),
            (6, "layerId", "P5"),
            (6, "mfg", "Changed group"),
            (6, "negativeArtwork", None),
            (6, "siIgnore", None),
            (6, "name", "L5_SGND"),
            (6, "material", "DIFFERENT_MATERIAL"),
            (6, "shield", None),
            (7, "lossTangent", "0.04"),
        ):
            with self.subTest(field=field), self.assertRaises(PlainEDAError):
                technology.verify(self.model, self.units, self.mutate(ordinal, field, value))

    def test_material_library_name_case_is_canonicalized_after_native_reopen(self):
        objects = tuple(
            replace(
                item,
                attributes=Fields(
                    tuple(
                        sorted(
                            (
                                name,
                                value.upper()
                                if name == "material" and isinstance(value, str)
                                else value,
                            )
                            for name, value in item.attributes.entries
                        )
                    )
                ),
            )
            if item.attributes.get("objType") == "xsection"
            else item
            for item in self.observation.objects
        )
        canonicalized = replace(self.observation, objects=objects)
        technology.verify(self.model, self.units, canonicalized)
        with self.assertRaises(PlainEDAError):
            technology.verify(
                self.model,
                self.units,
                self.mutate(1, "material", "A_DIFFERENT_MATERIAL"),
            )

    def test_unknown_native_fields_units_and_invalid_combinations_cannot_be_dropped(self):
        for observed in (
            self.mutate(2, "futurePersistentField", "AUTHORED"),
            self.mutate(2, "conductivity", "550000 S/m"),
            self.mutate(2, "conductor", None),
            self.mutate(2, "maskLayer", "TOP"),
            self.mutate(2, "negativeArtwork", "true"),
            self.mutate(2, "diffCouplingType", None),
        ):
            with self.assertRaises(PlainEDAError):
                technology.read(observed, self.units, self.artifact)

    def test_membership_order_and_locks_are_checked(self):
        inventory = dict(self.observation.inventory)
        members = inventory["xsection_objects"]
        for replacement in (members[:-1], (members[0], members[2], members[1], *members[3:])):
            changed = inventory | {"xsection_objects": replacement}
            with self.assertRaises(PlainEDAError):
                technology.verify(
                    self.model,
                    self.units,
                    replace(self.observation, inventory=tuple(changed.items())),
                )
        changed = inventory | {"xsection_locks": ("value",)}
        with self.assertRaises(PlainEDAError):
            technology.verify(
                self.model, self.units, replace(self.observation, inventory=tuple(changed.items()))
            )

    def test_unwritable_and_type_scoped_settings_fail_before_native_execution(self):
        for ordinal, setting in (
            (2, {"suppress_unused_pins": True}),
            (2, {"shield": True}),
            (3, {"fill_material": "FR-4"}),
            (3, {"cut_layer": True}),
            (3, {"frequency_table": "materials/frequency.csv"}),
        ):
            layers = list(self.model.stackup)
            layers[ordinal] = replace(layers[ordinal], **setting)
            with self.assertRaises(PlainEDAError):
                technology.plan(replace(self.model, stackup=tuple(layers)))

    def test_layer_id_model_allows_three_characters_and_rejects_four(self):
        layer = self.model.stackup[6]
        accepted = list(self.model.stackup)
        accepted[6] = replace(layer, label="PWR")
        program = "\n".join(technology.plan(replace(self.model, stackup=tuple(accepted))))
        self.assertIn("?layerId \"PWR\"", program)

        with self.assertRaises(PlainEDAError) as caught:
            replace(layer, label="POWER")
        self.assertEqual(caught.exception.diagnostic.code, "XSECTION_LAYER_ID_TOO_LONG")
        self.assertEqual(caught.exception.diagnostic.location, layer.name)

    def test_duplicate_layer_ids_names_indices_and_impossible_topology_fail(self):
        document = self.model.document()
        layers = [
            row.with_field("id", layer.id.value).with_field("index", layer.index)
            for row, layer in zip(document.require("stackup"), self.model.stackup, strict=True)
        ]
        document = document.with_field("stackup", tuple(layers))
        for field, value in (("id", layers[0].require("id")), ("index", 0), ("kind", "SURFACE")):
            changed = [*layers]
            changed[2] = changed[2].with_field(field, value)
            with self.assertRaises(PlainEDAError):
                Technology.read(document.with_field("stackup", tuple(changed)))
        changed = [*layers]
        changed[6] = changed[6].with_field("name", "BOTTOM")
        with self.assertRaises(PlainEDAError):
            Technology.read(document.with_field("stackup", tuple(changed)))

    def test_drawing_layers_cannot_hide_physical_or_redundant_fields(self):
        document = self.model.document()
        layer = document.require("layers")[0]
        for field, value in (
            ("kind", "CONDUCTOR"),
            ("material", "COPPER"),
            ("thickness", D("0.035")),
            ("class", "BOARD GEOMETRY"),
            ("subclass", "NOTES"),
        ):
            with self.subTest(field=field), self.assertRaises(PlainEDAError):
                Technology.read(document.with_field("layers", (layer.with_field(field, value),)))

    def test_extra_drawing_layers_and_unindexed_physical_objects_fail_the_judge(self):
        inventory = dict(self.observation.inventory)
        layers = inventory["layers"]
        changed = inventory | {
            "layers": (*layers, ("MANUFACTURING", ("UNEXPECTED",), ("UNEXPECTED",)))
        }
        with self.assertRaises(PlainEDAError):
            technology.verify(
                self.model, self.units, replace(self.observation, inventory=tuple(changed.items()))
            )
        extra = replace(self.observation.objects[0], locator="native:unindexed-physical")
        extra = replace(extra, attributes=Fields((("objType", "xsection"),)))
        with self.assertRaises(PlainEDAError):
            technology.verify(
                self.model,
                self.units,
                replace(self.observation, objects=(*self.observation.objects, extra)),
            )

    def test_machine_roundoff_is_distinct_from_real_subgrid_physical_edits(self):
        thickness = self.model.stackup[1].thickness
        noise = self.mutate(1, "thickness", thickness + D("0.0000000000000001"))
        technology.verify(self.model, self.units, noise)
        for delta in (D("0.0000000001"), D("0.00000001"), D("0.0001")):
            with self.subTest(delta=delta), self.assertRaises(PlainEDAError):
                technology.verify(
                    self.model, self.units, self.mutate(1, "thickness", thickness + delta)
                )

    def test_source_uses_names_and_array_order_without_synthetic_keys(self):
        for compact in (False, True):
            document = self.model.document(compact=compact)
            for collection in ("layers", "stackup"):
                for row in document.require(collection):
                    self.assertIsNone(row.get("id"))
                    self.assertIsNone(row.get("index"))
            self.assertEqual(document.require("stackup")[6].require("label"), "P4")
            self.assertEqual(document.require("stackup")[6].require("constraint"), "RF_REFERENCE")
            restored = Technology.read(document)
            technology.verify(restored, self.units, self.observation)
            self.assertEqual(restored.document(compact=compact), document)

    def test_typed_stackup_dimensions_convert_without_changing_material_properties(self):
        converted, report = convert_technology_units(
            self.model, Units("mm", 4), Units("um", 6)
        )
        before, after = self.model.stackup[1], converted.stackup[1]
        self.assertEqual(after.thickness, D("12.345680"))
        self.assertEqual(after.tolerance_minus, before.tolerance_minus * D(1000))
        self.assertEqual(after.conductivity, before.conductivity)
        self.assertEqual(after.dielectric_constant, before.dielectric_constant)
        self.assertEqual(after.name, before.name)
        self.assertTrue(report)
        self.assertTrue(all(not row.quantized for row in report))

    def test_stackup_grid_loss_refuses_without_field_evidence(self):
        value = replace(
            self.model,
            stackup=(
                replace(self.model.stackup[0]),
                replace(self.model.stackup[1], thickness=D("0.01234567")),
                *self.model.stackup[2:],
            ),
        )
        with self.assertRaises(PlainEDAError) as caught:
            convert_technology_units(value, Units("mm", 4), Units("in", 4))
        self.assertEqual(caught.exception.diagnostic.code, "UNCHARACTERIZED_QUANTIZATION")

    def test_legacy_indices_migrate_to_array_order_and_mixed_contradictions_fail(self):
        document = self.model.document()
        rows = tuple(
            row.with_field("index", ordinal).with_field("id", f"legacy:{ordinal}")
            for ordinal, row in enumerate(document.require("stackup"))
        )
        legacy = document.with_field("stackup", tuple(reversed(rows)))
        self.assertEqual(Technology.read(legacy).document(), document)
        mixed = document.with_field("stackup", (rows[0], rows[2], *rows[2:]))
        with self.assertRaises(PlainEDAError) as caught:
            Technology.read(mixed)
        self.assertEqual(caught.exception.diagnostic.code, "DUPLICATE_LAYER_INDEX")
        mixed = document.with_field("stackup", (rows[0], rows[2], *document.require("stackup")[2:]))
        with self.assertRaises(PlainEDAError) as caught:
            Technology.read(mixed)
        self.assertEqual(caught.exception.diagnostic.code, "MIXED_LAYER_ORDER")

    def test_layer_assignment_targets_are_natural_or_structural_and_bind_only_known_keys(self):
        model = self.model
        source = table(
            freeze(
                {
                    "assignments": [
                        {
                            "target": model.layers[0].id.value,
                            "property": "NOTE",
                            "value": "layer:notes",
                        },
                        {"target": model.stackup[6].id.value, "set": "constraint"},
                        {"target": model.stackup[0].id.value, "set": "constraint"},
                        {"target": "missing-layer", "set": "constraint"},
                    ]
                }
            )
        )
        canonical = model.targets(source)
        self.assertEqual(
            tuple(row.require("target") for row in canonical.require("assignments")),
            (
                "technology.layers[name=BOARD GEOMETRY/PLAINEDA_NOTES]",
                "technology.stackup[name=L4_SGND]",
                "technology.stackup[index=0]",
                "missing-layer",
            ),
        )
        self.assertEqual(canonical.require("assignments")[0].require("value"), "layer:notes")
        self.assertEqual(model.targets(canonical, bind=True), source)
        restored = Technology.read(model.document())
        rebound = restored.targets(canonical, bind=True)
        self.assertEqual(
            rebound.require("assignments")[1].require("target"), restored.stackup[6].id.value
        )
        self.assertEqual(restored.targets(rebound), canonical)

    def test_drawing_name_collision_is_case_insensitive(self):
        document = self.model.document()
        row = document.require("layers")[0]
        changed = document.with_field(
            "layers", (row, row.with_field("name", row.require("name").lower()))
        )
        with self.assertRaises(PlainEDAError) as caught:
            Technology.read(changed)
        self.assertEqual(caught.exception.diagnostic.code, "DUPLICATE_LAYER_NAME")

    def test_drawing_subclass_array_order_is_canonical_and_not_name_sorted(self):
        first = self.model.layers[0]
        rows = (
            replace(first, name="BOARD GEOMETRY/Z_LAST", index=0),
            replace(first, name="BOARD GEOMETRY/A_FIRST", index=1),
        )
        authored = Technology(rows, ())
        self.assertEqual(
            tuple(row.require("name") for row in authored.document().require("layers")),
            ("BOARD GEOMETRY/Z_LAST", "BOARD GEOMETRY/A_FIRST"),
        )
        self.assertEqual(Technology.read(authored.document()).document(), authored.document())

    def test_custom_drawing_native_fields_roundtrip_through_typed_source_and_plan(self):
        native_name = "BOARD GEOMETRY/PLAINEDA_NOTES"
        record = Fields(
            tuple(
                sorted(
                    {
                        "objType": "paramLayer",
                        "name": "PLAINEDA_NOTES",
                        "parentName": "BOARD GEOMETRY",
                        "number": 0,
                        "userDefined": True,
                        "isEtch": True,
                        "drcPhotoType": "negative",
                        "nextLayer": "NCROUTE_PATH",
                        "thickness": None,
                        "fillinMaterial": None,
                        "material": None,
                        "type": None,
                        "color": 3,
                        "pattern": 0,
                        "visible": True,
                    }.items()
                )
            )
        )
        selector = "paramLayerGroup:" + native_name.replace("/", "/paramLayer:")
        observed = replace(
            self.observation,
            parameters=(*self.observation.parameters, (selector, record)),
        )
        restored = technology.read(observed, self.units, self.artifact)
        layer = next(layer for layer in restored.layers if layer.name == native_name)
        self.assertTrue(layer.is_etch)
        self.assertEqual(layer.drc_photo_type, "negative")
        self.assertEqual(layer.next_layer, "NCROUTE_PATH")
        canonical = restored.document()
        restored_again = Technology.read(canonical)
        self.assertEqual(restored_again.document(), canonical)
        self.assertEqual(canonical.require("layers")[0].require("is_etch"), True)
        self.assertEqual(canonical.require("layers")[0].require("drc_photo_type"), "negative")
        self.assertEqual(canonical.require("layers")[0].require("next_layer"), "NCROUTE_PATH")
        with self.assertRaises(PlainEDAError) as caught:
            technology.plan(restored)
        self.assertEqual(
            caught.exception.diagnostic.code, "NATIVE_DRAWING_LAYER_STATE_UNSUPPORTED"
        )
        self.assertIn(native_name, caught.exception.diagnostic.location)

    def test_drawing_layer_plan_refuses_read_only_state_before_native_mutation(self):
        nondefault = replace(
            self.model,
            layers=(
                replace(
                    self.model.layers[0],
                    is_etch=True,
                    drc_photo_type="negative",
                    next_layer="NEXT",
                ),
            ),
        )
        with self.assertRaises(PlainEDAError) as caught:
            technology.plan(nondefault)
        self.assertEqual(
            caught.exception.diagnostic.code, "NATIVE_DRAWING_LAYER_STATE_UNSUPPORTED"
        )

    def test_numeric_native_name_is_distinct_from_an_unnamed_structural_position(self):
        document = self.model.document()
        rows = list(document.require("stackup"))
        rows[4] = rows[4].with_field("name", "0")
        value = Technology.read(document.with_field("stackup", tuple(rows)))
        self.assertNotEqual(value.stackup[0].id, value.stackup[4].id)
        self.assertEqual(
            value.selectors()[value.stackup[0].id.value], "technology.stackup[index=0]"
        )
        self.assertEqual(value.selectors()[value.stackup[4].id.value], "technology.stackup[name=0]")

    def test_eleven_physical_projections_are_derived_but_pad_masks_and_custom_layers_survive(self):
        inventory = dict(self.observation.inventory)
        companion_classes = (
            "ETCH",
            "PIN",
            "VIA CLASS",
            "DRC ERROR CLASS",
            "ROUTE KEEPOUT",
            "VIA KEEPOUT",
            "ANTI ETCH",
            "BOUNDARY",
            "CONSTRAINT REGION",
            "PLAN",
            "CAVITY",
        )
        projections = tuple(
            (name, ("L3_SIG", "USER_MASK") if name == "PIN" else ("L3_SIG",), ("L3_SIG",))
            for name in companion_classes
        )
        changed = inventory | {
            "layers": (*inventory["layers"], *projections),
            "user_masks": ("USER_MASK",),
        }
        result = technology.read(
            replace(self.observation, inventory=tuple(changed.items())), self.units, self.artifact
        )
        self.assertEqual(
            {(layer.name, layer.kind) for layer in result.layers},
            {
                ("BOARD GEOMETRY/PLAINEDA_NOTES", "NON_CONDUCTOR"),
                ("PIN/USER_MASK", "PAD_MASK"),
            },
        )
        plan = "\n".join(technology.plan(result))
        self.assertIn("axlPadUserMaskLayers 'create", plan)
        self.assertIn('axlLayerCreateNonConductor "BOARD GEOMETRY/PLAINEDA_NOTES"', plan)
        self.assertNotIn('axlLayerCreateNonConductor "PIN/USER_MASK"', plan)


if __name__ == "__main__":
    unittest.main()
