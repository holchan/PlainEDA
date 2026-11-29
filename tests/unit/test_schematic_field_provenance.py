"""Existing Page reads identify the authored instance field writer."""

import io
import json
import shutil
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from plaineda.application import Context, registry
from plaineda.cli import main
from plaineda.core.composition import field_path
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, load, sequence, table
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.schematic.engine import load as load_schematic
from plaineda.schematic.model import symbol_for
from tests.support import temporary_directory


def write(path, value):
    path.write_text(dumps(table(freeze(value))), encoding="utf-8")


def symbol(name):
    return {
        "schema": "plaineda/symbol/1",
        "id": "part",
        "name": name,
        "units": [{"schema": "plaineda/symbol-unit/1", "id": "main"}],
        "properties": {"owner": name},
    }


def package(root, relation="file", reverse=False, selector='reference="U1"', field="at"):
    rows = [
        {
            "reference": reference,
            "definition": "part",
            "unit": "main",
            "at": [x, 0],
            "rotation": 0,
            "mirror": False,
            "properties": {"note": reference},
        }
        for reference, x in (("U2", 2), ("U1", 1))
    ]
    if reverse:
        rows.reverse()
    base = {
        "schema": "plaineda/schematic-page/1",
        "id": "page",
        "name": "Page",
        "symbols": [symbol("Part")],
        "instances": rows,
    }
    write(root / "base.toml", base)
    index = next(i for i, row in enumerate(rows) if row["reference"] == "U1")
    if selector == "index":
        selector = 'reference="U1"'
    query = f"instances[{selector}].{field}"
    values = {"at": [1, 0], "rotation": 0, "mirror": False, "properties.note": "U1"}
    composition = {
        "schema": "plaineda/composition/1",
        "compose": [{"source": "base.toml"}, {"set": {query: values[field]}}],
    }
    write(root / "page.toml", composition)
    declaration = composition if relation == "inline" else {relation: "page.toml"}
    write(
        root / "schematic.toml",
        {
            "schema": "plaineda/schematic/1",
            "id": "design",
            "name": "Design",
            "symbols": [symbol("Part")],
            "pages": [declaration],
            "scenes": [{"name": "main", "pages": ["page"]}],
            "occurrence_overrides": [
                {"path": ["page", "U1"], "properties": {"note": "occurrence"}}
            ],
        },
    )
    return index, query


