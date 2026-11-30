"""Reference assignment intent survives sparse source and independent scoped observation."""

import sys
import unittest
import xml.etree.ElementTree as ET
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.application import capture_bindings
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Point
from plaineda.native.capture import reference_assignment
from plaineda.native.capture.schematics import read_design, write_design
from plaineda.native.capture.semantics import schematic_state
from plaineda.native.capture.topology import NativeReference, decode
from plaineda.native.capture.xml import Reader, element, read_displays, require_definition
from plaineda.schematic.engine import build, load, write_sources
from plaineda.schematic.model import Instance, Page, Schematic, instance_data, instance_from_data
from plaineda.symbol.model import Display, PhysicalMapping, Pin, Symbol, Unit, View
from tests.support import temporary_directory
from tests.unit.test_capture_port import FakeCapture

BINDINGS = capture_bindings()


def scenario(*, fixed=True, display=True):
    symbol = Symbol(
        "leaf",
        "Leaf",
        (Unit("main", (View("normal", (Pin("p", "P", 0, Point(0, 0), Point(0, 0)),)),)),),
        mappings=(PhysicalMapping("main", ((0, "1"),), designator="A"),),
    )
    instance = Instance(
        "U1",
        "leaf",
        "main",
        Point(100, 100),
        reference_fixed=fixed,
        displays=(Display("Part Reference", Point(0, -10)),) if display else (),
    )
    return Schematic("s", "Reference assignment", (Page("p", "Page", (instance,)),), (symbol,))


