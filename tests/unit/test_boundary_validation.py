"""Reject incomplete source/native data identically with and without assertions."""

import sys
import unittest
import xml.etree.ElementTree as ET
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.geometry import Point
from plaineda.core.values import EntityId, integer
from plaineda.footprint.fillets import FilletContact, FilletPad
from plaineda.footprint.operations import create
from plaineda.footprint.package import read
from plaineda.footprint.shape_parameters import Hatch, ShapeConnection
from plaineda.footprint.technology import PhysicalLayer
from plaineda.footprint.test_preparation import TestLabels as PreparationLabels
from plaineda.footprint.text import Text
from plaineda.native.allegro.dynamic_shape_parameters import OPTIONS, encode
from plaineda.native.capture import cache, materialize, schematics
from plaineda.native.capture.xml import require_definition
from plaineda.schematic.model import Instance
from plaineda.symbol.engine import load as load_symbol
from plaineda.symbol.model import Pin, Unit, View
from tests.support import temporary_directory


class BoundaryValidationTests(unittest.TestCase):
    def test_exact_integer_does_not_accept_booleans_text_or_truncate_fractions(self):
        for value in (True, False, "1", 1.0, D("1.5")):
            with self.subTest(value=value), self.assertRaises(PlainEDAError) as caught:
                integer(value)
            self.assertEqual(caught.exception.diagnostic.code, "INVALID_INTEGER")
        self.assertEqual(integer(D("3.000")), 3)
        self.assertEqual(integer(0), 0)

    def test_sparse_boolean_readers_preserve_false_and_refuse_non_booleans(self):
        for decoder, field in (
            (FilletPad.read, "enabled"),
            (PreparationLabels.read, "visible"),
            (Hatch.read, "snap_voids"),
        ):
            self.assertIsNone(getattr(decoder(Table()), field))
            self.assertIs(getattr(decoder(Table(((field, False),))), field), False)
            for value in (0, D(1), "false"):
                with self.subTest(decoder=decoder, value=value):
                    with self.assertRaises(PlainEDAError) as caught:
                        decoder(Table(((field, value),)))
                    diagnostic = caught.exception.diagnostic
                    self.assertEqual(diagnostic.code, "INVALID_BOOLEAN")
                    self.assertTrue(diagnostic.location.endswith(field))
                    self.assertTrue(diagnostic.remedy)

    def test_direct_parameter_readers_refuse_fractional_indices(self):
        for decoder, field in (
            (FilletContact.read, "desired_angle"),
            (PreparationLabels.read, "rotation"),
            (ShapeConnection.read, "minimum_connections"),
        ):
            with self.subTest(field=field), self.assertRaises(PlainEDAError) as caught:
                decoder(Table(((field, D("1.5")),)))
            self.assertEqual(caught.exception.diagnostic.code, "INVALID_INTEGER")

    def test_direct_stackup_decoder_refuses_invalid_index_or_angle(self):
        base = Table((("index", 0), ("kind", "CONDUCTOR")))
        for field in ("index", "etch_angle"):
            for value in (True, "1", D("1.5")):
                with self.subTest(field=field, value=value), self.assertRaises(PlainEDAError):
                    PhysicalLayer.read(base.with_field(field, value))

    def test_integral_decimal_spelling_is_valid_for_accuracy_and_text_index(self):
        with temporary_directory() as directory:
            package = create(directory / "blank", "Blank", directory / "state")
            design = next(section.path for section in package.sections if section.name == "design")
            text = design.read_text(encoding="utf-8")
            design.write_text(text.replace("accuracy = 4", "accuracy = 4.0"), encoding="utf-8")
            self.assertIn("accuracy = 4.0", design.read_text(encoding="utf-8"))
            self.assertEqual(read(package.root).units.accuracy, 4)
        at = Point(D(0), D(0))
        original = Text(
            EntityId("text:1"),
            0,
            "Label",
            at,
            D(0),
            False,
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            EntityId("text-block:1"),
        )
        row = original.document().with_field("index", D("0.0"))
        document = Table((("schema", "plaineda/footprint-text/1"), ("texts", (row,))))
        self.assertEqual(Text.read_all(document), (original,))

    def test_native_cache_refuses_missing_or_repeated_definition(self):
        for count in (0, 2):
            node = ET.Element("Package")
            for _ in range(count):
                ET.SubElement(node, "Defn", name="Part")
            with self.subTest(count=count), self.assertRaises(PlainEDAError) as caught:
                cache.read((node,))
            self.assertEqual(caught.exception.diagnostic.code, "INVALID_NATIVE_XML")
            self.assertEqual(caught.exception.diagnostic.location, "Package")

    def test_incomplete_native_projection_does_not_replace_existing_output(self):
        with temporary_directory() as directory:
            source, target = directory / "input.xml", directory / "output.xml"
            target.write_bytes(b"existing work")
            for contents in (
                "<Library><Package/></Library>",
                '<Library><Package><Defn name="P"/><PackageAlias/></Package></Library>',
            ):
                source.write_text(contents, encoding="utf-8")
                with self.subTest(contents=contents), self.assertRaises(PlainEDAError) as caught:
                    materialize.symbol_projection(source, target)
                self.assertEqual(caught.exception.diagnostic.code, "INVALID_NATIVE_XML")
                self.assertEqual(target.read_bytes(), b"existing work")

    def test_local_pin_without_native_definition_is_a_boundary_error(self):
        at = Point(D(0), D(0))
        unit = Unit(
            "local",
            (
                View(
                    "normal", (Pin("p", "IN", 0, at, at, left_pointing=True, right_pointing=True),)
                ),
            ),
        )
        instance = Instance("X1", unit, "local", at)
        root = ET.Element("Page")
        schematics.write_local_instance(root, instance, 1000)
        node = root[0]
        pin = node.find("PortInstScalar")
        pin.remove(require_definition(pin))
        with self.assertRaises(PlainEDAError) as caught:
            schematics.read_local_instance(node)
        self.assertEqual(caught.exception.diagnostic.code, "INVALID_NATIVE_XML")

    def test_local_writer_refuses_a_package_symbol_before_mutating_the_plan(self):
        symbol = load_symbol(ROOT / "docs/examples/symbol/blank/symbol.toml").value
        instance = Instance("R1", symbol.id, symbol.units[0].id, Point(D(0), D(0)))
        parent = ET.Element("Page")
        with self.assertRaises(PlainEDAError) as caught:
            schematics.write_local_instance(parent, instance, 1000)
        self.assertEqual(caught.exception.diagnostic.code, "CAPTURE_LOCAL_DEFINITION_REQUIRED")
        self.assertEqual(len(parent), 0)

    def test_dynamic_shape_option_has_an_explicit_diagnostic(self):
        from plaineda.core.values import Units

        path = next(iter(OPTIONS))
        for value in (False, D(1), "unknown"):
            with self.subTest(value=value), self.assertRaises(PlainEDAError) as caught:
                encode(path, "text", value, Units("mm", 4))
            self.assertEqual(caught.exception.diagnostic.code, "INVALID_SHAPE_OPTION")


if __name__ == "__main__":
    unittest.main()
