"""Layer names are authored relationships; internal native keys cannot rescue edits."""

import unittest
from dataclasses import replace

from plaineda.commands.refactor import prepare
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, load
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.core.values import EntityId, Units
from plaineda.footprint.constraints import Assignment as ConstraintAssignment
from plaineda.footprint.constraints import Constraints
from plaineda.footprint.constraints import Definition as ConstraintDefinition
from plaineda.footprint.package import read
from plaineda.footprint.properties import Assignment, Definition
from plaineda.footprint.sources import Sources
from plaineda.footprint.technology import DrawingLayer, Technology
from plaineda.native.allegro.property_owners import assignments
from tests.support import temporary_directory


class LayerSourceUXTests(unittest.TestCase):
    def value(self):
        identity = EntityId("legacy-layer")
        return replace(
            Sources.empty(EntityId("example"), "Example", Units("mm", 4)),
            technology=Technology((DrawingLayer(identity, 0, "BOARD GEOMETRY/NOTES"),), ()),
            definitions=(Definition("REVIEW", "STRING", ("layers",), False, "", None, None),),
            assignments=(Assignment(identity.value, "REVIEW", identity.value),),
            constraints=Constraints(
                (ConstraintDefinition(EntityId("physical"), "Physical", "PHYSICAL"),),
                (ConstraintAssignment(identity.value, EntityId("physical")),),
            ),
        )

    def test_two_generations_keep_textual_targets_and_native_binding(self):
        with temporary_directory() as root:
            first = self.value().write(root / "first", root / "state")
            second = Sources.resolved(first).write(root / "second", root / "state")
            target = "technology.layers[name=BOARD GEOMETRY/NOTES]"
            for package in (first, second):
                for section in ("properties", "constraints"):
                    self.assertEqual(
                        package.section(section).require("assignments")[0].require("target"), target
                    )
                model = Technology.read(package.section("technology"))
                self.assertEqual(assignments(package)[0].target, model.layers[0].id.value)
                self.assertEqual(assignments(package)[0].value, "legacy-layer")
            self.assertEqual(first.semantic_state, second.semantic_state)

    def test_manual_dangling_rename_fails_and_typed_rename_updates_both_targets(self):
        with temporary_directory() as root:
            package = self.value().write(root / "package", root / "state")
            path = next(s.path for s in package.sections if s.name == "technology")
            original = path.read_bytes()
            document = load(path)
            layer = document.require("layers")[0].with_field("name", "BOARD GEOMETRY/REVIEW")
            path.write_text(dumps(document.with_field("layers", (layer,))), encoding="utf8")
            with self.assertRaises(PlainEDAError):
                read(package.root)
            path.write_bytes(original)
            plan, validate = prepare(
                package.root / "footprint.toml",
                "layer",
                "BOARD GEOMETRY/NOTES",
                "BOARD GEOMETRY/REVIEW",
                EMPTY_RESOLVER,
            )
            plan.apply(root / "state", validate)
            changed = read(package.root)
            for section in ("properties", "constraints"):
                self.assertEqual(
                    changed.section(section).require("assignments")[0].require("target"),
                    "technology.layers[name=BOARD GEOMETRY/REVIEW]",
                )
