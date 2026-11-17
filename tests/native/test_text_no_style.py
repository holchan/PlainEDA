"""Characterize native text authored without a Font Style or Text Block selector."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import freeze, table
from plaineda.core.values import EntityId
from plaineda.footprint.artwork import Point
from plaineda.footprint.package import read as read_package
from plaineda.footprint.sources import Sources
from plaineda.footprint.text import Text
from plaineda.native.allegro.build import build
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import verify as verify_sources
from plaineda.native.allegro.source_reader import read as read_native


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeTextNoStyleTests(unittest.TestCase):
    def test_source_no_style_reopens_as_default_block_and_roundtrips_generation_two(self):
        evidence_base = Path(
            os.environ.get("PLAINEDA_TASK179_TEXT_EVIDENCE_ROOT", tempfile.gettempdir())
        )
        root = evidence_base / "task179-text-no-style-source" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Task179 source No Style evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=180)

        base = Sources.resolved(read_package(ROOT / "docs/examples/footprint/contacts-basics"))
        design = base.design.with_field(
            "extents",
            table(freeze({"min_x": D(-50), "min_y": D(-50), "max_x": D(50), "max_y": D(50)})),
        )
        source_text = Text(
            EntityId("text:task179-source-no-style"),
            0,
            "TASK179_SOURCE_NO_STYLE",
            Point(D(0), D(0)),
            D(0),
            False,
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            None,
        )
        authored = replace(
            base,
            design=design,
            pins=(),
            padstacks=(),
            masters=(),
            text_blocks=(),
            texts=(source_text,),
            font_styles=(),
        )
        package = authored.write(root / "source-g1", root / "state-g1")
        source_row = table(package.section("text").require("texts")[0])
        self.assertIsNone(source_row.get("text_block"))
        self.assertIsNone(source_row.get("font_style"))

        first = build(package, root / "first.dra", root / "state-g1", runtime)
        reopened = observe(first.output, root / "independent-reopen-g1", runtime)
        native_texts = related(reopened.object(reopened.root).attributes.get("text"), reopened)
        selected = [
            item for item in native_texts if item.attributes.get("text") == source_text.value
        ]
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0].attributes.get("textBlock"), "1")
        self.assertNotIn("textStyle", dict(selected[0].attributes.entries))
        extracted = read_native(reopened, authored.id, authored.name).sources
        actual = next(item for item in extracted.texts if item.value == source_text.value)
        self.assertEqual(actual.block_number, 1)
        self.assertIsNone(actual.font_style)

        retired = root / "retired-generation-one"
        retired.mkdir()
        for path in (root / "source-g1", root / "state-g1", first.output):
            path.rename(retired / path.name)
        second_root = root / "generation-two"
        second_root.mkdir()
        second_package = extracted.write(second_root / "source", second_root / "state")
        second = build(second_package, second_root / "second.dra", second_root / "state", runtime)
        reopened_two = observe(second.output, second_root / "independent-reopen", runtime)
        rebuilt = read_native(reopened_two, extracted.id, extracted.name).sources
        verify_sources(extracted, rebuilt)
        second_text = next(item for item in rebuilt.texts if item.value == source_text.value)
        self.assertEqual(second_text.block_number, 1)
        self.assertIsNone(second_text.font_style)

    def test_text_without_style_or_block_selector_is_characterized(self):
        evidence_base = Path(
            os.environ.get("PLAINEDA_TASK179_TEXT_EVIDENCE_ROOT", tempfile.gettempdir())
        )
        root = evidence_base / "task179-text-no-style" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Task179 No Style evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=180)

        base = Sources.resolved(read_package(ROOT / "docs/examples/footprint/contacts-basics"))
        design = base.design.with_field(
            "extents",
            table(freeze({"min_x": D(-50), "min_y": D(-50), "max_x": D(50), "max_y": D(50)})),
        )
        authored = replace(
            base,
            design=design,
            pins=(),
            padstacks=(),
            masters=(),
            text_blocks=(),
            texts=(),
            font_styles=(),
        )
        package = authored.write(root / "seed-source", root / "seed-state")
        seed = build(package, root / "seed.dra", root / "seed-state", runtime)
        seed_hash = hashlib.sha256(seed.output.read_bytes()).hexdigest()

        create_without_selectors = r"""
(setq orientation (make_axlTextOrientation
 ?rotation 0.0 ?mirrored nil ?justify "left"))
(setq result
 (axlDBCreateText "TASK179_NO_STYLE" (list 0 0) orientation
  "PACKAGE GEOMETRY/SILKSCREEN_TOP" nil))
(unless (and result (car result)) (error "NO_STYLE_TEXT_CREATION_REFUSED"))
(unless (axlSaveDesign ?design "no_style.dra" ?noMru t ?noConfirm t)
 (error "NO_STYLE_SAVE_FAILED"))
