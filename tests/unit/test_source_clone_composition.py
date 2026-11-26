"""Composition edits retain literal values when templates relocate dependencies."""

import shutil
import unittest
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, freeze, sequence, table
from plaineda.core.document import load as load_document
from plaineda.core.geometry import Point
from plaineda.core.package_layout import PackageLayout
from plaineda.core.source_clone import clone
from plaineda.core.source_graph import SourceGraph, source
from plaineda.schematic.authoring import blank as blank_schematic
from plaineda.schematic.authoring import blank_page
from plaineda.schematic.engine import load as load_schematic
from plaineda.schematic.engine import write_source as write_schematic
from plaineda.symbol.authoring import blank
from plaineda.symbol.engine import load, write_source
from plaineda.symbol.images import Bitmap, Image
from plaineda.symbol.model import Unit, View, unit_data
from plaineda.symbol.source import clone_document
from tests.fixtures.capture_images import bitmap
from tests.support import temporary_directory


def write(path: Path, document: Table) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dumps(document), encoding="utf-8")


def tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


class SourceCloneCompositionTests(unittest.TestCase):
    def test_template_preserves_property_table_set_through_a_field_path(self):
        with temporary_directory() as root:
            selected = root / "original/symbol.toml"
            selected.parent.mkdir()
            properties = Table((("ref", "literal-property"),))
            unit = table(
                freeze(
                    {
                        "blank": unit_data(Unit("main")),
                        "compose": [
                            {"set": {"views[name=normal].properties": properties}},
                        ],
                    }
                )
            )
            authored = (
                "# Retain authored spelling and line endings.\r\n"
                + dumps(blank().with_field("units", (unit,))).replace("\n", "\r\n")
            ).replace("color = 48", "color = 0x30")
            selected.write_bytes(authored.encode("utf-8"))
            graph = SourceGraph()
            before = load(selected, graph).value
            self.assertEqual(before.units[0].views[0].properties, properties)
            destination = root / "deep/copy/renamed.toml"
            clone(graph, selected, destination, identity="copy", name="Copy").write(
                destination.parent
            )
            after = load(destination).value
            self.assertEqual(after.units, before.units)
            self.assertEqual(
                destination.read_bytes(),
                authored.replace('id = "symbol"', 'id = "copy"')
                .replace('name = "Symbol"', 'name = "Copy"')
                .encode("utf-8"),
            )
            first, second = root / "writer-one/symbol.toml", root / "writer-two/symbol.toml"
            write_source(after, first)
            self.assertEqual(load(first).value, after)
            write_source(load(first).value, second)
            self.assertEqual(tree(first.parent), tree(second.parent))

    def test_composed_literal_maps_are_not_file_ref_or_compose_dependencies(self):
        with temporary_directory() as root:
            for field in ("properties", "defaults", "values", "settings"):
                for tag in ("file", "ref", "compose", "inline"):
                    with self.subTest(field=field, tag=tag):
                        selected = root / "original/root.toml"
                        literal = Table(((tag, "literal-property"),))
                        child = table(
                            freeze(
                                {
                                    "blank": {"scope": {}},
                                    "compose": [{"set": {f"scope.{field}": literal}}],
                                }
                            )
                        )
                        write(
                            selected,
                            table(
                                freeze(
                                    {
                                        "schema": "test/artifact/1",
                                        "id": "original",
                                        "name": "Original",
                                        "child": child,
                                    }
                                )
                            ),
                        )
                        graph = SourceGraph()
                        graph.resolve_table(selected)
                        before = graph.resolve_table(source(child), owner=selected)
                        self.assertEqual(table(before.require("scope")).require(field), literal)
                        destination = root / f"{field}-{tag}/copy.toml"
                        candidate = clone(
                            graph, selected, destination, identity="copy", name="Copy"
                        )
                        candidate.write(destination.parent)
                        copied_child = table(load_document(destination).require("child"))
                        self.assertEqual(copied_child, child)
                        self.assertEqual(
                            SourceGraph().resolve_table(source(copied_child), owner=destination),
                            before,
                        )

    def test_schematic_copy_keeps_composed_properties_owned_assets_and_shared_refs(self):
        with temporary_directory() as root:
            original = root / "original"
            base_path = root / "private/base.toml"
            asset = root / "private/body.bmp"
            image = Image(
                Point(1, 2),
                (Point(0, 0), Point(10, 10)),
                Bitmap.decode(bitmap(), "body.bmp"),
            )
            write(
                base_path,
                unit_data(Unit("base", (View("normal", value="seed", images=(image,)),))),
            )
            asset.write_bytes(image.asset.content)
            shared = original / "shared.toml"
            shared_image = Image(
                image.at, image.bounds, Bitmap.decode(bitmap(0, 255, 0), "shared.bmp")
            )
            write(shared, unit_data(Unit("shared", (View("normal", images=(shared_image,)),))))
            shared_asset = original / "shared.bmp"
            shared_asset.write_bytes(shared_image.asset.content)
            overlay = root / "overlay.toml"
            write(overlay, Table((("id", "derived"),)))
            literal = Table((("ref", "literal-property"),))
            derived = table(
                freeze(
                    {
                        "compose": [
                            {"source": "../private/base.toml"},
                            {"source": "../overlay.toml"},
                            {
                                "set": {
                                    "views[name=normal].properties": literal,
                                    "views[name=normal].value": "",
                                    "views[name=normal].names_visible": False,
                                    "views[name=normal].color": 0,
                                }
                            },
                        ]
                    }
                )
            )
            write(original / "derived.toml", derived)
            symbol = (
                blank()
                .with_field(
                    "units",
                    (
                        Table((("file", "../private/base.toml"),)),
                        Table((("file", "derived.toml"),)),
                        Table((("ref", "shared.toml"),)),
                    ),
                )
                .with_field(
                    "mappings",
                    tuple(Table((("unit", name),)) for name in ("base", "derived", "shared")),
                )
            )
            write(original / "symbol.toml", symbol)
            page = table(
                freeze(
                    {
                        "blank": blank_page(),
                        "compose": [
                            {
                                "set": {
                                    "instances": [
                                        {
                                            "reference": "X1",
                                            "definition": {"file": "symbol.toml"},
                                            "unit": "derived",
                                            "at": [0, 0],
                                            "properties": {"empty": ""},
                                            "color": 0,
                                        }
                                    ]
                                }
                            }
                        ],
                    }
                )
            )
            write(original / "page.toml", page)
            selected = original / "schematic.toml"
            write(
                selected, blank_schematic().with_field("pages", (Table((("file", "page.toml"),)),))
            )
            graph = SourceGraph()
            load_schematic(selected, graph)
            destination = root / "deep/copy/renamed.toml"
            candidate = clone(
                graph,
                selected,
                destination,
                identity="copy",
                name="Copy",
                owned_directory=PackageLayout.source(destination).bundle,
                rewrite_document=clone_document,
            )
            candidate.write(destination.parent)
            copied = load_schematic(destination).value
            units = copied.pages[0].symbols[0].units
            self.assertEqual(tuple(unit.id for unit in units), ("base", "derived", "shared"))
            self.assertEqual(units[1].views[0].properties, literal)
            self.assertEqual(units[1].views[0].value, "")
            self.assertIs(units[1].views[0].names_visible, False)
            self.assertEqual(units[1].views[0].color, 0)
            self.assertEqual(units[1].views[0].images[0].asset.content, bitmap())
            self.assertEqual(units[2].views[0].images[0].asset.content, bitmap(0, 255, 0))
            self.assertEqual(
                copied.pages[0].instances[0].properties,
                Table((("empty", ""),)),
            )
            self.assertEqual(copied.pages[0].instances[0].color, 0)
            members = dict(candidate.files)
            self.assertNotIn("renamed.sources/shared.toml", members)
            self.assertNotIn("renamed.sources/overlay.toml", members)
            self.assertEqual(sum(payload == bitmap() for payload in members.values()), 1)
            self.assertNotIn(bitmap(0, 255, 0), members.values())
            copied_symbol = load_document(destination.parent / "renamed.sources/symbol.toml")
            reference = table(sequence(copied_symbol.require("units"))[2]).require("ref")
            self.assertEqual((destination.parent / "renamed.sources" / reference).resolve(), shared)
            operations = sequence(
                load_document(destination.parent / "renamed.sources/derived.toml").require(
                    "compose"
                )
            )
            external = table(operations[1]).require("source")
            self.assertEqual((destination.parent / "renamed.sources" / external).resolve(), overlay)
            for path in original.iterdir():
                if path not in (shared, shared_asset):
                    path.unlink()
            shutil.rmtree(root / "private")
            self.assertEqual(load_schematic(destination).value, copied)
            write(
                shared,
                unit_data(Unit("shared", (View("normal", reference="Q", images=(shared_image,)),))),
            )
            changed = load_schematic(destination).value.pages[0].symbols[0].units
            self.assertEqual(changed[:2], units[:2])
            self.assertEqual(changed[2].views[0].reference, "Q")
            first, second = root / "writer-one/schematic.toml", root / "writer-two/schematic.toml"
            write_schematic(load_schematic(destination).value, first)
            write_schematic(load_schematic(first).value, second)
            self.assertEqual(tree(first.parent), tree(second.parent))
            overlay.unlink()
            with self.assertRaises(PlainEDAError) as caught:
                load_schematic(destination)
            self.assertEqual(caught.exception.diagnostic.code, "SOURCE_NOT_FOUND")


if __name__ == "__main__":
    unittest.main()
