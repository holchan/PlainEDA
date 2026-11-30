"""Templates copy owned state, preserve sharing, and publish without partial changes."""

import contextlib
import io
import json
import os
import shutil
import unittest
from dataclasses import replace
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch

from plaineda.cli import main
from plaineda.core import source_clone
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, freeze, load, sequence, table
from plaineda.core.library import Entry, Index
from plaineda.core.resolution import EMPTY_RESOLVER, Provider, Resolver
from plaineda.core.source_clone import Clone, clone
from plaineda.core.source_graph import File, Snapshot, SourceGraph, source
from plaineda.core.source_publication import publish
from plaineda.core.source_publication import publish as publish_candidate
from plaineda.footprint.operations import create
from plaineda.footprint.package import blank, read
from plaineda.schematic.authoring import blank as blank_schematic
from plaineda.schematic.authoring import blank_page
from plaineda.schematic.engine import load as load_schematic
from plaineda.symbol.authoring import blank as blank_symbol
from plaineda.symbol.engine import load as load_symbol
from plaineda.symbol.model import Unit, View, unit_data
from tests.support import directory_junction, temporary_directory


def write(path: Path, document: Table) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dumps(document), encoding="utf-8")


class SourceCloneTests(unittest.TestCase):
    def invoke(self, arguments):
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
            status = main(arguments)
        self.assertEqual(status, 0, stream.getvalue())

    def test_clone_write_preflights_paths_and_case_collisions_before_writing(self):
        with temporary_directory() as root:
            outside = root / "outside.txt"
            outside.write_bytes(b"sentinel")
            candidates = (
                Clone(
                    "design.toml",
                    (("design.toml", b"root"), ("nested/../../outside.txt", b"escaped")),
                    Snapshot((), ()),
                ),
                Clone(
                    "design.toml",
                    (("design.toml", b"root"), (str(outside), b"escaped")),
                    Snapshot((), ()),
                ),
                Clone(
                    "design.toml",
                    (("design.toml", b"root"), ("child.txt", b"a"), ("CHILD.txt", b"b")),
                    Snapshot((), ()),
                ),
                Clone(
                    "design.toml",
                    (("design.toml", b"root"), ("owned", b"file"), ("owned/child.txt", b"x")),
                    Snapshot((), ()),
                ),
            )
            for index, candidate in enumerate(candidates):
                target = root / f"candidate-{index}"
                with self.subTest(index=index), self.assertRaises(PlainEDAError):
                    candidate.write(target)
                self.assertFalse(target.exists())
                self.assertEqual(outside.read_bytes(), b"sentinel")

    def test_clone_write_preflights_existing_file_parent_before_writing_any_member(self):
        with temporary_directory() as root:
            target = root / "candidate"
            target.mkdir()
            blocker = target / "owned"
            blocker.write_bytes(b"preserve existing file")
            candidate = Clone(
                "design.toml",
                (("design.toml", b"root"), ("owned/child.toml", b"child")),
                Snapshot((), ()),
            )

            with self.assertRaises(PlainEDAError) as caught:
                candidate.write(target)

            self.assertEqual(caught.exception.diagnostic.code, "DESTINATION_EXISTS")
            self.assertEqual(blocker.read_bytes(), b"preserve existing file")
            self.assertFalse((target / "design.toml").exists())

    def test_clone_write_refuses_junction_escape(self):
        with temporary_directory() as root:
            target = root / "candidate"
            target.mkdir()
            outside = root / "outside"
            outside.mkdir()
            link = target / "owned"
            try:
                directory_junction(link, outside)
            except OSError as exc:
                self.skipTest(f"Creating a directory junction is unavailable: {exc}")
            try:
                candidate = Clone(
                    "design.toml",
                    (("owned/escaped.txt", b"must not escape"),),
                    Snapshot((), ()),
                )
                with self.assertRaises(PlainEDAError) as caught:
                    candidate.write(target)
                self.assertEqual(caught.exception.diagnostic.code, "SYMLINK_NOT_ALLOWED")
                self.assertFalse((outside / "escaped.txt").exists())
            finally:
                if link.is_junction():
                    link.rmdir()

    def test_public_footprint_clone_keeps_raced_link_inside_staging(self):
        with temporary_directory() as root:
            template = create(root / "template", "Template", root / "state")
            destination = root / "copy"
            protected = root / "protected"
            protected.mkdir()
            sentinel = protected / "design.toml"
            sentinel.write_bytes(b"PROTECTED_SENTINEL")

            ready = Event()
            changed = Event()
            mutation_blocked: list[OSError] = []
            mutation_errors: list[BaseException] = []
            raced_directories: list[Path] = []
            staged_link_created: list[bool] = []
            original_write = source_clone._StagingTree.write_member

            def pause_before_member_write(
                tree: source_clone._StagingTree, relative: str, payload: bytes
            ) -> None:
                if relative == "footprint.sources/design.toml":
                    raced_directories.append(tree.root / "footprint.sources")
                    ready.set()
                    if not changed.wait(15):
                        raise TimeoutError("The symlink racer did not finish.")
                original_write(tree, relative, payload)

            def replace_member_parent() -> None:
                try:
                    if not ready.wait(15):
                        raise TimeoutError("The writer did not reach the member write.")
                    member_parent = raced_directories[0]
                    try:
                        member_parent.rmdir()
                    except OSError as exc:
                        mutation_blocked.append(exc)
                    else:
                        if os.name == "nt":
                            directory_junction(member_parent, protected)
                        else:
                            member_parent.symlink_to(protected, target_is_directory=True)
                            staged_link_created.append(member_parent.is_symlink())
                except BaseException as exc:
                    mutation_errors.append(exc)
                finally:
                    changed.set()

            racer = Thread(target=replace_member_parent)
            stream = io.StringIO()
            try:
                racer.start()
                with (
                    contextlib.redirect_stdout(stream),
                    contextlib.redirect_stderr(stream),
                    patch.object(
                        source_clone._StagingTree,
                        "write_member",
                        pause_before_member_write,
                    ),
                ):
                    status = main(
                        [
                            "--json",
                            "footprint",
                            "new",
                            "Copy",
                            "--template",
                            str(template.manifest_path),
                            "--output",
                            str(destination),
                        ]
                    )
                racer.join(15)

                self.assertFalse(racer.is_alive())
                self.assertEqual(mutation_errors, [])
                self.assertEqual(sentinel.read_bytes(), b"PROTECTED_SENTINEL")
                self.assertEqual({path.name for path in protected.iterdir()}, {"design.toml"})
                if os.name == "nt":
                    self.assertEqual(len(mutation_blocked), 1)
                    self.assertEqual(mutation_blocked[0].winerror, 32)
                    self.assertEqual(status, 0, stream.getvalue())
                    self.assertTrue((destination / "footprint.sources" / "design.toml").is_file())
                else:
                    self.assertEqual(mutation_blocked, [])
                    self.assertEqual(status, 1)
                    self.assertEqual(json.loads(stream.getvalue())["error"], "SYMLINK_NOT_ALLOWED")
                    self.assertEqual(staged_link_created, [True])
            finally:
                changed.set()
                if racer.is_alive():
                    racer.join(15)
                for member_parent in raced_directories:
                    if member_parent.is_junction():
                        member_parent.rmdir()
                    elif member_parent.is_symlink():
                        member_parent.unlink()

    def test_source_publication_rejects_unsafe_clone_members_before_transaction(self):
        with temporary_directory() as root:
            destination = root / "design.toml"
            destination.write_bytes(b"previous source")
            state = root / "state"
            children = "design.sources"
            candidates = (
                Clone(
                    destination.name,
                    (
                        (destination.name, b"new source"),
                        (children + "/../../escaped.txt", b"escaped"),
                    ),
                    Snapshot((), ()),
                ),
                Clone(
                    destination.name,
                    ((destination.name, b"new source"), (str(root / "absolute.txt"), b"x")),
                    Snapshot((), ()),
                ),
                Clone(
                    destination.name,
                    ((destination.name, b"new source"), (destination.name, b"duplicate")),
                    Snapshot((), ()),
                ),
                Clone(
                    destination.name,
                    (
                        (destination.name, b"new source"),
                        (children + "/Child.toml", b"a"),
                        (children + "/child.toml", b"b"),
                    ),
                    Snapshot((), ()),
                ),
                Clone(
                    destination.name,
                    (
                        (destination.name, b"new source"),
                        (children + "/dir", b"file"),
                        (children + "/dir/child.toml", b"x"),
                    ),
                    Snapshot((), ()),
                ),
                Clone("wrong.toml", (("wrong.toml", b"new source"),), Snapshot((), ())),
            )
            for index, candidate in enumerate(candidates):
                with self.subTest(index=index), self.assertRaises(PlainEDAError):
                    publish_candidate(
                        candidate, destination, state, EMPTY_RESOLVER, lambda *_: None
                    )
                self.assertEqual(destination.read_bytes(), b"previous source")
                self.assertFalse(state.exists())

    def test_source_publication_rechecks_provider_binding_before_commit(self):
        with temporary_directory() as root:
            libraries = (root / "library-a", root / "library-b")
            for library in libraries:
                library.mkdir()
                (library / "part.toml").write_bytes(b"same provider artifact")
                write(
                    library / "plaineda-library.toml",
                    Index((Entry("symbol:part", "part.toml"),)).document(),
                )
            provider = root / "provider"
            try:
                directory_junction(provider, libraries[0])
            except OSError as exc:
                self.skipTest(f"Creating a directory junction is unavailable: {exc}")
            try:
                resolver = Resolver((Provider("parts", provider),))
                graph = resolver.source_graph()
                selected = resolver.select("symbol@parts:part", graph)
                graph.read_bytes(selected)
                snapshot = graph.snapshot()
                destination = root / "output" / "design.toml"
                state = root / "state"
                candidate = Clone(destination.name, ((destination.name, b"candidate"),), snapshot)

                verify = Snapshot.verify
                retargeted = False

                def verify_then_retarget(value: Snapshot) -> None:
                    nonlocal retargeted
                    verify(value)
                    if not retargeted:
                        retargeted = True
                        provider.rmdir()
                        directory_junction(provider, libraries[1])

                with (
                    patch.object(Snapshot, "verify", verify_then_retarget),
                    self.assertRaises(PlainEDAError) as caught,
                ):
                    publish_candidate(candidate, destination, state, resolver, lambda *_: None)
                self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
                self.assertFalse(destination.exists())
            finally:
                if provider.is_junction():
                    provider.rmdir()

    def test_symbol_owned_unit_is_copied_but_nearby_ref_remains_shared(self):
        with temporary_directory() as root:
            template = root / "template/symbol.toml"
            owned, shared = Unit("A"), Unit("B")
            write(template.parent / "units/A.toml", unit_data(owned))
            # The shared source is physically inside the template directory.
            # That location must never turn Ref into ownership.
            write(template.parent / "shared.toml", unit_data(shared))
            write(
                template,
                blank_symbol()
                .with_field(
                    "units",
                    (
                        Table((("file", "units/A.toml"),)),
                        Table((("ref", "shared.toml"),)),
                    ),
                )
                .with_field("properties", Table((("ref", "literal-property"),)))
                .with_field(
                    "mappings",
                    (
                        table(freeze({"unit": "A", "designator": "A"})),
                        table(freeze({"unit": "B", "designator": "B"})),
                    ),
                ),
            )
            target = root / "copies/new/symbol.toml"
            self.invoke(
                ["symbol", "new", "Copy", "--template", str(template), "--output", str(target)]
            )
            result = load_symbol(target)
            self.assertEqual(result.value.units, (owned, shared))
            self.assertEqual(result.value.properties.require("ref"), "literal-property")
            authored = load(target)
            self.assertEqual(
                table(sequence(authored.require("units"))[0]).require("file"),
                "symbol.sources/units/A.toml",
            )
            self.assertEqual(
                table(sequence(authored.require("units"))[1]).require("ref"),
                "../../template/shared.toml",
            )
            write(
                template.parent / "units/A.toml",
                unit_data(replace(owned, views=(View("normal", reference="Q"),))),
            )
            changed = replace(shared, views=(View("normal", reference="X"),))
            write(template.parent / "shared.toml", unit_data(changed))
            self.assertEqual(load_symbol(target).value.units, (owned, changed))
            template.unlink()
            shutil.rmtree(template.parent / "units")
            self.assertEqual(load_symbol(target).value.units, (owned, changed))
            (template.parent / "shared.toml").unlink()
            with self.assertRaises(PlainEDAError) as caught:
                load_symbol(target)
            self.assertEqual(caught.exception.diagnostic.code, "SOURCE_NOT_FOUND")

    def test_schematic_split_pages_and_nested_private_units_survive_template_deletion(self):
        with temporary_directory() as root:
            template = root / "template/schematic.toml"
            write(template.parent / "units/main.toml", unit_data(Unit("block")))
            page = blank_page().with_field(
                "instances",
                (
                    table(
                        freeze(
                            {
                                "reference": "X1",
                                "definition": {"file": "../units/main.toml"},
                                "unit": "block",
                                "at": [0, 0],
                            }
                        )
                    ),
                ),
            )
            write(template.parent / "pages/main.toml", page)
            write(
                template,
                blank_schematic().with_field("pages", (Table((("file", "pages/main.toml"),)),)),
            )
            target = root / "copy/design.toml"
            self.invoke(
                ["schematic", "new", "Copy", "--template", str(template), "--output", str(target)]
            )
            before = load_schematic(target).value
            self.assertEqual(before.pages[0].instances[0].reference, "X1")
            self.assertTrue((target.parent / "design.sources/pages/main.toml").is_file())
            self.assertTrue((target.parent / "design.sources/units/main.toml").is_file())
            shutil.rmtree(template.parent)
            self.assertEqual(load_schematic(target).value, before)

    def test_footprint_preserves_shared_parameters_but_copies_private_design(self):
        with temporary_directory() as root:
            state = root / "state"
            base = create(root / "template", "Template", state)
            shared = root / "project/parameters.toml"
            write(shared, blank("parameters").without("source"))
            domains = table(base.manifest.require("domains")).with_field(
                "parameters", Table((("ref", "../project/parameters.toml"),))
            )
            write(base.manifest_path, base.manifest.with_field("domains", domains))
            base = read(base.root)
            target = create(root / "copies/new", "Copy", state, template=base)
            self.assertEqual(target.semantic_state, base.semantic_state)
            self.assertEqual(
                table(table(target.manifest.require("domains")).require("parameters")).require(
                    "ref"
                ),
                "../../project/parameters.toml",
            )
            write(
                base.root / "design.toml",
                base.section("design").with_field("design_type", "MECHANICAL"),
            )
            self.assertEqual(read(target.root).section("design").require("design_type"), "PACKAGE")
            write(shared, load(shared).with_field("display", Table((("highlight_color", 5),))))
            for package in (base.root, target.root):
                self.assertEqual(
                    table(read(package).section("parameters").require("display")).require(
                        "highlight_color"
                    ),
                    5,
                )
            shutil.rmtree(base.root)
            self.assertEqual(
                table(read(target.root).section("parameters").require("display")).require(
                    "highlight_color"
                ),
                5,
            )
            shared.unlink()
            with self.assertRaises(PlainEDAError) as caught:
                read(target.root)
            self.assertEqual(caught.exception.diagnostic.code, "SOURCE_NOT_FOUND")

    def test_footprint_keeps_shared_property_source_and_copies_external_step_asset(self):
        from plaineda.core.values import EntityId
        from plaineda.footprint.step import Model, Step

        with temporary_directory() as root:
            base = create(root / "template", "Template", root / "state")
            project = root / "project"
            project.mkdir()
            properties = project / "properties.toml"
            write(properties, blank("properties").without("source"))
            asset = project / "body.step"
            payload = b"ISO-10303-21;\nHEADER;ENDSEC;\nDATA;ENDSEC;\nEND-ISO-10303-21;\n"
            asset.write_bytes(payload)
            write(
                base.root / "step.toml",
                Step(
                    (Model(EntityId("model:body"), "../project/body.step", "primary"),)
                ).document(),
            )
            domains = (
                table(base.manifest.require("domains"))
                .with_field("step", "step.toml")
                .with_field("properties", Table((("ref", "../project/properties.toml"),)))
            )
            write(base.manifest_path, base.manifest.with_field("domains", domains))
            base = read(base.root)
            target = create(root / "copy/deeper", "Copy", root / "state", template=base)
            self.assertEqual(target.semantic_state, base.semantic_state)
            self.assertEqual(target.assets[0].path.read_bytes(), payload)
            self.assertTrue(target.assets[0].path.is_relative_to(target.root))
            self.assertEqual(
                table(table(target.manifest.require("domains")).require("properties")).require(
                    "ref"
                ),
                "../../project/properties.toml",
            )
            before = target.semantic_state
            shutil.rmtree(base.root)
            asset.unlink()
            self.assertEqual(read(target.root).semantic_state, before)

    def test_conversion_rebases_shared_properties_from_owned_footprint_manifest(self):
        from decimal import Decimal

        from plaineda.board import model as board_model
        from plaineda.board.source import load as load_board
        from plaineda.board.source import write_source
        from plaineda.core.values import EntityId, Units

        for nested in (False, True):
            with self.subTest(nested=nested), temporary_directory() as root:
                base = create(root / "template", "Template", root / "state")
                shared = root / "project/properties.toml"
                write(
                    shared,
                    blank("properties")
                    .without("source")
                    .with_field(
                        "assignments",
                        (
                            table(
                                freeze(
                                    {
                                        "target": "design",
                                        "property": "NOTE",
                                        "value": "Original",
                                    }
                                )
                            ),
                        ),
                    ),
                )
                design = table(base.manifest.require("domains")).require("design")
                self.assertIsInstance(design, str)
                design_path = base.root / str(design)
                write(
                    design_path,
                    load(design_path).with_field(
                        "extents",
                        table(
                            freeze(
                                {
                                    "min_x": -10,
                                    "min_y": -10,
                                    "max_x": Decimal("10.1234"),
                                    "max_y": 10,
                                }
                            )
                        ),
                    ),
                )
                domains = table(base.manifest.require("domains")).with_field(
                    "properties",
                    Table((("ref", "../project/properties.toml"),)),
                )
                write(base.manifest_path, base.manifest.with_field("domains", domains))
                base = read(base.root)
                manifest = base.manifest_path
                if nested:
                    manifest = root / "board/board.toml"
                    write_source(
                        board_model.Board(
                            EntityId("board:consumer"),
                            "Consumer",
                            Units("mm", 4),
                            footprints=(
                                board_model.FootprintDefinition(
                                    base.id,
                                    base,
                                    File("../template/footprint.toml"),
                                ),
                            ),
                        ),
                        manifest,
                    )
                before = shared.read_bytes()
                destination = root / "copy/deeper/package"
                self.invoke(
                    [
                        "convert",
                        str(manifest),
                        "--accuracy",
                        "4" if nested else "2",
                        "--output",
                        str(destination),
                        "--json",
                    ]
                )

                def published(nested=nested, destination=destination, read=read):
                    if nested:
                        return load_board(destination / "board.toml").value.footprints[0].footprint
                    return read(destination)

                converted = published()
                self.assertEqual(
                    table(converted.section("design").require("extents")).require("max_x"),
                    Decimal("10.1234") if nested else Decimal("10.12"),
                )
                ref = table(
                    table(converted.manifest.require("domains")).require("properties")
                ).require("ref")
                self.assertFalse(Path(str(ref)).is_absolute())
                self.assertEqual((converted.root / str(ref)).resolve(), shared.resolve())
                self.assertEqual(shared.read_bytes(), before)
                shared.write_bytes(before.replace(b"Original", b"Updated"))
                self.assertIn("Updated", str(published().semantic_state))

    def test_board_writer_rebases_shared_footprint_and_attachment_and_keeps_absolute_refs(self):
        from plaineda.board.source import load as load_board
        from plaineda.board.source import write_source

        for absolute in (False, True):
            with self.subTest(absolute=absolute), temporary_directory() as root:
                shared = create(root / "library@rev/part", "Part", root / "state")
                asset = root / "library@rev/note.txt"
                asset.write_bytes(b"shared attachment")
                footprint_ref = (
                    shared.manifest_path.as_posix()
                    if absolute
                    else "../library@rev/part/footprint.toml"
                )
                asset_ref = asset.as_posix() if absolute else "../library@rev/note.txt"
                manifest = root / "consumer/board.toml"
                relationship = table(
                    freeze(
                        {
                            "ref": footprint_ref,
                            "id": shared.id.value,
                            "schema": "plaineda/footprint/1",
                        }
                    )
                )
                write(
                    manifest,
                    table(
                        freeze(
                            {
                                "schema": "plaineda/board/1",
                                "id": "board:consumer",
                                "name": "Consumer",
                                "units": "mm",
                                "accuracy": 4,
                                "footprints": [relationship],
                                "attachments": [
                                    {"name": "note", "media_type": "text/plain", "ref": asset_ref}
                                ],
                            }
                        )
                    ),
                )
                original = load_board(manifest)
                destination = root / "copy/deeper/board.toml"
                write_source(original.value, destination)
                result = load_board(destination)
                self.assertEqual(result.document, original.document)
                emitted = load(destination)
                footprint = table(sequence(emitted.require("footprints"))[0])
                attachment = table(sequence(emitted.require("attachments"))[0])
                self.assertEqual(footprint.require("id"), relationship.require("id"))
                self.assertEqual(footprint.require("schema"), relationship.require("schema"))
                for row, target, spelling in (
                    (footprint, shared.manifest_path, footprint_ref),
                    (attachment, asset, asset_ref),
                ):
                    ref = str(row.require("ref"))
                    self.assertEqual(Path(ref).is_absolute(), absolute)
                    self.assertEqual((destination.parent / ref).resolve(), target.resolve())
                    if absolute:
                        self.assertEqual(ref, spelling)

    def test_explicit_composition_retargets_owned_source_and_preserves_external_base(self):
        with temporary_directory() as root:
            original = root / "original"
            external = root / "shared.toml"
            external.write_text("value=3\n", encoding="utf-8")
            write(original / "base.toml", table(freeze({"value": 1})))
            write(
                original / "derived.toml",
                table(freeze({"compose": [{"source": "base.toml"}, {"source": "../shared.toml"}]})),
            )
            selected = original / "root.toml"
            write(
                selected,
                table(
                    freeze(
                        {
                            "schema": "test/artifact/1",
                            "id": "a",
                            "name": "A",
                            "owned": {"file": "base.toml"},
                            "derived": {"file": "derived.toml"},
                        }
                    )
                ),
            )
            graph = SourceGraph()
            document = graph.resolve_table(selected)
            for field in ("owned", "derived"):
                graph.resolve_table(source(table(document.require(field))), owner=selected)
            target = root / "copy/root.toml"
            candidate = clone(graph, selected, target, identity="b", name="B")
            candidate.write(target.parent)
            operations = sequence(load(target.parent / "derived.toml").require("compose"))
            self.assertEqual(table(operations[0]).require("source"), "base.toml")
            self.assertEqual(table(operations[1]).require("source"), "../shared.toml")
            shutil.rmtree(original)
            self.assertEqual(
                SourceGraph().resolve_table(File("derived.toml"), owner=target).require("value"), 3
            )

    def test_clone_refuses_input_race_and_rolls_back_grouped_output(self):
        with temporary_directory() as root:
            selected = root / "template/symbol.toml"
            child = selected.parent / "units/A.toml"
            write(child, unit_data(Unit("A")))
            write(
                selected, blank_symbol().with_field("units", (Table((("file", "units/A.toml"),)),))
            )
            graph = SourceGraph()
            load_symbol(selected, graph)
            target = root / "copy/part.toml"
            candidate = clone(
                graph, selected, target, identity="b", name="B", owned_directory="part.sources"
            )

            def reject_published(path, context):
                result = load_symbol(path, context)
                if path == target:
                    raise PlainEDAError("INJECTED", "Publication interrupted after rename.")
                return result

            with self.assertRaises(PlainEDAError):
                publish(candidate, target, root / "state", EMPTY_RESOLVER, reject_published)
            self.assertFalse(target.exists())
            self.assertFalse((target.parent / "part.sources").exists())
            child.write_text("invalid changed input", encoding="utf-8")
            with self.assertRaises(PlainEDAError) as caught:
                candidate.write(root / "raced")
            self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
            self.assertFalse((root / "raced").exists())

    def test_provider_qualified_ref_survives_clone_without_copying_shared_definition(self):
        with temporary_directory() as root:
            shared = root / "library/shared.toml"
            write(shared, blank_symbol())
            write(
                shared.parent / "plaineda-library.toml",
                table(
                    freeze(
                        {
                            "schema": "plaineda/library-index/1",
                            "artifacts": [{"id": "symbol:shared", "path": "shared.toml"}],
                        }
                    )
                ),
            )
            selected = root / "template/symbol.toml"
            reference = table(freeze({"ref": "symbol@parts:shared", "section": "units[main]"}))
            write(selected, blank_symbol().with_field("units", (reference,)))
            resolver = Resolver((Provider("parts", shared.parent),))
            graph = resolver.source_graph()
            before = load_symbol(selected, graph)
            destination = root / "copy/symbol.toml"
            candidate = clone(
                graph,
                selected,
                destination,
                identity="copy",
                name="Copy",
                owned_directory="symbol.sources",
            )
            publish(candidate, destination, root / "state", resolver, load_symbol)
            self.assertEqual(sequence(load(destination).require("units")), (reference,))
            after = load_symbol(destination, resolver.source_graph())
            self.assertEqual(after.value.units, before.value.units)
            self.assertEqual(len(candidate.files), 1)
            self.assertIn(shared, {item.path for item in after.snapshot.inputs})

    def test_logical_bitmap_asset_is_copied_and_needs_no_provider_after_clone(self):
        from plaineda.core.geometry import Point
        from plaineda.symbol.images import Bitmap, Image
        from plaineda.symbol.model import Symbol
        from plaineda.symbol.source import clone_document, source_data
        from tests.fixtures.capture_images import bitmap

        with temporary_directory() as root:
            asset = root / "original.bmp"
            asset.write_bytes(bitmap())
            image = Image(
                Point(0, 0),
                (Point(0, 0), Point(20, 20)),
                Bitmap.decode(asset.read_bytes(), "asset:logo"),
            )
            symbol = Symbol("part", "Part", (Unit("main", (View("normal", images=(image,)),)),))
            selected = root / "template/symbol.toml"
            write(selected, source_data(symbol))
            graph = SourceGraph(references=lambda _locator, _graph: asset)
            load_symbol(selected, graph)
            target = root / "copy/symbol.toml"
            candidate = clone(
                graph,
                selected,
                target,
                identity="copy",
                name="Copy",
                owned_directory="symbol.sources",
                rewrite_document=clone_document,
            )
            candidate.write(target.parent)
            asset.unlink()
            copied = load_symbol(target).value.units[0].views[0].images[0]
            self.assertEqual(copied.asset.content, image.asset.content)
            self.assertNotEqual(copied.asset.locator, "asset:logo")

    def test_reclone_keeps_owned_layout_stable_and_rebases_relative_shared_ref(self):
        with temporary_directory() as root:
            shared = root / "shared.toml"
            write(shared, unit_data(Unit("main")))
            selected = root / "first/symbol.toml"
            write(selected.parent / "units/main.toml", Table((("ref", "../../shared.toml"),)))
            write(
                selected,
                blank_symbol().with_field("units", (Table((("file", "units/main.toml"),)),)),
            )
            for folder in ("second", "deep/third"):
                graph = SourceGraph()
                load_symbol(selected, graph)
                target = root / folder / "symbol.toml"
                candidate = clone(
                    graph,
                    selected,
                    target,
                    identity="copy",
                    name="Copy",
                    owned_directory="symbol.sources",
                )
                publish(candidate, target, root / "state", EMPTY_RESOLVER, load_symbol)
                self.assertEqual(
                    table(sequence(load(target).require("units"))[0]).require("file"),
                    "symbol.sources/units/main.toml",
                )
                self.assertEqual(load_symbol(target).value.units[0].id, "main")
                selected = target

    def test_public_template_creation_rejects_reserved_owned_file_name(self):
        with temporary_directory() as root:
            template = root / "template/symbol.toml"
            write(
                template,
                blank_symbol().with_field("units", (Table((("file", "COM1 .toml"),)),)),
            )
            target = root / "copy/symbol.toml"
            stream = io.StringIO()
            with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
                status = main(
                    [
                        "--json",
                        "symbol",
                        "new",
                        "Copy",
                        "--template",
                        str(template),
                        "--output",
                        str(target),
                    ]
                )

            self.assertEqual(status, 1)
            self.assertEqual(json.loads(stream.getvalue())["error"], "INVALID_OWNED_FILE")
            self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
