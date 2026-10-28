"""Mixed legacy octets and Unicode persist through independent native readback."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.document import freeze, table
from plaineda.core.textbytes import content, octets
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.parameters import TextBlock
from plaineda.footprint.text import Text
from plaineda.native.allegro.build import build
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import verify
from plaineda.native.allegro.source_reader import read
from tests.fixtures.pad_masters import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeTextEncodingTests(unittest.TestCase):
    def test_raw_octets_four_units_and_two_source_isolated_generations(self):
        runtime = Runtime.discover(timeout=120)
        raw = b'ByteCarrier\xad\xb1\\x41 "quote" ' + "é中\U000f0aab".encode("utf-8") + b"\xe9"
        value, encoding = content(raw)
        for unit, accuracy in (("mm", 4), ("mil", 2), ("in", 4), ("um", 2)):
            with self.subTest(unit=unit):
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                print(f"Text octet evidence: {root}", flush=True)
                units = Units(unit, accuracy)
                factor = {"mm": D(1), "mil": D(40), "in": D("0.04"), "um": D(1000)}[unit]
                block = TextBlock(
                    EntityId("text-block:labels"), 0, factor / 2, factor, factor / 10, D(0), factor
                )
                texts = (
                    Text(
                        EntityId("text:legacy"),
                        0,
                        value,
                        Point(D(0), factor),
                        D(90),
                        True,
                        "PACKAGE GEOMETRY/SILKSCREEN_TOP",
                        block.id,
                        encoding=encoding,
                    ),
                    Text(
                        EntityId("text:unicode"),
                        1,
                        "Unicode é中",
                        Point(D(0), 2 * factor),
                        D(0),
                        False,
                        "PACKAGE GEOMETRY/SILKSCREEN_TOP",
                        block.id,
                    ),
                )
                expected = replace(
                    sources(units), masters=(), padstacks=(), texts=texts, text_blocks=(block,)
                )
                # Keep the deliberately long octet/quote witness inside authored
                # extents even when mirrored and rotated by the native renderer.
                expected = replace(
                    expected,
                    design=expected.design.with_field(
                        "extents",
                        table(
                            freeze(
                                {
                                    "min_x": -100 * factor,
                                    "min_y": -100 * factor,
                                    "max_x": 100 * factor,
                                    "max_y": 100 * factor,
                                }
                            )
                        ),
                    ),
                )
                package = expected.write(root / "source", root / "state")
                first = build(package, root / "first.dra", root / "state", runtime)
                actual = read(
                    observe(first.output, root / "first-independent", runtime),
                    expected.id,
                    expected.name,
                ).sources
                self.assertEqual(actual.texts, texts)
                raw_code = """
(setq matches 0)
(foreach item (axlDBGetDesign)->text
 (when (rexMatchp "^ByteCarrier" item->text)
  (setq port (outfile "content.bin"))
  (fprintf port "%s" item->text)
  (close port)
  (setq matches (plus matches 1))))
(unless (equal matches 1) (error "TEXT_RAW_WITNESS_MISSING"))
"""
                runtime.run(root / "raw-witness", raw_code, source=first.output)
                self.assertEqual((root / "raw-witness/content.bin").read_bytes(), raw)
                relocated = actual.write(root / "relocated/nested/source", root / "state")
                second = build(relocated, root / "second.dra", root / "state", runtime)
                result = read(
                    observe(second.output, root / "second-independent", runtime),
                    actual.id,
                    actual.name,
                ).sources
                self.assertEqual(verify(actual, result), ())
                self.assertEqual(octets(result.texts[0].value, result.texts[0].encoding), raw)
