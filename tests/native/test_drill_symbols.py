"""Source-isolated manufacturing figures retain their complete native state."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import Drill, Pad, Padstack
from plaineda.footprint.drilling import DrillSymbol, Manufacturing, Tolerance
from plaineda.footprint.parameters import TextBlock
from plaineda.native.allegro.build import build
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import verify
from plaineda.native.allegro.source_reader import read
from tests.fixtures.pad_masters import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro runtime test.")
class DrillSymbolPersistenceTests(unittest.TestCase):
    def test_all_characterized_figures_null_dimensions_and_slot_characters_in_four_units(self):
        runtime = Runtime.discover(timeout=120)
        figures = (
            "NULL",
            "CIRCLE",
            "SQUARE",
            "RECTANGLE",
            "OBLONG_X",
            "OBLONG_Y",
            "HEXAGON_X",
            "HEXAGON_Y",
            "OCTAGON",
            "CROSS",
            "DIAMOND",
            "TRIANGLE_1",
        )
        for unit, accuracy in (("mm", 4), ("mil", 2), ("in", 4), ("um", 2)):
            with self.subTest(unit=unit):
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                print(f"Drill symbol evidence: {root}", flush=True)
                factor = {"mm": D(1), "mil": D(40), "in": D("0.04"), "um": D(1000)}[unit]
                zero = Point(D(0), D(0))
                pads = tuple(
                    Pad(layer, "REGULAR", "CIRCLE", 8 * factor, 8 * factor, zero)
                    for layer in ("BOTTOM", "TOP")
                )
                recipes = []
                for index, figure in enumerate(figures):
                    width, height = (
                        (3, 5)
                        if figure in {"RECTANGLE", "OBLONG_Y"}
                        else (5, 3)
                        if figure == "OBLONG_X"
                        else (3, 3)
                    )
                    recipes.append(
                        Padstack(
                            EntityId(f"padstack:figure-{index}"),
                            f"PDS_{index}",
                            "THROUGH_PIN",
                            Drill(
                                "CIRCLE_DRILL",
                                factor,
                                factor,
                                "PLATED",
                                zero,
                                Manufacturing(
                                    symbol=DrillSymbol(
                                        figure, width * factor, height * factor, "ABC"
                                    )
                                ),
                            ),
                            pads,
                        )
                    )
                recipes.append(
                    Padstack(
                        EntityId("padstack:equal-rectangle"),
                        "PDS_EQUAL_RECTANGLE",
                        "THROUGH_PIN",
                        Drill(
                            "CIRCLE_DRILL",
                            factor,
                            factor,
                            "PLATED",
                            zero,
                            Manufacturing(
                                symbol=DrillSymbol("RECTANGLE", 3 * factor, 3 * factor, "ER")
                            ),
                        ),
                        pads,
                    )
                )
                recipes.append(
                    Padstack(
                        EntityId("padstack:slot"),
                        "PDS_SLOT",
                        "THROUGH_PIN",
                        Drill(
                            "OVAL_SLOT",
                            2 * factor,
                            4 * factor,
                            "NON_PLATED",
                            zero,
                            Manufacturing(
                                symbol=DrillSymbol("OBLONG_Y", 2 * factor, 4 * factor, "OD")
                            ),
                        ),
                        pads,
                    )
                )
                authored = replace(
                    sources(Units(unit, accuracy)), masters=(), padstacks=tuple(recipes)
                )
                no_hole = Padstack(
                    EntityId("padstack:inactive-metadata"),
                    "PDS_NO_HOLE",
                    "SMD",
                    Drill(
                        "NONE",
                        D(0),
                        D(0),
                        "",
                        zero,
                        Manufacturing(
                            tolerance=Tolerance(factor, 2 * factor),
                            symbol=DrillSymbol("NULL", D(0), D(0), "0"),
                        ),
                    ),
                    (
                        pads[1],
                        Pad(
                            "SOLDERMASK_TOP",
                            "SOLDERMASK",
                            "NULL",
                            D(0),
                            D(0),
                            Point(factor, -factor),
                        ),
                    ),
                )
                authored = replace(authored, padstacks=authored.padstacks + (no_hole,))
                authored = replace(
                    authored,
                    text_blocks=(
                        TextBlock(
                            EntityId("text-block:named"),
                            16,
                            factor,
                            2 * factor,
                            factor / 10,
                            factor / 5,
                            3 * factor,
                            "Pin_Numbers",
                        ),
                    ),
                )
                package = authored.write(root / "sources", root / "state")
                result = build(package, root / "result.dra", root / "state", runtime)
                first = read(
                    observe(result.output, root / "independent", runtime),
                    authored.id,
                    authored.name,
                ).sources
                self.assertEqual(
                    tuple(p.document() for p in first.padstacks),
                    tuple(p.document() for p in authored.padstacks),
                )
                self.assertEqual(
                    next(block.name for block in first.text_blocks if block.index == 16),
                    "Pin_Numbers",
                )
                second_package = first.write(root / "relocated/sources", root / "state")
                second = build(second_package, root / "second.dra", root / "state", runtime)
                actual = read(
                    observe(second.output, root / "second-independent", runtime),
                    authored.id,
                    authored.name,
                ).sources
                self.assertEqual(verify(first, actual), ())


if __name__ == "__main__":
    unittest.main()
