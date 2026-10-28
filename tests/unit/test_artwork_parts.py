"""Large authored TOML remains one explicit source and participates in input guards."""

import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.source_graph import SourceGraph
from plaineda.footprint.artwork import artwork_from_data
from plaineda.footprint.artwork_io import read, source_data, write_sources
from plaineda.native.max.edit_session import open_session, save, write_session
from tests.support import temporary_directory

ROOT = Path(__file__).resolve().parents[2]


class ArtworkPartsTests(unittest.TestCase):
    def test_editor_session_guards_the_complete_unpartitioned_source(self):
        value = read(ROOT / "tests/fixtures/max/artwork.toml")
        with temporary_directory() as root:
            path = root / "geometry.toml"
            write_sources(path, value)
            transport = root / "editor/session.json"
            write_session(transport, open_session(path))
            changed = replace(
                value,
                entities=(replace(value.entities[0], width=Decimal("0.17")), *value.entities[1:]),
            )
            save(transport, changed, root / "state")
            self.assertEqual(source_data(read(path)), source_data(changed))
            previous = path.read_bytes() + b"\n# concurrent authored edit\n"
            path.write_bytes(previous)
            with self.assertRaises(PlainEDAError):
                save(transport, value, root / "state")
            self.assertEqual(path.read_bytes(), previous)
            self.assertFalse((root / "geometry.parts").exists())

    def test_source_larger_than_the_old_limit_relocates_and_remains_guarded(self):
        value = read(ROOT / "tests/fixtures/max/artwork.toml")
        with temporary_directory() as root:
            path = root / "geometry.toml"
            write_sources(path, value)
            with path.open("ab") as stream:
                stream.write((b"# authored context\n" * 65536) * 29)
            self.assertGreater(path.stat().st_size, 32 * 1024 * 1024)
            resolved = SourceGraph().resolve(path, artwork_from_data)
            self.assertEqual(source_data(resolved.value), source_data(value))
            self.assertEqual(tuple(i.path for i in resolved.snapshot.inputs), (path,))
            moved = root / "moved.toml"
            path.rename(moved)
            self.assertEqual(source_data(read(moved)), source_data(value))
            with self.assertRaises(PlainEDAError):
                resolved.snapshot.verify()
            self.assertFalse((root / "geometry.parts").exists())
