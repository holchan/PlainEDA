"""Semantic comparison boundaries for embedded Board Footprints."""

from __future__ import annotations

import shutil
import unittest
from pathlib import Path

from plaineda.board import source
from plaineda.board.comparison import compare
from plaineda.core.document import Table, dumps, freeze, table
from plaineda.footprint.package import read as read_footprint
from tests.support import temporary_directory

ROOT = Path(__file__).resolve().parents[2]


def write(path: Path, document: Table) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dumps(document), encoding="utf-8")


class BoardEmbeddedFootprintComparisonTests(unittest.TestCase):
    def test_display_name_is_provenance_not_board_native_state(self) -> None:
        with temporary_directory() as root:
            resolved = {}
            for variant, display_name in (
                ("original", "SMD pair"),
                ("renamed", "Alternate source label"),
            ):
                package_root = root / variant / "package"
                shutil.copytree(ROOT / "docs/examples/footprint/smd-pair", package_root)
                footprint_path = package_root / "footprint.toml"
                footprint = read_footprint(footprint_path)
                manifest = footprint.manifest.with_field("name", display_name)
                write(footprint_path, manifest)

                board_path = root / variant / "board.toml"
                relation = Table(
                    (
                        ("file", "package/footprint.toml"),
                        ("id", footprint.id.value),
                        ("schema", "plaineda/footprint/1"),
                    )
                )
                write(
                    board_path,
                    source.blank("Embedded package projection", "package-projection").with_field(
                        "footprints", (relation,)
                    ),
                )
                resolved[variant] = source.load(board_path)

            original = resolved["original"]
            renamed = resolved["renamed"]
            original_package = original.value.footprints[0].footprint
            renamed_package = renamed.value.footprints[0].footprint
            self.assertEqual(original_package.id, renamed_package.id)
            self.assertNotEqual(original_package.name, renamed_package.name)
            self.assertNotEqual(original_package.manifest, renamed_package.manifest)
            self.assertEqual(original_package.semantic_state, renamed_package.semantic_state)
            self.assertEqual(compare(original.value, renamed.value), ())

            # The native semantic digest is stable, while the declared input graph
            # still records the changed source manifest and its content hash.
            self.assertEqual(original.semantic_digest, renamed.semantic_digest)
            self.assertNotEqual(original.snapshot.digest, renamed.snapshot.digest)
            original_manifest = next(
                item for item in original.snapshot.inputs if item.path.name == "footprint.toml"
            )
            renamed_manifest = next(
                item for item in renamed.snapshot.inputs if item.path.name == "footprint.toml"
            )
            self.assertNotEqual(original_manifest.digest, renamed_manifest.digest)

    def test_file_ref_and_inline_forms_share_board_projection(self) -> None:
        with temporary_directory() as root:
            package_root = root / "local"
            shutil.copytree(ROOT / "docs/examples/footprint/smd-pair", package_root)
            footprint = read_footprint(package_root / "footprint.toml")

            relationships = {
                form: table(
                    freeze(
                        {
                            form: "footprint.toml",
                            "id": footprint.id.value,
                            "schema": "plaineda/footprint/1",
                        }
                    )
                )
                for form in ("file", "ref")
            }
            relationships["inline"] = Table((("inline", footprint.manifest),))

            resolved = {}
            for form, relationship in relationships.items():
                board_path = package_root / f"board-{form}.toml"
                write(
                    board_path,
                    source.blank("Embedded package projection", "package-projection").with_field(
                        "footprints", (relationship,)
                    ),
                )
                resolved[form] = source.load(board_path)

            file_source = resolved["file"]
            ref_source = resolved["ref"]
            inline_source = resolved["inline"]
            for candidate in (ref_source, inline_source):
                self.assertEqual(file_source.document, candidate.document)
                self.assertEqual(file_source.semantic_digest, candidate.semantic_digest)
                self.assertEqual(compare(file_source.value, candidate.value), ())

            # Relationship and input-graph facts remain available independently
            # of the Board-native semantic projection.
            self.assertNotEqual(file_source.snapshot.edges, ref_source.snapshot.edges)
            self.assertNotEqual(file_source.snapshot.edges, inline_source.snapshot.edges)
            self.assertTrue(
                any(edge.relationship == "file" for edge in file_source.snapshot.edges)
            )
            self.assertTrue(any(edge.relationship == "ref" for edge in ref_source.snapshot.edges))
            self.assertFalse(
                any(
                    edge.target == str((package_root / "footprint.toml").resolve())
                    for edge in inline_source.snapshot.edges
                )
            )
