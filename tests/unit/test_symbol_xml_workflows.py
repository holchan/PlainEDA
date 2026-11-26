"""Pin presentation text stays independent of canonical semantic selectors."""

import copy
import shutil
import unittest
import xml.etree.ElementTree as ET
from dataclasses import replace

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, loads
from plaineda.core.geometry import Point
from plaineda.native.capture.semantics import symbol_state
from plaineda.native.capture.symbols import read_symbol, write_symbol
from plaineda.native.capture.xml import element, require_definition
from plaineda.symbol.engine import load, write_source
from plaineda.symbol.model import (
    Display,
    Font,
    PhysicalMapping,
    Pin,
    Symbol,
    Unit,
    View,
    data,
    from_data,
)
from tests.support import temporary_directory


def package(value: Symbol) -> ET.Element:
    root = ET.Element("Lib")
    write_symbol(root, value)
    return ET.fromstring(ET.tostring(root[0]))


def tree(root):
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*.toml")}


class SymbolXmlWorkflowTests(unittest.TestCase):
    def symbol(self, name: str, bus: bool = False) -> Symbol:
        properties = Table((("Name", '  "literal"  '), ("Pin Name", "different alias")))
        pin = Pin(
            "authored",
            name,
            0,
            Point(10, 0),
            Point(0, 0),
            bus=bus,
            properties=properties,
            displays=(
                Display("Name", Point(3, 4), font=Font(italic=True)),
                Display("Pin Name", Point(5, 6), rotation=90, locked=True),
            ),
        )
        alternate = replace(pin, id="alternate", position=7, number_visible=False)
        return Symbol(
            "literal",
            "Literal",
            (Unit("main", (View("normal", (pin,)), View("convert", (alternate,)))),),
            mappings=(PhysicalMapping("main", ((0, ""), (7, "17"))),),
        )

    def test_literal_pin_text_uses_a_valid_fallback_without_changing_presentation(self):
        for name in ("line\nbreak", "tab\tname", "carriage\rreturn", "\t\n\r"):
            for bus in (False, True):
                with self.subTest(name=name, bus=bus):
                    value = self.symbol(name, bus)
                    self.assertEqual(from_data(loads(dumps(data(value)))), value)
                    observed = read_symbol(package(value))
                    for view, position in zip(observed.units[0].views, (0, 7), strict=True):
                        (pin,) = view.pins
                        self.assertEqual(pin.id, f"pin-{position}")
                        self.assertEqual(pin.name, name)
                    self.assertEqual(symbol_state(observed), symbol_state(value))

    def test_fallbacks_reserve_real_names_and_keep_duplicate_text_distinct(self):
        for bus in (False, True):
            with self.subTest(bus=bus):
                base = self.symbol("line\nbreak", bus).units[0].views[0].pins[0]
                pins = (
                    base,
                    replace(base, id="second", position=1),
                    replace(base, id="reserved", name="pin-0", position=2),
                    replace(base, id="reserved-suffix", name="pin-0-1", position=3),
                    replace(base, id="printable", name='  "P"  ', position=4),
                )
                value = Symbol("s", "S", (Unit("main", (View("normal", pins),)),))
                observed = read_symbol(package(value))
                self.assertEqual(
                    tuple(pin.id for pin in observed.units[0].views[0].pins),
                    ("pin-0-2", "pin-1", "pin-0", "pin-0-1", '  "P"  '),
                )
                self.assertEqual(symbol_state(observed), symbol_state(value))
                self.assertEqual(read_symbol(package(observed)), observed)

    def test_extracted_text_and_mappings_rebuild_from_relocated_source_only(self):
        value = self.symbol('  "line\nbreak\t"  ')
        observed = read_symbol(package(value))
        with temporary_directory() as root:
            first = root / "first/symbol.toml"
            write_source(observed, first)
            before = tree(first.parent)
            shutil.copytree(first.parent, root / "relocated")
            shutil.rmtree(first.parent)
            restored = load(root / "relocated/symbol.toml").value
            self.assertEqual(restored, observed)
            second = root / "second/symbol.toml"
            write_source(restored, second)
            self.assertEqual(tree(second.parent), before)
            self.assertEqual(read_symbol(package(restored)), observed)
            self.assertEqual(symbol_state(restored), symbol_state(value))

    def test_fallback_does_not_relax_semantic_keys_or_strict_pin_reading(self):
        value = self.symbol("line\nbreak")
        pin = value.units[0].views[0].pins[0]
        with self.assertRaises(PlainEDAError):
            replace(pin, id=pin.name)
        for mutation in ("position", "flag", "property", "unknown"):
            with self.subTest(mutation=mutation):
                node = package(value)
                normal = node.find(".//NormalView")
                self.assertIsNotNone(normal)
                native_pin = normal.find("SymbolPinScalar")
                self.assertIsNotNone(native_pin)
                if mutation == "position":
                    normal.append(copy.deepcopy(native_pin))
                elif mutation == "flag":
                    require_definition(native_pin.find("IsClock")).set("val", "2")
                elif mutation == "property":
                    element(native_pin, "PinUserProp", name="Name", val="conflict")
                else:
                    require_definition(native_pin).set("Unowned", "1")
                with self.assertRaises(PlainEDAError):
                    read_symbol(node)
