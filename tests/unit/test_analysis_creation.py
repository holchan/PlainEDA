"""Analysis creation publishes reference starters independently of their dependencies."""

import io
import json
import unittest
from contextlib import chdir, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from plaineda.analysis.creation import create, kinds
from plaineda.analysis.reference import provide
from plaineda.application import Context
from plaineda.cli import main
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, load
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.core.source_reference import ReferenceRequest
from plaineda.core.transactions import Publication
from plaineda.core.workspace import initialize_workspace
from tests.support import temporary_directory


class AnalysisCreationTests(unittest.TestCase):
    def command(self, *args):
        reply = io.StringIO()
        with redirect_stdout(reply):
            code = main([*args, "--json"])
        return code, json.loads(reply.getvalue())

    def test_all_advertised_kinds_publish_the_same_utf8_reference_without_inputs(self):
        with temporary_directory() as root, chdir(root):
            for kind in kinds():
                with self.subTest(kind=kind):
                    code, reply = self.command("analysis", "new", kind)
                    self.assertEqual(code, 0, reply)
                    path = root / f"{kind}.toml"
                    self.assertEqual(reply, {"created": True, "path": str(path)})
                    expected = provide(ReferenceRequest(blank=kind))
                    self.assertEqual(path.read_bytes(), dumps(expected).encode("utf-8"))
                    self.assertEqual(load(path), expected)
            self.assertFalse((root / "board.toml").exists())
            self.assertFalse((root / "workspace.toml").exists())

    def test_default_map_validates_and_edited_power_is_explained(self):
        with temporary_directory() as root, chdir(root):
            self.assertEqual(self.command("analysis", "new", "power-map")[0], 0)
            path = root / "power-map.toml"
            path.write_text(path.read_text().replace("power = 1", "power = 2"), encoding="utf-8")
            self.assertEqual(self.command("validate", "--portable", str(path))[0], 0)
            code, reply = self.command("why", str(path), "blocks[name=core].power")
            self.assertEqual(code, 0, reply)
            self.assertEqual(reply["value"], 2)
            self.assertTrue(any(".power" in origin["field"] for origin in reply["origins"]))

    def test_explicit_relative_output_follows_cwd_with_a_workspace_selected(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            elsewhere = root / "elsewhere"
            elsewhere.mkdir()
            with chdir(elsewhere):
                for output in ("with spaces/dc.toml", "../workspace/studies/thermal.toml"):
                    code, reply = self.command(
                        "analysis",
                        "new",
                        "board-dc-drop",
                        "--output",
                        output,
                        "--workspace",
                        str(workspace.root),
                    )
                    self.assertEqual(code, 0, reply)
                    self.assertEqual(Path(reply["path"]).resolve(), Path(output).resolve())
                    self.assertTrue(Path(output).is_file())

    def test_collisions_preserve_arbitrary_bytes_and_directories(self):
        with temporary_directory() as root, chdir(root):
            path = root / "occupied.toml"
            original = b"\xff\xfeengineer's unextracted work\x00"
            path.write_bytes(original)
            for target in (path, root):
                code, reply = self.command("analysis", "new", "power-map", "--output", str(target))
                self.assertEqual(code, 1, reply)
                self.assertEqual(reply["error"], "DESTINATION_EXISTS")
                self.assertEqual(path.read_bytes(), original)

    def test_default_inside_a_discovered_workspace_stays_in_the_current_directory(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            current = workspace.root / "my studies"
            current.mkdir()
            with chdir(current):
                code, reply = self.command("analysis", "new", "power-map")
                self.assertEqual(code, 0, reply)
                self.assertEqual(Path(reply["path"]), current / "power-map.toml")
                self.assertTrue((current / "power-map.toml").is_file())

    def test_late_destination_change_is_refused_without_overwriting_it(self):
        with temporary_directory() as root, chdir(root):
            destination = root / "power-map.toml"
            original_commit = Publication.commit

            def race(publication, validate):
                destination.write_bytes(b"concurrent engineer edit")
                return original_commit(publication, validate)

            with patch.object(Publication, "commit", race):
                code, reply = self.command("analysis", "new", "power-map")
            self.assertEqual(code, 1, reply)
            self.assertEqual(reply["error"], "DESTINATION_CHANGED")
            self.assertEqual(destination.read_bytes(), b"concurrent engineer edit")

    def test_unknown_kind_is_located_and_creates_no_file(self):
        with temporary_directory() as root, chdir(root):
            with self.assertRaises(PlainEDAError) as caught:
                create("unknown", None, Context(EMPTY_RESOLVER))
            self.assertEqual(caught.exception.diagnostic.code, "UNKNOWN_SECTION")
            self.assertEqual(caught.exception.diagnostic.location, "unknown")
            self.assertFalse((root / "unknown.toml").exists())

    def test_terminal_reports_the_written_path(self):
        with temporary_directory() as root, chdir(root):
            reply = io.StringIO()
            with redirect_stdout(reply):
                code = main(["analysis", "new", "power-map"])
            self.assertEqual(code, 0)
            self.assertIn(str(root / "power-map.toml"), reply.getvalue())
