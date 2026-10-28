"""Sparse owned sources, layer leaves and filesystem-independent geometry semantics."""

import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, load, table
from plaineda.core.values import EntityId, Units
from plaineda.footprint import artwork_io
from plaineda.footprint.artwork import Artwork, Circle, Entity, Kind, Point
from plaineda.footprint.package import read
from plaineda.footprint.sources import Sources
from plaineda.native.max.edit_session import open_session, read_session, save, write_session
from tests.support import temporary_directory


def files(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


class FootprintSourceUXTests(unittest.TestCase):
    def value(self):
        value = Sources.empty(EntityId("package"), "Package", Units("mm", 4))
        return replace(
            value,
            artworks=(
                Artwork(
                    "mixed",
                    value.units,
                    (
                        Entity(
                            EntityId("a"),
                            Kind.CIRCLE,
                            "PACKAGE GEOMETRY/ASSEMBLY_TOP",
                            Circle(Point(0, 0), D(1)),
                        ),
                        Entity(
                            EntityId("b"),
                            Kind.CIRCLE,
                            "BOARD GEOMETRY/OUTLINE",
                            Circle(Point(0, 0), D(2)),
                        ),
                    ),
                ),
            ),
        )

    def test_blank_has_only_root_and_design_without_artwork(self):
        value = Sources.empty(EntityId("blank"), "Blank", Units("mm", 4))
        self.assertEqual(value.artworks, ())
        with temporary_directory() as root:
            result = value.write(root / "blank", root / "state")
            self.assertEqual(
                set(files(result.root)), {"footprint.toml", "footprint.sources/design.toml"}
            )
            self.assertEqual(result.artworks, ())
            self.assertIsNone(result.manifest.require("domains").get("artwork"))

    def test_layer_files_are_explicit_sparse_and_a_second_generation_fixed_point(self):
        with temporary_directory() as root:
            first = self.value().write(root / "first", root / "state")
            second = Sources.resolved(first).write(root / "second", root / "state")
            self.assertEqual(files(first.root), files(second.root))
            self.assertEqual(len(first.artworks), 2)
            section = next(s for s in first.sections if s.name == "artwork")
            self.assertEqual(
                section.path.relative_to(first.root).as_posix(), "footprint.sources/artwork.toml"
            )
            for path, art in first.artworks:
                data = load(path)
                self.assertEqual(data.require("layer"), art.entities[0].layer)
                self.assertIsNone(data.require("entities")[0].get("layer"))
                self.assertIn("/artwork/layers/", path.as_posix())
            (first.root / "undeclared.toml").write_text("this is not TOML", encoding="utf8")
            self.assertEqual(read(first.root).semantic_state, second.semantic_state)

    def test_move_a_leaf_changes_only_its_file_locator(self):
        with temporary_directory() as root:
            package = self.value().write(root / "package", root / "state")
            path, _ = package.artworks[0]
            moved = package.root / "footprint.sources/arbitrary.toml"
            path.rename(moved)
            section = next(s for s in package.sections if s.name == "artwork")
            document = load(section.path)
            rows = tuple(
                row.with_field("file", "arbitrary.toml")
                if row.require("layer") == package.artworks[0][1].layer
                else row
                for row in document.require("documents")
            )
            section.path.write_text(dumps(document.with_field("documents", rows)), encoding="utf8")
            self.assertEqual(read(package.root).semantic_state, package.semantic_state)

    def test_small_geometry_edit_keeps_other_layer_and_index_bytes_unchanged(self):
        with temporary_directory() as root:
            first = self.value().write(root / "first", root / "state")
            value = Sources.resolved(first)
            art = value.artworks[0]
            entity = replace(art.entities[0], geometry=Circle(Point(0, 0), D(3)))
            value = replace(value, artworks=(replace(art, entities=(entity,)), *value.artworks[1:]))
            second = value.write(root / "second", root / "state")
            before, after = files(first.root), files(second.root)
            changed = [
                key for key in before.keys() | after.keys() if before.get(key) != after.get(key)
            ]
            self.assertEqual(changed, [first.artworks[0][0].relative_to(first.root).as_posix()])

    def test_legacy_mixed_artwork_reads_and_migrates_without_semantic_change(self):
        with temporary_directory() as root:
            value = self.value()
            package = value.write(root / "old", root / "state")
            path = package.root / "legacy.toml"
            artwork_io.write(path, value.artworks[0])
            index = table(
                freeze(
                    {
                        "schema": "plaineda/footprint-artwork/1",
                        "documents": [
                            {"id": "mixed", "file": "legacy.toml"},
                        ],
                    }
                )
            )
            manifest = package.manifest.with_field(
                "domains",
                package.manifest.require("domains").with_field(
                    "artwork", table(freeze({"inline": index}))
                ),
            )
            (package.root / "footprint.toml").write_text(dumps(manifest), encoding="utf8")
            old = read(package.root)
            migrated = Sources.resolved(old).write(root / "new", root / "state")
            self.assertEqual(old.semantic_state, migrated.semantic_state)
            self.assertEqual(len(migrated.artworks), 2)

    def test_leaf_rejects_conflicting_entity_layer_and_max_preserves_its_scope(self):
        with temporary_directory() as root:
            package = self.value().write(root / "package", root / "state")
            path, art = package.artworks[0]
            document = load(path)
            conflicting = document.require("entities")[0].with_field("layer", "ETCH/TOP")
            with self.assertRaises(PlainEDAError):
                artwork_io.artwork_from_data(document.with_field("entities", (conflicting,)))
            session = open_session(path, owner=package.root / "footprint.toml")
            self.assertEqual(session.context.require("target_layer"), art.layer)
            self.assertEqual(session.context.require("layers"), (art.layer,))
            with self.assertRaises(PlainEDAError):
                session.validate(
                    Artwork(art.id, art.units, (replace(art.entities[0], layer="ETCH/TOP"),))
                )
            empty = replace(art, entities=())
            self.assertEqual(artwork_io.source_data(empty).require("layer"), art.layer)

    def test_max_transport_and_deleting_the_last_object_retain_the_declared_layer(self):
        with temporary_directory() as root:
            package = self.value().write(root / "package", root / "state")
            path, art = package.artworks[0]
            session_file = root / "editor/session.json"
            write_session(session_file, open_session(path, owner=package.root / "footprint.toml"))
            restored = read_session(session_file)
            self.assertEqual(restored.baseline.layer, art.layer)
            before = path.read_bytes()
            wrong = Artwork("wrong-scope", art.units, (replace(art.entities[0], layer="ETCH/TOP"),))
            with self.assertRaises(PlainEDAError):
                save(session_file, wrong, root / "state")
            self.assertEqual(path.read_bytes(), before)
            result = save(session_file, replace(art, entities=()), root / "state")
            self.assertEqual(result.baseline.layer, art.layer)
            self.assertEqual(load(path).require("layer"), art.layer)
            self.assertEqual(read_session(session_file).baseline.layer, art.layer)
            self.assertEqual(read(package.root).artworks[0][1].entities, ())
