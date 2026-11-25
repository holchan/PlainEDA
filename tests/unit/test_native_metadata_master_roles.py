"""The native identity witness retains role-qualified Footprint master names."""

import sys
import unittest
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.footprint.contacts import NamedFigure, Padstack
from plaineda.footprint.package import read
from plaineda.native.allegro.metadata import Catalog
from tests.fixtures.pad_masters import sources
from tests.support import temporary_directory


class NativeMetadataMasterRoleTests(unittest.TestCase):
    def test_same_basename_roles_survive_public_source_and_catalog_roundtrip(self):
        authored = sources()
        shape, flash = authored.masters
        basename = "PDM_COMMON"
        pads = tuple(
            replace(pad, detail=NamedFigure(basename)) for pad in authored.padstacks[0].pads
        )
        shared_basename = replace(
            authored,
            masters=(replace(shape, name=basename), replace(flash, name=basename)),
            padstacks=(replace(authored.padstacks[0], pads=pads),),
        )

        with temporary_directory() as temporary:
            written = shared_basename.write(temporary / "source", temporary / "state")
            loaded = read(written.root)
            self.assertEqual(loaded.semantic_digest, written.semantic_digest)
            self.assertEqual(
                tuple(
                    master.artwork.entities[0].geometry.center for master in loaded.masters
                ),
                tuple(
                    master.artwork.entities[0].geometry.center
                    for master in shared_basename.masters
                ),
            )
            recipe = loaded.padstacks[0].document
            self.assertEqual(
                {(pad.shape, pad.detail.master) for pad in Padstack.read(recipe).pads},
                {("SHAPE", basename), ("FLASH", basename)},
            )
            catalog = Catalog.from_footprint(loaded)
            restored_catalog = Catalog.read(catalog.document())

        self.assertEqual(restored_catalog, catalog)
        self.assertEqual(
            {master.artwork.key for master in restored_catalog.masters},
            {"master:shape:pdm_common", "master:flash:pdm_common"},
        )


if __name__ == "__main__":
    unittest.main()
