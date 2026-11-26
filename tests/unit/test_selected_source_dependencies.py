"""Selected dependencies retain their declaration context and guarded closure."""

import shutil
import unittest
from pathlib import Path

from plaineda.board import source as board_source
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, freeze, table
from plaineda.core.document import load as load_document
from plaineda.core.geometry import Point
from plaineda.core.source_graph import DeclaredSource, File, Ref, SourceGraph
from plaineda.symbol.authoring import blank, blank_unit
from plaineda.symbol.engine import load, write_source
from plaineda.symbol.images import Bitmap, Image
from plaineda.symbol.images import data as image_data
from tests.fixtures.capture_images import bitmap
from tests.support import temporary_directory


def write(path: Path, document: Table) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dumps(document), encoding="utf-8")


def document(value) -> Table:
    return table(freeze(value))


def tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


class SelectedSourceDependenciesTests(unittest.TestCase):
    def test_selected_symbol_can_compose_a_sibling_section_and_edit_its_text(self):
        with temporary_directory() as root:
            bundle = root / "parts.toml"
            write(
                bundle,
                document(
                    {
                        "base": blank_unit(),
                        "selected": {"compose": [{"source": "parts.toml", "section": "base"}]},
                    }
                ),
            )
            for kind in ("file", "ref"):
                with self.subTest(kind=kind):
                    selected = root / "symbol.toml"
                    write(
                        selected,
                        blank().with_field(
                            "units", (document({kind: "parts.toml", "section": "selected"}),)
                        ),
                    )
                    graph = SourceGraph(portable=True)
                    before = load(selected, graph)
                    self.assertEqual(before.value.units[0].id, "main")
                    self.assertEqual(
                        graph.snapshot().owned_sources(selected),
                        frozenset((selected, bundle)) if kind == "file" else frozenset((selected,)),
                    )
                    bundle.write_text(
                        bundle.read_text(encoding="utf-8").replace('id = "main"', 'id = "edited"'),
                        encoding="utf-8",
                    )
                    with self.assertRaises(PlainEDAError) as caught:
                        before.snapshot.verify()
                    self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
                    self.assertEqual(load(selected).value.units[0].id, "edited")
                    bundle.write_text(
                        bundle.read_text(encoding="utf-8").replace('id = "edited"', 'id = "main"'),
                        encoding="utf-8",
                    )

    def test_selected_symbol_assets_keep_field_owners_across_files_and_aliases(self):
        with temporary_directory() as root:
            original = root / "original"
            bundle = original / "private/parts.toml"
            overlay = original / "overlays/metadata.toml"
            image = Image(
                Point(1, 2), (Point(0, 0), Point(8, 8)), Bitmap.decode(bitmap(), "body.bmp")
            )
            write(
                bundle,
                document(
                    {
                        "base": {
                            "schema": "plaineda/symbol-unit/1",
                            "id": "main",
                            "views": [
                                {
                                    "name": "normal",
                                    "images": [
                                        image_data(image).with_field("id", "body"),
                                    ],
                                }
                            ],
                        },
                        "selected": {
                            "compose": [
                                {"source": "parts.toml", "section": "base"},
                                {"source": "id:bundle", "section": "base"},
                                {"source": "../overlays/metadata.toml", "section": "patch"},
                            ]
                        },
                    }
                ),
            )
            (bundle.parent / "body.bmp").write_bytes(image.asset.content)
            write(
                overlay,
                document(
                    {
                        "patch": {
                            "views": [
                                {
                                    "name": "normal",
                                    "images": [
                                        {
                                            "id": "body",
                                            "at": [3, 4],
                                            "asset": {"sha256": image.asset.digest},
                                        }
                                    ],
                                }
                            ]
                        }
                    }
                ),
            )
            selected = original / "symbol.toml"
            write(
                selected,
                blank()
                .with_field(
                    "units",
                    (
                        document({"file": "private/parts.toml", "section": "selected"}),
                        blank_unit("aux"),
                    ),
                )
                .with_field(
                    "mappings",
                    (
                        document({"unit": "main", "designator": "A"}),
                        document({"unit": "aux", "designator": "B"}),
                    ),
                ),
            )

            def read_at(directory):
                graph = SourceGraph(
                    (DeclaredSource("bundle", directory / "private/parts.toml"),), portable=True
                )
                return load(directory / "symbol.toml", graph), graph

            before, graph = read_at(original)
            actual = before.value.units[0].views[0].images[0]
            self.assertEqual(actual.at, Point(3, 4))
            self.assertEqual(actual.asset.content, image.asset.content)
            self.assertEqual(
                graph.snapshot().owned_sources(selected), frozenset((selected, bundle))
            )
            self.assertTrue(
                any(
                    edge.owner == str(bundle)
                    and edge.target == str(bundle.parent / "body.bmp")
                    and edge.relationship == "asset"
                    for edge in before.snapshot.edges
                )
            )
            (original / "unrelated.toml").write_text("not a dependency", encoding="utf-8")
            before.snapshot.verify()
            for dependency in (bundle, overlay, bundle.parent / "body.bmp"):
                with self.subTest(dependency=dependency.name):
                    payload = dependency.read_bytes()
                    dependency.write_bytes(payload + b"\n")
                    with self.assertRaises(PlainEDAError) as caught:
                        before.snapshot.verify()
                    self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
                    dependency.write_bytes(payload)
            (bundle.parent / "body.bmp").write_bytes(bitmap(0, 255, 0))
            with self.assertRaises(PlainEDAError) as caught:
                read_at(original)
            self.assertEqual(caught.exception.diagnostic.code, "IMAGE_DIGEST_MISMATCH")
            (bundle.parent / "body.bmp").write_bytes(image.asset.content)
            moved = root / "relocated/deeper"
            moved.parent.mkdir()
            shutil.move(original, moved)
            relocated, _ = read_at(moved)
            self.assertEqual(before.document, relocated.document)
            first, second = root / "writer-one/symbol.toml", root / "writer-two/symbol.toml"
            write_source(relocated.value, first)
            reloaded = load(first)
            self.assertEqual(
                reloaded.value.units[0].views[0].images[0].asset.content, image.asset.content
            )
            self.assertEqual(reloaded.value.units[0].views[0].images[0].at, Point(3, 4))
            write_source(reloaded.value, second)
            self.assertEqual(tree(first.parent), tree(second.parent))
            self.assertEqual(load(second).document, reloaded.document)

    def test_equal_selected_relationships_in_different_files_keep_source_owners(self):
        with temporary_directory() as root:
            selected = root / "symbol.toml"
            graph = SourceGraph(portable=True)
            for name in ("left", "right", "left"):
                with self.subTest(name=name):
                    bundle = root / name / "parts.toml"
                    write(bundle, document({"selected": {"file": "unit.toml"}}))
                    write(bundle.parent / "unit.toml", blank_unit(name))
                    write(
                        selected,
                        blank().with_field(
                            "units",
                            (document({"file": f"{name}/parts.toml", "section": "selected"}),),
                        ),
                    )
                    # Each operation has its own root; cached children retain their physical owner.
                    relationship = File(f"{name}/parts.toml", section=("selected",))
                    child = graph.resolve_table(relationship, owner=selected)
                    self.assertEqual(child.require("id"), name)
                    self.assertEqual(graph.owner(child, selected), bundle.parent / "unit.toml")
                    self.assertEqual(load(selected).value.units[0].id, name)

    def test_board_selected_section_can_follow_same_file_relationship(self):
        with temporary_directory() as root:
            write(
                root / "parts.toml",
                document(
                    {
                        "base": {
                            "schema": board_source.section_schema("design"),
                            "description": "base",
                        },
                        "selected": {"ref": "parts.toml", "section": "base"},
                    }
                ),
            )
            selected = root / "board.toml"
            write(
                selected,
                board_source.blank().with_field(
                    "design",
                    document(
                        {
                            "file": "parts.toml",
                            "section": "selected",
                        }
                    ),
                ),
            )
            before = board_source.load(selected)
            self.assertEqual(before.value.design.description, "base")
            first = board_source.write_source(before.value, root / "first/board.toml")
            second = board_source.write_source(
                board_source.load(first).value, root / "second/board.toml"
            )
            self.assertEqual(tree(first.parent), tree(second.parent))
            shutil.move(first.parent, root / "relocated")
            self.assertEqual(
                board_source.load(root / "relocated/board.toml").document,
                board_source.load(second).document,
            )

    def test_selected_cycles_still_refuse_across_aliases_and_sections(self):
        with temporary_directory() as root:
            bundle = root / "parts.toml"
            for target in ("selected", "other"):
                with self.subTest(target=target):
                    write(
                        bundle,
                        document(
                            {
                                "selected": {"ref": "id:bundle", "section": target},
                                "other": {"file": "parts.toml", "section": "selected"},
                            }
                        ),
                    )
                    graph = SourceGraph((DeclaredSource("bundle", bundle),))
                    with self.assertRaises(PlainEDAError) as caught:
                        graph.resolve_table(
                            File("parts.toml", section=("selected",)), owner=root / "symbol.toml"
                        )
                    self.assertEqual(caught.exception.diagnostic.code, "DEPENDENCY_CYCLE")
                    self.assertIn("#selected", caught.exception.diagnostic.message)

    def test_selected_dependency_change_rejects_cached_alias_and_snapshot(self):
        with temporary_directory() as root:
            bundle = root / "parts.toml"
            write(bundle, document({"base": blank_unit(), "other": blank_unit("aux")}))
            graph = SourceGraph((DeclaredSource("bundle", bundle),), portable=True)
            selected = graph.resolve_table(
                File("parts.toml", section=("base",)), owner=root / "symbol.toml"
            )
            snapshot = graph.snapshot()
            self.assertEqual(selected.require("id"), "main")
            write(bundle, document({"base": blank_unit("changed"), "other": blank_unit("aux")}))
            for action in (
                snapshot.verify,
                lambda: graph.resolve_table(Ref("id:bundle", section=("other",))),
            ):
                with self.assertRaises(PlainEDAError) as caught:
                    action()
                self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")

    def test_selected_container_assertions_and_portability_remain_enforced(self):
        with temporary_directory() as root:
            bundle = root / "parts.toml"
            write(
                bundle, document({"schema": "test/bundle/1", "id": "bundle", "base": blank_unit()})
            )
            for selected, code in (
                (Ref("parts.toml", "wrong", section=("base",)), "REFERENCE_ID_MISMATCH"),
                (Ref("parts.toml", schema="wrong", section=("base",)), "SOURCE_DOMAIN_MISMATCH"),
                (Ref(bundle.as_posix(), section=("base",)), "NONPORTABLE_REFERENCE"),
            ):
                with self.subTest(code=code), self.assertRaises(PlainEDAError) as caught:
                    SourceGraph(portable=True).resolve_table(selected, owner=root / "symbol.toml")
                self.assertEqual(caught.exception.diagnostic.code, code)
            self.assertEqual(
                SourceGraph(portable=True).resolve_table(
                    File("parts.toml", "bundle", "test/bundle/1", ("base",)),
                    owner=root / "symbol.toml",
                ),
                load_document(bundle).require("base"),
            )
