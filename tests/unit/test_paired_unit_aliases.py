"""Paired Unit keys follow exact declarations through selected owners."""

import itertools
import unittest
from dataclasses import replace
from decimal import getcontext
from pathlib import Path

from plaineda.commands.refactor import open_sources, prepare
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import load
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.symbol.engine import load as load_symbol
from plaineda.symbol.engine import load_collection
from tests.support import temporary_directory
from tests.unit.test_symbol_selector_refactor import symbol, tree, unit, write


def paired_sources(root, names, *, aliases=False, normal_kind="file", convert_kind="file"):
    write(root / "shared/normal.toml", unit())
    normal = "normal.toml"
    if aliases:
        for name in ("inner", "outer"):
            write(root / f"shared/{name}.toml", {"file": normal, "id": "A"})
            normal = f"{name}.toml"
    for name in names:
        write(root / f"{name}/convert.toml", unit(convert=True))
        convert = "convert.toml"
        if aliases:
            for alias in ("inner", "outer"):
                write(root / f"{name}/{alias}.toml", {convert_kind: convert, "id": "A"})
                convert = f"{alias}.toml"
        write(
            root / f"{name}/symbol.toml",
            symbol(
                name,
                [
                    {
                        normal_kind: f"../shared/{normal}",
                        "id": "A",
                        "convert_file": convert,
                    },
                    unit("B"),
                ],
            )
            | {"aliases": ["A", f"{name} alias"]},
        )
    collection = root / "collection.toml"
    write(
        collection,
        {
            "schema": "plaineda/collection/1",
            "domain": "symbol",
            "symbols": [{"file": f"{name}/symbol.toml"} for name in names],
        },
    )
    return collection


