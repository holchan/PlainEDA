"""Native Capture oracle for excluded device pins after save/reopen."""

import os
import sys
import unittest
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.document import dumps, load, sequence, table, text
from plaineda.core.geometry import Point
from plaineda.native.capture.port import connect
from plaineda.native.capture.runtime import Runtime, quoted
from plaineda.native.capture.semantics import schematic_state, symbol_state
from plaineda.native.capture.topology import observe as observe_all_pins
from plaineda.schematic.engine import build as build_schematic
from plaineda.schematic.engine import extract as extract_schematic
from plaineda.schematic.engine import load as load_schematic
from plaineda.schematic.engine import write_sources
from plaineda.schematic.model import Instance, Page, Schematic
from plaineda.symbol.engine import build as build_symbol
from plaineda.symbol.engine import extract as extract_symbol
from plaineda.symbol.engine import load_collection, write_source
from plaineda.symbol.model import PhysicalMapping, Pin, Symbol, Unit, View


def default_port_pin_positions(
    native: Path, runtime: Runtime, directory: Path
) -> frozenset[tuple[str, str, int]]:
    script = (
        f"set pe_native {quoted(native.resolve())}\n"
        "set status [DboState]\n"
        "set session [DboTclHelper_sCreateSession]\n"
        "set source [DboTclHelper_sMakeCString $pe_native]\n"
        "set design [$session GetDesignAndSchematics $source $status]\n"
        'if {$design eq "NULL" || [$status Failed]} {error DEFAULT_PIN_PROBE_OPEN_FAILED}\n'
        "$design GetRootOccurrence $status\n"
        "set scenes [$design NewViewsIter $status $::IterDefs_SCHEMATICS]\n"
        "set sceneView [$scenes NextView $status]\n"
        "set pins_seen {}\n"
        'while {$sceneView ne "NULL"} {\n'
        " set scene [DboViewToDboSchematic $sceneView]\n"
        " set scene_name [DboTclHelper_sMakeCString];$scene GetName $scene_name\n"
        " set scene_name [DboTclHelper_sGetConstCharPtr $scene_name]\n"
        " set pages [$scene NewPagesIter $status];set page [$pages NextPage $status]\n"
        ' while {$page ne "NULL"} {\n'
        "  set instances [$page NewPartInstsIter $status]\n"
        "  set instance [$instances NextPartInst $status]\n"
        '  while {$instance ne "NULL"} {\n'
        "   set reference [DboTclHelper_sMakeCString];$instance GetReferenceDesignator $reference\n"
        "   set reference [DboTclHelper_sGetConstCharPtr $reference]\n"
        "   set device [DboTclHelper_sMakeCString]\n"
        "   set placed [DboPartInstToDboPlacedInst $instance]\n"
        '   if {$placed ne "NULL"} {$placed GetDeviceDesignator $device}\n'
        "   set device [DboTclHelper_sGetConstCharPtr $device]\n"
        "   set pins [$instance NewPinsIter $status]\n"
        "   set pin [$pins NextPin $status]\n"
        '   while {$pin ne "NULL"} {\n'
        "    set position [$pin GetPinPosition $status]\n"
        "    lappend pins_seen [list $reference $device $position]\n"
        '    puts "PLAINEDA_DEFAULT_PIN\\t$reference\\t$device\\t$position"\n'
        "    set pin [$pins NextPin $status]\n"
        "   }\n"
        "   delete_DboPartInstPinsIter $pins\n"
        "   set instance [$instances NextPartInst $status]\n"
        "  }\n"
        "  delete_DboPagePartInstsIter $instances\n"
        "  set page [$pages NextPage $status]\n"
        " }\n"
        " delete_DboSchematicPagesIter $pages\n"
        " set sceneView [$scenes NextView $status]\n"
        "}\n"
        "delete_DboLibViewsIter $scenes\n"
        "DboTclHelper_sDeleteSession $session\n"
    )
    output = runtime.run(script, directory)
    rows = set()
    for line in output.splitlines():
        if not line.startswith("PLAINEDA_DEFAULT_PIN\t"):
            continue
        _, reference, device, position = line.split("\t")
        rows.add((reference, device, int(position)))
    return frozenset(rows)


