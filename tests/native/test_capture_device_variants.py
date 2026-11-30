"""Characterize direct OLB XML transport for device rows sharing one LibPart."""

import copy
import os
import sys
import unittest
import xml.etree.ElementTree as ET
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.geometry import Point
from plaineda.native.capture.runtime import Runtime
from plaineda.native.capture.semantics import symbol_state
from plaineda.native.capture.symbols import read_symbol, write_library
from plaineda.native.capture.xml import require_definition, save
from plaineda.symbol.model import (
    Library,
    PhysicalMapping,
    Pin,
    Symbol,
    Unit,
    View,
    effective_designators,
)


@unittest.skipUnless(os.environ.get("PLAINEDA_CAPTURE_TESTS") == "1", "Opt-in Capture test.")
class NativeCaptureDeviceVariantXmlTests(unittest.TestCase):
    def test_direct_olb_xml_reader_observes_two_units_from_two_physical_parts(self):
        base = Path(
            os.environ.get(
                "PLAINEDA_NATIVE_TEST_ROOT",
                str(Path(__file__).resolve().parents[2] / ".plaineda/capture-tests"),
            )
        )
        evidence = base / f"capture-device-variants-xml-{uuid4().hex[:8]}"
        source_root = evidence / "source"
        materialize_root = evidence / "materialize"
        reopen_root = evidence / "reopen"
        source_root.mkdir(parents=True)
        materialize_root.mkdir()
        reopen_root.mkdir()

        pin = Pin("signal", "SIG", 0, Point(D(10), D(0)), Point(D(0), D(0)))
        symbol = Symbol(
            "device-variant-probe",
            "Device variant probe",
            (Unit("main", (View("normal", (pin,)),)),),
            mappings=(PhysicalMapping("main", ((0, "1"),), "A"),),
        )
        source_xml = source_root / "minimal.xml"
        write_library(Library((symbol,)), source_xml)
        source_root_xml = ET.parse(source_xml).getroot()
        libpart = source_root_xml.find("./Package/LibPart")
        self.assertIsNotNone(libpart)
        physical = libpart.find("PhysicalPart")
        self.assertIsNotNone(physical)
        second = copy.deepcopy(physical)
        require_definition(second).set("designator", "B")
        require_definition(second.find("PinNumber")).set("number", "2")
        libpart.append(second)
        save(source_root_xml, source_xml)

        source_physical_parts = source_root_xml.findall("./Package/LibPart/PhysicalPart")
        self.assertEqual(len(source_root_xml.findall("Package")), 1)
        self.assertEqual(len(source_root_xml.findall("./Package/LibPart")), 1)
        self.assertEqual(
            {
                (
                    require_definition(part).get("designator"),
                    require_definition(part.find("PinNumber")).get("number"),
                )
                for part in source_physical_parts
            },
            {("A", "1"), ("B", "2")},
        )

        native = materialize_root / "device-variant-probe.olb"
        reopened_xml = reopen_root / "reopened.xml"
        runtime = Runtime.discover()
        print(f"Capture direct Device variant XML evidence: {evidence}", flush=True)
        runtime.materialize(source_xml, native, materialize_root / "runtime")
        runtime.export(native, reopened_xml, reopen_root / "runtime")

        reopened = ET.parse(reopened_xml).getroot()
        packages = reopened.findall("Package")
        self.assertEqual(len(packages), 1)
        libparts = packages[0].findall("LibPart")
        self.assertEqual(len(libparts), 1)
        physical_parts = libparts[0].findall("PhysicalPart")
        self.assertEqual(len(physical_parts), 2)
        self.assertEqual(
            {
                (
                    require_definition(part).get("designator"),
                    require_definition(part.find("PinNumber")).get("number"),
                )
                for part in physical_parts
            },
            {(None, "1"), (None, "2")},
        )

        # Capture drops the authored designators in this direct XML import. The
        # reader therefore reports native numeric defaults 1/2 by row order; this
        # observes two rows, not persisted identity labels or same-Unit variants.
        observed = read_symbol(packages[0])
        self.assertEqual(tuple(unit.id for unit in observed.units), ("1", "2"))
        self.assertEqual(
            tuple(
                (mapping.unit, designator, mapping.numbers)
                for mapping, designator in zip(
                    observed.mappings, effective_designators(observed), strict=True
                )
            ),
            (("1", "1", ((0, "1"),)), ("2", "2", ((0, "2"),))),
        )
        view = symbol.units[0].views
        expected_reader_observation = Symbol(
            "Device variant probe",
            "Device variant probe",
            (Unit("1", view), Unit("2", view)),
            mappings=(
                PhysicalMapping("1", ((0, "1"),), "1"),
                PhysicalMapping("2", ((0, "2"),), "2"),
            ),
            numbering=0,
        )
        self.assertEqual(
            symbol_state(observed, expected=expected_reader_observation),
            symbol_state(expected_reader_observation),
        )