class PairedUnitAliasTests(unittest.TestCase):
    def setUp(self):
        getcontext().clear_flags()

    def test_shared_normal_owner_and_selection_permutations_have_exact_inventory(self):
        for count, aliases in itertools.product((2, 3), (False, True)):
            names = ("one", "two", "three")[:count]
            for order, reverse_within in itertools.product(
                itertools.permutations(names), (False, True)
            ):
                with (
                    self.subTest(order=order, aliases=aliases, reverse_within=reverse_within),
                    temporary_directory() as root,
                ):
                    collection = paired_sources(root, order, aliases=aliases)
                    # Equal values and basenames in a different declaration are independent.
                    write(root / "independent/normal.toml", unit())
                    write(root / "independent/convert.toml", unit(convert=True))
                    write(
                        root / "independent/symbol.toml",
                        symbol(
                            "independent",
                            [{"file": "normal.toml", "id": "A", "convert_file": "convert.toml"}],
                        ),
                    )
                    original = load_collection(collection).value
                    before = tree(root)
                    primary = root / "two" / ("outer.toml" if aliases else "convert.toml")
                    within = (collection, root / "independent/symbol.toml")
                    if reverse_within:
                        within = tuple(reversed(within))
                    plan, validate = prepare(
                        primary, "unit", "A", "C", EMPTY_RESOLVER, within=within
                    )
                    self.assertEqual(plan.key.location.file, root / "two/convert.toml")
                    self.assertEqual(plan.key.scope, "unit")
                    fields = {("shared/normal.toml", "id")}
                    if aliases:
                        fields.update(
                            (f"shared/{alias}.toml", "id") for alias in ("inner", "outer")
                        )
                    for name in names:
                        fields.update(
                            {
                                (f"{name}/convert.toml", "id"),
                                (f"{name}/symbol.toml", "units.0.id"),
                                (f"{name}/symbol.toml", "mappings.0.unit"),
                            }
                        )
                        if aliases:
                            fields.update(
                                (f"{name}/{alias}.toml", "id") for alias in ("inner", "outer")
                            )
                    self.assertEqual(
                        {
                            (c.location.file.relative_to(root).as_posix(), c.location.label)
                            for c in plan.changes
                        },
                        fields,
                    )
                    self.assertEqual(len(plan.changes), len(fields))
                    self.assertTrue(all((c.before, c.after) == ("A", "C") for c in plan.changes))
                    self.assertEqual(tree(root), before)
                    plan.validate(validate, root / "state")
                    self.assertEqual(tree(root), before)
                    plan.apply(root / "state", validate)
                    expected = replace(
                        original,
                        symbols=tuple(
                            replace(
                                owner,
                                units=(replace(owner.units[0], id="C"), owner.units[1]),
                                mappings=(replace(owner.mappings[0], unit="C"), owner.mappings[1]),
                            )
                            for owner in original.symbols
                        ),
                    )
                    self.assertEqual(load_collection(collection).value, expected)
                    for path, content in before.items():
                        updated = content.decode()
                        for filename, field in fields:
                            if path.as_posix() == filename:
                                if field in {"id", "units.0.id"}:
                                    updated = updated.replace('id = "A"', 'id = "C"')
                                elif field == "mappings.0.unit":
                                    updated = updated.replace('unit = "A"', 'unit = "C"')
                        self.assertEqual((root / path).read_bytes(), updated.encode())
                    with temporary_directory() as relocated:
                        for path, content in tree(root).items():
                            destination = relocated / path
                            destination.parent.mkdir(parents=True, exist_ok=True)
                            destination.write_bytes(content)
                        self.assertEqual(
                            load_collection(relocated / collection.name).value, expected
                        )

    def test_primary_normal_and_each_convert_select_the_same_unit_closure(self):
        for primary in (
            "shared/normal.toml",
            "one/convert.toml",
            "two/convert.toml",
            "three/convert.toml",
        ):
            with self.subTest(primary=primary), temporary_directory() as root:
                collection = paired_sources(root, ("one", "two", "three"))
                plan, validate = prepare(
                    root / primary, "unit", "A", "C", EMPTY_RESOLVER, within=(collection,)
                )
                self.assertEqual(len(plan.changes), 10)
                plan.apply(root / "state", validate)
                self.assertTrue(
                    all(s.units[0].id == "C" for s in load_collection(collection).value.symbols)
                )

    def test_shared_ref_requires_explicit_write_selection_through_alias_chains(self):
        for normal_kind, convert_kind in (("ref", "file"), ("file", "ref"), ("ref", "ref")):
            with (
                self.subTest(normal=normal_kind, convert=convert_kind),
                temporary_directory() as root,
            ):
                collection = paired_sources(
                    root,
                    ("one", "two"),
                    aliases=True,
                    normal_kind=normal_kind,
                    convert_kind=convert_kind,
                )
                before = tree(root)
                primary = root / "two/convert.toml"
                with self.assertRaises(PlainEDAError) as caught:
                    prepare(primary, "unit", "A", "C", EMPTY_RESOLVER, within=(collection,))
                self.assertEqual(caught.exception.diagnostic.code, "REFACTOR_SHARED_SOURCE")
                self.assertEqual(tree(root), before)
                selected = [collection]
                if normal_kind == "ref":
                    selected.append(root / "shared/outer.toml")
                if convert_kind == "ref":
                    selected.extend(
                        root / f"{name}/{alias}.toml"
                        for name in ("one", "two")
                        for alias in ("inner", "convert")
                    )
                plan, validate = prepare(
                    primary, "unit", "A", "C", EMPTY_RESOLVER, within=tuple(selected)
                )
                plan.apply(root / "state", validate)
                self.assertEqual(
                    [s.units[0].id for s in load_collection(collection).value.symbols], ["C", "C"]
                )

    def test_unselected_shared_ref_owner_is_not_discovered_or_edited(self):
        with temporary_directory() as root:
            paired_sources(root, ("one", "two"), normal_kind="ref")
            before = tree(root)
            plan, validate = prepare(
                root / "one/convert.toml",
                "unit",
                "A",
                "C",
                EMPTY_RESOLVER,
                within=(root / "one/symbol.toml", root / "shared/normal.toml"),
            )
            self.assertEqual(
                {p.relative_to(root).as_posix() for p, _ in plan.documents},
                {"one/convert.toml", "one/symbol.toml", "shared/normal.toml"},
            )
            plan.apply(root / "state", validate)
            self.assertEqual(load_symbol(root / "one/symbol.toml").value.units[0].id, "C")
            for name in ("two/convert.toml", "two/symbol.toml", "collection.toml"):
                self.assertEqual((root / name).read_bytes(), before[Path(name)])
            with self.assertRaises(PlainEDAError) as caught:
                load_symbol(root / "two/symbol.toml")
            self.assertEqual(caught.exception.diagnostic.code, "REFERENCE_ID_MISMATCH")

    def test_unit_and_view_pin_scopes_do_not_merge(self):
        for primary, scope, expected_file in (
            ("two/convert.toml", "unit/A/convert", "two/convert.toml"),
            ("shared/normal.toml", "unit/A/normal", "shared/normal.toml"),
            ("one/symbol.toml", "symbol/one/B/normal", "one/symbol.toml"),
        ):
            with self.subTest(primary=primary), temporary_directory() as root:
                collection = paired_sources(root, ("one", "two", "three"))
                before = tree(root)
                plan, validate = prepare(
                    root / primary,
                    "pin",
                    "input",
                    "signal",
                    EMPTY_RESOLVER,
                    scope=scope,
                    within=(collection,),
                )
                self.assertEqual(len(plan.changes), 1)
                change = plan.changes[0]
                self.assertEqual(change.location.file, root / expected_file)
                self.assertEqual(change.location.path[-3:], ("pins", 0, "id"))
                plan.apply(root / "state", validate)
                for path, content in before.items():
                    expected = (
                        content.replace(b'id = "input"', b'id = "signal"', 1)
                        if path.as_posix() == expected_file
                        else content
                    )
                    self.assertEqual((root / path).read_bytes(), expected)

    def test_primary_selection_and_collision_guards_are_retained(self):
        with temporary_directory() as root:
            collection = paired_sources(root, ("one", "two", "three"))
            before = tree(root)
            for primary, kind, old, new, scope, code in (
                ("two/convert.toml", "symbol", "one", "other", "", "REFACTOR_KEY_NOT_FOUND"),
                ("two/convert.toml", "unit", "B", "C", "", "REFACTOR_KEY_NOT_FOUND"),
                (
                    "two/convert.toml",
                    "pin",
                    "input",
                    "signal",
                    "collection/one/A/normal",
                    "REFACTOR_KEY_NOT_FOUND",
                ),
                ("two/convert.toml", "unit", "A", "B", "", "REFACTOR_KEY_COLLISION"),
            ):
                with (
                    self.subTest(primary=primary, kind=kind, old=old),
                    self.assertRaises(PlainEDAError) as caught,
                ):
                    prepare(
                        root / primary,
                        kind,
                        old,
                        new,
                        EMPTY_RESOLVER,
                        scope=scope,
                        within=(collection,),
                    )
                self.assertEqual(caught.exception.diagnostic.code, code)
                self.assertEqual(tree(root), before)
            index, selected, _ = open_sources(
                root / "two/convert.toml", (collection,), EMPTY_RESOLVER
            )
            self.assertEqual(
                [(index.keys[t].kind, index.keys[t].scope) for t in selected],
                [("unit", "unit"), ("pin", "unit/A/convert"), ("pin", "unit/A/convert")],
            )

    def test_paired_transaction_guards_preserve_all_source_bytes(self):
        for failure in ("input", "candidate", "final"):
            with self.subTest(failure=failure), temporary_directory() as root:
                collection = paired_sources(root, ("one", "two", "three"), aliases=True)
                plan, validate = prepare(
                    root / "two/convert.toml",
                    "unit",
                    "A",
                    "C",
                    EMPTY_RESOLVER,
                    within=(collection,),
                )
                if failure == "input":
                    path = root / "three/symbol.toml"
                    path.write_bytes(path.read_bytes() + b"\n# user edit\n")
                before = tree(root)

                def check(locations, validate=validate, failure=failure):
                    validate(locations)
                    if failure == "candidate" and locations:
                        path = locations[0][0]
                        path.write_bytes(path.read_bytes() + b"\n# changed\n")
                    if failure == "final" and not locations:
                        raise PlainEDAError("TEST_FAILURE", "Injected final validation failure.")

                with self.assertRaises(PlainEDAError) as caught:
                    plan.apply(root / "state", check)
                self.assertEqual(
                    caught.exception.diagnostic.code,
                    {
                        "input": "INPUT_CHANGED",
                        "candidate": "CANDIDATE_CHANGED",
                        "final": "TEST_FAILURE",
                    }[failure],
                )
                self.assertEqual(tree(root), before)

    def test_separate_equal_inline_normals_and_declaration_aliases_remain_distinct(self):
        with temporary_directory() as root:
            collection = paired_sources(root, ("one", "two"))
            write(root / "independent.toml", symbol("independent"))
            owner = load(root / "one/symbol.toml")
            write(root / "owner-alias.toml", {"file": "one/symbol.toml", "id": "one"})
            before = tree(root)
            plan, validate = prepare(
                root / "two/convert.toml",
                "unit",
                "A",
                "C",
                EMPTY_RESOLVER,
                within=(collection, root / "owner-alias.toml", root / "independent.toml"),
            )
            plan.apply(root / "state", validate)
            self.assertEqual(
                (root / "independent.toml").read_bytes(), before[Path("independent.toml")]
            )
            self.assertEqual(
                (root / "owner-alias.toml").read_bytes(), before[Path("owner-alias.toml")]
            )
            self.assertEqual(load(root / "one/symbol.toml").require("id"), owner.require("id"))

    def test_explicit_shared_convert_joins_a_second_normal_declaration_transitively(self):
        for order in itertools.permutations(("one", "two", "three")):
            with self.subTest(order=order), temporary_directory() as root:
                collection = paired_sources(root, order)
                write(root / "three/normal.toml", unit())
                owner = load(root / "three/symbol.toml")
                relationships = owner.require("units")
                paired = (
                    relationships[0]
                    .with_field("file", "normal.toml")
                    .with_field("convert_file", "../two/convert.toml")
                )
                write(
                    root / "three/symbol.toml",
                    owner.with_field("units", (paired, relationships[1])),
                )
                before = tree(root)
                plan, validate = prepare(
                    root / "one/convert.toml",
                    "unit",
                    "A",
                    "C",
                    EMPTY_RESOLVER,
                    within=(collection,),
                )
                self.assertEqual(len(plan.changes), 10)
                self.assertEqual(tree(root), before)
                plan.apply(root / "state", validate)
                self.assertTrue(
                    all(s.units[0].id == "C" for s in load_collection(collection).value.symbols)
                )
                self.assertEqual(
                    (root / "three/convert.toml").read_bytes(), before[Path("three/convert.toml")]
                )

    def test_separately_selected_unit_alias_keeps_its_assertion_bound_in_either_order(self):
        for primary, reverse in itertools.product(
            ("shared/normal.toml", "two/convert.toml"), (False, True)
        ):
            with self.subTest(primary=primary, reverse=reverse), temporary_directory() as root:
                collection = paired_sources(root, ("one", "two"))
                write(root / "extra-alias.toml", {"file": "one/convert.toml", "id": "A"})
                within = (collection, root / "extra-alias.toml")
                if reverse:
                    within = tuple(reversed(within))
                before = tree(root)
                plan, validate = prepare(
                    root / primary, "unit", "A", "C", EMPTY_RESOLVER, within=within
                )
                self.assertEqual(len(plan.changes), 8)
                self.assertEqual(tree(root), before)
                plan.apply(root / "state", validate)
                self.assertEqual(load(root / "extra-alias.toml").require("id"), "C")