class SchematicFieldProvenanceTests(unittest.TestCase):
    def reading(self, source, query):
        selected = registry()
        loaded = selected.load(source, Context(EMPTY_RESOLVER))
        return loaded, selected.read(loaded, field_path(query))

    def test_equal_compose_writers_follow_actual_display_order(self):
        for relation in ("inline", "file", "ref"):
            for reverse in (False, True):
                for authored_selector in ('reference="U1"', "index"):
                    for field in ("at", "rotation", "mirror", "properties.note"):
                        with (
                            self.subTest(
                                relation=relation,
                                reverse=reverse,
                                selector=authored_selector,
                                field=field,
                            ),
                            temporary_directory() as root,
                        ):
                            index, authored = package(
                                root, relation, reverse, authored_selector, field
                            )
                            before = {p: p.read_bytes() for p in root.glob("*.toml")}
                            for selector in (f"index={index}", 'reference="U1"'):
                                loaded, reading = self.reading(
                                    root / "schematic.toml",
                                    f"pages[page].instances[{selector}].{field}",
                                )
                                references = [
                                    table(row).require("reference")
                                    for row in sequence(
                                        table(sequence(loaded.display.require("pages"))[0]).require(
                                            "instances"
                                        )
                                    )
                                ]
                                self.assertEqual(
                                    references, ["U1", "U2"] if reverse else ["U2", "U1"]
                                )
                                self.assertEqual(reading.origins[-1].category, "compose-edit")
                                self.assertEqual(
                                    Path(reading.origins[-1].source),
                                    root
                                    / ("schematic.toml" if relation == "inline" else "page.toml"),
                                )
                                self.assertEqual(reading.origins[-1].operation, 1)
                                self.assertEqual(reading.origins[-1].field, field_path(authored))
                            self.assertEqual({p: p.read_bytes() for p in before}, before)

    def test_standalone_public_why_and_force_edit_actual_owner(self):
        with temporary_directory() as root:
            index, authored = package(root)
            query = f"instances[index={index}].at"
            loaded, reading = self.reading(root / "page.toml", query)
            owner = Path(reading.origins[-1].source)
            self.assertEqual(owner, root / "page.toml")
            self.assertEqual(reading.origins[-1].category, "compose-edit")
            with redirect_stdout(io.StringIO()) as output:
                status = main(["why", str(root / "page.toml"), query, "--json"])
            result = json.loads(output.getvalue())
            self.assertEqual(status, 0, result)
            self.assertEqual(result["origins"][-1]["source"], str(owner))
            self.assertEqual(result["origins"][-1]["category"], "compose-edit")
            base_before = (root / "base.toml").read_bytes()
            document = load(owner)
            operations = list(sequence(document.require("compose")))
            ordinal = reading.origins[-1].operation
            self.assertEqual(ordinal, 1)
            operations[ordinal] = table(operations[ordinal]).with_field(
                "set", table(freeze({authored: [9, 7]}))
            )
            owner.write_text(
                dumps(document.with_field("compose", tuple(operations))), encoding="utf-8"
            )
            with self.assertRaises(PlainEDAError) as caught:
                registry().read(loaded, field_path(query))
            self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
            _, changed = self.reading(root / "page.toml", query)
            self.assertEqual(changed.value, (9, 7))
            _, sibling = self.reading(root / "page.toml", "instances[index=0].at")
            self.assertEqual(sibling.value, (2, 0))
            self.assertEqual((root / "base.toml").read_bytes(), base_before)

    def test_toml_only_relocation_shadow_and_existing_occurrence_surface(self):
        with temporary_directory() as root, temporary_directory() as moved:
            package(root)
            original, _ = self.reading(root / "schematic.toml", "pages[page].instances[index=1].at")
            model = load_schematic(root / "schematic.toml").value
            page = model.pages[0]
            self.assertEqual(
                symbol_for(page.instances[1], model.page_definitions(page)).name, "Part"
            )
            self.assertIs(
                symbol_for(page.instances[1], model.page_definitions(page)), model.symbols[0]
            )
            self.assertIsNot(page.symbols[0], model.symbols[0])
            for p in root.glob("*.toml"):
                shutil.copyfile(p, moved / p.name)
            relocated, selected = self.reading(
                moved / "schematic.toml", "pages[page].instances[index=1].at"
            )
            self.assertEqual(relocated.document, original.document)
            self.assertEqual(relocated.semantic, original.semantic)
            self.assertEqual(Path(selected.origins[-1].source), moved / "page.toml")
            for query, expected, source_name in (
                ("scenes[name=main].pages", ("page",), "schematic.toml"),
                (
                    "occurrence_overrides[index=0].properties.note",
                    "occurrence",
                    "schematic.toml",
                ),
                (
                    "pages[page].instances[index=1].properties.note",
                    "U1",
                    "base.toml",
                ),
                ("symbols[part].properties.owner", "Part", "schematic.toml"),
                (
                    "pages[page].symbols[part].properties.owner",
                    "Part",
                    "base.toml",
                ),
            ):
                _, reading = self.reading(moved / "schematic.toml", query)
                self.assertEqual(reading.value, expected)
                self.assertNotEqual(reading.origins[-1].category, "default/derived")
                self.assertEqual(Path(reading.origins[-1].source), moved / source_name)

    def test_nested_compose_filter_keeps_only_contributing_equal_writers(self):
        with temporary_directory() as root:
            index, _ = package(root)
            write(
                root / "nested.toml",
                {
                    "schema": "plaineda/composition/1",
                    "compose": [
                        {"source": "base.toml"},
                        {
                            "set": {
                                'instances[reference="U1"].at': [1, 0],
                                'instances[reference="U1"].properties.note': "U1",
                            }
                        },
                    ],
                },
            )
            write(
                root / "page.toml",
                {
                    "schema": "plaineda/composition/1",
                    "compose": [
                        {
                            "source": "nested.toml",
                            "include": [
                                "schema",
                                "id",
                                "name",
                                "symbols",
                                "instances",
                            ],
                            "exclude": ['instances[reference="U1"].at'],
                        },
                        {"set": {'instances[reference="U1"].at': [1, 0]}},
                    ],
                },
            )
            _, placement = self.reading(
                root / "schematic.toml", f"pages[page].instances[index={index}].at"
            )
            self.assertEqual(placement.value, (1, 0))
            self.assertEqual(placement.origins[-1].category, "compose-edit")
            self.assertEqual(Path(placement.origins[-1].source), root / "page.toml")
            self.assertEqual(placement.origins[-1].operation, 1)
            _, prop = self.reading(
                root / "schematic.toml", f"pages[page].instances[index={index}].properties.note"
            )
            self.assertEqual(prop.value, "U1")
            self.assertEqual(prop.origins[-1].category, "compose-edit")
            self.assertEqual(Path(prop.origins[-1].source), root / "nested.toml")
            self.assertEqual(prop.origins[-1].operation, 2)

    def test_every_captured_toml_mutation_refuses_read_and_explain(self):
        with temporary_directory() as root:
            package(root)
            for source in sorted(root.glob("*.toml")):
                loaded, _ = self.reading(
                    root / "schematic.toml", "pages[page].instances[index=1].at"
                )
                before = source.read_bytes()
                source.write_bytes(before + b"\n# changed after capture\n")
                try:
                    for action in (registry().read, registry().explain):
                        with self.assertRaises(PlainEDAError) as caught:
                            action(loaded, field_path("pages[page].instances[index=1].at"))
                        self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
                finally:
                    source.write_bytes(before)

    def test_untouched_and_omitted_fields_keep_existing_categories(self):
        with temporary_directory() as root:
            index, _ = package(root, "ref")
            for query, category, owner in (
                (
                    f"pages[page].instances[index={index}].properties.note",
                    "compose-source",
                    "base.toml",
                ),
                (f"pages[page].instances[index={index}].power_pins_visible", "default/derived", ""),
            ):
                _, reading = self.reading(root / "schematic.toml", query)
                self.assertEqual(reading.origins[-1].category, category)
                self.assertEqual(
                    Path(reading.origins[-1].source).name if owner else reading.origins[-1].source,
                    owner,
                )


if __name__ == "__main__":
    unittest.main()
