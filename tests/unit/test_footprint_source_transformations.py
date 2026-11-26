"""Source transformations preserve named master ownership and sparse recipes."""

import shutil
import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.commands.refactor import prepare
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, load, table
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.core.values import EntityId, Units
from plaineda.footprint.constraints import Assignment as ConstraintAssignment
from plaineda.footprint.constraints import Constraints
from plaineda.footprint.constraints import Definition as ConstraintDefinition
from plaineda.footprint.package import read
from plaineda.footprint.properties import Assignment, Definition
from plaineda.footprint.sources import Sources
from plaineda.footprint.unit_conversion import convert_sources_units
from tests.fixtures.pad_masters import sources
from tests.support import temporary_directory


def source_files(root):
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*.toml")}


def assigned_sources(role="SHAPE", domain="both", legacy=False):
    value = sources()
    master = next(item for item in value.masters if item.kind == role)
    target = master.id.value if legacy else master.source_key
    constraint = ConstraintDefinition(EntityId("physical"), "Physical", "MASTER")
    return replace(
        value,
        definitions=(Definition("NOTE", "STRING", ("symbols",), False, "", None, None),),
        assignments=(Assignment(target, "NOTE", "owned"),) if domain != "constraints" else (),
        constraints=Constraints(
            (constraint,),
            (ConstraintAssignment(target, constraint.id),) if domain != "properties" else (),
        ),
    )


