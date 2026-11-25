"""Symbol renames follow declared representation alias chains."""

import unittest

from plaineda.commands.refactor import prepare
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, load
from plaineda.core.geometry import Point
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.symbol.engine import load as load_symbol
from plaineda.symbol.engine import write_source
from plaineda.symbol.model import Label, PhysicalMapping, Symbol, Unit, View
from tests.support import temporary_directory


class SymbolRefactorTests(unittest.TestCase):
    def test_unit_rename_updates_convert_alias_ids_without_renaming_files_or_text(self):
        for kind in ("file", "ref"):
            with self.subTest(kind=kind), temporary_directory() as root:
                normal = View("normal", labels=(Label("A", Point(0, 0)),))
                convert = View("convert", labels=(Label("alternate A", Point(10, 20)),))
                model = Symbol(
                    "part",
                    "Part",
                    (Unit("A", (normal, convert)),),
                    mappings=(PhysicalMapping("A", designator="A"),),
                )
                owner = root / "symbol.toml"
                write_source(model, owner)
                document = load(owner)
                relationship = document.require("units")[0]
                alternate = root / relationship.require("convert_file")
                alias = root / "alternate-alias.toml"
                nested = alternate.with_name("nested-alias.toml")
                nested.write_text(
                    dumps(Table(tuple(sorted(((kind, alternate.name), ("id", "A")))))),
                    encoding="utf8",
                )
                alias.write_text(
                    dumps(Table((("file", nested.relative_to(root).as_posix()), ("id", "A")))),
                    encoding="utf8",
                )
                relationship = relationship.with_field("convert_file", alias.name)
                owner.write_text(
                    dumps(document.with_field("units", (relationship,))), encoding="utf8"
                )
                self.assertEqual(load_symbol(owner).value, model)
                before = {p.relative_to(root): p.read_bytes() for p in root.rglob("*.toml")}
                if kind == "ref":
                    with self.assertRaises(PlainEDAError) as caught:
                        prepare(owner, "unit", "A", "B", EMPTY_RESOLVER)
                    self.assertEqual(caught.exception.diagnostic.code, "REFACTOR_SHARED_SOURCE")
                plan, validate = prepare(
                    owner,
                    "unit",
                    "A",
                    "B",
                    EMPTY_RESOLVER,
                    within=(alternate,) if kind == "ref" else (),
                )
                self.assertEqual(
                    {p.relative_to(root): p.read_bytes() for p in root.rglob("*.toml")}, before
                )
                plan.apply(root / "state", validate)
                changed = load_symbol(owner).value
                self.assertEqual(changed.units[0].id, "B")
                self.assertEqual(changed.units[0].views, (normal, convert))
                self.assertEqual(changed.mappings, (PhysicalMapping("B", designator="A"),))
                self.assertEqual(load(alias).require("id"), "B")
                self.assertEqual(load(nested).require("id"), "B")
                self.assertEqual(load(alternate).require("id"), "B")
                self.assertEqual(
                    load(owner).require("units")[0].require("convert_file"), alias.name
                )
                for path in before:
                    self.assertTrue((root / path).is_file())
