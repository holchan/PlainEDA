"""Symbol selectors bind exact declarations across representations and owners."""

import shutil
import unittest
from dataclasses import replace
from decimal import getcontext
from pathlib import Path

from plaineda.commands.refactor import prepare
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, table
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.native.capture.mapping import cells
from plaineda.schematic.engine import load as load_schematic
from plaineda.symbol.engine import load as load_symbol
from plaineda.symbol.engine import load_collection
from tests.support import temporary_directory


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dumps(table(freeze(value))), encoding="utf8", newline="\n")


def tree(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*.toml")}


def unit(identity="A", convert=False):
    return {
        "schema": "plaineda/symbol-unit/1",
        "id": identity,
        "convert": convert,
        "value": "A input part",
        "pins": [
            {"id": "input", "name": "input", "position": 1, "start": [10, 0], "hotspot": [0, 0]},
            {"id": "other", "name": "input", "position": 2, "start": [10, 10], "hotspot": [0, 10]},
        ],
    }


def symbol(identity="part", units=None):
    return {
        "schema": "plaineda/symbol/1",
        "id": identity,
        "name": identity,
        "units": units if units is not None else [unit()],
        "properties": {"literal": "A input part"},
        "mappings": [
            {
                "unit": "A",
                "designator": "A",
                "numbers": [{"position": 1, "number": "input"}, {"position": 2, "number": "2"}],
            }
        ]
        + (
            [
                {
                    "unit": "B",
                    "designator": "B",
                    "numbers": [{"position": 1, "number": "3"}, {"position": 2, "number": "4"}],
                }
            ]
            if units is not None and len(units) > 1
            else []
        ),
    }


class SymbolSelectorRefactorTests(unittest.TestCase):
    def setUp(self):
        getcontext().clear_flags()

    def test_convert_primary_binds_normal_aliases_mapping_and_selected_consumers(self):
        for kind in ("file", "ref"):
            for primary_alias in (False, True):
                with (
                    self.subTest(kind=kind, primary_alias=primary_alias),
                    temporary_directory() as root,
                ):
                    write(root / "normal.toml", unit())
                    write(root / "convert.toml", unit(convert=True))
                    write(root / "normal-alias.toml", {kind: "normal.toml", "id": "A"})
                    write(root / "convert-alias.toml", {"file": "convert.toml", "id": "A"})
                    write(root / "convert-outer.toml", {"file": "convert-alias.toml", "id": "A"})
                    owner = root / "symbol.toml"
                    write(
                        owner,
                        symbol(
                            units=[
                                {
                                    "file": "normal-alias.toml",
                                    "id": "A",
                                    "convert_file": "convert-outer.toml",
                                },
                                unit("B"),
                            ]
                        ),
                    )
                    design = root / "page.toml"
                    write(
                        design,
                        {
                            "schema": "plaineda/schematic-page/1",
                            "id": "page",
                            "name": "Page",
                            "symbols": [{"ref": "symbol.toml", "id": "part"}],
                            "instances": [
                                {
                                    "reference": "U1",
                                    "definition": "part",
                                    "unit": "A",
                                    "view": "convert",
                                    "at": [0, 0],
                                }
                            ],
                        },
                    )
                    original = load_symbol(owner).value
                    before = tree(root)
                    primary = root / ("convert-outer.toml" if primary_alias else "convert.toml")
                    within = (
                        (owner, design, root / "normal.toml") if kind == "ref" else (owner, design)
                    )
                    plan, validate = prepare(
                        primary, "unit", "A", "C", EMPTY_RESOLVER, within=within
                    )
                    self.assertEqual(tree(root), before)
                    expected_fields = {
                        ("normal.toml", "id"),
                        ("convert.toml", "id"),
                        ("normal-alias.toml", "id"),
                        ("convert-alias.toml", "id"),
                        ("convert-outer.toml", "id"),
                        ("symbol.toml", "units.0.id"),
                        ("symbol.toml", "mappings.0.unit"),
                        ("page.toml", "instances.0.unit"),
                    }
                    self.assertEqual(
                        {(c.location.file.name, c.location.label) for c in plan.changes},
                        expected_fields,
                    )
                    plan.validate(validate, root / "state")
                    self.assertEqual(tree(root), before)
                    plan.apply(root / "state", validate)
                    expected = replace(
                        original,
                        units=(replace(original.units[0], id="C"), original.units[1]),
                        mappings=(replace(original.mappings[0], unit="C"), *original.mappings[1:]),
                    )
                    self.assertEqual(load_symbol(owner).value, expected)
                    self.assertEqual(load_schematic(design).value.pages[0].instances[0].unit, "C")
                    for name, content in before.items():
                        expected_text = content.decode()
                        for filename, field in expected_fields:
                            if str(name) == filename:
                                if field == "id":
                                    expected_text = expected_text.replace('id = "A"', 'id = "C"')
                                elif field.endswith("unit"):
                                    expected_text = expected_text.replace(
                                        'unit = "A"', 'unit = "C"'
                                    )
                                elif field == "units.0.id":
                                    expected_text = expected_text.replace('id = "A"', 'id = "C"', 1)
                        self.assertEqual((root / name).read_bytes(), expected_text.encode())
                    with temporary_directory() as relocated:
                        for name, content in tree(root).items():
                            destination = relocated / name
                            destination.parent.mkdir(parents=True, exist_ok=True)
                            destination.write_bytes(content)
                        self.assertEqual(load_symbol(relocated / owner.name).value, expected)
                        self.assertEqual(
                            load_schematic(relocated / design.name).value,
                            load_schematic(design).value,
                        )

    def test_view_local_pin_consumers_and_reused_cell_units_stay_separate(self):
        for view in ("normal", "convert"):
            with self.subTest(view=view), temporary_directory() as root:
                source = root / "design.toml"
                combined = {
                    "schema": "plaineda/symbol-unit/1",
                    "id": "A",
                    "views": [
                        {
                            k: v
                            for k, v in unit(convert=alternate).items()
                            if k not in {"schema", "id", "convert"}
                        }
                        | {"name": name}
                        for name, alternate in (("normal", False), ("convert", True))
                    ],
                }
                write(
                    source,
                    {
                        "schema": "plaineda/schematic/1",
                        "id": "design",
                        "name": "Design",
                        "pages": [
                            {
                                "schema": "plaineda/schematic-page/1",
                                "id": name,
                                "name": name,
                                "symbols": [symbol(units=[combined, unit("B")])],
                                "instances": [
                                    {
                                        "reference": "U1",
                                        "definition": "part",
                                        "unit": "A",
                                        "device": "A",
                                        "view": "normal",
                                        "at": [0, 0],
                                        "pins": [{"pin": "input", "name": "input"}],
                                    },
                                    {
                                        "reference": "U2",
                                        "definition": "part",
                                        "unit": "A",
                                        "device": "A",
                                        "view": "convert",
                                        "at": [50, 0],
                                        "pins": [{"pin": "input", "name": "input"}],
                                    },
                                ],
                            }
                            for name in ("local", "other")
                        ],
                        "occurrence_overrides": [
                            {
                                "path": ["local", reference + ".A"],
                                "pins": [{"pin": "input", "name": "input"}],
                            }
                            for reference in ("U1", "U2")
                        ],
                    },
                )
                original = load_schematic(source).value
                before = source.read_bytes()
                plan, validate = prepare(
                    source,
                    "pin",
                    "input",
                    "signal",
                    EMPTY_RESOLVER,
                    scope=f"design/local/part/A/{view}",
                )
                self.assertEqual(source.read_bytes(), before)
                selected = 0 if view == "normal" else 1
                self.assertEqual(
                    {c.location.path for c in plan.changes},
                    {
                        ("pages", 0, "symbols", 0, "units", 0, "views", selected, "pins", 0, "id"),
                        ("pages", 0, "instances", selected, "pins", 0, "pin"),
                        ("occurrence_overrides", selected, "pins", 0, "pin"),
                    },
                )
                plan.apply(root / "state", validate)
                changed = load_schematic(source).value
                self.assertEqual(changed.pages[1], original.pages[1])
                self.assertEqual(
                    changed.pages[0].symbols[0].units[1], original.pages[0].symbols[0].units[1]
                )
                self.assertEqual(
                    changed.pages[0].symbols[0].mappings, original.pages[0].symbols[0].mappings
                )
                self.assertEqual(
                    changed.pages[0].instances[1 - selected],
                    original.pages[0].instances[1 - selected],
                )
                self.assertEqual(
                    changed.pages[0].symbols[0].units[0].views[1 - selected],
                    original.pages[0].symbols[0].units[0].views[1 - selected],
                )
                self.assertEqual(source.read_text().count('"signal"'), 3)
                with temporary_directory() as relocated:
                    shutil.copyfile(source, relocated / source.name)
                    self.assertEqual(load_schematic(relocated / source.name).value, changed)

    def test_collection_inline_file_ref_and_rename_guards(self):
        for kind in ("inline", "file", "ref"):
            with self.subTest(kind=kind), temporary_directory() as root:
                leaf, alias, collection = (
                    root / "part.toml",
                    root / "alias.toml",
                    root / "collection.toml",
                )
                write(leaf, symbol())
                write(alias, {kind if kind != "inline" else "file": "part.toml", "id": "part"})
                selected = (
                    {"inline": symbol()}
                    if kind == "inline"
                    else {"file": "alias.toml", "id": "part"}
                )
                write(
                    collection,
                    {
                        "schema": "plaineda/collection/1",
                        "domain": "symbol",
                        "symbols": [selected, symbol("unrelated")],
                    },
                )
                before = tree(root)
                if kind == "ref":
                    with self.assertRaises(PlainEDAError) as caught:
                        prepare(collection, "symbol", "part", "new-part", EMPTY_RESOLVER)
                    self.assertEqual(caught.exception.diagnostic.code, "REFACTOR_SHARED_SOURCE")
                within = (leaf,) if kind == "ref" else ()
                plan, validate = prepare(
                    collection, "symbol", "part", "new-part", EMPTY_RESOLVER, within=within
                )
                self.assertEqual(tree(root), before)
                plan.apply(root / "state", validate)
                self.assertEqual(load_collection(collection).value.symbols[0].id, "new-part")
                self.assertEqual(load_collection(collection).value.symbols[1].id, "unrelated")
                if kind == "inline":
                    self.assertEqual(leaf.read_bytes(), before[Path("part.toml")])
                    self.assertEqual(alias.read_bytes(), before[Path("alias.toml")])
                applied = tree(root)
                for key_kind, old, new, scope, diagnostic in (
                    ("unit", "A", "B", "", "REFACTOR_KEY_AMBIGUOUS"),
                    ("symbol", "new-part", "unrelated", "collection", "REFACTOR_KEY_COLLISION"),
                    ("pin", "missing", "new", "", "REFACTOR_KEY_NOT_FOUND"),
                ):
                    with self.assertRaises(PlainEDAError) as caught:
                        prepare(
                            collection,
                            key_kind,
                            old,
                            new,
                            EMPTY_RESOLVER,
                            within=within,
                            scope=scope,
                        )
                    self.assertEqual(caught.exception.diagnostic.code, diagnostic)
                    self.assertEqual(tree(root), applied)

    def test_selected_sections_in_one_physical_file_and_compose_fail_closed(self):
        with temporary_directory() as root:
            owner, shared = root / "symbol.toml", root / "shared.toml"
            write(
                shared,
                {
                    "schema": "plaineda/collection/1",
                    "id": "container",
                    "domain": "symbol",
                    "symbols": [symbol("left"), symbol("right")],
                },
            )
            collection = root / "collection.toml"
            write(
                collection,
                {
                    "schema": "plaineda/collection/1",
                    "domain": "symbol",
                    "symbols": [
                        {"ref": "shared.toml", "id": "container", "section": f"symbols[{name}]"}
                        for name in ("left", "right")
                    ],
                },
            )
            self.assertEqual(
                [s.id for s in load_collection(collection).value.symbols], ["left", "right"]
            )
            before = tree(root)
            with self.assertRaises(PlainEDAError) as caught:
                prepare(collection, "symbol", "left", "renamed", EMPTY_RESOLVER, within=(shared,))
            self.assertEqual(caught.exception.diagnostic.code, "REFACTOR_SECTION_UNSUPPORTED")
            self.assertEqual(tree(root), before)
            write(root / "unit.toml", unit())
            write(owner, symbol(units=[{"compose": [{"source": "unit.toml"}]}]))
            load_symbol(owner)
            before = tree(root)
            with self.assertRaises(PlainEDAError) as caught:
                prepare(owner, "unit", "A", "C", EMPTY_RESOLVER, within=(root / "unit.toml",))
            self.assertEqual(caught.exception.diagnostic.code, "REFACTOR_COMPOSITION_UNSUPPORTED")
            self.assertEqual(tree(root), before)

    def test_reused_native_cell_does_not_merge_unit_keys_or_device_mappings(self):
        with temporary_directory() as root:
            owner = root / "symbol.toml"
            document = symbol(units=[unit(), unit("B")])
            document["mappings"].append(
                {
                    "unit": "A",
                    "designator": "A2",
                    "numbers": [{"position": 1, "number": "5"}, {"position": 2, "number": "6"}],
                }
            )
            write(owner, document)
            original = load_symbol(owner).value
            self.assertEqual(len(cells(original)), 1)
            plan, validate = prepare(owner, "unit", "A", "C", EMPTY_RESOLVER)
            self.assertEqual(
                {c.location.path for c in plan.changes},
                {("units", 0, "id"), ("mappings", 0, "unit"), ("mappings", 2, "unit")},
            )
            plan.apply(root / "state", validate)
            changed = load_symbol(owner).value
            expected = replace(
                original,
                units=(replace(original.units[0], id="C"), original.units[1]),
                mappings=tuple(
                    replace(m, unit="C") if m.unit == "A" else m for m in original.mappings
                ),
            )
            self.assertEqual(changed, expected)
            self.assertEqual(len(cells(changed)), 1)
            before = owner.read_bytes()
            with self.assertRaises(PlainEDAError) as caught:
                prepare(owner, "unit", "C", "B", EMPTY_RESOLVER)
            self.assertEqual(caught.exception.diagnostic.code, "REFACTOR_KEY_COLLISION")
            self.assertEqual(owner.read_bytes(), before)