@unittest.skipUnless(os.environ.get("PLAINEDA_CAPTURE_TESTS") == "1", "Opt-in Capture test.")
class NativeCaptureExcludedMappingTests(unittest.TestCase):
    def test_excluded_position_is_absent_from_default_port_iterator_after_reopen(self) -> None:
        self.exercise_device_mappings(reordered_rows=False)

    def test_reordered_authored_pin_rows_preserve_device_mapping_and_exclusion(self) -> None:
        self.exercise_device_mappings(reordered_rows=True)

    def exercise_device_mappings(self, *, reordered_rows: bool) -> None:
        evidence = Path(
            os.environ.get(
                "PLAINEDA_NATIVE_TEST_ROOT", str(
                Path(__file__).resolve().parents[2] / ".plaineda/capture-tests"
            )
            )
        )
        label = "reordered-device-pins" if reordered_rows else "excluded-device-pins"
        directory = evidence / f"{label}-{uuid4().hex[:8]}"
        print(f"Capture excluded-device pin evidence: {directory}", flush=True)
        directory.mkdir(parents=True)

        pins = (
            Pin("signal", "SIG", 0, Point(0, 0), Point(10, 0)),
            Pin("supply", "VDD", 1, Point(0, 20), Point(10, 20)),
        )
        b_numbers = ((0, "3"), (1, "4")) if reordered_rows else ((0, "1"), (1, "2"))
        symbol = Symbol(
            "two-device-package",
            "Two device package",
            (
                Unit("A", (View("normal", pins),)),
                Unit("B", (View("normal", pins),)),
            ),
            mappings=(
                PhysicalMapping("A", ((0, "1"), (1, "2")), "A", excluded=(1,)),
                PhysicalMapping("B", b_numbers, "B"),
            ),
            numbering=1,
        )
        source = directory / "authored" / "symbol.toml"
        write_source(symbol, source, directory / "authored" / "assets")
        if reordered_rows:
            mapping_a = table(sequence(load(source).require("units"))[0])
            unit_source = source.parent / text(mapping_a.require("file"))
            document = load(unit_source)
            pin_rows = sequence(document.require("pins"))
            self.assertEqual(tuple(table(row).require("position") for row in pin_rows), (0, 1))
            reordered = document.with_field("pins", tuple(reversed(pin_rows)))
            unit_source.write_text(dumps(reordered), encoding="utf-8", newline="\n")
        expected_symbol = load_collection(source).value.symbols[0]
        self.assertEqual(expected_symbol, symbol)
        runtime = connect()
        native_olb = directory / "native" / "generation-1.olb"
        native_olb.parent.mkdir(parents=True)
        build_symbol(source, native_olb, directory / "state-symbol-1", runtime)
        reopened_source = extract_symbol(
            native_olb,
            directory / "reopened-symbol",
            directory / "state-symbol-reopen",
            runtime,
        )
        observed_symbol = load_collection(reopened_source).value.symbols[0]
        self.assertEqual(
            {mapping.unit: mapping.excluded for mapping in observed_symbol.mappings},
            {"A": (1,), "B": ()},
        )
        self.assertEqual(
            symbol_state(observed_symbol, expected=expected_symbol),
            symbol_state(expected_symbol),
        )

        design = Schematic(
            "excluded-device-pins",
            "Excluded device pins",
            (
                Page(
                    "page",
                    "Page",
                    (
                        Instance("U1", observed_symbol.id, "A", Point(100, 100), device="A"),
                        Instance("U2", observed_symbol.id, "B", Point(300, 100), device="B"),
                    ),
                ),
            ),
            (observed_symbol,),
        )
        source_dsn = write_sources(design, directory / "authored-schematic")
        native_dsn = directory / "native" / "generation-1.dsn"
        build_schematic(source_dsn, native_dsn, directory / "state-dsn-1", runtime)

        all_pins = observe_all_pins(native_dsn, runtime.runtime, directory / "all-portinsts")
        all_positions = {
            (pin.reference, pin.device, pin.position, pin.excluded) for pin in all_pins.pins
        }
        self.assertEqual(
            all_positions,
            {
                ("U1", "A", 0, False),
                ("U1", "A", 1, True),
                ("U2", "B", 0, False),
                ("U2", "B", 1, False),
            },
        )
        if reordered_rows:
            self.assertEqual(
                {
                    (pin.reference, pin.position): pin.number
                    for pin in all_pins.pins
                    if not pin.excluded
                },
                {("U1", 0): "1", ("U2", 0): "3", ("U2", 1): "4"},
            )
        default_positions = default_port_pin_positions(
            native_dsn, runtime.runtime, directory / "default-portiter"
        )
        self.assertEqual(
            default_positions,
            frozenset({("U1", "A", 0), ("U2", "B", 0), ("U2", "B", 1)}),
        )

        extracted_dsn = extract_schematic(
            native_dsn,
            directory / "reopened-dsn",
            directory / "state-dsn-reopen",
            runtime,
        )
        observed_design = load_schematic(extracted_dsn).value
        self.assertEqual(schematic_state(observed_design, expected=design), schematic_state(design))

        native_dsn.rename(directory / "native" / "unavailable-generation-1.dsn")
        source_dsn.parent.rename(directory / "unavailable-authored-schematic")
        generation_two = directory / "native" / "generation-2.dsn"
        build_schematic(
            extracted_dsn,
            generation_two,
            directory / "state-dsn-2",
            runtime,
        )
        extracted_two = extract_schematic(
            generation_two,
            directory / "reopened-dsn-2",
            directory / "state-dsn-reopen-2",
            runtime,
        )
        self.assertEqual(
            schematic_state(load_schematic(extracted_two).value, expected=design),
            schematic_state(design),
        )


if __name__ == "__main__":
    unittest.main()