class FootprintSourceTransformationTests(unittest.TestCase):
    def test_small_unassigned_master_rename_keeps_geometry_bytes(self):
        with temporary_directory() as root:
            base = sources()
            value = replace(
                base,
                masters=base.masters[:1],
                padstacks=(replace(base.padstacks[0], pads=base.padstacks[0].pads[:1]),),
            )
            package = value.write(root / "source", root / "state")
            artwork_section = next(item for item in package.sections if item.name == "artwork")
            geometry = next(iter(dict(artwork_section.resources).values()))
            before = geometry.read_bytes()
            source = package.root / "footprint.toml"
            plan, validate = prepare(source, "pad-master", "PDM_SHAPE", "OUTLINE", EMPTY_RESOLVER)
            plan.apply(root / "state", validate)
            self.assertEqual(read(source).masters[0].name, "OUTLINE")
            self.assertEqual(geometry.read_bytes(), before)

    def test_master_rename_updates_natural_owner_selectors_and_recipe_references(self):
        for role in ("SHAPE", "FLASH"):
            for domain in ("properties", "constraints", "both"):
                for legacy in (False, True):
                    with (
                        self.subTest(role=role, domain=domain, legacy=legacy),
                        temporary_directory() as root,
                    ):
                        value = assigned_sources(role, domain, legacy)
                        master = next(item for item in value.masters if item.kind == role)
                        package = value.write(root / "original", root / "state")
                        before = Sources.resolved(package)
                        source = package.root / "footprint.toml"
                        plan, validate = prepare(
                            source, "pad-master", master.name, "RENAMED", EMPTY_RESOLVER
                        )
                        plan.apply(root / "state", validate)
                        changed = Sources.resolved(read(source))
                        expected_target = "padmasters[name=RENAMED,role=" + role + "]"
                        self.assertEqual(
                            changed.assignments,
                            tuple(
                                replace(item, target=expected_target) for item in before.assignments
                            ),
                        )
                        self.assertEqual(
                            changed.constraints.assignments,
                            tuple(
                                replace(item, target=expected_target)
                                for item in before.constraints.assignments
                            ),
                        )
                        renamed = next(item for item in changed.masters if item.kind == role)
                        self.assertEqual(renamed.name, "RENAMED")
                        old_master = next(item for item in before.masters if item.kind == role)
                        self.assertEqual(
                            renamed.artwork, replace(old_master.artwork, id=renamed.artwork.id)
                        )
                        other = next(item for item in before.masters if item.kind != role)
                        self.assertIn(other, changed.masters)
                        for old, new in zip(
                            before.padstacks[0].pads, changed.padstacks[0].pads, strict=True
                        ):
                            expected = old.document()
                            if old.shape == role:
                                expected = expected.with_field("master", "RENAMED")
                            self.assertEqual(new.document(), expected)

    def test_master_assignments_do_not_block_unrelated_key_renames(self):
        with temporary_directory() as root:
            package = assigned_sources().write(root / "source", root / "state")
            source = package.root / "footprint.toml"
            before = Sources.resolved(package)
            plan, validate = prepare(
                source, "footprint", before.id.value, "renamed", EMPTY_RESOLVER
            )
            plan.apply(root / "state", validate)
            self.assertEqual(
                Sources.resolved(read(source)), replace(before, id=EntityId("renamed"))
            )

    def test_renamed_master_has_relocated_source_only_writer_fixed_points(self):
        with temporary_directory() as root:
            package = assigned_sources("FLASH").write(root / "source", root / "state")
            plan, validate = prepare(
                package.root / "footprint.toml",
                "pad-master",
                "PDM_FLASH",
                "THERMAL",
                EMPTY_RESOLVER,
            )
            plan.apply(root / "state", validate)
            relocated = root / "relocated"
            shutil.copytree(package.root, relocated)
            package.root.rename(root / "unavailable-original")
            loaded = read(relocated)
            self.assertEqual(len(loaded.masters), 2)
            first = Sources.resolved(loaded).write(root / "first", root / "state")
            relocated.rename(root / "unavailable-relocated")
            second = Sources.resolved(read(first.root)).write(root / "second", root / "state")
            self.assertEqual(source_files(first.root), source_files(second.root))
            self.assertEqual(first.semantic_state, second.semantic_state)
            recipe = load(first.padstacks[0].path)
            self.assertIsNone(recipe.get("id"))
            self.assertIsNone(recipe.get("fixed"))
            declarations = first.section("artwork").require("documents")
            self.assertTrue(
                all(set(dict(row.entries)) == {"file", "name", "role"} for row in declarations)
            )
            self.assertEqual(
                first.section("properties").require("assignments")[0].require("target"),
                "padmasters[name=THERMAL,role=FLASH]",
            )

    def test_master_collision_and_dangling_text_edit_refuse_without_writes(self):
        with temporary_directory() as root:
            package = assigned_sources().write(root / "source", root / "state")
            before = source_files(package.root)
            source = package.root / "footprint.toml"
            with self.assertRaises(PlainEDAError) as failure:
                prepare(source, "pad-master", "PDM_SHAPE", "PDM_FLASH", EMPTY_RESOLVER)
            self.assertEqual(failure.exception.diagnostic.code, "REFACTOR_KEY_COLLISION")
            self.assertEqual(before, source_files(package.root))
            recipe_path = package.padstacks[0].path
            recipe = load(recipe_path)
            pads = tuple(
                row.with_field("master", "MISSING") if row.get("shape") == "SHAPE" else row
                for row in recipe.require("pads")
            )
            recipe_path.write_text(dumps(recipe.with_field("pads", pads)), encoding="utf8")
            with self.assertRaises(PlainEDAError) as failure:
                read(source)
            self.assertEqual(failure.exception.diagnostic.code, "PAD_MASTER_NOT_FOUND")

    def test_inline_master_assignments_and_explicit_shared_recipe_selection(self):
        with temporary_directory() as root:
            package = assigned_sources().write(root / "source", root / "state")
            source = package.root / "footprint.toml"
            recipe = package.padstacks[0].path
            domains = package.manifest.require("domains")
            domains = domains.with_field(
                "properties", table(freeze({"inline": package.section("properties")}))
            ).with_field(
                "padstacks",
                (table(freeze({"ref": recipe.relative_to(package.root).as_posix()})),),
            )
            source.write_text(
                dumps(package.manifest.with_field("domains", domains)), encoding="utf8"
            )
            before = source_files(package.root)
            with self.assertRaises(PlainEDAError) as failure:
                prepare(source, "pad-master", "PDM_SHAPE", "OUTLINE", EMPTY_RESOLVER)
            self.assertEqual(failure.exception.diagnostic.code, "REFACTOR_SHARED_SOURCE")
            self.assertEqual(before, source_files(package.root))
            plan, validate = prepare(
                source, "pad-master", "PDM_SHAPE", "OUTLINE", EMPTY_RESOLVER, within=(recipe,)
            )
            plan.apply(root / "state", validate)
            changed = read(source)
            self.assertEqual(changed.masters[0].name, "OUTLINE")
            self.assertEqual(
                changed.manifest.require("domains").require("padstacks"),
                domains.require("padstacks"),
            )

    def test_composed_sources_convert_exactly_but_refactor_stays_explicitly_refused(self):
        with temporary_directory() as root:
            package = assigned_sources().write(root / "source", root / "state")
            source = package.root / "footprint.toml"
            domains = package.manifest.require("domains")
            design = domains.require("design")
            composed = table(freeze({"compose": [{"source": design}]}))
            source.write_text(
                dumps(
                    package.manifest.with_field("domains", domains.with_field("design", composed))
                ),
                encoding="utf8",
            )
            loaded = read(source)
            before = source_files(package.root)
            with self.assertRaises(PlainEDAError) as failure:
                prepare(source, "pad-master", "PDM_SHAPE", "OUTLINE", EMPTY_RESOLVER)
            self.assertEqual(failure.exception.diagnostic.code, "REFACTOR_COMPOSITION_UNSUPPORTED")
            self.assertEqual(before, source_files(package.root))
            value = Sources.resolved(loaded)
            converted = convert_sources_units(value, Units("um", 1))
            restored = convert_sources_units(converted.sources, value.units)
            self.assertEqual(restored.sources, value)
            self.assertTrue(all(not item.quantized for item in converted.report))
            first = converted.sources.write(root / "first", root / "state")
            second = Sources.resolved(read(first.root)).write(root / "second", root / "state")
            self.assertEqual(source_files(first.root), source_files(second.root))
            self.assertEqual(
                next(item for item in Sources.resolved(second).masters if item.kind == "SHAPE")
                .artwork.entities[0]
                .geometry.radius,
                D(2000),
            )


if __name__ == "__main__":
    unittest.main()
