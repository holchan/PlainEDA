"""Schematic defaults reject invalid slot declarations before native planning."""

import sys
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps
from plaineda.schematic.engine import load, write_source
from plaineda.schematic.model import Page, Schematic, data, from_data
from plaineda.symbol.model import Font, font_data


class SchematicDefaultsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.value = Schematic("demo", "Demo", (Page("page", "Page"),))

    def invalid_defaults(self) -> tuple[tuple[str, Table, str], ...]:
        cases = [("unknown default", Table((("unknown", True),)), "UNKNOWN_AUTHORED_FIELD")]
        for field, payload, indices in (
            ("fonts", ("style", Table()), (2, 2)),
            ("fonts", ("style", Table()), (-1,)),
            ("fonts", ("style", Table()), (24,)),
            ("field_mappings", ("value", "RefDes"), (2, 2)),
            ("field_mappings", ("value", "RefDes"), (0,)),
            ("field_mappings", ("value", "RefDes"), (9,)),
        ):
            rows = tuple(Table((("index", index), payload)) for index in indices)
            cases.append(
                (f"{field} {indices}", Table(((field, rows),)), "INVALID_DEFAULT_OVERRIDE")
            )
        return tuple(cases)

    def test_model_rejects_invalid_defaults(self) -> None:
        for label, defaults, code in self.invalid_defaults():
            with self.subTest(case=label):
                with self.assertRaises(PlainEDAError) as caught:
                    replace(self.value, defaults=defaults)
                self.assertEqual(caught.exception.diagnostic.code, code)

    def test_source_decoder_rejects_invalid_defaults(self) -> None:
        for label, defaults, code in self.invalid_defaults():
            document = data(self.value).with_field("defaults", defaults)
            with self.subTest(case=label):
                with self.assertRaises(PlainEDAError) as caught:
                    from_data(document)
                self.assertEqual(caught.exception.diagnostic.code, code)

    def test_source_loader_rejects_invalid_defaults(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "schematic.toml"
            for label, defaults, code in self.invalid_defaults():
                path.write_text(
                    dumps(data(self.value).with_field("defaults", defaults)), encoding="utf-8"
                )
                with self.subTest(case=label):
                    with self.assertRaises(PlainEDAError) as caught:
                        load(path)
                    self.assertEqual(caught.exception.diagnostic.code, code)

    def test_valid_sparse_defaults_remain_authored_through_source_roundtrip(self) -> None:
        defaults = Table(
            (
                ("drawn_primitive", False),
                (
                    "field_mappings",
                    tuple(
                        Table((("index", index), ("value", value)))
                        for index, value in ((1, ""), (8, "Part Reference"))
                    ),
                ),
                (
                    "fonts",
                    tuple(
                        Table((("index", index), ("style", font_data(Font(height=height)))))
                        for index, height in ((0, 8), (23, -13))
                    ),
                ),
                ("page", Table((("PinToPin", 125),))),
                ("placed_primitive", True),
            )
        )
        for pages in ((Page("page", "Page"),), (Page("a", "A"), Page("b", "B"))):
            value = replace(self.value, pages=pages, defaults=defaults)
            self.assertEqual(data(from_data(data(value))), data(value))
            with self.subTest(pages=len(pages)), TemporaryDirectory() as directory:
                path = write_source(value, Path(directory) / "schematic.toml")
                observed = load(path).value
                self.assertEqual(observed.defaults, defaults)
                first = path.read_text(encoding="utf-8")
                write_source(observed, path)
                self.assertEqual(path.read_text(encoding="utf-8"), first)
                self.assertEqual(load(path).value, observed)


if __name__ == "__main__":
    unittest.main()
