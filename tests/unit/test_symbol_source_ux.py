"""Normal/Convert are explicit source representations of the unchanged Unit model."""

import io
import shutil
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace

from plaineda.cli import main
from plaineda.commands.refactor import prepare
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, load, table
from plaineda.core.geometry import Point
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.schematic.engine import load as load_schematic
from plaineda.schematic.engine import write_source as write_schematic
from plaineda.schematic.model import Page, Schematic
from plaineda.symbol.engine import load as load_symbol
from plaineda.symbol.engine import write_source
from plaineda.symbol.images import Bitmap, Image
from plaineda.symbol.model import (
    PhysicalMapping,
    Pin,
    Symbol,
    Unit,
    View,
    select_mapping,
    unit_data,
)
from tests.fixtures.capture_images import bitmap
from tests.support import temporary_directory


def tree(root):
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def value():
    normal = View("normal", (Pin("input", "IN", 0, Point(10, 0), Point(0, 0)),))
    convert = View(
        "convert", (Pin("alternate", "ALT", 1, Point(0, 10), Point(0, 0)),), value="ALTERNATE"
    )
    return Symbol(
        "package",
        "Package",
        (Unit("33", (normal, convert)),),
        mappings=(PhysicalMapping("33", ((0, "DF24"), (1, "DF28")), "33"),),
    )


