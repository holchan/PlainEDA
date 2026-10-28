"""Compare the controlled runtime evaluator with the independent Draft 2020-12 validator."""

import sys
import tomllib
import unittest
from copy import deepcopy
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from jsonschema import Draft202012Validator

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import canonical_json, freeze, read_json, table
from plaineda.footprint.schema import _check_schema, _errors, schemas, validate


class SchemaCodecTests(unittest.TestCase):
    def test_examples_and_mutations_agree_with_independent_validator(self):
        validators = {
            tag: Draft202012Validator(__import__("json").loads(canonical_json(schema)))
            for tag, schema in schemas()
        }
        count = 0
        paths = [
            path
            for section in ("footprint", "composition")
            for path in (ROOT / "docs/examples" / section).rglob("*.toml")
        ]
        for path in paths:
            original = tomllib.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
            tag = original["schema"]
            candidates = [original, {**original, "unknown_required_state": 1}]
            for key in original:
                candidates.append({name: value for name, value in original.items() if name != key})
                if key != "schema":
                    candidates.extend(
                        {**original, key: value} for value in (False, True, "", 0, -1, [], {})
                    )
            for value in candidates:
                count += 1
                with self.subTest(file=path.relative_to(ROOT), value=value):
                    expected = validators[tag].is_valid(value)
                    try:
                        validate(table(freeze(value)))
                        actual = True
                    except PlainEDAError:
                        actual = False
                    self.assertEqual(actual, expected)
        self.assertGreater(count, 300)

    def test_conditional_pad_shape_constraints_match(self):
        original = tomllib.loads(
            (
                ROOT
                / "docs/examples/footprint/smd-pair/footprint.sources/padstacks/SMD_1_0x1_2.toml"
            ).read_text(encoding="utf-8")
        )
        schema = next(schema for tag, schema in schemas() if tag == original["schema"])
        validator = Draft202012Validator(__import__("json").loads(canonical_json(schema)))
        for shape in ("CIRCLE", "RECTANGLE", "NULL", "UNKNOWN"):
            for dimensions in (
                {},
                {"diameter": 1},
                {"width": 1, "height": 2},
                {"diameter": 1, "width": 1},
            ):
                value = deepcopy(original)
                value["pads"] = [
                    {
                        "selector": "TOP",
                        "category": "REGULAR",
                        "shape": shape,
                        "offset_x": 0,
                        "offset_y": 0,
                        **dimensions,
                    }
                ]
                with self.subTest(shape=shape, dimensions=dimensions):
                    try:
                        validate(table(freeze(value)))
                        actual = True
                    except PlainEDAError:
                        actual = False
                    self.assertEqual(actual, validator.is_valid(value))

    def test_new_schema_keywords_cannot_silently_weaken_runtime_validation(self):
        with self.assertRaises(PlainEDAError):
            _check_schema(read_json('{"type":"object","$ref":"other.schema.json"}'))

    def test_layer_names_agree_with_independent_validator(self):
        schema = next(value for tag, value in schemas() if tag == "plaineda/footprint-parameters/1")
        validator = Draft202012Validator(__import__("json").loads(canonical_json(schema)))
        for name in ("BOARD GEOMETRY/OUTLINE", "PACKAGE GEOMETRY/ALPHA", "BAD", "/TOP", "A/B/C"):
            document = {
                "schema": "plaineda/footprint-parameters/1",
                "display": {"layers": {name: {"color": 0, "visible": False}}},
                "text_blocks": [],
            }
            with self.subTest(name=name):
                actual = not _errors(table(freeze(document)), schema, "")
                self.assertEqual(actual, validator.is_valid(document))
                self.assertEqual(
                    actual, name in {"BOARD GEOMETRY/OUTLINE", "PACKAGE GEOMETRY/ALPHA"}
                )
        with self.assertRaises(PlainEDAError):
            _check_schema(read_json('{"propertyNames":{"unsupported":true}}'))


if __name__ == "__main__":
    unittest.main()
