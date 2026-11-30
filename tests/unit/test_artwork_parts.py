"""Large authored TOML remains one explicit source and participates in input guards."""

import contextlib
import io
import json
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from plaineda.commands.artwork import run as run_artwork
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import canonical_json
from plaineda.core.resolution import Resolver
from plaineda.core.source_graph import SourceGraph
from plaineda.core.workspace import Mount, initialize_workspace
from plaineda.footprint.artwork import artwork_data, artwork_from_data
from plaineda.footprint.artwork_io import read, source_data, write_sources
from plaineda.native.max.edit_session import open_session, save, write_session
from tests.support import temporary_directory

ROOT = Path(__file__).resolve().parents[2]


class ArtworkPartsTests(unittest.TestCase):
    def test_explicit_editor_session_outputs_respect_read_only_mounts(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            readonly = workspace.root / "library/vendor"
            readonly.mkdir()
            workspace = replace(
                workspace,
                mounts=(*workspace.mounts, Mount("vendor", "library/vendor", True)),
            )
            source = ROOT / "tests/fixtures/max/artwork.toml"
            session_path = readonly / "session.json"
            resolver = Resolver.workspace(workspace)

            open_args = SimpleNamespace(
                artwork_command="open",
                file=source,
                owner=None,
                artwork=None,
                session=session_path,
                json=True,
            )
            with (
                patch("plaineda.native.max.edit_session.open_session") as open_session,
                patch("plaineda.native.max.edit_session.write_session") as write_session,
                self.assertRaises(PlainEDAError) as failure,
            ):
                run_artwork(open_args, workspace, resolver)
            self.assertEqual(failure.exception.diagnostic.code, "READ_ONLY_LIBRARY")
            open_session.assert_not_called()
            write_session.assert_not_called()
            self.assertFalse(session_path.exists())

            existing_session = SimpleNamespace(
                source=source,
                owner=None,
                resolver=SimpleNamespace(providers=()),
            )
            reload_args = SimpleNamespace(
                artwork_command="reload",
                file=session_path,
                library=(),
                json=True,
            )
            with (
                patch(
                    "plaineda.native.max.edit_session.read_session", return_value=existing_session
                ),
                patch("plaineda.native.max.edit_session.open_session") as open_session,
                patch("plaineda.native.max.edit_session.write_session") as write_session,
                self.assertRaises(PlainEDAError) as failure,
            ):
                run_artwork(reload_args, workspace, resolver)
            self.assertEqual(failure.exception.diagnostic.code, "READ_ONLY_LIBRARY")
            open_session.assert_not_called()
            write_session.assert_not_called()
            self.assertFalse(session_path.exists())

    def test_editor_save_refuses_a_read_only_source_before_saving(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            readonly = workspace.root / "library/vendor"
            readonly.mkdir()
            workspace = replace(
                workspace,
                mounts=(*workspace.mounts, Mount("vendor", "library/vendor", True)),
            )
            source = readonly / "artwork.toml"
            artwork = read(ROOT / "tests/fixtures/max/artwork.toml")
            circle = artwork.entities[0]
            write_sources(
                source,
                replace(artwork, id=circle.layer, layer=circle.layer, entities=(circle,)),
            )
            session_file = root / "editor/session.json"
            session = open_session(source)
            write_session(session_file, session)
            witness = root / "witness.json"
            witness.write_text(
                json.dumps(
                    {
                        "schema": "plaineda/max-witness/2",
                        "header": json.dumps(
                            {"id": session.baseline.id, "unit": "mm", "accuracy": 4}
                        ),
                        "nodes": [
                            {
                                "handle": 1,
                                "key": "circle",
                                "current": {"type": "circle", "center": [1, 2], "radius": 3},
                                "metadata": {
                                    "kind": "CIRCLE",
                                    "layer": circle.layer,
                                    "width": str(circle.width),
                                    "filled": False,
                                    "net": "",
                                    "parent": 0,
                                    "segment_widths": [],
                                },
                                "properties": {},
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            before = source.read_bytes()
            session_before = session_file.read_bytes()
            witness_before = witness.read_bytes()
            args = SimpleNamespace(
                artwork_command="save",
                file=session_file,
                library=(),
                witness=witness,
                baseline="",
                json=True,
            )

            with contextlib.redirect_stdout(io.StringIO()) as output:
                status = run_artwork(args, workspace, Resolver.workspace(workspace))

            self.assertEqual(status, 1)
            response = json.loads(output.getvalue())
            self.assertEqual(response["schema"], "plaineda/max-save-outcome/1")
            self.assertEqual(response["publication"], "rejected")
            self.assertEqual(response["error"], "READ_ONLY_LIBRARY")
            self.assertEqual(source.read_bytes(), before)
            self.assertEqual(session_file.read_bytes(), session_before)
            self.assertEqual(witness.read_bytes(), witness_before)

            # The same live edit remains retryable once the mount permits writing.
            writable = replace(workspace, mounts=workspace.mounts[:-1])
            with contextlib.redirect_stdout(io.StringIO()) as output:
                status = run_artwork(args, writable, Resolver.workspace(writable))
            self.assertEqual(status, 0, output.getvalue())
            self.assertEqual(json.loads(output.getvalue())["schema"], "plaineda/max-projection/2")
            self.assertEqual(read(source).entities[0].geometry.radius, Decimal(3))
            self.assertNotEqual(session_file.read_bytes(), session_before)

    def test_artwork_encode_refuses_read_only_destination_before_publication(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            readonly = workspace.root / "library/vendor"
            readonly.mkdir()
            workspace = replace(
                workspace,
                mounts=(*workspace.mounts, Mount("vendor", "library/vendor", True)),
            )
            source = read(ROOT / "tests/fixtures/max/artwork.toml")
            geometry = root / "geometry.json"
            geometry.write_text(canonical_json(artwork_data(source)), encoding="utf-8")
            destination = readonly / "encoded.toml"
            args = SimpleNamespace(
                artwork_command="encode",
                file=geometry,
                output=destination,
                replace=False,
                json=True,
            )

            with self.assertRaises(PlainEDAError) as failure:
                run_artwork(args, workspace, Resolver.workspace(workspace))

            self.assertEqual(failure.exception.diagnostic.code, "READ_ONLY_LIBRARY")
            self.assertFalse(destination.exists())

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
