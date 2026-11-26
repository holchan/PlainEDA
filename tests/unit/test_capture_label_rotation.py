"""Capture XML must preserve a label orientation or refuse before mutation."""

import xml.etree.ElementTree as ET
from decimal import Decimal

import pytest

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Point
from plaineda.native.capture.symbols import read_label, write_label
from plaineda.symbol.model import Label


@pytest.mark.parametrize("parent_tag", ["Page", "NormalView", "SymbolVector"])
@pytest.mark.parametrize("angle", [45, -45, 91])
def test_nonquarter_label_rotation_refuses_before_xml_mutation(parent_tag, angle):
    parent = ET.Element(parent_tag)
    before = ET.tostring(parent)
    with pytest.raises(PlainEDAError) as caught:
        write_label(parent, Label("orientation", Point(Decimal(0), Decimal(0)), rotation=angle))
    assert caught.value.diagnostic.code == "CAPTURE_LABEL_ROTATION_UNSUPPORTED"
    assert ET.tostring(parent) == before


@pytest.mark.parametrize("angle", [0, 90, 180, 270, -90, 360])
def test_quarter_turn_transport_remains_exact(angle):
    at = Point(Decimal(3), Decimal(-2))
    label = Label("orientation", at, rotation=angle, bounds=(at, at))
    parent = ET.Element("Page")
    write_label(parent, label)
    assert read_label(parent[0]) == label
