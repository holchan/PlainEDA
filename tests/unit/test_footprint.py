"""Exercise complete packages through resolution, review, publication, and relocation."""

import contextlib
import io
import json
import shutil
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.cli import main
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, load, sequence, table
from plaineda.core.resolution import Provider, Reference, Resolver
from plaineda.core.transactions import content_digest
from plaineda.core.workspace import initialize_workspace, load_workspace
from plaineda.footprint.operations import apply_replacement, compare, create, replace_padstack
from plaineda.footprint.package import read
from tests.support import temporary_directory


class FootprintTests(unittest.TestCase):
    def test_whole_footprint_composition_is_refused_without_touching_the_base(self):
        base = create(self.root / "base", "Base", self.state)
        before = content_digest(base.root)
        variant = self.root / "variant.toml"
        variant.write_text('[[compose]]\nsource="base/footprint.toml"\n', encoding="utf-8")
        with self.assertRaises(PlainEDAError) as caught:
            read(variant)
        self.assertEqual(caught.exception.diagnostic.code, "COMPOSITION_SCOPE_UNSUPPORTED")
        self.assertEqual(content_digest(base.root), before)

    def setUp(self):
        temporary = temporary_directory()
        self.root = temporary.__enter__()
        self.addCleanup(temporary.__exit__, None, None, None)
        self.state = self.root / ".plaineda"
        self.package = self.root / "footprint"

    def example(self):
        shutil.copytree(ROOT / "docs/examples/footprint/smd-pair", self.package)
        return read(self.package)

    def write_constraints_source(self, csets: str) -> None:
        constraints = self.package / "footprint.sources" / "constraints.toml"
        constraints.write_text(
            'schema = "plaineda/constraints/1"\n\n' + csets,
            encoding="utf-8",
        )
        manifest_path = self.package / "footprint.toml"
        manifest = load(manifest_path)
        domains = table(manifest.require("domains"))
        manifest_path.write_text(
            dumps(
                manifest.with_field(
                    "domains",
                    domains.with_field(
                        "constraints", constraints.relative_to(self.package).as_posix()
                    ),
                )
            ),
            encoding="utf-8",
        )

    def section_path(self, name, root=None):
        return next(
            section.path for section in read(root or self.package).sections if section.name == name
        )

    def replacement(self, footprint):
        source = self.root / "new-pad.toml"
        original = footprint.padstacks[0].document
        source.write_text(
            dumps(original.with_field("id", "NEW_PAD").with_field("name", "NEW_PAD")),
            encoding="utf-8",
        )
        return replace_padstack(footprint, "NEW_PAD", imported=source, pins=("1",))

    def library_index(self, root, identity, path):
        (root / "plaineda-library.toml").write_text(
            dumps(
                table(
                    freeze(
                        {
                            "schema": "plaineda/library-index/1",
                            "artifacts": [
                                {"id": identity, "path": path.relative_to(root).as_posix()}
                            ],
                        }
                    )
                )
            ),
            encoding="utf-8",
        )

    def test_new_has_only_root_and_design_without_artwork_or_native_seed(self):
        result = create(self.package, "New package", self.state)
        self.assertIsNone(result.manifest.get("kind"))
        files = {
            path.relative_to(self.package).as_posix()
            for path in self.package.rglob("*")
            if path.is_file()
        }
        self.assertEqual(files, {"footprint.toml", "footprint.sources/design.toml"})
        self.assertEqual(result.artworks, ())
        design = load(self.package / "footprint.sources" / "design.toml")
        self.assertEqual(design.get("units"), "mm")
        self.assertIsNone(design.get("unit"))
        self.assertFalse(
            any(path.suffix in {".dra", ".pad", ".psm"} for path in self.package.rglob("*"))
        )

    def test_legacy_root_kind_is_read_and_next_writer_omits_it(self):
        self.example()
        manifest_path = self.package / "footprint.toml"
        legacy_name = "MiXeD Legacy Footprint"
        legacy = load(manifest_path).with_field("name", legacy_name).with_field("kind", "footprint")
        manifest_path.write_text(dumps(legacy), encoding="utf-8")
        loaded = read(self.package)

        from plaineda.footprint.sources import Sources

        Sources.resolved(loaded).write(self.root / "canonical", self.state)
        canonical_path = self.root / "canonical/footprint.toml"
        serialized = canonical_path.read_text(encoding="utf-8")
        canonical = load(canonical_path)
        self.assertTrue(serialized.startswith('schema = "plaineda/footprint/1"\n\n'))
        self.assertEqual(canonical.get("name"), legacy_name)
        self.assertIsNone(canonical.get("kind"))

    def test_legacy_root_kind_rejects_other_values_without_mutating_manifest(self):
        self.example()
        manifest_path = self.package / "footprint.toml"
        contradictory = load(manifest_path).with_field("kind", "board")
        manifest_path.write_text(dumps(contradictory), encoding="utf-8")
        original = manifest_path.read_bytes()

        with self.assertRaises(PlainEDAError):
            read(self.package)

        self.assertEqual(manifest_path.read_bytes(), original)

    def test_legacy_design_unit_is_normalized_and_duplicate_spellings_are_refused(self):
        self.example()
        path = self.section_path("design")
        legacy = load(path).without("units").with_field("unit", "mm")
        path.write_text(dumps(legacy), encoding="utf-8")
        loaded = read(self.package)
        self.assertEqual(loaded.units.name, "mm")
        from plaineda.footprint.sources import Sources

        canonical = dict(Sources.resolved(loaded).documents())["design"]
        self.assertEqual(canonical.get("units"), "mm")
        self.assertIsNone(canonical.get("unit"))
        path.write_text(dumps(legacy.with_field("units", "mm")), encoding="utf-8")
        with self.assertRaises(PlainEDAError) as caught:
            read(self.package)
        self.assertEqual(caught.exception.diagnostic.code, "DUPLICATE_DESIGN_UNITS")

    def test_cset_v1_source_validates_and_plans_without_artificial_identity(self):
        self.example()
        constraints = self.package / "footprint.sources" / "constraints.toml"
        constraints.write_text(
            'schema = "plaineda/constraints/1"\n\n'
            '[[csets]]\nname = "POWER"\nfamily = "physical"\n\n'
            "[csets.rules]\nwidth_min = 0.20\n\n"
            '[[csets.layers]]\nnames = ["TOP"]\nwidth_min = 0.25\n',
            encoding="utf-8",
        )
        manifest_path = self.package / "footprint.toml"
        manifest = load(manifest_path)
        domains = table(manifest.require("domains"))
        manifest_path.write_text(
            dumps(
                manifest.with_field(
                    "domains",
                    domains.with_field(
                        "constraints", constraints.relative_to(self.package).as_posix()
                    ),
                )
            ),
            encoding="utf-8",
        )
        package = read(self.package)
        source_document = package.section("constraints")
        self.assertEqual(source_document.get("schema"), "plaineda/constraints/1")
        from plaineda.footprint.constraints import Constraints
        from plaineda.footprint.sources import Sources
        from plaineda.native.allegro.constraints import plan

        state = Constraints.read(source_document)
        self.assertEqual(state.csets[0].name, "POWER")
        native_plan = plan(state)
        for layer, minimum in (("TOP", "0.25"), ("BOTTOM", "0.2")):
            with self.subTest(layer=layer):
                self.assertIn(
                    f'(unless (axlCNSSetPhysical "POWER" "{layer}" \'width_min '
                    f'{minimum}) (error "CONSTRAINT_VALUE_FAILED"))',
                    native_plan,
                )
        canonical = dict(Sources.resolved(package).documents())["constraints"]
        self.assertEqual(canonical.get("schema"), "plaineda/constraints/1")

        self.write_constraints_source(
            '[[csets]]\nname = "TIMING"\nfamily = "electrical"\nlocked = true\n'
        )
        locked = Constraints.read(read(self.package).section("constraints"))
        with self.assertRaises(PlainEDAError) as caught:
            plan(locked)
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_CAPABILITY_UNAVAILABLE")
        self.assertEqual(caught.exception.diagnostic.location, "csets[0].locked")

    def test_canonical_cset_writer_omits_legacy_sets_in_package_output(self):
        self.example()
        self.write_constraints_source(
            '[[csets]]\nname = "POWER"\nfamily = "physical"\n[csets.rules]\nwidth_min = 0.20\n'
        )

        from plaineda.footprint.constraints import Constraints
        from plaineda.footprint.sources import Sources

        package = read(self.package)
        canonical = Sources.resolved(package).write(self.root / "canonical", self.state)
        document = canonical.section("constraints")
        self.assertEqual(document.get("schema"), "plaineda/constraints/1")
        self.assertIsNotNone(document.get("csets"))
        self.assertIsNone(document.get("sets"))

        serialized = (self.root / "canonical" / "footprint.sources" / "constraints.toml").read_text(
            encoding="utf-8"
        )
        self.assertIn('schema = "plaineda/constraints/1"', serialized)
        self.assertNotRegex(serialized, r"(?m)^\s*sets\s*=")

        (cset,) = Constraints.read(document).csets
        self.assertEqual((cset.family, cset.name), ("physical", "POWER"))
        self.assertEqual((cset.rules[0].name, cset.rules[0].value), ("width_min", D("0.2")))

    def test_cset_names_remain_family_typed_through_package_roundtrip(self):
        self.example()
        self.write_constraints_source(
            '[[csets]]\nname = "POWER"\nfamily = "physical"\n\n'
            '[[csets]]\nname = "POWER"\nfamily = "spacing"\n'
        )

        from plaineda.footprint.constraints import Constraints
        from plaineda.footprint.sources import Sources

        package = read(self.package)
        state = Constraints.read(package.section("constraints"))
        self.assertEqual(
            tuple((cset.family, cset.name) for cset in state.csets),
            (("physical", "POWER"), ("spacing", "POWER")),
        )

        reopened = Sources.resolved(package).write(self.root / "canonical", self.state)
        reopened_state = Constraints.read(reopened.section("constraints"))
        self.assertEqual(
            tuple((cset.family, cset.name) for cset in reopened_state.csets),
            (("physical", "POWER"), ("spacing", "POWER")),
        )

    def test_legacy_cset_names_remain_family_typed_during_package_write(self):
        self.example()
        self.write_constraints_source("")
        (self.package / "footprint.sources" / "constraints.toml").write_text(
            'schema = "plaineda/footprint-constraints/1"\n'
            "assignments = []\nmodes = []\n\n"
            '[[sets]]\nid = "constraint:physical:DEFAULT"\nname = "DEFAULT"\n'
            'family = "Physical"\nvalues = []\n\n'
            '[[sets]]\nid = "constraint:samenet:DEFAULT"\nname = "DEFAULT"\n'
            'family = "SameNet"\nvalues = []\n\n'
            '[[sets]]\nid = "constraint:spacing:DEFAULT"\nname = "DEFAULT"\n'
            'family = "Spacing"\nvalues = []\n',
            encoding="utf-8",
        )

        from plaineda.footprint.constraints import Constraints
        from plaineda.footprint.sources import Sources

        package = read(self.package)
        written = Sources.resolved(package).write(self.root / "canonical", self.state)
        self.assertEqual(
            tuple(
                (item.family, item.name)
                for item in Constraints.read(written.section("constraints")).definitions
            ),
            (("Physical", "DEFAULT"), ("SameNet", "DEFAULT"), ("Spacing", "DEFAULT")),
        )

    def test_package_rejects_casefold_duplicate_cset_names_within_family(self):
        self.example()
        self.write_constraints_source(
            '[[csets]]\nname = "POWER"\nfamily = "physical"\n\n'
            '[[csets]]\nname = "power"\nfamily = "physical"\n'
        )

        with self.assertRaises(PlainEDAError) as caught:
            read(self.package)

        self.assertEqual(caught.exception.diagnostic.code, "CSET_KEY_CONFLICT")

    def test_relocated_package_has_identical_semantics(self):
        first = create(self.package, "Example", self.state)
        relocated = self.root / "other" / "with spaces 日本語"
        shutil.copytree(self.package, relocated)
        second = read(relocated)
        self.assertEqual(first.id, second.id)
        self.assertEqual(first.semantic_digest, second.semantic_digest)
        self.assertEqual(compare(first.semantic_state, second.semantic_state), ())

    def test_padstack_plan_does_not_mutate_and_apply_changes_only_selected_pin(self):
        original = self.example()
        before = content_digest(self.package)
        plan = self.replacement(original)
        self.assertEqual(content_digest(self.package), before)
        self.assertEqual(len(plan.changes), 1)
        self.assertIn("pins[number=1].padstack", plan.changes[0].path)
        updated = apply_replacement(plan, self.state)
        pins = sequence(updated.section("pins").get("pins"))
        self.assertEqual([table(pin).get("padstack") for pin in pins], ["NEW_PAD", "SMD_1_0x1_2"])
        self.assertEqual(load(self.section_path("pins")).get("schema"), "plaineda/composition/1")
        self.assertEqual(original.section("design"), updated.section("design"))

    def test_padstack_replacement_selects_mechanical_pins_by_complete_facts(self):
        source = ROOT / "docs/examples/footprint/contacts-basics"
        shutil.copytree(source, self.package)
        original = read(self.package)
        plan = replace_padstack(original, "SMD_1_0x1_2", previous="SMD_CIRCLE")
        self.assertEqual(len(plan.changes), 2)
        self.assertTrue(any("facts=" in change.path for change in plan.changes))
        updated = apply_replacement(plan, self.state)
        self.assertTrue(
            all(
                table(row).require("padstack") == "SMD_1_0x1_2"
                for row in sequence(updated.section("pins").require("pins"))
                if table(row).get("number") in {"2", None}
            )
        )

    def test_padstack_replacement_quotes_the_actual_number_in_cli_preview_and_apply(self):
        shutil.copytree(ROOT / "docs/examples/footprint/contacts-basics", self.package)
        pins_path = self.package / "footprint.sources" / "pins.toml"
        pins = load(pins_path)
        rows = sequence(pins.require("pins"))
        changed = (
            rows[0],
            table(rows[1]).with_field("padstack", "SMD_CIRCLE"),
            table(rows[2]).with_field("number", '"1"').with_field("padstack", "SMD_CIRCLE"),
        )
        pins_path.write_text(dumps(pins.with_field("pins", changed)), encoding="utf-8")
        workspace_root = self.root / "workspace"
        initialize_workspace(workspace_root)
        workspace = load_workspace(workspace_root)
        arguments = [
            "footprint",
            "replace-padstack",
            str(self.package),
            "--to",
            "SMD_1_0x1_2",
            "--pins",
            '"1"',
            "--workspace",
            str(workspace.root),
            "--json",
        ]
        before = content_digest(self.package)
        with contextlib.redirect_stdout(io.StringIO()) as preview:
            self.assertEqual(main(arguments), 0)
        self.assertEqual(content_digest(self.package), before)
        preview_result = json.loads(preview.getvalue())
        expected_path = r'pins[number="\"1\""].padstack'
        self.assertEqual(preview_result["applied"], False)
        self.assertEqual(preview_result["changes"][0]["path"], expected_path)

        with contextlib.redirect_stdout(io.StringIO()) as applied:
            self.assertEqual(main([*arguments, "--apply"]), 0)
        applied_result = json.loads(applied.getvalue())
        self.assertEqual(applied_result["applied"], True)
        self.assertEqual(applied_result["changes"][0]["path"], expected_path)
        result = read(self.package)
        assignments = {
            table(pin).get("number"): table(pin).require("padstack")
            for pin in sequence(result.section("pins").require("pins"))
        }
        self.assertEqual(assignments["1"], "SMD_CIRCLE")
        self.assertEqual(assignments['"1"'], "SMD_1_0x1_2")
        self.assertEqual(assignments[None], "SMD_CIRCLE")

    def test_padstack_replacement_encodes_brackets_and_preserves_shared_pin_source(self):
        shutil.copytree(ROOT / "docs/examples/footprint/contacts-basics", self.package)
        shared = self.root / "shared" / "pins.toml"
        shared.parent.mkdir()
        pins_path = self.package / "footprint.sources" / "pins.toml"
        pins_path.replace(shared)
        pins = load(shared)
        rows = sequence(pins.require("pins"))
        shared.write_text(
            dumps(
                pins.with_field(
                    "pins",
                    (rows[0], rows[1], table(rows[2]).with_field("number", "A]1")),
                )
            ),
            encoding="utf-8",
        )
        original = shared.read_bytes()
        manifest = load(self.package / "footprint.toml")
        domains = table(manifest.require("domains")).with_field(
            "pins", table(freeze({"ref": "../shared/pins.toml"}))
        )
        (self.package / "footprint.toml").write_text(
            dumps(manifest.with_field("domains", domains)), encoding="utf-8"
        )
        plan = replace_padstack(
            read(self.package),
            "SMD_1_0x1_2",
            previous="SMD_CIRCLE",
            pins=("A]1",),
        )
        self.assertEqual(plan.changes[0].path, 'pins[number="A]1"].padstack')
        updated = apply_replacement(plan, self.state)
        self.assertEqual(shared.read_bytes(), original)
        selected = next(
            table(pin)
            for pin in sequence(updated.section("pins").require("pins"))
            if table(pin).get("number") == "A]1"
        )
        self.assertEqual(selected.require("padstack"), "SMD_1_0x1_2")

        pins = load(shared)
        rows = sequence(pins.require("pins"))
        shared.write_text(
            dumps(
                pins.with_field(
                    "pins",
                    (
                        table(rows[2]).with_field("x", -4),
                        rows[1],
                        rows[0],
                    ),
                )
            ),
            encoding="utf-8",
        )
        reopened = read(self.package)
        selected = next(
            table(pin)
            for pin in sequence(reopened.section("pins").require("pins"))
            if table(pin).get("number") == "A]1"
        )
        self.assertEqual(selected.require("x"), -4)
        self.assertEqual(selected.require("padstack"), "SMD_1_0x1_2")

    def test_padstack_apply_refuses_a_valid_but_misdirected_plan(self):
        shutil.copytree(ROOT / "docs/examples/footprint/contacts-basics", self.package)
        pins_path = self.package / "footprint.sources" / "pins.toml"
        pins = load(pins_path)
        rows = sequence(pins.require("pins"))
        pins_path.write_text(
            dumps(
                pins.with_field(
                    "pins",
                    (
                        rows[0],
                        table(rows[1]).with_field("padstack", "SMD_CIRCLE"),
                        table(rows[2]).with_field("number", '"1"').with_field(
                            "padstack", "SMD_CIRCLE"
                        ),
                    ),
                )
            ),
            encoding="utf-8",
        )
        plan = replace_padstack(
            read(self.package),
            "SMD_1_0x1_2",
            previous="SMD_CIRCLE",
            pins=('"1"',),
        )
        redirected = replace(
            plan,
            changes=(replace(plan.changes[0], path="pins[number=1].padstack"),),
        )
        before = content_digest(self.package)
        with self.assertRaises(PlainEDAError) as caught:
            apply_replacement(redirected, self.state)
        self.assertEqual(caught.exception.diagnostic.code, "REPLACEMENT_PLAN_MISMATCH")
        self.assertEqual(content_digest(self.package), before)

    def test_padstack_apply_refuses_a_read_only_workspace_mount_without_publication(self):
        with temporary_directory() as root:
            workspace_root = root / "workspace"
            initialize_workspace(workspace_root)
            readonly = workspace_root / "library/vendor"
            readonly.mkdir()
            with (workspace_root / "plaineda.toml").open("a", encoding="utf-8") as stream:
                stream.write(
                    '\n[[mounts]]\nname = "vendor"\npath = "library/vendor"\nread_only = true\n'
                )
            workspace = load_workspace(workspace_root)
            package_path = readonly / "smd-pair"
            shutil.copytree(ROOT / "docs/examples/footprint/smd-pair", package_path)
            package = read(package_path)
            plan = self.replacement(package)
            imported = self.root / "new-pad.toml"
            before = content_digest(package_path)

            with (
                contextlib.redirect_stdout(io.StringIO()) as output,
                contextlib.redirect_stderr(io.StringIO()) as error,
            ):
                status = main(
                    [
                        "footprint",
                        "replace-padstack",
                        str(package_path),
                        "--to",
                        "NEW_PAD",
                        "--pins",
                        "1",
                        "--padstack-path",
                        str(imported),
                        "--apply",
                        "--workspace",
                        str(workspace.root),
                        "--json",
                    ]
                )

            self.assertEqual(status, 1)
            self.assertIn("READ_ONLY_LIBRARY", output.getvalue() + error.getvalue())
            self.assertEqual(content_digest(package_path), before)
            self.assertEqual(plan.footprint.root, package_path.resolve())

    def test_padstack_replacement_preserves_future_inherited_pin_coordinates(self):
        self.example()
        (self.package / "footprint.sources/base-pins.toml").write_bytes(
            (self.section_path("pins")).read_bytes()
        )
        (self.section_path("pins")).write_text(
            'schema = "plaineda/footprint-pins/1"\nsource = "base-pins.toml"\n', encoding="utf-8"
        )
        plan = self.replacement(read(self.package))
        apply_replacement(plan, self.state)
        base = load(self.package / "footprint.sources/base-pins.toml")
        pins = sequence(base.get("pins"))
        base = base.with_field("pins", (table(pins[0]).with_field("x", -7), *pins[1:]))
        (self.package / "footprint.sources/base-pins.toml").write_text(
            dumps(base), encoding="utf-8"
        )
        result = table(sequence(read(self.package).section("pins").get("pins"))[0])
        self.assertEqual(result.get("x"), -7)
        self.assertEqual(result.get("padstack"), "NEW_PAD")

    def test_padstack_replacement_edits_owned_file_and_localizes_nearby_shared_ref(self):
        for relation in ("file", "ref"):
            with self.subTest(relation=relation):
                root = self.root / relation
                shutil.copytree(ROOT / "docs/examples/footprint/smd-pair", root)
                package = read(root)
                pins_path = self.section_path("pins", root)
                original = pins_path.read_bytes()
                domains = table(package.manifest.require("domains"))
                domains = domains.with_field(
                    "pins", table(freeze({relation: pins_path.relative_to(root).as_posix()}))
                )
                package.manifest_path.write_text(
                    dumps(package.manifest.with_field("domains", domains)), encoding="utf-8"
                )
                updated = apply_replacement(self.replacement(read(root)), self.state)
                self.assertEqual(
                    table(sequence(updated.section("pins").require("pins"))[0]).require("padstack"),
                    "NEW_PAD",
                )
                section = next(item for item in updated.sections if item.name == "pins")
                if relation == "file":
                    self.assertEqual(section.path, pins_path)
                    self.assertNotEqual(pins_path.read_bytes(), original)
                else:
                    self.assertNotEqual(section.path, pins_path)
                    self.assertEqual(pins_path.read_bytes(), original)

    def test_padstack_apply_retains_an_arbitrarily_named_manifest(self):
        self.example()
        selected = self.package / "device-library.toml"
        (self.package / "footprint.toml").rename(selected)
        updated = apply_replacement(self.replacement(read(selected)), self.state)
        self.assertEqual(updated.manifest_path, selected)
        self.assertFalse((self.package / "footprint.toml").exists())
        self.assertEqual(
            table(sequence(updated.section("pins").get("pins"))[0]).get("padstack"),
            "NEW_PAD",
        )

    def test_template_copies_owned_sections_and_artwork_without_live_derivation(self):
        from plaineda.footprint import artwork_io
        from plaineda.footprint.artwork import Artwork

        base = self.example()
        artwork_io.write(base.root / "artwork/canvas.toml", Artwork("artwork", base.units, ()))
        from plaineda.footprint.package import blank

        index = blank("artwork").without("source")
        domains = table(base.manifest.require("domains")).with_field(
            "artwork", "artwork/artwork.toml"
        )
        (base.root / "footprint.toml").write_text(
            dumps(base.manifest.with_field("domains", domains)), encoding="utf-8"
        )
        (base.root / "artwork/artwork.toml").write_text(
            dumps(
                index.with_field(
                    "documents", (table(freeze({"id": "artwork", "file": "canvas.toml"})),)
                )
            ),
            encoding="utf-8",
        )
        base = read(base.root)
        before = content_digest(base.root)
        variant = create(self.root / "variants/new-device", "New device", self.state, template=base)
        self.assertEqual(content_digest(base.root), before)
        self.assertEqual(compare(base.semantic_state, variant.semantic_state), ())
        self.assertNotEqual(base.id, variant.id)
        self.assertTrue(self.section_path("design", variant.root).is_file())
        self.assertTrue((variant.root / "artwork/canvas.toml").is_file())
        self.assertIsNone(load(variant.root / "artwork/canvas.toml").get("compose"))
        original_x = table(sequence(base.section("pins").require("pins"))[0]).require("x")
        pins = load(self.section_path("pins", base.root))
        rows = sequence(pins.require("pins"))
        (self.section_path("pins", base.root)).write_text(
            dumps(pins.with_field("pins", (table(rows[0]).with_field("x", -7), *rows[1:]))),
            encoding="utf-8",
        )
        changed = read(variant.root)
        self.assertEqual(
            table(sequence(changed.section("pins").require("pins"))[0]).require("x"), original_x
        )

    def test_template_retains_inline_sections_at_their_manifest_owner(self):
        from plaineda.core.values import Units
        from plaineda.footprint import artwork_io
        from plaineda.footprint.artwork import Artwork

        base = create(self.package, "Base", self.state)
        domains = table(base.manifest.require("domains"))
        design = base.section("design").with_field("accuracy", 3)
        (base.root / "footprint.toml").write_text(
            dumps(
                base.manifest.with_field(
                    "domains", domains.with_field("design", table(freeze({"inline": design})))
                )
            ),
            encoding="utf-8",
        )
        artwork_io.write(base.root / "artwork.toml", Artwork("artwork", Units("mm", 3), ()))
        base = read(base.root)
        variant = create(self.root / "variant", "Variant", self.state, template=base)
        self.assertEqual(base.semantic_digest, variant.semantic_digest)
        declaration = table(table(variant.manifest.require("domains")).require("design"))
        self.assertEqual(declaration.require("inline"), design)

    def test_template_without_artwork_does_not_invent_an_extra_canvas(self):
        base = self.example()
        self.assertFalse(base.artworks)
        variant = create(self.root / "variant", "Variant", self.state, template=base)
        self.assertEqual(variant.artworks, ())
        self.assertEqual(variant.units, base.units)

    def test_why_reports_pin_override_and_its_declaring_owner(self):
        self.example()
        plan = self.replacement(read(self.package))
        updated = apply_replacement(plan, self.state)
        path = "pins.pins[number=1].padstack"
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream):
            status = main(["why", str(updated.manifest_path), path, "--json"])
        self.assertEqual(status, 0, stream.getvalue())
        result = json.loads(stream.getvalue())
        self.assertEqual(result["value"], "NEW_PAD")
        self.assertTrue(
            any(
                origin["field"] == path and origin["source"].endswith("pins.toml")
                for origin in result["origins"]
            )
        )
        self.assertTrue(all(origin["field"].startswith("pins") for origin in result["origins"]))

    def test_padstack_replace_on_owned_clone_is_independent_of_future_template_edits(self):
        base = self.example()
        variant = create(self.root / "variant", "Variant", self.state, template=base)
        before = content_digest(base.root)
        updated = apply_replacement(self.replacement(variant), self.state)
        self.assertEqual(content_digest(base.root), before)
        selected = table(sequence(updated.section("pins").require("pins"))[0])
        self.assertEqual(selected.require("padstack"), "NEW_PAD")
        original_x = selected.require("x")
        pins = load(self.section_path("pins", base.root))
        rows = sequence(pins.require("pins"))
        (self.section_path("pins", base.root)).write_text(
            dumps(pins.with_field("pins", (table(rows[0]).with_field("x", -7), *rows[1:]))),
            encoding="utf-8",
        )
        selected = table(sequence(read(variant.root).section("pins").require("pins"))[0])
        self.assertEqual(selected.require("padstack"), "NEW_PAD")
        self.assertEqual(selected.require("x"), original_x)

    def test_changes_to_package_or_import_after_planning_refuse_apply(self):
        original = self.example()
        plan = self.replacement(original)
        (self.root / "new-pad.toml").write_text("changed", encoding="utf-8")
        with self.assertRaises(PlainEDAError):
            apply_replacement(plan, self.state)
        self.assertEqual(read(self.package).semantic_digest, original.semantic_digest)

    def test_artwork_inheritance_resolves_at_the_resource_owner(self):
        source = create(self.root / "library/footprint/base", "Base", self.state)
        self.library_index(self.root / "library", "footprint:base", source.root / "footprint.toml")
        derived = create(self.package, "Derived", self.state)
        (self.package / "inherited-artwork.toml").write_text(
            'schema = "plaineda/footprint-artwork/1"\nsource = "footprint@local:base#artwork"\n',
            encoding="utf-8",
        )
        (self.package / "footprint.toml").write_text(
            dumps(
                derived.manifest.with_field(
                    "domains",
                    table(derived.manifest.require("domains")).with_field(
                        "artwork", "inherited-artwork.toml"
                    ),
                )
            ),
            encoding="utf-8",
        )
        resolver = Resolver((Provider("local", self.root / "library"),))
        result = read(derived.root, resolver)
        self.assertEqual(result.artworks, source.artworks)
        self.assertNotEqual(result.id, source.id)

    def test_ambiguous_provider_never_uses_search_order(self):
        self.example()
        for name in ("one", "two"):
            shutil.copytree(self.package, self.root / name / "footprint/device")
            self.library_index(
                self.root / name,
                "footprint:device",
                self.root / name / "footprint/device/footprint.toml",
            )
        resolver = Resolver(
            (Provider("one", self.root / "one"), Provider("two", self.root / "two"))
        )
        with self.assertRaises(PlainEDAError):
            resolver.artifact(Reference.parse("footprint:device"))
        self.assertEqual(
            resolver.artifact(Reference.parse("footprint@two:device")),
            (self.root / "two/footprint/device/footprint.toml").resolve(),
        )

    def test_cli_json_has_one_machine_document_and_meaningful_exit_codes(self):
        self.example()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = main(["footprint", "validate", str(self.package), "--json"])
        self.assertEqual(status, 0)
        self.assertTrue(json.loads(output.getvalue())["valid"])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = main(["footprint", "validate", str(self.root / "missing"), "--json"])
        self.assertEqual(status, 1)
        self.assertEqual(json.loads(output.getvalue())["error"], "SOURCE_NOT_FOUND")

    def test_pin_reference_validation_does_not_publish_an_invalid_new_package(self):
        original = self.example()
        pins = original.section("pins")
        rows = sequence(pins.get("pins"))
        (self.section_path("pins")).write_text(
            dumps(
                pins.with_field(
                    "pins", (table(rows[0]).with_field("padstack", "padstack:missing"), *rows[1:])
                )
            ),
            encoding="utf-8",
        )
        with self.assertRaises(PlainEDAError):
            read(self.package)


if __name__ == "__main__":
    unittest.main()
