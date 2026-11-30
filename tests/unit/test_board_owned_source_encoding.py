"""Compact typed Board ownership preserves independent sources and shared authority."""

import hashlib
import io
import json
import os
import shutil
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from decimal import Decimal, getcontext
from pathlib import Path

from plaineda.board import model as m
from plaineda.board import source
from plaineda.cli import main
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, load, sequence, table
from plaineda.core.resolution import Provider, Resolver
from plaineda.core.source_graph import File, Ref
from plaineda.core.workspace import initialize_workspace
from tests.fixtures.board_vias import via_board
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


DEFINITIONS = (
    ("footprints", "footprint.toml", "plaineda/footprint/1"),
    ("padstacks", "padstack.toml", "plaineda/footprint-padstack/1"),
    ("module_definitions", "module.toml", "plaineda/board-module/1"),
    ("via_structure_definitions", "via-structure.toml", "plaineda/board-via-structure/1"),
)


def forwarded_definitions(root):
    library = root / "library"
    for revision, diameter in (("A", "0.3"), ("B", "0.4")):
        directory = library / revision
        shutil.copytree(ROOT / "docs/examples/footprint/blank", directory)
        path = directory / "footprint.toml"
        write(path, load(path).with_field("id", "part").with_field("name", revision))
        recipe = via_board().padstacks[0].document()
        write(
            directory / "padstack.toml",
            recipe.with_field(
                "drill", table(recipe.require("drill")).with_field("diameter", Decimal(diameter))
            ),
        )
        for _, filename, schema in DEFINITIONS[2:]:
            write(
                directory / filename,
                Table(
                    (
                        ("id", "part"),
                        ("logical", Table((("nets", (Table((("name", revision),)),)),))),
                        ("schema", schema),
                    )
                ),
            )
    document = source.blank("Forwarded definitions", "forwarded")
    for scope, filename, schema in DEFINITIONS:
        write(library / filename, Table((("ref", "A/" + filename),)))
        row = Table((("ref", "../library/" + filename), ("schema", schema)))
        if scope != "padstacks":
            row = row.with_field("id", "part")
        document = document.with_field(scope, (row,))
    path = root / "designs/board.toml"
    write(path, document)
    return path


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

    def assert_definition_values(self, resolved, revision):
        board = resolved.value
        self.assertEqual(board.footprints[0].id.value, "part")
        self.assertEqual(board.footprints[0].footprint.name, revision)
        self.assertEqual(board.padstacks[0].name, "BOARD_THROUGH")
        self.assertEqual(
            board.padstacks[0].drill.width, Decimal("0.3" if revision == "A" else "0.4")
        )
        for definition in (*board.module_definitions, *board.via_structure_definitions):
            self.assertEqual(definition.id.value, "part")
            self.assertEqual(tuple(net.name for net in definition.logical.nets), (revision,))

    def assert_ref_edge(self, resolved, owner, target):
        self.assertIn(
            (str(owner.resolve()), str(target.resolve()), "ref"),
            {(edge.owner, edge.target, edge.relationship) for edge in resolved.snapshot.edges},
        )

    def test_same_grid_convert_keeps_padstack_forwarder_and_snapshot(self):
        with temporary_directory() as root:
            recipe = via_board().padstacks[0].document()
            for revision, diameter in (("A", "0.3"), ("B", "0.4")):
                write(
                    root / "library" / (revision + ".toml"),
                    recipe.with_field(
                        "drill",
                        table(recipe.require("drill")).with_field("diameter", Decimal(diameter)),
                    ),
                )
            forwarder = root / "library/current.toml"
            write(forwarder, Table((("ref", "A.toml"),)))
            path = root / "designs/board.toml"
            write(
                path,
                source.blank("Forwarded via", "forwarded-via").with_field(
                    "padstacks", (Table((("ref", "../library/current.toml"),)),)
                ),
            )
            workspace, _ = initialize_workspace(root / "workspace")
            output = io.StringIO()
            with redirect_stdout(output):
                code = main(
                    [
                        "convert",
                        str(path),
                        "--unit",
                        "mm",
                        "--accuracy",
                        "4",
                        "--output",
                        str(root / "copies/deep"),
                        "--workspace",
                        str(workspace.root),
                        "--json",
                    ],
                    checkout=ROOT,
                )
            self.assertEqual(code, 0, output.getvalue())
            json.loads(output.getvalue())
            copied = root / "copies/deep/board.toml"
            emitted = table(sequence(load(copied).require("padstacks"))[0])
            locator = emitted.require("ref")
            self.assertFalse(Path(locator).is_absolute())
            self.assertEqual((copied.parent / locator).resolve(), forwarder.resolve())
            before = source.load(copied)
            for selected in (source.load(path), before):
                self.assertEqual(selected.value.padstacks[0].drill.width, Decimal("0.3"))
                selected.snapshot.verify()
            write(forwarder, Table((("ref", "B.toml"),)))
            for manifest in (path, copied):
                selected = source.load(manifest)
                self.assertEqual(selected.value.padstacks[0].drill.width, Decimal("0.4"))
                self.assert_ref_edge(selected, manifest, forwarder)
                self.assert_ref_edge(selected, forwarder, root / "library/B.toml")
            with self.assertRaises(PlainEDAError) as caught:
                before.snapshot.verify()
            self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
            self.assertEqual(Path(caught.exception.diagnostic.location), forwarder.resolve())

    def test_definition_forwarders_survive_two_relocations_and_keep_direct_refs(self):
        for form in ("relative", "absolute", "logical"):
            with self.subTest(form=form), temporary_directory() as root:
                path = forwarded_definitions(root)
                resolver = Resolver((Provider("parts", root / "library"),))
                if form == "logical":
                    write(
                        root / "library/plaineda-library.toml",
                        Table(
                            (
                                (
                                    "artifacts",
                                    (
                                        Table(
                                            (("id", "footprint:part"), ("path", "footprint.toml"))
                                        ),
                                    ),
                                ),
                                ("schema", "plaineda/library-index/1"),
                            )
                        ),
                    )
                document = load(path)
                direct = document
                for scope, filename, _ in DEFINITIONS:
                    row = table(sequence(document.require(scope))[0])
                    direct = direct.with_field(
                        scope,
                        (
                            row.with_field(
                                "ref",
                                (root / "library/A" / filename).as_posix()
                                if form == "absolute"
                                else "../library/A/" + filename,
                            ),
                        ),
                    )
                    if form == "absolute":
                        row = row.with_field("ref", (root / "library" / filename).as_posix())
                    elif form == "logical" and scope == "footprints":
                        row = row.with_field("ref", "footprint@PaRtS:part")
                    document = document.with_field(scope, (row,))
                write(path, document)
                direct_path = root / "designs/direct.toml"
                write(direct_path, direct)
                original = source.load(path, resolver.source_graph())
                self.assert_definition_values(original, "A")
                direct_copy = source.write_source(
                    source.load(direct_path).value, root / "direct-copy/deeper/board.toml"
                )
                first = root / "copies/first/board.toml"
                staging = source.write_source(
                    original.value, root / "staging/board.toml", final_manifest=first
                )
                first.parent.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(staging.parent, first.parent)
                first_loaded = source.load(first, resolver.source_graph())
                second = source.write_source(
                    first_loaded.value, root / "copies/deeper/second/board.toml"
                )
                for manifest in (first, second):
                    self.assert_definition_values(
                        source.load(manifest, resolver.source_graph()), "A"
                    )
                    for scope, filename, _ in DEFINITIONS:
                        row = table(sequence(load(manifest).require(scope))[0])
                        declared = table(sequence(document.require(scope))[0])
                        self.assertEqual(row.without("ref"), declared.without("ref"))
                        locator = row.require("ref")
                        if form == "absolute" or form == "logical" and scope == "footprints":
                            self.assertEqual(locator, declared.require("ref"))
                        else:
                            self.assertFalse(Path(locator).is_absolute())
                            self.assertEqual(
                                (manifest.parent / locator).resolve(),
                                (root / "library" / filename).resolve(),
                            )
                for _, filename, _ in DEFINITIONS:
                    write(root / "library" / filename, Table((("ref", "B/" + filename),)))
                for manifest in (path, first, second):
                    selected = source.load(manifest, resolver.source_graph())
                    self.assert_definition_values(selected, "B")
                    for _, filename, _ in DEFINITIONS:
                        forwarder = root / "library" / filename
                        self.assert_ref_edge(selected, manifest, forwarder)
                        self.assert_ref_edge(selected, forwarder, root / "library/B" / filename)
                    footprint = selected.value.footprints[0].footprint
                    design = next(
                        section for section in footprint.sections if section.name == "design"
                    )
                    self.assertEqual(
                        design.path, (root / "library/B/footprint.sources/design.toml").resolve()
                    )
                self.assert_definition_values(source.load(direct_path), "A")
                self.assert_definition_values(source.load(direct_copy), "A")

    def test_forwarded_footprint_assertions_still_apply_after_copying(self):
        for field, wrong, code in (
            ("id", "other", "REFERENCE_ID_MISMATCH"),
            ("schema", "plaineda/footprint/99", "SOURCE_DOMAIN_MISMATCH"),
        ):
            with self.subTest(field=field), temporary_directory() as root:
                path = forwarded_definitions(root)
                copied = source.write_source(source.load(path).value, root / "copy/board.toml")
                target = root / "library/B/footprint.toml"
                write(target, load(target).with_field(field, wrong))
                write(root / "library/footprint.toml", Table((("ref", "B/footprint.toml"),)))
                for manifest in (path, copied):
                    self.assert_refusal(manifest, code)

    def test_definition_refs_resolve_at_forwarded_board_declaration(self):
        with temporary_directory() as root:
            declaration = forwarded_definitions(root)
            entry = root / "entry/board.toml"
            write(entry, Table((("ref", "../designs/board.toml"),)))
            selected = source.load(entry)
            copied = source.write_source(selected.value, root / "copies/deep/board.toml")
            for _, filename, _ in DEFINITIONS:
                forwarder = root / "library" / filename
                self.assert_ref_edge(selected, declaration, forwarder)
                write(forwarder, Table((("ref", "B/" + filename),)))
            for manifest in (entry, copied):
                self.assert_definition_values(source.load(manifest), "B")

    def test_explicit_footprint_ref_edit_keeps_new_locator(self):
        with temporary_directory() as root:
            path = forwarded_definitions(root)
            board = source.load(path).value
            definition = board.footprints[0]
            relationship = Ref("../library/B/footprint.toml", "part", "plaineda/footprint/1")
            edited = replace(board, footprints=(replace(definition, relationship=relationship),))
            copied = source.write_source(edited, root / "edited/board.toml")
            row = table(sequence(load(copied).require("footprints"))[0])
            self.assertEqual(row.require("ref"), relationship.locator)
            self.assertEqual(source.load(copied).value.footprints[0].footprint.name, "B")

    def test_forwarded_shared_edits_are_refused_for_each_definition_kind(self):
        with temporary_directory() as root:
            path = forwarded_definitions(root)
            board = source.load(path).value
            footprint = board.footprints[0]
            recipe = board.padstacks[0]
            edited_sections = tuple(
                replace(section, document=section.document.with_field("accuracy", 3))
                if section.name == "design"
                else section
                for section in footprint.footprint.sections
            )
            changed = (
                replace(
                    board,
                    footprints=(
                        replace(
                            footprint,
                            footprint=replace(footprint.footprint, sections=edited_sections),
                        ),
                    ),
                ),
                replace(
                    board,
                    padstacks=(replace(recipe, drill=replace(recipe.drill, width=Decimal("0.5"))),),
                ),
                replace(
                    board,
                    module_definitions=(
                        replace(
                            board.module_definitions[0], logical=m.BoardLogical((m.Net("EDITED"),))
                        ),
                    ),
                ),
                replace(
                    board,
                    via_structure_definitions=(
                        replace(
                            board.via_structure_definitions[0],
                            logical=m.BoardLogical((m.Net("EDITED"),)),
                        ),
                    ),
                ),
            )
            before = contents(root / "library")
            for (scope, _, _), edited in zip(DEFINITIONS, changed, strict=True):
                with self.subTest(scope=scope):
                    with self.assertRaises(PlainEDAError) as caught:
                        source.write_source(edited, root / scope / "board.toml")
                    self.assertEqual(
                        caught.exception.diagnostic.code, "BOARD_SHARED_SOURCE_CHANGED"
                    )
            self.assertEqual(contents(root / "library"), before)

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
