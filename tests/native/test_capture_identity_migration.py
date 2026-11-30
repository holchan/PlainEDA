"""Compare legacy and canonical authored records through independent real native gates."""

import os
import sys
import unittest
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.application import capture_bindings
from plaineda.core.document import canonical_json
from plaineda.schematic import engine as schematic
from plaineda.symbol.engine import (
    build,
    extract,
    load,
    load_collection,
    semantic_state,
    write_source,
)

BINDINGS = capture_bindings()


@unittest.skipUnless(os.environ.get("PLAINEDA_CAPTURE_TESTS") == "1", "Opt-in Capture test.")
class CaptureIdentityMigrationTests(unittest.TestCase):
    def test_bus_entry_legacy_and_canonical_sources_have_the_same_native_semantics(self):
        self.compare_schematic_sources("capture-bus-entry-id.toml", "legacy-entry")

    def test_connection_legacy_and_canonical_sources_have_the_same_native_semantics(self):
        self.compare_schematic_sources("capture-connection-id.toml", "legacy-connection")

    def test_wire_legacy_and_canonical_sources_have_the_same_native_semantics(self):
        self.compare_schematic_sources("capture-wire-id.toml", "legacy-wire")

    def compare_schematic_sources(self, fixture, selector):
        evidence = Path(os.environ["PLAINEDA_NATIVE_TEST_ROOT"])
        root = evidence / str(uuid4())[:8]
        root.mkdir(parents=True)
        print(f"{fixture} migration evidence: {root}", flush=True)
        legacy = ROOT / "tests/fixtures/source-compatibility" / fixture
        canonical = root / "canonical.toml"
        schematic.write_source(schematic.load(legacy).value, canonical)
        self.assertNotIn(
            f'id = "{selector}"',
            "\n".join(p.read_text(encoding="utf-8") for p in root.rglob("*.toml")),
        )
        capture = BINDINGS.connect(None, 120)
        projection = BINDINGS.schematic_projection
        expected = projection(schematic.load(legacy).value)
        for name, source in (("legacy", legacy), ("canonical", canonical)):
            native = root / f"{name}.dsn"
            schematic.build(source, native, root / f"{name}-build", capture, projection)
            observed = schematic.extract(
                native, root / f"{name}-sources", root / f"{name}-extract", capture, projection
            )
            self.assertEqual(projection(schematic.load(observed).value), expected)
            self.assertNotIn(f'"{selector}"', canonical_json(schematic.load(observed).document))

    def test_graphic_legacy_and_canonical_sources_have_the_same_native_semantics(self):
        self.compare_symbol_sources("capture-graphic-id.toml", "legacy-body")

    def test_group_legacy_and_canonical_sources_have_the_same_native_semantics(self):
        self.compare_symbol_sources("capture-group-id.toml", "legacy-group")

    def test_label_legacy_and_canonical_sources_have_the_same_native_semantics(self):
        self.compare_symbol_sources("capture-label-id.toml", "legacy-label")

    def test_image_legacy_and_canonical_sources_have_the_same_native_semantics(self):
        self.compare_symbol_sources("capture-image-id.toml", "legacy-image")

    def compare_symbol_sources(self, fixture, selector):
        evidence = Path(
            os.environ.get(
                "PLAINEDA_NATIVE_TEST_ROOT",
                str(Path(__file__).resolve().parents[2] / ".plaineda/capture-tests"),
            )
        )
        root = evidence / str(uuid4())[:8]
        root.mkdir(parents=True)
        print(f"{fixture} migration evidence: {root}", flush=True)
        legacy = ROOT / "tests/fixtures/source-compatibility" / fixture
        canonical = root / "canonical.toml"
        write_source(load(legacy).value, canonical)
        self.assertNotIn(
            f'id = "{selector}"',
            "\n".join(p.read_text(encoding="utf-8") for p in root.rglob("*.toml")),
        )
        capture = BINDINGS.connect(None, 120)
        projection = BINDINGS.symbol_projection
        expected = semantic_state(load_collection(legacy).value, projection=projection)
        for name, source in (("legacy", legacy), ("canonical", canonical)):
            native = root / f"{name}.olb"
            build(source, native, root / f"{name}-build", capture, projection)
            extracted = extract(
                native, root / f"{name}-sources", root / f"{name}-extract", capture, projection
            )
            observed = load_collection(extracted)
            self.assertEqual(semantic_state(observed.value, projection=projection), expected)
            self.assertNotIn(f'"{selector}"', canonical_json(observed.document))
