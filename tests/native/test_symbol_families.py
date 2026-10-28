"""Footprint symbol families rebuild from relocated text without native seeds."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId
from plaineda.footprint.artwork import Artwork, Entity, Kind, Line, Point
from plaineda.footprint.artwork import Path as Curve
from plaineda.native.allegro.build import build
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import verify
from plaineda.native.allegro.source_reader import read
from tests.fixtures.pad_masters import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeSymbolFamilyTests(unittest.TestCase):
    def test_all_symbol_families_have_independent_two_generation_reopens(self):
        runtime = Runtime.discover(timeout=120)
        for family in ("PACKAGE", "SHAPE", "FLASH", "MECHANICAL", "FORMAT"):
            with self.subTest(family=family):
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                print(f"Symbol family {family} evidence: {root}", flush=True)
                authored = sources()
                layer = (
                    "ETCH/TOP" if family in {"SHAPE", "FLASH"} else "PACKAGE GEOMETRY/ASSEMBLY_TOP"
                )
                artwork = Artwork(
                    layer,
                    authored.units,
                    (
                        Entity(
                            EntityId("entity:family"),
                            Kind.LINE,
                            layer,
                            Curve((Line(Point(D(0), D(0)), Point(D(1), D(1))),)),
                            D("0.1"),
                        ),
                    ),
                    layer,
                )
                authored = replace(
                    authored,
                    id=EntityId(f"footprint:{family.lower()}"),
                    name=family.title(),
                    design=authored.design.with_field("design_type", family),
                    padstacks=(),
                    masters=(),
                    artworks=(artwork,),
                )
                package = authored.write(root / "sources", root / "state")
                fingerprint = content_digest(package.root)
                first = build(package, root / "first.dra", root / "state", runtime)
                observed = observe(first.output, root / "first-independent", runtime)
                self.assertEqual(observed.design_type, ("SYMBOL", family))
                extracted = read(observed, authored.id, authored.name).sources
                self.assertEqual(extracted.design.require("design_type"), family)
                self.assertEqual(extracted.artworks, authored.artworks)
                relocated = extracted.write(root / "relocated/sources", root / "state")
                second = build(relocated, root / "second.dra", root / "state", runtime)
                after = read(
                    observe(second.output, root / "second-independent", runtime),
                    authored.id,
                    authored.name,
                ).sources
                self.assertEqual(verify(extracted, after), ())
                self.assertEqual(content_digest(package.root), fingerprint)
