"""NULL-pad staging is typed, scoped and refuses incomplete native conversion."""

import json
import subprocess
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from xml.etree.ElementTree import fromstring

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, table
from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import Drill, Pad, PadContext, Padstack
from plaineda.footprint.drilling import DrillSymbol, Manufacturing
from plaineda.footprint.operations import create
from plaineda.footprint.package import read
from plaineda.native.allegro import contacts, padstack_xml
from plaineda.native.allegro.build import build
from plaineda.native.allegro.runtime import Runtime
from tests.support import temporary_directory


class PadstackXmlTests(unittest.TestCase):
    def test_zero_drill_keeps_its_kind_and_does_not_invent_inherited_companions(self):
        zero = Point(D(0), D(0))
        recipe = Padstack(
            EntityId("padstack:zero"),
            "ZERO",
            "THROUGH_PIN",
            Drill("CIRCLE_DRILL", D(0), D(0), "PLATED", zero),
            (
                Pad("L2", "REGULAR", "CIRCLE", D(1), D(1), zero),
                Pad("L3", "REGULAR", "CIRCLE", D(1), D(1), zero),
            ),
        )
        context = PadContext(("TOP", "L2", "L3", "BOTTOM"))
        self.assertEqual(
            Padstack.read(recipe.document()).document(compact=False), recipe.document(compact=False)
        )
        xml = fromstring(padstack_xml.document((recipe,), Units("mm", 4), context))
        self.assertEqual(xml.findtext("padstack/drillinfo/slothole/holetype"), "CIRCLE")
        self.assertEqual(xml.findtext("padstack/drillinfo/slothole/width"), "0")
        self.assertEqual(len(xml.findall("padstack/pad")), 2)
        backwards = replace(recipe, pads=tuple(reversed(recipe.pads)))
        self.assertEqual(
            padstack_xml.document((backwards,), Units("mm", 4), context),
            padstack_xml.document((recipe,), Units("mm", 4), context),
        )
        self.assertIn(
            '(axlLoadPadstack "ZERO")',
            "\n".join(contacts.plan((recipe,), (), Units("mm", 4), context)),
        )
        for altered in (
            replace(recipe, fixed=True),
            replace(recipe, drill=replace(recipe.drill, plating="NON_PLATED")),
            replace(recipe, pads=()),
            replace(recipe, pads=(replace(recipe.pads[0], offset=Point(D(1), D(0))),)),
        ):
            with self.subTest(altered=altered), self.assertRaises(PlainEDAError):
                padstack_xml.validate(altered, Units("mm", 4), context)

    def setUp(self):
        temporary = temporary_directory()
        self.root = temporary.__enter__()
        self.addCleanup(temporary.__exit__, None, None, None)
        self.zero = Point(D(0), D(0))
        self.units = Units("mm", 4)
        self.context = PadContext(("TOP", "L2_NULL", "L3_INHERITED", "BOTTOM"))
        pads = tuple(
            Pad(layer, category, "CIRCLE", D(2), D(2), self.zero)
            for layer in ("TOP", "BOTTOM", "DEFAULT_INTERNAL")
            for category in ("REGULAR", "ANTIPAD", "THERMAL")
        )
        pads += tuple(
            Pad("L2_NULL", category, "NULL", D(0), D(0), self.zero)
            for category in ("REGULAR", "ANTIPAD", "THERMAL")
        )
        self.recipe = Padstack(
            EntityId("padstack:null"),
            "Null_Layer",
            "THROUGH_PIN",
            Drill(
                "CIRCLE_DRILL",
                D("0.5"),
                D("0.5"),
                "PLATED",
                self.zero,
                Manufacturing(symbol=DrillSymbol("CIRCLE", D(1), D(1), "&")),
            ),
            pads,
        )

    def test_complete_null_group_uses_staging_and_absence_keeps_the_native_constructor(self):
        self.assertEqual(
            padstack_xml.selected((self.recipe,), self.units, self.context), (self.recipe,)
        )
        regular = replace(self.recipe, pads=self.recipe.pads[:-3])
        self.assertEqual(padstack_xml.selected((regular,), self.units, self.context), ())
        staged = "\n".join(contacts.plan((self.recipe,), (), self.units, self.context))
        self.assertIn('(axlLoadPadstack "Null_Layer")', staged)
        self.assertNotIn("axlDBCreatePadStack", staged)
        ordinary = "\n".join(contacts.plan((regular,), (), self.units, self.context))
        self.assertIn("axlDBCreatePadStack", ordinary)
        self.assertNotIn("axlLoadPadstack", ordinary)

    def test_xml_uses_shared_quantities_explicit_nulls_and_characterized_unit_names(self):
        for unit, token in (("mm", "mm"), ("mil", "mils"), ("in", "inch"), ("um", "um")):
            with self.subTest(unit=unit):
                xml = fromstring(
                    padstack_xml.document((self.recipe,), Units(unit, 4), self.context)
                )
                self.assertEqual(xml.findtext("padstack/units"), token)
                self.assertEqual(xml.findtext("padstack/drillinfo/drillsymbol/characters"), "&")
                pads = xml.findall("padstack/pad")
                empty = [pad for pad in pads if pad.findtext("layer") == "L2_NULL"]
                self.assertEqual(len(empty), 3)
                self.assertTrue(all(pad.findtext("figure") == "NONE" for pad in empty))
                self.assertEqual(
                    {pad.findtext("type") for pad in empty},
                    {"REGULAR_PAD", "ANTIPAD_PAD", "THERMAL_PAD"},
                )

    def test_partial_nulls_compile_inherited_companions_without_changing_authored_source(self):
        for category in padstack_xml.CATEGORIES:
            with self.subTest(category=category):
                recipe = replace(
                    self.recipe,
                    pads=tuple(
                        pad
                        for pad in self.recipe.pads
                        if pad.selector != "L2_NULL" or pad.category == category
                    ),
                )
                before = recipe.document(compact=False)
                xml = fromstring(padstack_xml.document((recipe,), self.units, self.context))
                actual = {
                    pad.findtext("type"): pad
                    for pad in xml.findall("padstack/pad")
                    if pad.findtext("layer") == "L2_NULL"
                }
                self.assertEqual(len(actual), 3)
                for companion in padstack_xml.CATEGORIES:
                    pad = actual[companion + "_PAD"]
                    self.assertEqual(
                        pad.findtext("figure"), "NONE" if companion == category else "CIRCLE"
                    )
                    self.assertEqual(pad.findtext("width"), "0" if companion == category else "2")
                self.assertEqual(recipe.document(compact=False), before)
                self.assertEqual(
                    padstack_xml.selected((recipe,), self.units, self.context), (recipe,)
                )

    def test_uncharacterized_required_controls_fail_before_native_calls(self):
        for changed in (
            replace(self.recipe, usage="THROUGH"),
            replace(self.recipe, fixed=True),
            replace(self.recipe, drill=replace(self.recipe.drill, offset=Point(D(1), D(0)))),
            replace(
                self.recipe,
                drill=replace(
                    self.recipe.drill,
                    manufacturing=replace(self.recipe.drill.manufacturing, tool_size="T1"),
                ),
            ),
            replace(self.recipe, name="../outside"),
        ):
            with self.subTest(recipe=changed), self.assertRaises(PlainEDAError):
                contacts.plan((changed,), (), self.units, self.context)

    def convert(self, *, code=0, error=False, missing=False, timeout=False, changed_tool=False):
        installation = self.root / "cadence"
        executable = installation / "tools/bin/padstack_editor.exe"
        executable.parent.mkdir(parents=True)
        executable.write_bytes(b"owned fake converter")
        runtime = Runtime(installation, "Allegro_Test", timeout=1)
        process = Mock(pid=876543)
        terminated = False

        def stop(*_args, **_kwargs):
            nonlocal terminated
            terminated = True

        process.kill.side_effect = stop

        def launch(*args, **kwargs):
            native = kwargs["cwd"]
            self.assertEqual(args[0], [str(executable), "-x", "input.pxml"])
            self.assertEqual(
                (native / "home/pcbenv/env").read_text(),
                "source $ALLEGRO_INSTALL_DIR/text/env\nset padstack_nowarning_display\n",
            )
            if not missing:
                (native / "null_layer.pad").write_bytes(b"owned native candidate")
            (native / "input.log").write_text(
                "Warning-retained diagnostic\n" + ("Error-incomplete recipe\n" if error else "")
            )
            if changed_tool:
                executable.write_bytes(b"changed converter")
            process.args = args[0]

            def wait(timeout):
                if not terminated:
                    import time

                    time.sleep(timeout)
                    raise subprocess.TimeoutExpired(args[0], timeout)
                return 1

            process.wait.side_effect = wait if timeout else None
            process.wait.return_value = code
            return process

        with (
            patch.object(padstack_xml.subprocess, "Popen", side_effect=launch),
            patch.object(
                padstack_xml.tempfile,
                "TemporaryDirectory",
                side_effect=lambda **_kwargs: temporary_directory(),
            ),
            patch.object(padstack_xml.subprocess, "run", side_effect=stop) as terminate,
        ):
            try:
                return padstack_xml.materialize(
                    self.root / "staging", (self.recipe,), self.units, self.context, runtime
                )
            finally:
                if timeout:
                    if padstack_xml.os.name == "nt":
                        terminate.assert_called_once_with(
                            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                            capture_output=True,
                            timeout=15,
                            check=False,
                        )
                        process.kill.assert_not_called()
                    else:
                        terminate.assert_not_called()
                        process.kill.assert_called_once_with()

    def test_materialization_retains_warnings_and_fingerprints_exact_candidates(self):
        resources = self.convert()
        self.assertEqual(len(resources), 1)
        evidence = json.loads((self.root / "staging/execution.json").read_text())
        self.assertEqual(evidence["returncode"], 0)
        self.assertEqual(evidence["warnings"], ["Warning-retained diagnostic"])
        self.assertEqual(evidence["errors"], [])
        self.assertEqual(len(evidence["input_sha256"]), 64)

    def test_zero_exit_cannot_hide_conversion_errors(self):
        with self.assertRaises(PlainEDAError) as caught:
            self.convert(error=True)
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_EXECUTION_FAILED")
        self.assertTrue((self.root / "staging/input.log").is_file())

    def test_missing_output_refuses_publication(self):
        with self.assertRaises(PlainEDAError) as caught:
            self.convert(missing=True)
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_EXECUTION_FAILED")

    def test_changed_converter_refuses_publication(self):
        with self.assertRaises(PlainEDAError) as caught:
            self.convert(changed_tool=True)
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_EXECUTION_FAILED")

    def test_timeout_stops_only_its_owned_process_and_retains_diagnostics(self):
        original_root = self.root
        for platform in ("nt", "posix"):
            self.root = original_root / platform
            self.root.mkdir()
            with (
                self.subTest(platform=platform),
                patch.object(padstack_xml, "os", SimpleNamespace(name=platform)),
                patch.object(subprocess, "CREATE_NO_WINDOW", 0, create=True),
                self.assertRaises(PlainEDAError) as caught,
            ):
                self.convert(timeout=True)
            self.assertEqual(caught.exception.diagnostic.code, "NATIVE_TIMEOUT")
            self.assertTrue((self.root / "staging/input.pxml").is_file())
        self.root = original_root

    def test_converter_failure_preserves_source_and_existing_native_work(self):
        authored = create(self.root / "authored", "NULL pads", self.root / "state")
        rows = [{"kind": "SURFACE", "material": "AIR", "thickness": 0}]
        for index, name in enumerate(self.context.conductors):
            if index:
                rows.append({"kind": "DIELECTRIC", "material": "FR-4", "thickness": D("0.2")})
            rows.append(
                {"kind": "CONDUCTOR", "name": name, "material": "COPPER", "thickness": D("0.035")}
            )
        rows.append({"kind": "SURFACE", "material": "AIR", "thickness": 0})
        for index, row in enumerate(rows):
            row.update(id=f"layer:null-{index}", index=index)
        (authored.root / "technology.toml").write_text(
            dumps(
                table(
                    freeze(
                        {
                            "schema": "plaineda/footprint-technology/1",
                            "stackup": rows,
                            "layers": [],
                        }
                    )
                )
            ),
            encoding="utf-8",
        )
        directory = authored.root / "padstacks"
        directory.mkdir()
        (directory / "null.toml").write_text(dumps(self.recipe.document()), encoding="utf-8")
        domains = (
            table(authored.manifest.require("domains"))
            .with_field("padstacks", ("padstacks/null.toml",))
            .with_field("technology", "technology.toml")
        )
        (authored.root / "footprint.toml").write_text(
            dumps(authored.manifest.with_field("domains", domains)), encoding="utf-8"
        )
        source = read(authored.root)
        before = content_digest(source.root)
        destination = self.root / "edited.dra"
        destination.write_bytes(b"unextracted native edits")
        runtime = Mock()
        with (
            patch.object(
                padstack_xml,
                "materialize",
                side_effect=PlainEDAError("NATIVE_EXECUTION_FAILED", "Owned converter failed."),
            ),
            self.assertRaises(PlainEDAError) as caught,
        ):
            build(source, destination, self.root / "state", runtime, replace=True)
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_EXECUTION_FAILED")
        self.assertEqual(destination.read_bytes(), b"unextracted native edits")
        self.assertEqual(content_digest(source.root), before)
        runtime.run.assert_not_called()
        self.assertEqual(tuple(self.root.glob(".plaineda-*.lock")), ())


if __name__ == "__main__":
    unittest.main()
