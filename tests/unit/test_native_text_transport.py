"""Standalone Text targets use semantic matching without private identity properties."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.constraints import Assignment as ConstraintAssignment
from plaineda.footprint.constraints import Constraints
from plaineda.footprint.constraints import Definition as ConstraintDefinition
from plaineda.footprint.parameters import TextBlock
from plaineda.footprint.properties import Assignment, Definition
from plaineda.footprint.text import Text
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.metadata import Catalog
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from plaineda.native.allegro.text import plan, verify
from tests.fixtures.pad_masters import sources
from tests.support import temporary_directory


class NativeTextTransportTests(unittest.TestCase):
    def setUp(self):
        self.units = Units("mm", 4)
        self.block = TextBlock(
            EntityId("block:notes"), 0, D("0.5"), D(1), D("0.1"), D(0), D(1)
        )
        self.owner = Text(
            EntityId("text:owner"),
            0,
            "DUP",
            Point(D(1), D(2)),
            D(0),
            False,
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            self.block.id,
        )
        self.unkeyed = replace(self.owner, id=EntityId("text:unkeyed"), index=1)

    def test_plan_omits_private_identity_unless_text_is_a_relationship_target(self):
        program = "\n".join(plan((self.owner,), (self.block,), self.units))
        self.assertNotIn("PLAINEDA_ENTITY_ID", program)
        self.assertIn('setarray pedaEntities "text:owner"', program)

        keyed = "\n".join(
            plan((self.owner,), (self.block,), self.units, frozenset({"text:owner"}))
        )
        self.assertNotIn("PLAINEDA_ENTITY_ID", keyed)
        self.assertIn('(setarray pedaEntities "text:owner" pedaObject)', keyed)

    def test_catalog_keeps_only_text_ids_referenced_by_properties_or_constraints(self):
        base = replace(
            sources(self.units),
            masters=(),
            padstacks=(),
            artworks=(),
            texts=(self.owner,),
            text_blocks=(self.block,),
        )
        with temporary_directory() as root:
            plain = base.write(root / "plain", root / "state")
            self.assertEqual(Catalog.from_footprint(plain).texts, ())

            property_source = replace(
                base,
                definitions=(
                    Definition("REVIEW", "STRING", ("texts",), False, "", None, None),
                ),
                assignments=(Assignment(self.owner.id.value, "REVIEW", "visible"),),
            )
            property_package = property_source.write(root / "property", root / "state")
            self.assertEqual(Catalog.from_footprint(property_package).texts, (self.owner.id,))

            constraint = ConstraintDefinition(
                EntityId("constraint:physical"), "Physical", "PHYSICAL"
            )
            constraint_source = replace(
                base,
                constraints=Constraints(
                    (constraint,),
                    (ConstraintAssignment(self.owner.id.value, constraint.id),),
                ),
            )
            constraint_package = constraint_source.write(root / "constraint", root / "state")
            self.assertEqual(Catalog.from_footprint(constraint_package).texts, (self.owner.id,))

    def test_verifier_binds_only_explicitly_keyed_text_owners(self):
        native = tuple(
            NativeObject(
                f"native:{index}",
                Fields(
                    tuple(
                        sorted(
                            {
                                "objType": "text",
                                "text": "DUP",
                                "textBlock": "1",
                                "layer": self.owner.layer,
                                "justify": "LEFT",
                                "isMirrored": None,
                                "mirrorType": "NO",
                                "rotation": D(0),
                                "xy": (D(1), D(2)),
                            }.items()
                        )
                    )
                ),
                None,
            )
            for index in range(2)
        )
        root = NativeObject(
            "root",
            Fields((("text", tuple(Foreign(item.locator) for item in native)),)),
            None,
        )
        observed = Observation("root", ("SYMBOL", "PACKAGE"), (root, *native), (), (), ())
        self.assertEqual(len(related(root.attributes.get("text"), observed)), 2)

        verify(
            (self.owner, self.unkeyed),
            (self.block,),
            self.units,
            observed,
            {self.owner.id.value: native[0]},
            keyed_text_ids=frozenset({self.owner.id.value}),
        )
        with self.assertRaises(PlainEDAError):
            verify(
                (self.owner, self.unkeyed),
                (self.block,),
                self.units,
                observed,
                {},
                keyed_text_ids=frozenset({self.owner.id.value}),
            )


if __name__ == "__main__":
    unittest.main()
