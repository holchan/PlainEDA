"""Native Via creation and observed-surface extraction are verified."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
NATIVE_ROOT = Path(os.environ.get("PLAINEDA_NATIVE_TEST_ROOT", ROOT / ".plaineda/native-tests"))
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import freeze, load, table
from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId
from plaineda.footprint.artwork import Point
from plaineda.footprint.constraints import Constraints, Value
from plaineda.footprint.constraints import Definition as Cset
from plaineda.footprint.contacts import Drill, Pad, Padstack, PadstackRef, Via
from plaineda.footprint.electrical import Electrical, Net
from plaineda.footprint.package import blank
from plaineda.footprint.parameters import Settings
from plaineda.footprint.properties import Assignment, Definition
from plaineda.footprint.sources import Sources
from plaineda.footprint.technology import Technology
from plaineda.native.allegro.build import build
from plaineda.native.allegro.extraction import extract
from plaineda.native.allegro.runtime import Runtime


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeViaPersistenceTests(unittest.TestCase):
    def test_native_reopen_verifies_sparse_vias_and_reports_dictionary_gap(self):
        root = NATIVE_ROOT / str(uuid4())
        print(f"Via public extraction evidence: {root}", flush=True)
        recipe = Padstack(
            EntityId("padstack:via"),
            "AUTH_VIA",
            "THROUGH_VIA",
            Drill("CIRCLE_DRILL", D(".3"), D(".3"), "PLATED", Point(D(".05"), D(".02"))),
            (
                Pad("TOP", "REGULAR", "RECTANGLE", D("1.2"), D(".8"), Point(D(".1"), D(".05"))),
                Pad("BOTTOM", "REGULAR", "RECTANGLE", D("1.6"), D(".6"), Point(D("-.1"), D(".04"))),
            ),
        )
        placed = (
            Via(
                EntityId("via:plain"),
                2,
                PadstackRef(recipe.name),
                Point(D(-5), D(-2)),
                D(23),
                net="VIA_NAMED",
            ),
            Via(
                EntityId("via:both"), 7, PadstackRef(recipe.name), Point(D(0), D(2)), D(37), "BOTH"
            ),
            Via(
                EntityId("via:geometry"),
                19,
                PadstackRef(recipe.name),
                Point(D(4), D(-2)),
                D("11.11"),
                "GEOMETRY",
            ),
            Via(
                EntityId("via:pin-recipe"),
                23,
                PadstackRef("AUTH_PIN"),
                Point(D(8), D(2)),
            ),
        )
        pin_recipe = replace(
            recipe, id=EntityId("padstack:pin"), name="AUTH_PIN", usage="THROUGH_PIN"
        )
        definitions = (
            Definition("VIA_ROLE", "STRING", ("vias",), False, "", None, None),
            Definition("VIA_ZERO", "INTEGER", ("vias",), False, "", None, None),
        )
        assignments = (
            Assignment(placed[0].id.value, "VIA_ROLE", "authored"),
            Assignment(placed[1].id.value, "VIA_ZERO", 0),
        )
        constraints = Constraints(
            (
                Cset(
                    EntityId("constraint:via"),
                    "Physical",
                    "VIA_PHYSICAL",
                    (Value("width_min", D(".2"), "TOP"), Value("allow_etch", False, "BOTTOM")),
                ),
            )
        )
        design = (
            blank("design")
            .without("source")
            .with_field(
                "extents",
                table(
                    freeze(
                        {
                            "min_x": -20,
                            "min_y": -20,
                            "max_x": 20,
                            "max_y": 20,
                        }
                    )
                ),
            )
        )
        authored = Sources(
            EntityId("footprint:vias"),
            "Authored Vias",
            design,
            Technology((), ()),
            (recipe, pin_recipe),
            (),
            (),
            (),
            Settings(),
            (),
            definitions,
            assignments,
            constraints=constraints,
            electrical=Electrical((Net(EntityId("net:via"), "VIA_NAMED"),)),
            vias=placed,
        )
        runtime = Runtime.discover(timeout=120)
        package = authored.write(root / "authored", root / "state")
        first = build(package, root / "authored.dra", root / "state", runtime)
        guard = content_digest(first.output)
        report_path = root / "extraction-report.toml"
        destination = root / "published"
        try:
            extracted = extract(
                first.output,
                destination,
                root / "extract-state",
                runtime,
                report_output=report_path,
            )
        except PlainEDAError as exc:
            report = load(report_path)
            self.assertEqual(report.require("operation_status"), "REFUSED")
            self.assertEqual(report.require("error_code"), exc.diagnostic.code)
            self.assertNotEqual(exc.diagnostic.code, "NATIVE_HIDDEN_DICTIONARY_UNOBSERVED")
            self.assertFalse(destination.exists())
        else:
            self.assertTrue((extracted.root / "footprint.toml").is_file())
            report = load(report_path)
            self.assertEqual(report.require("operation_status"), "SUCCEEDED")
        self.assertEqual(content_digest(first.output), guard)
        self.assertEqual(
            report.require("hidden_unused_property_dictionary_completeness"),
            "NOT_GUARANTEED",
        )
        self.assertFalse(report.require("full_fidelity_claimed"))
