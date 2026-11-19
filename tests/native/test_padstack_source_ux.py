"""Names bind pins, vias and test probes through two isolated Allegro generations."""

import os
import sys
import unittest
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.document import load
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.build import build
from plaineda.native.allegro.observation import read
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import verify
from plaineda.native.allegro.source_reader import read as decode
from tests.fixtures.padstack_names import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Requires Allegro.")
class PadstackSourceUXTests(unittest.TestCase):
    def test_native_names_bind_all_contact_and_probe_consumers_without_source_ids(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Native padstack names evidence: {root}", flush=True)
        value = sources()
        runtime = Runtime.discover(timeout=120)
        previous = None
        for generation in (1, 2):
            package = value.write(root / f"sources-{generation}", root / "state")
            canonical = Sources.resolved(package)
            self.assertEqual(canonical.pins[0].padstack.value, "PAD_A")
            self.assertEqual(canonical.vias[0].padstack.value, "PAD_B")
            self.assertEqual(
                package.section("parameters")
                .require("test_preparation")
                .require("probes")
                .require("padstack"),
                "PAD_A",
            )
            self.assertTrue(
                all(load(section.path).get("id") is None for section in package.padstacks)
            )
            result = build(package, root / f"result-{generation}.dra", root / "state", runtime)
            observed = read(result.diagnostics / "reopen/observation.sexp")
            actual = decode(observed, package.id, package.name).sources
            self.assertEqual({recipe.name for recipe in actual.padstacks}, {"PAD_A", "PAD_B"})
            if previous is not None:
                self.assertEqual(verify(previous, actual), ())
            previous = actual
            value = actual
