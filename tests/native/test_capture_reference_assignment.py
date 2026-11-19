"""Capture's User Assigned Flag is observed independently, including invisible references."""

import json
import os
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.geometry import Point
from plaineda.native.capture.materialize import cstring
from plaineda.native.capture.port import NativeCapture
from plaineda.native.capture.runtime import Runtime
from plaineda.native.capture.semantics import schematic_state
from plaineda.schematic.engine import build, extract, load, write_sources
from plaineda.schematic.model import Instance, Page, Schematic
from plaineda.symbol.model import Display, PhysicalMapping, Pin, Symbol, Unit, View


@unittest.skipUnless(os.environ.get("PLAINEDA_CAPTURE_TESTS") == "1", "Opt-in Capture test.")
class NativeCaptureReferenceAssignmentTests(unittest.TestCase):
    def test_visible_and_invisible_fixed_references_two_generations_and_native_edit(self):
        unit = Unit("a", (View("normal", (Pin("p", "P", 0, Point(0, 0), Point(0, 0)),)),))
        symbol = Symbol(
            "leaf",
            "Leaf",
            (unit, replace(unit, id="b")),
            mappings=(
                PhysicalMapping("a", ((0, "1"),), designator="A"),
                PhysicalMapping("b", ((0, "2"),), designator="B"),
            ),
            numbering=1,
        )
        visible = Instance(
            "U1",
            "leaf",
            "a",
            Point(100, 100),
            reference_fixed=True,
            displays=(Display("Part Reference", Point(0, -10)),),
        )
        invisible = replace(visible, reference="U2", at=Point(200, 100), displays=())
        unfixed = replace(visible, reference="U3", at=Point(300, 100), reference_fixed=False)
        value = Schematic(
            "s",
            "Reference assignment",
            (Page("p", "Page", (visible, invisible, unfixed)),),
            (symbol,),
        )
        evidence = Path(
            os.environ.get(
                "PLAINEDA_NATIVE_TEST_ROOT", str(
                Path(__file__).resolve().parents[2] / ".plaineda/capture-tests"
            )
            )
        )
        directory = evidence / str(uuid4())[:8]
        print(f"Capture reference assignment evidence: {directory}", flush=True)
        runtime = Runtime.discover()
        capture = NativeCapture(runtime)
        source = write_sources(value, directory / "authored")
        expected = schematic_state(value)
        for generation in (1, 2):
            native = directory / f"generation-{generation}.dsn"
            build(source, native, directory / f"state-{generation}", capture)
            extracted = extract(
                native,
                directory / f"extracted-{generation}",
                directory / f"extract-state-{generation}",
                capture,
            )
            actual = load(extracted).value
            self.assertEqual(expected, schematic_state(actual))
            states = {i.reference: i.reference_fixed for i in actual.pages[0].instances}
            self.assertEqual(states, {"U1": True, "U2": True, "U3": False})
            self.assertEqual(
                next(i for i in actual.pages[0].instances if i.reference == "U2").displays, ()
            )
            native.rename(directory / f"unavailable-{generation}.dsn")
            source.parent.rename(directory / f"unavailable-source-{generation}")
            source = extracted

        # A direct native edit changes no text or XML plan. Extraction must
        # recover the changed invisible Reference assignment from a fresh Dbo session.
        edited = directory / "native-edit.dsn"
        build(source, edited, directory / "edit-state", capture)
        script = [
            "set status [DboState]",
            "set session [DboTclHelper_sCreateSession]",
            f"set design [$session GetDesignAndSchematics {cstring(edited)} $status]",
            f"set scene [$design GetSchematic {cstring('main')} $status]",
            f"set page [$scene GetPage {cstring('Page')} $status]",
            "set parts [$page NewPartInstsIter $status]",
            "set part [$parts NextPartInst $status]",
            "set changed 0",
            'while {$part ne "NULL"} {',
            " set reference [DboTclHelper_sMakeCString]",
            " $part GetReferenceDesignator $reference",
            ' if {[DboTclHelper_sGetConstCharPtr $reference] eq "U2"} {',
            f"  $part SetUserEditAttributeOnProp {cstring('Reference')} 0",
            "  $part MarkModified",
            "  incr changed",
            " }",
            " set part [$parts NextPartInst $status]",
            "}",
            "delete_DboPagePartInstsIter $parts",
            "if {$changed != 1} {error REFERENCE_EDIT_OWNER_MISSING}",
            "$page MarkModified",
            "set saved [$scene SavePage $page]",
            "if {[$saved Failed]} {error REFERENCE_EDIT_PAGE_SAVE_FAILED}",
            "set saved [$design SaveSchematic $scene]",
            "if {[$saved Failed]} {error REFERENCE_EDIT_SCENE_SAVE_FAILED}",
            "set saved [$session SaveDesign $design]",
            "if {[$saved Failed]} {error REFERENCE_EDIT_SAVE_FAILED}",
            "DboTclHelper_sDeleteSession $session",
        ]
        runtime.run("\n".join(script), directory / "causal-edit")
        changed_source = extract(
            edited, directory / "edited-source", directory / "edited-state", capture
        )
        changed = load(changed_source).value
        self.assertEqual(
            {i.reference: i.reference_fixed for i in changed.pages[0].instances},
            {"U1": True, "U2": False, "U3": False},
        )
        edited.rename(directory / "unavailable-edited.dsn")
        source.parent.rename(directory / "unavailable-prior-source")
        build(
            changed_source,
            directory / "edited-rebuilt.dsn",
            directory / "edited-rebuild-state",
            capture,
        )
        (directory / "proof.json").write_text(
            json.dumps(
                {
                    "status": "passed",
                    "generations": 2,
                    "visible_fixed": True,
                    "invisible_fixed": True,
                    "unfixed_control": True,
                    "independent_native_clear_and_rebuild": True,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
