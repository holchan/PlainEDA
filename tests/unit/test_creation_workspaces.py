"""Three authoring domains share predictable, atomic workspace creation behavior."""

import io
import json
import os
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch

from plaineda.application import Context, CreateRequest, registry
from plaineda.cli import main
from plaineda.core import source_clone, source_publication
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, load, table
from plaineda.core.library import Entry, Index, registration
from plaineda.core.resolution import EMPTY_RESOLVER, Resolver
from plaineda.core.source_clone import Clone
from plaineda.core.source_graph import SourceGraph
from plaineda.core.source_publication import publish
from plaineda.core.workspace import initialize_workspace
from plaineda.symbol.authoring import blank
from plaineda.symbol.engine import load as load_symbol
from plaineda.symbol.model import Unit, unit_data
from tests.support import directory_junction, temporary_directory

EXAMPLES = Path(__file__).resolve().parents[2] / "docs/examples"


def invoke(arguments):
    with redirect_stdout(io.StringIO()) as output:
        result = main([*arguments, "--json"])
    return result, json.loads(output.getvalue())


class CreationWorkspaceTests(unittest.TestCase):
    def test_implicit_local_provider_resolves_footprint_identity_without_manifest_mount(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            context = Context(Resolver.workspace(workspace), workspace)
            created = registry().create("footprint", CreateRequest("r0402"), context)

            self.assertNotIn("[[mounts]]", (workspace.root / "plaineda.toml").read_text())
            selected = context.resolver.select("footprint@local:r0402", SourceGraph())
            self.assertEqual(selected, created.path / "footprint.toml")
            self.assertEqual(load(selected).require("id"), "footprint:r0402")

    def test_cli_rejects_provider_retarget_after_initial_index_probe(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            library = workspace.root / "library"
            first, second = library / "first", library / "second"
            first.mkdir()
            second.mkdir()
            for folder, name in ((first, "FIRST"), (second, "SECOND")):
                (folder / "part.toml").write_text(
                    dumps(blank("symbol:part", name)), encoding="utf-8"
                )
                (folder / "plaineda-library.toml").write_text(
                    dumps(Index((Entry("symbol:part", "part.toml"),)).document()),
                    encoding="utf-8",
                )
            provider = library / "parts"
            try:
                directory_junction(provider, first)
            except OSError as exc:
                self.skipTest(f"Creating a provider junction is unavailable: {exc}")
            manifest = workspace.root / "plaineda.toml"
            manifest.write_text(
                manifest.read_text(encoding="utf-8")
                + '\n[[mounts]]\nname = "parts"\npath = "library/parts"\nread_only = true\n',
                encoding="utf-8",
            )
            index_alias = provider / "plaineda-library.toml"
            first_index = first / "plaineda-library.toml"
            original_is_file = Path.is_file
            switched: list[Path] = []

            def retarget_after_index_probe(path: Path) -> bool:
                result = original_is_file(path)
                if path in {index_alias, first_index} and not switched:
                    provider.rmdir()
                    directory_junction(provider, second)
                    switched.append(path)
                return result

            try:
                with patch.object(Path, "is_file", retarget_after_index_probe):
                    status, result = invoke(
                        [
                            "inspect",
                            "symbol@parts:part",
                            "--workspace",
                            str(workspace.root),
                        ]
                    )
                self.assertEqual(len(switched), 1)
                self.assertIn(switched[0], {index_alias, first_index})
                self.assertEqual(status, 1)
                self.assertEqual(result["error"], "INPUT_CHANGED")
            finally:
                if provider.is_junction():
                    provider.rmdir()

    def test_workspace_defaults_and_explicit_membership_match_the_three_domain_roles(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            for domain in ("footprint", "symbol", "schematic"):
                status, result = invoke(
                    [domain, "new", "Example", "--workspace", str(workspace.root)]
                )
                self.assertEqual(status, 0, result)
                directory = (
                    workspace.root
                    / ("design" if domain == "schematic" else "library")
                    / domain
                    / "example"
                )
                manifest = directory / (domain + ".toml")
                self.assertTrue(manifest.is_file())
                self.assertEqual(
                    Path(result["path"]),
                    (directory if domain == "footprint" else manifest).resolve(),
                )
                self.assertEqual(invoke(["validate", str(manifest)])[0], 0)
            index = Index.read(load(workspace.root / "library/plaineda-library.toml"))
            self.assertEqual(
                {entry.identity for entry in index.entries}, {"footprint:example", "symbol:example"}
            )

    def test_explicit_output_overrides_workspace_defaults_without_implicit_registration(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            index = workspace.root / "library/plaineda-library.toml"
            initial = index.read_bytes() if index.exists() else None
            for domain in ("footprint", "symbol", "schematic"):
                target = root / domain / ("source" if domain == "footprint" else "source.toml")
                status, result = invoke(
                    [
                        domain,
                        "new",
                        "Explicit",
                        "--output",
                        str(target),
                        "--workspace",
                        str(workspace.root),
                    ]
                )
                self.assertEqual(status, 0, result)
                self.assertEqual(Path(result["path"]), target.resolve())
                self.assertEqual(index.read_bytes() if index.exists() else None, initial)

    def test_missing_workspace_and_output_has_one_consistent_error(self):
        for domain in ("footprint", "symbol", "schematic"):
            with self.subTest(domain=domain), self.assertRaises(PlainEDAError) as error:
                registry().create(domain, CreateRequest("Example"), Context(EMPTY_RESOLVER))
            self.assertEqual(error.exception.diagnostic.code, "DESTINATION_REQUIRED")

    def test_invalid_names_do_not_modify_sources_or_index(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            index = workspace.root / "library/plaineda-library.toml"
            initial = index.read_bytes() if index.exists() else None
            for domain in ("footprint", "symbol", "schematic"):
                for name in ("", "   ", "invalid\nname", "invalid\x7fname"):
                    with self.subTest(domain=domain, name=name):
                        status, result = invoke(
                            [domain, "new", name, "--workspace", str(workspace.root)]
                        )
                        self.assertEqual(status, 1)
                        self.assertEqual(result["error"], "INVALID_NAME")
                        self.assertEqual(index.read_bytes() if index.exists() else None, initial)

    def test_destination_conflicts_preserve_authored_source_and_membership(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            for domain in ("footprint", "symbol", "schematic"):
                arguments = [domain, "new", "Conflict", "--workspace", str(workspace.root)]
                self.assertEqual(invoke(arguments)[0], 0)
                index = workspace.root / "library/plaineda-library.toml"
                before = index.read_bytes()
                status, error = invoke(arguments)
                self.assertEqual(status, 1)
                self.assertEqual(error["error"], "DESTINATION_EXISTS")
                self.assertEqual(index.read_bytes(), before)

    def test_workspace_template_creation_retains_the_owned_source_closure(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            for domain, template in (
                ("footprint", EXAMPLES / "footprint/contacts-basics/footprint.toml"),
                ("symbol", EXAMPLES / "symbol/dual-amplifier/symbol.toml"),
                ("schematic", EXAMPLES / "schematic/two-channels/schematic.toml"),
            ):
                with self.subTest(domain=domain):
                    status, result = invoke(
                        [
                            domain,
                            "new",
                            "Copy",
                            "--template",
                            str(template),
                            "--workspace",
                            str(workspace.root),
                        ]
                    )
                    self.assertEqual(status, 0, result)
                    path = Path(result["path"])
                    manifest = path / "footprint.toml" if domain == "footprint" else path
                    copied = registry().load(manifest, Context(Resolver.workspace(workspace)))
                    owned = copied.snapshot.owned_sources(manifest)
                    original = registry().load(template, Context(EMPTY_RESOLVER))
                    self.assertEqual(len(owned), len(original.snapshot.owned_sources(template)))
                    self.assertTrue(all(path.is_relative_to(manifest.parent) for path in owned))
                    self.assertEqual(copied.document.get("name"), "Copy")

    def test_public_symbol_creation_keeps_raced_owned_source_out_of_protected_directory(self):
        with temporary_directory() as root:
            template = root / "template/symbol.toml"
            unit_source = template.parent / "units/A.toml"
            unit_source.parent.mkdir(parents=True)
            unit_source.write_text(dumps(unit_data(Unit("A"))), encoding="utf-8")
            template.write_text(
                dumps(
                    blank("symbol:template", "Template").with_field(
                        "units", (table(freeze({"file": "units/A.toml"})),)
                    )
                ),
                encoding="utf-8",
            )
            destination = root / "copy/symbol.toml"
            protected = root / "protected"
            protected.mkdir()
            sentinel = protected / "A.toml"
            sentinel.write_bytes(b"PROTECTED_SENTINEL")

            ready = Event()
            changed = Event()
            mutation_blocked: list[OSError] = []
            mutation_errors: list[BaseException] = []
            raced_directories: list[Path] = []
            original_write = source_publication._StagingTree.write_member

            def pause_before_member_write(
                tree: source_publication._StagingTree, relative: str, payload: bytes
            ) -> None:
                if relative == "units/A.toml":
                    raced_directories.append(tree.root / "units")
                    ready.set()
                    if not changed.wait(15):
                        raise TimeoutError("The source-publication racer did not finish.")
                original_write(tree, relative, payload)

            def replace_owned_parent() -> None:
                try:
                    if not ready.wait(15):
                        raise TimeoutError("The writer did not reach the owned member write.")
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
                except BaseException as exc:
                    mutation_errors.append(exc)
                finally:
                    changed.set()

            racer = Thread(target=replace_owned_parent)
            try:
                racer.start()
                with patch.object(
                    source_publication._StagingTree,
                    "write_member",
                    pause_before_member_write,
                ):
                    status, result = invoke(
                        [
                            "symbol",
                            "new",
                            "Copy",
                            "--template",
                            str(template),
                            "--output",
                            str(destination),
                        ]
                    )
                racer.join(15)

                self.assertFalse(racer.is_alive())
                self.assertEqual(mutation_errors, [])
                self.assertEqual(sentinel.read_bytes(), b"PROTECTED_SENTINEL")
                self.assertEqual({path.name for path in protected.iterdir()}, {"A.toml"})
                if os.name == "nt":
                    self.assertEqual(len(mutation_blocked), 1)
                    self.assertEqual(mutation_blocked[0].winerror, 32)
                    self.assertEqual(status, 0, result)
                    self.assertTrue(destination.is_file())
                    copied_unit = destination.parent / "symbol.sources" / "units/A.toml"
                    self.assertTrue(copied_unit.is_file())
                else:
                    self.assertEqual(mutation_blocked, [])
                    self.assertEqual(status, 1)
                    self.assertEqual(result["error"], "SYMLINK_NOT_ALLOWED")
            finally:
                changed.set()
                if racer.is_alive():
                    racer.join(15)
                for member_parent in raced_directories:
                    if member_parent.is_junction():
                        member_parent.rmdir()
                    elif member_parent.is_symlink():
                        member_parent.unlink()

    def test_public_symbol_creation_refuses_traversal_from_owned_clone_members(self):
        with temporary_directory() as root:
            template = root / "template/symbol.toml"
            template.parent.mkdir()
            template.write_text(
                dumps(blank("symbol:template", "Template")), encoding="utf-8"
            )
            destination = root / "copy/symbol.toml"
            protected = root / "outside/A.toml"
            protected.parent.mkdir()
            protected.write_bytes(b"PROTECTED_SENTINEL")
            state = destination.parent / ".plaineda"
            malicious = Clone(
                destination.name,
                (
                    (destination.name, b"candidate root"),
                    (
                        "symbol.sources/../../../../../../outside/A.toml",
                        b"must not escape",
                    ),
                ),
                SourceGraph().snapshot(),
            )

            with patch.object(source_clone, "clone", return_value=malicious):
                status, result = invoke(
                    [
                        "symbol",
                        "new",
                        "Copy",
                        "--template",
                        str(template),
                        "--output",
                        str(destination),
                    ]
                )

            self.assertEqual(status, 1)
            self.assertEqual(result["error"], "INVALID_PATH")
            self.assertEqual(protected.read_bytes(), b"PROTECTED_SENTINEL")
            self.assertFalse(destination.exists())
            self.assertFalse(state.exists())

    def test_intentional_shared_ref_in_a_template_stays_shared(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            unit = root / "shared-unit.toml"
            unit.write_text(
                'schema="plaineda/symbol-unit/1"\nid="main"\n[[views]]\nname="normal"\n',
                encoding="utf-8",
            )
            template = root / "template.toml"
            document = blank("original", "Original").with_field(
                "units", (table(freeze({"ref": "shared-unit.toml", "id": "main"})),)
            )
            template.write_text(dumps(document), encoding="utf-8")
            before = unit.read_bytes()
            status, result = invoke(
                [
                    "symbol",
                    "new",
                    "Shared",
                    "--template",
                    str(template),
                    "--workspace",
                    str(workspace.root),
                ]
            )
            self.assertEqual(status, 0, result)
            path = Path(result["path"])
            copied = registry().load(path, Context(Resolver.workspace(workspace)))
            self.assertEqual(copied.snapshot.owned_sources(path), {path})
            self.assertTrue(
                any(
                    edge.relationship == "ref" and Path(edge.target) == unit
                    for edge in copied.snapshot.edges
                )
            )
            self.assertEqual(unit.read_bytes(), before)

    def test_read_only_library_mount_blocks_writes_but_not_design_creation(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            workspace = replace(
                workspace,
                mounts=tuple(replace(mount, read_only=True) for mount in workspace.mounts),
            )
            context = Context(Resolver.workspace(workspace), workspace)
            for domain in ("footprint", "symbol"):
                with self.subTest(domain=domain), self.assertRaises(PlainEDAError) as error:
                    registry().create(domain, CreateRequest("Read only"), context)
                self.assertEqual(error.exception.diagnostic.code, "READ_ONLY_LIBRARY")
            result = registry().create("schematic", CreateRequest("Design"), context)
            self.assertTrue(result.path.is_file())

    def test_source_and_symbol_index_roll_back_together_on_final_validation_failure(self):
        with temporary_directory() as root:
            library = root / "library"
            library.mkdir()
            index = library / "plaineda-library.toml"
            index.write_text(dumps(Index().document()), encoding="utf-8")
            before = index.read_bytes()
            destination = library / "symbol.toml"
            update = registration(library, "symbol:test", destination)
            candidate = Clone(
                destination.name,
                ((destination.name, dumps(blank("symbol:test", "Test")).encode("utf-8")),),
                SourceGraph().snapshot(),
            )

            def loader(path, graph):
                result = load_symbol(path, graph)
                if path == destination:
                    raise PlainEDAError("TEST_FAILURE", "Injected final validation failure.")
                return result

            with self.assertRaises(PlainEDAError):
                publish(
                    candidate,
                    destination,
                    root / "state",
                    EMPTY_RESOLVER,
                    loader,
                    registration=update,
                )
            self.assertFalse(destination.exists())
            self.assertEqual(index.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
