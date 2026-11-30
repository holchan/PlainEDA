"""Explicit native cell relationships determine comparison, not transport list order."""

import xml.etree.ElementTree as ET
from dataclasses import replace

import pytest

from plaineda.core.geometry import Point
from plaineda.native.capture.mapping import cells
from plaineda.native.capture.port import NativeCapture
from plaineda.native.capture.semantics import symbol_state
from plaineda.native.capture.symbols import read_library, write_library
from plaineda.schematic.connectivity import resolve_pins
from plaineda.schematic.model import Instance, Page, Schematic
from plaineda.symbol.model import Library, PhysicalMapping, Pin, Symbol, Unit, View


def multipart():
    pin = Pin("p", "P", 0, Point(10, 0), Point(0, 0))
    units = tuple(
        Unit(key, (View("normal", (pin,)), View("convert", (replace(pin, position=pos),))))
        for key, pos in (("left", 3), ("middle", 7), ("right", 3))
    )
    mappings = tuple(
        PhysicalMapping(unit.id, ((0, ""), (pos, str(i + 1))), chr(65 + i), ((pos, i),), (0,))
        for i, (unit, pos) in enumerate(zip(units, (3, 7, 3), strict=True))
    )
    return Symbol("s", "S", units, mappings=mappings, homogeneous=True)


def test_homogeneous_noncontiguous_cells_survive_xml_comparison(tmp_path):
    value = multipart()
    path = tmp_path / "symbol.xml"
    write_library(Library((value,)), path)
    actual = read_library(path).symbols[0]
    assert symbol_state(actual, expected=value) == symbol_state(value)


@pytest.mark.parametrize("change", ["number", "designator", "excluded", "swap", "pin"])
def test_cell_associations_and_content_changes_remain_distinct(change):
    value = multipart()
    if change == "pin":
        unit = value.units[1]
        view = unit.views[0]
        unit = replace(
            unit, views=(replace(view, pins=(replace(view.pins[0], name="wrong"),)), unit.views[1])
        )
        actual = replace(value, units=(value.units[0], unit, value.units[2]))
    else:
        fields = {
            "number": {"numbers": ((0, ""), (7, "wrong"))},
            "designator": {"designator": "X"},
            "excluded": {"excluded": ()},
            "swap": {"swaps": ((7, 4),)},
        }
        actual = replace(
            value,
            mappings=(
                value.mappings[0],
                replace(value.mappings[1], **fields[change]),
                value.mappings[2],
            ),
        )
    assert symbol_state(actual) != symbol_state(value)


def test_implicit_default_designators_remain_order_sensitive():
    first = Unit("first", (View("normal", value="first"),))
    second = Unit("second", (View("normal", value="second"),))
    value = Symbol(
        "s",
        "S",
        (first, second),
        numbering=1,
        mappings=(PhysicalMapping("first"), PhysicalMapping("second")),
    )
    assert symbol_state(value) != symbol_state(
        replace(value, mappings=(value.mappings[1], value.mappings[0]))
    )


def test_nonconsecutive_shared_cell_devices_keep_authored_alphabetic_bindings(tmp_path):
    pin = Pin("p", "P", 0, Point(0, 0), Point(1, 0))
    view = View("normal", (pin,))
    units = (
        Unit("A", (view,)),
        Unit("B", (replace(view, color=2),)),
        Unit("C", (view,)),
    )
    value = Symbol(
        "abc",
        "ABC",
        units,
        mappings=(
            PhysicalMapping("A", ((0, "3"),)),
            PhysicalMapping("B", ((0, "5"),)),
            PhysicalMapping("C", ((0, "9"),)),
        ),
        numbering=1,
    )
    symbol_cells = cells(value)
    assert tuple(mapping.unit for mapping in symbol_cells[0].mappings) == ("A", "C")
    assert tuple(mapping.unit for mapping in symbol_cells[1].mappings) == ("B",)

    path = tmp_path / "abc.xml"
    write_library(Library((value,)), path)
    actual = read_library(path).symbols[0]
    assert symbol_state(actual, expected=value) == symbol_state(value)
    package = ET.parse(path).getroot().find("Package")
    assert len(package.findall("LibPart")) == 2
    assert tuple(
        physical.find("Defn").get("designator")
        for physical in package.findall("./LibPart/PhysicalPart")
    ) == (None, "C", "B")
    assert tuple(
        (mapping.unit, dict(mapping.numbers)[0]) for mapping in actual.mappings
    ) == (("A", "3"), ("C", "9"), ("B", "5"))

    schematic = Schematic(
        "abc-use",
        "ABC use",
        (
            Page(
                "main",
                "main",
                instances=(Instance("U1", value.id, "B", Point(0, 0), device="B"),),
            ),
        ),
        (value,),
    )
    pin_rows = resolve_pins(schematic.pages[0], schematic.pages[0].instances[0], value)
    assert tuple(pin.number for pin in pin_rows) == ("5",)
    plan_path = tmp_path / "abc-schematic.xml"
    NativeCapture(None).plan_schematic(schematic, plan_path)
    assert ET.parse(plan_path).getroot().find(".//PartInst/Defn").get("deviceDesignator") == "B"

    changed_c = replace(units[2], views=(replace(view, color=3),))
    assert len(cells(replace(value, units=(units[0], units[1], changed_c)))) == 3
