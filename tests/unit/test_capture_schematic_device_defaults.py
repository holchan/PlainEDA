"""Schematic planning preserves omitted multipart device selection."""

import sys
import unittest
import xml.etree.ElementTree as ET
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.geometry import Point
from plaineda.native.capture import flat, topology
from plaineda.native.capture.mapping import (
    cells,
    device_for,
    resolve_native_device,
    unit_for_device,
)
from plaineda.native.capture.materialize import _instance_fields, _occurrences
from plaineda.native.capture.port import NativeCapture
from plaineda.native.capture.schematics import read_design
from plaineda.native.capture.semantics import schematic_state
from plaineda.native.capture.symbols import read_symbol
from plaineda.schematic.connectivity import resolve_pins
from plaineda.schematic.engine import load, write_sources
from plaineda.schematic.model import Instance, Page, PinOverride, Schematic
from plaineda.symbol.model import Library, PhysicalMapping, Pin, Symbol, Unit, View
from plaineda.symbol.source import load as load_symbol
from tests.support import temporary_directory


class SchematicDefaultDeviceTests(unittest.TestCase):
    def dual_amplifier(self):
        return load_symbol(
            ROOT / "docs/examples/symbol/dual-amplifier/symbol.toml"
        ).value

    def test_sparse_authored_order_selects_dual_amplifier_B_by_its_effective_key(self):
        original = self.dual_amplifier()
        symbol = replace(
            original,
            mappings=(
                replace(original.mappings[1], designator=""),
                replace(original.mappings[0], designator=""),
            ),
            numbering=0,
        )
        for device in ("", "1"):
            with self.subTest(device=device), temporary_directory() as root:
                authored = Schematic(
                    "amplifier",
                    "Amplifier",
                    (
                        Page(
                            "main",
                            "main",
                            instances=(
                                Instance("U1", symbol.id, "B", Point(20, 20), device=device),
                            ),
                        ),
                    ),
                    (symbol,),
                )
                source = write_sources(authored, root / "source")
                reloaded = load(source).value
                observed_symbol = reloaded.definitions[0]
                instance = reloaded.pages[0].instances[0]
                self.assertEqual(
                    tuple(
                        (mapping.unit, mapping.designator)
                        for mapping in observed_symbol.mappings
                    ),
                    (("B", ""), ("A", "")),
                )
                self.assertEqual((instance.unit, instance.device), ("B", device))
                pins = resolve_pins(reloaded.pages[0], instance, observed_symbol)
                self.assertEqual(
                    tuple((pin.pin, pin.number) for pin in pins),
                    (("plus", "5"), ("minus", "6"), ("out", "7")),
                )

                plan = NativeCapture(None).plan_schematic(reloaded, root / "plan.xml")
                planned_xml = ET.parse(root / "plan.xml").getroot()
                self.assertEqual(
                    planned_xml.find(".//PartInst/Defn").get("deviceDesignator"), "-1"
                )
                self.assertEqual(
                    schematic_state(plan, expected=reloaded), schematic_state(reloaded)
                )

        with self.assertRaises(PlainEDAError) as wrong_device:
            Schematic(
                "wrong-amplifier",
                "Wrong amplifier",
                (
                    Page(
                        "main",
                        "main",
                        instances=(
                            Instance("U1", symbol.id, "B", Point(20, 20), device="2"),
                        ),
                    ),
                ),
                (symbol,),
            )
        self.assertEqual(wrong_device.exception.diagnostic.code, "INVALID_PHYSICAL_MAPPING")

    def test_explicit_A_device_uses_effective_position_and_duplicate_defaults_are_located(self):
        original = self.dual_amplifier()
        named = replace(
            original,
            mappings=(
                replace(original.mappings[1], designator=""),
                replace(original.mappings[0], designator="2"),
            ),
            numbering=0,
        )
        authored = Schematic(
            "amplifier",
            "Amplifier",
            (
                Page(
                    "main",
                    "main",
                    instances=(
                        Instance("U1", named.id, "A", Point(20, 20), device="2"),
                    ),
                ),
            ),
            (named,),
        )
        with temporary_directory() as root:
            source = write_sources(authored, root / "source")
            resolved = load(source).value
            self.assertEqual(resolved.definitions[0].mappings[0].designator, "")
            self.assertEqual(resolved.definitions[0].mappings[1].designator, "2")
            self.assertEqual(resolved.pages[0].instances[0].device, "2")
            plan = NativeCapture(None).plan_schematic(resolved, root / "plan.xml")
            planned_xml = ET.parse(root / "plan.xml").getroot()
            self.assertEqual(
                planned_xml.find(".//PartInst/Defn").get("deviceDesignator"), "-2"
            )
            self.assertEqual(schematic_state(plan, expected=resolved), schematic_state(resolved))

        with self.assertRaises(PlainEDAError) as duplicate:
            replace(
                named,
                mappings=(named.mappings[0], replace(named.mappings[1], designator="1")),
            )
        self.assertEqual(duplicate.exception.diagnostic.code, "DUPLICATE_ID")
        self.assertEqual(duplicate.exception.diagnostic.location, "mappings[index=1]")
        self.assertIn("'1'", duplicate.exception.diagnostic.message)
        self.assertIn("'B'", duplicate.exception.diagnostic.message)
        self.assertIn("'A'", duplicate.exception.diagnostic.message)

        with temporary_directory() as root:
            symbol_path = root / "symbol.xml"
            NativeCapture(None).plan_symbols(Library((named,)), symbol_path)
            package = ET.parse(symbol_path).getroot().find("Package")
            for definition in package.findall("./LibPart/PhysicalPart/Defn"):
                definition.set("designator", "1")
            with self.assertRaises(PlainEDAError):
                read_symbol(package)

    def test_normal_color_split_keeps_semantic_device_one_and_emits_slot_two(self):
        original = self.dual_amplifier()
        unit_b = next(unit for unit in original.units if unit.id == "B")
        changed_b = replace(
            unit_b,
            views=(replace(unit_b.views[0], color=2), *unit_b.views[1:]),
        )
        symbol = replace(
            original,
            units=tuple(changed_b if unit.id == "B" else unit for unit in original.units),
            mappings=(
                replace(original.mappings[1], designator=""),
                replace(original.mappings[0], designator=""),
            ),
            numbering=0,
        )
        self.assertEqual(len(cells(symbol)), 2)
        source = Schematic(
            "amplifier",
            "Amplifier",
            (
                Page(
                    "main",
                    "main",
                    instances=(Instance("U1", symbol.id, "B", Point(20, 20)),),
                ),
            ),
            (symbol,),
        )
        with temporary_directory() as root:
            planned = NativeCapture(None).plan_schematic(source, root / "plan.xml")
            xml = ET.parse(root / "plan.xml").getroot()
            self.assertEqual(
                xml.find(".//PartInst/Defn").get("deviceDesignator"), "-2"
            )
            package = xml.find(".//Package")
            observed = read_symbol(package)
            mapping, semantic = resolve_native_device(observed, "-2")
            self.assertEqual((semantic, dict(mapping.numbers)[0]), ("1", "5"))
            self.assertEqual(schematic_state(planned, expected=source), schematic_state(source))

    def test_dual_amplifier_symbol_and_schematic_xml_preserve_both_color_variants(self):
        original = self.dual_amplifier()
        for color in (None, 2):
            with self.subTest(normal_color=color), temporary_directory() as root:
                unit_b = next(unit for unit in original.units if unit.id == "B")
                if color is not None:
                    unit_b = replace(
                        unit_b,
                        views=(replace(unit_b.views[0], color=color), *unit_b.views[1:]),
                    )
                symbol = replace(
                    original,
                    units=tuple(unit_b if unit.id == "B" else unit for unit in original.units),
                    mappings=(
                        replace(original.mappings[1], designator=""),
                        replace(original.mappings[0], designator=""),
                    ),
                    numbering=0,
                )
                emitted = tuple(mapping for cell in cells(symbol) for mapping in cell.mappings)
                b_slot = next(index for index, mapping in enumerate(emitted) if mapping.unit == "B")
                self.assertEqual(dict(symbol.mappings[0].numbers)[0], "5")

                symbol_path = root / "symbol.xml"
                NativeCapture(None).plan_symbols(Library((symbol,)), symbol_path)
                package = ET.parse(symbol_path).getroot().find("Package")
                observed_symbol = read_symbol(package)
                designator_pins = {}
                for index in range(len(observed_symbol.mappings)):
                    mapping, designator = resolve_native_device(
                        observed_symbol, str(-(index + 1))
                    )
                    designator_pins[designator] = dict(mapping.numbers)[0]
                self.assertEqual(designator_pins, {"1": "5", "2": "3"})
                selected, designator = resolve_native_device(
                    observed_symbol, str(-(b_slot + 1))
                )
                self.assertEqual((designator, dict(selected.numbers)[0]), ("1", "5"))

                source = Schematic(
                    "amplifier",
                    "Amplifier",
                    (
                        Page(
                            "main",
                            "main",
                            instances=(Instance("U1", symbol.id, "B", Point(20, 20)),),
                        ),
                    ),
                    (symbol,),
                )
                design_path = root / "design.xml"
                planned = NativeCapture(None).plan_schematic(source, design_path)
                design_xml = ET.parse(design_path).getroot()
                self.assertEqual(
                    design_xml.find(".//PartInst/Defn").get("deviceDesignator"),
                    str(-(b_slot + 1)),
                )
                reopened = read_design(design_path)
                instance = reopened.pages[0].instances[0]
                pins = resolve_pins(reopened.pages[0], instance, reopened.definitions[0])
                self.assertEqual(tuple(pin.number for pin in pins), ("5", "6", "7"))
                self.assertEqual(schematic_state(planned, expected=source), schematic_state(source))

    def symbol(self, numbering):
        normal = Pin("normal", "P", 0, Point(0, 0), Point(1, 0))
        left = Pin("left-convert", "LEFT", 5, Point(0, 0), Point(0, 1))
        right = Pin("right-convert", "RIGHT", 7, Point(0, 0), Point(0, 1))
        return Symbol(
            "device",
            "Device",
            (
                Unit("left", (View("normal", (normal,)), View("convert", (left,)))),
                Unit("right", (View("normal", (normal,)), View("convert", (right,)))),
            ),
            mappings=(
                PhysicalMapping("left", ((5, "L"),)),
                PhysicalMapping("right", ((7, "R"),)),
            ),
            homogeneous=False,
            numbering=numbering,
        )

    def test_public_schematic_plan_resolves_omitted_device_by_logical_unit(self):
        for numbering, selectors in ((0, ("1", "2")), (1, ("A", "B"))):
            with self.subTest(numbering=numbering), temporary_directory() as root:
                symbol = self.symbol(numbering)
                self.assertEqual(device_for(symbol, "left"), selectors[0])
                self.assertEqual(device_for(symbol, "right"), selectors[1])
                self.assertEqual(unit_for_device(symbol, selectors[0]).id, "left")
                self.assertEqual(unit_for_device(symbol, selectors[1]).id, "right")

                authored = Schematic(
                    "devices",
                    "Devices",
                    (
                        Page(
                            "main",
                            "main",
                            instances=(
                                Instance(
                                    "U1", symbol.id, "left", Point(10, 10), view="convert"
                                ),
                                Instance(
                                    "U2", symbol.id, "right", Point(20, 10), view="convert"
                                ),
                            ),
                        ),
                    ),
                    (symbol,),
                )
                source = write_sources(authored, root / "source")
                resolved = load(source)
                planned = NativeCapture(None).plan_schematic(
                    resolved.value, root / "plan.xml"
                )
                planned_xml = ET.parse(root / "plan.xml").getroot()
                native_selectors = tuple(
                    node.find("Defn").get("deviceDesignator")
                    for node in planned_xml.findall(".//PartInst")
                )
                self.assertEqual(
                    native_selectors,
                    ("-1", "-2") if numbering == 0 else selectors,
                )
                instances = planned.pages[0].instances
                self.assertEqual(
                    tuple(
                        (item.reference, item.unit, item.device, item.view)
                        for item in instances
                    ),
                    (("U1", selectors[0], "", "convert"),
                     ("U2", selectors[1], "", "convert")),
                )
                self.assertEqual(
                    schematic_state(planned, expected=resolved.value),
                    schematic_state(resolved.value),
                )

                with self.assertRaises(PlainEDAError) as wrong_device:
                    Schematic(
                        "wrong-device",
                        "Wrong Device",
                        (
                            Page(
                                "main",
                                "main",
                                instances=(
                                    Instance(
                                        "U1",
                                        symbol.id,
                                        "left",
                                        Point(0, 0),
                                        device=selectors[1],
                                    ),
                                ),
                            ),
                        ),
                        (symbol,),
                    )
                self.assertEqual(
                    wrong_device.exception.diagnostic.code, "INVALID_PHYSICAL_MAPPING"
                )

    def _multipart_schematic(self, symbol, *, left_device="", right_device=""):
        return Schematic(
            "devices",
            "Devices",
            (
                Page(
                    "main",
                    "main",
                    instances=(
                        Instance(
                            "U1",
                            symbol.id,
                            "left",
                            Point(10, 10),
                            device=left_device,
                            view="convert",
                        ),
                        Instance(
                            "U2",
                            symbol.id,
                            "right",
                            Point(20, 10),
                            device=right_device,
                            view="convert",
                        ),
                    ),
                ),
            ),
            (symbol,),
        )

    def _observation(self, symbol, schematic, left_raw, right_raw):
        topo = topology.Observation(
            pins=(
                topology.NativePin(
                    "main", "main", "U1", 5, "LEFT", "L", Point(10, 11), 0, False, True, left_raw
                ),
                topology.NativePin(
                    "main", "main", "U2", 7, "RIGHT", "R", Point(20, 11), 0, False, True, right_raw
                ),
            ),
            wires=(),
            references=(
                topology.NativeReference("main", "main", "U1", left_raw, False),
                topology.NativeReference("main", "main", "U2", right_raw, False),
            ),
        )
        flat_obs = flat.Observation(
            occurrences=(
                flat.Occurrence("root", "", "main", "", "", "", False),
                flat.Occurrence("u1", "root", "main", "main", "U1", left_raw, True),
                flat.Occurrence("u2", "root", "main", "main", "U2", right_raw, True),
            ),
            pins=(
                flat.Pin("u1", 5, "LEFT", "L", "", False, ""),
                flat.Pin("u2", 7, "RIGHT", "R", "", False, ""),
            ),
            joins=(),
        )
        return topo, flat_obs

    def test_numeric_raw_slot_cannot_alias_negative_explicit_semantic_designator(self):
        base = self.symbol(0)
        for designator in ("-2", "-3", "-01"):
            with self.subTest(designator=designator), temporary_directory() as root:
                named = replace(
                    base,
                    mappings=(replace(base.mappings[0], designator=designator), base.mappings[1]),
                )
                source = self._multipart_schematic(named, left_device=designator)
                capture = NativeCapture(None)
                plan_path = root / "plan.xml"
                planned = capture.plan_schematic(source, plan_path)
                self.assertEqual(planned.pages[0].instances[0].device, designator)

                good_topo, good_flat = self._observation(named, source, "-1", "-2")
                xml_bytes = plan_path.read_bytes()
                runtime = Mock()
                runtime.export.side_effect = (
                    lambda _, dst, _dir, payload=xml_bytes: dst.write_bytes(payload)
                )
                with (
                    patch("plaineda.native.capture.port.topology.observe", return_value=good_topo),
                    patch("plaineda.native.capture.port.flat.observe", return_value=good_flat),
                ):
                    observed = NativeCapture(runtime).observe_schematic(root / "in.dsn", root / "o")
                    capture.verify_topology(source, observed)
                    capture.verify_flat(source, root / "in.dsn", root / "f")
                    self.assertEqual(
                        schematic_state(observed.value, expected=source),
                        schematic_state(source),
                    )

                bad_topo, bad_flat = self._observation(named, source, designator, "-2")
                with (
                    patch("plaineda.native.capture.port.topology.observe", return_value=bad_topo),
                    self.assertRaises(PlainEDAError) as topo_exc,
                ):
                    NativeCapture(runtime).observe_schematic(root / "in.dsn", root / "bad-o")
                self.assertEqual(topo_exc.exception.diagnostic.code, "NATIVE_HIERARCHY_MISMATCH")

                with (
                    patch("plaineda.native.capture.port.flat.observe", return_value=bad_flat),
                    self.assertRaises(PlainEDAError) as flat_exc,
                ):
                    capture.verify_flat(source, root / "in.dsn", root / "bad-f")
                self.assertEqual(flat_exc.exception.diagnostic.code, "NATIVE_HIERARCHY_MISMATCH")

    def test_opaque_negative_selector_remains_valid_for_non_numeric_numbering(self):
        for numbering, right_raw in ((1, "B"), (2, "RIGHT")):
            with self.subTest(numbering=numbering), temporary_directory() as root:
                base = self.symbol(numbering)
                named = replace(
                    base,
                    mappings=(
                        replace(base.mappings[0], designator="-2"),
                        replace(base.mappings[1], designator=right_raw),
                    ),
                )
                source = self._multipart_schematic(
                    named, left_device="-2", right_device=right_raw
                )
                capture = NativeCapture(None)
                plan_path = root / "plan.xml"
                capture.plan_schematic(source, plan_path)
                topo, flat_obs = self._observation(named, source, "-2", right_raw)
                xml_bytes = plan_path.read_bytes()
                runtime = Mock()
                runtime.export.side_effect = (
                    lambda _, dst, _dir, payload=xml_bytes: dst.write_bytes(payload)
                )
                with (
                    patch("plaineda.native.capture.port.topology.observe", return_value=topo),
                    patch("plaineda.native.capture.port.flat.observe", return_value=flat_obs),
                ):
                    observed = NativeCapture(runtime).observe_schematic(root / "in.dsn", root / "o")
                    capture.verify_topology(source, observed)
                    capture.verify_flat(source, root / "in.dsn", root / "f")

    def test_ambiguous_same_page_same_refdes_numeric_raw_slot_refuses(self):
        base = self.symbol(0)
        first = replace(
            base,
            mappings=(replace(base.mappings[0], designator="LEFT"), base.mappings[1]),
        )
        second = replace(
            first,
            id="other",
            name="Other",
            mappings=(replace(first.mappings[0], designator="OTHER"), first.mappings[1]),
        )
        source = Schematic(
            "ambiguous",
            "Ambiguous",
            (
                Page(
                    "main",
                    "main",
                    instances=(
                        Instance(
                            "U1", first.id, "left", Point(10, 10), device="LEFT", view="convert"
                        ),
                        Instance(
                            "U1", second.id, "left", Point(20, 10), device="OTHER", view="convert"
                        ),
                    ),
                ),
            ),
            (first, second),
        )
        ambiguous_flat = flat.Observation(
            occurrences=(
                flat.Occurrence("root", "", "main", "", "", "", False),
                flat.Occurrence("u1a", "root", "main", "main", "U1", "-1", True),
                flat.Occurrence("u1b", "root", "main", "main", "U1", "-1", True),
            ),
            pins=(),
            joins=(),
        )
        with (
            temporary_directory() as root,
            patch("plaineda.native.capture.port.flat.observe", return_value=ambiguous_flat),
            self.assertRaises(PlainEDAError) as caught,
        ):
            NativeCapture(None).verify_flat(source, root / "in.dsn", root / "f")
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_HIERARCHY_MISMATCH")

    def test_numeric_dbo_field_writer_and_occurrence_owner_use_native_slots(self):
        numeric = self.symbol(0)
        alpha = self.symbol(1)
        page = Page(
            "main",
            "main",
            instances=(
                Instance(
                    "U1",
                    numeric.id,
                    "left",
                    Point(10, 10),
                    view="convert",
                    reference_fixed=True,
                    properties=Table((("Note", " spaced "),)),
                    pins=(
                        PinOverride(
                            "left-convert",
                            number="L1",
                            properties=Table((("PinNote", 'q"1'),)),
                        ),
                    ),
                ),
                Instance("U2", numeric.id, "right", Point(20, 10), view="convert"),
            ),
        )
        fields_script = "\n".join(_instance_fields(page, (numeric,)))
        self.assertIn('[DboTclHelper_sGetConstCharPtr $device] eq "-1"', fields_script)
        self.assertNotIn('[DboTclHelper_sGetConstCharPtr $device] eq "1"', fields_script)
        self.assertIn("SetUserEditAttributeOnProp", fields_script)
        self.assertIn(
            'SetEffectivePropStringValue [DboTclHelper_sMakeCString "Note"] '
            '[DboTclHelper_sMakeCString " spaced "]',
            fields_script,
        )
        self.assertIn('SetPinNumber [DboTclHelper_sMakeCString "L1"]', fields_script)
        self.assertIn(
            'SetEffectivePropStringValue [DboTclHelper_sMakeCString "PinNote"] '
            '[DboTclHelper_sMakeCString "q\\"1"]',
            fields_script,
        )

        for sym, expected_devices in ((numeric, ("-1", "-2")), (alpha, ("A", "B"))):
            with self.subTest(numbering=sym.numbering), temporary_directory() as root:
                sch = self._multipart_schematic(sym)
                runtime = Mock()
                runtime.run.return_value = ""
                _occurrences(sch, root / "design.dsn", runtime, root / "occ")
                occ_script = runtime.run.call_args[0][0]
                for slot in expected_devices:
                    self.assertIn(f'[pe_text $device] eq "{slot}"', occ_script)
                if sym.numbering == 0:
                    self.assertNotIn('[pe_text $device] eq "1"', occ_script)
                    self.assertNotIn('[pe_text $device] eq "2"', occ_script)


if __name__ == "__main__":
    unittest.main()
