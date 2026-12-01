"""The public placement schema validates authored shape independently and offline."""

import copy
import io
import json
import shutil
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from jsonschema import Draft202012Validator
from referencing import Registry

from plaineda.cli import main
from plaineda.core.document import canonical_json, dumps, freeze, load, table
from tests.support import temporary_directory

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "docs/examples/analysis/thermal-power-map/board"
TAG = "plaineda/board-placement/1"


class BoardPlacementReferenceTests(unittest.TestCase):
    def invoke(self, *arguments):
        with redirect_stdout(io.StringIO()) as output:
            status = main(list(arguments))
        return status, json.loads(output.getvalue())

    def exported(self):
        status, schema = self.invoke(
            "reference", "board", "--schema", "placement", "--format", "json-schema"
        )
        self.assertEqual(status, 0, schema)
        Draft202012Validator.check_schema(schema)
        # An empty registry has no retrieval callback: nonlocal references fail.
        return schema, Draft202012Validator(schema, registry=Registry())

    def placement(self):
        return json.loads(canonical_json(load(EXAMPLE / "board.sources/placement.toml")))

    def test_export_accepts_shipped_and_empty_placement_with_only_reachable_definitions(self):
        schema, validator = self.exported()
        self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
        validator.validate(self.placement())
        validator.validate({"schema": TAG})
        self.assertEqual(schema, self.exported()[0])
        reached = set()

        def visit(value):
            if isinstance(value, dict):
                if "$ref" in value:
                    self.assertTrue(value["$ref"].startswith("#/$defs/"))
                    name = value["$ref"].removeprefix("#/$defs/")
                    name = name.replace("~1", "/").replace("~0", "~")
                    if name not in reached:
                        reached.add(name)
                        visit(schema["$defs"][name])
                for key, child in value.items():
                    if key != "$defs":
                        visit(child)
            elif isinstance(value, list):
                for child in value:
                    visit(child)

        visit(schema)
        self.assertEqual(reached, set(schema["$defs"]))
        status, typed = self.invoke("reference", "board", "--schema", "placement")
        self.assertEqual(status, 0, typed)
        for name, definition in {TAG: schema, **schema["$defs"]}.items():
            fields = typed["types"][name]["fields"]
            self.assertEqual(set(definition["properties"]), {field["name"] for field in fields})
            self.assertEqual(
                definition["required"], [field["name"] for field in fields if field["required"]]
            )
            self.assertIs(definition["additionalProperties"], False)

    def test_invalid_fields_have_independent_validator_locations(self):
        _, validator = self.exported()
        for key, value, keyword, location in (
            ("refdes", None, "required", ["components", 0]),
            ("footprint", None, "required", ["components", 0]),
            ("at", None, "required", ["components", 0]),
            ("at", [1], "minItems", ["components", 0, "at"]),
            ("at", [1, 2, 3], "maxItems", ["components", 0, "at"]),
            ("at", [1, "2"], "type", ["components", 0, "at", 1]),
            ("side", "TOP", "enum", ["components", 0, "side"]),
            ("unknown", True, "additionalProperties", ["components", 0]),
            ("pin_overrides", [{}], "required", ["components", 0, "pin_overrides", 0]),
            ("fixed", 1, "type", ["components", 0, "fixed"]),
        ):
            with self.subTest(field=key, value=value):
                document = self.placement()
                component = document["components"][0]
                if value is None:
                    component.pop(key)
                else:
                    component[key] = value
                errors = list(validator.iter_errors(document))
                self.assertEqual(len(errors), 1, errors)
                self.assertEqual(errors[0].validator, keyword)
                self.assertEqual(list(errors[0].absolute_path), location)
        for document, keyword in (({}, "required"), ({"schema": "wrong"}, "const")):
            errors = list(validator.iter_errors(document))
            self.assertEqual(len(errors), 1)
            self.assertEqual(errors[0].validator, keyword)
            self.assertEqual(list(errors[0].absolute_path), [] if not document else ["schema"])
        self.assertFalse(validator.is_valid({"schema": TAG, "unknown": True}))

    def test_all_placement_records_and_property_scalar_variants(self):
        _, validator = self.exported()
        document = self.placement()
        component = document["components"][0]
        component["pin_overrides"] = [{"pin": "1", "no_connect": True, "padstack": "LAND"}]
        for value in ("label", 1, 1.5, True):
            component["properties"] = [{"name": "USER", "value": value}]
            component["pin_overrides"][0]["properties"] = copy.deepcopy(component["properties"])
            validator.validate(document)
        document["modules"] = [
            {
                "name": "module",
                "definition": "module",
                "at": [0, 0],
                "side": "bottom",
                "net_bindings": [{"name": "group", "nets": ["GND"]}],
            }
        ]
        document["via_structures"] = [{"definition": "via", "at": [0, 0], "net": "GND"}]
        validator.validate(document)
        for path in (
            ["modules", 0],
            ["via_structures", 0],
            ["components", 0, "properties", 0],
            ["components", 0, "pin_overrides", 0],
            ["modules", 0, "net_bindings", 0],
        ):
            invalid = copy.deepcopy(document)
            target = invalid
            for part in path:
                target = target[part]
            target["unknown"] = True
            errors = list(validator.iter_errors(invalid))
            self.assertEqual(len(errors), 1)
            self.assertEqual(errors[0].validator, "additionalProperties")
            self.assertEqual(list(errors[0].absolute_path), path)

    def test_unresolved_footprint_shape_accepts_but_board_validation_refuses(self):
        _, validator = self.exported()
        document = self.placement()
        document["components"][0]["footprint"] = "unresolved-valid-footprint"
        validator.validate(document)
        with temporary_directory() as root:
            scratch = root / "board"
            shutil.copytree(EXAMPLE, scratch)
            status, reply = self.invoke("validate", str(scratch / "board.toml"), "--json")
            self.assertEqual(status, 0, reply)
            placement = scratch / "board.sources/placement.toml"
            placement.write_text(dumps(table(freeze(document))), encoding="utf-8")
            status, reply = self.invoke("validate", str(scratch / "board.toml"), "--json")
            self.assertEqual(status, 1, reply)
            self.assertEqual(reply["error"], "BOARD_DANGLING_FOOTPRINT_REFERENCE")
            self.assertEqual(reply["location"], "unresolved-valid-footprint")

    def test_existing_exports_and_explicit_format_refusals(self):
        status, typed = self.invoke("reference", "board", "--schema", "placement")
        self.assertEqual(status, 0, typed)
        self.assertEqual(typed["type_graph_format"], "plaineda/type-reference/1")
        self.assertEqual(
            (0, typed),
            self.invoke("reference", "board", "--schema", "placement", "--format", "typed"),
        )
        status, footprint = self.invoke("reference", "footprint", "--schema", "footprint")
        self.assertEqual(status, 0, footprint)
        Draft202012Validator.check_schema(footprint)
        self.assertEqual(
            (0, footprint),
            self.invoke(
                "reference", "footprint", "--schema", "footprint", "--format", "json-schema"
            ),
        )
        self.assertEqual(
            self.exported()[0],
            self.invoke("reference", "board", "--schema", TAG, "--format", "json-schema")[1],
        )
        for arguments in (
            ("board", "--format", "json-schema"),
            ("board", "--blank", "placement", "--format", "json-schema"),
            ("board", "--schema", "board", "--format", "json-schema"),
            ("symbol", "--schema", "symbol", "--format", "json-schema"),
            ("footprint", "--schema", "footprint", "--format", "typed"),
        ):
            with self.subTest(arguments=arguments):
                status, reply = self.invoke("reference", *arguments, "--json")
                self.assertEqual(status, 1, reply)
                self.assertEqual(reply["error"], "INVALID_REFERENCE_REQUEST")
