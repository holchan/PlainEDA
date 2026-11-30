"""Build publication retains the source provider binding through its commit boundary."""

import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from plaineda.application import capture_bindings
from plaineda.board import engine as board_engine
from plaineda.board import source as board_source
from plaineda.board.capabilities import Feature, Gate, Profile, Status
from plaineda.board.ports import BoardObservation
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps
from plaineda.core.document import load as load_document
from plaineda.core.library import Entry, Index
from plaineda.core.resolution import Provider, Resolver
from plaineda.core.transactions import Publication, content_digest
from plaineda.native.capture.port import SchematicObservation
from plaineda.schematic import engine as schematic_engine
from plaineda.symbol import engine as symbol_engine
from tests.support import directory_junction, temporary_directory

BINDINGS = capture_bindings()


class FakeBoardPort:
    def __init__(self, board):
        self.board = board
        self.profile = Profile(
            "provider-binding-test",
            tuple(Gate(feature, Status.SUPPORTED, "Test fixture") for feature in Feature),
        )
        self.observed_profile = self.profile.name

    def preflight(self, board):
        self.profile.require(board_source.required_features(board))

    def materialize(self, plan, staging):
        native = staging / "result.brd"
        native.write_bytes(b"native Board")
        return native

    def observe_reopened(self, native, staging):
        return BoardObservation(self.board, self.observed_profile, ())


class FakeCapturePort:
    def __init__(self, value):
        self.value = value

    def plan_symbols(self, value, path):
        path.write_bytes(b"Symbol plan")
        return value

    def materialize_symbols(self, value, plan, native, staging):
        native.write_bytes(b"native OLB")

    def observe_symbols(self, native, staging):
        return self.value

    def plan_schematic(self, value, path):
        path.write_bytes(b"Schematic plan")
        return value

    def materialize_schematic(self, value, plan, native, staging):
        native.write_bytes(b"native DSN")

    def observe_schematic(self, native, staging):
        return SchematicObservation(self.value, Mock())

    def verify_topology(self, expected, observed):
        return None

    def verify_flat(self, expected, native, staging):
        return None


def same_content_provider(root: Path) -> tuple[Path, Path, object]:
    libraries = (root / "library-a", root / "library-b")
    unit = Path("docs/examples/symbol/dual-amplifier/symbol.sources/units/A.toml").read_bytes()
    symbol = (
        b'schema = "plaineda/symbol/1"\n'
        b'id = "provider-symbol"\n'
        b'name = "ProviderSymbol"\n\n'
        b"[[units]]\n"
        b'id = "A"\n'
        b'ref = "symbol@parts:unit-a"\n'
        b'schema = "plaineda/symbol-unit/1"\n'
    )
    for library in libraries:
        library.mkdir()
        (library / "unit-a.toml").write_bytes(unit)
        (library / "part-symbol.toml").write_bytes(symbol)
        (library / "asset.bin").write_bytes(b"identical provider asset")
        (library / "plaineda-library.toml").write_text(
            dumps(
                Index(
                    (
                        Entry("symbol:part", "part-symbol.toml"),
                        Entry("symbol:unit-a", "unit-a.toml"),
                        Entry("footprint:asset", "asset.bin"),
                    )
                ).document()
            ),
            encoding="utf-8",
        )
    if content_digest(libraries[0]) != content_digest(libraries[1]):
        raise AssertionError("The alternate provider must be byte-identical.")
    provider = root / "provider"
    directory_junction(provider, libraries[0])
    resolver = Resolver((Provider("parts", provider),))
    return provider, libraries[1], resolver.source_graph()


class BuildProviderBindingTests(unittest.TestCase):
    def assert_retarget_aborts_build(self, provider, alternate, build, destination):
        destination.write_bytes(b"previous native generation")
        original_journal = Publication._journal
        retargeted = False

        def retarget_after_validation(publication, phase):
            nonlocal retargeted
            original_journal(publication, phase)
            if phase == "validated" and not retargeted:
                provider.rmdir()
                directory_junction(provider, alternate)
                retargeted = True

        try:
            with (
                patch.object(Publication, "_journal", retarget_after_validation),
                self.assertRaises(PlainEDAError) as caught,
            ):
                build()
            self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
            self.assertTrue(retargeted, "The test must retarget after the validated journal.")
            self.assertEqual(destination.read_bytes(), b"previous native generation")
        finally:
            if provider.is_junction():
                provider.rmdir()

    def test_board_build_rechecks_same_content_provider_binding_before_publish(self):
        with temporary_directory() as root:
            provider, alternate, graph = same_content_provider(root)
            source = root / "board.toml"
            attachment = Table(
                (
                    ("media_type", "application/octet-stream"),
                    ("name", "provider-asset"),
                    ("ref", "footprint@parts:asset"),
                )
            )
            source.write_text(
                dumps(board_source.blank().with_field("attachments", (attachment,))),
                encoding="utf-8",
            )
            port = FakeBoardPort(board_source.load(source, graph).value)
            destination = root / "board.brd"
            self.assert_retarget_aborts_build(
                provider,
                alternate,
                lambda: board_engine.build(
                    source, destination, root / "state", port, replace=True, graph=graph
                ),
                destination,
            )

    def test_symbol_build_rechecks_same_content_provider_binding_before_publish(self):
        with temporary_directory() as root:
            provider, alternate, graph = same_content_provider(root)
            source = root / "symbol.toml"
            authored = load_document(Path("docs/examples/symbol/blank/symbol.toml").resolve())
            unit = Table(
                (
                    ("id", "A"),
                    ("ref", "symbol@parts:unit-a"),
                    ("schema", "plaineda/symbol-unit/1"),
                )
            )
            source.write_text(dumps(authored.with_field("units", (unit,))), encoding="utf-8")
            port = FakeCapturePort(symbol_engine.load_collection(source, graph).value)
            destination = root / "library.olb"
            self.assert_retarget_aborts_build(
                provider,
                alternate,
                lambda: symbol_engine.build(
                    source,
                    destination,
                    root / "state",
                    port,
                    BINDINGS.symbol_projection,
                    replace=True,
                    graph=graph,
                ),
                destination,
            )

    def test_schematic_build_rechecks_same_content_provider_binding_before_publish(self):
        with temporary_directory() as root:
            provider, alternate, graph = same_content_provider(root)
            source = root / "schematic.toml"
            authored = load_document(Path("docs/examples/schematic/blank/schematic.toml").resolve())
            symbol = Table(
                (
                    ("ref", "symbol@parts:part"),
                    ("schema", "plaineda/symbol/1"),
                )
            )
            source.write_text(dumps(authored.with_field("symbols", (symbol,))), encoding="utf-8")
            port = FakeCapturePort(schematic_engine.load(source, graph).value)
            destination = root / "design.dsn"
            self.assert_retarget_aborts_build(
                provider,
                alternate,
                lambda: schematic_engine.build(
                    source,
                    destination,
                    root / "state",
                    port,
                    BINDINGS.schematic_projection,
                    replace=True,
                    graph=graph,
                ),
                destination,
            )


if __name__ == "__main__":
    unittest.main()
