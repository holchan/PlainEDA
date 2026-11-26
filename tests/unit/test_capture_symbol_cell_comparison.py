"""Explicit native cell relationships determine comparison, not transport list order."""

from dataclasses import replace

import pytest

from plaineda.core.geometry import Point
from plaineda.native.capture.semantics import symbol_state
from plaineda.native.capture.symbols import read_library, write_library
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
    assert symbol_state(value) != symbol_state(replace(value, units=(second, first)))
