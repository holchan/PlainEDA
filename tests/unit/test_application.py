"""Public operations share typed services and reject unsupported source capabilities."""

import argparse
import ast
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from plaineda.application import (
    BuildControls,
    BuildRequest,
    Context,
    Descriptor,
    ExtractRequest,
    Loaded,
    Registry,
    Result,
    SourceType,
    registry,
)
from plaineda.board import application as board_application
from plaineda.board import model as board_model
from plaineda.board import source as board_source
from plaineda.board.capabilities import Feature, Gate, Profile, Status
from plaineda.board.ports import BoardBuildPlan, BoardObservation
from plaineda.cli import command_interface, main
from plaineda.commands.artifacts import result_output
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, freeze, sequence, table
from plaineda.core.document import load as load_document
from plaineda.core.project import Project
from plaineda.core.resolution import EMPTY_RESOLVER, Resolver
from plaineda.core.values import Units, resolve_extraction_units
from plaineda.core.workspace import Mount, initialize_workspace
from plaineda.footprint import application as footprint_application
from plaineda.footprint.operations import create
from plaineda.native.allegro.build import BuildResult
from plaineda.schematic.authoring import blank_page
from plaineda.symbol.authoring import blank_unit
from tests.support import temporary_directory

ROOT = Path(__file__).resolve().parents[2]


def fake_load(path, context, graph):
    document = graph.resolve_table(path)
    return Loaded("test", document, document, graph.snapshot())


def invoke(arguments, *, checkout=None):
    with redirect_stdout(io.StringIO()) as output:
        status = main([*arguments, "--json"], checkout=checkout)
    return status, json.loads(output.getvalue())


