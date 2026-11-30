"""Installed Max controls preserve and edit actual canonical path strokes."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path as FilePath
from unittest.mock import Mock, patch
from uuid import uuid4

ROOT = FilePath(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import freeze, read_json, table
from plaineda.core.values import Units
from plaineda.footprint.artwork import Artwork, Entity, Kind, Line, Path, Point
from plaineda.footprint.artwork_io import read, write
from plaineda.native.max.installation import install
from tests.native.max_batch import Runtime
from tests.support import temporary_directory


class MaxBatchDriverTests(unittest.TestCase):
    def test_discovery_refuses_an_explicit_empty_installation(self):
        with temporary_directory() as root:
            with self.assertRaises(PlainEDAError) as error:
                Runtime.discover(root)
            self.assertEqual(error.exception.diagnostic.code, "MAX_RUNTIME_UNAVAILABLE")

    def test_discovery_requires_an_executable_and_a_positive_integer_timeout(self):
        with temporary_directory() as root:
            (root / "3dsmaxbatch.exe").touch()
            self.assertEqual(Runtime.discover(root, timeout=23), Runtime(root.resolve(), 23))
            for timeout in (0, -1, True, 1.5):
                with self.subTest(timeout=timeout), self.assertRaises(PlainEDAError) as error:
                    Runtime.discover(root, timeout=timeout)
                self.assertEqual(error.exception.diagnostic.code, "MAX_RUNTIME_UNAVAILABLE")

    def test_completed_batch_reads_result_and_retains_isolated_configuration_and_logs(self):
        with temporary_directory() as root:
            worker = root / "source.py"
            worker.write_text("# host payload\n", encoding="utf-8")
            directory = root / "operation"
            runtime = Runtime(root / "host", timeout=23)
            process = Mock(wait=Mock(return_value=0))

            def complete(command, **kwargs):
                self.assertEqual(command[0], str(runtime.root / "3dsmaxbatch.exe"))
                self.assertEqual(kwargs["cwd"], directory)
                self.assertIn(str(directory / "listener.log"), command)
                self.assertIn(str(directory / "max.log"), command)
                (directory / "result.json").write_text('{"widths": ["0.4", "0.6"]}')
                (directory / "operation.complete").write_text(
                    "plaineda/max-operation-complete/1\n", encoding="utf-8"
                )
                return process

            configuration = table(freeze({"phase": "reopen"}))
            with patch("tests.native.max_batch.subprocess.Popen", side_effect=complete):
                result = runtime.run(directory, worker, configuration)
            self.assertEqual(result, table(freeze({"widths": ["0.4", "0.6"]})))
            process.wait.assert_called_once_with(timeout=23)
            self.assertEqual((directory / "worker.py").read_bytes(), worker.read_bytes())
            self.assertEqual(
                table(read_json((directory / "config.json").read_text())), configuration
            )
            settings = (directory / "3dsmax.ini").read_text(encoding="utf-16")
            for kind in ("scripts", "macros", "startup"):
                self.assertTrue((directory / kind).is_dir())
                self.assertIn(str(directory / kind), settings)
            self.assertTrue((directory / "Plugin.UserSettings.ini").is_file())
            self.assertTrue((directory / "stdout.log").is_file())
            self.assertTrue((directory / "stderr.log").is_file())
            self.assertEqual(
                table(read_json((directory / "execution.json").read_text())).require("returncode"),
                0,
            )

    def test_exit_success_without_valid_completion_and_failed_exit_are_refused(self):
        for marker, returncode in (
            (None, 0),
            ("incomplete", 0),
            ("plaineda/max-operation-complete/1", 1),
        ):
            with self.subTest(marker=marker, returncode=returncode), temporary_directory() as root:
                worker = root / "source.py"
                worker.write_text("# host payload\n", encoding="utf-8")
                directory = root / "operation"

                def finish(
                    *args, directory=directory, marker=marker, returncode=returncode, **kwargs
                ):
                    (directory / "result.json").write_text('{"complete": true}')
                    if marker is not None:
                        (directory / "operation.complete").write_text(marker, encoding="utf-8")
                    return Mock(wait=Mock(return_value=returncode))

                with (
                    patch("tests.native.max_batch.subprocess.Popen", side_effect=finish),
                    self.assertRaises(PlainEDAError) as error,
                ):
                    Runtime(root / "host").run(directory, worker, table(freeze({})))
                self.assertEqual(error.exception.diagnostic.code, "MAX_EXECUTION_FAILED")
                self.assertTrue((directory / "stdout.log").is_file())
                self.assertFalse((directory / "execution.json").exists())


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Max runtime test.")
class MaxStrokeTests(unittest.TestCase):
    def test_noop_dialog_edit_common_width_rollback_and_scene_reopen(self):
        root = ROOT / ".plaineda/max-tests" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Native Max stroke evidence: {root}", flush=True)
        entity = Entity(
            None,
            Kind.LINE,
            "PACKAGE GEOMETRY/ASSEMBLY_TOP",
            Path(
                (
                    Line(Point(D(0), D(0)), Point(D(2), D(0))),
                    Line(Point(D(2), D(0)), Point(D(2), D(3))),
                )
            ),
            D("0.2"),
            segment_widths=(D("0.2"), D(0)),
        )
        original = Artwork(entity.layer, Units("mm", 4), (entity,), layer=entity.layer)
        write(root / "original.toml", original)
        installation = install(
            root / "extension", root / "state", ROOT, startup=root / "startup/PlainEDA.ms"
        )
        runtime = Runtime.discover()
        for phase in ("edit", "reopen"):
            result = runtime.run(
                root / phase,
                ROOT / "tests/native/max_stroke_worker.py",
                table(freeze({"root": str(root), "phase": phase})),
                startup=installation.startup.parent,
            )
            self.assertTrue(result.get("complete"))
        self.assertEqual(read(root / "noop.toml"), original)
        edited = replace(
            original,
            entities=(replace(entity, width=D("0.4"), segment_widths=(D("0.4"), D("0.6"))),),
        )
        for filename in ("edited.toml", "restored-strokes.toml", "reopened.toml"):
            self.assertEqual(read(root / filename), edited)
        common = replace(original, entities=(replace(entity, width=D("0.5"), segment_widths=()),))
        self.assertEqual(read(root / "common-width.toml"), common)
