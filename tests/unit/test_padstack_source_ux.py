"""Native names own padstack references; paths and transport keys cannot rescue them."""

import io
import unittest
from contextlib import redirect_stdout
from dataclasses import replace

from plaineda.cli import main
from plaineda.commands.refactor import prepare
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, load, table
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId
from plaineda.footprint.constraints import Assignment as ConstraintAssignment
from plaineda.footprint.constraints import Constraints
from plaineda.footprint.constraints import Definition as ConstraintDefinition
from plaineda.footprint.contacts import PadstackRef, padstack_identity
from plaineda.footprint.operations import create, replace_padstack
from plaineda.footprint.package import read
from plaineda.footprint.properties import Assignment, Definition
from plaineda.footprint.sources import Sources
from tests.fixtures.padstack_names import sources
from tests.support import temporary_directory


def tree(root):
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


class PadstackSourceUXTests(unittest.TestCase):
    def test_private_transport_identity_cannot_rescue_an_undeclared_source_reference(self):
        with temporary_directory() as root:
            package = sources().write(root / "package", root / "state")
            selected = next(s.path for s in package.sections if s.name == "pins")
            document = load(selected)
            pins = document.require("pins")
            changed = pins[0].with_field("padstack", padstack_identity("PAD_A").value)
            selected.write_text(dumps(document.with_field("pins", (changed,))), encoding="utf8")
            with self.assertRaises(PlainEDAError):
                read(package.root)

    def test_property_and_constraint_targets_follow_name_without_rewriting_literal_values(self):
        with temporary_directory() as root:
            value = sources()
            recipe = value.padstacks[0]
            value = replace(
                value,
                definitions=(
                    Definition("REVIEW", "STRING", ("padstacks",), False, "", None, None),
                ),
                assignments=(Assignment(recipe.id.value, "REVIEW", "PAD_A"),),
                constraints=Constraints(
                    (ConstraintDefinition(EntityId("physical"), "Physical", "PHYSICAL"),),
                    (ConstraintAssignment(recipe.id.value, EntityId("physical")),),
                ),
            )
            package = value.write(root / "package", root / "state")
            for section in ("properties", "constraints"):
                self.assertEqual(
                    package.section(section).require("assignments")[0].require("target"),
                    "padstacks[name=PAD_A]",
                )
            plan, validate = prepare(
                package.root / "footprint.toml", "padstack", "PAD_A", "PAD_NEW", EMPTY_RESOLVER
            )
            plan.apply(root / "state", validate)
            changed = read(package.root)
            for section in ("properties", "constraints"):
                self.assertEqual(
                    changed.section(section).require("assignments")[0].require("target"),
                    "padstacks[name=PAD_NEW]",
                )
            self.assertEqual(
                changed.section("properties").require("assignments")[0].require("value"), "PAD_A"
            )

    def test_canonical_consumers_use_names_and_two_generations_have_identical_bytes(self):
        with temporary_directory() as root:
            first = sources().write(root / "first", root / "state")
            second = Sources.resolved(first).write(root / "second", root / "state")
            self.assertEqual(tree(first.root), tree(second.root))
            for package in (first, second):
                self.assertTrue(
                    all(section.document.get("id") is None for section in package.padstacks)
                )
                self.assertEqual(
                    package.section("pins").require("pins")[0].require("padstack"), "PAD_A"
                )
                self.assertEqual(
                    package.section("pins").require("vias")[0].require("padstack"), "PAD_B"
                )
                self.assertEqual(
                    package.section("parameters")
                    .require("test_preparation")
                    .require("probes")
                    .require("padstack"),
                    "PAD_A",
                )

    def test_escaped_native_names_do_not_churn_filenames_after_legacy_identity_disappears(self):
        with temporary_directory() as root:
            first = sources("pad α with spaces").write(root / "first", root / "state")
            second = Sources.resolved(first).write(root / "second", root / "state")
            self.assertEqual(tree(first.root), tree(second.root))
            self.assertEqual(
                first.section("pins").require("pins")[0].require("padstack"), "pad α with spaces"
            )

    def test_raw_rename_is_dangling_and_typed_rename_updates_pin_and_probe(self):
        with temporary_directory() as root:
            package = sources().write(root / "package", root / "state")
            path = package.padstacks[0].path
            before = path.read_bytes()
            path.write_text(dumps(load(path).with_field("name", "RENAMED")), encoding="utf8")
            with self.assertRaises(PlainEDAError):
                read(package.root)
            path.write_bytes(before)
            plan, validate = prepare(
                package.root / "footprint.toml", "padstack", "PAD_A", "RENAMED", EMPTY_RESOLVER
            )
            plan.apply(root / "state", validate)
            changed = read(package.root)
            self.assertEqual(
                changed.section("pins").require("pins")[0].require("padstack"), "RENAMED"
            )
            self.assertEqual(
                changed.section("parameters")
                .require("test_preparation")
                .require("probes")
                .require("padstack"),
                "RENAMED",
            )
            self.assertEqual(
                changed.section("pins").require("vias")[0].require("padstack"), "PAD_B"
            )

    def test_relocation_changes_only_the_explicit_registry_locator(self):
        with temporary_directory() as root:
            package = sources().write(root / "package", root / "state")
            pins = next(s.path for s in package.sections if s.name == "pins")
            before = pins.read_bytes()
            selected = package.padstacks[0].path
            moved = package.root / "different-location.toml"
            selected.rename(moved)
            domains = table(package.manifest.require("domains"))
            locators = tuple(
                "different-location.toml"
                if value == selected.relative_to(package.root).as_posix()
                else value
                for value in domains.require("padstacks")
            )
            (package.root / "footprint.toml").write_text(
                dumps(
                    package.manifest.with_field(
                        "domains", domains.with_field("padstacks", locators)
                    )
                ),
                encoding="utf8",
            )
            self.assertEqual(read(package.root).semantic_state, package.semantic_state)
            self.assertEqual(pins.read_bytes(), before)

    def test_template_keeps_shared_ref_and_explicit_closure_can_rename_it(self):
        with temporary_directory() as root:
            package = sources().write(root / "package", root / "state")
            shared = root / "shared.toml"
            shared.write_bytes(package.padstacks[0].path.read_bytes())
            domains = table(package.manifest.require("domains"))
            locators = domains.require("padstacks")
            domains = domains.with_field(
                "padstacks", (table(freeze({"ref": shared.as_posix()})), *locators[1:])
            )
            (package.root / "footprint.toml").write_text(
                dumps(package.manifest.with_field("domains", domains)), encoding="utf8"
            )
            clone = create(root / "clone", "Clone", root / "state", template=read(package.root))
            self.assertEqual(
                clone.manifest.require("domains").require("padstacks")[0].require("ref"),
                shared.as_posix(),
            )
            plan, validate = prepare(
                shared,
                "padstack",
                "PAD_A",
                "SHARED_NEW",
                EMPTY_RESOLVER,
                within=(package.root / "footprint.toml", clone.root / "footprint.toml"),
            )
            plan.apply(root / "state", validate)
            for path in (package.root, clone.root):
                self.assertEqual(
                    read(path).section("pins").require("pins")[0].require("padstack"), "SHARED_NEW"
                )

    def test_missing_recipe_preserves_previous_generation_and_names_do_not_occupy_entity_ids(self):
        with temporary_directory() as root:
            value = sources("pin")
            package = value.write(root / "package", root / "state")
            pin = package.section("pins").require("pins")[0]
            self.assertIsNone(pin.get("id"))
            self.assertIsNone(pin.get("index"))
            self.assertEqual(pin.require("padstack"), "pin")
            before = content_digest(package.root)
            with self.assertRaises(PlainEDAError):
                replace(
                    value, pins=(replace(value.pins[0], padstack=PadstackRef("MISSING")),)
                ).write(package.root, root / "state", replace=True)
            self.assertEqual(content_digest(package.root), before)

    def test_replace_and_why_select_native_name(self):
        with temporary_directory() as root:
            package = sources().write(root / "package", root / "state")
            plan = replace_padstack(package, "PAD_B", previous="PAD_A")
            self.assertEqual(plan.changes[0].after, "PAD_B")
            with redirect_stdout(io.StringIO()) as output:
                status = main(
                    [
                        "why",
                        str(package.root / "footprint.toml"),
                        "padstacks[name=PAD_A].usage",
                        "--json",
                    ]
                )
            self.assertEqual(status, 0, output.getvalue())
            self.assertIn("file", output.getvalue())
