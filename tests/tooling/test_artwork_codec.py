"""An independent TOML parser must see editable geometry without hidden transport data."""

import sys
import tomllib
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from plaineda.core.document import dumps, freeze, table
from plaineda.footprint.artwork_io import read, source_data, write
from tests.support import temporary_directory


class ArtworkInteroperabilityTests(unittest.TestCase):
    def test_independent_text_rewrite_preserves_every_explicit_field(self):
        original = read(ROOT / "tests/fixtures/max/artwork.toml")
        with temporary_directory() as folder:
            path = folder / "geometry.toml"
            write(path, original)
            decoded = tomllib.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
            self.assertEqual(table(freeze(decoded)), source_data(original))
            path.write_text(dumps(table(freeze(decoded))), encoding="utf-8")
            self.assertEqual(source_data(read(path)), source_data(original))


if __name__ == "__main__":
    unittest.main()