class SymbolSourceUXTests(unittest.TestCase):
    def test_moving_one_pin_does_not_change_the_other_thirty_six_units_or_convert_sources(self):
        model = value()
        units = tuple(replace(model.units[0], id=str(n)) for n in range(1, 38))
        model = replace(
            model,
            units=units,
            mappings=tuple(replace(model.mappings[0], unit=u.id, designator=u.id) for u in units),
            homogeneous=False,
            numbering=0,
        )
        selected = units[32]
        normal = selected.views[0]
        changed = replace(
            selected,
            views=(
                replace(normal, pins=(replace(normal.pins[0], start=Point(11, 0)),)),
                selected.views[1],
            ),
        )
        edited = replace(model, units=(*units[:32], changed, *units[33:]))
        with temporary_directory() as root:
            first, second = root / "first/symbol.toml", root / "second/symbol.toml"
            write_source(model, first)
            write_source(edited, second)
            a, b = tree(first.parent), tree(second.parent)
            self.assertEqual(a.keys(), b.keys())
            self.assertEqual(
                [name for name in a if a[name] != b[name]], ["symbol.sources/units/33.toml"]
            )

    def test_explicit_split_retains_model_mappings_and_exact_second_generation(self):
        with temporary_directory() as root:
            first, second = root / "first/symbol.toml", root / "second/symbol.toml"
            write_source(value(), first)
            relationship = table(load(first).require("units")[0])
            self.assertEqual(relationship.require("id"), "33")
            self.assertEqual(relationship.require("file"), "symbol.sources/units/33.toml")
            self.assertEqual(
                relationship.require("convert_file"), "symbol.sources/units/33.convert.toml"
            )
            normal, alternate = (
                load(first.parent / relationship.require(key)) for key in ("file", "convert_file")
            )
            self.assertIsNone(normal.get("views"))
            self.assertIsNone(normal.get("convert"))
            self.assertIs(alternate.require("convert"), True)
            self.assertIsNone(alternate.get("views"))
            self.assertEqual(alternate.require("pins")[0].require("id"), "alternate")
            self.assertEqual(load_symbol(first).value, value())
            write_source(load_symbol(first).value, second)
            self.assertEqual(tree(first.parent), tree(second.parent))
            self.assertEqual(load(first).require("mappings"), load(second).require("mappings"))

    def test_filename_is_only_a_locator_and_undeclared_neighbor_is_ignored(self):
        with temporary_directory() as root:
            path = root / "symbol.toml"
            write_source(value(), path)
            declaration = table(load(path).require("units")[0])
            old = root / declaration.require("convert_file")
            renamed = old.with_name("banana.toml")
            old.rename(renamed)
            declaration = declaration.with_field(
                "convert_file", renamed.relative_to(root).as_posix()
            )
            path.write_text(dumps(load(path).with_field("units", (declaration,))), encoding="utf8")
            self.assertEqual(load_symbol(path).value, value())
            (old.parent / "unrelated.convert.toml").write_text("not valid TOML", encoding="utf8")
            self.assertEqual(load_symbol(path).value, value())
            before = renamed.read_bytes()
            for changed in (
                load(renamed).without("convert"),
                load(renamed).with_field("convert", 1),
                load(renamed).with_field("id", "34"),
            ):
                renamed.write_text(dumps(changed), encoding="utf8")
                with self.assertRaises(PlainEDAError):
                    load_symbol(path)
            renamed.write_bytes(before)
            renamed.unlink()
            with self.assertRaises(PlainEDAError):
                load_symbol(path)

    def test_convert_and_numeric_unit_names_cannot_collide_in_storage(self):
        with temporary_directory() as root:
            model = replace(
                value(),
                units=(*value().units, Unit("33.convert")),
                mappings=(*value().mappings, PhysicalMapping("33.convert", designator="other")),
                homogeneous=False,
            )
            path = root / "symbol.toml"
            write_source(model, path)
            self.assertEqual(load_symbol(path).value, model)
            paths = tuple(root.rglob("*.toml"))
            self.assertEqual(len(paths), 4)

    def test_rename_updates_both_representation_ids_and_physical_mapping(self):
        with temporary_directory() as root:
            path = root / "symbol.toml"
            write_source(value(), path)
            plan, validate = prepare(path, "unit", "33", "37", EMPTY_RESOLVER)
            plan.apply(root / "state", validate)
            changed = load_symbol(path).value
            self.assertEqual(changed.units[0].id, "37")
            self.assertEqual(changed.mappings[0].unit, "37")
            self.assertEqual(changed.mappings[0].designator, "33")
            plan, validate = prepare(path, "pin", "alternate", "alternate-new", EMPTY_RESOLVER)
            plan.apply(root / "state", validate)
            changed = load_symbol(path).value
            self.assertEqual(changed.units[0].views[1].pins[0].id, "alternate-new")
            self.assertEqual(changed.units[0].views[0].pins[0].id, "input")

    def test_template_copies_both_declared_files_and_their_bitmap_assets(self):
        with temporary_directory() as root:
            model = value()
            unit = model.units[0]
            image = Image(Point(0, 0), (Point(0, 0), Point(20, 20)), Bitmap.decode(bitmap()))
            model = replace(
                model,
                units=(
                    replace(
                        unit, views=tuple(replace(view, images=(image,)) for view in unit.views)
                    ),
                ),
            )
            path = root / "original/symbol.toml"
            write_source(model, path)
            target = root / "copy/symbol.toml"
            with redirect_stdout(io.StringIO()) as output, redirect_stderr(output):
                self.assertEqual(
                    main(
                        ["symbol", "new", "Copy", "--template", str(path), "--output", str(target)]
                    ),
                    0,
                    output.getvalue(),
                )
            before = load_symbol(target).value
            shutil.rmtree(path.parent)
            self.assertEqual(load_symbol(target).value, before)
            self.assertEqual(
                tuple(v.images[0].asset.content for v in before.units[0].views),
                (image.asset.content,) * 2,
            )

    def test_schematic_private_symbol_uses_the_same_writer_and_legacy_stays_readable(self):
        with temporary_directory() as root:
            design = Schematic("design", "Design", (Page("main", "Main"),), (value(),))
            path = write_schematic(design, root / "schematic.toml")
            self.assertEqual(load_schematic(path).value.definitions, design.definitions)
            declarations = [
                load(item)
                for item in root.rglob("*.toml")
                if load(item).get("schema") == "plaineda/symbol/1"
            ]
            self.assertEqual(len(declarations), 1)
            self.assertIsNotNone(declarations[0].require("units")[0].get("convert_file"))
            legacy = root / "legacy.toml"
            document = load(
                next(
                    item
                    for item in root.rglob("*.toml")
                    if load(item).get("schema") == "plaineda/symbol/1"
                )
            )
            legacy.write_text(
                dumps(document.with_field("units", (unit_data(value().units[0]),))), encoding="utf8"
            )
            self.assertEqual(load_symbol(legacy).value, value())

    def test_public_symbol_loader_rejects_legacy_and_compact_unit_mixture(self):
        from plaineda.core.document import freeze

        with temporary_directory() as root:
            legacy = unit_data(value().units[0]).with_field("pins", ())
            unit_path = root / "unit.toml"
            unit_path.write_text(dumps(legacy), encoding="utf8")
            owner = root / "symbol.toml"
            owner.write_text(
                dumps(
                    freeze(
                        {
                            "schema": "plaineda/symbol/1",
                            "id": "owner",
                            "name": "Owner",
                            "units": [{"id": "33", "file": unit_path.name}],
                        }
                    )
                ),
                encoding="utf8",
            )
            with self.assertRaises(PlainEDAError) as caught:
                load_symbol(owner)
            self.assertEqual(caught.exception.diagnostic.code, "UNKNOWN_AUTHORED_FIELD")
            self.assertIn("pins", caught.exception.diagnostic.message)

    def test_default_device_designators_are_scoped_by_unit(self):
        from plaineda.native.capture.mapping import default_designator

        pin = Pin("terminal", "P", 0, Point(0, 0), Point(1, 0))
        left_convert = Pin("left-convert", "ALT", 5, Point(0, 0), Point(0, 1))
        right_convert = Pin("right-convert", "ALT", 7, Point(0, 0), Point(0, 1))
        units = (
            Unit("left", (View("normal", (pin,)), View("convert", (left_convert,)))),
            Unit("right", (View("normal", (pin,)), View("convert", (right_convert,)))),
        )
        for numbering in (0, 1):
            with self.subTest(numbering=numbering):
                expected = ("1", "2") if numbering == 0 else ("A", "B")
                self.assertEqual(
                    tuple(default_designator(index, 2, numbering) for index in range(2)),
                    expected,
                )
                mappings = (
                    PhysicalMapping("left", ((5, "L"),)),
                    PhysicalMapping("right", ((7, "R"),)),
                )
                model = Symbol("parts", "Parts", units, mappings=mappings, numbering=numbering)
                self.assertIs(select_mapping(model, "left"), mappings[0])
                self.assertIs(select_mapping(model, "right"), mappings[1])
                with temporary_directory() as root:
                    path = root / "symbol.toml"
                    write_source(model, path)
                    self.assertEqual(load_symbol(path).value, model)

        with self.assertRaises(PlainEDAError) as duplicate:
            Symbol(
                "parts",
                "Parts",
                units,
                mappings=(
                    PhysicalMapping("left", designator="A"),
                    PhysicalMapping("right", designator="A"),
                ),
            )
        self.assertEqual(duplicate.exception.diagnostic.code, "DUPLICATE_ID")
        with self.assertRaises(PlainEDAError) as ambiguous:
            Symbol(
                "parts",
                "Parts",
                (units[0],),
                mappings=(PhysicalMapping("left"), PhysicalMapping("left")),
            )
        self.assertEqual(ambiguous.exception.diagnostic.code, "INVALID_PHYSICAL_MAPPING")

    def test_standalone_convert_validates_and_describes_its_actual_representation(self):
        with temporary_directory() as root:
            path = root / "symbol.toml"
            write_source(value(), path)
            alternate = root / load(path).require("units")[0].require("convert_file")
            with redirect_stdout(io.StringIO()) as output:
                status = main(["inspect", str(alternate), "--json"])
            self.assertEqual(status, 0, output.getvalue())
            self.assertIn('"convert"', output.getvalue())

    def test_machine_reference_includes_the_explicit_alternate_file_declaration(self):
        from plaineda.core.source_reference import ReferenceRequest
        from plaineda.symbol.reference import provide

        types = provide(ReferenceRequest(schema="unit")).require("types")
        for kind in ("UnitFile", "UnitRef"):
            definition = types.require(kind)
            self.assertEqual(definition.require("applies_to"), "Symbol.units")
            fields = {f.require("name"): f for f in definition.require("fields")}
            self.assertFalse(fields["convert_file"].require("required"))
            self.assertEqual(fields["convert_file"].require("kind"), "string")