class ApplicationTests(unittest.TestCase):
    def test_successful_footprint_extract_displays_its_report_path(self):
        report_path = "C:/workspace/.plaineda/extraction-reports/run.toml"
        result = Result(
            Path("C:/workspace/design/footprint"),
            table(freeze({"report_path": report_path})),
        )

        with redirect_stdout(io.StringIO()) as human_output:
            self.assertEqual(result_output(result, "extract", False), 0)
        self.assertIn(f"Operation report: {report_path}", human_output.getvalue())

        with redirect_stdout(io.StringIO()) as machine_output:
            self.assertEqual(result_output(result, "extract", True), 0)
        self.assertEqual(json.loads(machine_output.getvalue())["report_path"], report_path)

    def test_inspect_reports_meaningful_domain_counts_and_ownership(self):
        for relative, labels in (
            (
                "footprint/contacts-basics/footprint.toml",
                ("Pins: 3", "Padstacks: 2", "Design: PACKAGE"),
            ),
            (
                "symbol/dual-amplifier/symbol.toml",
                ("Units: 2", "Views: 4", "Pins: 12", "Physical mappings: 2"),
            ),
            (
                "schematic/two-channels/schematic.toml",
                ("Pages: 2", "Instances: 3", "Scenes: 2", "Ports / globals: 1"),
            ),
        ):
            with self.subTest(relative=relative), redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(["inspect", str(ROOT / "docs/examples" / relative)]), 0)
                text = output.getvalue()
                for label in (*labels, "Owned sources:", "Shared references:"):
                    self.assertIn(label, text)
                self.assertNotIn(str(ROOT), text)

    def test_human_subresource_inspection_names_the_required_container(self):
        with temporary_directory() as root:
            for name, blank, container in (
                ("unit", blank_unit(), "Symbol"),
                ("page", blank_page(), "Schematic"),
            ):
                source = root / (name + ".toml")
                source.write_text(dumps(blank), encoding="utf-8")
                with self.subTest(name=name), redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(main(["inspect", str(source)]), 0)
                    self.assertIn(name.title() + ":", output.getvalue())
                    self.assertIn("Requires the containing " + container, output.getvalue())

    def test_typed_worker_controls_validate_without_parser_assistance(self):
        for jobs in (0, -1, 9, True):
            with self.subTest(jobs=jobs), self.assertRaises(PlainEDAError):
                BuildControls(jobs=jobs)

    def test_registration_rejects_duplicate_ids_overlapping_schemas_and_native_suffixes(self):
        first = Descriptor("test", "test", (SourceType("test/1"),), fake_load)
        for other in (
            first,
            replace(first, id="other"),
            replace(first, id="other", sources=(SourceType("test/1", "nested"),)),
        ):
            with self.subTest(other=other.id), self.assertRaises(PlainEDAError):
                Registry((first, other))

        def extract(request, context):
            return Result(request.output, Table())

        native = replace(first, extract=extract, native_inputs=(".fake",))
        with self.assertRaises(PlainEDAError):
            Registry((native, replace(native, id="other", sources=(SourceType("other/1"),))))

    def test_fake_source_extension_registers_without_generic_dispatch_changes(self):
        with temporary_directory() as root:
            path = root / "test.toml"
            path.write_text('schema="test/1"\nname="Test"\n', encoding="utf-8")
            calls = []

            def build(request, context, loaded):
                calls.append((request, loaded.source_type))
                return Result(request.output, table(freeze({"verified": True})))

            selected = Registry(
                (Descriptor("test", "test", (SourceType("test/1"),), fake_load, build=build),)
            )
            with patch("plaineda.application.registry", return_value=selected):
                status, result = invoke(["build", str(path), "--output", str(root / "out.fake")])
                valid, _ = invoke(["validate", str(path)])
            self.assertEqual((status, valid), (0, 0))
            self.assertTrue(result["verified"])
            self.assertIsInstance(calls[0][0], BuildRequest)
            self.assertEqual(calls[0][1], "test")

    def test_common_and_compatibility_build_and_extract_use_identical_typed_services(self):
        with temporary_directory() as root:
            source = root / "test.toml"
            source.write_text('schema="test/1"\n', encoding="utf-8")
            for domain in ("footprint", "symbol", "schematic"):
                requests = []

                def build(request, context, loaded, calls=requests):
                    calls.append(request)
                    return Result(
                        request.output,
                        table(freeze({"path": str(request.output), "verified": True})),
                    )

                def extract(request, context, calls=requests):
                    calls.append(request)
                    return Result(
                        request.output,
                        table(freeze({"path": str(request.output), "verified": True})),
                    )

                selected = Registry(
                    (
                        Descriptor(
                            "test",
                            domain,
                            (SourceType("test/1"),),
                            fake_load,
                            build=build,
                            extract=extract,
                            native_inputs=(".fake",),
                        ),
                    )
                )
                for action, path in (("build", source), ("extract", root / "input.fake")):
                    with (
                        self.subTest(domain=domain, action=action),
                        patch("plaineda.application.registry", return_value=selected),
                    ):
                        arguments = [action, str(path), "--output", str(root / "result")]
                        generic = invoke(arguments)
                        alias = invoke([domain, *arguments])
                        self.assertEqual(generic, alias)
                        self.assertEqual(requests[-2], requests[-1])
                        self.assertIsInstance(
                            requests[-1], BuildRequest if action == "build" else ExtractRequest
                        )

    def test_extract_without_output_routes_each_domain_to_workspace_storage(self):
        with temporary_directory() as root:
            checkout = root / "checkout"
            checkout.mkdir()
            working = root / "working"
            working.mkdir()
            expected = (
                ("footprint", ".dra", "footprint", "library", ["footprint", "extract"]),
                ("board", ".brd", "board", "design", ["board", "extract"]),
                ("symbol", ".olb", "symbol", "library", ["symbol", "extract"]),
                ("schematic", ".dsn", "schematic", "design", ["schematic", "extract"]),
            )
            with patch("plaineda.cli.Path.cwd", return_value=working):
                for domain, suffix, package, storage, command in expected:
                    with self.subTest(domain=domain):
                        native = root / f"{domain} input{suffix}"
                        native.write_bytes(b"isolated native input")
                        requests = []

                        def extract(request, context, calls=requests):
                            calls.append((request, context))
                            return Result(
                                request.destination,
                                table(freeze({"path": str(request.destination), "verified": True})),
                            )

                        selected = Registry(
                            (
                                Descriptor(
                                    f"{domain}-test",
                                    domain,
                                    (SourceType("test/1"),),
                                    fake_load,
                                    extract=extract,
                                    native_inputs=(suffix,),
                                ),
                            )
                        )
                        with patch("plaineda.application.registry", return_value=selected):
                            status, result = invoke([*command, str(native)], checkout=checkout)

                        destination = (
                            checkout / "workspace" / storage / package / f"{domain}-input"
                        ).resolve()
                        self.assertEqual(status, 0)
                        self.assertEqual(Path(result["path"]), destination)
                        self.assertEqual(requests[0][0].destination, destination)
                        self.assertEqual(requests[0][1].workspace.root, checkout / "workspace")
            self.assertTrue((checkout / "workspace" / "plaineda.toml").is_file())
            self.assertFalse((working / "plaineda.toml").exists())

    def test_extract_refuses_nonempty_portable_workspace_without_manifest(self):
        with temporary_directory() as root:
            checkout = root / "checkout"
            workspace = checkout / "workspace"
            working = root / "working"
            native = root / "r0402.dra"
            checkout.mkdir()
            workspace.mkdir(parents=True)
            working.mkdir()
            native.write_bytes(b"isolated native input")
            marker = workspace / "keep.txt"
            marker.write_bytes(b"preserve workspace content")
            nested = workspace / "existing"
            nested.mkdir()
            nested_file = nested / "user-data.bin"
            nested_file.write_bytes(b"do not overwrite or remove")
            before = {
                path.relative_to(workspace): (
                    "directory" if path.is_dir() else "file",
                    path.read_bytes() if path.is_file() else None,
                )
                for path in workspace.rglob("*")
            }
            extract_calls = []

            def extract(request, context):
                extract_calls.append((request, context))
                return Result(request.destination, table(freeze({"ok": True})))

            selected = Registry(
                (
                    Descriptor(
                        "footprint-test",
                        "footprint",
                        (SourceType("test/1"),),
                        fake_load,
                        extract=extract,
                        native_inputs=(".dra",),
                    ),
                )
            )
            with (
                patch("plaineda.cli.Path.cwd", return_value=working),
                patch("plaineda.application.registry", return_value=selected),
            ):
                status, result = invoke(["extract", str(native)], checkout=checkout)

            self.assertEqual(status, 1)
            self.assertFalse(result["ok"])
            self.assertEqual(result["error"], "WORKSPACE_CONFIGURATION_INVALID")
            self.assertIn("Initialization requires an empty directory", result["message"])
            self.assertEqual(extract_calls, [])
            self.assertEqual(native.read_bytes(), b"isolated native input")
            after = {
                path.relative_to(workspace): (
                    "directory" if path.is_dir() else "file",
                    path.read_bytes() if path.is_file() else None,
                )
                for path in workspace.rglob("*")
            }
            self.assertEqual(after, before)
            self.assertFalse((workspace / "plaineda.toml").exists())
            self.assertFalse((workspace / ".gitignore").exists())
            self.assertFalse((workspace / "library").exists())
            self.assertEqual([path.name for path in working.iterdir()], [])

    def test_read_commands_do_not_initialize_a_portable_workspace(self):
        with temporary_directory() as root:
            checkout = root / "checkout"
            working = root / "working"
            checkout.mkdir()
            working.mkdir()
            footprint = ROOT / "docs/examples/footprint/contacts-basics"
            cases = (
                ("status", ["status", "--json"], 1, "No workspace is selected."),
                ("doctor", ["doctor", "--json"], 0, None),
                ("help", ["--help"], 0, "usage: plaineda"),
                ("validate", ["validate", str(footprint), "--json"], 0, None),
                ("inspect", ["inspect", str(footprint), "--json"], 0, None),
            )

            with patch("plaineda.cli.Path.cwd", return_value=working):
                for name, arguments, expected_status, expected_text in cases:
                    with self.subTest(command=name):
                        with (
                            redirect_stdout(io.StringIO()) as output,
                            redirect_stderr(io.StringIO()) as error,
                        ):
                            try:
                                status = main(arguments, checkout=checkout)
                            except SystemExit as exc:
                                status = exc.code
                        self.assertEqual(status, expected_status)
                        rendered = output.getvalue() + error.getvalue()
                        if expected_text is not None:
                            self.assertIn(expected_text, rendered)
                        self.assertNotIn("Traceback", rendered)
                        self.assertEqual(list(working.iterdir()), [])
                        self.assertEqual(list(checkout.iterdir()), [])

                with (
                    patch("plaineda.cli.manual_path", return_value=root / "manual") as manual_path,
                    patch("plaineda.cli.serve_manual") as serve_manual,
                    redirect_stdout(io.StringIO()) as output,
                    redirect_stderr(io.StringIO()) as error,
                ):
                    self.assertEqual(main(["docs", "--no-open"], checkout=checkout), 0)

            manual_path.assert_called_once_with(checkout, None)
            serve_manual.assert_called_once()
            self.assertNotIn("Traceback", output.getvalue() + error.getvalue())
            self.assertEqual(list(working.iterdir()), [])
            self.assertEqual(list(checkout.iterdir()), [])

    def test_home_reports_registered_root_commands_inside_and_outside_a_workspace(self):
        with temporary_directory() as root:
            working = root / "empty"
            working.mkdir()
            workspace, _ = initialize_workspace(root / "selected-workspace")

            interface = command_interface()
            root_subparsers = next(
                action
                for action in interface.root._actions
                if isinstance(action, argparse._SubParsersAction)
            )
            registered = list(root_subparsers.choices)
            self.assertEqual(len(registered), len(set(registered)))
            self.assertIn("result", registered)
            self.assertIn("refactor", registered)
            self.assertEqual(registered.count("build"), 1)

            footprint_subparsers = next(
                action
                for action in root_subparsers.choices["footprint"]._actions
                if isinstance(action, argparse._SubParsersAction)
            )
            artwork_subparsers = next(
                action
                for action in root_subparsers.choices["artwork"]._actions
                if isinstance(action, argparse._SubParsersAction)
            )
            self.assertIn("build", footprint_subparsers.choices)
            self.assertIn("decode", artwork_subparsers.choices)
            self.assertNotIn("decode", registered)
            self.assertEqual(
                interface.root.parse_args(
                    ["footprint", "build", "source.toml"]
                ).compatibility_alias,
                "build",
            )
            self.assertEqual(
                interface.root.parse_args(["footprint", "build", "source.toml"]).command,
                "footprint",
            )
            self.assertTrue(
                interface.root.parse_args(
                    ["artwork", "decode", "geometry.json"]
                ).internal_transport
            )

            with patch("plaineda.cli.Path.cwd", return_value=working):
                with redirect_stdout(io.StringIO()) as empty_output:
                    self.assertEqual(main(["--json"]), 0)
                empty_document = json.loads(empty_output.getvalue())
                self.assertIn("version", empty_document)
                self.assertFalse(empty_document["workspace_found"])
                self.assertNotIn("workspace", empty_document)
                self.assertEqual(empty_document["commands"], registered)

                with redirect_stdout(io.StringIO()) as selected_output:
                    self.assertEqual(
                        main(["--workspace", str(workspace.root), "--json"]), 0
                    )
                selected_document = json.loads(selected_output.getvalue())
                self.assertTrue(selected_document["workspace_found"])
                self.assertEqual(selected_document["workspace"]["path"], str(workspace.root))
                self.assertEqual(selected_document["commands"], registered)
                self.assertEqual(
                    selected_document["commands"], empty_document["commands"]
                )

                result_command = selected_document["commands"][
                    selected_document["commands"].index("result")
                ]
                report = ROOT / "tests/fixtures/analysis/pspice-ac-print/sweep.out"
                with redirect_stdout(io.StringIO()) as result_output:
                    self.assertEqual(
                        main(
                            [
                                result_command,
                                str(report),
                                "VP(OUT)",
                                "--at",
                                "1 kHz",
                                "--json",
                            ]
                        ),
                        0,
                    )
                sample = json.loads(result_output.getvalue())
                self.assertEqual(sample["value"], "-7.234E+01")
                self.assertEqual(sample["unit"], "deg")

    def test_extract_uses_current_and_explicit_workspace_precedence(self):
        with temporary_directory() as root:
            checkout = root / "checkout"
            current_workspace = root / "current-workspace"
            explicit_workspace = root / "explicit-workspace"
            working = root / "working"
            native = root / "r0402.dra"
            native.write_bytes(b"isolated native input")
            checkout.mkdir()
            working.mkdir()
            for selected in (checkout / "workspace", current_workspace, explicit_workspace):
                initialize_workspace(selected)
            current = current_workspace / "plaineda.toml"
            # Run from a child of the manifest to exercise nearest-workspace discovery.
            cwd = current_workspace / "nested"
            cwd.mkdir()
            requests = []

            def extract(request, context):
                requests.append((request, context))
                return Result(
                    request.destination,
                    table(freeze({"path": str(request.destination)})),
                )

            selected = Registry(
                (
                    Descriptor(
                        "footprint-test",
                        "footprint",
                        (SourceType("test/1"),),
                        fake_load,
                        extract=extract,
                        native_inputs=(".dra",),
                    ),
                )
            )
            with (
                patch("plaineda.cli.Path.cwd", return_value=cwd),
                patch("plaineda.application.registry", return_value=selected),
            ):
                current_result = invoke(["extract", str(native)], checkout=checkout)
                explicit_result = invoke(
                    ["extract", str(native), "--workspace", str(explicit_workspace)],
                    checkout=checkout,
                )

            self.assertEqual(current_result[0], 0)
            self.assertEqual(explicit_result[0], 0)
            self.assertEqual(
                Path(current_result[1]["path"]),
                current_workspace / "library" / "footprint" / "r0402",
            )
            self.assertEqual(
                Path(explicit_result[1]["path"]),
                explicit_workspace / "library" / "footprint" / "r0402",
            )
            self.assertEqual(requests[0][1].workspace.root, current_workspace)
            self.assertEqual(requests[1][1].workspace.root, explicit_workspace)
            self.assertNotEqual(current, checkout / "workspace" / "plaineda.toml")

    def test_invalid_explicit_workspace_does_not_fall_back_or_change_existing_files(self):
        with temporary_directory() as root:
            checkout = root / "checkout"
            checkout.mkdir()
            working = root / "working"
            working.mkdir()
            invalid = root / "explicit-workspace"
            invalid.mkdir()
            marker = invalid / "keep.txt"
            marker.write_text("preserve this file", encoding="utf-8")
            native = root / "r0402.dra"
            native.write_bytes(b"isolated native input")

            with patch("plaineda.cli.Path.cwd", return_value=working):
                status, result = invoke(
                    ["extract", str(native), "--workspace", str(invalid)], checkout=checkout
                )

            self.assertEqual(status, 1)
            self.assertFalse(result["ok"])
            self.assertEqual(marker.read_text(encoding="utf-8"), "preserve this file")
            self.assertFalse((checkout / "workspace").exists())
            self.assertFalse((working / "plaineda.toml").exists())

    def test_explicit_extract_output_stays_standalone_and_implicit_needs_a_workspace(self):
        with temporary_directory() as root:
            checkout = root / "checkout"
            checkout.mkdir()
            working = root / "working"
            working.mkdir()
            native = root / "r0402.dra"
            native.write_bytes(b"isolated native input")
            output = root / "explicit-output"
            requests = []

            def extract(request, context):
                requests.append((request, context))
                return Result(
                    request.destination,
                    table(freeze({"path": str(request.destination)})),
                )

            selected = Registry(
                (
                    Descriptor(
                        "footprint-test",
                        "footprint",
                        (SourceType("test/1"),),
                        fake_load,
                        extract=extract,
                        native_inputs=(".dra",),
                    ),
                )
            )
            with (
                patch("plaineda.cli.Path.cwd", return_value=working),
                patch("plaineda.application.registry", return_value=selected),
            ):
                explicit = invoke(
                    ["extract", str(native), "--output", str(output)], checkout=checkout
                )
                implicit = invoke(["extract", str(native)])

            self.assertEqual(explicit[0], 0)
            self.assertEqual(Path(explicit[1]["path"]), output)
            self.assertIsNone(requests[0][1].workspace)
            self.assertFalse((checkout / "workspace").exists())
            self.assertEqual(implicit[0], 1)
            self.assertEqual(implicit[1]["error"], "WORKSPACE_REQUIRED")
            self.assertFalse((working / "plaineda.toml").exists())
            self.assertFalse((working / ".plaineda").exists())

    def test_extract_parser_forms_accept_an_omitted_output(self):
        parser = command_interface().root
        for arguments in (
            ["extract", "input.dra"],
            ["footprint", "extract", "input.dra"],
            ["board", "extract", "input.brd"],
            ["symbol", "extract", "input.olb"],
            ["schematic", "extract", "input.dsn"],
        ):
            with self.subTest(arguments=arguments):
                self.assertIsNone(parser.parse_args(arguments).output)

    def test_replace_is_build_only_across_public_extraction_parsers(self):
        parser = command_interface().root
        for arguments in (
            ["extract", "input.dra", "--replace"],
            ["footprint", "extract", "input.dra", "--replace"],
            ["board", "extract", "input.brd", "--replace"],
            ["symbol", "extract", "input.olb", "--replace"],
            ["schematic", "extract", "input.dsn", "--replace"],
        ):
            with (
                self.subTest(arguments=arguments),
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit),
            ):
                parser.parse_args(arguments)

        for arguments in (
            ["build", "footprint.toml", "--replace"],
            ["footprint", "build", "footprint.toml", "--replace"],
            ["board", "build", "board.toml", "--replace"],
            ["symbol", "build", "symbol.toml", "--replace"],
            ["schematic", "build", "schematic.toml", "--replace"],
        ):
            with self.subTest(arguments=arguments):
                self.assertTrue(parser.parse_args(arguments).replace)

    def test_keep_is_available_on_all_extract_routes_and_build_replace_stays_separate(self):
        parser = command_interface().root
        for arguments in (
            ["extract", "input.dra", "--keep"],
            ["footprint", "extract", "input.dra", "--keep"],
            ["board", "extract", "input.brd", "--keep"],
            ["symbol", "extract", "input.olb", "--keep"],
            ["schematic", "extract", "input.dsn", "--keep"],
        ):
            with self.subTest(arguments=arguments):
                self.assertTrue(parser.parse_args(arguments).keep)

        for arguments in (
            ["build", "footprint.toml", "--replace"],
            ["footprint", "build", "footprint.toml", "--replace"],
            ["board", "build", "board.toml", "--replace"],
            ["symbol", "build", "symbol.toml", "--replace"],
            ["schematic", "build", "schematic.toml", "--replace"],
        ):
            with self.subTest(arguments=arguments):
                self.assertTrue(parser.parse_args(arguments).replace)

    def test_footprint_extraction_request_cannot_bypass_identity_replacement(self):
        with temporary_directory() as root:
            request = ExtractRequest(
                native=root / "input.dra",
                output=root / "destination",
                replace=True,
            )
            with (
                patch("plaineda.native.allegro.runtime.Runtime.discover") as discover,
                self.assertRaises(PlainEDAError) as caught,
            ):
                footprint_application.extract(request, Context(EMPTY_RESOLVER))

            self.assertEqual(caught.exception.diagnostic.code, "EXTRACTION_REPLACE_UNSUPPORTED")
            discover.assert_not_called()

    def test_read_only_library_mount_guards_build_and_extract_destinations_before_dispatch(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            readonly = workspace.root / "library/vendor"
            readonly.mkdir()
            workspace = replace(
                workspace,
                mounts=(*workspace.mounts, Mount("vendor", "library/vendor", True)),
            )
            source = readonly / "source.toml"
            source.write_text('schema = "test/1"\nid = "source"\n', encoding="utf-8")
            writes = []

            def build(request, context, loaded):
                writes.append(("build", request.output))
                return Result(request.output, table(freeze({"written": True})))

            def extract(request, context):
                writes.append(("extract", request.output))
                return Result(request.output, table(freeze({"written": True})))

            selected = Registry(
                (
                    Descriptor(
                        "test",
                        "test",
                        (SourceType("test/1"),),
                        fake_load,
                        build=build,
                        extract=extract,
                        native_inputs=(".dra",),
                        native_outputs=(".dra",),
                    ),
                )
            )
            context = Context(Resolver.workspace(workspace), workspace)

            for operation, run in (
                (
                    "build mount root",
                    lambda: selected.build(BuildRequest(source, readonly), context),
                ),
                (
                    "build",
                    lambda: selected.build(BuildRequest(source, readonly / "output.dra"), context),
                ),
                (
                    "extract",
                    lambda: selected.extract(
                        ExtractRequest(root / "input.dra", readonly / "extracted"), context
                    ),
                ),
            ):
                with self.subTest(operation=operation), self.assertRaises(PlainEDAError) as failure:
                    run()
                self.assertEqual(failure.exception.diagnostic.code, "READ_ONLY_LIBRARY")
            self.assertEqual(writes, [])
            self.assertFalse((readonly / "output.dra").exists())
            self.assertFalse((readonly / "extracted").exists())

            selected.build(BuildRequest(source, root / "writable-output.dra"), context)
            self.assertEqual(writes, [("build", root / "writable-output.dra")])

    def test_read_only_mount_ancestor_blocks_replacing_directory_build_before_dispatch(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            readonly = workspace.root / "library/vendor"
            readonly.mkdir()
            workspace = replace(
                workspace,
                mounts=(*workspace.mounts, Mount("vendor", "library/vendor", True)),
            )
            source = readonly / "source.toml"
            original = b'schema = "test/1"\nid = "source"\n'
            source.write_bytes(original)
            writes = []

            def build(request, context, loaded):
                writes.append(("build", request.output))
                return Result(request.output, table(freeze({"written": True})))

            selected = Registry(
                (
                    Descriptor(
                        "test",
                        "test",
                        (SourceType("test/1"),),
                        fake_load,
                        build=build,
                        native_outputs=(".dra",),
                        directory_output=True,
                    ),
                )
            )
            context = Context(Resolver.workspace(workspace), workspace)
            destination = workspace.root / "library"
            before_members = tuple(
                sorted(path.relative_to(destination).as_posix() for path in destination.rglob("*"))
            )

            with self.assertRaises(PlainEDAError) as failure:
                selected.build(BuildRequest(source, destination, replace=True), context)

            self.assertEqual(failure.exception.diagnostic.code, "READ_ONLY_LIBRARY")
            self.assertEqual(writes, [])
            self.assertEqual(source.read_bytes(), original)
            self.assertEqual(
                tuple(
                    sorted(
                        path.relative_to(destination).as_posix() for path in destination.rglob("*")
                    )
                ),
                before_members,
            )

    def test_domain_validation_aliases_produce_the_same_machine_result(self):
        for domain, relative in (
            ("footprint", "footprint/blank/footprint.toml"),
            ("symbol", "symbol/dual-amplifier/symbol.toml"),
            ("schematic", "schematic/two-channels/schematic.toml"),
        ):
            path = ROOT / "docs/examples" / relative
            with self.subTest(domain=domain):
                self.assertEqual(
                    invoke(["validate", str(path)]), invoke([domain, "validate", str(path)])
                )

    def test_build_controls_survive_both_footprint_cli_spellings(self):
        with temporary_directory() as root:
            value = create(root / "source", "Build", root / "state")
            output = root / "native.dra"
            returned = BuildResult(output, root / "diagnostics", "digest")
            for prefix in ([], ["footprint"]):
                with (
                    self.subTest(prefix=prefix),
                    patch("plaineda.native.allegro.runtime.Runtime.discover") as runtime,
                    patch("plaineda.native.allegro.build.build", return_value=returned) as native,
                ):
                    code, result = invoke(
                        [
                            *prefix,
                            "build",
                            str(value.root),
                            "--output",
                            str(output),
                            "--product",
                            "licensed",
                            "--native-name",
                            "Choice",
                            "--jobs",
                            "3",
                            "--curve-tolerance",
                            "0.0125",
                        ]
                    )
                    self.assertEqual(code, 0)
                    self.assertEqual(native.call_args.kwargs["jobs"], 3)
                    self.assertEqual(native.call_args.kwargs["curve_tolerance"], Decimal("0.0125"))
                    self.assertEqual(native.call_args.kwargs["native_name"], "Choice")
                    runtime.assert_called_once_with(None, "licensed", 120)
                    self.assertTrue(result["verified"])

    def test_extraction_units_survive_common_and_footprint_cli_spellings(self):
        with temporary_directory() as root:
            requests = []

            def extract(request, context):
                requests.append(request)
                return Result(request.output, table(freeze({"verified": True})))

            selected = Registry(
                (
                    Descriptor(
                        "footprint-test",
                        "footprint",
                        (SourceType("test/1"),),
                        fake_load,
                        extract=extract,
                        native_inputs=(".fake",),
                    ),
                )
            )
            arguments = [
                "extract",
                "input.fake",
                "--output",
                str(root / "converted"),
                "--unit",
                "in",
                "--accuracy",
                "3",
            ]
            with patch("plaineda.application.registry", return_value=selected):
                common = invoke(arguments)
                compatibility = invoke(["footprint", *arguments])
            self.assertEqual(common[0], 0)
            self.assertEqual(compatibility[0], 0)
            self.assertEqual(requests[0], requests[1])
            self.assertIsInstance(requests[0], ExtractRequest)
            self.assertEqual((requests[0].unit, requests[0].accuracy), ("in", 3))

    def test_extraction_modes_are_domain_gated_and_default_to_normal(self):
        with temporary_directory() as root:
            requests = []

            def extract(request, context):
                requests.append(request)
                return Result(request.output, table(freeze({"verified": True})))

            selected = Registry(
                (
                    Descriptor(
                        "footprint-test",
                        "footprint",
                        (SourceType("test/1"),),
                        fake_load,
                        extract=extract,
                        native_inputs=(".fake",),
                    ),
                )
            )
            cases = (
                ([], "normal", None, False),
                (["--mode", "debug"], "debug", None, False),
                (["--artifacts", "full"], "normal", "full", False),
                (["--mode", "debug", "--artifacts", "minimal"], "debug", "minimal", False),
                (["--mode", "debug", "--artifacts", "full", "--keep"], "debug", "full", True),
            )
            for mode_args, expected, expected_tier, expected_keep in cases:
                arguments = ["extract", "input.fake", "--output", str(root / "out"), *mode_args]
                with (
                    self.subTest(mode=expected),
                    patch("plaineda.application.registry", return_value=selected),
                ):
                    common = invoke(arguments)
                    compatibility = invoke(["footprint", *arguments])
                self.assertEqual((common[0], compatibility[0]), (0, 0))
                self.assertEqual(requests[-2], requests[-1])
                self.assertEqual(requests[-1].mode, expected)
                self.assertEqual(requests[-1].artifact_tier, expected_tier)
                self.assertEqual(requests[-1].keep, expected_keep)

            with self.assertRaises(PlainEDAError) as invalid:
                ExtractRequest(Path("input.dra"), Path("out"), mode="other")
            self.assertEqual(invalid.exception.diagnostic.code, "EXTRACTION_MODE_INVALID")
            with self.assertRaises(PlainEDAError) as invalid_tier:
                ExtractRequest(Path("input.dra"), Path("out"), artifact_tier="unknown")
            self.assertEqual(
                invalid_tier.exception.diagnostic.code, "EXTRACTION_ARTIFACT_TIER_INVALID"
            )

            board = Registry(
                (
                    Descriptor(
                        "board-test",
                        "board",
                        (SourceType("test/1"),),
                        fake_load,
                        extract=extract,
                        native_inputs=(".brd",),
                        debug_extraction=True,
                    ),
                )
            )
            with patch("plaineda.application.registry", return_value=board):
                status, _ = invoke(
                    ["extract", "input.brd", "--output", str(root / "board"), "--mode", "debug"]
                )
            self.assertEqual(status, 0)
            self.assertEqual(requests[-1].mode, "debug")

            with self.assertRaises(PlainEDAError) as unsupported:
                Registry(
                    (
                        Descriptor(
                            "board-unenabled-test",
                            "board",
                            (SourceType("test/1"),),
                            fake_load,
                            extract=extract,
                            native_inputs=(".brd",),
                        ),
                    )
                ).extract(
                    ExtractRequest(Path("input.brd"), Path("out"), mode="debug"),
                    Context(EMPTY_RESOLVER),
                )
            self.assertEqual(unsupported.exception.diagnostic.code, "EXTRACTION_MODE_UNSUPPORTED")
            with self.assertRaises(PlainEDAError) as unsupported_domain:
                Registry(
                    (
                        Descriptor(
                            "symbol-test",
                            "symbol",
                            (SourceType("test/1"),),
                            fake_load,
                            extract=extract,
                            native_inputs=(".olb",),
                        ),
                    )
                ).extract(
                    ExtractRequest(Path("input.olb"), Path("out"), mode="debug"),
                    Context(EMPTY_RESOLVER),
                )
            self.assertEqual(
                unsupported_domain.exception.diagnostic.code, "EXTRACTION_MODE_UNSUPPORTED"
            )
            with self.assertRaises(PlainEDAError) as unsupported_tier:
                board.extract(
                    ExtractRequest(Path("input.brd"), Path("out"), artifact_tier="full"),
                    Context(EMPTY_RESOLVER),
                )
            self.assertEqual(
                unsupported_tier.exception.diagnostic.code,
                "EXTRACTION_ARTIFACT_TIER_UNSUPPORTED",
            )

    def test_capture_debug_is_public_only_for_the_characterized_typed_descriptors(self):
        from plaineda.schematic.application import descriptors as schematic_descriptors
        from plaineda.symbol.application import descriptors as symbol_descriptors

        symbols = {item.id: item for item in symbol_descriptors()}
        schematics = {item.id: item for item in schematic_descriptors()}
        self.assertTrue(symbols["symbol-collection"].debug_extraction)
        self.assertFalse(symbols["symbol"].debug_extraction)
        self.assertTrue(schematics["schematic"].debug_extraction)
        self.assertFalse(schematics["page"].debug_extraction)

        parser = command_interface().root
        for arguments in (
            ["symbol", "extract", "input.olb", "--mode", "normal"],
            ["schematic", "extract", "input.dsn", "--mode", "normal"],
        ):
            with self.subTest(arguments=arguments):
                self.assertEqual(parser.parse_args(arguments).mode, "normal")
        for arguments in (
            ["symbol", "extract", "input.olb", "--mode", "debug"],
            ["schematic", "extract", "input.dsn", "--mode", "debug"],
        ):
            with self.subTest(arguments=arguments):
                self.assertEqual(parser.parse_args(arguments).mode, "debug")

    def test_board_extraction_unit_overrides_are_forwarded(self):
        with temporary_directory() as root:
            calls = []

            def extract(request, context):
                calls.append(request)
                return Result(request.output, Table())

            selected = Registry(
                (
                    Descriptor(
                        "board-test",
                        "board",
                        (SourceType("test/1"),),
                        fake_load,
                        extract=extract,
                        native_inputs=(".fake",),
                    ),
                )
            )
            cases = (
                (("--unit", "mm"), "mm", None),
                (("--accuracy", "4"), None, 4),
            )
            with patch("plaineda.application.registry", return_value=selected):
                for index, (flags, expected_unit, expected_accuracy) in enumerate(cases):
                    with self.subTest(flags=flags):
                        status, error = invoke(
                            [
                                "extract",
                                "input.fake",
                                "--output",
                                str(root / f"out-{index}"),
                                *flags,
                            ]
                        )
                        self.assertEqual(status, 0)
                        self.assertEqual(
                            (calls[-1].unit, calls[-1].accuracy),
                            (expected_unit, expected_accuracy),
                        )
            self.assertEqual(len(calls), len(cases))

    def test_explicit_project_context_composes_with_workspace_for_extraction(self):
        with temporary_directory() as root:
            from plaineda.core.workspace import initialize_workspace

            workspace = initialize_workspace(root / "workspace", "Xeon workspace")[0]
            project_path = root / "project.toml"
            project_path.write_text(
                'schema = "plaineda/project/1"\nname = "Xeon Board"\nunits = "mm"\naccuracy = 4\n',
                encoding="utf-8",
            )
            calls = []

            def extract(request, context):
                calls.append((request, context))
                return Result(request.output, Table())

            selected = Registry(
                (
                    Descriptor(
                        "board-test",
                        "board",
                        (SourceType("test/1"),),
                        fake_load,
                        extract=extract,
                        native_inputs=(".brd",),
                    ),
                )
            )
            with patch("plaineda.application.registry", return_value=selected):
                status, _ = invoke(
                    [
                        "extract",
                        "source.brd",
                        "--output",
                        str(root / "output"),
                        "--workspace",
                        str(workspace.root),
                        "--project",
                        str(project_path),
                    ]
                )
                override_status, _ = invoke(
                    [
                        "extract",
                        "source.brd",
                        "--output",
                        str(root / "override-output"),
                        "--workspace",
                        str(workspace.root),
                        "--project",
                        str(project_path),
                        "--unit",
                        "um",
                    ]
                )

        self.assertEqual(status, 0)
        self.assertEqual(override_status, 0)
        request, context = calls[0]
        self.assertEqual(
            (context.workspace.root, context.project.name), (workspace.root, "Xeon Board")
        )
        self.assertEqual((context.project.units, context.project.accuracy), ("mm", 4))
        self.assertIsNone(request.unit)
        self.assertIsNone(request.accuracy)
        overridden_request, overridden_context = calls[1]
        self.assertEqual(overridden_request.unit, "um")
        self.assertIsNone(overridden_request.accuracy)
        self.assertEqual(overridden_context.project.units, "mm")
        self.assertEqual(
            resolve_extraction_units(
                Units("mil", 3),
                project_unit=overridden_context.project.units,
                project_accuracy=overridden_context.project.accuracy,
                unit=overridden_request.unit,
                accuracy=overridden_request.accuracy,
            ),
            Units("um", 4),
        )

    def test_invalid_explicit_project_fails_before_extraction_dispatch(self):
        with temporary_directory() as root:
            calls = []

            def extract(request, context):
                calls.append(request)
                return Result(request.output, Table())

            selected = Registry(
                (
                    Descriptor(
                        "board-test",
                        "board",
                        (SourceType("test/1"),),
                        fake_load,
                        extract=extract,
                        native_inputs=(".brd",),
                    ),
                )
            )
            with patch("plaineda.application.registry", return_value=selected):
                status, output = invoke(
                    [
                        "extract",
                        "source.brd",
                        "--output",
                        str(root / "output"),
                        "--project",
                        str(root / "missing.toml"),
                    ]
                )

        self.assertEqual(status, 1)
        self.assertEqual(output["error"], "PROJECT_FILE_REQUIRED")
        self.assertEqual(calls, [])

    def test_project_is_rejected_for_commands_that_do_not_use_project_preferences(self):
        with temporary_directory() as root:
            project = root / "project.toml"
            project.write_text('schema = "plaineda/project/1"\nname = "Xeon"\n', encoding="utf-8")
            source = ROOT / "docs/examples/footprint/blank/footprint.toml"
            status, output = invoke(["validate", str(source), "--project", str(project)])

        self.assertEqual(status, 1)
        self.assertEqual(output["error"], "PROJECT_CONTEXT_UNSUPPORTED")

    def test_project_is_rejected_for_symbol_and_schematic_extraction(self):
        with temporary_directory() as root:
            project = root / "project.toml"
            project.write_text('schema = "plaineda/project/1"\nname = "Xeon"\n', encoding="utf-8")
            for domain, native in (("symbol", "input.olb"), ("schematic", "input.dsn")):
                with (
                    self.subTest(domain=domain),
                    patch("plaineda.cli.capture_commands.run", return_value=0) as capture_run,
                ):
                    with redirect_stdout(io.StringIO()) as output:
                        status = main(
                            [
                                domain,
                                "extract",
                                native,
                                "--output",
                                str(root / f"{domain}-out"),
                                "--project",
                                str(project),
                                "--json",
                            ]
                        )
                    self.assertEqual(status, 1)
                    self.assertEqual(
                        json.loads(output.getvalue())["error"], "PROJECT_CONTEXT_UNSUPPORTED"
                    )
                    capture_run.assert_not_called()

    def test_capture_extraction_ignores_automatic_project_discovery(self):
        with temporary_directory() as root:
            workspace = initialize_workspace(root / "workspace", "Capture workspace")[0]
            project_directory = workspace.root / workspace.paths.project
            project_directory.mkdir(parents=True, exist_ok=True)
            for name in ("one.toml", "two.toml"):
                (project_directory / name).write_text(
                    'schema = "plaineda/project/1"\nname = "Project"\n', encoding="utf-8"
                )

            for domain, native in (("symbol", "input.olb"), ("schematic", "input.dsn")):
                with (
                    self.subTest(domain=domain),
                    patch("plaineda.cli.capture_commands.run", return_value=0) as capture_run,
                ):
                    with redirect_stdout(io.StringIO()):
                        status = main(
                            [
                                domain,
                                "extract",
                                native,
                                "--workspace",
                                str(workspace.root),
                                "--output",
                                str(root / f"{domain}-out"),
                            ]
                        )
                    self.assertEqual(status, 0)
                    self.assertEqual(capture_run.call_count, 1)
                    self.assertEqual(capture_run.call_args.args[0].capture_domain, domain)
                    self.assertEqual(capture_run.call_args.args[1].root, workspace.root)

    def test_generic_capture_extraction_ignores_automatic_project_discovery(self):
        with temporary_directory() as root:
            workspace = initialize_workspace(root / "workspace", "Capture workspace")[0]
            project_directory = workspace.root / workspace.paths.project
            project_directory.mkdir(parents=True, exist_ok=True)
            for name in ("one.toml", "two.toml"):
                (project_directory / name).write_text(
                    'schema = "plaineda/project/1"\nname = "Project"\n', encoding="utf-8"
                )

            for native in ("input.olb", "input.dsn"):
                with (
                    self.subTest(native=native),
                    patch("plaineda.cli.artifact_commands.run", return_value=0) as artifact_run,
                ):
                    with redirect_stdout(io.StringIO()):
                        status = main(
                            [
                                "extract",
                                native,
                                "--workspace",
                                str(workspace.root),
                                "--output",
                                str(root / f"{native}.out"),
                            ]
                        )
                    self.assertEqual(status, 0)
                    self.assertEqual(artifact_run.call_count, 1)
                    self.assertEqual(artifact_run.call_args.args[1].root, workspace.root)
                    self.assertIsNone(artifact_run.call_args.kwargs["project"])

    def test_generic_capture_extraction_rejects_explicit_project(self):
        with temporary_directory() as root:
            project = root / "project.toml"
            project.write_text('schema = "plaineda/project/1"\nname = "Xeon"\n', encoding="utf-8")
            for native in ("input.olb", "input.dsn"):
                with (
                    self.subTest(native=native),
                    patch("plaineda.cli.artifact_commands.run", return_value=0) as artifact_run,
                ):
                    with redirect_stdout(io.StringIO()) as output:
                        status = main(
                            [
                                "extract",
                                native,
                                "--output",
                                str(root / f"{native}.out"),
                                "--project",
                                str(project),
                                "--json",
                            ]
                        )
                    self.assertEqual(status, 1)
                    self.assertEqual(
                        json.loads(output.getvalue())["error"], "PROJECT_CONTEXT_UNSUPPORTED"
                    )
                    artifact_run.assert_not_called()

    def test_project_preferences_reach_both_extraction_adapters(self):
        with temporary_directory() as root:
            project = Project(root / "project.toml", "Xeon", units="mm", accuracy=3)
            context = Context(EMPTY_RESOLVER, project=project)
            request = ExtractRequest(root / "native.fake", root / "out")
            footprint_value = SimpleNamespace(root=root / "out")
            with (
                patch(
                    "plaineda.native.allegro.extraction.extract", return_value=footprint_value
                ) as footprint_extract,
                patch("plaineda.native.allegro.runtime.Runtime.discover"),
                patch("plaineda.footprint.application.summary", return_value=Table()),
            ):
                result = footprint_application.extract(request, context)
            self.assertEqual(footprint_extract.call_args.kwargs["project_unit"], "mm")
            self.assertEqual(footprint_extract.call_args.kwargs["project_accuracy"], 3)
            self.assertEqual(
                result.document.get("report_path"),
                result.document.get("unit_conversion_report"),
            )

            board_output = root / "board-output" / "board.toml"
            with (
                patch(
                    "plaineda.native.allegro.board.port.connect", return_value=object()
                ) as board_connect,
                patch("plaineda.board.engine.extract", return_value=board_output) as board_extract,
            ):
                board_application.extract(request, context)
            self.assertEqual(board_extract.call_args.kwargs["project_unit"], "mm")
            self.assertEqual(board_extract.call_args.kwargs["project_accuracy"], 3)
            board_connect.assert_called_once()

    def test_board_build_timeout_is_reported_as_cli_error_not_refusal_or_success(self):
        with temporary_directory() as root:
            source = root / "board.toml"
            source.write_text(dumps(board_source.blank()), encoding="utf-8")
            original = source.read_bytes()
            output_path = root / "output.brd"

            class TimeoutPort:
                def __init__(self):
                    self.profile = Profile(
                        "timeout-fixture",
                        tuple(
                            Gate(feature, Status.SUPPORTED, "Pure timeout fixture")
                            for feature in Feature
                        ),
                    )

                def preflight(self, board: board_model.Board) -> None:
                    return None

                def materialize(self, plan: BoardBuildPlan, staging: Path) -> Path:
                    raise PlainEDAError(
                        "NATIVE_TIMEOUT",
                        "Injected Board materialization timeout.",
                        "native/timeout-attempt",
                        "Inspect the retained operation diagnostics.",
                    )

            with patch("plaineda.native.allegro.board.port.connect", return_value=TimeoutPort()):
                status, result = invoke(
                    ["board", "build", str(source), "--output", str(output_path)]
                )

            self.assertEqual(status, 1)
            self.assertFalse(result["ok"])
            self.assertEqual(result["error"], "NATIVE_TIMEOUT")
            self.assertEqual(result["message"], "Injected Board materialization timeout.")
            self.assertEqual(result["location"], "native/timeout-attempt")
            self.assertEqual(result["remedy"], "Inspect the retained operation diagnostics.")
            self.assertNotIn(result.get("status"), {"passed", "refused"})
            self.assertNotIn("verified", result)
            self.assertFalse(output_path.exists())
            self.assertEqual(source.read_bytes(), original)

    def test_board_conversion_timeout_report_is_inconclusive_and_preserves_publication(self):
        cases = (
            (1, "materialize", "NATIVE_TIMEOUT", True),
            (2, "reopen", "NATIVE_TIMEOUT", False),
            (1, "materialize", "CANCELLED", False),
        )
        for failure_generation, failure_stage, failure_code, human_output in cases:
            with (
                self.subTest(generation=failure_generation, stage=failure_stage, code=failure_code),
                temporary_directory() as root,
            ):
                workspace_root = root / "workspace"
                initialize_workspace(workspace_root, "Board timeout fixture")
                output_path = workspace_root / "design" / "board" / "converted"
                native = root / "large-board.brd"
                native.write_bytes(b"unchanged Board input")
                original = native.read_bytes()

                observed = board_source.from_data(
                    board_source.blank("Observed", "timeout-board", "mil", 3)
                )
                observed = replace(
                    observed,
                    technology=board_model.BoardTechnology(
                        layers=(board_model.Layer("TOP", width=Decimal("1.115")),)
                    ),
                )
                converted = replace(
                    observed,
                    units=Units("mm", 4),
                    technology=board_model.BoardTechnology(
                        layers=(board_model.Layer("TOP", width=Decimal("0.0283")),)
                    ),
                )
                diagnostic_message = (
                    "Injected Board unit-conversion timeout."
                    if failure_code == "NATIVE_TIMEOUT"
                    else "Injected Board unit-conversion cancellation."
                )

                class TimeoutPort:
                    def __init__(
                        self,
                        failing_generation=failure_generation,
                        failing_stage=failure_stage,
                        failure_code=failure_code,
                        message=diagnostic_message,
                        observed_board=observed,
                        converted_board=converted,
                    ):
                        self.failing_generation = failing_generation
                        self.failing_stage = failing_stage
                        self.failure_code = failure_code
                        self.message = message
                        self.observed_board = observed_board
                        self.converted_board = converted_board
                        self.profile = Profile(
                            "timeout-fixture",
                            tuple(
                                Gate(feature, Status.SUPPORTED, "Pure timeout fixture")
                                for feature in Feature
                            ),
                        )
                        self.materialize_calls = 0

                    def preflight(self, board: board_model.Board) -> None:
                        return None

                    def inspect_native(self, source: Path, staging: Path) -> BoardObservation:
                        return BoardObservation(self.observed_board, self.profile.name)

                    def materialize(self, plan, staging: Path) -> Path:
                        self.materialize_calls += 1
                        if (
                            self.materialize_calls == self.failing_generation
                            and self.failing_stage == "materialize"
                        ):
                            raise PlainEDAError(
                                self.failure_code,
                                self.message,
                                "native/timeout-attempt",
                                "Inspect the retained operation diagnostics.",
                            )
                        candidate = staging / "result.brd"
                        candidate.write_bytes(b"fake verified conversion")
                        return candidate

                    def observe_reopened(self, candidate: Path, staging: Path):
                        if (
                            self.materialize_calls == self.failing_generation
                            and self.failing_stage == "reopen"
                        ):
                            raise PlainEDAError(
                                self.failure_code,
                                self.message,
                                "native/timeout-attempt",
                                "Inspect the retained operation diagnostics.",
                            )
                        return BoardObservation(self.converted_board, self.profile.name)

                command = [
                    "board",
                    "extract",
                    str(native),
                    "--output",
                    str(output_path),
                    "--unit",
                    "mm",
                    "--accuracy",
                    "4",
                    "--workspace",
                    str(workspace_root),
                ]
                port = TimeoutPort()
                with patch("plaineda.native.allegro.board.port.connect", return_value=port):
                    if human_output:
                        stderr = io.StringIO()
                        with redirect_stderr(stderr):
                            status = main(command)
                        self.assertEqual(status, 1)
                        self.assertIn(diagnostic_message, stderr.getvalue())
                        report_line = next(
                            line
                            for line in stderr.getvalue().splitlines()
                            if line.startswith("Report: ")
                        )
                        report_path = Path(report_line.removeprefix("Report: "))
                        result = None
                    else:
                        status, result = invoke(command)
                        self.assertEqual(status, 1)
                        assert result is not None
                        self.assertFalse(result["ok"])
                        self.assertEqual(result["error"], failure_code, result)
                        self.assertEqual(result["message"], diagnostic_message)
                        self.assertEqual(result["location"], "native/timeout-attempt")
                        self.assertEqual(
                            result["remedy"], "Inspect the retained operation diagnostics."
                        )
                        self.assertNotIn("verified", result)
                        self.assertNotIn(result.get("status"), {"passed", "refused"})
                        report_path = Path(result["report_path"])

                report = load_document(report_path)
                self.assertEqual(report.require("operation_status"), "INCONCLUSIVE")
                self.assertEqual(report.require("error_code"), failure_code)
                self.assertEqual(
                    report.require("failed_stage"),
                    f"generation_{failure_generation}_{failure_stage}",
                )
                self.assertTrue(report.require("input_unchanged"))
                self.assertEqual(
                    report.require("input_digest_before"), report.require("input_digest_after")
                )
                self.assertFalse(report.require("canonical_source_published"))
                self.assertEqual(report.require("publication_status"), "NOT_PUBLISHED")
                conversion = table(sequence(report.require("conversions"))[0])
                self.assertEqual(conversion.require("observed"), Decimal("1.115"))
                self.assertEqual(conversion.require("emitted"), Decimal("0.0283"))
                stage_statuses = {
                    table(stage).require("name"): table(stage).require("status")
                    for stage in report.require("stages")
                }
                self.assertEqual(
                    stage_statuses[f"generation_{failure_generation}_{failure_stage}"], "BLOCKED"
                )
                self.assertEqual(stage_statuses["source_publication"], "NOT_RUN")
                self.assertEqual(native.read_bytes(), original)
                self.assertFalse(output_path.exists())

    def test_board_conversion_report_path_is_visible_on_success(self):
        for machine_output in (False, True):
            with self.subTest(machine_output=machine_output), temporary_directory() as root:
                workspace_root = root / "workspace"
                initialize_workspace(workspace_root, "Board conversion success fixture")
                output_path = workspace_root / "design" / "board" / "converted"
                native = root / "input.brd"
                native.write_bytes(b"unchanged Board input")
                original = native.read_bytes()

                observed = board_source.from_data(
                    board_source.blank("Observed", "success-board", "mil", 3)
                )
                observed = replace(
                    observed,
                    technology=board_model.BoardTechnology(
                        layers=(board_model.Layer("TOP", width=Decimal("1.115")),)
                    ),
                )
                converted = replace(
                    observed,
                    units=Units("mm", 4),
                    technology=board_model.BoardTechnology(
                        layers=(board_model.Layer("TOP", width=Decimal("0.0283")),)
                    ),
                )

                class ConversionPort:
                    profile = Profile(
                        "success-fixture",
                        tuple(
                            Gate(feature, Status.SUPPORTED, "Pure success fixture")
                            for feature in Feature
                        ),
                    )

                    def __init__(self, observed_board=observed, converted_board=converted) -> None:
                        self.observed_board = observed_board
                        self.converted_board = converted_board

                    def preflight(self, board: board_model.Board) -> None:
                        return None

                    def inspect_native(self, source: Path, staging: Path) -> BoardObservation:
                        return BoardObservation(self.observed_board, self.profile.name)

                    def materialize(self, plan, staging: Path) -> Path:
                        candidate = staging / "converted.brd"
                        candidate.write_bytes(b"fake converted Board")
                        return candidate

                    def observe_reopened(self, candidate: Path, staging: Path):
                        return BoardObservation(self.converted_board, self.profile.name)

                command = [
                    "board",
                    "extract",
                    str(native),
                    "--output",
                    str(output_path),
                    "--unit",
                    "mm",
                    "--accuracy",
                    "4",
                    "--workspace",
                    str(workspace_root),
                ]
                with patch(
                    "plaineda.native.allegro.board.port.connect", return_value=ConversionPort()
                ):
                    if machine_output:
                        status, result = invoke(command)
                        self.assertEqual(status, 0)
                        self.assertTrue(result["verified"])
                        report_path = Path(result["unit_conversion_report"])
                    else:
                        with redirect_stdout(io.StringIO()) as stdout:
                            status = main(command)
                        self.assertEqual(status, 0)
                        output = stdout.getvalue()
                        self.assertIn("Unit conversion report:", output)
                        report_path = Path(
                            next(
                                line.removeprefix("Unit conversion report: ")
                                for line in output.splitlines()
                                if line.startswith("Unit conversion report: ")
                            )
                        )

                self.assertTrue(report_path.is_file())
                report_conversion = table(
                    sequence(load_document(report_path).require("conversions"))[0]
                )
                self.assertEqual(report_conversion.require("observed"), Decimal("1.115"))
                self.assertEqual(report_conversion.require("emitted"), Decimal("0.0283"))
                self.assertEqual(native.read_bytes(), original)

    def test_footprint_extraction_report_path_is_visible_on_refusal(self):
        for failure_stage, error_code, failed_stage in (
            ("runtime_discovery", "ALLEGRO_NOT_FOUND", "runtime_discovery"),
            ("native_observation", "OBSERVATION_FAILED", "native_observation"),
        ):
            for machine_output in (False, True):
                with (
                    self.subTest(failure_stage=failure_stage, machine_output=machine_output),
                    temporary_directory() as root,
                ):
                    workspace_root = root / "workspace"
                    initialize_workspace(workspace_root, "Footprint extraction report fixture")
                    native = root / "input.dra"
                    native.write_bytes(b"unchanged native input")
                    original = native.read_bytes()
                    output_path = workspace_root / "design" / "footprint" / "package"
                    failure = PlainEDAError(
                        error_code,
                        f"Injected {failure_stage} refusal.",
                    )
                    command = [
                        "extract",
                        str(native),
                        "--output",
                        str(output_path),
                        "--workspace",
                        str(workspace_root),
                    ]
                    discover = (
                        patch(
                            "plaineda.native.allegro.runtime.Runtime.discover",
                            side_effect=failure,
                        )
                        if failure_stage == "runtime_discovery"
                        else patch(
                            "plaineda.native.allegro.runtime.Runtime.discover",
                            return_value=SimpleNamespace(),
                        )
                    )

                    with (
                        discover,
                        patch("plaineda.native.allegro.extraction.observe", side_effect=failure),
                    ):
                        if machine_output:
                            status, result = invoke(command)
                            self.assertEqual(status, 1)
                            self.assertEqual(result["error"], error_code)
                            report_path = Path(result["report_path"])
                        else:
                            stderr = io.StringIO()
                            with redirect_stderr(stderr):
                                status = main(command)
                            self.assertEqual(status, 1)
                            self.assertIn(f"Injected {failure_stage} refusal.", stderr.getvalue())
                            report_line = next(
                                line
                                for line in stderr.getvalue().splitlines()
                                if line.startswith("Report: ")
                            )
                            report_path = Path(report_line.removeprefix("Report: "))

                    report = load_document(report_path)
                    self.assertEqual(report.require("operation_status"), "REFUSED")
                    self.assertEqual(report.require("failed_stage"), failed_stage)
                    self.assertFalse(report.require("canonical_source_published"))
                    if failure_stage == "native_observation":
                        self.assertTrue(report.require("input_unchanged"))
                        self.assertEqual(
                            report.require("input_digest_before"),
                            report.require("input_digest_after"),
                        )
                    else:
                        self.assertIsNone(report.get("input_digest_before"))
                    self.assertFalse(output_path.exists())
                    self.assertEqual(native.read_bytes(), original)

    def test_extraction_unit_overrides_still_refuse_unimplemented_domains(self):
        with temporary_directory() as root:
            calls = []

            def extract(request, context):
                calls.append(request)
                return Result(request.output, Table())

            selected = Registry(
                (
                    Descriptor(
                        "schematic-test",
                        "schematic",
                        (SourceType("test/1"),),
                        fake_load,
                        extract=extract,
                        native_inputs=(".fake",),
                    ),
                )
            )
            with patch("plaineda.application.registry", return_value=selected):
                status, error = invoke(
                    ["extract", "input.fake", "--output", str(root / "out"), "--unit", "mm"]
                )
            self.assertEqual(status, 1)
            self.assertEqual(error["error"], "EXTRACTION_UNIT_UNSUPPORTED")
            self.assertFalse(calls)

    def test_capture_rejects_unsupported_controls_before_runtime_discovery(self):
        source = ROOT / "docs/examples/symbol/dual-amplifier/symbol.toml"
        with patch("plaineda.native.capture.runtime.Runtime.discover") as native:
            status, error = invoke(["build", str(source), "--output", "result.olb", "--jobs", "2"])
        self.assertEqual(status, 1)
        self.assertEqual(error["error"], "BUILD_CONTROL_UNSUPPORTED")
        native.assert_not_called()

    def test_subresource_build_requires_its_container_before_runtime_discovery(self):
        with temporary_directory() as root:
            for name, blank, container in (
                ("unit", blank_unit(), "Symbol"),
                ("page", blank_page(), "Schematic"),
            ):
                source = root / (name + ".toml")
                source.write_text(dumps(blank), encoding="utf-8")
                with (
                    self.subTest(name=name),
                    patch("plaineda.native.capture.runtime.Runtime.discover") as native,
                ):
                    status, error = invoke(["build", str(source), "--output", str(root / "native")])
                    self.assertEqual(status, 1)
                    self.assertEqual(error["error"], "OPERATION_UNSUPPORTED")
                    self.assertIn(container, error["remedy"])
                    native.assert_not_called()

    def test_edit_symbol_or_schematic_never_enters_artwork_transport(self):
        for relative in (
            "symbol/dual-amplifier/symbol.toml",
            "schematic/two-channels/schematic.toml",
        ):
            with (
                self.subTest(relative=relative),
                patch("plaineda.native.max.edit_session.open_session") as opened,
            ):
                status, error = invoke(["edit", str(ROOT / "docs/examples" / relative)])
                self.assertEqual(status, 1)
                self.assertEqual(error["error"], "OPERATION_UNSUPPORTED")
                opened.assert_not_called()

    def test_source_directory_selection_guards_against_a_new_competing_manifest(self):
        with temporary_directory() as root:
            create(root / "source", "Directory", root / "state")
            loaded = registry().load(root / "source", Context(EMPTY_RESOLVER))
            (root / "source/symbol.toml").write_text(
                'schema="plaineda/symbol/1"\n', encoding="utf-8"
            )
            with self.assertRaises(PlainEDAError) as error:
                loaded.snapshot.verify()
            self.assertEqual(error.exception.diagnostic.code, "INPUT_CHANGED")

    def test_application_layer_has_no_parser_dependency_and_dispatch_does_not_clone_namespace(self):
        for relative in (
            "application.py",
            "footprint/application.py",
            "symbol/application.py",
            "schematic/application.py",
        ):
            tree = ast.parse((ROOT / "src/plaineda" / relative).read_text(encoding="utf-8"))
            imports = [
                node for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))
            ]
            self.assertFalse(
                any(
                    (node.module or "").startswith("argparse")
                    if isinstance(node, ast.ImportFrom)
                    else any(alias.name == "argparse" for alias in node.names)
                    for node in imports
                )
            )
        tree = ast.parse((ROOT / "src/plaineda/commands/artifacts.py").read_text(encoding="utf-8"))
        self.assertFalse(
            any(
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "Namespace"
                for node in ast.walk(tree)
            )
        )

    def test_compatibility_aliases_are_callable_but_not_competing_help_workflows(self):
        for domain in ("footprint", "symbol", "schematic", "board"):
            with redirect_stdout(io.StringIO()) as output, self.assertRaises(SystemExit) as status:
                command_interface().root.parse_args([domain, "--help"])
            self.assertEqual(status.exception.code, 0)
            help_text = output.getvalue()
            self.assertIn("new", help_text)
            for verb in ("validate", "build", "extract"):
                self.assertNotIn(verb, help_text)
            self.assertEqual(
                command_interface()
                .root.parse_args([domain, "validate", "source.toml"])
                .compatibility_alias,
                "validate",
            )

    def test_reference_capabilities_come_from_the_same_registry(self):
        _, result = invoke(["reference", "symbol"])
        described = {source["type"]: source["operations"] for source in result["sources"]}
        self.assertIn("build", described["symbol"])
        self.assertNotIn("build", described["unit"])
        self.assertIn("extract", described["symbol-collection"])


if __name__ == "__main__":
    unittest.main()
