"""Bounded source-only probes; native acquisition is replaced at the I/O seam."""

import shutil
import unittest
from dataclasses import replace
from decimal import Decimal as D
from unittest.mock import patch

from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.source import load, write_source
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.board import components, property_dictionary
from plaineda.native.allegro.board.audit import differences
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from plaineda.native.allegro.source_reader import Decoded
from tests.fixtures.board_component import component_board, component_sources
from tests.support import temporary_directory
from tests.unit.test_board_flash_export import export_runtime

DECLARATIONS = (
    m.PropertyDefinition("OCC_NOTE", "STRING", ("symbols",)),
    m.PropertyDefinition("PIN_NOTE", "STRING", ("pins",)),
)


def native_graph(*, symbol_property=False, pin_property=False):
    def obj(key, kind, properties=None, **fields):
        return NativeObject(
            key, Fields(tuple(sorted({"objType": kind, **fields}.items()))), properties
        )

    objects = [
        obj("root", "design", components=(Foreign("c1"), Foreign("c2")), symdefs=(Foreign("pkg"),)),
        obj("pkg", "symdef", type="PACKAGE", name="R0402", pins=(Foreign("d1"), Foreign("d2"))),
        obj("d1", "pin", number="1", name="R0402_PAD"),
        obj("d2", "pin", number="2", name="R0402_PAD"),
    ]
    for index in (1, 2):
        pins = tuple(Foreign(f"p{index}{number}") for number in (1, 2))
        objects.extend(
            (
                obj(
                    f"c{index}",
                    "component",
                    name=f"R{index}",
                    symbol=Foreign(f"s{index}"),
                    package="R0402",
                    deviceType="R0402_DEVICE",
                    pins=pins,
                ),
                obj(
                    f"s{index}",
                    "symbol",
                    properties=(("OCC_NOTE", "R1-only"),)
                    if symbol_property and index == 1
                    else None,
                    name="R0402",
                    refdes=f"R{index}",
                    component=Foreign(f"c{index}"),
                    pins=pins,
                    layer="TOP",
                    isMirrored=None,
                    mirrorType="NO",
                    rotation=D(0),
                    xy=(D(20 + (index - 1) * 10), D(20 + (index - 1) * 5)),
                ),
            )
        )
        for number in (1, 2):
            objects.append(
                obj(
                    f"p{index}{number}",
                    "pin",
                    properties=(("PIN_NOTE", "R1.2-only"),)
                    if pin_property and (index, number) == (1, 2)
                    else None,
                    number=str(number),
                    name="R0402_PAD",
                    parent=Foreign(f"s{index}"),
                    isExploded=True if (index, number) == (1, 2) else None,
                )
            )
    dictionary_rows = tuple(
        tuple(
            value
            for pair in (
                ("objType", "PropDict"),
                ("name", declaration.name),
                ("dataType", declaration.data_type),
                ("objects", declaration.objects),
                ("range", None),
                ("units", None),
                ("readOnly", True),
                ("write", True),
                ("useCount", 1),
            )
            for value in pair
        )
        for declaration in DECLARATIONS
    )
    return Observation(
        "root",
        ("LAYOUT", "BOARD"),
        tuple(objects),
        (("paramDesign", Fields((("accuracy", 4), ("units", "millimeters")))),),
        (),
        (
            ("property_user", tuple(item.name for item in DECLARATIONS)),
            ("property_visibility", tuple(item.name for item in DECLARATIONS)),
            ("property_definitions", dictionary_rows),
        ),
    )


def changed(observed, locator, **fields):
    return replace(
        observed,
        objects=tuple(
            replace(
                item,
                attributes=Fields(
                    tuple(sorted({**dict(item.attributes.entries), **fields}.items()))
                ),
            )
            if item.locator == locator
            else item
            for item in observed.objects
        ),
    )


