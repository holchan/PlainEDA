"""Review archives contain portable source, with no local runtime or native output."""

import sys
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

from repo import snapshot

from tests.support import temporary_directory


class SnapshotTests(unittest.TestCase):
    def test_snapshot_excludes_state_and_keeps_authored_assets_and_examples(self):
        with temporary_directory() as root:
            kept = ("README.adoc", "src/model.py", "docs/examples/board.toml", "assets/model.step")
            omitted = (
                ".git/config",
                ".plaineda/state.json",
                ".pytest_cache/README.md",
                "src/__pycache__/model.pyc",
                "tools/node_modules/runtime.js",
                "docs/site/index.html",
                "workspace/design.toml",
                "build/board.brd",
                "dist/release.whl",
                "result.brd",
                "result.dra",
                "symbol.psm",
                "pad.pad",
                "old-review.zip",
                ".venv/pyvenv.cfg",
            )
            for name in (*kept, *omitted):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(name, encoding="utf-8")
            first, second = root / "first.zip", root / "second.zip"
            self.assertEqual(snapshot(first, root), len(kept))
            self.assertEqual(snapshot(second, root), len(kept))
            self.assertEqual(first.read_bytes(), second.read_bytes())
            with zipfile.ZipFile(first) as archive:
                self.assertEqual(set(archive.namelist()), {"PlainEDA/" + name for name in kept})
                for name in kept:
                    self.assertEqual(archive.read("PlainEDA/" + name), name.encode())

    def test_existing_snapshot_output_is_preserved(self):
        with temporary_directory() as root:
            output = root / "authored.zip"
            output.write_bytes(b"preserve existing work")
            with self.assertRaises(ValueError):
                snapshot(output, root)
            self.assertEqual(output.read_bytes(), b"preserve existing work")

    def test_concurrent_output_creation_preserves_the_other_writer_and_cleans_staging(self):
        with temporary_directory() as root:
            (root / "README.adoc").write_text("source", encoding="utf-8")
            output = root / "review.zip"

            def compete(staged, destination):
                destination.write_bytes(b"concurrent output")
                raise FileExistsError(destination)

            with patch("repo.os.link", side_effect=compete), self.assertRaises(FileExistsError):
                snapshot(output, root)
            self.assertEqual(output.read_bytes(), b"concurrent output")
            self.assertEqual(list(root.glob(".plaineda-review-*")), [])
