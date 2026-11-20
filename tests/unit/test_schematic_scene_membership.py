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

    def test_erc_connection_diagnostic_fields_roundtrip_and_reject_non_erc(self):
        from plaineda.core.diagnostics import PlainEDAError
        from plaineda.core.geometry import Point
        from plaineda.schematic.model import (
            Connection,
            ConnectionRole,
            connection_data,
            connection_from_data,
        )

        erc = Connection(
            ConnectionRole.ERC,
            "Error(ORCAP-1628)",
            "erc",
            Point(10, 20),
            detail="J1,1 Power Connected to Output",
            error="ERROR(ORCAP-1628): Possible pin type conflict",
            strlocation="SCHEMATIC1, PAGE1 (10.0, 20.0)",
        )
        self.assertEqual(connection_from_data(connection_data(erc)), erc)
        with self.assertRaises(PlainEDAError):
            Connection(ConnectionRole.PORT, "P1", "port", Point(0, 0), detail="unexpected")


if __name__ == "__main__":
    unittest.main()
