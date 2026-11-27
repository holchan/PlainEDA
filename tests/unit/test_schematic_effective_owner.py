"""Semantic renames preserve effective selectors and explicit source owners."""

import copy
import unittest
from decimal import getcontext
from pathlib import Path
from tempfile import TemporaryDirectory

from plaineda.commands.refactor import prepare
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, freeze, table
from plaineda.core.document import load as read
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.schematic.engine import load
from plaineda.schematic.model import contents_for, symbol_for


def write(path, value):
    path.write_text(dumps(table(freeze(value))), encoding="utf8")


def symbol():
    return {
        "schema": "plaineda/symbol/1",
        "id": "part",
        "name": "Part",
        "units": [
            {
                "schema": "plaineda/symbol-unit/1",
                "id": "A",
                "pins": [
                    {
                        "id": "input",
                        "name": "literal",
                        "position": 1,
                        "start": [0, 0],
                        "hotspot": [0, 0],
                    }
                ],
            }
        ],
        "properties": {"literal": "part A input"},
    }


def instance(reference, definition):
    return {
        "reference": reference,
        "definition": definition,
        "unit": "A",
        "at": [0, 0],
        "pins": [{"pin": "input", "name": "input"}],
    }


def design():
    return {
        "schema": "plaineda/schematic/1",
        "id": "design",
        "name": "Design",
        "symbols": [symbol()],
        "pages": [
            {
                "schema": "plaineda/schematic-page/1",
                "id": "page",
                "name": "Page",
                "symbols": [symbol()],
                "instances": [instance("U1", "part")],
            },
            {
                "schema": "plaineda/schematic-page/1",
                "id": "sibling",
                "name": "Sibling",
                "instances": [instance("U2", "part")],
            },
        ],
        "occurrence_overrides": [
            {"path": ["page", "U1"], "pins": [{"pin": "input", "name": "input"}]}
        ],
    }


def differences(before, after, path=()):
    if isinstance(before, Table) and isinstance(after, Table):
        left, right = dict(before.entries), dict(after.entries)
        return set().union(
            *(
                differences(left.get(k), right.get(k), (*path, k))
                for k in left.keys() | right.keys()
            )
        )
    if isinstance(before, tuple) and isinstance(after, tuple) and len(before) == len(after):
        return set().union(
            *(
                differences(a, b, (*path, i))
                for i, (a, b) in enumerate(zip(before, after, strict=True))
            )
        )
    return {path} if before != after else set()