"""
        try:
            runtime.run(
                root / "native-create-no-style",
                create_without_selectors,
                source=seed.output,
                required=("make_axlTextOrientation", "axlDBCreateText", "axlSaveDesign"),
            )
        except PlainEDAError as exc:
            evidence = {
                "creation": "REFUSED_OR_RUN_FAILED",
                "diagnostic_code": exc.diagnostic.code,
                "diagnostic": str(exc),
                "seed_sha256_unchanged": hashlib.sha256(seed.output.read_bytes()).hexdigest()
                == seed_hash,
                "run_directory": str(root / "native-create-no-style"),
            }
            (root / "characterization.json").write_text(
                json.dumps(evidence, indent=2) + "\n", encoding="utf-8"
            )
            print("TASK179_NO_STYLE_RESULT=" + json.dumps(evidence, sort_keys=True), flush=True)
            self.assertEqual(hashlib.sha256(seed.output.read_bytes()).hexdigest(), seed_hash)
            self.fail(
                "The No Style oracle did not create its native fixture: "
                f"{exc.diagnostic.code}: {exc}"
            )

        created = root / "native-create-no-style" / "no_style.dra"
        self.assertEqual(hashlib.sha256(seed.output.read_bytes()).hexdigest(), seed_hash)
        reopened = observe(created, root / "independent-reopen", runtime)
        text_objects = related(reopened.object(reopened.root).attributes.get("text"), reopened)
        matching = [
            item for item in text_objects if item.attributes.get("text") == "TASK179_NO_STYLE"
        ]
        self.assertEqual(len(matching), 1)
        native_text = matching[0]
        available = dict(native_text.attributes.entries)
        block = available.get("textBlock")
        style = available.get("textStyle")
        result: dict[str, object] = {
            "creation": "CREATED",
            "independent_reopen": True,
            "text_count_for_marker": len(matching),
            "text_block_observed": repr(block),
            "text_style_observed": repr(style),
            "property_transport_observed": repr(native_text.properties),
            "source_reader": None,
            "run_directory": str(root),
        }

        try:
            extracted = read_native(reopened, authored.id, authored.name).sources
        except PlainEDAError as exc:
            result["source_reader"] = {
                "result": "REFUSED",
                "diagnostic_code": exc.diagnostic.code,
                "diagnostic": str(exc),
            }
            (root / "characterization.json").write_text(
                json.dumps(result, indent=2) + "\n", encoding="utf-8"
            )
            print("TASK179_NO_STYLE_RESULT=" + json.dumps(result, sort_keys=True), flush=True)
            self.assertIsNone(
                style, "A no-style fixture must not acquire a false named Font Style."
            )
            self.fail(
                "The No Style oracle could not read the independently reopened text: "
                f"{exc.diagnostic.code}: {exc}"
            )

        text = next(item for item in extracted.texts if item.value == "TASK179_NO_STYLE")
        result["source_reader"] = {
            "result": "READ",
            "font_style": text.font_style,
            "block_number": text.block_number,
        }
        (root / "characterization.json").write_text(
            json.dumps(result, indent=2) + "\n", encoding="utf-8"
        )
        print("TASK179_NO_STYLE_RESULT=" + json.dumps(result, sort_keys=True), flush=True)
        self.assertIsNone(style, "Allegro must not persist a named Font Style for this fixture.")
        self.assertIsNone(text.font_style, "No Style must not be fabricated as a named Font Style.")
        self.assertEqual(text.block_number, 1)
        self.assertEqual(extracted.font_styles, ())

        # The reopened native text has a numeric default owner. Retire every G1
        # source/state/native input before proving the source-only reconstruction.
        retired = root / "retired-generation-one"
        retired.mkdir()
        for path in (
            root / "seed-source",
            root / "seed-state",
            seed.output,
            created,
        ):
            path.rename(retired / path.name)

        second_root = root / "generation-two"
        second_root.mkdir()
        second_package = extracted.write(second_root / "source", second_root / "state")
        second = build(second_package, second_root / "second.dra", second_root / "state", runtime)
        reopened_two = observe(second.output, second_root / "independent-reopen", runtime)
        rebuilt = read_native(reopened_two, extracted.id, extracted.name).sources
        verify_sources(extracted, rebuilt)
        second_text = next(item for item in rebuilt.texts if item.value == "TASK179_NO_STYLE")
        self.assertIsNone(second_text.font_style)
        self.assertEqual(second_text.block_number, text.block_number)

        changed = replace(
            extracted,
            texts=tuple(
                replace(
                    item,
                    block=None,
                    block_number=None,
                    font_style="PLAINEDA_TASK179_FALSE_STYLE",
                )
                if item.value == "TASK179_NO_STYLE"
                else item
                for item in extracted.texts
            ),
        )
        with self.assertRaises(PlainEDAError):
            verify_sources(changed, rebuilt)


if __name__ == "__main__":
    unittest.main()