class CaptureReferenceAssignmentTests(unittest.TestCase):
    def test_unit_mapping_determines_omitted_device_and_rejects_conflict(self):
        value = scenario()
        page = value.pages[0]

        def selected(device):
            return replace(
                value,
                pages=(replace(page, instances=(replace(page.instances[0], device=device),)),),
            )

        self.assertEqual(schematic_state(value), schematic_state(selected("A")))
        with self.assertRaises(PlainEDAError) as caught:
            selected("B")
        self.assertEqual(caught.exception.diagnostic.code, "INVALID_PHYSICAL_MAPPING")

    def test_source_keeps_fixed_intent_sparse_and_rejects_non_boolean(self):
        for fixed in (False, True):
            with self.subTest(fixed=fixed), temporary_directory() as root:
                source = write_sources(scenario(fixed=fixed), root / "authored")
                self.assertEqual(load(source).value.pages[0].instances[0].reference_fixed, fixed)
                authored = "".join(path.read_text() for path in source.parent.rglob("*.toml"))
                self.assertEqual("reference_fixed" in authored, fixed)
        raw = instance_data(scenario().pages[0].instances[0])
        for invalid in (1, "true"):
            with self.subTest(invalid=invalid), self.assertRaises(PlainEDAError):
                instance_from_data(raw.with_field("reference_fixed", invalid))

    def test_xml_carries_only_visible_reference_assignment(self):
        for visible in (True, False):
            value = scenario(display=visible)
            with self.subTest(visible=visible), temporary_directory() as root:
                path = root / "plan.xml"
                write_design(value, path)
                decoded = read_design(path)
                self.assertEqual(decoded.pages[0].instances[0].reference_fixed, visible)
                planned = reference_assignment.plan(value, decoded)
                self.assertTrue(planned.pages[0].instances[0].reference_fixed)
                self.assertEqual(
                    planned.pages[0].instances[0].displays, value.pages[0].instances[0].displays
                )

    def test_unknown_property_edit_flags_remain_protective(self):
        value = scenario()
        with temporary_directory() as root:
            path = root / "plan.xml"
            write_design(value, path)
            document = ET.parse(path)
            display = require_definition(document.getroot().find(".//PartInstDisplayProp"))
            display.set("name", "Value")
            document.write(path, encoding="utf-8", xml_declaration=True)
            with self.assertRaises(PlainEDAError) as caught:
                read_design(path)
            self.assertEqual(
                caught.exception.diagnostic.code, "CAPTURE_DISPLAY_EDIT_UNCHARACTERIZED"
            )

    def test_invalid_and_contradictory_display_assignment_states_refuse(self):
        for flags, code in (
            (("2",), "INVALID_NATIVE_VALUE"),
            (("0", "1"), "CAPTURE_DISPLAY_EDIT_CONFLICT"),
        ):
            owner = ET.Element("Owner")
            ET.SubElement(owner, "Defn")
            for flag in flags:
                element(owner, "Display", name="Part Reference", useredit=flag)
            with self.subTest(flags=flags), self.assertRaises(PlainEDAError) as caught:
                read_displays(Reader(owner), "Display")
            self.assertEqual(caught.exception.diagnostic.code, code)

    def test_reference_facts_require_exact_arity_and_boolean(self):
        fields = ["main", "Page", "U1", "A", "1"]

        def packet(values):
            return "PLAINEDA_FACT\tREFERENCE\t" + "\t".join(v.encode().hex() for v in values)

        self.assertEqual(
            decode(packet(fields)).references, (NativeReference("main", "Page", "U1", "A", True),)
        )
        for invalid in (fields[:-1], [*fields[:-1], "2"]):
            with self.subTest(invalid=invalid), self.assertRaises(PlainEDAError):
                decode(packet(invalid))

    def test_invisible_reference_state_comes_from_native_facts(self):
        value = scenario(fixed=False, display=False)
        fixed = NativeReference("main", "Page", "U1", "A", True)
        actual = reference_assignment.observed(value, (fixed,))
        self.assertTrue(actual.pages[0].instances[0].reference_fixed)
        self.assertEqual(actual.pages[0].instances[0].displays, ())
        self.assertFalse(value.pages[0].instances[0].reference_fixed)
        for bad in ((), (fixed, fixed), (replace(fixed, device="B"),)):
            with self.subTest(facts=bad), self.assertRaises(PlainEDAError):
                reference_assignment.observed(value, bad)

    def test_same_immutable_instance_on_distinct_pages_keeps_independent_flags(self):
        value = scenario(fixed=False, display=False)
        page = value.pages[0]
        value = replace(value, pages=(page, replace(page, id="other", name="Other")))
        actual = reference_assignment.observed(
            value,
            (
                NativeReference("main", "Page", "U1", "A", True),
                NativeReference("main", "Other", "U1", "A", False),
            ),
        )
        self.assertEqual(tuple(p.instances[0].reference_fixed for p in actual.pages), (True, False))

    def test_explicit_xml_assignment_cannot_be_overwritten_by_plan_or_observer(self):
        value = scenario()
        page = value.pages[0]
        changed = replace(
            value,
            pages=(replace(page, instances=(replace(page.instances[0], reference_fixed=False),)),),
        )
        with self.assertRaises(PlainEDAError):
            reference_assignment.plan(value, changed)
        with self.assertRaises(PlainEDAError):
            reference_assignment.observed(
                value, (NativeReference("main", "Page", "U1", "A", False),)
            )
        with self.assertRaises(PlainEDAError):
            reference_assignment.plan(changed, value)

    def test_local_fixed_reference_is_explicitly_gated(self):
        unit = Unit("block")
        instance = Instance("X1", unit, "block", Point(0, 0), reference_fixed=True)
        value = Schematic("s", "Local", (Page("p", "Page", (instance,)),))
        with self.assertRaises(PlainEDAError) as caught:
            reference_assignment.plan(value, value)
        self.assertEqual(
            caught.exception.diagnostic.code, "CAPTURE_REFERENCE_FIXED_LOCAL_UNSUPPORTED"
        )

    def test_changed_reference_intent_preserves_existing_native_output(self):
        value = scenario()

        class ClearedAssignment(FakeCapture):
            def observe_schematic(self, native, directory):
                observed = super().observe_schematic(native, directory)
                page = observed.value.pages[0]
                return replace(
                    observed,
                    value=replace(
                        observed.value,
                        pages=(
                            replace(
                                page, instances=(replace(page.instances[0], reference_fixed=False),)
                            ),
                        ),
                    ),
                )

        with temporary_directory() as root:
            source = write_sources(value, root / "authored")
            native = root / "previous.dsn"
            native.write_bytes(b"unextracted native edits")
            with self.assertRaises(PlainEDAError) as caught:
                build(
                    source,
                    native,
                    root / "state",
                    ClearedAssignment(value),
                    BINDINGS.schematic_projection,
                    replace=True,
                )
            self.assertEqual(caught.exception.diagnostic.code, "NATIVE_SEMANTIC_MISMATCH")
            self.assertEqual(native.read_bytes(), b"unextracted native edits")
