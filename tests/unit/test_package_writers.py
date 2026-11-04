"""Canonical package policies converge without changing authored EDA semantics."""

import contextlib
import io
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from plaineda.cli import main
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, load, loads, sequence, table
from plaineda.footprint.contacts import Pin
from plaineda.footprint.operations import create
from plaineda.footprint.package import blank
from plaineda.footprint.sources import Sources
from plaineda.native.capture.semantics import schematic_state, symbol_state
from plaineda.schematic.engine import load as load_schematic
from plaineda.schematic.engine import load_page, write_sources
from plaineda.schematic.engine import write_source as write_schematic
from plaineda.symbol.engine import load as load_symbol
from plaineda.symbol.engine import write_source
from tests.support import temporary_directory

EXAMPLES = Path(__file__).resolve().parents[2] / "docs/examples"


def tree(root):
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and ".plaineda" not in path.relative_to(root).parts
    }


class PackageWriterTests(unittest.TestCase):
    def test_new_capture_blanks_are_already_writer_fixed_points(self):
        with temporary_directory() as root:
            for domain, reader, writer in (
                ("symbol", load_symbol, write_source),
                ("schematic", load_schematic, write_schematic),
            ):
                first, second = root / (domain + "-first"), root / (domain + "-second")
                first.mkdir()
                second.mkdir()
                source = first / (domain + ".toml")
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    status = main([domain, "new", "Blank", "--output", str(source)])
                self.assertEqual(status, 0, output.getvalue())
                writer(reader(source).value, second / source.name)
                self.assertEqual(tree(first), tree(second))
                self.assertEqual(set(tree(first)), {domain + ".toml"})
                self.assertTrue(all(b"\r\n" not in payload for payload in tree(first).values()))

    def test_canonical_clone_destinations_follow_the_writer_layout(self):
        with temporary_directory() as root:
            for domain, example, reader, writer in (
                ("symbol", "symbol/dual-amplifier/symbol.toml", load_symbol, write_source),
                (
                    "schematic",
                    "schematic/two-channels/schematic.toml",
                    load_schematic,
                    write_schematic,
                ),
            ):
                original, copied, generated = (
                    root / domain / name for name in ("source", "copy", "writer")
                )
                original.mkdir(parents=True)
                copied.mkdir()
                generated.mkdir()
                value = reader(EXAMPLES / example).value
                source = original / (domain + ".toml")
                writer(value, source)
                destination = copied / "custom.toml"
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    status = main(
                        [
                            domain,
                            "new",
                            "Copy",
                            "--id",
                            "copy",
                            "--template",
                            str(source),
                            "--output",
                            str(destination),
                        ]
                    )
                self.assertEqual(status, 0, output.getvalue())
                writer(replace(value, id="copy", name="Copy"), generated / "custom.toml")
                self.assertEqual(tree(copied), tree(generated))

    def test_adjacent_artifacts_keep_independent_owned_layouts(self):
        with temporary_directory() as root:
            value = load_symbol(EXAMPLES / "symbol/dual-amplifier/symbol.toml").value
            write_source(value, root / "first.toml")
            before = tree(root / "first.sources")
            write_source(replace(value, id="second", name="Second"), root / "second.toml")
            self.assertEqual(tree(root / "first.sources"), before)
            self.assertEqual(load_symbol(root / "first.toml").value.id, value.id)
            self.assertEqual(load_symbol(root / "second.toml").value.id, "second")
            self.assertTrue((root / "second.sources/units/A.toml").is_file())

    def test_absent_pin_presentation_does_not_inflate_but_explicit_zero_and_false_survive(self):
        from plaineda.footprint.package import read

        value = read(EXAMPLES / "footprint/contacts-basics")
        raw = next(
            table(row)
            for row in sequence(value.section("pins").require("pins"))
            if table(row).get("kind") == "NUMBERED"
        ).without("presentation")
        document = blank("pins").with_field("pins", (raw,))
        pin = Pin.read_all(document)[0]
        self.assertIsNone(pin.source_document().get("presentation"))
        self.assertIsNotNone(pin.document().get("presentation"))
        explicit = table(freeze({"offset_x": 0, "mirrored": False}))
        document = document.with_field("pins", (raw.with_field("presentation", explicit),))
        pin = Pin.read_all(document)[0]
        self.assertEqual(pin.source_document().require("presentation"), explicit)

    def test_exact_decimals_use_compact_numeric_spelling_without_touching_text(self):
        document = table(
            freeze(
                {
                    "points": [
                        Decimal("0.000"),
                        Decimal("3.0"),
                        Decimal("-90.00"),
                        Decimal("0.9500"),
                    ],
                    "property": "3.0",
                }
            )
        )
        encoded = dumps(document)
        self.assertIn("points = [0, 3, -90, 0.95]", encoded)
        self.assertIn('property = "3.0"', encoded)
        self.assertEqual(dumps(loads(encoded)), encoded)

    def test_blank_footprint_and_resolved_writer_use_the_same_minimal_fixed_point(self):
        with temporary_directory() as root:
            first = create(root / "first", "Blank", root / "state")
            second = Sources.resolved(first).write(root / "second", root / "state")
            self.assertEqual(tree(first.root), tree(second.root))
            self.assertEqual(
                set(tree(first.root)), {"footprint.toml", "footprint.sources/design.toml"}
            )
            self.assertTrue(
                all(b'source = ""' not in payload for payload in tree(first.root).values())
            )

    def test_complete_footprint_source_tree_is_a_writer_fixed_point(self):
        from plaineda.footprint.package import read

        with temporary_directory() as root:
            original = read(EXAMPLES / "footprint/contacts-basics")
            first = Sources.resolved(original).write(root / "first", root / "state")
            second = Sources.resolved(first).write(root / "second", root / "state")
            self.assertEqual(first.semantic_state, original.semantic_state)
            self.assertEqual(tree(first.root), tree(second.root))

    def test_multipart_symbol_units_are_owned_split_files_and_converge(self):
        with temporary_directory() as root:
            original = load_symbol(EXAMPLES / "symbol/dual-amplifier/symbol.toml").value
            first, second = root / "first", root / "second"
            first.mkdir()
            second.mkdir()
            write_source(original, first / "symbol.toml", first / "assets")
            authored = load(first / "symbol.toml")
            self.assertEqual(
                [table(row).require("file") for row in sequence(authored.require("units"))],
                ["symbol.sources/units/A.toml", "symbol.sources/units/B.toml"],
            )
            value = load_symbol(first / "symbol.toml").value
            self.assertEqual(symbol_state(value), symbol_state(original))
            write_source(value, second / "symbol.toml", second / "assets")
            self.assertEqual(tree(first), tree(second))

    def test_schematic_declares_definitions_once_and_preserves_native_semantic_state(self):
        with temporary_directory() as root:
            original = load_schematic(EXAMPLES / "schematic/two-channels/schematic.toml").value
            source = write_sources(original, root / "first")
            authored = load(source)
            self.assertTrue(
                all(
                    table(row).get("file") is not None
                    for row in sequence(authored.require("symbols"))
                )
            )
            for path in (source.parent / "schematic.sources/pages").glob("*.toml"):
                page = load(path)
                for field in ("instances", "connections"):
                    for raw in sequence(page.get(field, ())):
                        definition = table(raw).require("definition")
                        self.assertTrue(
                            isinstance(definition, str)
                            or table(definition).get("schema") == "plaineda/symbol-unit/1"
                        )
            value = load_schematic(source).value
            self.assertEqual(schematic_state(value), schematic_state(original))
            other = write_sources(value, root / "second")
            self.assertEqual(tree(source.parent), tree(other.parent))
            channel = source.parent / "schematic.sources/pages/Channel.toml"
            with self.assertRaises(PlainEDAError) as caught:
                load_page(channel)
            self.assertEqual(caught.exception.diagnostic.code, "REFERENCE_NOT_FOUND")
            self.assertIn("containing Schematic", caught.exception.diagnostic.remedy)

    def test_complete_symbol_and_schematic_composition_is_not_a_supported_source_scope(self):
        with temporary_directory() as root:
            for kind, loader in (("symbol", load_symbol), ("schematic", load_schematic)):
                path = root / (kind + ".toml")
                path.write_text('[[compose]]\n[compose.set]\nid="derived"\n', encoding="utf-8")
                with self.subTest(kind=kind), self.assertRaises(PlainEDAError) as caught:
                    loader(path)
                self.assertEqual(caught.exception.diagnostic.code, "COMPOSITION_SCOPE_UNSUPPORTED")


if __name__ == "__main__":
    unittest.main()
