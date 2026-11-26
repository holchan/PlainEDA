"""Resolution must preserve declared membership, identity, and immutable input closure."""

import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from plaineda.core.composition import Composition, Edit, EditKind, field_path, lookup, resolve
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, freeze, load, table
from plaineda.core.library import Entry, Index
from plaineda.core.resolution import Provider, Reference, Resolver
from plaineda.core.source_documents import resolve_document
from plaineda.core.source_graph import DeclaredSource, Ref, SourceGraph, source
from plaineda.core.values import EntityId
from plaineda.footprint.package import blank
from plaineda.footprint.step import Model, Step
from tests.support import directory_junction, temporary_directory


class SourceGraphTests(unittest.TestCase):
    def test_limited_read_rejects_oversized_input_before_hashing(self):
        with temporary_directory() as root:
            path = root / "oversized.bmp"
            path.write_bytes(b"x" * 1024)
            graph = SourceGraph()

            with (
                patch("plaineda.core.source_graph.content_digest") as content_digest,
                self.assertRaises(PlainEDAError) as caught,
            ):
                graph.read_bytes(path, limit=16)

            self.assertEqual(caught.exception.diagnostic.code, "SOURCE_LIMIT")
            content_digest.assert_not_called()

    def test_provider_junction_retarget_between_logical_selections_is_rejected(self):
        with temporary_directory() as root:
            libraries = (root / "library-a", root / "library-b")
            for library, payload in zip(libraries, (b"A", b"B"), strict=True):
                library.mkdir()
                (library / "part.toml").write_bytes(payload)
                (library / "plaineda-library.toml").write_text(
                    dumps(Index((Entry("symbol:part", "part.toml"),)).document()),
                    encoding="utf-8",
                )
            provider = root / "provider"
            try:
                directory_junction(provider, libraries[0])
            except OSError as exc:
                self.skipTest(f"Creating a directory junction is unavailable: {exc}")
            try:
                resolver = Resolver((Provider("parts", provider),))
                graph = resolver.source_graph()
                self.assertEqual(
                    resolver.select("symbol@parts:part", graph), libraries[0] / "part.toml"
                )
                provider.rmdir()
                directory_junction(provider, libraries[1])
                with self.assertRaises(PlainEDAError) as caught:
                    resolver.select("symbol@parts:part", graph)
                self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
            finally:
                if provider.is_junction():
                    provider.rmdir()

    def test_snapshot_detects_same_content_provider_junction_retarget(self):
        with temporary_directory() as root:
            libraries = (root / "library-a", root / "library-b")
            for library in libraries:
                library.mkdir()
                (library / "part.toml").write_bytes(b"identical artifact bytes")
                (library / "plaineda-library.toml").write_text(
                    dumps(Index((Entry("symbol:part", "part.toml"),)).document()),
                    encoding="utf-8",
                )
            provider = root / "provider"
            try:
                directory_junction(provider, libraries[0])
            except OSError as exc:
                self.skipTest(f"Creating a directory junction is unavailable: {exc}")
            try:
                resolver = Resolver((Provider("parts", provider),))
                graph = resolver.source_graph()
                resolver.select("symbol@parts:part", graph)
                snapshot = graph.snapshot()
                provider.rmdir()
                directory_junction(provider, libraries[1])
                with self.assertRaises(PlainEDAError) as caught:
                    snapshot.verify()
                self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
            finally:
                if provider.is_junction():
                    provider.rmdir()

    def test_provider_directory_replaced_by_same_content_junction_is_rejected(self):
        with temporary_directory() as root:
            provider = root / "provider"
            replacement = root / "library-b"
            provider.mkdir()
            replacement.mkdir()
            for library in (provider, replacement):
                (library / "part.toml").write_bytes(b"identical artifact bytes")
                (library / "plaineda-library.toml").write_text(
                    dumps(Index((Entry("symbol:part", "part.toml"),)).document()),
                    encoding="utf-8",
                )
            resolver = Resolver((Provider("parts", provider),))
            graph = resolver.source_graph()
            original = resolver.select("symbol@parts:part", graph)
            self.assertEqual(original, provider / "part.toml")

            retired = root / "provider-original"
            provider.rename(retired)
            try:
                directory_junction(provider, replacement)
            except OSError as exc:
                retired.rename(provider)
                self.skipTest(f"Creating a directory junction is unavailable: {exc}")
            try:
                with self.assertRaises(PlainEDAError) as caught:
                    resolver.select("symbol@parts:part", graph)
                self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
            finally:
                if provider.is_junction():
                    provider.rmdir()

    def test_empty_edit_markers_do_not_infer_owners_from_unrelated_empty_tables(self):
        with temporary_directory() as root:
            graph = SourceGraph()
            for name in ("first", "second"):
                path = root / (name + ".toml")
                path.write_text('noise = {}\n[child]\nfile = "child.toml"\n', encoding="utf8")
                graph.document(path)
            selected = root / "edit.toml"
            selected.write_text("[[compose]]\n[compose.set]\nanswer = 42\n", encoding="utf8")
            self.assertEqual(graph.resolve_table(selected).require("answer"), 42)
            with self.assertRaises(PlainEDAError) as caught:
                graph.owner(table(freeze({"file": "child.toml"})), selected)
            self.assertEqual(caught.exception.diagnostic.code, "REFERENCE_AMBIGUOUS")

    def test_replaced_reference_keeps_its_own_owner_and_drops_previous_expectations(self):
        with temporary_directory() as root:
            for folder, value in (("base", 1), ("overlay", 9)):
                directory = root / folder
                directory.mkdir()
                child = {"schema": "test/child/1", "id": folder, "value": value}
                (directory / "child.toml").write_text(dumps(table(freeze(child))), encoding="utf-8")
                relationship = {"ref": "child.toml"}
                if folder == "base":
                    relationship.update(id="base", schema="test/child/1")
                (directory / "root.toml").write_text(
                    dumps(table(freeze({"child": relationship}))), encoding="utf-8"
                )
            selected = root / "variant.toml"
            selected.write_text(
                dumps(
                    table(
                        freeze(
                            {
                                "compose": [
                                    {"source": "base/root.toml"},
                                    {"source": "overlay/root.toml"},
                                ]
                            }
                        )
                    )
                ),
                encoding="utf-8",
            )
            graph = SourceGraph()
            document = graph.resolve_table(selected)
            child = table(document.require("child"))
            self.assertEqual(child, table(freeze({"ref": "child.toml"})))
            owner = graph.owner(child, selected)
            self.assertEqual(owner, root / "overlay/root.toml")
            self.assertEqual(graph.resolve_table(source(child), owner=owner).require("value"), 9)

    def test_editing_locator_changes_its_owner_while_editing_expectations_keeps_the_owner(self):
        with temporary_directory() as root:
            base = root / "base/root.toml"
            base.parent.mkdir()
            base.write_text('child={ref="child.toml",schema="test/child/1"}\n', encoding="utf-8")
            (base.parent / "child.toml").write_text(
                'schema="test/child/1"\nvalue=1\n', encoding="utf-8"
            )
            variant = root / "variant/root.toml"
            variant.parent.mkdir()
            (variant.parent / "local.toml").write_text(
                'schema="test/child/1"\nvalue=9\n', encoding="utf-8"
            )
            for edit, expected in (
                ({"child.ref": "local.toml"}, variant),
                ({"child.schema": "test/child/2"}, base),
            ):
                variant.write_text(
                    dumps(
                        table(
                            freeze(
                                {
                                    "compose": [
                                        {"source": "../base/root.toml"},
                                        {"set": edit},
                                    ]
                                }
                            )
                        )
                    ),
                    encoding="utf-8",
                )
                graph = SourceGraph()
                child = table(graph.resolve_table(variant).require("child"))
                owner = graph.owner(child, variant)
                self.assertEqual(owner, expected)
                if expected == variant:
                    self.assertEqual(
                        graph.resolve_table(source(child), owner=owner).require("value"), 9
                    )

    def test_default_file_recovers_the_explicit_seed_asset_owner(self):
        with temporary_directory() as root:
            base = root / "base/models.toml"
            base.parent.mkdir()
            model = Model(EntityId("model:body"), "assets/body.step", "primary")
            base.write_text(dumps(Step((model,)).document()), encoding="utf-8")
            selected = root / "variant.toml"
            declaration = source(
                table(
                    freeze(
                        {
                            "blank": {"ref": "base/models.toml"},
                            "compose": [
                                {"set": {"models[model:body].offset_x": 3}},
                                {"default": ["models[model:body].file"]},
                            ],
                        }
                    )
                )
            )
            resolved = resolve_document(
                SourceGraph(), declaration, blank("step"), owner=selected, resource_field="models"
            )
            self.assertEqual(
                dict(resolved.resources)["model:body"], base.parent / "assets/body.step"
            )
            self.assertEqual(Step.read(resolved.document).models[0].offset[0], 3)

    def test_resource_locator_edits_follow_the_shared_selector_semantics(self):
        with temporary_directory() as root:
            base = root / "base/models.toml"
            base.parent.mkdir()
            base.write_text(
                'schema="test/models/1"\n'
                'models=[{id="body",purpose="primary",file="original.step"},'
                '{id="other",purpose="secondary",file="other.step"}]\n',
                encoding="utf-8",
            )
            for selector in ("body", "id=body", "purpose=primary"):
                with self.subTest(selector=selector):
                    selected = source(
                        table(
                            freeze(
                                {
                                    "compose": [
                                        {"source": "base/models.toml"},
                                        {"set": {f"models[{selector}].file": "replacement.step"}},
                                    ]
                                }
                            )
                        )
                    )
                    result = resolve_document(
                        SourceGraph(),
                        selected,
                        table(freeze({"schema": "test/models/1", "models": []})),
                        owner=root / "variant.toml",
                        resource_field="models",
                    )
                    self.assertEqual(
                        dict(result.resources),
                        {"body": root / "replacement.step", "other": base.parent / "other.step"},
                    )

    def test_natural_key_resource_replacement_keeps_the_new_declaration_owner(self):
        with temporary_directory() as root:
            base = root / "base/artwork.toml"
            base.parent.mkdir()
            base.write_text(
                'schema="test/artwork/1"\n'
                'documents=[{layer="TOP",file="original.toml"}]\n',
                encoding="utf-8",
            )
            selected = source(
                table(
                    freeze(
                        {
                            "compose": [
                                {"source": "base/artwork.toml"},
                                {
                                    "set": {
                                        "documents[layer=TOP]": {
                                            "layer": "TOP",
                                            "ref": "replacement.toml",
                                        }
                                    }
                                },
                            ]
                        }
                    )
                )
            )
            result = resolve_document(
                SourceGraph(),
                selected,
                table(freeze({"schema": "test/artwork/1", "documents": []})),
                owner=root / "variant.toml",
                resource_field="documents",
            )
            self.assertEqual(dict(result.resources), {"TOP": root / "replacement.toml"})

    def test_application_snapshots_the_asset_selected_by_an_explicit_key_edit(self):
        from plaineda import application
        from plaineda.footprint.operations import create

        with temporary_directory() as root:
            package = create(root / "package", "Asset selection", root / "state")
            original = package.root / "base/original.step"
            original.parent.mkdir()
            original.write_bytes(b"original asset")
            replacement = package.root / "replacement.step"
            replacement.write_bytes(b"replacement asset")
            (original.parent / "models.toml").write_text(
                dumps(
                    Step((Model(EntityId("model:body"), "original.step", "primary"),)).document()
                ),
                encoding="utf-8",
            )
            (package.root / "step.toml").write_text(
                dumps(
                    table(
                        freeze(
                            {
                                "compose": [
                                    {"source": "base/models.toml"},
                                    {
                                        "set": {
                                            "models[id=model:body].file": "replacement.step"
                                        }
                                    },
                                    {"set": {"models[mapping=primary].id": "model:renamed"}},
                                ]
                            }
                        )
                    )
                ),
                encoding="utf-8",
            )
            package.manifest_path.write_text(
                dumps(
                    package.manifest.with_field(
                        "domains",
                        table(package.manifest.require("domains")).with_field("step", "step.toml"),
                    )
                ),
                encoding="utf-8",
            )
            loaded = application.registry().load(
                package.manifest_path, application.Context(Resolver(()))
            )
            inputs = {item.path for item in loaded.snapshot.inputs}
            self.assertIn(replacement, inputs)
            self.assertNotIn(original, inputs)
            original.write_bytes(b"unselected asset changed")
            loaded.snapshot.verify()
            replacement.write_bytes(b"selected asset changed")
            with self.assertRaises(PlainEDAError) as caught:
                loaded.snapshot.verify()
            self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")

    def test_resource_key_edits_and_defaults_preserve_the_unchanged_locator_owner(self):
        cases = (
            ("models", {"id": "body", "mapping": "primary"}, "mapping=primary", "id", "renamed"),
            ("documents", {"layer": "TOP"}, "file=original.toml", "layer", "BOTTOM"),
        )
        with temporary_directory() as root:
            base = root / "base/source.toml"
            base.parent.mkdir()
            asset = base.parent / "original.toml"
            for field, row, selector, key, renamed in cases:
                base.write_text(
                    dumps(
                        table(
                            freeze(
                                {"schema": "test/resources/1", field: [dict(row, file=asset.name)]}
                            )
                        )
                    ),
                    encoding="utf-8",
                )
                (root / asset.name).write_bytes(b"shadow asset beside variant")
                for restore_default in (False, True):
                    with self.subTest(field=field, restore_default=restore_default):
                        asset.write_bytes(b"asset beside declaration")
                        path = f"{field}[{selector}].{key}"
                        operations = [{"set": {path: renamed}}]
                        if restore_default:
                            operations.append({"default": [path]})
                        declaration = source(
                            table(
                                freeze(
                                    {
                                        "blank": {"ref": "base/source.toml"},
                                        "compose": operations,
                                    }
                                )
                            )
                        )
                        graph = SourceGraph()
                        resolved = resolve_document(
                            graph,
                            declaration,
                            table(freeze({"schema": "test/resources/1", field: []})),
                            owner=root / "variant.toml",
                            resource_field=field,
                        )
                        expected_key = row[key] if restore_default else renamed
                        self.assertEqual(dict(resolved.resources), {expected_key: asset})
                        selected = dict(resolved.resources)[expected_key]
                        self.assertEqual(graph.read_bytes(selected), b"asset beside declaration")
                        snapshot = graph.snapshot()
                        (root / asset.name).write_bytes(b"changed shadow asset")
                        snapshot.verify()
                        asset.write_bytes(b"changed selected asset")
                        with self.assertRaises(PlainEDAError) as caught:
                            snapshot.verify()
                        self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")

    def test_resource_edits_cannot_change_the_key_used_by_the_selector(self):
        cases = (
            ("models", {"id": "body", "file": "body.step"}, "id=body", "id", "renamed"),
            ("documents", {"layer": "TOP", "file": "top.toml"}, "layer=TOP", "layer", "BOTTOM"),
        )
        with temporary_directory() as root:
            for field, row, selector, key, renamed in cases:
                with self.subTest(field=field):
                    declaration = source(
                        table(
                            freeze(
                                {
                                    "blank": {"schema": "test/resources/1", field: [row]},
                                    "compose": [{"set": {f"{field}[{selector}].{key}": renamed}}],
                                }
                            )
                        )
                    )
                    with self.assertRaises(PlainEDAError) as caught:
                        resolve_document(
                            SourceGraph(),
                            declaration,
                            table(freeze({"schema": "test/resources/1", field: []})),
                            owner=root / "variant.toml",
                            resource_field=field,
                        )
                    self.assertEqual(
                        caught.exception.diagnostic.code, "COMPOSITION_SELECTOR_KEY_CHANGE"
                    )

    def test_snapshot_rejects_reading_B_even_when_the_file_is_restored_to_A(self):
        with temporary_directory() as root:
            selected = root / "source.toml"
            original = 'schema="test/1"\nvalue=1\n'
            selected.write_text(original, encoding="utf-8")
            opened = Path.open
            calls = 0

            @contextmanager
            def concurrent_open(path, mode="r", *args, **kwargs):
                nonlocal calls
                injected = False
                if path == selected and mode == "rb":
                    calls += 1
                    if calls == 2:
                        selected.write_text('schema="test/1"\nvalue=9\n', encoding="utf-8")
                        injected = True
                try:
                    with opened(path, mode, *args, **kwargs) as stream:
                        yield stream
                finally:
                    if injected:
                        selected.write_text(original, encoding="utf-8")

            with (
                patch.object(Path, "open", concurrent_open),
                self.assertRaises(PlainEDAError) as caught,
            ):
                SourceGraph().resolve_table(selected)
            self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
            self.assertEqual(load(selected).require("value"), 1)

    def test_document_composition_honors_explicit_seed_and_reset_without_silent_discard(self):
        with temporary_directory() as root:
            blank = table(freeze({"schema": "test/domain/1", "value": 0}))
            relationship = source(
                table(
                    freeze(
                        {
                            "blank": {"schema": "test/domain/1", "value": 7},
                            "compose": [{"set": {"value": 9}}, {"source": ""}],
                        }
                    )
                )
            )
            result = resolve_document(
                SourceGraph(), relationship, blank, owner=root / "variant.toml"
            )
            self.assertEqual(result.document.require("value"), 7)
            invalid = source(
                table(
                    freeze(
                        {
                            "blank": {"schema": "test/other/1", "value": 7},
                            "compose": [],
                        }
                    )
                )
            )
            with self.assertRaises(PlainEDAError):
                resolve_document(SourceGraph(), invalid, blank, owner=root / "invalid.toml")

    def test_selected_ref_parses_natural_identity_with_dots_as_one_selector(self):
        with temporary_directory() as root:
            selected = root / "container.toml"
            selected.write_text(
                dumps(
                    table(
                        freeze(
                            {
                                "schema": "test/container/1",
                                "id": "container",
                                "units": [
                                    {"id": "ddr.a", "art": {"schema": "test/art/1", "value": 4}}
                                ],
                            }
                        )
                    )
                ),
                encoding="utf-8",
            )
            relationship = source(
                table(
                    freeze(
                        {
                            "ref": selected.as_posix(),
                            "id": "container",
                            "schema": "test/container/1",
                            "section": "units[ddr.a].art",
                        }
                    )
                )
            )
            self.assertEqual(SourceGraph().resolve_table(relationship).require("value"), 4)

    def test_natural_key_projection_keeps_each_declaring_source_owner(self):
        with temporary_directory() as root:
            sources = (
                ("top", "PACKAGE GEOMETRY/ASSEMBLY_TOP", "top-value"),
                ("bottom", "PACKAGE GEOMETRY/ASSEMBLY_BOTTOM", "bottom-value"),
            )
            owners: dict[str, Path] = {}
            for directory_name, layer, value in sources:
                directory = root / directory_name
                directory.mkdir()
                index = directory / "artwork.toml"
                owners[layer] = index
                (directory / "child.toml").write_text(f'value = "{value}"\n', encoding="utf-8")
                index.write_text(
                    f'[[documents]]\nlayer = "{layer}"\nsource = {{ file = "child.toml" }}\n',
                    encoding="utf-8",
                )

            selected = root / "variant.toml"
            selected.write_text(
                "[[compose]]\n"
                'source = "top/artwork.toml"\n'
                'include = ["documents[layer=PACKAGE GEOMETRY/ASSEMBLY_TOP].source"]\n'
                "\n[[compose]]\n"
                'source = "bottom/artwork.toml"\n'
                'include = ["documents[layer=PACKAGE GEOMETRY/ASSEMBLY_BOTTOM].source"]\n',
                encoding="utf-8",
            )

            graph = SourceGraph()
            document = graph.resolve_table(selected)
            rows = document.require("documents")
            self.assertIsInstance(rows, tuple)
            expected = {layer: value for _, layer, value in sources}
            for row in rows:
                item = table(row)
                identity = item.require("id")
                self.assertIsInstance(identity, str)
                layer = identity.removeprefix("layer=")
                owner = graph.field_owner(item, "source", selected)
                self.assertEqual(owner, owners[layer])
                child = graph.resolve_table(source(table(item.require("source"))), owner=owner)
                self.assertEqual(child.require("value"), expected[layer])

    def test_named_library_refs_share_context_index_digest_and_child_owner(self):
        with temporary_directory() as root:
            library = root / "library"
            library.mkdir()
            selected = library / "arbitrary-name.toml"
            selected.write_text(
                'schema="test/symbol/1"\nid="symbol:CON"\nvalue=4\n', encoding="utf-8"
            )
            index = library / "plaineda-library.toml"
            index.write_text(
                dumps(
                    table(
                        freeze(
                            {
                                "schema": "plaineda/library-index/1",
                                "artifacts": [{"id": "symbol:CON", "path": selected.name}],
                            }
                        )
                    )
                ),
                encoding="utf-8",
            )
            resolver = Resolver((Provider("parts", library),))
            graph = resolver.source_graph()
            result = graph.resolve(
                Ref("symbol@parts:CON", "symbol:CON", "test/symbol/1"), lambda value: value
            )
            self.assertEqual(result.document.require("value"), 4)
            self.assertEqual({item.path for item in result.snapshot.inputs}, {index, selected})
            self.assertTrue(any(edge.relationship == "library" for edge in result.snapshot.edges))
            self.assertEqual(
                Reference.parse("symbol:Parts with spaces 日本語").path.value,
                "Parts with spaces 日本語",
            )
            index.write_text(index.read_text() + "\n# registry changed\n", encoding="utf-8")
            with self.assertRaises(PlainEDAError):
                result.snapshot.verify()

    def test_staged_logical_destination_does_not_follow_external_child_junction(self):
        with temporary_directory() as root:
            staged = root / "transaction/candidate"
            destination = root / "published"
            outside = root / "outside"
            (staged / "children").mkdir(parents=True)
            destination.mkdir()
            outside.mkdir()
            (staged / "children/item.toml").write_text(
                'schema="test/1"\nvalue="staged"\n', encoding="utf-8"
            )
            (outside / "item.toml").write_text(
                'schema="test/1"\nvalue="outside"\n', encoding="utf-8"
            )
            link = destination / "children"
            try:
                directory_junction(link, outside)
            except OSError as exc:
                self.skipTest(f"Creating a directory junction is unavailable: {exc}")
            try:
                graph = SourceGraph(locations=((staged, destination),))

                resolved = graph.resolve_table(destination / "children/item.toml")

                self.assertEqual(resolved.require("value"), "staged")
            finally:
                if link.is_junction():
                    link.rmdir()

    def test_staged_tree_preserves_final_locator_owners_and_exact_candidate_inputs(self):
        with temporary_directory() as root:
            destination = root / "packages/variant"
            staged = root / "transactions/job/candidate"
            shared = root / "packages/shared.toml"
            shared.parent.mkdir(parents=True)
            shared.write_text('id="base"\nvalue=1\n', encoding="utf-8")
            staged.mkdir(parents=True)
            (staged / "local.toml").write_text('ref="../shared.toml"\n', encoding="utf-8")
            manifest = staged / "manifest.toml"
            manifest.write_text('ref="local.toml"\n', encoding="utf-8")
            graph = SourceGraph(locations=((staged, destination),))
            result = graph.resolve(manifest, lambda value: value)
            self.assertEqual(result.document.get("value"), 1)
            self.assertEqual(
                {item.path for item in result.snapshot.inputs},
                {manifest, staged / "local.toml", shared},
            )
            self.assertEqual(graph.locator(str(destination / "local.toml")), staged / "local.toml")
            self.assertEqual(graph.resolve_table(destination / "local.toml"), result.document)
            shared.write_text('id="base"\nvalue=2\n', encoding="utf-8")
            with self.assertRaises(PlainEDAError):
                result.snapshot.verify()

    def test_staged_location_mappings_cannot_overlap(self):
        with temporary_directory() as root, self.assertRaises(PlainEDAError):
            SourceGraph(locations=((root / "a", root / "x"), (root / "a/b", root / "y")))

    def test_bare_absolute_ref_and_independent_portability(self):
        with temporary_directory() as folder:
            path = Path(folder) / "arbitrary-name.toml"
            path.write_text('schema="test/1"\nid="ddr-a"\nvalue=1.25\n', encoding="utf-8")
            graph = SourceGraph((DeclaredSource("ddr-a", path),))
            result = graph.resolve(Ref("id:ddr-a", "ddr-a", "test/1"), lambda value: value)
            self.assertEqual(len(result.snapshot.inputs), 1)
            self.assertEqual(result.document.get("id"), "ddr-a")
            self.assertEqual(SourceGraph().resolve_table(path), result.document)
            with self.assertRaises(PlainEDAError) as caught:
                SourceGraph(portable=True).resolve_table(Ref(str(path)))
            self.assertEqual(caught.exception.diagnostic.code, "NONPORTABLE_REFERENCE")
            path.write_text('schema="test/1"\nid="ddr-a"\nvalue=9\n', encoding="utf-8")
            with self.assertRaises(PlainEDAError):
                result.snapshot.verify()

    def test_reference_does_not_merge_and_composition_is_explicit(self):
        with temporary_directory() as folder:
            root = Path(folder)
            (root / "base.toml").write_text('id="base"\nname="a"\n', encoding="utf-8")
            overlay = table(freeze({"compose": [{"source": "base.toml"}, {"set": {"name": "b"}}]}))
            result = SourceGraph().resolve_table(source(overlay), owner=root / "variant.toml")
            self.assertEqual(result.get("name"), "b")
            with self.assertRaises(PlainEDAError):
                source(table(freeze({"ref": "base.toml", "name": "b"})))

    def test_no_sibling_discovery_cycle_wrong_identity_and_natural_selectors(self):
        with temporary_directory() as folder:
            root = Path(folder)
            for name, target in [("a", "b"), ("b", "a")]:
                (root / f"{name}.toml").write_text(f'ref="{target}.toml"\n', encoding="utf-8")
            (root / "ignored.toml").write_text("not toml", encoding="utf-8")
            with self.assertRaises(PlainEDAError) as caught:
                SourceGraph().resolve_table(root / "a.toml")
            self.assertEqual(caught.exception.diagnostic.code, "DEPENDENCY_CYCLE")
            document = table(freeze({"pins": [{"id": "A17", "number": "17"}]}))
            self.assertEqual(lookup(document, field_path("pins[A17].number")), "17")
            path = root / "pin.toml"
            path.write_text(dumps(document), encoding="utf-8")
            with self.assertRaises(PlainEDAError):
                SourceGraph().resolve_table(Ref(str(path), identity="wrong"))

    def test_composition_edits_one_row_selected_by_native_key(self):
        original = table(
            freeze(
                {
                    "pins": [
                        {"kind": "NUMBERED", "number": "1", "padstack": "A"},
                        {"kind": "NUMBERED", "number": "2", "padstack": "A"},
                    ]
                }
            )
        )
        resolved = resolve(
            Composition((Edit(EditKind.SET, ("pins[number=1]", "padstack"), "B"),)),
            Table(),
            lambda _: Table(),
            initial=original,
        )
        self.assertEqual(lookup(resolved.document, ("pins[number=1]", "padstack")), "B")
        self.assertEqual(lookup(resolved.document, ("pins[number=2]", "padstack")), "A")

    def test_composition_rejects_ambiguous_or_changed_native_key_selectors(self):
        original = table(
            freeze(
                {
                    "pins": [
                        {"kind": "NUMBERED", "number": "1", "padstack": "A"},
                        {"kind": "NUMBERED", "number": "1", "padstack": "A"},
                    ]
                }
            )
        )
        ambiguous = Composition((Edit(EditKind.SET, ("pins[number=1]", "padstack"), "B"),))
        with self.assertRaisesRegex(PlainEDAError, "exactly one"):
            resolve(ambiguous, Table(), lambda _: Table(), initial=original)
        changed_key = Composition((Edit(EditKind.SET, ("pins[number=1]", "number"), "3"),))
        with self.assertRaisesRegex(PlainEDAError, "cannot change the native key"):
            resolve(
                changed_key,
                Table(),
                lambda _: Table(),
                initial=table(freeze({"pins": [{"number": "1", "padstack": "A"}]})),
            )

    def test_portable_source_graph_rejects_windows_and_unc_locators(self):
        graph = SourceGraph(portable=True)
        for bad in (
            "C:/assets/foo.toml",
            r"C:\Users\me\secret.toml",
            r"\\server\share\foo.toml",
            r"\\?\C:\absolute\foo.toml",
            "D:drive-relative.toml",
            "/etc/passwd",
        ):
            with self.subTest(locator=bad):
                with self.assertRaises(PlainEDAError) as caught:
                    graph.locator(bad)
                self.assertEqual(caught.exception.diagnostic.code, "NONPORTABLE_REFERENCE")


if __name__ == "__main__":
    unittest.main()
