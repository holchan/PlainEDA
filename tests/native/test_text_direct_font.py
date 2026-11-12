"""Probe whether a font-family name can be used without a native Text Style owner."""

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
from plaineda.footprint.package import read as read_package
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.build import build
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_reader import read as read_native


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeDirectFontTests(unittest.TestCase):
    def test_unowned_font_name_persists_only_as_default_block(self):
        evidence_base = Path(
            os.environ.get("PLAINEDA_TASK179_TEXT_EVIDENCE_ROOT", tempfile.gettempdir())
        )
        root = evidence_base / "task179-text-direct-font" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Task179 direct-font evidence: {root}", flush=True)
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
        seed_digest = hashlib.sha256(seed.output.read_bytes()).hexdigest()

        attempt_font_name_as_text_style = r"""
(setq styleNames (axlDBGetTextStyle nil))
(when (member "Arial" styleNames) (error "DIRECT_FONT_FIXTURE_NOT_DISCRIMINATING"))
(setq defaultOrientation (make_axlTextOrientation
 ?rotation 0.0 ?mirrored nil ?justify "left"))
(setq defaultResult
 (axlDBCreateText "TASK179_NO_SELECTOR_CONTROL" (list 0 0) defaultOrientation
  "PACKAGE GEOMETRY/SILKSCREEN_TOP" nil))
(unless (and defaultResult (car defaultResult))
 (error "NO_SELECTOR_CONTROL_CREATION_FAILED"))
(setq fontNameOrientation (make_axlTextOrientation
 ?textStyle "Arial" ?rotation 0.0 ?mirrored nil ?justify "left"))
(setq attempt
 (errset
  (axlDBCreateText "TASK179_DIRECT_FONT" (list 0 0) fontNameOrientation
   "PACKAGE GEOMETRY/SILKSCREEN_TOP" nil)
  nil))
(unless (axlSaveDesign ?design "direct_font.dra" ?noMru t ?noConfirm t)
 (error "DIRECT_FONT_SAVE_FAILED"))
"""
        runtime.run(
            root / "native-direct-font-api-attempt",
            attempt_font_name_as_text_style,
            source=seed.output,
            required=("axlDBGetTextStyle", "make_axlTextOrientation", "axlDBCreateText"),
        )
        self.assertEqual(hashlib.sha256(seed.output.read_bytes()).hexdigest(), seed_digest)

        direct_font_dra = root / "native-direct-font-api-attempt" / "direct_font.dra"
        reopened = observe(direct_font_dra, root / "independent-reopen", runtime)
        text_objects = related(reopened.object(reopened.root).attributes.get("text"), reopened)
        matching = {
            marker: [item for item in text_objects if item.attributes.get("text") == marker]
            for marker in ("TASK179_NO_SELECTOR_CONTROL", "TASK179_DIRECT_FONT")
        }
        self.assertEqual(
            {key: len(value) for key, value in matching.items()},
            {
                "TASK179_NO_SELECTOR_CONTROL": 1,
                "TASK179_DIRECT_FONT": 1,
            },
        )
        fields = {marker: dict(matching[marker][0].attributes.entries) for marker in matching}
        selector_fields = ("textBlock", "textStyle", "font", "fontName", "fontFamily")
        default_selectors = {
            key: fields["TASK179_NO_SELECTOR_CONTROL"].get(key) for key in selector_fields
        }
        font_name_selectors = {
            key: fields["TASK179_DIRECT_FONT"].get(key) for key in selector_fields
        }
        result: dict[str, object] = {
            "font_family_argument": "Arial",
            "native_style_owner_named_Arial_before_attempt": False,
            "independent_reopen": True,
            "no_selector_control_fields": {
                key: repr(value) for key, value in default_selectors.items()
            },
            "font_name_attempt_fields": {
                key: repr(value) for key, value in font_name_selectors.items()
            },
            "same_persisted_selector_facts": default_selectors == font_name_selectors,
            "result": "SAME_AS_DEFAULT_TEXT_BLOCK"
            if default_selectors == font_name_selectors
            else "DIFFERENT_NATIVE_FACTS",
            "run_directory": str(root),
        }
        self.assertEqual(default_selectors, font_name_selectors)
        try:
            extracted = read_native(reopened, authored.id, authored.name).sources
        except PlainEDAError as exc:
            result["source_reader"] = {
                "result": "REFUSED",
                "diagnostic_code": exc.diagnostic.code,
                "diagnostic": str(exc),
            }
        else:
            observed_texts = {item.value: item for item in extracted.texts}
            control = observed_texts["TASK179_NO_SELECTOR_CONTROL"]
            candidate = observed_texts["TASK179_DIRECT_FONT"]
            result["source_reader"] = {
                "result": "READ_AS_OBSERVED_BLOCK",
                "control": {"font_style": control.font_style, "block_number": control.block_number},
                "font_name_attempt": {
                    "font_style": candidate.font_style,
                    "block_number": candidate.block_number,
                },
            }
            self.assertIsNone(candidate.font_style)
            self.assertEqual(candidate.block_number, 1)
            self.assertIsNone(control.font_style)
            self.assertEqual(control.block_number, 1)

        (root / "characterization.json").write_text(
            json.dumps(result, indent=2) + "\n", encoding="utf-8"
        )
        print("TASK179_DIRECT_FONT_RESULT=" + json.dumps(result, sort_keys=True), flush=True)


if __name__ == "__main__":
    unittest.main()
