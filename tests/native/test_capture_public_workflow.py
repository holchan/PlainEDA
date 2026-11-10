"""Public Symbol/Schematic CLI roundtrips with explicit shared Symbol sources."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tomllib
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.document import Table, dumps, loads, sequence, table
from plaineda.core.geometry import (
    DrawingArc,
    DrawingLine,
    DrawingPolyline,
    Ellipse,
    Point,
    Rectangle,
)
from plaineda.schematic.connectivity import compile as compile_connectivity
from plaineda.schematic.engine import load as load_schematic
from plaineda.schematic.engine import write_sources as write_schematic_sources
from plaineda.schematic.model import Alias, ConnectionRole, Instance, Page, Schematic, Wire
from plaineda.schematic.source import source_data as schematic_source_data
from plaineda.symbol.engine import load_collection, write_collection
from plaineda.symbol.engine import semantic_state as symbol_semantic_state
from plaineda.symbol.model import SCHEMA as SYMBOL_SCHEMA
from plaineda.symbol.model import (
    ElectricalType,
    Graphic,
    Label,
    Library,
    PhysicalMapping,
    Pin,
    Stroke,
    Symbol,
    Unit,
    View,
)
from tests.fixtures.capture_global_scope import scenario as global_scope_scenario

CADENCE_ROOT = Path(r"C:\Cadence\SPB_25.1")


def point(x: int, y: int = 0) -> Point:
    return Point(D(x), D(y))


def symbol_library() -> tuple[Symbol, ...]:
    return (
        Symbol(
            "Driver",
            "Driver",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            (
                                Pin(
                                    "OUT",
                                    "OUT",
                                    0,
                                    point(20),
                                    point(0),
                                    electrical=ElectricalType.OUTPUT,
                                ),
                            ),
                            graphics=(Graphic(Rectangle(point(-10, -10), point(30, 10))),),
                        ),
                    ),
                ),
            ),
            mappings=(PhysicalMapping("main", ((0, "1"),)),),
            reference="U",
            properties=Table((("Value", "Driver"),)),
        ),
        Symbol(
            "Load",
            "Load",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            (
                                Pin(
                                    "IN",
                                    "IN",
                                    0,
                                    point(-20),
                                    point(0),
                                    electrical=ElectricalType.INPUT,
                                ),
                            ),
                            graphics=(Graphic(Rectangle(point(-30, -10), point(10, 10))),),
                        ),
                    ),
                ),
            ),
            mappings=(PhysicalMapping("main", ((0, "1"),)),),
            reference="U",
            properties=Table((("Value", "Load"),)),
        ),
        Symbol(
            "Resistor",
            "Resistor",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            (
                                Pin(
                                    "1",
                                    "1",
                                    0,
                                    point(-20),
                                    point(0),
                                    electrical=ElectricalType.PASSIVE,
                                ),
                                Pin(
                                    "2",
                                    "2",
                                    1,
                                    point(40),
                                    point(20),
                                    electrical=ElectricalType.PASSIVE,
                                ),
                            ),
                            graphics=(Graphic(Rectangle(point(-30, -10), point(50, 30))),),
                        ),
                    ),
                ),
            ),
            mappings=(PhysicalMapping("main", ((0, "1"), (1, "2"))),),
            reference="R",
            properties=Table((("Value", "R"),)),
        ),
    )


@unittest.skipUnless(os.environ.get("PLAINEDA_CAPTURE_TESTS") == "1", "Opt-in Capture test.")
class NativeCapturePublicWorkflowTests(unittest.TestCase):
    def setUp(self):
        base = Path(
            os.environ.get(
                "PLAINEDA_NATIVE_TEST_ROOT",
                str(Path.home() / "Documents/PlainEDA-Engineering/scratch/task173-native"),
            )
        )
        self.root = base / uuid4().hex[:10]
        self.root.mkdir(parents=True)
        print(f"Public Capture workflow evidence: {self.root}", flush=True)
        self.authored = self.root / "authored"
        self.symbols = symbol_library()
        self.library_source = write_collection(
            Library(self.symbols), self.authored / "library" / "collection.toml"
        )
        manifest = loads(self.library_source.read_text(encoding="utf-8"))
        self.symbol_sources: dict[str, Path] = {}
        for raw in sequence(manifest.require("symbols")):
            relationship = table(raw)
            path = (self.library_source.parent / str(relationship.require("file"))).resolve()
            document = loads(path.read_text(encoding="utf-8"))
            self.symbol_sources[str(document.require("id"))] = path
        self.assertEqual(set(self.symbol_sources), {symbol.id for symbol in self.symbols})
        self.cli_env = os.environ.copy()

    def run_cli(self, *arguments: str, expected: int = 0) -> subprocess.CompletedProcess[str]:
        process = subprocess.run(
            [sys.executable, str(ROOT / "plaineda.py"), *arguments],
            cwd=self.root,
            env=self.cli_env,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=600,
            check=False,
        )
        print(
            f"CLI exit={process.returncode}: {' '.join(arguments)}\n"
            f"stdout:\n{process.stdout}\nstderr:\n{process.stderr}",
            flush=True,
        )
        self.assertEqual(
            process.returncode,
            expected,
            f"Unexpected CLI result for {' '.join(arguments)}",
        )
        return process

    @staticmethod
    def digest(path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def assert_symbol_diff_detects(
        self, baseline: Path, name: str, symbols: tuple[Symbol, ...]
    ) -> None:
        variant = self.root / "semantic-variants" / name / "collection.toml"
        write_collection(Library(symbols), variant)
        self.run_cli("diff", str(baseline), str(variant), expected=2)

    def build(self, source: Path, output: Path) -> None:
        self.run_cli(
            "build",
            str(source),
            "--output",
            str(output),
            "--cadence-root",
            str(CADENCE_ROOT),
            "--timeout",
            "300",
        )
        self.assertTrue(output.is_file())
        self.assertGreater(output.stat().st_size, 0)
        native_bytes = output.read_bytes()
        for marker in (b"PLAINEDA_ENTITY_ID", b"PLAINEDA_STATE_V1"):
            self.assertNotIn(marker, native_bytes)

    def extract(self, native: Path, output: Path, *, mode: str = "normal") -> Path:
        process = self.run_cli(
            "extract",
            str(native),
            "--output",
            str(output),
            "--mode",
            mode,
            "--cadence-root",
            str(CADENCE_ROOT),
            "--timeout",
            "300",
            "--json",
        )
        result = json.loads(process.stdout)
        report_path = Path(result["report_path"])
        report = tomllib.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["mode"], mode)
        self.assertEqual(report["operation_status"], "COMPLETED")
        self.assertTrue(report["input_unchanged"])
        stages = {row["name"]: row["status"] for row in report["stages"]}
        debug_stages = (
            "generation_1_source_only_build_reopen",
            "generation_1_independent_extract",
            "generation_1_source_comparison",
            "generation_2_source_only_build_reopen",
            "generation_2_independent_extract",
            "generation_2_source_comparison",
        )
        expected = "PASS" if mode == "debug" else "NOT_RUN"
        for name in debug_stages:
            self.assertEqual(stages[name], expected)
        manifest = output / (
            "collection.toml" if native.suffix.lower() == ".olb" else "schematic.toml"
        )
        self.assertTrue(manifest.is_file())
        return manifest

    def assert_source_diff_detects(self, baseline: Path, name: str, document: Table) -> None:
        variant = baseline.with_name(f"{name}.toml")
        variant.write_text(dumps(document), encoding="utf-8", newline="\n")
        self.run_cli("diff", str(baseline), str(variant), expected=2)

    def test_01_package_a_public_olb_build_extract_and_source_only_g2(self):
        original_hashes = {
            path.relative_to(self.library_source.parent): self.digest(path)
            for path in [self.library_source, *self.symbol_sources.values()]
        }
        g1 = self.root / "native" / "generation-1.olb"
        extracted_1 = self.root / "extracted-1"
        self.build(self.library_source, g1)
        native_hash = self.digest(g1)
        source_1 = self.extract(g1, extracted_1)
        self.assertEqual(self.digest(g1), native_hash)
        self.run_cli("diff", str(self.library_source), str(source_1))
        observed = load_collection(source_1).value
        self.assertEqual({item.name for item in observed.symbols}, {"Driver", "Load", "Resistor"})
        electrical = {
            item.name: {
                pin.electrical for unit in item.units for view in unit.views for pin in view.pins
            }
            for item in observed.symbols
        }
        self.assertEqual(electrical["Driver"], {ElectricalType.OUTPUT})
        self.assertEqual(electrical["Load"], {ElectricalType.INPUT})
        self.assertEqual(electrical["Resistor"], {ElectricalType.PASSIVE})
        self.assertEqual(
            sum(
                len(view.pins)
                for symbol in observed.symbols
                for unit in symbol.units
                for view in unit.views
            ),
            4,
        )
        for path in source_1.parent.rglob("*.toml"):
            contents = path.read_text(encoding="utf-8")
            self.assertNotIn("PLAINEDA_ENTITY_ID", contents)
            self.assertNotIn("PLAINEDA_STATE_V1", contents)

        for symbol in observed.symbols:
            view = symbol.units[0].views[0]
            self.assertEqual(len(view.graphics), 1)
            self.assertIsInstance(view.graphics[0].geometry, Rectangle)
        driver = next(item for item in observed.symbols if item.name == "Driver")
        driver_unit = driver.units[0]
        driver_view = driver_unit.views[0]
        driver_pin = driver_view.pins[0]
        changed_pin = replace(driver_pin, start=point(21))
        changed_view = replace(driver_view, pins=(changed_pin,))
        changed_unit = replace(driver_unit, views=(changed_view,))
        changed_geometry = replace(driver, units=(changed_unit,))
        self.assert_symbol_diff_detects(
            source_1,
            "pin-geometry",
            tuple(
                changed_geometry if item.name == driver.name else item for item in observed.symbols
            ),
        )
        changed_graphic = replace(
            driver_view.graphics[0],
            geometry=Rectangle(point(-10, -10), point(31, 10)),
        )
        changed_view = replace(driver_view, graphics=(changed_graphic,))
        changed_unit = replace(driver_unit, views=(changed_view,))
        changed_shape = replace(driver, units=(changed_unit,))
        self.assert_symbol_diff_detects(
            source_1,
            "symbol-graphic-geometry",
            tuple(changed_shape if item.name == driver.name else item for item in observed.symbols),
        )
        changed_pin = replace(driver_pin, electrical=ElectricalType.PASSIVE)
        changed_view = replace(driver_view, pins=(changed_pin,))
        changed_unit = replace(driver_unit, views=(changed_view,))
        changed_electrical = replace(driver, units=(changed_unit,))
        self.assert_symbol_diff_detects(
            source_1,
            "pin-electrical-type",
            tuple(
                changed_electrical if item.name == driver.name else item
                for item in observed.symbols
            ),
        )
        changed_mapping = replace(driver.mappings[0], numbers=((0, "99"),))
        changed_reference = replace(driver, mappings=(changed_mapping,))
        self.assert_symbol_diff_detects(
            source_1,
            "physical-pin-reference",
            tuple(
                changed_reference if item.name == driver.name else item for item in observed.symbols
            ),
        )
        changed_properties = replace(driver, properties=Table((("Value", "Changed"),)))
        self.assert_symbol_diff_detects(
            source_1,
            "symbol-property",
            tuple(
                changed_properties if item.name == driver.name else item
                for item in observed.symbols
            ),
        )
        self.assert_symbol_diff_detects(
            source_1,
            "symbol-cardinality",
            tuple(item for item in observed.symbols if item.name != "Load"),
        )

        unavailable_native = self.root / "native" / "generation-1-unavailable.olb"
        unavailable_sources = self.root / "library-unavailable"
        g1.rename(unavailable_native)
        self.library_source.parent.rename(unavailable_sources)
        self.assertEqual(self.digest(unavailable_native), native_hash)
        g2 = self.root / "native" / "generation-2.olb"
        self.build(source_1, g2)
        source_2 = self.extract(g2, self.root / "extracted-2")
        self.run_cli("diff", str(source_1), str(source_2))
        self.assertEqual(
            {relative: self.digest(unavailable_sources / relative) for relative in original_hashes},
            original_hashes,
        )

    def _write_inline_schematic(self) -> Path:
        value = Schematic(
            "connected-demo",
            "ConnectedDemo",
            (self._connected_page(),),
            symbols=self.symbols,
        )
        destination = self.authored / "inline" / "schematic.toml"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(dumps(schematic_source_data(value)), encoding="utf-8", newline="\n")
        return destination

    def _connected_page(self) -> Page:
        page = Page(
            "main",
            "Main",
            instances=(
                Instance(
                    "U1",
                    "Driver",
                    "main",
                    point(100, 100),
                    properties=Table((("Value", "Source"),)),
                ),
                Instance(
                    "R1", "Resistor", "main", point(200, 100), properties=Table((("Value", "1k"),))
                ),
                Instance(
                    "U2", "Load", "main", point(320, 100), properties=Table((("Value", "Load"),))
                ),
                Instance(
                    "U3",
                    "Load",
                    "main",
                    point(150, 200),
                    rotation=90,
                    properties=Table((("Value", "Branch"),)),
                ),
            ),
            wires=(
                Wire(
                    (point(100, 100), point(200, 100)),
                    aliases=(Alias("SIG", point(100, 100)),),
                    junctions=(point(150, 100),),
                ),
                Wire((point(150, 100), point(150, 200))),
                Wire(
                    (point(220, 100), point(320, 100)),
                    aliases=(Alias("RETURN", point(220, 100)),),
                ),
            ),
        )
        return page

    def _write_external_schematic(self) -> Path:
        value = Schematic(
            "connected-demo",
            "ConnectedDemo",
            (self._connected_page(),),
            symbols=self.symbols,
        )
        root = schematic_source_data(value)
        relationships = tuple(
            Table(
                (
                    ("id", symbol.id),
                    (
                        "ref",
                        os.path.relpath(
                            self.symbol_sources[symbol.id], self.authored / "schematic"
                        ).replace("\\", "/"),
                    ),
                    ("schema", SYMBOL_SCHEMA),
                )
            )
            for symbol in self.symbols
        )
        root = root.with_field("symbols", relationships)
        destination = self.authored / "schematic" / "schematic.toml"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(dumps(root), encoding="utf-8", newline="\n")
        self.assertTrue(
            all(
                table(row).get("ref")
                for row in sequence(
                    loads(destination.read_text(encoding="utf-8")).require("symbols")
                )
            )
        )
        return destination

    def test_02_package_b_public_connected_dsn_source_only_g2(self):
        source = self._write_inline_schematic()
        source_hash = self.digest(source)
        g1 = self.root / "native" / "package-b-g1" / "ConnectedDemo.dsn"
        self.build(source, g1)
        native_hash = self.digest(g1)
        extracted_1 = self.extract(g1, self.root / "package-b-extracted-1")
        self.assertEqual(self.digest(g1), native_hash)

        observed = load_schematic(extracted_1).value
        connectivity = compile_connectivity(observed)
        self.assertEqual(len(observed.definitions), 3)
        self.assertEqual(sum(len(page.instances) for page in observed.pages), 4)
        self.assertEqual(
            {
                instance.reference: (instance.definition, instance.at, instance.rotation)
                for page in observed.pages
                for instance in page.instances
            },
            {
                "U1": ("Driver", point(100, 100), 0),
                "R1": ("Resistor", point(200, 100), 0),
                "U2": ("Load", point(320, 100), 0),
                "U3": ("Load", point(150, 200), 90),
            },
        )
        self.assertEqual(len(connectivity.nets), 2)
        memberships = {
            name: {(pin.instance, pin.pin) for pin in net.pins}
            for net in connectivity.nets
            for name in net.names
        }
        self.assertEqual(
            memberships,
            {
                "SIG": {("U1", "OUT"), ("R1", "1"), ("U3", "IN")},
                "RETURN": {("R1", "2"), ("U2", "IN")},
            },
        )
        self.assertEqual(len(connectivity.dangling), 0)
        self.assertEqual(
            {name: len(net.wires) for net in connectivity.nets for name in net.names},
            {"SIG": 3, "RETURN": 1},
        )

        unavailable_source = self.root / "original-source-unavailable.toml"
        source.rename(unavailable_source)
        g1_unavailable = self.root / "native" / "package-b-g1-unavailable.dsn"
        g1.rename(g1_unavailable)
        g2 = self.root / "native" / "package-b-g2" / "ConnectedDemo.dsn"
        self.build(extracted_1, g2)
        extracted_2 = self.extract(g2, self.root / "package-b-extracted-2")
        self.run_cli("diff", str(extracted_1), str(extracted_2))
        for path in self.root.glob("package-b-extracted-*/**/*.toml"):
            contents = path.read_text(encoding="utf-8")
            self.assertNotIn("PLAINEDA_ENTITY_ID", contents)
            self.assertNotIn("PLAINEDA_STATE_V1", contents)
        self.assertEqual(self.digest(unavailable_source), source_hash)
        self.assertEqual(self.digest(g1_unavailable), native_hash)

    def test_03_package_c_public_symbol_source_integration(self):
        source = self._write_external_schematic()
        authored_hashes = {
            path.relative_to(self.authored): self.digest(path)
            for path in self.authored.rglob("*.toml")
        }
        original_source_root = self.authored
        relocated_source_root = self.root / "relocated-source-layout"
        original_source_relative = source.relative_to(original_source_root)
        library_relative = self.library_source.relative_to(original_source_root)
        symbol_relatives = {
            symbol_id: path.relative_to(original_source_root)
            for symbol_id, path in self.symbol_sources.items()
        }
        original_source_root.rename(relocated_source_root)
        source = relocated_source_root / original_source_relative
        self.authored = relocated_source_root
        self.library_source = relocated_source_root / library_relative
        self.symbol_sources = {
            symbol_id: relocated_source_root / relative
            for symbol_id, relative in symbol_relatives.items()
        }
        self.assertFalse(original_source_root.exists())
        self.assertTrue(source.is_file())
        relocated_document = loads(source.read_text(encoding="utf-8"))
        for raw_reference in sequence(relocated_document.require("symbols")):
            reference = table(raw_reference)
            relative = Path(str(reference.require("ref")))
            self.assertFalse(relative.is_absolute())
            self.assertTrue((source.parent / relative).resolve().is_file())

        olb = self.root / "native" / "symbol-library.olb"
        self.build(self.library_source, olb)
        olb_hash = self.digest(olb)

        # Missing source and a wrong instance definition must fail before native output exists.
        original = loads(source.read_text(encoding="utf-8"))
        references = tuple(table(row) for row in sequence(original.require("symbols")))
        missing = references[0].with_field("ref", "../library/missing-symbol.toml")
        missing_source = source.with_name("missing-symbol-source.toml")
        missing_source.write_text(
            dumps(original.with_field("symbols", (missing, *references[1:]))), encoding="utf-8"
        )
        missing_output = self.root / "native" / "missing-reference.dsn"
        failure = self.run_cli(
            "build",
            str(missing_source),
            "--output",
            str(missing_output),
            "--cadence-root",
            str(CADENCE_ROOT),
            expected=1,
        )
        self.assertTrue(failure.stderr or failure.stdout)
        self.assertFalse(missing_output.exists())

        driver_source = loads(self.symbol_sources["Driver"].read_text(encoding="utf-8"))
        conflicting_source = self.authored / "library" / "conflicting-driver.toml"
        conflicting_source.write_text(
            dumps(driver_source.with_field("name", "Conflicting Driver")),
            encoding="utf-8",
            newline="\n",
        )
        conflicting_reference = Table(
            (
                ("id", "Driver"),
                (
                    "ref",
                    os.path.relpath(conflicting_source, source.parent).replace("\\", "/"),
                ),
                ("schema", SYMBOL_SCHEMA),
            )
        )
        ambiguous_source = source.with_name("ambiguous-symbol-source.toml")
        ambiguous_source.write_text(
            dumps(original.with_field("symbols", (*references, conflicting_reference))),
            encoding="utf-8",
            newline="\n",
        )
        ambiguous_output = self.root / "native" / "ambiguous-reference.dsn"
        self.run_cli(
            "build",
            str(ambiguous_source),
            "--output",
            str(ambiguous_output),
            "--cadence-root",
            str(CADENCE_ROOT),
            expected=1,
        )
        self.assertFalse(ambiguous_output.exists())

        page = table(sequence(original.require("pages"))[0])
        instances = tuple(table(row) for row in sequence(page.require("instances")))
        wrong_instance = instances[0].with_field("definition", "not-declared")
        bad_page = page.with_field("instances", (wrong_instance, *instances[1:]))
        bad_instance = source.with_name("missing-instance-definition.toml")
        bad_instance.write_text(dumps(original.with_field("pages", (bad_page,))), encoding="utf-8")
        bad_output = self.root / "native" / "missing-instance.dsn"
        self.run_cli(
            "build",
            str(bad_instance),
            "--output",
            str(bad_output),
            "--cadence-root",
            str(CADENCE_ROOT),
            expected=1,
        )
        self.assertFalse(bad_output.exists())

        wrong_pin = instances[0].with_field("pins", (Table((("pin", "not-declared"),)),))
        wrong_pin_page = page.with_field("instances", (wrong_pin, *instances[1:]))
        wrong_pin_source = source.with_name("missing-instance-pin.toml")
        wrong_pin_source.write_text(
            dumps(original.with_field("pages", (wrong_pin_page,))),
            encoding="utf-8",
            newline="\n",
        )
        wrong_pin_output = self.root / "native" / "missing-pin.dsn"
        self.run_cli(
            "build",
            str(wrong_pin_source),
            "--output",
            str(wrong_pin_output),
            "--cadence-root",
            str(CADENCE_ROOT),
            expected=1,
        )
        self.assertFalse(wrong_pin_output.exists())

        # A semantic Net-name edit is visible to the public source comparator.
        wires = tuple(table(row) for row in sequence(page.require("wires")))
        first = wires[0]
        alias = table(sequence(first.require("aliases"))[0]).with_field("name", "DATA")
        changed_wire = first.with_field("aliases", (alias,))
        changed_page = page.with_field("wires", (changed_wire, *wires[1:]))
        self.assert_source_diff_detects(
            source, "changed-net", original.with_field("pages", (changed_page,))
        )
        missing_wire_page = page.with_field("wires", wires[1:])
        self.assert_source_diff_detects(
            source, "missing-wire", original.with_field("pages", (missing_wire_page,))
        )
        moved_junction = first.with_field("junctions", ((175, 100),))
        junction_page = page.with_field("wires", (moved_junction, *wires[1:]))
        self.assert_source_diff_detects(
            source, "changed-junction", original.with_field("pages", (junction_page,))
        )
        changed_instance = instances[1].with_field("properties", Table((("Value", "10k"),)))
        property_page = page.with_field(
            "instances", (instances[0], changed_instance, *instances[2:])
        )
        self.assert_source_diff_detects(
            source, "changed-instance-property", original.with_field("pages", (property_page,))
        )

        g1 = self.root / "native" / "generation-1" / "ConnectedDemo.dsn"
        self.build(source, g1)
        dsn_hash = self.digest(g1)
        extracted_1 = self.extract(g1, self.root / "extracted-1")
        self.assertEqual(self.digest(g1), dsn_hash)
        observed = load_schematic(extracted_1).value
        connectivity = compile_connectivity(observed)
        self.assertEqual(len(observed.definitions), 3)
        self.assertEqual(sum(len(page.instances) for page in observed.pages), 4)
        self.assertEqual(
            {
                instance.reference: (instance.definition, instance.at, instance.rotation)
                for page in observed.pages
                for instance in page.instances
            },
            {
                "U1": ("Driver", point(100, 100), 0),
                "R1": ("Resistor", point(200, 100), 0),
                "U2": ("Load", point(320, 100), 0),
                "U3": ("Load", point(150, 200), 90),
            },
        )
        self.assertEqual(len(connectivity.nets), 2)
        memberships = {
            name: {(pin.instance, pin.pin) for pin in net.pins}
            for net in connectivity.nets
            for name in net.names
        }
        self.assertEqual(
            memberships,
            {
                "SIG": {("U1", "OUT"), ("R1", "1"), ("U3", "IN")},
                "RETURN": {("R1", "2"), ("U2", "IN")},
            },
        )
        self.assertEqual(len(connectivity.dangling), 0)
        native_wire_segments = {
            name: len(net.wires) for net in connectivity.nets for name in net.names
        }
        self.assertEqual(native_wire_segments, {"SIG": 3, "RETURN": 1})
        unavailable_g1 = self.root / "native" / "generation-1-unavailable.dsn"
        g1.rename(unavailable_g1)
        unavailable_authored = self.root / "authored-unavailable"
        self.authored.rename(unavailable_authored)
        (self.root / "native" / "symbol-library.olb").rename(
            self.root / "native" / "symbol-library-unavailable.olb"
        )
        self.assertEqual(self.digest(unavailable_g1), dsn_hash)
        self.assertEqual(
            {
                relative: self.digest(unavailable_authored / relative)
                for relative in authored_hashes
            },
            authored_hashes,
        )
        self.assertEqual(
            self.digest(self.root / "native" / "symbol-library-unavailable.olb"), olb_hash
        )

        g2 = self.root / "native" / "generation-2" / "ConnectedDemo.dsn"
        self.build(extracted_1, g2)
        extracted_2 = self.extract(g2, self.root / "extracted-2")
        self.run_cli("diff", str(extracted_1), str(extracted_2))
        for path in self.root.glob("extracted-*/**/*.toml"):
            contents = path.read_text(encoding="utf-8")
            self.assertNotIn("PLAINEDA_ENTITY_ID", contents)
            self.assertNotIn("PLAINEDA_STATE_V1", contents)
        self.assertEqual(self.digest(unavailable_g1), dsn_hash)
        self.assertEqual(
            {
                relative: self.digest(unavailable_authored / relative)
                for relative in authored_hashes
            },
            authored_hashes,
        )

    def test_04_package_d_public_heterogeneous_multipart_symbol_g1_g2(self):
        p = point
        analog = View(
            "normal",
            (
                Pin("IN+", "IN+", 0, p(0, 20), p(18, 20), ElectricalType.INPUT),
                Pin("IN-", "IN-", 1, p(0, 40), p(18, 40), ElectricalType.INPUT),
                Pin("OUT", "OUT", 2, p(80, 30), p(62, 30), ElectricalType.OUTPUT),
            ),
            graphics=(
                Graphic(DrawingPolyline((p(18, 8), p(62, 30), p(18, 52)), True)),
                Graphic(Ellipse(p(40, 30), D(6), D(6)), Stroke("solid", 1)),
                Graphic(
                    DrawingArc(p(80, 30), p(50, 5), (p(20, 0), p(80, 60))),
                    Stroke("dash", 1),
                ),
            ),
            labels=(Label("AMP A", p(40, 30)),),
            properties=Table((("Function", "Amplifier input/output"),)),
            bounds=(p(0, 0), p(90, 60)),
            reference="U",
        )
        power = View(
            "normal",
            (
                Pin("VCC", "VCC", 0, p(0, 15), p(10, 15), ElectricalType.POWER, global_=True),
                Pin("GND", "GND", 1, p(0, 45), p(10, 45), ElectricalType.POWER, global_=True),
            ),
            graphics=(
                Graphic(DrawingLine(p(0, 15), p(24, 15)), Stroke("solid", 2)),
                Graphic(Ellipse(p(35, 30), D(14), D(20)), Stroke("dot", 1)),
                Graphic(DrawingPolyline((p(24, 15), p(48, 30), p(24, 45)), True)),
            ),
            labels=(Label("SUPPLY B", p(36, 30)),),
            properties=Table((("Function", "Power section"),)),
            bounds=(p(0, 0), p(60, 60)),
            reference="U",
        )
        symbol = Symbol(
            "DualAmp",
            "DualAmp",
            (Unit("A", (analog,)), Unit("B", (power,))),
            mappings=(
                PhysicalMapping("A", ((0, "1"), (1, "2"), (2, "3")), "A"),
                PhysicalMapping("B", ((0, "4"), (1, "5")), "B"),
            ),
            reference="U",
            homogeneous=False,
            numbering=1,
            aliases=("DA-2",),
            properties=Table((("Technology", "CMOS"), ("Value", "DualAmp"))),
        )
        authored_root = self.authored / "multipart-symbol"
        source = write_collection(Library((symbol,)), authored_root / "collection.toml")
        original_hashes = {
            path.relative_to(source.parent): self.digest(path)
            for path in source.parent.rglob("*.toml")
        }
        g1 = self.root / "package-d" / "generation-1.olb"
        self.build(source, g1)
        g1_hash = self.digest(g1)
        extracted_1 = self.extract(g1, self.root / "package-d-extracted-1")
        self.assertEqual(self.digest(g1), g1_hash)

        debug_source = self.extract(
            g1, self.root / "package-d-debug", mode="debug"
        )
        self.run_cli("diff", str(extracted_1), str(debug_source))
        self.assertEqual(self.digest(g1), g1_hash)

        observed = load_collection(extracted_1).value
        authored = Library((symbol,))
        self.assertEqual(
            symbol_semantic_state(authored),
            symbol_semantic_state(observed, expected=authored),
        )
        self.assertEqual(len(observed.symbols), 1)
        actual = observed.symbols[0]
        self.assertEqual(tuple(unit.id for unit in actual.units), ("A", "B"))
        self.assertFalse(actual.homogeneous)
        self.assertEqual(tuple(len(unit.views[0].pins) for unit in actual.units), (3, 2))
        self.assertEqual(
            {mapping.unit: (mapping.designator, mapping.numbers) for mapping in actual.mappings},
            {"A": ("A", ((0, "1"), (1, "2"), (2, "3")),), "B": ("B", ((0, "4"), (1, "5")),)},
        )
        self.assertEqual(actual.properties, symbol.properties)
        self.assertEqual(
            {pin.electrical for unit in actual.units for pin in unit.views[0].pins},
            {ElectricalType.INPUT, ElectricalType.OUTPUT, ElectricalType.POWER},
        )
        self.assertEqual(
            {
                (pin.start.x - pin.hotspot.x, pin.start.y - pin.hotspot.y)
                for unit in actual.units
                for pin in unit.views[0].pins
            },
            {(D(-18), D(0)), (D(18), D(0)), (D(-10), D(0))},
        )
        geometry_types = {
            type(graphic.geometry)
            for unit in actual.units
            for graphic in unit.views[0].graphics
        }
        self.assertTrue({DrawingArc, DrawingLine, DrawingPolyline, Ellipse} <= geometry_types)
        self.assertEqual(
            {label.content for unit in actual.units for label in unit.views[0].labels},
            {"AMP A", "SUPPLY B"},
        )

        changed_b_pin = replace(power.pins[1], electrical=ElectricalType.PASSIVE)
        changed_b_view = replace(power, pins=(power.pins[0], changed_b_pin))
        changed_unit_b = replace(symbol.units[1], views=(changed_b_view,))
        changed_b = replace(symbol, units=(symbol.units[0], changed_unit_b))
        self.assert_symbol_diff_detects(source, "unit-b-electrical-type", (changed_b,))
        changed_mapping = replace(symbol.mappings[1], numbers=((0, "4"), (1, "9")))
        self.assert_symbol_diff_detects(
            source,
            "unit-b-physical-number",
            (replace(symbol, mappings=(symbol.mappings[0], changed_mapping)),),
        )
        shortened_power = replace(power, pins=(power.pins[0],))
        shortened = replace(
            symbol,
            units=(symbol.units[0], replace(symbol.units[1], views=(shortened_power,))),
            mappings=(symbol.mappings[0], replace(symbol.mappings[1], numbers=((0, "4"),))),
        )
        self.assert_symbol_diff_detects(source, "unit-b-cardinality", (shortened,))

        unavailable_native = self.root / "package-d-generation-1-unavailable.olb"
        unavailable_source = self.root / "package-d-authored-unavailable"
        g1.rename(unavailable_native)
        source.parent.rename(unavailable_source)
        self.assertEqual(self.digest(unavailable_native), g1_hash)
        g2 = self.root / "package-d" / "generation-2.olb"
        self.build(extracted_1, g2)
        extracted_2 = self.extract(g2, self.root / "package-d-extracted-2")
        self.run_cli("diff", str(extracted_1), str(extracted_2))
        self.assertEqual(
            {relative: self.digest(unavailable_source / relative) for relative in original_hashes},
            original_hashes,
        )
        for path in self.root.glob("package-d-extracted-*/**/*.toml"):
            contents = path.read_text(encoding="utf-8")
            self.assertNotIn("PLAINEDA_ENTITY_ID", contents)
            self.assertNotIn("PLAINEDA_STATE_V1", contents)

    def test_05_package_e_public_multipage_hierarchical_scoped_connectivity_g1_g2(self):
        value = global_scope_scenario(
            ConnectionRole.PORT,
            name="BACKUP",
            second_page=True,
            alias=True,
        )
        p = point
        capacitor = Symbol(
            "cap",
            "Capacitor",
            (
                Unit(
                    "main",
                    (
                        View(
                            "normal",
                            (
                                Pin("1", "1", 0, p(0, 0), p(0, 0), ElectricalType.PASSIVE),
                                Pin("2", "2", 1, p(20, 0), p(20, 0), ElectricalType.PASSIVE),
                            ),
                            graphics=(Graphic(DrawingLine(p(2, 5), p(18, 5))),),
                            bounds=(p(0, 0), p(20, 10)),
                        ),
                    ),
                ),
            ),
            mappings=(PhysicalMapping("main", ((0, "1"), (1, "2"))),),
            reference="C",
            properties=Table((("Value", "Capacitor"),)),
        )
        parent, child, second = value.pages
        parent_instances = tuple(
            replace(
                instance,
                at=p(50, 50) if instance.reference == "R1" else instance.at,
                rotation=90 if instance.reference == "R2" else instance.rotation,
                properties=Table((("Tolerance", "1%"), ("Value", instance.reference))),
            )
            for instance in parent.instances
        ) + (
            Instance(
                "R0",
                "leaf",
                "main",
                p(0, 0),
                properties=Table((("Value", "R0"),)),
            ),
        )
        parent = replace(
            parent,
            instances=parent_instances,
            wires=(
                Wire(
                    (p(50, 50), p(80, 50)),
                    aliases=(Alias("ROOT_SIGNAL", p(50, 50)),),
                    junctions=(p(60, 50),),
                ),
                Wire((p(60, 50), p(60, 80))),
            ),
        )
        child = replace(
            child,
            instances=tuple(
                replace(instance, properties=Table((("Value", "R3"),)))
                for instance in child.instances
            ),
            wires=(
                Wire(
                    (p(0, 0), p(20, 0)),
                    aliases=(Alias("BACKUP", p(20, 0)),),
                ),
            ),
        )
        second = replace(
            second,
            instances=(
                replace(
                    second.instances[0],
                    rotation=180,
                    properties=Table((("Value", "R4"),)),
                ),
                Instance(
                    "C1",
                    "cap",
                    "main",
                    p(100, 100),
                    properties=Table((("Tolerance", "5%"), ("Value", "10uF"))),
                ),
            ),
            wires=(
                Wire(
                    (p(100, 100), p(120, 100)),
                    aliases=(Alias("PAGE_SIGNAL", p(120, 100)),),
                ),
            ),
        )
        value = replace(value, pages=(parent, child, second), symbols=(*value.symbols, capacitor))

        authoring = self.root / "multipage-authoring"
        device_library = write_collection(
            Library((value.symbols[0], capacitor)),
            authoring / "libraries" / "devices" / "collection.toml",
        )
        connector_library = write_collection(
            Library(value.symbols[1:]),
            authoring / "libraries" / "connectors" / "collection.toml",
        )

        def library_sources(manifest: Path) -> dict[str, Path]:
            return {
                str(
                    loads(
                        (
                            manifest.parent / str(table(row).require("file"))
                        ).read_text(encoding="utf-8")
                    ).require("id")
                ): (manifest.parent / str(table(row).require("file"))).resolve()
                for row in sequence(loads(manifest.read_text(encoding="utf-8")).require("symbols"))
            }

        symbol_sources = library_sources(device_library) | library_sources(connector_library)
        self.assertEqual(set(symbol_sources), {symbol.id for symbol in value.definitions})
        source = authoring / "schematic" / "schematic.toml"
        source.parent.mkdir(parents=True)
        root = schematic_source_data(value).with_field(
            "symbols",
            tuple(
                Table(
                    (
                        ("id", symbol.id),
                        (
                            "ref",
                            os.path.relpath(symbol_sources[symbol.id], source.parent).replace(
                                "\\", "/"
                            ),
                        ),
                        ("schema", SYMBOL_SCHEMA),
                    )
                )
                for symbol in value.definitions
            ),
        )
        source.write_text(dumps(root), encoding="utf-8", newline="\n")
        authored_hashes = {
            path.relative_to(authoring): self.digest(path)
            for path in authoring.rglob("*.toml")
        }

        relocated_authoring = self.root / "relocated-multipage-authoring"
        authoring.rename(relocated_authoring)
        source = relocated_authoring / "schematic" / "schematic.toml"
        root_document = loads(source.read_text(encoding="utf-8"))
        relative_refs = {
            str(table(row).require("ref")) for row in sequence(root_document.require("symbols"))
        }
        self.assertTrue(any("/devices/" in ref for ref in relative_refs))
        self.assertTrue(any("/connectors/" in ref for ref in relative_refs))

        missing_reference = root_document.with_field(
            "symbols",
            tuple(
                table(row).with_field("ref", "../libraries/missing/Unknown.toml")
                if str(table(row).require("id")) == "cap"
                else table(row)
                for row in sequence(root_document.require("symbols"))
            ),
        )
        missing_source = relocated_authoring / "schematic" / "missing-library.toml"
        missing_source.write_text(dumps(missing_reference), encoding="utf-8", newline="\n")
        missing_library = self.run_cli(
            "build",
            str(missing_source),
            "--output",
            str(self.root / "package-e" / "missing-library.dsn"),
            "--cadence-root",
            str(CADENCE_ROOT),
            expected=1,
        )
        self.assertIn("A declared input is missing.", missing_library.stderr)
        missing_source.unlink()

        g1 = self.root / "package-e" / "generation-1" / "Scope.dsn"
        self.build(source, g1)
        g1_hash = self.digest(g1)
        extracted_1 = self.extract(g1, self.root / "package-e-extracted-1")
        self.assertEqual(self.digest(g1), g1_hash)

        debug_source = self.extract(
            g1, self.root / "package-e-debug", mode="debug"
        )
        self.run_cli("diff", str(extracted_1), str(debug_source))
        self.assertEqual(self.digest(g1), g1_hash)

        observed = load_schematic(extracted_1).value
        self.assertEqual(
            {(page.id, page.name) for page in observed.pages},
            {
                ("main/Parent", "Parent"),
                ("child/Child", "Child"),
                ("child/Second", "Second"),
            },
        )
        observed_pages = {page.id: page for page in observed.pages}
        connectivity = compile_connectivity(observed)
        self.assertIsNotNone(connectivity.flat)
        assert connectivity.flat is not None
        flattened = {
            tuple(sorted((pin.page, pin.instance) for pin in net.pins))
            for net in connectivity.flat.nets
        }
        self.assertEqual(
            flattened,
            {
                (("main/Parent", "R0"),),
                (("main/Parent", "R1"),),
                (("child/Child", "R3"), ("child/Second", "R4"), ("main/Parent", "R2")),
                (("child/Second", "C1"), ("child/Second", "C1")),
            },
        )
        cross_page = next(
            net
            for net in connectivity.flat.nets
            if {pin.instance for pin in net.pins} == {"R2", "R3", "R4"}
        )
        self.assertEqual(cross_page.names, ("BACKUP", "VDD"))
        self.assertEqual(cross_page.global_names, ())
        self.assertEqual(
            {pin.page for pin in cross_page.pins},
            {"main/Parent", "child/Child", "child/Second"},
        )
        root_vdd = next(
            net
            for net in connectivity.flat.nets
            if net.names == ("VDD",) and {pin.instance for pin in net.pins} == {"R0"}
        )
        self.assertEqual(root_vdd.global_names, ("VDD",))
        self.assertTrue(
            {pin.instance for pin in root_vdd.pins}.isdisjoint(
                {pin.instance for pin in cross_page.pins}
            )
        )
        page_net = next(net for net in connectivity.flat.nets if net.names == ("PAGE_SIGNAL",))
        self.assertEqual(
            {(pin.instance, pin.pin) for pin in page_net.pins},
            {("C1", "1"), ("C1", "2")},
        )
        root_net = next(net for net in connectivity.flat.nets if net.names == ("ROOT_SIGNAL",))
        self.assertEqual(
            {(pin.page, pin.instance) for pin in root_net.pins}, {("main/Parent", "R1")}
        )
        self.assertGreaterEqual(len(connectivity.nets), 3)
        parent_segments = {
            frozenset(wire.points) for wire in observed_pages["main/Parent"].wires
        }
        self.assertEqual(
            parent_segments,
            {
                frozenset((p(50, 50), p(60, 50))),
                frozenset((p(60, 50), p(80, 50))),
                frozenset((p(60, 50), p(60, 80))),
            },
        )
        self.assertEqual(
            {at for wire in observed_pages["main/Parent"].wires for at in wire.junctions},
            {p(60, 50)},
        )
        self.assertEqual(observed_pages["child/Child"].wires[0].junctions, ())
        self.assertEqual(observed_pages["child/Second"].wires[0].junctions, ())
        instances = {
            (page.id, instance.reference): instance
            for page in observed.pages
            for instance in page.instances
        }
        self.assertEqual(instances[("main/Parent", "R1")].at, p(50, 50))
        self.assertEqual(instances[("main/Parent", "R2")].rotation, 90)
        self.assertEqual(instances[("child/Second", "R4")].rotation, 180)
        self.assertEqual(instances[("child/Second", "C1")].properties.get("Value"), "10uF")
        self.assertEqual(instances[("main/Parent", "R1")].properties.get("Tolerance"), "1%")
        self.assertEqual(instances[("child/Second", "C1")].properties.get("Tolerance"), "5%")
        self.assertEqual(
            {
                (page.id, instance.reference)
                for page in observed.pages
                for instance in page.instances
            },
            {
                ("main/Parent", "R1"),
                ("main/Parent", "R2"),
                ("main/Parent", "R0"),
                ("main/Parent", "X1"),
                ("child/Child", "R3"),
                ("child/Second", "R4"),
                ("child/Second", "C1"),
            },
        )

        changed_pages = tuple(
            table(raw).with_field(
                "connections",
                tuple(
                    table(connection).with_field("role", "offpage").with_field(
                        "definition", "offpage"
                    )
                    if str(table(connection).get("role", "")) == "port"
                    else table(connection)
                    for connection in sequence(table(raw).require("connections"))
                ),
            )
            if str(table(raw).require("id")) == child.id
            else table(raw)
            for raw in sequence(root_document.require("pages"))
        )
        variant_document = root_document.with_field("pages", changed_pages)
        variant = source.with_name("multipage-offpage.toml")
        variant.write_text(dumps(variant_document), encoding="utf-8", newline="\n")
        self.run_cli("diff", str(source), str(variant), expected=2)
        variant.unlink()

        missing_port_pages = tuple(
            table(raw).with_field(
                "connections",
                tuple(
                    table(connection).with_field("definition", "missing-port")
                    if str(table(connection).get("role", "")) == "port"
                    else table(connection)
                    for connection in sequence(table(raw).require("connections"))
                ),
            )
            if str(table(raw).require("id")) == child.id
            else table(raw)
            for raw in sequence(root_document.require("pages"))
        )
        missing_port = source.with_name("multipage-missing-port.toml")
        missing_port.write_text(
            dumps(root_document.with_field("pages", missing_port_pages)),
            encoding="utf-8",
            newline="\n",
        )
        missing_port_result = self.run_cli(
            "build",
            str(missing_port),
            "--output",
            str(self.root / "package-e" / "missing-port.dsn"),
            "--cadence-root",
            str(CADENCE_ROOT),
            expected=1,
        )
        self.assertIn("Missing connection Symbol.", missing_port_result.stderr)
        missing_port.unlink()

        changed_child = replace(
            value.pages[1],
            connections=tuple(
                replace(connection, role=ConnectionRole.OFFPAGE, definition="offpage")
                if connection.role is ConnectionRole.PORT
                else connection
                for connection in value.pages[1].connections
            ),
        )
        changed_value = replace(
            value,
            pages=(value.pages[0], changed_child, value.pages[2]),
        )
        changed_connectivity = compile_connectivity(changed_value)
        assert changed_connectivity.flat is not None
        self.assertNotEqual(
            {
                tuple(sorted((pin.page, pin.instance) for pin in net.pins))
                for net in changed_connectivity.flat.nets
            },
            flattened,
        )

        unavailable_source = relocated_authoring.with_name("multipage-source-unavailable")
        unavailable_native = self.root / "package-e" / "generation-1-unavailable" / "Scope.dsn"
        relocated_authoring.rename(unavailable_source)
        unavailable_native.parent.mkdir(parents=True)
        g1.rename(unavailable_native)
        self.assertEqual(
            {
                relative: self.digest(unavailable_source / relative)
                for relative in authored_hashes
            },
            authored_hashes,
        )
        self.assertEqual(self.digest(unavailable_native), g1_hash)

        g2 = self.root / "package-e" / "generation-2" / "Scope.dsn"
        self.build(extracted_1, g2)
        extracted_2 = self.extract(g2, self.root / "package-e-extracted-2")
        self.run_cli("diff", str(extracted_1), str(extracted_2))
        second = load_schematic(extracted_2).value
        second_connectivity = compile_connectivity(second)
        assert second_connectivity.flat is not None
        self.assertEqual(
            {
                tuple(sorted((pin.page, pin.instance) for pin in net.pins))
                for net in second_connectivity.flat.nets
            },
            flattened,
        )
        self.assertEqual(
            {
                relative: self.digest(unavailable_source / relative)
                for relative in authored_hashes
            },
            authored_hashes,
        )
        self.assertEqual(self.digest(unavailable_native), g1_hash)

    def test_06_public_debug_preserves_page_local_named_net_scope(self):
        value = global_scope_scenario(None, second_page=True, alias=False)
        named_pages = []
        for page in value.pages:
            local = Wire(
                (point(0, 0), point(20, 0)),
                aliases=(Alias("LOCAL_SIGNAL", point(0, 0)),),
            )
            named_pages.append(replace(page, connections=(), wires=(local,)))
        value = replace(value, pages=tuple(named_pages))

        source = write_schematic_sources(value, self.authored / "scoped-pages")
        original_sources = {
            path.relative_to(source.parent): self.digest(path)
            for path in source.parent.rglob("*.toml")
        }
        relocated = self.root / "relocated-scoped-pages"
        source.parent.rename(relocated)
        source = relocated / "schematic.toml"
        native = self.root / "package-f" / "generation-1.dsn"
        self.build(source, native)
        original_hash = self.digest(native)

        extracted = self.extract(
            native, self.root / "package-f-debug", mode="debug"
        )
        self.assertEqual(self.digest(native), original_hash)
        observed = load_schematic(extracted).value
        flat = compile_connectivity(observed).flat
        self.assertIsNotNone(flat)
        assert flat is not None
        membership = {
            frozenset((pin.page, pin.instance) for pin in net.pins)
            for net in flat.nets
        }
        for page, instance in (
            ("main/Parent", "R1"),
            ("child/Child", "R3"),
            ("child/Second", "R4"),
        ):
            self.assertIn(frozenset({(page, instance)}), membership)
        local_nets = [
            net for net in flat.nets if net.names == ("LOCAL_SIGNAL",)
        ]
        self.assertEqual(len(local_nets), 3)
        self.assertTrue(all(net.global_names == () for net in local_nets))
        self.assertTrue(
            all(
                self.digest(relocated / relative) == expected
                for relative, expected in original_sources.items()
            )
        )