class EffectiveOwnerTests(unittest.TestCase):
    def setUp(self):
        getcontext().clear_flags()

    def apply_checked(self, root, primary, kind, old, new, **options):
        before = {p: p.read_bytes() for p in root.glob("*.toml")}
        documents = {p: read(p) for p in before}
        plan, validate = prepare(primary, kind, old, new, EMPTY_RESOLVER, **options)
        self.assertEqual({p: p.read_bytes() for p in before}, before)
        plan.validate(validate, root / "state")
        self.assertEqual({p: p.read_bytes() for p in before}, before)
        plan.apply(root / "state", validate)
        actual = {(p, field) for p in before for field in differences(documents[p], read(p))}
        self.assertEqual(actual, {(c.location.file, c.location.path) for c in plan.changes})
        value = load(root / "design.toml").value
        with TemporaryDirectory() as moved:
            destination = Path(moved)
            for p in before:
                (destination / p.name).write_bytes(p.read_bytes())
                self.assertEqual(dumps(read(p)), dumps(read(destination / p.name)))
            self.assertEqual(load(destination / "design.toml").value, value)
        return plan, value

    def test_root_and_local_declaration_renames_preserve_string_owner(self):
        for scope in ("design", "design/page"):
            with self.subTest(scope=scope), TemporaryDirectory() as directory:
                root = Path(directory)
                source = root / "design.toml"
                doc = design()
                write(source, doc)
                before = load(source).value
                page = before.pages[0]
                self.assertIs(
                    symbol_for(page.instances[0], before.page_definitions(page)), before.symbols[0]
                )
                plan, _ = self.apply_checked(root, source, "symbol", "part", "renamed", scope=scope)
                expected = {("pages", 0, "symbols", 0, "id")}
                if scope == "design":
                    expected = {
                        ("symbols", 0, "id"),
                        ("pages", 0, "instances", 0, "definition"),
                        ("pages", 1, "instances", 0, "definition"),
                    }
                    doc["symbols"][0]["id"] = "renamed"
                    for p in doc["pages"]:
                        p["instances"][0]["definition"] = "renamed"
                else:
                    doc["pages"][0]["symbols"][0]["id"] = "renamed"
                self.assertEqual({c.location.path for c in plan.changes}, expected)
                doc["pages"][0]["symbols"][0]["name"] = "Local mutation"
                write(source, doc)
                changed = load(source).value
                page = changed.pages[0]
                self.assertIs(
                    symbol_for(page.instances[0], changed.page_definitions(page)),
                    changed.symbols[0],
                )

    def test_explicit_relationship_retains_distinct_authored_owner(self):
        for relationship in ("file", "ref"):
            for selected_owner in ("root", "local", "explicit"):
                with (
                    self.subTest(relationship=relationship, owner=selected_owner),
                    TemporaryDirectory() as directory,
                ):
                    root = Path(directory)
                    source = root / "design.toml"
                    for name in ("root", "local", "explicit"):
                        write(root / (name + ".toml"), symbol())
                    doc = design()
                    doc["symbols"] = [{"file": "root.toml", "id": "part"}]
                    doc["pages"][0]["symbols"] = [{"file": "local.toml", "id": "part"}]
                    doc["pages"][0]["instances"].append(
                        instance("U3", {relationship: "explicit.toml", "id": "part"})
                    )
                    write(source, doc)
                    untouched = copy.deepcopy(doc)
                    plan, _ = self.apply_checked(
                        root,
                        root / (selected_owner + ".toml"),
                        "symbol",
                        "part",
                        "renamed",
                        within=(source,),
                    )
                    expected = {(selected_owner + ".toml", ("id",))}
                    if selected_owner == "root":
                        expected |= {
                            ("design.toml", ("symbols", 0, "id")),
                            ("design.toml", ("pages", 0, "instances", 0, "definition")),
                            ("design.toml", ("pages", 1, "instances", 0, "definition")),
                        }
                    elif selected_owner == "local":
                        expected.add(("design.toml", ("pages", 0, "symbols", 0, "id")))
                    else:
                        expected.add(
                            ("design.toml", ("pages", 0, "instances", 1, "definition", "id"))
                        )
                    self.assertEqual(
                        {(c.location.file.name, c.location.path) for c in plan.changes},
                        expected,
                    )
                    self.assertEqual(
                        read(source)
                        .require("pages")[0]
                        .require("instances")[1]
                        .require("definition")
                        .require(relationship),
                        untouched["pages"][0]["instances"][1]["definition"][relationship],
                    )

    def test_unit_and_pin_consumers_follow_root_scope_and_guards(self):
        for kind, old, new in (
            ("unit", "A", "B"),
            ("pin", "input", "signal"),
        ):
            for owner in ("design", "design/page"):
                with self.subTest(kind=kind, owner=owner), TemporaryDirectory() as directory:
                    root = Path(directory)
                    source = root / "design.toml"
                    doc = design()
                    for name in ("root", "local"):
                        write(root / (name + ".toml"), symbol())
                    doc["symbols"] = [{"file": "root.toml", "id": "part"}]
                    doc["pages"][0]["symbols"] = [{"file": "local.toml", "id": "part"}]
                    write(source, doc)
                    selected = root / ("root.toml" if owner == "design" else "local.toml")
                    before = {p: p.read_bytes() for p in root.glob("*.toml")}
                    with self.assertRaises(PlainEDAError) as failure:
                        prepare(selected, kind, old, new, EMPTY_RESOLVER, within=(source,))
                    self.assertEqual(failure.exception.diagnostic.code, "REFERENCE_AMBIGUOUS")
                    self.assertEqual({p: p.read_bytes() for p in before}, before)
                    self.apply_checked(
                        root, root / "local.toml", "symbol", "part", "private", within=(source,)
                    )
                    plan, value = self.apply_checked(
                        root, selected, kind, old, new, within=(source,)
                    )
                    consumers = {c.location.path for c in plan.changes if c.location.file == source}
                    expected = set()
                    if owner == "design":
                        if kind == "unit":
                            expected = {
                                ("pages", 0, "instances", 0, "unit"),
                                ("pages", 1, "instances", 0, "unit"),
                            }
                        else:
                            expected = {
                                ("pages", 0, "instances", 0, "pins", 0, "pin"),
                                ("pages", 1, "instances", 0, "pins", 0, "pin"),
                                ("occurrence_overrides", 0, "pins", 0, "pin"),
                            }
                    self.assertEqual(consumers, expected)
                    self.assertEqual(value.pages[0].instances[0].pins[0].name, "input")

    def test_inherited_contents_and_scene_rename_remain_sparse(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "design.toml"
            doc = design()
            doc.pop("occurrence_overrides")
            for sym in (doc["symbols"][0], doc["pages"][0]["symbols"][0]):
                sym["units"][0]["contents"] = "child"
            doc["pages"][1]["instances"] = []
            doc["scenes"] = [
                {"name": "main", "pages": ["page"]},
                {"name": "child", "pages": ["sibling"]},
            ]
            for name, sym in (
                ("root", doc["symbols"][0]),
                ("local", doc["pages"][0]["symbols"][0]),
            ):
                write(root / (name + ".toml"), sym)
            doc["symbols"] = [{"file": "root.toml", "id": "part"}]
            doc["pages"][0]["symbols"] = [{"file": "local.toml", "id": "part"}]
            write(source, doc)
            self.apply_checked(root, source, "symbol", "part", "renamed", scope="design")
            plan, value = self.apply_checked(root, source, "scene", "child", "nested")
            self.assertEqual(
                {c.location.path for c in plan.changes},
                {
                    ("units", 0, "contents"),
                    ("scenes", 1, "name"),
                },
            )
            page = value.pages[0]
            self.assertEqual(
                contents_for(page.instances[0], value.page_definitions(page)), "nested"
            )
            self.assertIsNone(
                read(source).require("pages")[0].require("instances")[0].get("contents")
            )

    def test_explicit_unit_and_pin_consumers_remain_source_local(self):
        for kind, old, new in (("unit", "A", "B"), ("pin", "input", "signal")):
            with self.subTest(kind=kind), TemporaryDirectory() as directory:
                root = Path(directory)
                source = root / "design.toml"
                explicit = root / "explicit.toml"
                write(explicit, symbol())
                doc = design()
                doc["pages"][0].pop("symbols")
                doc["pages"][0]["instances"].append(
                    instance("U3", {"file": "explicit.toml", "id": "part"})
                )
                doc["occurrence_overrides"].append(
                    {"path": ["page", "U3"], "pins": [{"pin": "input", "name": "input"}]}
                )
                write(source, doc)
                self.apply_checked(root, explicit, "symbol", "part", "private", within=(source,))
                plan, _ = self.apply_checked(root, explicit, kind, old, new, within=(source,))
                consumers = {c.location.path for c in plan.changes if c.location.file == source}
                expected = (
                    {("pages", 0, "instances", 1, "unit")}
                    if kind == "unit"
                    else {
                        ("pages", 0, "instances", 1, "pins", 0, "pin"),
                        ("occurrence_overrides", 1, "pins", 0, "pin"),
                    }
                )
                self.assertEqual(consumers, expected)

    def test_connection_strings_follow_root_and_explicit_sources_remain_local(self):
        for owner in ("design", "design/page"):
            with self.subTest(owner=owner), TemporaryDirectory() as directory:
                root = Path(directory)
                source = root / "design.toml"
                sym = symbol()
                sym["role"] = "bookmark"
                doc = design()
                doc["symbols"] = [copy.deepcopy(sym)]
                doc.pop("occurrence_overrides")
                for page in doc["pages"]:
                    page.pop("symbols", None)
                    page["instances"] = []
                doc["pages"][0]["connections"] = [
                    {"role": "bookmark", "name": "one", "definition": "part", "at": [0, 0]},
                    {"role": "bookmark", "name": "two", "definition": sym, "at": [10, 0]},
                ]
                write(source, doc)
                plan, _ = self.apply_checked(root, source, "symbol", "part", "renamed", scope=owner)
                expected = (
                    {("symbols", 0, "id"), ("pages", 0, "connections", 0, "definition")}
                    if owner == "design"
                    else {("pages", 0, "connections", 1, "definition", "id")}
                )
                self.assertEqual({c.location.path for c in plan.changes}, expected)

    def test_different_valued_duplicate_is_refused_before_rename(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "design.toml"
            doc = design()
            doc["pages"][0]["symbols"][0]["name"] = "Different"
            write(source, doc)
            before = source.read_bytes()
            with self.assertRaises(PlainEDAError) as failure:
                prepare(source, "symbol", "part", "renamed", EMPTY_RESOLVER, scope="design")
            self.assertEqual(failure.exception.diagnostic.code, "REFERENCE_AMBIGUOUS")
            self.assertEqual(source.read_bytes(), before)