class PackageWorkflows(unittest.TestCase):
    def test_package_acquisition_must_not_decode_properties_without_dictionaries(self):
        """Package acquisition precedes dictionary-aware occurrence decoding."""
        for symbol_property, pin_property in ((True, False), (False, True)):
            with (
                self.subTest(symbol=symbol_property, pin=pin_property),
                temporary_directory() as root,
            ):
                observed = native_graph(symbol_property=symbol_property, pin_property=pin_property)
                self.assertEqual(
                    property_dictionary.read(observed, component_board(root)), DECLARATIONS
                )
                expected = components.read_placement(observed, DECLARATIONS)
                independent = Observation("design", ("SYMBOL", "PACKAGE"), (), (), ())
                with (
                    patch.object(components, "observe_footprint", return_value=independent),
                    patch.object(
                        components,
                        "decode_footprint",
                        return_value=Decoded(component_sources(), (), ()),
                    ),
                ):
                    definitions = components.read_definitions(
                        observed,
                        root / "input.brd",
                        root / "acquisition",
                        export_runtime(("r0402.dra",)),
                    )
                board = replace(component_board(root / "context"), footprints=definitions)
                dictionaries = property_dictionary.read(observed, board)
                actual = components.read_placement(observed, dictionaries)
                self.assertEqual(actual, expected)

    def test_declared_properties_and_explicit_same_recipe_remain_occurrence_local(self):
        placement = components.read_placement(
            native_graph(symbol_property=True, pin_property=True), DECLARATIONS
        )
        first, second = placement.components
        self.assertEqual(first.properties, (m.Property("OCC_NOTE", "R1-only"),))
        self.assertEqual(
            first.pin_overrides,
            (
                m.PinOverride(
                    "2", properties=(m.Property("PIN_NOTE", "R1.2-only"),), padstack="R0402_PAD"
                ),
            ),
        )
        self.assertEqual(second.properties, ())
        self.assertEqual(second.pin_overrides, ())
        self.assertEqual({item.footprint for item in placement.components}, {"R0402"})

    def test_recipe_conflicts_and_duplicate_physical_terminals_refuse(self):
        baseline = native_graph()
        for observed in (
            changed(baseline, "p11", name="OTHER_PAD"),
            changed(baseline, "p11", number="2"),
            changed(baseline, "d1", number="2"),
            changed(baseline, "p11", parent=Foreign("s2")),
        ):
            with self.subTest(observed=observed), self.assertRaises(PlainEDAError):
                components.read_placement(observed)

    def test_distinct_device_and_package_facts_are_not_erased_by_native_audit(self):
        baseline = native_graph()
        for locator, field, value in (
            ("c1", "deviceType", "DISTINCT_PART"),
            ("c1", "package", "OTHER_PACKAGE"),
            ("p11", "number", "3"),
            ("s1", "name", "RENAMED_PACKAGE"),
        ):
            with self.subTest(field=field):
                self.assertTrue(differences(baseline, changed(baseline, locator, **{field: value})))

    def test_definition_key_and_basename_relocation_preserve_source_fixed_points(self):
        with temporary_directory() as root:
            board = component_board(root / "original", 2)
            footprint = replace(component_sources(), id=EntityId("RENAMED_PACKAGE")).write(
                root / "renamed-definition", root / "renamed-state"
            )
            definition = m.FootprintDefinition(footprint.id, footprint)
            placement = components.read_placement(
                native_graph(symbol_property=True, pin_property=True), DECLARATIONS
            )
            board = replace(
                board,
                footprints=(definition,),
                placement=m.BoardPlacement(
                    tuple(
                        replace(item, footprint="RENAMED_PACKAGE") for item in placement.components
                    )
                ),
                properties=m.BoardProperties(definitions=DECLARATIONS),
            )
            components.validate(board)
            self.assertEqual(board.footprints[0].footprint.name, "R0402")
            code = "\n".join(components.plan(board))
            self.assertEqual(code.count("axlDBCreateComponent"), 2)
            self.assertIn('"RENAMED_PACKAGE_DEVICE" "RENAMED_PACKAGE"', code)
            first = load(write_source(board, root / "first/renamed-board.toml"))
            second = load(write_source(first.value, root / "second/renamed-board.toml"))
            self.assertEqual(first.document, second.document)
            self.assertEqual(compare(board, second.value), ())
            shutil.copytree(root / "second", root / "relocated")
            for name in ("original", "first", "second", "renamed-definition", "renamed-state"):
                shutil.rmtree(root / name)
            relocated = load(root / "relocated/renamed-board.toml")
            self.assertEqual(compare(board, relocated.value), ())
            self.assertEqual(len(relocated.value.footprints), 1)
            self.assertEqual(len(Sources.resolved(relocated.value.footprints[0].footprint).pins), 2)
            third = load(write_source(relocated.value, root / "third/renamed-board.toml"))
            self.assertEqual(relocated.document, third.document)


if __name__ == "__main__":
    unittest.main()
