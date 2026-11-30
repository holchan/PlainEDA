"""Compact typed Board ownership preserves independent sources and shared authority."""

import hashlib
import os
import shutil
import unittest
from dataclasses import replace
from decimal import Decimal, getcontext
from pathlib import Path

from plaineda.board import source
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, load, sequence, table
from plaineda.core.source_graph import File, Ref
from tests.support import temporary_directory

ROOT = Path(__file__).resolve().parents[2]
SPECIMEN = ROOT / "docs/examples/board/two-components-routed"
SECTIONS = ("copper", "drawing", "logical", "placement", "routing")


def contents(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def hashes(root):
    return {name: hashlib.sha256(payload).hexdigest() for name, payload in contents(root).items()}


def write(path, document):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dumps(document), encoding="utf-8", newline="\n")


class BoardOwnedSourceEncodingTests(unittest.TestCase):
    def setUp(self):
        getcontext().clear_flags()

    def assert_refusal(self, path, code):
        with self.assertRaises(PlainEDAError) as caught:
            source.load(path)
        self.assertEqual(caught.exception.diagnostic.code, code)

    def assert_literal_route(self, resolved):
        (route,) = resolved.value.routing.routes
        self.assertEqual(
            (route.net, route.layer, route.start_pin, route.end_pin),
            ("SIGNAL", "TOP", "R1.2", "J1.1"),
        )
        self.assertEqual(route.width, Decimal("0.2"))
        self.assertEqual(
            tuple(segment.width for segment in route.segments), (None, Decimal("0.25"), None)
        )
        self.assertEqual(
            {net.name: net.pins for net in resolved.value.logical.nets},
            {"GND": ("J1.2", "R1.1"), "SIGNAL": ("J1.1", "R1.2")},
        )

    def test_historical_and_compact_sources_have_one_relocated_writer_fixed_point(self):
        before = hashes(SPECIMEN)
        original = source.load(SPECIMEN / "board.toml")
        self.assertEqual((SPECIMEN / "board.toml").read_text().count("schema ="), 1)
        self.assert_literal_route(original)
        with temporary_directory() as root:
            historical = root / "historical"
            shutil.copytree(SPECIMEN, historical)
            legacy = load(historical / "board.toml")
            for name in SECTIONS:
                legacy = legacy.with_field(
                    name,
                    table(legacy.require(name)).with_field("schema", f"plaineda/board-{name}/1"),
                )
            legacy = legacy.with_field(
                "footprints",
                tuple(
                    table(row).with_field("schema", "plaineda/footprint/1")
                    for row in sequence(legacy.require("footprints"))
                ),
            )
            write(historical / "board.toml", legacy)
            self.assertEqual((historical / "board.toml").read_text().count("schema ="), 8)
            old = source.load(historical / "board.toml")
            self.assertEqual(old.document, original.document)
            self.assertEqual(old.semantic_digest, original.semantic_digest)
            historical_output = source.write_source(
                old.value, root / "historical-output/board.toml"
            )
            self.assertEqual(contents(historical_output.parent), contents(SPECIMEN))
            compact = root / "compact"
            shutil.copytree(SPECIMEN, compact)
            document = load(compact / "board.toml")
            for name in SECTIONS:
                document = document.with_field(
                    name, table(document.require(name)).without("schema")
                )
            document = document.with_field(
                "footprints",
                tuple(
                    table(row).without("schema") for row in sequence(document.require("footprints"))
                ),
            )
            write(compact / "board.toml", document)
            compact_before = hashes(compact)
            loaded = source.load(compact / "board.toml")
            self.assertEqual(loaded.document, original.document)
            self.assertEqual(loaded.semantic_digest, original.semantic_digest)
            first = source.write_source(loaded.value, root / "first/board.toml")
            first_loaded = source.load(first)
            # Reconstruction has only the freshly written source package available.
            shutil.rmtree(compact)
            relocated = root / "elsewhere/deeper/package"
            shutil.copytree(first.parent, relocated)
            shutil.rmtree(first.parent)
            second = source.write_source(
                source.load(relocated / "board.toml").value, root / "second/board.toml"
            )
            second_loaded = source.load(second)
            self.assertEqual(contents(relocated), contents(second.parent))
            self.assertEqual(first_loaded.document, original.document)
            self.assertEqual(second_loaded.document, original.document)
            self.assertEqual(second_loaded.semantic_digest, original.semantic_digest)
            self.assert_literal_route(second_loaded)
            emitted = load(second)
            self.assertEqual(second.read_text().count("schema ="), 1)
            self.assertEqual(emitted.require("schema"), "plaineda/board/1")
            for name in SECTIONS:
                row = table(emitted.require(name))
                self.assertEqual({key for key, _ in row.entries}, {"file"})
                child = load(second.parent / row.require("file"))
                self.assertEqual(child.require("schema"), f"plaineda/board-{name}/1")
            definitions = tuple(table(row) for row in sequence(emitted.require("footprints")))
            self.assertEqual(
                tuple(row.require("id") for row in definitions), ("connector-2", "r0402")
            )
            for row in definitions:
                self.assertEqual({key for key, _ in row.entries}, {"file", "id"})
                child = load(second.parent / row.require("file"))
                self.assertEqual(child.require("schema"), "plaineda/footprint/1")
                self.assertEqual(child.require("id"), row.require("id"))
            self.assertEqual(
                compact_before,
                {
                    **before,
                    "board.toml": hashlib.sha256(dumps(document).encode()).hexdigest(),
                },
            )
        self.assertEqual(hashes(SPECIMEN), before)

    def test_explicit_wrong_owned_schema_and_identity_are_refused_before_writing(self):
        with temporary_directory() as root:
            shutil.copytree(SPECIMEN, root / "input")
            path = root / "input/board.toml"
            original = load(path)
            for name in SECTIONS:
                with self.subTest(section=name):
                    wrong = table(original.require(name)).with_field("schema", "plaineda/board/99")
                    write(path, original.with_field(name, wrong))
                    self.assert_refusal(path, "SOURCE_DOMAIN_MISMATCH")
            definitions = tuple(table(row) for row in sequence(original.require("footprints")))
            for index in range(2):
                for field, value, code in (
                    ("schema", "plaineda/footprint/99", "SOURCE_DOMAIN_MISMATCH"),
                    ("id", "wrong-key", "REFERENCE_ID_MISMATCH"),
                ):
                    with self.subTest(index=index, field=field):
                        changed = list(definitions)
                        changed[index] = changed[index].with_field(field, value)
                        write(path, original.with_field("footprints", tuple(changed)))
                        self.assert_refusal(path, code)
            write(path, original)
            for child in (
                "board.sources/routing.toml",
                "board.sources/footprints/r0402/footprint.toml",
            ):
                target = path.parent / child
                saved = target.read_bytes()
                write(target, load(target).with_field("schema", "plaineda/wrong/1"))
                self.assert_refusal(path, "SOURCE_DOMAIN_MISMATCH")
                target.write_bytes(saved)

    def test_shared_footprint_keeps_provider_and_relative_relocation_policy(self):
        with temporary_directory() as root:
            provider = root / "provider"
            shutil.copytree(SPECIMEN, provider)
            provider_before = hashes(provider)
            document = load(provider / "board.toml")
            rows = tuple(table(row) for row in sequence(document.require("footprints")))
            shared = (
                rows[0]
                .without("file")
                .with_field(
                    "ref", "../provider/board.sources/footprints/connector-2/footprint.toml"
                )
            )
            # The other Footprint and all sections remain owned Files.
            shutil.copytree(SPECIMEN, root / "authored")
            path = root / "authored/board.toml"
            write(path, document.with_field("footprints", (shared, rows[1])))
            loaded = source.load(path)
            shared_definition, other = loaded.value.footprints
            changed_sections = tuple(
                replace(section, document=section.document.with_field("accuracy", 3))
                if section.name == "design"
                else section
                for section in shared_definition.footprint.sections
            )
            changed_definition = replace(
                shared_definition,
                footprint=replace(shared_definition.footprint, sections=changed_sections),
            )
            with self.assertRaises(PlainEDAError) as caught:
                source.write_source(
                    replace(loaded.value, footprints=(changed_definition, other)),
                    root / "changed-shared/board.toml",
                )
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_SHARED_SOURCE_CHANGED")
            output = source.write_source(loaded.value, root / "relocated/deep/board.toml")
            reopened = source.load(output)
            self.assertEqual(reopened.document, loaded.document)
            self.assertEqual(reopened.semantic_digest, loaded.semantic_digest)
            emitted = tuple(table(row) for row in sequence(load(output).require("footprints")))
            expected = provider / "board.sources/footprints/connector-2/footprint.toml"
            emitted_ref = emitted[0].require("ref")
            self.assertFalse(Path(emitted_ref).is_absolute())
            self.assertEqual(
                (output.parent / emitted_ref).resolve(), expected.resolve()
            )
            self.assertIsNone(emitted[0].get("schema"))
            expected_ref = Path(os.path.relpath(expected, output.parent)).as_posix()
            self.assertEqual(
                emitted[0],
                Table(
                    tuple(
                        sorted(
                            (
                                ("id", "connector-2"),
                                ("ref", expected_ref),
                            )
                        )
                    )
                ),
            )
            self.assertIsNone(emitted[1].get("ref"))
            self.assertFalse((output.parent / "board.sources/footprints/connector-2").exists())
            second = source.write_source(reopened.value, root / "second/board.toml")
            second_loaded = source.load(second)
            second_definitions = tuple(
                table(row) for row in sequence(load(second).require("footprints"))
            )
            second_ref = second_definitions[0].require("ref")
            self.assertFalse(Path(second_ref).is_absolute())
            self.assertEqual(
                (second.parent / second_ref).resolve(), expected.resolve()
            )
            self.assertEqual(second_loaded.semantic_digest, reopened.semantic_digest)
            first_children = {
                name: payload
                for name, payload in contents(output.parent).items()
                if name != "board.toml"
            }
            second_children = {
                name: payload
                for name, payload in contents(second.parent).items()
                if name != "board.toml"
            }
            self.assertEqual(
                first_children,
                second_children,
            )
            wrong = shared.with_field("schema", "plaineda/footprint/99")
            write(path, document.with_field("footprints", (wrong, rows[1])))
            self.assert_refusal(path, "SOURCE_DOMAIN_MISMATCH")
            self.assertEqual(hashes(provider), provider_before)

    def test_writer_does_not_hide_explicit_wrong_footprint_relationship_schema(self):
        loaded = source.load(SPECIMEN / "board.toml").value
        definition, other = loaded.footprints
        for kind in (File, Ref):
            with self.subTest(kind=kind), temporary_directory() as root:
                wrong = replace(
                    definition,
                    relationship=kind(
                        "board.sources/footprints/connector-2/footprint.toml",
                        definition.id.value,
                        "plaineda/footprint/99",
                    ),
                )
                with self.assertRaises(PlainEDAError) as caught:
                    source.write_source(
                        replace(loaded, footprints=(wrong, other)), root / "board.toml"
                    )
                self.assertEqual(caught.exception.diagnostic.code, "SOURCE_DOMAIN_MISMATCH")

    def test_selected_shared_section_retains_schema_selection_and_provider_authority(self):
        with temporary_directory() as root:
            provider = root / "provider"
            shutil.copytree(SPECIMEN, provider)
            before = hashes(provider)
            shutil.copytree(SPECIMEN, root / "authored")
            path = root / "authored/board.toml"
            original = load(path)
            shared = Table(
                (
                    ("ref", "../provider/board.toml"),
                    ("schema", "plaineda/board/1"),
                    ("section", "routing"),
                )
            )
            write(path, original.with_field("routing", shared))
            loaded = source.load(path)
            output = source.write_source(loaded.value, root / "relocated/deeper/board.toml")
            emitted = table(load(output).require("routing"))
            self.assertEqual(emitted.require("ref"), "../../provider/board.toml")
            self.assertEqual(emitted.require("section"), "routing")
            self.assertEqual(emitted.require("schema"), "plaineda/board/1")
            self.assertFalse((output.parent / "board.sources/routing.toml").exists())
            self.assertEqual(source.load(output).document, loaded.document)
            self.assertEqual(source.load(output).semantic_digest, loaded.semantic_digest)
            self.assert_literal_route(source.load(output))
            second = source.write_source(
                source.load(output).value, root / "relocated/second/board.toml"
            )
            self.assertEqual(contents(output.parent), contents(second.parent))
            write(
                path,
                original.with_field("routing", shared.with_field("schema", "plaineda/board/99")),
            )
            self.assert_refusal(path, "SOURCE_DOMAIN_MISMATCH")
            changed = replace(loaded.value, routing=replace(loaded.value.routing, routes=()))
            with self.assertRaises(PlainEDAError) as caught:
                source.write_source(changed, root / "changed/board.toml")
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_SHARED_SOURCE_CHANGED")
            self.assertEqual(hashes(provider), before)

    def test_authored_route_default_edit_keeps_explicit_segment_override(self):
        with temporary_directory() as root:
            shutil.copytree(SPECIMEN, root / "input")
            path = root / "input/board.toml"
            routing = path.parent / "board.sources/routing.toml"
            routing.write_text(
                routing.read_text().replace("width = 0.2\n", "width = 0.3\n"), encoding="utf-8"
            )
            loaded = source.load(path)
            (route,) = loaded.value.routing.routes
            self.assertEqual(route.width, Decimal("0.3"))
            self.assertEqual(
                tuple(segment.width for segment in route.segments), (None, Decimal("0.25"), None)
            )
            output = source.write_source(loaded.value, root / "output/board.toml")
            self.assertEqual(source.load(output).document, loaded.document)
            self.assertNotIn("schema", dict(table(load(output).require("routing")).entries))

    def test_small_text_edits_keep_unassigned_section_schemas_and_root_version(self):
        with temporary_directory() as root:
            authored = source.blank("Editable", "editable").with_field(
                "drawing", Table((("schema", "plaineda/board-drawing/1"),))
            )
            path = root / "authored/board.toml"
            write(path, authored)
            loaded = source.load(path)
            output = source.write_source(loaded.value, root / "first/board.toml")
            self.assertIsNone(load(output).get("drawing"))
            text = output.read_text().replace('id = "editable"', 'id = "renamed"')
            text = text.replace('name = "Editable"', 'name = "Renamed"')
            output.write_text(text, encoding="utf-8")
            renamed = source.load(output)
            self.assertEqual(renamed.value.id.value, "renamed")
            self.assertEqual(renamed.value.name, "Renamed")
            # Technology is outside the five routed-specimen section slots.
            technology = Table(
                (
                    ("layers", (Table((("name", "TOP"), ("thickness", Decimal("0.035")))),)),
                    ("schema", "plaineda/board-technology/1"),
                )
            )
            write(output, load(output).with_field("technology", technology))
            final = source.write_source(source.load(output).value, root / "second/board.toml")
            self.assertEqual(
                table(load(final).require("technology")).require("schema"),
                "plaineda/board-technology/1",
            )
            self.assertEqual(load(final).require("schema"), "plaineda/board/1")
