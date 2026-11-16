"""Every Schematic Page belongs to exactly one declared hierarchy scene."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.native.capture.semantics import schematic_state
from plaineda.schematic.connectivity import compile
from plaineda.schematic.hierarchy import occurrence_paths, resolve
from plaineda.schematic.model import Page, Scene, Schematic


class SchematicSceneMembershipTests(unittest.TestCase):
    def test_unassigned_page_is_rejected_at_model_boundary(self):
        with self.assertRaises(PlainEDAError) as caught:
            Schematic(
                "design",
                "Design",
                (Page("unassigned", "Unassigned"),),
                scenes=(Scene("main", ()),),
            )

        self.assertEqual(caught.exception.diagnostic.code, "REFERENCE_NOT_FOUND")
        self.assertEqual(caught.exception.diagnostic.location, "unassigned")

    def test_page_assigned_to_multiple_scenes_is_ambiguous(self):
        with self.assertRaises(PlainEDAError) as caught:
            Schematic(
                "design",
                "Design",
                (Page("shared", "Shared"),),
                scenes=(Scene("main", ("shared",)), Scene("child", ("shared",))),
            )

        self.assertEqual(caught.exception.diagnostic.code, "REFERENCE_AMBIGUOUS")
        self.assertIn("shared", caught.exception.diagnostic.location)

    def test_disjoint_scene_membership_is_usable_by_capture_consumers(self):
        value = Schematic(
            "design",
            "Design",
            (Page("parent", "Parent"), Page("child-page", "Child")),
            scenes=(Scene("main", ("parent",)), Scene("child", ("child-page",))),
        )

        self.assertEqual(
            {page: scene.name for scene in value.memberships for page in scene.pages},
            {"parent": "main", "child-page": "child"},
        )
        self.assertEqual(occurrence_paths(value), {(): None})
        self.assertIsInstance(schematic_state(value), Table)
        self.assertEqual(resolve(value, compile(value)).occurrences, ((),))


if __name__ == "__main__":
    unittest.main()
