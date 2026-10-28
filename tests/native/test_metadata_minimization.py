"""The reduced witness preserves native authored state through two generations."""

import os
import sys
import unittest
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.footprint import artwork_io
from plaineda.native.allegro import metadata
from plaineda.native.allegro.build import build
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import artwork, masters, verify
from plaineda.native.allegro.source_reader import read
from tests.fixtures.metadata import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeMetadataMinimizationTests(unittest.TestCase):
    def test_reduced_catalog_keeps_only_ambiguous_kinds_hidden_names_and_default_presence(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Metadata minimization evidence: {root}", flush=True)
        state = sources()
        package = state.write(root / "sources", root / "state")
        catalog = metadata.Catalog.from_footprint(package)
        self.assertEqual(catalog.property_definitions, ("MN_HIDDEN_UNUSED",))
        self.assertEqual(catalog.property_presence, (("design", "MECH_PIN_TO_CONDUCTOR_SPACING"),))
        self.assertEqual(
            tuple(
                member.id.value
                for document in catalog.artworks
                for member in document.entities
                if member.kind
            ),
            ("entity:single-arc",),
        )
        self.assertEqual(
            catalog.constraint_values, (("Physical", "MN_PHYSICAL", "BOTTOM", "width_min"),)
        )
        self.assertEqual(
            set(catalog.constraint_modes),
            {("Electrical", "Minimum_Line_Width"), ("Physical", "width_min")},
        )
        self.assertTrue(
            all("kind" not in dict(row.entries) for row in catalog.document().require("masters"))
        )
        runtime = Runtime.discover(timeout=120)
        first = build(package, root / "first.dra", root / "state", runtime)
        decoded = read(
            observe(first.output, root / "first-independent", runtime), state.id, state.name
        )
        actual = decoded.sources
        for expected, observed in zip(
            artwork_io.by_layer(state.artworks), artwork_io.by_layer(actual.artworks), strict=True
        ):
            artwork(expected, observed)
        masters(state.masters, actual.masters, decoded.master_frames)
        self.assertEqual(
            (
                actual.pins,
                actual.texts,
                actual.definitions,
                actual.assignments,
                actual.constraints,
                actual.electrical,
            ),
            (
                state.pins,
                state.texts,
                state.definitions,
                state.assignments,
                state.constraints,
                state.electrical,
            ),
        )
        second = build(
            actual.write(root / "relocated/sources", root / "state"),
            root / "second.dra",
            root / "state",
            runtime,
        )
        after = read(
            observe(second.output, root / "second-independent", runtime), state.id, state.name
        )
        self.assertEqual(verify(actual, after.sources, master_frames=after.master_frames), ())
