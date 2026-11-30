"""Logical multipart semantics and independent native-plan correspondence."""

import sys
import unittest
import xml.etree.ElementTree as ET
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps
from plaineda.core.geometry import Point
from plaineda.native.capture.mapping import (
    cells,
    device_for,
    resolve_native_device,
    unit_for_device,
)
from plaineda.native.capture.materialize import _artwork, _display_properties
from plaineda.native.capture.port import NativeCapture
from plaineda.native.capture.schematics import read_instance, write_instance
from plaineda.native.capture.semantics import symbol_state
from plaineda.native.capture.symbols import read_symbol, write_symbol
from plaineda.native.capture.xml import Reader, element, read_font
from plaineda.schematic.connectivity import resolve_pins
from plaineda.schematic.model import (
    Instance,
    Page,
    PinOverride,
    Schematic,
    instance_data,
    instance_from_data,
)
from plaineda.symbol.model import (
    Display,
    Label,
    Library,
    PhysicalMapping,
    Pin,
    Symbol,
    Unit,
    View,
    data,
    effective_designators,
    from_data,
)
from tests.support import temporary_directory


class LogicalPartTests(unittest.TestCase):
    def test_symbol_text_color_roundtrips_in_source_xml_but_stays_native_gated(self):
        labels = tuple(
            Label(name, point, color=color, bounds=(point, point))
            for name, point, color in (
                ("Default", Point(D(1), D(2)), 48),
                ("Warning", Point(D(3), D(4)), 0),
                ("Accent", Point(D(5), D(6)), 16711680),
            )
        )
        symbol = Symbol(
            "colored-labels",
            "Colored labels",
            (Unit("main", (View("normal", labels=labels),)),),
        )

        authored = from_data(data(symbol))
        self.assertEqual(authored, symbol)
        root = ET.Element("Library")
        write_symbol(root, symbol)
        comments = root.findall(".//NormalView/CommentText")
        self.assertEqual(
            tuple(node.find("Defn").get("color") for node in comments),
            (None, "0", "16711680"),
        )
        self.assertEqual(symbol_state(read_symbol(root.find("Package"))), symbol_state(symbol))

        with self.assertRaises(PlainEDAError) as caught:
            _artwork(symbol.units[0].views[0], Path("."))
        self.assertEqual(
            caught.exception.diagnostic.code, "CAPTURE_SYMBOL_TEXT_PRESENTATION_UNSUPPORTED"
        )

    def test_value_if_present_display_persists_native_mask_only_when_authored(self):
        conditional = Display(
            "PART_NUMBER",
            Point(0, 0),
            mode=4,
            value_if_present=True,
        )
        ordinary = Display("PART_NUMBER", Point(0, 0), mode=2)

        conditional_script = "\n".join(_display_properties((conditional,)))
        ordinary_script = "\n".join(_display_properties((ordinary,)))

        self.assertIn("$display SetDisplayType 4", conditional_script)
        self.assertIn("$display SetBitmask $::DboBaseObject_MASK_VALUE_IFVALUE", conditional_script)
        self.assertNotIn("MASK_VALUE_IFVALUE", ordinary_script)

    def test_value_if_present_display_roundtrips_through_olb_xml(self):
        display = Display(
            "PART_NUMBER",
            Point(0, 0),
            mode=4,
            value_if_present=True,
        )
        value = Symbol(
            "conditional-display",
            "Conditional Display",
            (Unit("main", (View("normal", displays=(display,)),)),),
        )
        self.assertEqual(from_data(data(value)), value)
        self.assertIn("value_if_present = true", dumps(data(value)))
        root = ET.Element("Library")
        write_symbol(root, value)

        encoded = root.find(".//PropDispType/Defn")
        if encoded is None:
            self.fail("The OLB writer omitted the display definition.")
        self.assertEqual(encoded.get("ValueIfValueExist"), "1")
        package = root.find("Package")
        if package is None:
            self.fail("The OLB writer omitted the package.")
        observed = read_symbol(package)
        self.assertEqual(symbol_state(observed), symbol_state(value))

    def test_native_italic_truth_encoding_does_not_relax_other_boolean_fields(self):
        for value in (0, 1, 255):
            root = ET.Element("Root")
            node = element(root, "PropFont", name="Arial", italic=value)
            self.assertEqual(read_font(node).italic, value != 0)
        for value in (-1, 2, 256):
            root = ET.Element("Root")
            with self.subTest(value=value), self.assertRaises(PlainEDAError):
                read_font(element(root, "PropFont", name="Arial", italic=value))
        root = ET.Element("Root")
        with self.assertRaises(PlainEDAError):
            Reader(element(root, "Pin", visible=255)).boolean("visible")

    def setUp(self):
        self.pin = Pin("input", "IN", 0, Point(D(10), D(0)), Point(D(0), D(0)))
        self.view = View("normal", (self.pin,))
        self.symbol = Symbol(
            "quad",
            "Quad",
            tuple(Unit(part, (self.view,)) for part in "ABCD"),
            mappings=tuple(
                PhysicalMapping(part, ((0, str(i + 1)),), part, ((0, 1),))
                for i, part in enumerate("ABCD")
            ),
            numbering=1,
        )

    def test_homogeneous_parts_share_one_cell(self):
        self.assertEqual(len(cells(self.symbol)), 1)
        root = ET.Element("Lib")
        write_symbol(root, self.symbol)
        node = root.find("Package")
        self.assertIsNotNone(node)
        self.assertEqual(len(node.findall("LibPart")), 1)
        self.assertEqual(len(node.findall("./LibPart/PhysicalPart")), 4)
        self.assertEqual(symbol_state(read_symbol(node)), symbol_state(self.symbol))

    def test_authored_mapping_order_survives_split_cell_xml_and_numeric_slot_order(self):
        unit_a = Unit("A", (self.view,))
        unit_b = Unit("B", (replace(self.view, color=2),))
        reversed_rows = Symbol(
            "reversed",
            "Reversed",
            (unit_a, unit_b),
            mappings=(
                PhysicalMapping("B", ((0, "5"),)),
                PhysicalMapping("A", ((0, "3"),)),
            ),
            numbering=0,
        )
        self.assertEqual(len(cells(reversed_rows)), 2)
        with temporary_directory() as root:
            path = root / "split.xml"
            observed = NativeCapture(None).plan_symbols(Library((reversed_rows,)), path).symbols[0]
            package = ET.parse(path).getroot().find("Package")
            physical = package.findall("./LibPart/PhysicalPart/Defn")
            self.assertEqual(
                tuple(item.get("designator") for item in physical), ("2", "1")
            )
            self.assertEqual(
                symbol_state(observed, expected=reversed_rows), symbol_state(reversed_rows)
            )
            mapping, semantic = resolve_native_device(observed, "-2")
            self.assertEqual((mapping.unit, semantic, dict(mapping.numbers)[0]), ("1", "1", "5"))

            exchanged = ET.parse(path).getroot()
            package = exchanged.find("Package")
            pin_rows = package.findall("./LibPart/PhysicalPart/PinNumber/Defn")
            first_number = pin_rows[0].get("number")
            second_number = pin_rows[1].get("number")
            pin_rows[0].set("number", second_number)
            pin_rows[1].set("number", first_number)
            changed = read_symbol(package)
            self.assertNotEqual(
                symbol_state(changed, expected=reversed_rows), symbol_state(reversed_rows)
            )

            restored_order = replace(
                reversed_rows,
                mappings=(
                    replace(reversed_rows.mappings[1], designator=""),
                    replace(reversed_rows.mappings[0], designator=""),
                ),
            )
            restored_path = root / "restored.xml"
            restored = NativeCapture(None).plan_symbols(
                Library((restored_order,)), restored_path
            ).symbols[0]
            mapping, semantic = resolve_native_device(restored, "-1")
            self.assertEqual((mapping.unit, semantic, dict(mapping.numbers)[0]), ("1", "1", "3"))

    def test_homogeneous_devices_use_pin_positions_to_share_render_cells(self):
        first = replace(self.pin, id="a-input", position=0)
        second = replace(self.pin, id="a-output", position=4, name="OUT", hotspot=Point(0, 20))
        sibling_first = replace(first, id="b-input")
        sibling_second = replace(second, id="b-output")
        symbol = replace(
            self.symbol,
            units=(
                Unit("A", (View("normal", (second, first)),)),
                Unit("B", (View("normal", (sibling_first, sibling_second)),)),
            ),
            mappings=(
                PhysicalMapping("A", ((0, "1"), (4, "2")), "A", excluded=(4,)),
                PhysicalMapping("B", ((0, "3"), (4, "4")), "B", swaps=((4, 2),)),
            ),
        )

        self.assertEqual([pin.position for pin in symbol.units[0].views[0].pins], [0, 4])
        self.assertEqual(len(cells(symbol)), 1)
        self.assertEqual(from_data(data(symbol)), symbol)
        root = ET.Element("Library")
        write_symbol(root, symbol)
        package = root[0]
        self.assertEqual(len(package.findall("LibPart")), 1)
        observed = read_symbol(package)
        self.assertEqual(symbol_state(observed), symbol_state(symbol))

        page = Page("p", "Page")
        a = Instance("U1", symbol.id, "A", Point(100, 100), device="A")
        b = replace(a, unit="B", reference="U2", device="B")
        self.assertEqual([pin.number for pin in resolve_pins(page, a, symbol)], ["1"])
        self.assertEqual([pin.number for pin in resolve_pins(page, b, symbol)], ["3", "4"])
        self.assertEqual(observed.mappings[0].excluded, (4,))
        self.assertEqual(observed.mappings[1].swaps, ((4, 2),))

        changed_mapping = replace(symbol.mappings[0], excluded=(0,))
        different_terminal = replace(symbol, mappings=(changed_mapping, symbol.mappings[1]))
        self.assertEqual(len(cells(different_terminal)), 1)
        self.assertEqual([pin.number for pin in resolve_pins(page, a, different_terminal)], ["2"])
        self.assertEqual(
            [pin.number for pin in resolve_pins(page, b, different_terminal)], ["3", "4"]
        )
        self.assertNotEqual(symbol_state(different_terminal), symbol_state(symbol))

        changed_pin = replace(second, name="OTHER")
        changed = replace(
            symbol,
            units=(Unit("A", (View("normal", (changed_pin, first)),)), symbol.units[1]),
        )
        self.assertEqual(len(cells(changed)), 2)
        self.assertNotEqual(symbol_state(changed), symbol_state(symbol))

    def test_alias_order_is_derived_but_membership_and_spelling_are_authored(self):
        first = replace(self.symbol, aliases=("Zeta", "alpha", "Beta"))
        second = replace(self.symbol, aliases=("Beta", "Zeta", "alpha"))
        self.assertEqual(first.aliases, ("Beta", "Zeta", "alpha"))
        self.assertEqual(dumps(data(first)), dumps(data(second)))
        root = ET.Element("Lib")
        write_symbol(root, first)
        node = root[0]
        aliases = node.findall("PackageAlias")
        for alias in aliases:
            node.remove(alias)
        node.extend(reversed(aliases))
        self.assertEqual(symbol_state(read_symbol(node)), symbol_state(first))
        self.assertNotEqual(symbol_state(first), symbol_state(replace(first, aliases=("Beta",))))
        self.assertNotEqual(symbol_state(first), symbol_state(replace(first, aliases=("beta",))))
        with self.assertRaises(PlainEDAError):
            replace(first, aliases=("Beta", "Beta"))

    def test_native_cell_name_is_not_a_logical_identity(self):
        root = ET.Element("Lib")
        write_symbol(root, self.symbol)
        node = root.find("Package")
        node.find("./LibPart/Defn").set("CellName", "arbitrary-native-name")
        self.assertEqual(tuple(unit.id for unit in read_symbol(node).units), tuple("ABCD"))

    def test_absent_native_designators_follow_package_numbering(self):
        root = ET.Element("Lib")
        write_symbol(root, self.symbol)
        node = root.find("Package")
        for definition in node.findall("./LibPart/PhysicalPart/Defn"):
            definition.attrib.pop("designator", None)
        self.assertEqual(symbol_state(read_symbol(node)), symbol_state(self.symbol))

    def test_positional_alphabetic_defaults_continue_after_Z_and_single_default_stays_empty(self):
        units = tuple(Unit(f"U{index}", (self.view,)) for index in range(27))
        symbol = Symbol(
            "alphabetic",
            "Alphabetic",
            units,
            mappings=tuple(PhysicalMapping(unit.id) for unit in units),
            numbering=1,
        )
        designators = effective_designators(symbol)
        self.assertEqual(designators[:2], ("A", "B"))
        self.assertEqual(designators[25:27], ("Z", "AA"))
        single = Symbol(
            "single",
            "Single",
            (Unit("main", (self.view,)),),
            mappings=(PhysicalMapping("main"),),
            numbering=0,
        )
        self.assertEqual(effective_designators(single), ("",))

    def test_default_numbered_multipart_xml_reconstructs_convert_device_selection(self):
        pin = Pin("shared", "P", 0, Point(0, 0), Point(1, 0))
        left_convert = Pin("left-convert", "LEFT", 5, Point(0, 0), Point(0, 1))
        right_convert = Pin("right-convert", "RIGHT", 7, Point(0, 0), Point(0, 1))
        units = (
            Unit("left", (View("normal", (pin,)), View("convert", (left_convert,)))),
            Unit("right", (View("normal", (pin,)), View("convert", (right_convert,)))),
        )
        for numbering, designators in ((0, ("1", "2")), (1, ("A", "B"))):
            with self.subTest(numbering=numbering):
                authored = Symbol(
                    "defaults",
                    "Defaults",
                    units,
                    mappings=(
                        PhysicalMapping("left", ((5, "L"),)),
                        PhysicalMapping("right", ((7, "R"),)),
                    ),
                    numbering=numbering,
                )
                library = ET.Element("Library")
                write_symbol(library, authored)
                package = library.find("Package")
                if package is None:
                    self.fail("The writer omitted the package.")
                physical_parts = package.findall("./LibPart/PhysicalPart")
                self.assertEqual(len(physical_parts), 2)
                self.assertTrue(
                    all("designator" not in node.find("Defn").attrib for node in physical_parts)
                )

                observed = read_symbol(package)
                self.assertEqual(tuple(unit.id for unit in observed.units), designators)
                self.assertEqual(symbol_state(observed), symbol_state(authored))
                self.assertEqual(
                    tuple(mapping.numbers for mapping in observed.mappings),
                    (((5, "L"),), ((7, "R"),)),
                )
                for designator, pin_name, number in zip(
                    designators,
                    ("LEFT", "RIGHT"),
                    ("L", "R"),
                    strict=True,
                ):
                    selected = unit_for_device(observed, designator)
                    self.assertEqual(selected.id, designator)
                    self.assertEqual(device_for(observed, selected.id), designator)
                    instance = Instance(
                        "U1",
                        observed.id,
                        selected.id,
                        Point(0, 0),
                        view="convert",
                        device=designator,
                    )
                    resolved = resolve_pins(Page("page", "Page"), instance, observed)
                    self.assertEqual(
                        tuple((pin.name, pin.number) for pin in resolved),
                        ((pin_name, number),),
                    )
                    node = ET.Element("Page")
                    write_instance(node, instance, (observed,), 1)
                    reconstructed, _ = read_instance(node[0], (observed,))
                    self.assertEqual(
                        (reconstructed.unit, reconstructed.view, reconstructed.device),
                        (designator, "convert", ""),
                    )

                changed_mapping = replace(
                    authored.mappings[0], numbers=((5, "wrong"),)
                )
                changed = replace(
                    authored, mappings=(changed_mapping, *authored.mappings[1:])
                )
                self.assertNotEqual(symbol_state(observed), symbol_state(changed))
                changed_selector = replace(authored.mappings[0], designator="X")
                wrong_device = replace(
                    authored, mappings=(changed_selector, *authored.mappings[1:])
                )
                self.assertNotEqual(symbol_state(observed), symbol_state(wrong_device))

    def test_default_numbering_2_still_requires_explicit_multipart_selectors(self):
        mappings = tuple(
            replace(mapping, designator="") for mapping in self.symbol.mappings
        )
        generated = replace(self.symbol, mappings=mappings, numbering=1)
        library = ET.Element("Library")
        write_symbol(library, generated)
        package = library.find("Package")
        if package is None:
            self.fail("The writer omitted the package.")
        package.find("Defn").set("alphabeticNumbering", "2")
        with self.assertRaises(PlainEDAError) as reader_error:
            read_symbol(package)
        self.assertEqual(
            reader_error.exception.diagnostic.code, "CAPTURE_DEVICE_NUMBERING_UNSUPPORTED"
        )

        invalid = replace(self.symbol, mappings=mappings, numbering=2)
        with self.assertRaises(PlainEDAError) as caught:
            write_symbol(ET.Element("Library"), invalid)
        self.assertEqual(
            caught.exception.diagnostic.code, "CAPTURE_DEVICE_NUMBERING_UNSUPPORTED"
        )

    def test_explicit_and_defaulted_device_selectors_cannot_collide(self):
        for numbering, collision in ((0, "2"), (1, "B")):
            with self.subTest(numbering=numbering):
                with self.assertRaises(PlainEDAError) as caught:
                    replace(
                        self.symbol,
                        numbering=numbering,
                        mappings=(
                            replace(self.symbol.mappings[0], designator=collision),
                            replace(self.symbol.mappings[1], designator=""),
                            *self.symbol.mappings[2:],
                        ),
                    )
                self.assertEqual(
                    caught.exception.diagnostic.code, "DUPLICATE_ID"
                )
                self.assertIn(collision, caught.exception.diagnostic.message)
                self.assertEqual(caught.exception.diagnostic.location, "mappings[index=1]")

    def test_uncharacterized_numbering_is_refused_before_package_write(self):
        for numbering in (False, True, -1, 3, 255):
            with self.subTest(numbering=numbering):
                root = ET.Element("Lib")
                invalid = replace(self.symbol, numbering=numbering)

                with self.assertRaises(PlainEDAError) as caught:
                    write_symbol(root, invalid)

                self.assertEqual(
                    caught.exception.diagnostic.code, "CAPTURE_DEVICE_NUMBERING_UNSUPPORTED"
                )
                self.assertEqual(list(root), [])

    def test_default_multipart_numbering_requires_explicit_device_names(self):
        mappings = (
            replace(self.symbol.mappings[0], designator=""),
            *self.symbol.mappings[1:],
        )
        invalid = replace(self.symbol, mappings=mappings, numbering=2)
        root = ET.Element("Lib")

        with self.assertRaises(PlainEDAError) as caught:
            write_symbol(root, invalid)

        self.assertEqual(caught.exception.diagnostic.code, "CAPTURE_DEVICE_NUMBERING_UNSUPPORTED")
        self.assertIn("1", caught.exception.diagnostic.location)
        self.assertEqual(list(root), [])

    def test_explicit_multipart_designators_allow_default_numbering_mode(self):
        value = replace(self.symbol, numbering=2)
        root = ET.Element("Lib")

        write_symbol(root, value)
        node = root.find("Package")

        if node is None:
            self.fail("The symbol writer omitted its Package.")
        self.assertEqual(symbol_state(read_symbol(node)), symbol_state(value))

    def test_reader_rejects_unknown_numbering_even_when_designators_are_explicit(self):
        root = ET.Element("Lib")
        write_symbol(root, self.symbol)
        package = root.find("Package")
        if package is None:
            self.fail("The symbol writer omitted its Package.")
        definition = package.find("Defn")
        if definition is None:
            self.fail("The package writer omitted its definition.")
        definition.set("alphabeticNumbering", "3")

        with self.assertRaises(PlainEDAError) as caught:
            read_symbol(package)

        self.assertEqual(caught.exception.diagnostic.code, "CAPTURE_DEVICE_NUMBERING_UNSUPPORTED")

    def test_reader_rejects_default_multipart_numbering_with_missing_designator(self):
        root = ET.Element("Lib")
        write_symbol(root, self.symbol)
        package = root.find("Package")
        if package is None:
            self.fail("The symbol writer omitted its Package.")
        definition = package.find("Defn")
        if definition is None:
            self.fail("The package writer omitted its definition.")
        definition.set("alphabeticNumbering", "2")
        physical_definition = package.find("./LibPart/PhysicalPart/Defn")
        if physical_definition is None:
            self.fail("The package writer omitted a PhysicalPart definition.")
        physical_definition.attrib.pop("designator", None)

        with self.assertRaises(PlainEDAError) as caught:
            read_symbol(package)

        self.assertEqual(caught.exception.diagnostic.code, "CAPTURE_DEVICE_NUMBERING_UNSUPPORTED")

    def test_changed_part_rendering_separates_cells(self):
        changed = replace(self.view, pins=(replace(self.pin, name="OTHER"),))
        symbol = replace(self.symbol, units=(*self.symbol.units[:3], Unit("D", (changed,))))
        self.assertEqual(len(cells(symbol)), 2)
        self.assertEqual(unit_for_device(symbol, "D").views, (changed,))

    def test_convert_interface_and_overrides_use_the_selected_view(self):
        convert_pin = replace(self.pin, id="alternate", name="ALT", position=2)
        unit = Unit("main", (self.view, View("convert", (convert_pin,))))
        mapping = PhysicalMapping("main", ((0, "1"), (2, "3")))
        symbol = Symbol("s", "S", (unit,), mappings=(mapping,))
        self.assertEqual(unit.positions, frozenset({0, 2}))
        self.assertEqual(from_data(data(symbol)), symbol)
        root = ET.Element("Lib")
        write_symbol(root, symbol)
        self.assertEqual(symbol_state(read_symbol(root[0])), symbol_state(symbol))
        instance = Instance(
            "U1",
            "s",
            "main",
            Point(0, 0),
            view="convert",
            pins=(PinOverride("alternate", number="9"),),
        )
        schematic = Schematic("s", "S", (Page("p", "P", (instance,)),), (symbol,))
        self.assertEqual(resolve_pins(schematic.pages[0], instance, symbol)[0].number, "9")
        page = ET.Element("Page")
        write_instance(page, instance, (symbol,), 1)
        self.assertEqual(page[0].find("Defn").get("UseConvert"), "1")
        observed, _ = read_instance(page[0], (symbol,))
        self.assertEqual(observed.view, "convert")
        page[0].find("Defn").set("UseConvert", "0")
        with self.assertRaises(PlainEDAError) as conflict:
            read_instance(page[0], (symbol,))
        self.assertEqual(conflict.exception.diagnostic.code, "CAPTURE_VIEW_CONFLICT")
        with self.assertRaises(PlainEDAError):
            replace(
                schematic,
                pages=(replace(schematic.pages[0], instances=(replace(instance, view="normal"),)),),
            )
        with self.assertRaises(PlainEDAError):
            replace(symbol, mappings=(replace(mapping, numbers=((99, "9"),)),))

    def test_duplicate_pin_labels_keep_source_keys_and_physical_positions_distinct(self):
        first = replace(self.pin, id="left", name="SIG", position=0)
        second = replace(
            self.pin,
            id="right",
            name="SIG",
            position=1,
            start=Point(D(20), D(0)),
            hotspot=Point(D(20), D(0)),
        )
        symbol = Symbol(
            "duplicate-labels",
            "Duplicate labels",
            (Unit("main", (View("normal", (first, second)),)),),
            mappings=(PhysicalMapping("main", ((0, "1"), (1, "2")), "main"),),
        )
        root = ET.Element("Lib")
        write_symbol(root, symbol)
        observed = read_symbol(root[0])
        observed_pins = observed.units[0].views[0].pins

        self.assertEqual(len({pin.id for pin in observed_pins}), 2)
        self.assertEqual(
            tuple((pin.name, pin.position) for pin in observed_pins),
            (("SIG", 0), ("SIG", 1)),
        )
        self.assertEqual(symbol_state(observed), symbol_state(symbol))

        instance = Instance(
            "U1",
            "duplicate-labels",
            "main",
            Point(0, 0),
            pins=(PinOverride("right", number="99"),),
        )
        resolved = resolve_pins(Page("p", "Page"), instance, symbol)
        self.assertEqual(
            tuple((pin.pin, pin.number) for pin in resolved), (("left", "1"), ("right", "99"))
        )

    def test_duplicate_pin_label_fallback_does_not_collide_with_unique_native_name(self):
        first = replace(self.pin, id="left", name="DUP", position=0)
        second = replace(self.pin, id="right", name="DUP", position=1)
        named_like_fallback = replace(self.pin, id="other", name="pin-1", position=2)
        suffix_like_fallback = replace(self.pin, id="suffix", name="pin-1-1", position=3)
        symbol = Symbol(
            "fallback-collision",
            "Fallback collision",
            (
                Unit(
                    "main",
                    (View("normal", (first, second, named_like_fallback, suffix_like_fallback)),),
                ),
            ),
        )
        root = ET.Element("Lib")
        write_symbol(root, symbol)

        observed = read_symbol(root[0])
        pins = observed.units[0].views[0].pins

        self.assertEqual(tuple(pin.id for pin in pins), ("DUP", "pin-1-2", "pin-1", "pin-1-1"))
        self.assertEqual(tuple(pin.name for pin in pins), ("DUP", "DUP", "pin-1", "pin-1-1"))
        self.assertEqual(len({pin.id for pin in pins}), 4)
        self.assertEqual(symbol_state(observed), symbol_state(symbol))

        view = root.find(".//NormalView")
        if view is None:
            self.fail("The writer omitted the Normal view.")
        nodes = view.findall("SymbolPinScalar")
        for node in nodes:
            view.remove(node)
        for node in reversed(nodes):
            view.append(node)
        reordered = read_symbol(root[0])
        self.assertEqual(
            tuple(pin.id for pin in reordered.units[0].views[0].pins),
            tuple(pin.id for pin in pins),
        )

    def test_schematic_device_selects_logical_part(self):
        root = ET.Element("Page")
        instance = Instance("U1C", "quad", "C", Point(D(100), D(200)), device="C")
        write_instance(root, instance, (self.symbol,), 1)
        node = root.find("PartInst")
        # Native rendering names are private and may be renamed independently.
        node.find("GraphicName/Defn").set("name", "native-shared-cell.Normal")
        observed, _ = read_instance(node, (self.symbol,))
        self.assertEqual(observed.unit, "C")
        self.assertEqual(observed.reference, "U1C")

    def test_shared_pin_membership_retains_typed_targets_and_native_default(self):
        baseline = self.symbol
        mapped = replace(baseline.mappings[0], excluded=(0,))
        symbol = replace(baseline, mappings=(mapped, *baseline.mappings[1:]))
        self.assertEqual(from_data(data(symbol)), symbol)
        root = ET.Element("Lib")
        write_symbol(root, symbol)
        self.assertEqual(symbol_state(read_symbol(root[0])), symbol_state(symbol))
        self.assertNotEqual(symbol_state(symbol), symbol_state(baseline))
        root = ET.Element("Lib")
        write_symbol(root, baseline)
        element(root[0].find("./LibPart/PhysicalPart"), "PinShared", position=0, shared=False)
        self.assertEqual(symbol_state(read_symbol(root[0])), symbol_state(baseline))
        element(root[0].find("./LibPart/PhysicalPart"), "PinShared", position=99, shared=False)
        with self.assertRaises(PlainEDAError):
            read_symbol(root[0])
        for shared in ((99,), (False,), (0, 0), (-1,)):
            with self.subTest(shared=shared), self.assertRaises(PlainEDAError):
                replace(
                    baseline,
                    mappings=(
                        replace(baseline.mappings[0], excluded=shared),
                        *baseline.mappings[1:],
                    ),
                )

    def test_definition_properties_are_distinct_from_view_properties(self):
        symbol = replace(self.symbol, properties=Table((("Manufacturer", "PlainEDA"),)))
        root = ET.Element("Lib")
        write_symbol(root, symbol)
        self.assertEqual(symbol_state(read_symbol(root[0])), symbol_state(symbol))
        self.assertEqual(from_data(data(symbol)), symbol)
        self.assertEqual(symbol.units[0].views[0].properties, Table())
        changed = replace(symbol, properties=Table((("Manufacturer", "Other"),)))
        self.assertNotEqual(symbol_state(symbol), symbol_state(changed))

    def test_swap_targets_must_belong_to_the_interface(self):
        with self.assertRaises(PlainEDAError):
            replace(
                self.symbol,
                mappings=(
                    replace(self.symbol.mappings[0], swaps=((99, 1),)),
                    *self.symbol.mappings[1:],
                ),
            )
        with self.assertRaises(PlainEDAError):
            PhysicalMapping("A", swaps=((0, -1),))

    def test_physical_mapping_entries_are_typed_and_canonical_by_position(self):
        authored = PhysicalMapping(
            "main",
            numbers=((3, "P9"), (0, "P1")),
            swaps=((3, 2), (0, 2)),
            excluded=(3, 0),
        )
        expected = PhysicalMapping(
            "main",
            numbers=((0, "P1"), (3, "P9")),
            swaps=((0, 2), (3, 2)),
            excluded=(0, 3),
        )
        self.assertEqual(authored, expected)

        for numbers in (((True, "P1"),), (("0", "P1"),)):
            with self.subTest(numbers=numbers), self.assertRaises(PlainEDAError):
                PhysicalMapping("main", numbers=numbers)
        for swaps in (((0, True),), (("0", 1),)):
            with self.subTest(swaps=swaps), self.assertRaises(PlainEDAError):
                PhysicalMapping("main", swaps=swaps)

    def test_reordered_physical_mapping_has_same_source_and_native_xml(self):
        unit = Unit(
            "main",
            (
                View(
                    "normal",
                    (
                        replace(self.pin, id="first", position=0),
                        replace(self.pin, id="second", position=3),
                    ),
                ),
            ),
        )
        ordered = Symbol(
            "mapped",
            "Mapped",
            (unit,),
            mappings=(PhysicalMapping("main", ((0, "P1"), (3, "P9")), swaps=((0, 2), (3, 2))),),
        )
        reversed_rows = replace(
            ordered,
            mappings=(PhysicalMapping("main", ((3, "P9"), (0, "P1")), swaps=((3, 2), (0, 2))),),
        )

        self.assertEqual(data(ordered), data(reversed_rows))
        self.assertEqual(dumps(data(ordered)), dumps(data(reversed_rows)))
        self.assertEqual(symbol_state(ordered), symbol_state(reversed_rows))
        native = ET.Element("Library")
        write_symbol(native, reversed_rows)
        rows = native.findall("./Package/LibPart/PhysicalPart/PinNumber")
        self.assertEqual(
            tuple(
                (
                    int(row.find("Defn").get("position", "-1")),
                    row.find("Defn").get("number"),
                )
                for row in rows
            ),
            ((0, "P1"), (3, "P9")),
        )
        observed = read_symbol(native[0])
        self.assertEqual(symbol_state(observed), symbol_state(ordered))

    def test_comparator_detects_pin_numbers_swaps_and_view_changes(self):
        baseline = symbol_state(self.symbol)
        for changed in (
            replace(self.symbol.mappings[0], numbers=((0, "99"),)),
            replace(self.symbol.mappings[0], swaps=((0, 2),)),
        ):
            self.assertNotEqual(
                baseline,
                symbol_state(replace(self.symbol, mappings=(changed, *self.symbol.mappings[1:]))),
            )
        changed_view = replace(self.view, pins=(replace(self.pin, hotspot=Point(D(1), D(0))),))
        self.assertNotEqual(
            baseline,
            symbol_state(
                replace(self.symbol, units=(Unit("A", (changed_view,)), *self.symbol.units[1:]))
            ),
        )

    def test_instance_number_override_preserves_definition_mapping_and_sparse_nc(self):
        instance = Instance(
            "U1",
            "quad",
            "A",
            Point(D(0), D(0)),
            device="A",
            pins=(PinOverride("input", number="99"),),
        )
        root = ET.Element("Page")
        write_instance(root, instance, (self.symbol,), 1)
        observed, _ = read_instance(root[0], (self.symbol,))
        self.assertEqual(observed.pins, instance.pins)
        self.assertEqual(instance_from_data(instance_data(instance)), instance)
        self.assertEqual(dict(self.symbol.mappings[0].numbers)[0], "1")
        self.assertEqual(resolve_pins(Page("p", "Page"), instance, self.symbol)[0].number, "99")
        pin = replace(self.pin, no_connect=True)
        symbol = Symbol("single", "Single", (Unit("main", (View("normal", (pin,)),)),))
        selected = Instance(
            "U1",
            "single",
            "main",
            Point(D(0), D(0)),
            pins=(PinOverride("input", properties=Table((("BiasValue", "0A"),))),),
        )
        self.assertTrue(resolve_pins(Page("p", "Page"), selected, symbol)[0].no_connect)
        self.assertFalse(
            resolve_pins(
                Page("p", "Page"),
                replace(selected, pins=(replace(selected.pins[0], no_connect=False),)),
                symbol,
            )[0].no_connect
        )


if __name__ == "__main__":
    unittest.main()
