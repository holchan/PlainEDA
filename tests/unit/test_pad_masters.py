"""Named pad geometry has one owner, editable source and explicit dependencies."""

import shutil
import sys
import tomllib
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, sequence, table
from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId
from plaineda.footprint import artwork_io
from plaineda.footprint.artwork import Arc, Artwork, Circle, Entity, Kind, Point
from plaineda.footprint.artwork import Path as GeometryPath
from plaineda.footprint.contacts import NamedFigure, Padstack
from plaineda.footprint.masters import translate
from plaineda.footprint.package import read
from plaineda.footprint.sources import Sources
from plaineda.native.allegro import master_compiler
from plaineda.native.allegro.master_compiler import plan as master_plan
from plaineda.native.allegro.runtime import RunResult, Runtime
from plaineda.native.allegro.source_comparator import masters
from tests.fixtures.pad_masters import sources
from tests.support import temporary_directory


class PadMasterTests(unittest.TestCase):
    def test_diagnostics_runtime_preserves_compiled_master_for_its_resource_consumer(self):
        with temporary_directory() as root:
            footprint = sources().write(root / "sources", root / "state")

            def run_once(_native, directory, *_args, **_kwargs):
                directory.mkdir()
                for name in ("PDM_SHAPE.ssm", "PDM_FLASH.fsm", "result.dra"):
                    (directory / name).write_bytes(name.encode("ascii"))
                return RunResult(0, 0.0, (), directory)

            runtime = Runtime(root / "cadence", "Allegro_Test", artifact_tier="diagnostics")
            with (
                patch(
                    "plaineda.native.allegro.runtime.tempfile.gettempdir",
                    return_value=str(root),
                ),
                patch.object(Runtime, "_run", autospec=True, side_effect=run_once),
            ):
                resources = master_compiler.materialize(
                    footprint, root / "master-staging", runtime
                )

            self.assertEqual(
                [item.name.value for item in resources], ["PDM_SHAPE.ssm", "PDM_FLASH.fsm"]
            )

    def test_same_basename_master_roles_and_legacy_layers_survive_relocation(self):
        authored = sources()
        basename = "PDM_COMMON"
        named_masters = tuple(replace(master, name=basename) for master in authored.masters)
        recipe = authored.padstacks[0]
        pads = tuple(replace(pad, detail=NamedFigure(basename)) for pad in recipe.pads)
        layers = ("PACKAGE GEOMETRY/SILKSCREEN_TOP", "PACKAGE GEOMETRY/ASSEMBLY_TOP")
        legacy = Artwork(
            "artwork:legacy-mixed",
            authored.units,
            tuple(
                Entity(
                    EntityId(f"legacy:{index}"),
                    Kind.CIRCLE,
                    layer,
                    Circle(Point(D(index), D(2)), D(index + 1)),
                )
                for index, layer in enumerate(layers)
            ),
        )
        authored = replace(
            authored,
            masters=named_masters,
            padstacks=(replace(recipe, pads=pads),),
            artworks=(legacy,),
        )
        with temporary_directory() as root:
            written = authored.write(root / "source", root / "state")
            shutil.copytree(written.root, root / "relocated")
            shutil.rmtree(written.root)
            loaded = read(root / "relocated")
            self.assertEqual(loaded.semantic_digest, written.semantic_digest)
            self.assertEqual(
                {master.kind: artwork_io.source_data(master.artwork) for master in loaded.masters},
                {master.kind: artwork_io.source_data(master.artwork) for master in named_masters},
            )
            self.assertEqual(
                {
                    (pad.shape, pad.detail.master)
                    for pad in Padstack.read(loaded.padstacks[0].document).pads
                },
                {("SHAPE", basename), ("FLASH", basename)},
            )
            self.assertEqual(len(loaded.artworks), 2)
            self.assertEqual(
                {art.layer: artwork_io.source_data(art) for _, art in loaded.artworks},
                {art.layer: artwork_io.source_data(art) for art in artwork_io.by_layer((legacy,))},
            )
            for master in named_masters:
                duplicate = replace(master, name=basename.lower())
                invalid = replace(authored, masters=(*named_masters, duplicate))
                before = content_digest(loaded.root)
                with self.subTest(role=master.kind), self.assertRaises(PlainEDAError) as caught:
                    invalid.write(loaded.root, root / "state", replace=True)
                self.assertEqual(caught.exception.diagnostic.code, "DUPLICATE_MASTER")
                self.assertEqual(content_digest(loaded.root), before)

    def test_simple_master_plan_omits_private_identity_transport(self):
        with temporary_directory() as root:
            footprint = sources().write(root / "sources", root / "state")

        program = master_plan(footprint, footprint.masters[0])

        self.assertNotIn("axlDBCreatePropDictEntry", program)

    def test_master_entity_property_uses_semantic_owner_transport(self):
        with temporary_directory() as root:
            footprint = sources().write(root / "sources", root / "state")

        master = footprint.masters[0]
        entity = replace(
            master.artwork.entities[0], properties=table(freeze({"REVIEW": "visible"}))
        )
        keyed_master = replace(master, artwork=replace(master.artwork, entities=(entity,)))

        program = master_plan(footprint, keyed_master)

        self.assertNotIn("axlDBCreatePropDictEntry", program)

    def test_registration_translation_preserves_arcs_when_endpoint_crosses_old_center(self):
        original = GeometryPath((Arc(Point(D(2), D(0)), Point(D(0), D(2)), Point(D(0), D(0))),))
        moved = translate(original, Point(D(-2), D(0)))
        self.assertEqual(
            moved, GeometryPath((Arc(Point(D(0), D(0)), Point(D(-2), D(2)), Point(D(-2), D(0))),))
        )
        self.assertEqual(translate(moved, Point(D(2), D(0))), original)

    def test_portable_sources_reference_editable_geometry_without_duplicate_dimensions(self):
        with temporary_directory() as root:
            source = sources()
            package = source.write(root / "sources", root / "state")
            self.assertEqual(
                tuple(artwork_io.source_data(master.artwork) for master in package.masters),
                tuple(artwork_io.source_data(master.artwork) for master in source.masters),
            )
            self.assertEqual(package.artworks, ())
            recipe = Padstack.read(package.padstacks[0].document)
            self.assertEqual(recipe.document(), source.padstacks[0].document())
            for row in sequence(recipe.document().require("pads")):
                self.assertIsNotNone(table(row).get("master"))
                if table(row).require("shape") == "SHAPE":
                    self.assertIsNone(table(row).get("width"))
                    self.assertIsNone(table(row).get("height"))
                else:
                    self.assertEqual(table(row).require("width"), D(6))
                    self.assertEqual(table(row).require("height"), D(6))
            self.assertTrue(all(p.suffix in {".toml"} for p, _ in package.inputs if p.is_file()))
            self.assertEqual(package.semantic_digest, read(package.root).semantic_digest)

    def test_new_master_toml_uses_only_native_name_and_role_references(self):
        with temporary_directory() as root:
            package = sources().write(root / "sources", root / "state")
            index_path = package.root / "footprint.sources" / "artwork.toml"
            index_text = index_path.read_text(encoding="utf-8")
            index = tomllib.loads(index_text)
            rows = index["documents"]
            self.assertEqual(
                {(row["name"], row["role"]) for row in rows},
                {("PDM_SHAPE", "SHAPE"), ("PDM_FLASH", "FLASH")},
            )
            for row in rows:
                self.assertNotIn("id", row)
                self.assertNotIn("layer", row)
                source_text = (package.root / "footprint.sources" / row["file"]).read_text(
                    encoding="utf-8"
                )
                self.assertNotIn("id =", source_text)
                self.assertNotIn("master:", source_text)
            recipe_path = package.root / "footprint.sources" / "padstacks" / "PDM_PAD.toml"
            recipe_text = recipe_path.read_text(encoding="utf-8")
            recipe = tomllib.loads(recipe_text)
            self.assertEqual({pad["master"] for pad in recipe["pads"]}, {"PDM_SHAPE", "PDM_FLASH"})
            self.assertNotIn("master:", recipe_text)
            self.assertTrue(all("id" not in pad and "index" not in pad for pad in recipe["pads"]))

    def test_role_scopes_natural_name_and_ambiguous_same_role_names_fail_closed(self):
        with temporary_directory() as root:
            authored = sources()
            shape, flash = authored.masters
            common_name = "PDM_COMMON"
            pads = tuple(
                replace(pad, detail=NamedFigure(common_name)) for pad in authored.padstacks[0].pads
            )
            same_name_by_role = replace(
                authored,
                masters=(replace(shape, name=common_name), replace(flash, name=common_name)),
                padstacks=(replace(authored.padstacks[0], pads=pads),),
            )
            package = same_name_by_role.write(root / "typed", root / "state")
            self.assertEqual(
                {master.source_key for master in package.masters},
                {
                    "padmasters[name=PDM_COMMON,role=SHAPE]",
                    "padmasters[name=PDM_COMMON,role=FLASH]",
                },
            )
            duplicate_shape = replace(shape, name=common_name.casefold())
            ambiguous = replace(
                same_name_by_role,
                masters=(
                    replace(shape, name=common_name),
                    duplicate_shape,
                    replace(flash, name=common_name),
                ),
            )
            with self.assertRaises(PlainEDAError):
                ambiguous.write(root / "typed", root / "state", replace=True)

    def test_legacy_master_ids_migrate_only_through_a_unique_manifest_map(self):
        with temporary_directory() as root:
            package = sources().write(root / "legacy", root / "state")
            shape, _ = sources().masters
            legacy_id = "master:old-shape-key"
            index_path = package.root / "footprint.sources" / "artwork.toml"
            index = tomllib.loads(index_path.read_text(encoding="utf-8"))
            shape_row = next(row for row in index["documents"] if row["role"] == "SHAPE")
            shape_row["id"] = legacy_id
            index_path.write_text(dumps(freeze(index)), encoding="utf-8", newline="\n")
            legacy_artwork = replace(shape.artwork, id=legacy_id)
            bundle = package.root / "footprint.sources"
            artwork_io.write(bundle / shape_row["file"], legacy_artwork, preserve_id=True)
            recipe_path = bundle / "padstacks" / "PDM_PAD.toml"
            recipe_path.write_text(
                recipe_path.read_text(encoding="utf-8").replace(
                    'master = "PDM_SHAPE"', f'master = "{legacy_id}"'
                ),
                encoding="utf-8",
                newline="\n",
            )

            migrated = read(package.root)
            self.assertEqual(
                next(
                    pad.detail.master
                    for pad in Padstack.read(migrated.padstacks[0].document).pads
                    if pad.shape == "SHAPE"
                ),
                "PDM_SHAPE",
            )
            Sources.resolved(migrated).write(root / "migrated", root / "state")
            canonical_index = tomllib.loads(
                (root / "migrated" / "footprint.sources" / "artwork.toml").read_text(
                    encoding="utf-8"
                )
            )
            self.assertTrue(all("id" not in row for row in canonical_index["documents"]))
            canonical_recipe = tomllib.loads(
                (root / "migrated" / "footprint.sources" / "padstacks" / "PDM_PAD.toml").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(
                {row["master"] for row in canonical_recipe["pads"]},
                {"PDM_SHAPE", "PDM_FLASH"},
            )
            recipe_path.write_text(
                recipe_path.read_text(encoding="utf-8").replace(legacy_id, "master:unresolved"),
                encoding="utf-8",
                newline="\n",
            )
            with self.assertRaises(PlainEDAError):
                read(package.root)

    def test_artwork_edits_change_the_master_and_semantic_digest(self):
        with temporary_directory() as root:
            source = sources()
            package = source.write(root / "sources", root / "state")
            old_digest = package.semantic_digest
            section = next(item for item in package.sections if item.name == "artwork")
            path = dict(section.resources)[source.masters[0].source_key]
            master = source.masters[0]
            outer = master.artwork.entities[0]
            edited = replace(outer, geometry=replace(outer.geometry, center=Point(D(1), D(2))))
            artwork_io.write(path, replace(master.artwork, entities=(edited,)), preserve_id=True)
            actual = read(package.root)
            self.assertNotEqual(old_digest, actual.semantic_digest)
            self.assertEqual(
                artwork_io.source_data(actual.masters[0].artwork),
                artwork_io.source_data(replace(master.artwork, entities=(edited,))),
            )
            self.assertEqual(actual.padstacks, package.padstacks)

    def test_missing_kind_mismatched_and_duplicate_masters_preserve_the_destination(self):
        with temporary_directory() as root:
            source = sources()
            package = source.write(root / "sources", root / "state")
            fingerprint = content_digest(package.root)
            recipe = source.padstacks[0]
            unknown = replace(recipe.pads[0], detail=NamedFigure("MISSING"))
            wrong_kind = replace(recipe.pads[0], detail=NamedFigure(source.masters[1].name))
            for invalid in (
                replace(source, masters=()),
                replace(source, masters=source.masters + (source.masters[0],)),
                replace(source, padstacks=(replace(recipe, pads=(unknown,)),)),
                replace(source, padstacks=(replace(recipe, pads=(wrong_kind,)),)),
            ):
                with self.subTest(invalid=invalid), self.assertRaises(PlainEDAError):
                    invalid.write(package.root, root / "state", replace=True)
                self.assertEqual(content_digest(package.root), fingerprint)

    def test_independent_judge_rejects_changed_geometry_name_kind_or_membership(self):
        values = sources().masters
        self.assertEqual(masters(values, values), ())
        self.assertEqual(masters(values, values[::-1]), ())
        first = values[0]
        entity = first.artwork.entities[0]
        edited = replace(entity, geometry=replace(entity.geometry, radius=D(4)))
        for actual in (
            values[:-1],
            (replace(first, name="DUPLICATE"), values[1]),
            (replace(first, name="ANOTHER"), values[1]),
            (replace(first, kind="FLASH"), values[1]),
            (replace(first, artwork=replace(first.artwork, entities=(edited,))), values[1]),
        ):
            with self.subTest(actual=actual), self.assertRaises(PlainEDAError):
                masters(values, actual)

    def test_equal_geometry_occurrences_keep_multiplicity_without_incidental_matching(self):
        with temporary_directory() as root:
            authored = sources()
            shape, flash = authored.masters
            first = flash.artwork.entities[0]
            duplicate = replace(first, id=EntityId("entity:equal-copy"))
            flash_with_equal_occurrences = replace(
                flash,
                artwork=replace(
                    flash.artwork,
                    entities=(first, duplicate, *flash.artwork.entities[1:]),
                ),
            )
            authored = replace(authored, masters=(shape, flash_with_equal_occurrences))
            package = authored.write(root / "sources", root / "state")
            roundtrip = read(package.root)
            self.assertEqual(len(roundtrip.masters[1].artwork.entities), 3)
            self.assertEqual(masters(package.masters, roundtrip.masters), ())
            with self.assertRaises(PlainEDAError):
                masters(
                    package.masters,
                    (
                        roundtrip.masters[0],
                        replace(
                            roundtrip.masters[1],
                            artwork=replace(
                                roundtrip.masters[1].artwork,
                                entities=roundtrip.masters[1].artwork.entities[1:],
                            ),
                        ),
                    ),
                )


if __name__ == "__main__":
    unittest.main()
