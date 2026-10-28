"""Real worker pools isolate equally named master and pad files across packages."""

import json
import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.native.allegro.build import build
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import masters, verify
from plaineda.native.allegro.source_reader import read
from tests.fixtures.pad_masters import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro runtime test.")
class NativeWorkerPersistenceTests(unittest.TestCase):
    def test_shared_names_different_geometry_serial_parallel_and_portable_rebuilds(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Native production workers evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=120)
        packages = []
        for index in range(4):
            authored = sources()
            master = authored.masters[0]
            outer = master.artwork.entities[0]
            outer = replace(outer, geometry=replace(outer.geometry, radius=D(2) + D(index) / 4))
            master = replace(master, artwork=replace(master.artwork, entities=(outer,)))
            authored = replace(authored, masters=(master, authored.masters[1]))
            packages.append(authored.write(root / f"sources-{index}", root / "state"))

        serial = []
        for index, package in enumerate(packages):
            result = build(package, root / f"serial-{index}.dra", root / "state", runtime)
            serial.append(
                read(
                    observe(result.output, root / f"serial-independent-{index}", runtime),
                    package.id,
                    package.name,
                ).sources
            )

        def operation(worker, pair):
            index, package = pair
            result = build(package, root / f"parallel-{index}.dra", root / "state", worker)
            actual = read(
                observe(result.output, root / f"parallel-independent-{index}", worker),
                package.id,
                package.name,
            ).sources
            self.assertEqual(verify(serial[index], actual), ())
            return actual

        with runtime.workers(4) as workers:
            actual = workers.map(operation, enumerate(packages))
        for index, source in enumerate(actual):
            package = source.write(root / f"relocated/nested/source-{index}", root / "state")
            result = build(package, root / f"second-{index}.dra", root / "state", runtime, jobs=2)
            persisted = read(
                observe(result.output, root / f"second-independent-{index}", runtime),
                source.id,
                source.name,
            ).sources
            self.assertEqual(verify(source, persisted), ())
            self.assertEqual(masters(source.masters, persisted.masters), ())
        records = [json.loads(path.read_text()) for path in root.rglob("execution.json")]
        sessions = [record["mps_session"] for record in records if "mps_session" in record]
        self.assertEqual(len(sessions), len(set(sessions)))
        self.assertTrue(all(not record.get("errors") for record in records))


if __name__ == "__main__":
    unittest.main()
