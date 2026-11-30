"""Ordinary layer keys survive native edits and rebuild without original inputs."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import freeze, load, sequence, table
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import (
    Artwork,
    Circle,
    Entity,
    Kind,
    Point,
    convert_artwork_units,
    entity_data,
)
from plaineda.footprint.sources import Sources
from plaineda.footprint.unit_conversion import convert_sources_units
from plaineda.native.allegro.attachment_reader import read as read_attachments
from plaineda.native.allegro.build import build
from plaineda.native.allegro.extraction import extract
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import artwork as compare_artwork
from plaineda.native.allegro.source_comparator import verify
from plaineda.native.allegro.source_reader import read as read_native_sources
from tests.fixtures.native_identities import entity_identity, read_metadata


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro gate.")
class NativeArtworkLayerKeyTests(unittest.TestCase):
    def test_artwork_unit_conversion_preserves_physical_geometry_after_native_reopen(self):
        root = ROOT / ".plaineda/native-tests/artwork-unit-conversion" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Artwork unit-conversion evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=120)
        source_units, target_units = Units("mm", 4), Units("mil", 4)
        circle_layer = "PACKAGE GEOMETRY/ASSEMBLY_TOP"
        shape_layer = "ETCH/TOP"
        circle = Entity(
            EntityId("circle:unit-conversion"),
            Kind.CIRCLE,
            circle_layer,
            Circle(Point(Decimal("25.4"), Decimal("-50.8")), Decimal("1.27")),
            Decimal("0.0254"),
        )
        body = Entity(
            EntityId("shape:unit-conversion"),
            Kind.SHAPE,
            shape_layer,
            Circle(Point(Decimal(0), Decimal(0)), Decimal("2.54")),
            filled=True,
        )
        hole = Entity(
            EntityId("void:unit-conversion"),
            Kind.VOID,
            shape_layer,
            Circle(Point(Decimal("0.254"), Decimal("0")), Decimal("0.0254")),
            parent=body.id.value,
        )
        original = replace(
            Sources.empty(EntityId("artwork-unit-conversion"), "Artwork units", source_units),
            design=Sources.empty(
                EntityId("artwork-unit-conversion"), "Artwork units", source_units
            ).design.with_field(
                "extents",
                table(
                    freeze(
                        {
                            "min_x": Decimal("-127"),
                            "min_y": Decimal("-127"),
                            "max_x": Decimal("127"),
                            "max_y": Decimal("127"),
                        }
                    )
                ),
            ),
            artworks=(
                Artwork(circle_layer, source_units, (circle,), circle_layer),
                Artwork(shape_layer, source_units, (body, hole), shape_layer),
            ),
        )
        conversion = convert_sources_units(original, target_units)
        self.assertTrue(conversion.report)
        self.assertTrue(all(not item.quantized for item in conversion.report))
        authored = conversion.sources.write(root / "authored", root / "state")

        built = build(authored, root / "converted.dra", root / "build-state", runtime)
        observed = observe(built.output, root / "independent-reopen", runtime)
        reopened = read_native_sources(observed, authored.id, authored.name).sources
        expected_artworks = {art.layer: art for art in conversion.sources.artworks}
        observed_artworks = {art.layer: art for art in reopened.artworks}
        self.assertEqual(set(observed_artworks), set(expected_artworks))
        for layer, expected_art in expected_artworks.items():
            self.assertEqual(compare_artwork(expected_art, observed_artworks[layer]), ())

        recovered_in_source_units = {}
        for art in reopened.artworks:
            converted_art, reverse_report = convert_artwork_units(art, source_units)
            self.assertTrue(all(not item.quantized for item in reverse_report))
            recovered_in_source_units[art.layer] = converted_art
        source_artworks = {art.layer: art for art in original.artworks}
        for layer, source_art in source_artworks.items():
            self.assertEqual(compare_artwork(source_art, recovered_in_source_units[layer]), ())

    def test_max_independent_build_reopens_to_same_supported_artwork(self):
        root = ROOT / ".plaineda/native-tests/max-independent-artwork" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Max-independent Artwork build evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=120)
        units = Units("mm", 4)
        circle = Entity(
            EntityId("circle:ordinary"),
            Kind.CIRCLE,
            "PACKAGE GEOMETRY/ASSEMBLY_TOP",
            Circle(Point(1, 2), Decimal("0.5")),
            Decimal("0.1"),
        )
        body = Entity(
            EntityId("shape:copper"),
            Kind.SHAPE,
            "ETCH/TOP",
            Circle(Point(0, 0), Decimal("2")),
            filled=True,
        )
        holes = tuple(
            Entity(
                EntityId(f"void:{side}"),
                Kind.VOID,
                "ETCH/TOP",
                Circle(Point(x, 0), Decimal("0.25")),
                parent=body.id.value,
            )
            for side, x in (("left", -1), ("right", 1))
        )
        source = replace(
            Sources.empty(EntityId("max-independent"), "Max-independent", units),
            artworks=(
                Artwork(circle.layer, units, (circle,), circle.layer),
                Artwork(body.layer, units, (body, *holes), body.layer),
            ),
        )
        authored = source.write(root / "authored", root / "state")
        first = build(authored, root / "independent.dra", root / "build-state", runtime)
        observed = observe(first.output, root / "independent-reopen", runtime)
        actual = read_native_sources(observed, authored.id, authored.name).sources
        expected = Sources.resolved(authored)
        expected_artwork = tuple(expected.artworks)
        actual_artwork = tuple(actual.artworks)
        self.assertEqual(len(expected_artwork), len(actual_artwork))
        for source_art, observed_art in zip(expected_artwork, actual_artwork, strict=True):
            self.assertEqual(compare_artwork(source_art, observed_art), ())
        inventory = dict(observed.inventory)
        definition_rows = inventory.get("property_definitions", ())
        {
            str(dict(zip(row[::2], row[1::2], strict=True)).get("name", "")).upper()
            for row in definition_rows
            if isinstance(row, tuple) and len(row) % 2 == 0
        }
        native_artwork = tuple(
            item
            for item in observed.objects
            if dict(item.attributes.entries).get("layer") in {circle.layer, body.layer}
            and dict(item.attributes.entries).get("objType") in {"circle", "shape", "polygon"}
        )
        self.assertTrue(native_artwork)
        self.assertTrue(all(not entity_identity(item) for item in native_artwork))

    def test_layer_keys_native_move_rebuild_and_incomplete_preview_refusal(self):
        root = ROOT / ".plaineda/native-tests/artwork-layer-keys" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Artwork layer-key evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=120)
        source = Sources.empty(EntityId("artwork-layer-keys"), "Layer keys", Units("mm", 4))
        layers = (
            "PACKAGE GEOMETRY/ASSEMBLY_TOP",
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            "PACKAGE GEOMETRY/ASSEMBLY_BOTTOM",
        )
        entities = tuple(
            Entity(
                EntityId(f"circle:{i}"),
                Kind.CIRCLE,
                layer,
                Circle(Point(i, 2), Decimal("0.5")),
                Decimal("0.1"),
            )
            for i, layer in enumerate(layers[:2], 1)
        )
        body = Entity(
            EntityId("shape:body"),
            Kind.SHAPE,
            "ETCH/TOP",
            Circle(Point(0, 0), Decimal("2")),
            filled=True,
        )
        holes = (
            Entity(
                EntityId("void:left"),
                Kind.VOID,
                "ETCH/TOP",
                Circle(Point(-1, 0), Decimal("0.25")),
                parent=body.id.value,
            ),
            Entity(
                EntityId("void:right"),
                Kind.VOID,
                "ETCH/TOP",
                Circle(Point(1, 0), Decimal("0.5")),
                parent=body.id.value,
            ),
        )
        source = replace(
            source,
            artworks=(
                Artwork("legacy:mixed", source.units, entities),
                Artwork(layers[2], source.units, (), layers[2]),
                Artwork("ETCH/TOP", source.units, (body, *holes), "ETCH/TOP"),
            ),
        )
        authored = source.write(root / "authored", root / "state")
        self.assertEqual({art.id for _, art in authored.artworks}, set(layers) | {"ETCH/TOP"})
        for path, _ in authored.artworks:
            self.assertIsNone(load(path).get("id"))
        first = build(authored, root / "first.dra", root / "state", runtime)
        independent = observe(first.output, root / "first-independent", runtime)
        frame = read_metadata(independent)
        self.assertIsNone(frame)
        inventory = dict(independent.inventory)
        dictionaries = inventory.get("property_definitions")
        self.assertIsInstance(dictionaries, tuple)
        {
            str(dict(zip(row[::2], row[1::2], strict=True)).get("name", "")).upper()
            for row in dictionaries
            if isinstance(row, tuple) and len(row) % 2 == 0
        }
        self.assertIsNone(inventory.get("exact_curves"))
        native_artwork = tuple(
            item
            for item in independent.objects
            if dict(item.attributes.entries).get("layer")
            in (
                *layers[:2],
                "ETCH/TOP",
            )
            and dict(item.attributes.entries).get("objType")
            in {"line", "arc", "path", "shape", "polygon"}
        )
        self.assertTrue(native_artwork)
        self.assertTrue(all(not entity_identity(item) for item in native_artwork))
        runtime.run(
            root / "causal-edit",
            "\n".join(
                (
                    "(setq changed 0)",
                    "(axlClearSelSet)",
                    '(axlSetFindFilter ?enabled (list "noall" "alltypes" "invisible")',
                    ' ?onButtons (list "alltypes" "invisible"))',
                    "(axlAddSelectAll)",
                    "(foreach obj (axlGetSelSet)",
                    ' (when (and (equal obj->layer "PACKAGE GEOMETRY/ASSEMBLY_TOP")',
                    '            (equal obj->objType "path"))',
                    '  (unless (axlTransformObject obj ?move 1:2) (error "MOVE_FAILED"))',
                    "  (setq changed (add1 changed))))",
                    '(unless (equal changed 1) (error "EXPECTED_ONE_CIRCLE"))',
                    "(axlClearSelSet)",
                    '(unless (axlSaveDesign ?design "edited.dra" ?noMru t ?noConfirm t)',
                    ' (error "SAVE_FAILED"))',
                )
            ),
            source=first.output,
            required=(
                "axlClearSelSet",
                "axlSetFindFilter",
                "axlAddSelectAll",
                "axlGetSelSet",
                "axlTransformObject",
                "axlSaveDesign",
            ),
        )
        edited = root / "causal-edit/edited.dra"
        extracted = extract(
            edited,
            root / "extracted",
            root / "extraction-state",
            runtime,
            mode="normal",
            artifact_tier="diagnostics",
        )
        recovered = extracted
        report = load(next((root / "extraction-state/extraction-reports").glob("*.toml")))
        self.assertEqual(report.require("operation_status"), "SUCCEEDED")
        self.assertEqual(report.require("quickview_json_reconstruction_candidate"), "ordinary-save")
        extraction_run = Path(report.require("diagnostics_path"))
        input_preview = next(
            item
            for item in read_attachments(extraction_run / "original-attachments")
            if item.name == "_QuickViewJson"
        )
        saved_preview = next(
            item
            for item in read_attachments(
                extraction_run / "quickview-reconstruction/saved-candidate/attachments"
            )
            if item.name == "_QuickViewJson"
        )
        self.assertEqual(input_preview.file.read_bytes(), saved_preview.file.read_bytes())
        moved = next(
            entity
            for _, art in recovered.artworks
            for entity in art.entities
            if entity.layer == layers[0]
        )
        self.assertEqual(moved.geometry, Circle(Point(2, 4), Decimal("0.5")))
        self.assertEqual(
            entity_data(
                next(
                    entity
                    for _, art in recovered.artworks
                    for entity in art.entities
                    if entity.layer == layers[1]
                )
            ).without("id", "parent"),
            entity_data(entities[1]).without("id", "parent"),
        )
        recovered_shapes = tuple(
            entity
            for _, art in recovered.artworks
            for entity in art.entities
            if entity.layer == "ETCH/TOP" and entity.kind is Kind.SHAPE
        )
        recovered_voids = tuple(
            entity
            for _, art in recovered.artworks
            for entity in art.entities
            if entity.layer == "ETCH/TOP" and entity.kind is Kind.VOID
        )
        self.assertEqual(len(recovered_shapes), 1)
        self.assertEqual(len(recovered_voids), 2)
        self.assertTrue(all(void.owner is recovered_shapes[0] for void in recovered_voids))
        self.assertEqual(
            {art.layer for _, art in recovered.artworks},
            set(layers[:2]) | {"ETCH/TOP"},
        )
        canonical = Sources.resolved(recovered)
        exported = canonical.write(root / "exported", root / "state")
        # Retire only this test's owned first-generation inputs.
        for name in (
            "authored",
            "extraction-state",
            "extracted",
            "causal-edit",
            "state",
            "first.dra",
        ):
            before, after = root / name, root / ("retired-" + name)
            self.assertTrue(before.resolve().is_relative_to(root.resolve()))
            self.assertTrue(after.resolve().is_relative_to(root.resolve()))
            before.rename(after)
        # Preserve the canonical footprint name across generations. Allegro derives
        # the extracted display name and footprint identity from the native design name.
        second = build(exported, root / "edited.dra", root / "second-state", runtime)
        second_independent = observe(second.output, root / "second-independent", runtime)
        final_sources = read_native_sources(
            second_independent, recovered.id, recovered.name
        ).sources
        final = final_sources.write(root / "second-readback", root / "second-state")
        self.assertEqual(verify(canonical, Sources.resolved(final)), ())
        self.assertEqual(final.semantic_digest, exported.semantic_digest)
        second_inventory = dict(second_independent.inventory)
        second_dictionaries = second_inventory.get("property_definitions")
        self.assertIsInstance(second_dictionaries, tuple)
        {
            str(dict(zip(row[::2], row[1::2], strict=True)).get("name", "")).upper()
            for row in second_dictionaries
            if isinstance(row, tuple) and len(row) % 2 == 0
        }
        self.assertIsNone(second_inventory.get("exact_curves"))
        rows = sequence(final.section("artwork").require("documents"))
        self.assertTrue(all(table(row).get("id") is None for row in rows))

    def test_artwork_void_ownership_without_private_identity(self):
        configured_root = os.environ.get("PLAINEDA_NATIVE_TEST_ROOT")
        evidence_root = (
            Path(configured_root) if configured_root else ROOT / ".plaineda/native-tests"
        )
        root = evidence_root / "artwork-void-owners" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Duplicate Artwork void-owner evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=120)
        units = Units("mm", 4)
        layer = "ETCH/TOP"
        # Distinct native geometry makes the owner relation observable without
        # inserting a private property or using occurrence IDs as a test oracle.
        left = Entity(
            None,
            Kind.SHAPE,
            layer,
            Circle(Point(-5, 0), Decimal("3")),
            filled=True,
        )
        right = Entity(
            None,
            Kind.SHAPE,
            layer,
            Circle(Point(5, 0), Decimal("3")),
            filled=True,
        )
        left_hole = Entity(
            None,
            Kind.VOID,
            layer,
            Circle(Point(-5, -1), Decimal("0.25")),
            owner=left,
        )
        right_hole = Entity(
            None,
            Kind.VOID,
            layer,
            Circle(Point(5, 1), Decimal("0.25")),
            owner=right,
        )
        authored_sources = replace(
            Sources.empty(EntityId("footprint:result"), "result", units),
            artworks=(Artwork(layer, units, (left, right, left_hole, right_hole), layer),),
        )
        authored = authored_sources.write(root / "authored", root / "state")
        first = build(authored, root / "result.dra", root / "state", runtime)
        first_observation = observe(first.output, root / "first-independent", runtime)

        def assert_private_identity_absent(observation):
            inventory = dict(observation.inventory)
            definitions = inventory.get("property_definitions")
            self.assertIsInstance(definitions, tuple)
            names = {
                str(dict(zip(row[::2], row[1::2], strict=True)).get("name", "")).upper()
                for row in definitions
                if isinstance(row, tuple) and len(row) % 2 == 0
            }
            self.assertNotIn("PEDA_VOID_OWNER", names)
            self.assertIsNone(inventory.get("exact_curves"))

        assert_private_identity_absent(first_observation)
        first_observation = observe(first.output, root / "first-independent-reopen", runtime)
        first_sources = read_native_sources(first_observation, authored.id, authored.name).sources
        first_source_package = first_sources.write(
            root / "first-source-only", root / "first-source-only-state"
        )
        first_sources = Sources.resolved(first_source_package)
        authored_sources = Sources.resolved(authored)
        authored_art = next(art for art in authored_sources.artworks if art.layer == layer)
        recovered_art = next(art for art in first_sources.artworks if art.layer == layer)
        # The sparse fixture has no authored stackup/settings/text-block domains;
        # Allegro supplies those native defaults. Compare the complete target Artwork
        # document here, then use the extracted package as the source-only generation
        # two baseline for the complete structured comparison.
        self.assertEqual(compare_artwork(authored_art, recovered_art), ())
        recovered_shapes = tuple(
            entity for entity in recovered_art.entities if entity.kind is Kind.SHAPE
        )
        recovered_voids = tuple(
            entity for entity in recovered_art.entities if entity.kind is Kind.VOID
        )
        self.assertEqual(len(recovered_shapes), 2)
        self.assertEqual(len(recovered_voids), 2)
        shapes_by_center = {entity.geometry.center.x: entity for entity in recovered_shapes}
        self.assertEqual(set(shapes_by_center), {Decimal(-5), Decimal(5)})
        holes_by_owner = {
            void.owner.geometry.center.x: void.geometry.center.x for void in recovered_voids
        }
        self.assertEqual(holes_by_owner, {Decimal(-5): Decimal(-5), Decimal(5): Decimal(5)})

        swapped_art = replace(
            recovered_art,
            entities=tuple(
                replace(
                    entity,
                    owner=shapes_by_center[
                        Decimal(5) if entity.owner.geometry.center.x == Decimal(-5) else Decimal(-5)
                    ],
                )
                if entity.kind is Kind.VOID
                else entity
                for entity in recovered_art.entities
            ),
        )
        swapped_sources = replace(
            first_sources,
            artworks=tuple(
                swapped_art if art.layer == layer else art for art in first_sources.artworks
            ),
        )
        with self.assertRaises(PlainEDAError):
            verify(swapped_sources, first_sources)

        artwork_source_path = (
            first_source_package.root
            / "footprint.sources"
            / "artwork"
            / "layers"
            / "etch"
            / "top.toml"
        )
        source_text = artwork_source_path.read_text(encoding="utf-8")
        self.assertNotIn("id =", source_text)
        self.assertNotIn("parent =", source_text)
        self.assertIn("[[entities.voids]]", source_text)

        generation_two = root / "generation-two"
        generation_two.mkdir()
        second = build(
            first_source_package,
            generation_two / "result.dra",
            root / "second-state",
            runtime,
        )
        second_observation = observe(second.output, root / "second-independent", runtime)
        assert_private_identity_absent(second_observation)
        second_sources = read_native_sources(second_observation, authored.id, authored.name).sources
        second_art = next(art for art in second_sources.artworks if art.layer == layer)
        self.assertEqual(compare_artwork(recovered_art, second_art), ())
        self.assertEqual(verify(first_sources, second_sources), ())

        second_source_package = second_sources.write(
            root / "second-canonical-source", root / "second-canonical-state"
        )

        def package_bytes(package):
            return {
                path.relative_to(package.root).as_posix(): path.read_bytes()
                for path in package.root.rglob("*")
                if path.is_file()
            }

        self.assertEqual(package_bytes(first_source_package), package_bytes(second_source_package))
