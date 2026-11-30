"""Declared membership stays explicit, repeatable, and independent of local file names."""

import contextlib
import io
import json
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from plaineda.cli import main
from plaineda.commands.artifacts import load as load_artifact
from plaineda.commands.footprint import artifact as load_footprint
from plaineda.commands.refactor import prepare
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, load, sequence, table
from plaineda.core.library import Index, register
from plaineda.core.resolution import Provider, Reference, Resolver
from plaineda.core.transactions import Publication
from plaineda.core.workspace import initialize_workspace
from plaineda.footprint.artwork import Artwork
from plaineda.footprint.sources import Sources
from plaineda.native.max.edit_session import read_session
from plaineda.schematic.authoring import blank as schematic_blank
from plaineda.symbol.authoring import blank as symbol_blank
from plaineda.symbol.source import load_collection
from tests.support import temporary_directory


class LibraryTests(unittest.TestCase):
    @staticmethod
    def collection(path, reference):
        path.write_text(
            dumps(
                table(
                    freeze(
                        {
                            "schema": "plaineda/collection/1",
                            "domain": "symbol",
                            "symbols": [{"ref": reference, "id": "BlankSymbol"}],
                        }
                    )
                )
            ),
            encoding="utf-8",
        )

    def test_library_rename_preview_and_apply_preserve_reference_qualification(self):
        for qualifier in ("@PARTS", ""):
            with self.subTest(qualifier=qualifier), temporary_directory() as root:
                source = root / "symbol.toml"
                source.write_text(dumps(symbol_blank("BlankSymbol")), encoding="utf-8")
                library = root / "parts"
                register(library, "symbol:old", source, root / "state")
                index, consumer = library / "plaineda-library.toml", root / "collection.toml"
                self.collection(consumer, f"symbol{qualifier}:old")
                before = (index.read_bytes(), consumer.read_bytes(), source.read_bytes())
                arguments = [
                    "refactor",
                    "rename",
                    str(index),
                    "library-artifact",
                    "symbol:old",
                    "symbol:new",
                    "--within",
                    str(consumer),
                    "--library",
                    f"parts={library}",
                    "--json",
                ]
                stream = io.StringIO()
                with contextlib.redirect_stdout(stream):
                    code = main(arguments)
                self.assertEqual(code, 0, stream.getvalue())
                preview = json.loads(stream.getvalue())
                self.assertFalse(preview["applied"])
                self.assertEqual(
                    {(row["file"], row["before"], row["after"]) for row in preview["changes"]},
                    {
                        (str(index), "symbol:old", "symbol:new"),
                        (str(consumer), f"symbol{qualifier}:old", f"symbol{qualifier}:new"),
                    },
                )
                self.assertEqual(
                    (index.read_bytes(), consumer.read_bytes(), source.read_bytes()), before
                )
                stream = io.StringIO()
                with contextlib.redirect_stdout(stream):
                    code = main([*arguments, "--apply"])
                self.assertEqual(code, 0, stream.getvalue())
                self.assertTrue(json.loads(stream.getvalue())["applied"])
                self.assertEqual(
                    table(sequence(load(consumer).require("symbols"))[0]).require("ref"),
                    f"symbol{qualifier}:new",
                )
                resolver = Resolver((Provider("parts", library),))
                self.assertEqual(
                    load_collection(consumer, resolver.source_graph()).value.symbols[0].id,
                    "BlankSymbol",
                )
                self.assertEqual(source.read_bytes(), before[2])
                with self.assertRaises(PlainEDAError) as failure:
                    resolver.artifact(Reference.parse(f"symbol{qualifier}:old"))
                self.assertEqual(failure.exception.diagnostic.code, "REFERENCE_NOT_FOUND")

    def test_rename_binds_one_index_even_when_two_providers_share_the_source(self):
        with temporary_directory() as root:
            source = root / "symbol.toml"
            source.write_text(dumps(symbol_blank("BlankSymbol")), encoding="utf-8")
            parts, spares = root / "parts", root / "spares"
            for library in (parts, spares):
                register(library, "symbol:old", source, root / "state")
            first, second = root / "first.toml", root / "second.toml"
            self.collection(first, "symbol@PARTS:old")
            self.collection(second, "symbol@spares:old")
            resolver = Resolver((Provider("parts", parts), Provider("spares", spares)))
            with self.assertRaises(PlainEDAError) as failure:
                resolver.artifact(Reference.parse("symbol:old"))
            self.assertEqual(failure.exception.diagnostic.code, "REFERENCE_AMBIGUOUS")
            index, other_index = parts / "plaineda-library.toml", spares / "plaineda-library.toml"
            before = (other_index.read_bytes(), second.read_bytes(), source.read_bytes())
            plan, validate = prepare(
                index,
                "library-artifact",
                "symbol:old",
                "symbol:new",
                resolver,
                within=(first, second),
            )
            self.assertEqual({change.location.file for change in plan.changes}, {index, first})
            self.assertIn(other_index, dict(plan.snapshot.publication_inputs))
            plan.apply(root / "state", validate)
            self.assertEqual(
                (other_index.read_bytes(), second.read_bytes(), source.read_bytes()), before
            )
            self.assertEqual(
                table(sequence(load(first).require("symbols"))[0]).require("ref"),
                "symbol@PARTS:new",
            )
            self.assertEqual(
                table(sequence(load(second).require("symbols"))[0]).require("ref"),
                "symbol@spares:old",
            )
            for consumer in (first, second):
                self.assertEqual(
                    load_collection(consumer, resolver.source_graph()).value.symbols[0].id,
                    "BlankSymbol",
                )

    def test_rename_refuses_when_a_consulted_competing_index_changes(self):
        with temporary_directory() as root:
            source = root / "symbol.toml"
            source.write_text(dumps(symbol_blank("BlankSymbol")), encoding="utf-8")
            parts, spares = root / "parts", root / "spares"
            register(parts, "symbol:old", source, root / "state")
            consumer = root / "collection.toml"
            self.collection(consumer, "symbol:old")
            resolver = Resolver((Provider("parts", parts), Provider("spares", spares)))
            index = parts / "plaineda-library.toml"
            before = (index.read_bytes(), consumer.read_bytes())
            plan, validate = prepare(
                index,
                "library-artifact",
                "symbol:old",
                "symbol:new",
                resolver,
                within=(consumer,),
            )
            register(spares, "symbol:old", source, root / "state")
            with self.assertRaises(PlainEDAError) as failure:
                plan.apply(root / "state", validate)
            self.assertEqual(failure.exception.diagnostic.code, "INPUT_CHANGED")
            self.assertEqual((index.read_bytes(), consumer.read_bytes()), before)

    def test_qualified_index_ids_are_refused_on_read_and_registration(self):
        with temporary_directory() as root:
            source = root / "symbol.toml"
            source.write_text(dumps(symbol_blank("BlankSymbol")), encoding="utf-8")
            library = root / "parts"
            register(library, "symbol:valid", source, root / "state")
            index = library / "plaineda-library.toml"
            before = index.read_bytes()
            invalid = table(
                freeze(
                    {
                        "schema": "plaineda/library-index/1",
                        "artifacts": [{"id": "symbol@parts:old", "path": "symbol.toml"}],
                    }
                )
            )
            invalid_index = root / "invalid-library.toml"
            invalid_index.write_text(dumps(invalid), encoding="utf-8")
            for operation in (
                lambda: Index.read(load(invalid_index)),
                lambda: register(library, "symbol@parts:old", source, root / "state"),
            ):
                with self.assertRaises(PlainEDAError) as failure:
                    operation()
                diagnostic = failure.exception.diagnostic
                self.assertEqual(diagnostic.code, "INVALID_LIBRARY")
                self.assertEqual(diagnostic.location, "symbol@parts:old")
                self.assertIn("symbol:old", diagnostic.message)
                self.assertEqual(index.read_bytes(), before)
            with self.assertRaises(PlainEDAError) as failure:
                register(library, "symbol:valid#units", source, root / "state")
            self.assertEqual(failure.exception.diagnostic.code, "INVALID_LIBRARY")
            self.assertEqual(index.read_bytes(), before)

    def test_library_names_keep_at_signs_colons_and_exact_case(self):
        with temporary_directory() as root:
            source = root / "symbol.toml"
            source.write_text(dumps(symbol_blank("BlankSymbol")), encoding="utf-8")
            library = root / "parts"
            register(library, "symbol:part@A:v1", source, root / "state")
            resolver = Resolver((Provider("parts", library),))
            self.assertEqual(resolver.artifact(Reference.parse("symbol@PARTS:part@A:v1")), source)
            consumer = root / "collection.toml"
            self.collection(consumer, "symbol@PARTS:part@A:v1")
            self.assertEqual(
                load_collection(consumer, resolver.source_graph()).value.symbols[0].id,
                "BlankSymbol",
            )
            self.collection(consumer, "symbol@PARTS:part@a:v1")
            with self.assertRaises(PlainEDAError) as failure:
                load_collection(consumer, resolver.source_graph())
            self.assertEqual(failure.exception.diagnostic.code, "REFERENCE_NOT_FOUND")

    def test_common_routes_and_max_session_retain_root_library_selection(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            self.assertEqual(self.create(workspace, "Selected", "part:v1")[0], 0)
            library = workspace.root / workspace.paths.library
            index = library / "plaineda-library.toml"
            resolver = Resolver((Provider("local", library),))
            reference = "footprint@local:part:v1"
            selected = load_footprint(reference, resolver)
            value = Sources.resolved(selected)
            replace(
                value,
                artworks=(Artwork("canvas", value.units, (), "PACKAGE GEOMETRY/ASSEMBLY_TOP"),),
            ).write(selected.root, root / "state", replace=True, inputs=selected.inputs)
            selected = load_footprint(reference, resolver)
            self.assertIn(index, dict(selected.inputs))
            common = load_artifact(Path(reference), resolver)
            self.assertIn(index, dict(common.snapshot.publication_inputs))
            self.assertTrue(any(edge.relationship == "library" for edge in common.snapshot.edges))
            stream = io.StringIO()
            with contextlib.redirect_stdout(stream):
                result = main(
                    ["edit", reference, "--max", "--workspace", str(workspace.root), "--json"]
                )
            self.assertEqual(result, 0, stream.getvalue())
            session = read_session(Path(json.loads(stream.getvalue())["session"]))
            self.assertIn(index, dict(session.inputs))
            session.verify()
            previous = session.source.read_bytes()
            index.write_bytes(index.read_bytes() + b"\n# concurrently edited binding\n")
            with self.assertRaises(PlainEDAError) as failure:
                session.verify()
            self.assertEqual(failure.exception.diagnostic.code, "SOURCE_CHANGED_DURING_EDIT")
            self.assertEqual(session.source.read_bytes(), previous)

    def test_new_unqualified_provider_ambiguity_invalidates_snapshot_but_not_qualified_choice(self):
        with temporary_directory() as root:
            source = root / "part.toml"
            source.write_text(dumps(symbol_blank()), encoding="utf-8")
            first, second = root / "first", root / "second"
            register(first, "symbol:part", source, root / "state")
            resolver = Resolver((Provider("first", first), Provider("second", second)))
            unqualified = load_artifact(Path("symbol:part"), resolver)
            qualified = load_artifact(Path("symbol@first:part"), resolver)
            self.assertIn(
                (second / "plaineda-library.toml", "absent"),
                unqualified.snapshot.publication_inputs,
            )
            self.assertNotIn(
                second / "plaineda-library.toml", dict(qualified.snapshot.publication_inputs)
            )
            register(second, "symbol:part", source, root / "state")
            with self.assertRaises(PlainEDAError) as failure:
                unqualified.snapshot.verify()
            self.assertEqual(failure.exception.diagnostic.code, "INPUT_CHANGED")
            qualified.snapshot.verify()
            with self.assertRaises(PlainEDAError) as failure:
                load_artifact(Path("symbol:part"), resolver)
            self.assertEqual(failure.exception.diagnostic.code, "REFERENCE_AMBIGUOUS")

    def test_board_conversion_preserves_unqualified_and_qualified_section_selectors(self):
        from plaineda.board.source import load as load_board

        for reference in ("board:coupon", "board@parts:coupon"):
            with self.subTest(reference=reference), temporary_directory() as root:
                first, second = root / "parts", root / "other"
                shared = root / "coupon.toml"
                shared.write_text(
                    dumps(
                        table(
                            freeze(
                                {
                                    "schema": "plaineda/board/1",
                                    "id": "board:coupon",
                                    "name": "Coupon",
                                    "units": "mm",
                                    "accuracy": 2,
                                    "design": {
                                        "schema": "plaineda/board-design/1",
                                        "description": "Parts",
                                        "origin": [Decimal("1.25"), 0],
                                    },
                                }
                            )
                        )
                    ),
                    encoding="utf-8",
                )
                register(first, "board:coupon", shared, root / "state")
                consumer = root / "consumer/board.toml"
                consumer.parent.mkdir()
                consumer.write_text(
                    dumps(
                        table(
                            freeze(
                                {
                                    "schema": "plaineda/board/1",
                                    "id": "board:consumer",
                                    "name": "Consumer",
                                    "units": "mm",
                                    "accuracy": 2,
                                    "design": {
                                        "ref": reference,
                                        "section": "design",
                                        "id": "board:coupon",
                                        "schema": "plaineda/board/1",
                                    },
                                }
                            )
                        )
                    ),
                    encoding="utf-8",
                )
                destination = root / "copy/deeper/board"
                stream = io.StringIO()
                with contextlib.redirect_stdout(stream):
                    code = main(
                        [
                            "convert",
                            str(consumer),
                            "--accuracy",
                            "3",
                            "--output",
                            str(destination),
                            "--library",
                            "parts=" + str(first),
                            "--library",
                            "other=" + str(second),
                            "--json",
                        ]
                    )
                self.assertEqual(code, 0, stream.getvalue())
                emitted = table(load(destination / "board.toml").require("design"))
                self.assertEqual(emitted.require("ref"), reference)
                self.assertEqual(emitted.require("section"), "design")
                self.assertEqual(emitted.require("id"), "board:coupon")
                self.assertEqual(emitted.require("schema"), "plaineda/board/1")
                resolver = Resolver((Provider("parts", first), Provider("other", second)))
                selected = load_board(destination / "board.toml", resolver.source_graph())
                self.assertEqual(selected.value.design.description, "Parts")
                other = root / "other-coupon.toml"
                other.write_bytes(shared.read_bytes().replace(b"Parts", b"Other"))
                register(second, "board:coupon", other, root / "state")
                resolver = Resolver((Provider("parts", first), Provider("other", second)))
                if reference == "board:coupon":
                    with self.assertRaises(PlainEDAError) as failure:
                        load_board(destination / "board.toml", resolver.source_graph())
                    self.assertEqual(failure.exception.diagnostic.code, "REFERENCE_AMBIGUOUS")
                else:
                    selected = load_board(destination / "board.toml", resolver.source_graph())
                    self.assertEqual(selected.value.design.description, "Parts")

    def test_capture_common_domain_and_template_routes_accept_declared_library_references(self):
        with temporary_directory() as root:
            library = root / "library"
            for domain, blank in (("symbol", symbol_blank), ("schematic", schematic_blank)):
                with self.subTest(domain=domain):
                    source = root / (domain + ".toml")
                    source.write_text(dumps(blank()), encoding="utf-8")
                    register(library, domain + ":base", source, root / "state")
                    reference = domain + "@parts:base"
                    options = ["--library", "parts=" + str(library), "--json"]
                    for arguments in (["validate", reference], [domain, "validate", reference]):
                        stream = io.StringIO()
                        with contextlib.redirect_stdout(stream):
                            result = main([*arguments, *options])
                        self.assertEqual(result, 0, stream.getvalue())
                        inputs = json.loads(stream.getvalue())["inputs"]
                        self.assertIn(
                            str(library / "plaineda-library.toml"),
                            [item["path"] for item in inputs],
                        )
                    destination = root / (domain + "-variant.toml")
                    stream = io.StringIO()
                    with contextlib.redirect_stdout(stream):
                        result = main(
                            [
                                domain,
                                "new",
                                "Variant",
                                "--template",
                                reference,
                                "--output",
                                str(destination),
                                *options,
                            ]
                        )
                    self.assertEqual(result, 0, stream.getvalue())
                    self.assertTrue(destination.is_file())
                    self.assertEqual(load_artifact(destination, Resolver(())).domain, domain)

    @staticmethod
    def create(workspace, name, identity, *options):
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream):
            result = main(
                [
                    "footprint",
                    "new",
                    name,
                    "--workspace",
                    str(workspace.root),
                    "--id",
                    identity,
                    "--json",
                    *options,
                ]
            )
        return result, json.loads(stream.getvalue())

    def test_name_conflict_leaves_no_partial_footprint(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            self.assertEqual(self.create(workspace, "First", "shared")[0], 0)
            library = workspace.root / workspace.paths.library
            index = library / "plaineda-library.toml"
            previous = index.read_bytes()
            result, error = self.create(workspace, "Second", "shared")
            self.assertEqual(result, 1, error)
            self.assertEqual(error["error"], "LIBRARY_NAME_CONFLICT")
            self.assertFalse((library / "footprint/second").exists())
            self.assertEqual(index.read_bytes(), previous)
            self.assertTrue((library / "footprint/first/footprint.toml").is_file())

    def test_failure_after_membership_publication_restores_source_and_index_together(self):
        for existing in (False, True):
            with self.subTest(existing=existing), temporary_directory() as root:
                workspace, _ = initialize_workspace(root / "workspace")
                library = workspace.root / workspace.paths.library
                index = library / "plaineda-library.toml"
                if existing:
                    self.assertEqual(self.create(workspace, "Previous", "previous")[0], 0)
                previous = index.read_bytes() if index.exists() else None
                commit = Publication.commit

                def fail_after_index(
                    publication, validate, *, commit=commit, index=index, **kwargs
                ):
                    commit(publication, validate, **kwargs)
                    if publication.destination == index:
                        raise OSError("simulated late index publication failure")

                with patch.object(Publication, "commit", fail_after_index):
                    result, error = self.create(workspace, "New", "new")
                self.assertEqual(result, 1, error)
                self.assertFalse((library / "footprint/new").exists())
                self.assertEqual(index.read_bytes() if index.exists() else None, previous)

    def test_concurrent_library_edit_is_preserved_and_new_source_is_rolled_back(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            self.assertEqual(self.create(workspace, "Previous", "previous")[0], 0)
            library = workspace.root / workspace.paths.library
            index = library / "plaineda-library.toml"
            concurrent = index.read_bytes() + b"\n# external library edit\n"
            commit = Publication.commit

            def edit_index_after_source(publication, validate, **kwargs):
                commit(publication, validate, **kwargs)
                if publication.destination.name == "new":
                    index.write_bytes(concurrent)

            with patch.object(Publication, "commit", edit_index_after_source):
                result, error = self.create(workspace, "New", "new")
            self.assertEqual(result, 1, error)
            self.assertEqual(error["error"], "INPUT_CHANGED")
            self.assertEqual(index.read_bytes(), concurrent)
            self.assertFalse((library / "footprint/new").exists())

    def test_registered_template_copies_owned_sources_independently(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            self.assertEqual(self.create(workspace, "Base", "base")[0], 0)
            result, output = self.create(
                workspace, "Variant", "variant", "--template", "footprint@local:base"
            )
            self.assertEqual(result, 0, output)
            library = workspace.root / workspace.paths.library
            resolver = Resolver((Provider("local", library),))
            path = resolver.artifact(Reference.parse("footprint@local:variant"))
            self.assertTrue(path.is_file())
            self.assertIsNone(load(path).require("domains").get("artwork"))
            self.assertIsNone(load(path.parent / "footprint.sources/design.toml").get("compose"))
            base = resolver.artifact(Reference.parse("footprint@local:base"))
            base.write_text("unreadable old template", encoding="utf-8")
            from plaineda.footprint.package import read

            self.assertEqual(read(path, resolver).name, "Variant")

    def test_registration_is_idempotent_and_does_not_rebind_user_sources(self):
        with temporary_directory() as root:
            library = root / "library"
            selected = root / "Source with spaces 日本語.toml"
            selected.write_text('schema="test/1"\nid="CON"\n', encoding="utf-8")
            register(library, "symbol:CON", selected, root / "state")
            index = library / "plaineda-library.toml"
            original = index.read_bytes()
            register(library, "symbol:CON", selected, root / "state")
            self.assertEqual(index.read_bytes(), original)
            resolver = Resolver((Provider("parts", library),))
            self.assertEqual(resolver.artifact(Reference.parse("symbol@parts:CON")), selected)
            other = root / "other.toml"
            other.write_text('schema="test/1"\nid="other"\n', encoding="utf-8")
            with self.assertRaises(PlainEDAError) as failure:
                register(library, "symbol:CON", other, root / "state")
            self.assertEqual(failure.exception.diagnostic.code, "LIBRARY_NAME_CONFLICT")
            self.assertEqual(index.read_bytes(), original)
            self.assertEqual(len(Index.read(load(index)).entries), 1)

    def test_default_footprint_creation_declares_alias_without_folder_discovery(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            stream = io.StringIO()
            with contextlib.redirect_stdout(stream):
                result = main(
                    [
                        "footprint",
                        "new",
                        "My package",
                        "--workspace",
                        str(workspace.root),
                        "--id",
                        "device:v1",
                        "--json",
                    ]
                )
            self.assertEqual(result, 0, stream.getvalue())
            created = json.loads(stream.getvalue())
            self.assertEqual(created["id"], "device:v1")
            stream = io.StringIO()
            with contextlib.redirect_stdout(stream):
                result = main(
                    [
                        "footprint",
                        "validate",
                        "footprint@local:device:v1",
                        "--workspace",
                        str(workspace.root),
                        "--json",
                    ]
                )
            self.assertEqual(result, 0, stream.getvalue())
            self.assertTrue(json.loads(stream.getvalue())["valid"])

    def test_canonical_index_sorting_and_digest(self):
        from plaineda.core.document import digest
        from plaineda.core.library import Entry

        a = Index((Entry("symbol:A", "A.toml"), Entry("symbol:B", "B.toml")))
        b = Index((Entry("symbol:B", "B.toml"), Entry("symbol:A", "A.toml")))
        self.assertEqual(dumps(a.document()), dumps(b.document()))
        self.assertEqual(digest(a.document()), digest(b.document()))
