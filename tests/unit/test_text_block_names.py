"""Text-block labels have one owner and require an independent public name witness."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId, Units
from plaineda.footprint.parameters import Settings, TextBlock
from plaineda.native.allegro.observation import Fields, Observation
from plaineda.native.allegro.textblocks import plan, verify


class TextBlockNameTests(unittest.TestCase):
    def test_labels_roundtrip_without_expanding_unnamed_blocks_and_duplicate_names_fail(self):
        block = TextBlock(
            EntityId("text-block:numbers"), 0, D(1), D(2), D("0.1"), D("0.2"), D(3), "Pin_Numbers"
        )
        expected = replace(block, id=EntityId("text-block:1"))
        self.assertEqual(TextBlock.read_all(Settings().document((block,))), (expected,))
        self.assertIsNone(replace(block, name="").document().get("name"))
        for name in ("invalid\nname", "x" * 1025):
            with self.assertRaises(PlainEDAError):
                replace(block, name=name)
        with self.assertRaises(PlainEDAError):
            TextBlock.read_all(
                Settings().document(
                    (
                        block,
                        replace(
                            block, index=1, id=EntityId("text-block:other"), name="pin_numbers"
                        ),
                    )
                )
            )

    def test_native_name_change_or_missing_getter_cannot_be_hidden_by_dimensions(self):
        block = TextBlock(
            EntityId("text-block:numbers"), 0, D(1), D(2), D("0.1"), D("0.2"), D(3), "Pin_Numbers"
        )
        fields = Fields(
            tuple(
                sorted(
                    {
                        "width": D(1),
                        "height": D(2),
                        "photoWidth": D("0.1"),
                        "charSpace": D("0.2"),
                        "lineSpace": D(3),
                        "userDefined": "Pin_Numbers",
                    }.items()
                )
            )
        )
        observation = Observation(
            "root",
            ("SYMBOL", "PACKAGE"),
            (),
            (("paramTextBlock:1", fields),),
            (),
            (("text-block-name:paramTextBlock:1", "Pin_Numbers"),),
        )
        verify((block,), Units("mm", 4), observation)
        for inventory in ((), (("text-block-name:paramTextBlock:1", "Other"),)):
            with self.assertRaises(PlainEDAError):
                verify((block,), Units("mm", 4), replace(observation, inventory=inventory))
        self.assertIn(
            'axlDBTextBlockSetName 1 "Pin_Numbers"', "\n".join(plan((block,), Units("mm", 4)))
        )
