"""Semantic rename changes only declared references and publishes complete valid closures."""

import io
import json
import shutil
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from plaineda.cli import main
from plaineda.commands.refactor import prepare
from plaineda.commands.refactor import run as run_refactor
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, freeze, load, sequence, table
from plaineda.core.geometry import Circle, Point
from plaineda.core.library import Entry
from plaineda.core.library import Index as LibraryIndex
from plaineda.core.resolution import EMPTY_RESOLVER, Provider, Resolver
from plaineda.core.source_text import patch_strings
from plaineda.core.values import EntityId, Units
from plaineda.core.workspace import Mount, initialize_workspace
from plaineda.footprint.artwork import Artwork, Entity, Kind
from plaineda.footprint.constraints import (
    Assignment as ConstraintAssignment,
)
from plaineda.footprint.constraints import (
    Constraints as FootprintConstraints,
)
from plaineda.footprint.constraints import (
    Definition as ConstraintDefinition,
)
from plaineda.footprint.contacts import Pin as FootprintPin
from plaineda.footprint.contacts import PinText
from plaineda.footprint.electrical import Electrical, Net, Relation
from plaineda.footprint.package import read
from plaineda.footprint.parameters import Settings, TextBlock
from plaineda.footprint.properties import Assignment, Definition
from plaineda.footprint.sources import Sources
from plaineda.footprint.sources import Sources as FootprintSources
from plaineda.footprint.technology import DrawingLayer, Technology
from plaineda.footprint.text import Text
from plaineda.schematic.engine import load as load_schematic
from plaineda.schematic.engine import write_sources
from plaineda.schematic.model import (
    Instance,
    OccurrenceOverride,
    Page,
    Scene,
    Schematic,
)
from plaineda.symbol.engine import load as load_symbol
from plaineda.symbol.engine import write_source
from plaineda.symbol.model import PhysicalMapping, Pin, Symbol, Unit, View
from tests.support import temporary_directory

EXAMPLES = Path(__file__).resolve().parents[2] / "docs/examples"
ZERO = Point(Decimal(0), Decimal(0))


def write(path, document):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dumps(table(freeze(document))), encoding="utf-8")


def authored_tree(root):
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and ".plaineda" not in path.relative_to(root).parts
    }


def simple_symbol():
    return Symbol(
        "part",
        "Part",
        (Unit("A", (View("normal", (Pin("input", "IN", 1, ZERO, ZERO),)),)),),
        mappings=(PhysicalMapping("A", ((1, "1"),)),),
    )


def apply(source, kind, old, new, root, **options):
    plan, validate = prepare(
        source, kind, old, new, options.pop("resolver", EMPTY_RESOLVER), **options
    )
    plan.apply(root / "state", validate)
    return plan


class RefactorTests(unittest.TestCase):
    def test_multi_file_apply_checks_all_mounts_before_starting_the_group(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            readonly = workspace.root / "library/vendor"
            readonly.mkdir()
            workspace = replace(
                workspace,
                mounts=(*workspace.mounts, Mount("vendor", "library/vendor", True)),
            )
            writable = root / "writable.toml"
            readonly_source = readonly / "source.toml"
            writable.write_text("writable-before", encoding="utf-8")
            readonly_source.write_text("readonly-before", encoding="utf-8")
            before = (writable.read_bytes(), readonly_source.read_bytes())
            apply_calls = []
            plan = SimpleNamespace(
                documents=((writable, object()), (readonly_source, object())),
                apply=lambda *args: apply_calls.append(args),
            )
            args = SimpleNamespace(
                refactor_command="rename",
                file=writable,
                kind="unit",
                old="A",
                new="B",
                within=[],
                scope="",
                apply=True,
                json=False,
            )

            with (
                patch("plaineda.commands.refactor.prepare", return_value=(plan, lambda _: None)),
                self.assertRaises(PlainEDAError) as failure,
            ):
                run_refactor(args, workspace, EMPTY_RESOLVER)

            self.assertEqual(failure.exception.diagnostic.code, "READ_ONLY_LIBRARY")
            self.assertEqual((writable.read_bytes(), readonly_source.read_bytes()), before)
            self.assertEqual(apply_calls, [])

    def test_inline_unit_updates_mapping_but_preserves_native_numbers_and_properties(self):
        with temporary_directory() as root:
            source = root / "symbol.toml"
            value = replace(simple_symbol(), properties=table(freeze({"Unit": "A"})))
            write_source(value, source, root / "assets")
            before = source.read_bytes()
            plan, validate = prepare(source, "unit", "A", "B", EMPTY_RESOLVER)
            self.assertEqual(source.read_bytes(), before)
            self.assertEqual(len(plan.changes), 2)
            plan.apply(root / "state", validate)
            changed = load_symbol(source).value
            self.assertEqual(changed.units[0].id, "B")
            self.assertEqual(changed.mappings[0].unit, "B")
            self.assertEqual(changed.mappings[0].numbers, ((1, "1"),))
            self.assertEqual(changed.properties, value.properties)

    def test_split_unit_expected_identity_and_alias_chain_change_together(self):
        with temporary_directory() as root:
            unit_path, alias, source = (
                root / "units/A.toml",
                root / "alias.toml",
                root / "symbol.toml",
            )
            from plaineda.symbol.source import source_data, unit_source_data

            write(unit_path, unit_source_data(simple_symbol().units[0]))
            write(alias, {"file": "units/A.toml", "id": "A"})
            write(
                source,
                source_data(simple_symbol()).with_field(
                    "units", (table(freeze({"file": "alias.toml", "id": "A"})),)
                ),
            )
            apply(source, "unit", "A", "B", root)
            self.assertEqual(load(alias).require("id"), "B")
            self.assertEqual(load(unit_path).require("id"), "B")
            self.assertEqual(load(source).require("units")[0].require("file"), "alias.toml")
            self.assertTrue(unit_path.is_file())

    def test_shared_source_requires_explicit_selection_even_in_same_directory(self):
        with temporary_directory() as root:
            from plaineda.symbol.source import source_data, unit_source_data

            source, shared = root / "symbol.toml", root / "unit.toml"
            write(shared, unit_source_data(simple_symbol().units[0]))
            write(
                source,
                source_data(simple_symbol()).with_field(
                    "units", (table(freeze({"ref": "unit.toml", "id": "A"})),)
                ),
            )
            before = authored_tree(root)
            with self.assertRaises(PlainEDAError) as error:
                prepare(source, "unit", "A", "B", EMPTY_RESOLVER)
            self.assertEqual(error.exception.diagnostic.code, "REFACTOR_SHARED_SOURCE")
            self.assertEqual(authored_tree(root), before)
            apply(source, "unit", "A", "B", root, within=(shared,))
            self.assertEqual(load_symbol(source).value.units[0].id, "B")

    def _consumer(self, root):
        source = root / "symbol.toml"
        write_source(simple_symbol(), source, root / "assets")
        design = root / "design.toml"
        write(
            design,
            {
                "schema": "plaineda/schematic/1",
                "id": "design",
                "name": "Design",
                "symbols": [{"ref": "symbol.toml", "id": "part"}],
                "pages": [
                    {
                        "schema": "plaineda/schematic-page/1",
                        "id": "main",
                        "name": "Main",
                        "instances": [
                            {
                                "reference": "U1",
                                "definition": "part",
                                "unit": "A",
                                "at": [0, 0],
                                "pins": [{"pin": "input", "name": "input"}],
                            }
                        ],
                    }
                ],
                "occurrence_overrides": [
                    {
                        "path": ["main", "U1"],
                        "properties": {},
                        "pins": [{"pin": "input", "number": "2"}],
                    }
                ],
            },
        )
        return source, design

    def test_selected_schematic_consumers_follow_unit_changes(self):
        with temporary_directory() as root:
            source, design = self._consumer(root)
            apply(source, "unit", "A", "B", root, within=(design,))
            value = load_schematic(design).value
            self.assertEqual(value.pages[0].instances[0].unit, "B")

    def test_pin_key_updates_instance_and_occurrence_overrides_not_pin_name_or_position(self):
        with temporary_directory() as root:
            source, design = self._consumer(root)
            apply(source, "pin", "input", "signal", root, within=(design,))
            pin = load_symbol(source).value.units[0].views[0].pins[0]
            value = load_schematic(design).value
            self.assertEqual((pin.id, pin.name, pin.position), ("signal", "IN", 1))
            self.assertEqual(load_symbol(source).value.mappings[0].numbers, ((1, "1"),))
            self.assertEqual(value.pages[0].instances[0].pins[0].pin, "signal")
            self.assertEqual(value.pages[0].instances[0].pins[0].name, "input")
            self.assertEqual(value.occurrence_overrides[0].pins[0].pin, "signal")

    def test_symbol_definition_updates_assertions_and_typed_consumers(self):
        with temporary_directory() as root:
            source, design = self._consumer(root)
            apply(source, "symbol", "part", "other", root, within=(design,))
            value = load_schematic(design).value
            self.assertEqual(value.pages[0].instances[0].definition, "other")
            self.assertEqual(value.definitions[0].name, "Part")

    def test_unselected_sibling_is_not_discovered_or_changed(self):
        with temporary_directory() as root:
            source, design = self._consumer(root)
            before = design.read_bytes()
            apply(source, "unit", "A", "B", root)
            self.assertEqual(design.read_bytes(), before)

    def test_ambiguous_pins_require_scope_and_other_view_remains_unchanged(self):
        with temporary_directory() as root:
            source = root / "symbol.toml"
            original = simple_symbol()
            view = original.units[0].views[0]
            value = replace(original, units=(Unit("A", (view, replace(view, name="convert"))),))
            write_source(value, source, root / "assets")
            with self.assertRaises(PlainEDAError) as error:
                prepare(source, "pin", "input", "signal", EMPTY_RESOLVER)
            self.assertEqual(error.exception.diagnostic.code, "REFACTOR_KEY_AMBIGUOUS")
            apply(source, "pin", "input", "signal", root, scope="symbol/part/A/normal")
            views = load_symbol(source).value.units[0].views
            self.assertEqual([view.pins[0].id for view in views], ["signal", "input"])

    def test_page_updates_membership_and_occurrence_page_segments_not_names_or_scenes(self):
        with temporary_directory() as root:
            value = Schematic(
                "design",
                "Design",
                (Page("main", "main", (Instance("U1", "part", "A", ZERO),)),),
                (simple_symbol(),),
                occurrence_overrides=(OccurrenceOverride(("main", "U1"), Table()),),
            )
            source = write_sources(value, root / "design")
            apply(source, "page", "main", "overview", root)
            value = load_schematic(source).value
            self.assertEqual((value.pages[0].id, value.pages[0].name), ("overview", "main"))
            self.assertEqual(value.memberships[0], Scene("main", ("overview",)))
            self.assertEqual(value.occurrence_overrides[0].path, ("overview", "U1"))

    def test_instance_package_reference_updates_device_occurrences(self):
        with temporary_directory() as root:
            symbol = replace(
                simple_symbol(),
                mappings=(
                    PhysicalMapping("A", ((1, "1"),), designator="A"),
                    PhysicalMapping("A", ((1, "1"),), designator="B"),
                ),
            )
            value = Schematic(
                "design",
                "Design",
                (
                    Page(
                        "main",
                        "Main",
                        (
                            Instance("U1", "part", "A", ZERO, device="A"),
                            Instance("U1", "part", "A", ZERO, device="B"),
                        ),
                    ),
                ),
                (symbol,),
                occurrence_overrides=(
                    OccurrenceOverride(("main", "U1.A"), Table()),
                    OccurrenceOverride(("main", "U1.B"), Table()),
                ),
            )
            source = write_sources(value, root / "design")
            apply(source, "instance", "U1", "U2", root)
            value = load_schematic(source).value
            self.assertEqual(
                [instance.key for instance in value.pages[0].instances], ["U2.A", "U2.B"]
            )
            self.assertEqual([row.path[-1] for row in value.occurrence_overrides], ["U2.A", "U2.B"])

    def test_scene_rename_makes_implicit_root_explicit(self):
        with temporary_directory() as root:
            source = write_sources(
                Schematic("design", "Design", (Page("p", "Page"),)), root / "design"
            )
            self.assertIsNone(load(source).get("root"))
            apply(source, "scene", "main", "root", root)
            self.assertEqual(load_schematic(source).value.root, "root")
            self.assertEqual(load(source).require("root"), "root")

    def test_footprint_padstack_updates_pins_without_changing_pin_numbers(self):
        with temporary_directory() as root:
            shutil.copytree(EXAMPLES / "footprint/contacts-basics", root / "package")
            source = root / "package/footprint.toml"
            before = read(source)
            apply(source, "padstack", "SMD_CIRCLE", "SMD_ROUND", root)
            after = read(source)
            old_pins, new_pins = (
                FootprintPin.read_all(before.section("pins")),
                FootprintPin.read_all(after.section("pins")),
            )
            self.assertEqual([pin.number for pin in new_pins], [pin.number for pin in old_pins])
            self.assertTrue(any(pin.padstack.value == "SMD_ROUND" for pin in new_pins))

    def test_footprint_pin_number_updates_typed_references_without_source_ids(self):
        from tests.fixtures.pad_masters import sources as pad_master_sources

        with temporary_directory() as root:
            base = pad_master_sources(Units("mm", 4))
            recipe = base.padstacks[0]
            numbered = FootprintPin(
                EntityId("pin:number:A1"),
                None,
                "NUMBERED",
                "A1",
                "SENSE",
                recipe.id,
                ZERO,
                Decimal(0),
                False,
                PinText(1, ZERO, Decimal(0), False, "CENTER"),
            )
            mechanical = FootprintPin(
                EntityId("pin:runtime:mechanical"),
                None,
                "MECHANICAL",
                "",
                "",
                recipe.id,
                Point(Decimal(5), Decimal(0)),
                Decimal(0),
                False,
                PinText(1, ZERO, Decimal(0), False, "CENTER"),
            )
            net = Net(EntityId("net:sense"), "SENSE")
            relation = Relation(EntityId("relation:sense"), "NET_MEMBERS", (numbered.id,), net.id)
            constraint = ConstraintDefinition(EntityId("constraint:sense"), "Physical", "SENSE")
            authored = replace(
                base,
                pins=(numbered, mechanical),
                definitions=(Definition("PIN_NOTE", "STRING", ("pins",), False, "", None, None),),
                assignments=(Assignment(numbered.id.value, "PIN_NOTE", "input"),),
                constraints=FootprintConstraints(
                    (constraint,), (ConstraintAssignment(numbered.id.value, constraint.id),)
                ),
                electrical=Electrical((net,), (relation,)),
            )
            package = authored.write(root / "original", root / "original-state")

            source_rows = sequence(package.section("pins").require("pins"))
            self.assertTrue(
                all(
                    not {"id", "index"}.intersection(dict(table(row).entries))
                    for row in source_rows
                )
            )
            apply(package.root / "footprint.toml", "pin-number", "A1", "B7", root)
            renamed = FootprintSources.resolved(read(package.root))
            signal = next(pin for pin in renamed.pins if pin.number == "B7")
            mount = next(pin for pin in renamed.pins if pin.kind == "MECHANICAL")
            self.assertEqual(
                (signal.id, signal.number, signal.name),
                (EntityId("pin:number:B7"), "B7", "SENSE"),
            )
            self.assertEqual((mount.number, mount.name, mount.index), ("", "", None))
            self.assertEqual(renamed.electrical.relations[0].members, (EntityId("pin:number:B7"),))
            self.assertEqual(renamed.assignments[0].target, "pin:number:B7")
            self.assertEqual(renamed.constraints.assignments[0].target, "pin:number:B7")

    def test_artwork_writes_owned_properties_without_entity_keys(self):
        from tests.fixtures.pad_masters import sources as pad_master_sources

        with temporary_directory() as root:
            value = pad_master_sources(Units("mm", 4))
            artwork = Artwork(
                "art",
                value.units,
                (
                    Entity(
                        EntityId("body"),
                        Kind.SHAPE,
                        "PACKAGE GEOMETRY/ASSEMBLY_TOP",
                        Circle(ZERO, Decimal(2)),
                        filled=True,
                    ),
                    Entity(
                        EntityId("hole"),
                        Kind.VOID,
                        "PACKAGE GEOMETRY/ASSEMBLY_TOP",
                        Circle(ZERO, Decimal(1)),
                        parent="body",
                    ),
                ),
            )
            value = replace(
                value,
                artworks=(artwork,),
                definitions=(Definition("BODY", "STRING", ("shapes",), False, "", None, None),),
                assignments=(Assignment("body", "BODY", "body"),),
            )
            with self.assertRaises(PlainEDAError) as failure:
                replace(
                    value,
                    constraints=FootprintConstraints(
                        (ConstraintDefinition(EntityId("constraint:body"), "Physical", "BODY"),),
                        (ConstraintAssignment("body", EntityId("constraint:body")),),
                    ),
                )
            self.assertEqual(
                failure.exception.diagnostic.code, "ARTWORK_CONSTRAINT_TARGET_UNSUPPORTED"
            )
            package = value.write(root / "package", root / "state")
            artwork_path = package.artworks[0][0]
            document = load(artwork_path)
            owner = table(document.require("entities")[0])
            self.assertIsNone(owner.get("id"))
            self.assertEqual(len(owner.require("voids")), 1)
            self.assertIsNone(table(owner.require("voids")[0]).get("parent"))
            self.assertEqual(owner.require("properties").require("BODY"), "body")
            with self.assertRaises(PlainEDAError) as failure:
                prepare(
                    package.root / "footprint.toml",
                    "entity",
                    "body",
                    "outline",
                    EMPTY_RESOLVER,
                )
            self.assertEqual(failure.exception.diagnostic.code, "REFACTOR_KEY_NOT_FOUND")

    def test_electrical_relation_key_updates_targets_not_net_or_pin_membership(self):
        from tests.fixtures.pad_masters import sources as pad_master_sources

        with temporary_directory() as root:
            base = pad_master_sources(Units("mm", 4))
            recipe = base.padstacks[0]
            pin = FootprintPin(
                EntityId("pin:sense"),
                0,
                "NUMBERED",
                "A1",
                "",
                recipe.id,
                ZERO,
                Decimal(0),
                False,
                PinText(1, ZERO, Decimal(0), False, "CENTER"),
            )
            net = Net(EntityId("net:sense"), "SENSE")
            relation = Relation(EntityId("relation:sense"), "NET_MEMBERS", (pin.id,), net.id)
            cset = ConstraintDefinition(EntityId("constraint:sense"), "Physical", "SENSE")
            authored = replace(
                base,
                pins=(pin,),
                electrical=Electrical((net,), (relation,)),
                definitions=(
                    Definition("RELATION_NOTE", "STRING", ("relations",), False, "", None, None),
                ),
                assignments=(Assignment(relation.id.value, "RELATION_NOTE", "explicit"),),
                constraints=FootprintConstraints(
                    (cset,), (ConstraintAssignment(relation.id.value, cset.id),)
                ),
            )
            package = authored.write(root / "package", root / "state")
            apply(
                package.root / "footprint.toml",
                "relation",
                relation.id.value,
                "relation:signal",
                root,
            )
            changed = FootprintSources.resolved(read(package.root))
            self.assertEqual(changed.electrical.nets, (net,))
            self.assertEqual(
                changed.electrical.relations,
                (
                    replace(
                        relation,
                        id=EntityId("relation:signal"),
                        members=(EntityId("pin:number:A1"),),
                    ),
                ),
            )
            self.assertEqual(changed.electrical.relations[0].members, (EntityId("pin:number:A1"),))
            self.assertEqual(changed.assignments[0].target, "relation:signal")
            self.assertEqual(changed.constraints.assignments[0].target, "relation:signal")

    def test_library_alias_updates_qualified_refs_and_preserves_root_identity(self):
        with temporary_directory() as root:
            provider, consumer = root / "provider", root / "consumer.toml"
            provider.mkdir()
            write_source(simple_symbol(), provider / "symbol.toml", provider / "assets")
            library = provider / "plaineda-library.toml"
            write(library, LibraryIndex((Entry("symbol:old", "symbol.toml"),)).document())
            write(
                consumer,
                {
                    "schema": "plaineda/collection/1",
                    "domain": "symbol",
                    "symbols": [{"ref": "symbol@parts:old", "id": "part"}],
                },
            )
            resolver = Resolver((Provider("parts", provider),))
            apply(
                library,
                "library-artifact",
                "symbol:old",
                "symbol:new",
                root,
                within=(consumer,),
                resolver=resolver,
            )
            self.assertEqual(
                load(consumer).require("symbols")[0].require("ref"), "symbol@parts:new"
            )
            self.assertEqual(load_symbol(provider / "symbol.toml").value.id, "part")

    def test_layer_name_updates_geometry_and_style_without_synthetic_source_identity(self):
        with temporary_directory() as root:
            old, new = "PACKAGE GEOMETRY/ASSEMBLY_TOP", "PACKAGE GEOMETRY/OUTLINE_TOP"
            value = Sources.empty(EntityId("package"), "Package", Units("mm", 4))
            settings = Settings.read(
                table(
                    freeze(
                        {
                            "schema": "plaineda/footprint-parameters/1",
                            "text_blocks": [],
                            "display": {"active_layer": old, "layers": {old: {"visible": True}}},
                        }
                    )
                )
            )
            value = replace(
                value,
                technology=Technology((DrawingLayer(EntityId("layer"), 0, old),), ()),
                settings=settings,
                artworks=(
                    Artwork(
                        "art",
                        value.units,
                        (Entity(EntityId("body"), Kind.CIRCLE, old, Circle(ZERO, Decimal(2))),),
                    ),
                ),
            )
            package = value.write(root / "package", root / "state")
            artwork_path = next((package.root / "footprint.sources/artwork/layers").rglob("*.toml"))
            artwork_before = b"# Authored assembly outline\r\n" + artwork_path.read_bytes()
            artwork_path.write_bytes(artwork_before)
            parameters_path = package.root / "footprint.sources/parameters.toml"
            parameters_path.write_bytes(b"# Display settings\n" + parameters_path.read_bytes())
            apply(package.root / "footprint.toml", "layer", old, new, root)
            changed = read(package.root)
            layer = Technology.read(changed.section("technology")).layers[0]
            self.assertEqual(layer.name, new)
            canonical = Technology.read(changed.section("technology")).document()
            self.assertEqual(set(dict(canonical.require("layers")[0].entries)), {"name", "kind"})
            display = Settings.read(changed.section("parameters")).display
            self.assertEqual(display.active_layer, new)
            self.assertEqual(display.layers[0][0], new)
            self.assertEqual(
                parameters_path.read_bytes(), dumps(load(parameters_path)).encode("utf-8")
            )
            self.assertEqual(changed.artworks[0][1].entities[0].layer, new)
            self.assertEqual(
                artwork_path.read_bytes(),
                artwork_before.replace(f'"{old}"'.encode(), f'"{new}"'.encode()),
            )

    def test_text_block_source_uses_native_number_without_an_identity_key(self):
        with temporary_directory() as root:
            value = Sources.empty(EntityId("package"), "Package", Units("mm", 4))
            block = TextBlock(
                EntityId("block"),
                0,
                Decimal(1),
                Decimal(1),
                Decimal("0.1"),
                Decimal("0.1"),
                Decimal(1),
                "block",
            )
            value = replace(
                value,
                text_blocks=(block,),
                texts=(
                    Text(
                        EntityId("text"),
                        0,
                        "block",
                        ZERO,
                        Decimal(0),
                        False,
                        "PACKAGE GEOMETRY/ASSEMBLY_TOP",
                        block.id,
                    ),
                ),
            )
            package = value.write(root / "package", root / "state")
            changed = read(package.root)
            authored_block = changed.section("parameters").require("text_blocks")[0]
            authored_text = changed.section("text").require("texts")[0]
            self.assertEqual(authored_block.get("number"), 1)
            self.assertIsNone(authored_block.get("id"))
            self.assertIsNone(authored_block.get("index"))
            self.assertEqual(authored_text.get("text_block"), 1)
            self.assertIsNone(authored_text.get("id"))
            self.assertIsNone(authored_text.get("index"))
            block = TextBlock.read_all(changed.section("parameters"))[0]
            text = Text.read_all(changed.section("text"))[0]
            self.assertEqual(
                (block.id.value, block.index, block.name), ("text-block:1", 0, "block")
            )
            self.assertEqual(
                (text.block.value, text.block_number, text.value), ("text-block:1", 1, "block")
            )

    def test_collision_and_invalid_new_key_leave_all_source_bytes_unchanged(self):
        with temporary_directory() as root:
            source = root / "symbol.toml"
            write_source(
                replace(
                    simple_symbol(),
                    units=(Unit("A"), Unit("B")),
                    mappings=(
                        PhysicalMapping("A", designator="A"),
                        PhysicalMapping("B", designator="B"),
                    ),
                ),
                source,
                root / "assets",
            )
            before = authored_tree(root)
            for new in ("B", ""):
                with self.subTest(new=new), self.assertRaises(PlainEDAError):
                    prepare(source, "unit", "A", new, EMPTY_RESOLVER)
                self.assertEqual(authored_tree(root), before)

    def test_racing_input_is_preserved_without_publication(self):
        with temporary_directory() as root:
            source = root / "symbol.toml"
            write_source(simple_symbol(), source, root / "assets")
            plan, validate = prepare(source, "unit", "A", "B", EMPTY_RESOLVER)
            source.write_text(
                source.read_text(encoding="utf-8") + "\n# user edit\n", encoding="utf-8"
            )
            edited = source.read_bytes()
            with self.assertRaises(PlainEDAError) as error:
                plan.apply(root / "state", validate)
            self.assertEqual(error.exception.diagnostic.code, "INPUT_CHANGED")
            self.assertEqual(source.read_bytes(), edited)

    def test_candidate_bytes_are_prepared_once_for_string_and_structural_edits(self):
        for structural in (False, True):
            with self.subTest(structural=structural), temporary_directory() as root:
                if structural:
                    source = write_sources(
                        Schematic("design", "Design", (Page("p", "Page"),)), root / "design"
                    )
                    kind, old, new = "scene", "main", "root"
                else:
                    source = root / "symbol.toml"
                    write_source(simple_symbol(), source, root / "assets")
                    kind, old, new = "unit", "A", "B"
                before = authored_tree(root)
                with (
                    patch("plaineda.core.refactor.patch_strings", wraps=patch_strings) as strings,
                    patch("plaineda.core.refactor.dumps", wraps=dumps) as canonical,
                ):
                    plan, validate = prepare(source, kind, old, new, EMPTY_RESOLVER)
                self.assertEqual(authored_tree(root), before)
                self.assertEqual(strings.call_count, 0 if structural else 1)
                self.assertEqual(canonical.call_count, 1 if structural else 0)
                observed = []

                def check(locations, validate=validate, observed=observed):
                    validate(locations)
                    if locations:
                        observed.append(
                            tuple((original, staged.read_bytes()) for staged, original in locations)
                        )

                with (
                    patch("plaineda.core.refactor.patch_strings", side_effect=AssertionError),
                    patch("plaineda.core.refactor.dumps", side_effect=AssertionError),
                ):
                    plan.validate(check, root / ".plaineda/state")
                    self.assertEqual(authored_tree(root), before)
                    plan.apply(root / ".plaineda/state", check)
                self.assertEqual(observed, [plan.candidates, plan.candidates])
                for path, payload in plan.candidates:
                    self.assertEqual(path.read_bytes(), payload)
                if structural:
                    self.assertEqual(load_schematic(source).value.root, "root")
                else:
                    self.assertEqual(load_symbol(source).value.units[0].id, "B")

    def test_failed_text_edit_propagates_its_diagnostic_without_canonical_fallback(self):
        with temporary_directory() as root:
            source = root / "symbol.toml"
            write_source(simple_symbol(), source, root / "assets")
            before = authored_tree(root)
            failure = PlainEDAError(
                "SOURCE_TEXT_POSITION", "No selected literal.", str(source), "Inspect the source."
            )
            with (
                patch("plaineda.core.refactor.patch_strings", side_effect=failure) as strings,
                patch("plaineda.core.refactor.dumps", side_effect=AssertionError),
                self.assertRaises(PlainEDAError) as error,
            ):
                prepare(source, "unit", "A", "B", EMPTY_RESOLVER)
            strings.assert_called_once()
            self.assertIs(error.exception, failure)
            self.assertEqual(authored_tree(root), before)

    def test_final_validation_failure_rolls_back_all_files(self):
        with temporary_directory() as root:
            source, design = self._consumer(root)
            before = authored_tree(root)
            plan, validate = prepare(source, "unit", "A", "B", EMPTY_RESOLVER, within=(design,))

            def fail_after_publish(locations):
                validate(locations)
                if not locations:
                    raise PlainEDAError("TEST_FAILURE", "Injected final validation failure.")

            with self.assertRaises(PlainEDAError):
                plan.apply(root / ".plaineda/state", fail_after_publish)
            self.assertEqual(authored_tree(root), before)

    def test_candidate_tampering_fails_without_publishing_unreviewed_content(self):
        for preview in (False, True):
            with self.subTest(preview=preview), temporary_directory() as root:
                source, design = self._consumer(root)
                before = authored_tree(root)
                plan, validate = prepare(
                    source, "unit", "A", "B", EMPTY_RESOLVER, within=(design,)
                )

                def tamper(locations, validate=validate):
                    validate(locations)
                    if locations:
                        candidate = locations[0][0]
                        candidate.write_bytes(candidate.read_bytes() + b"\n# changed\n")

                with self.assertRaises(PlainEDAError) as error:
                    if preview:
                        plan.validate(tamper, root / ".plaineda/state")
                    else:
                        plan.apply(root / ".plaineda/state", tamper)
                self.assertEqual(error.exception.diagnostic.code, "CANDIDATE_CHANGED")
                self.assertEqual(authored_tree(root), before)

    def test_owned_file_outside_containing_folder_is_writable_through_its_owner(self):
        with temporary_directory() as root:
            from plaineda.symbol.source import source_data, unit_source_data

            source, owned = root / "package/symbol.toml", root / "unit.toml"
            write(owned, unit_source_data(simple_symbol().units[0]))
            write(
                source,
                source_data(simple_symbol()).with_field(
                    "units", (table(freeze({"file": "../unit.toml", "id": "A"})),)
                ),
            )
            apply(source, "unit", "A", "B", root)
            self.assertEqual(load(owned).require("id"), "B")
            self.assertEqual(load_symbol(source).value.units[0].id, "B")

    def test_explicit_composition_is_refused_before_source_publication(self):
        with temporary_directory() as root:
            from plaineda.symbol.source import source_data, unit_source_data

            source, base = root / "symbol.toml", root / "base.toml"
            write(base, unit_source_data(simple_symbol().units[0]))
            write(
                source,
                source_data(simple_symbol()).with_field(
                    "units", (table(freeze({"compose": [{"source": "base.toml"}]})),)
                ),
            )
            before = authored_tree(root)
            with self.assertRaises(PlainEDAError) as error:
                prepare(source, "unit", "A", "B", EMPTY_RESOLVER)
            self.assertEqual(error.exception.diagnostic.code, "REFACTOR_COMPOSITION_UNSUPPORTED")
            self.assertEqual(authored_tree(root), before)

    def test_native_material_name_and_stackup_references_change_together(self):
        with temporary_directory() as root:
            from plaineda.footprint.materials import Library, Material
            from plaineda.native.allegro.observation import read as read_observation
            from plaineda.native.allegro.technology import read as read_technology

            value = Sources.empty(EntityId("package"), "Package", Units("mm", 4))
            technology = read_technology(
                read_observation(EXAMPLES.parents[1] / "tests/fixtures/native/technology.sexp"),
                value.units,
                value.id,
            )
            old = next(layer.material for layer in technology.stackup if layer.material)
            value = replace(
                value, technology=technology, materials=Library((Material(old, (), ()),))
            )
            package = value.write(root / "package", root / "state")
            apply(package.root / "footprint.toml", "material", old, "Replacement", root)
            changed = read(package.root)
            self.assertEqual(
                Library.read(changed.section("materials")).materials[0].name, "Replacement"
            )
            self.assertFalse(
                any(
                    layer.material == old
                    for layer in Technology.read(changed.section("technology")).stackup
                )
            )

    def test_cli_keys_and_preview_are_machine_readable_and_do_not_publish(self):
        with temporary_directory() as root:
            source = root / "symbol.toml"
            write_source(simple_symbol(), source, root / "assets")
            before = source.read_bytes()
            for arguments in (
                ["refactor", "keys", str(source), "--json"],
                ["refactor", "rename", str(source), "unit", "A", "B", "--json"],
            ):
                with redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(main(arguments), 0)
                self.assertIn('"scope"', output.getvalue())
            self.assertEqual(source.read_bytes(), before)

    def test_cli_board_preview_describes_read_sources_and_apply_recomputes_current_inputs(self):
        with temporary_directory() as root:
            package = root / "board"
            shutil.copytree(EXAMPLES / "board/two-components-routed", package)
            source = package / "board.toml"
            logical = package / "board.sources/logical.toml"
            routing = package / "board.sources/routing.toml"
            arguments = ["refactor", "rename", str(source), "board-net", "SIGNAL", "SIGNAL_MAIN"]

            def command(*options):
                with redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(main([*arguments, *options]), 0)
                return output.getvalue()

            before = authored_tree(package)
            preview = json.loads(command("--json"))
            expected = {(str(logical), "nets.1.name"), (str(routing), "routes.0.net")}
            self.assertEqual({(row["file"], row["field"]) for row in preview["changes"]}, expected)
            self.assertFalse(preview["applied"])
            footer = command()
            self.assertIn("Preview describes the sources read by this invocation.", footer)
            self.assertIn("Preview again after changing inputs or the selection.", footer)
            self.assertIn("recomputed and validated from current sources", footer)
            self.assertIn("input checks and recoverable publication", footer)
            self.assertEqual(authored_tree(package), before)

            logical.write_bytes(
                logical.read_bytes() + b'\n[[net_groups]]\nname = "NG_SIGNAL"\nnets = ["SIGNAL"]\n'
            )
            current = authored_tree(package)
            expected.add((str(logical), "net_groups.0.nets.0"))
            preview = json.loads(command("--json"))
            self.assertEqual({(row["file"], row["field"]) for row in preview["changes"]}, expected)
            self.assertEqual(authored_tree(package), current)
            # Direct apply recomputes even when inputs change after the latest preview.
            logical.write_bytes(logical.read_bytes() + b"\n# Current input retained by apply.\n")
            current = authored_tree(package)
            applied = json.loads(command("--json", "--apply"))
            self.assertTrue(applied["applied"])
            self.assertEqual(applied["changes"], preview["changes"])
            self.assertTrue(
                all(
                    row["before"] == "SIGNAL" and row["after"] == "SIGNAL_MAIN"
                    for row in applied["changes"]
                )
            )
            published = authored_tree(package)
            self.assertEqual(published.keys(), current.keys())
            for path, payload in current.items():
                expected_bytes = (
                    payload.replace(b'"SIGNAL"', b'"SIGNAL_MAIN"')
                    if path in {"board.sources/logical.toml", "board.sources/routing.toml"}
                    else payload
                )
                self.assertEqual(published[path], expected_bytes, path)
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["validate", str(source), "--portable"]), 0)

    def test_board_layer_cli_renames_rigid_flex_with_or_without_native_imports(self):
        from plaineda.board.source import load as load_board
        from plaineda.native.allegro.board.technology import plan as plan_technology

        script = """
import importlib.abc
import sys
from pathlib import Path

blocked = sys.argv.pop(1) == "blocked"
sys.path.insert(0, str(Path.cwd() / "src"))
attempts = []

class RefuseNative(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "plaineda.native" or fullname.startswith("plaineda.native."):
            attempts.append(fullname)
            raise AssertionError(f"Source rename imported {fullname}")

if blocked:
    sys.meta_path.insert(0, RefuseNative())
from plaineda.cli import main
code = main(sys.argv[1:])
assert attempts == [], attempts
if blocked:
    assert not any(name.startswith("plaineda.native") for name in sys.modules)
raise SystemExit(code)
"""
        for mode in ("available", "blocked"):
            with self.subTest(mode=mode), temporary_directory() as root:
                shutil.copytree(EXAMPLES / "board/rigid-flex", root / "design")
                source = root / "design/board.toml"
                technology_path = source.parent / "board.sources/technology.toml"
                authored = technology_path.read_bytes().decode("utf-8").replace("\r\n", "\n")
                authored = authored.replace(
                    "thickness = 0.1\n", "thickness  = 0.1000 # FLEX_DIELECTRIC coupon\n"
                ).replace('name = "FLEX_TAIL"', 'name = "FLEX_DIELECTRIC"')
                technology_before = authored.rstrip("\n").replace("\n", "\r\n").encode("utf-8")
                technology_path.write_bytes(technology_before)
                before = authored_tree(root)
                original = load_board(source).value
                for apply_rename in (False, True):
                    arguments = [
                        "--json",
                        "refactor",
                        "rename",
                        str(source),
                        "board-layer",
                        "FLEX_DIELECTRIC",
                        "FLEX_CORE",
                    ]
                    if apply_rename:
                        arguments.append("--apply")
                    result = subprocess.run(
                        [sys.executable, "-B", "-c", script, mode, *arguments],
                        cwd=EXAMPLES.parents[1],
                        capture_output=True,
                        text=True,
                        check=False,
                        timeout=30,
                    )
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    report = json.loads(result.stdout)
                    self.assertEqual(report["applied"], apply_rename)
                    self.assertEqual(
                        [
                            (Path(row["file"]), row["field"], row["before"], row["after"])
                            for row in report["changes"]
                        ],
                        [
                            (technology_path, "layers.1.name", "FLEX_DIELECTRIC", "FLEX_CORE"),
                            (
                                technology_path,
                                "stackups.1.layers.1",
                                "FLEX_DIELECTRIC",
                                "FLEX_CORE",
                            ),
                        ],
                    )
                    if not apply_rename:
                        self.assertEqual(authored_tree(root), before)
                renamed = load_board(source).value
                self.assertEqual(
                    renamed,
                    replace(
                        original,
                        technology=replace(
                            original.technology,
                            layers=tuple(
                                replace(layer, name="FLEX_CORE")
                                if layer.name == "FLEX_DIELECTRIC"
                                else layer
                                for layer in original.technology.layers
                            ),
                            stackups=tuple(
                                replace(stack, layers=("TOP", "FLEX_CORE", "BOTTOM"))
                                if stack.name == "FLEX"
                                else stack
                                for stack in original.technology.stackups
                            ),
                        ),
                    ),
                )
                self.assertEqual(renamed.technology.layers[1].thickness, Decimal("0.1"))
                self.assertEqual(renamed.technology.zones[0].name, "FLEX_DIELECTRIC")
                self.assertEqual(renamed.technology.zones[0].stackup, "FLEX")
                self.assertEqual(
                    technology_path.read_bytes(),
                    technology_before.replace(
                        b'name = "FLEX_DIELECTRIC"', b'name = "FLEX_CORE"', 1
                    ).replace(
                        b'["TOP", "FLEX_DIELECTRIC", "BOTTOM"]',
                        b'["TOP", "FLEX_CORE", "BOTTOM"]',
                    ),
                )
                after = authored_tree(root)
                self.assertEqual(
                    {name for name in before if before[name] != after[name]},
                    {"design/board.sources/technology.toml"},
                )
                self.assertEqual(before.keys(), after.keys())
                with self.assertRaises(PlainEDAError) as error:
                    plan_technology(renamed.technology, geometry=False, units=renamed.units)
                self.assertEqual(
                    error.exception.diagnostic.code, "BOARD_NATIVE_STACKUP_UNCLASSIFIED"
                )
                self.assertEqual(error.exception.diagnostic.location, "technology.stackups")

    def test_board_layer_refusals_preserve_sources(self):
        cases = (
            ("FLEX_DIELECTRIC", "CORE", None, "REFACTOR_KEY_COLLISION"),
            ("FLEX_DIELECTRIC", "TOP", None, "REFACTOR_KEY_COLLISION"),
            ("FLEX_DIELECTRIC", "BOTTOM", None, "REFACTOR_KEY_COLLISION"),
            ("TOP", "OUTER", None, "REFACTOR_KEY_NOT_FOUND"),
            ("BOTTOM", "OUTER", None, "REFACTOR_KEY_NOT_FOUND"),
            ("TOP", "OUTER", "TOP", "INVALID_RENAME"),
            ("BOTTOM", "OUTER", "BOTTOM", "INVALID_RENAME"),
            ("FLEX_DIELECTRIC", " ", None, "BOARD_INVALID_NAME"),
        )
        for old, new, override, code in cases:
            for apply_rename in (False, True):
                with (
                    self.subTest(old=old, new=new, override=override, apply=apply_rename),
                    temporary_directory() as root,
                ):
                    shutil.copytree(EXAMPLES / "board/rigid-flex", root / "design")
                    source = root / "design/board.toml"
                    technology_path = source.parent / "board.sources/technology.toml"
                    if override:
                        technology = load(technology_path)
                        write(
                            technology_path,
                            technology.with_field(
                                "layers",
                                (
                                    *sequence(technology.require("layers")),
                                    table(
                                        freeze({"name": override, "thickness": Decimal("0.035")})
                                    ),
                                ),
                            ),
                        )
                    before = authored_tree(root)
                    arguments = [
                        "--json",
                        "refactor",
                        "rename",
                        str(source),
                        "board-layer",
                        old,
                        new,
                    ]
                    if apply_rename:
                        arguments.append("--apply")
                    with redirect_stdout(io.StringIO()) as output:
                        self.assertEqual(main(arguments), 1)
                    report = json.loads(output.getvalue())
                    self.assertEqual(report["error"], code)
                    if override:
                        self.assertIn(override, report["message"])
                        self.assertIn("built-in", report["message"])
                    self.assertEqual(authored_tree(root), before)

    def test_board_layer_rename_validates_all_selected_roots_on_staged_graph(self):
        from plaineda.board.source import load as load_board

        with temporary_directory() as root:
            shutil.copytree(EXAMPLES / "board/rigid-flex", root / "design")
            source = root / "design/board.toml"
            consumer = root / "consumer.toml"
            write(
                consumer,
                {
                    "schema": "plaineda/board/1",
                    "id": "consumer",
                    "name": "Consumer",
                    "units": "mm",
                    "accuracy": 4,
                    "technology": {"ref": "design/board.sources/technology.toml"},
                },
            )
            before = consumer.read_bytes()
            plan, validate = prepare(
                source,
                "board-layer",
                "FLEX_DIELECTRIC",
                "FLEX_CORE",
                EMPTY_RESOLVER,
                within=(consumer,),
            )
            invalid = root / "invalid.toml"
            write(invalid, load(consumer).with_field("name", " "))
            with self.assertRaises(PlainEDAError) as error:
                validate(((invalid, consumer),))
            self.assertEqual(error.exception.diagnostic.code, "BOARD_INVALID_NAME")
            self.assertEqual(consumer.read_bytes(), before)
            plan.apply(root / "state", validate)
            self.assertEqual(consumer.read_bytes(), before)
            self.assertEqual(
                load_board(consumer).value.technology.stackups[1].layers,
                ("TOP", "FLEX_CORE", "BOTTOM"),
            )

    def test_board_refactor_closes_cset_layers_matchgroup_pinpairs_pin_override_and_region_targets(
        self,
    ):
        from plaineda.board import model as bm
        from plaineda.board.source import load as load_board
        from plaineda.board.source import write_source as write_board
        from plaineda.core.constraints import ConstraintRule, CSet, CSetLayerGroup
        from tests.fixtures.board_connections import routed_component_board

        with temporary_directory() as root:
            fp_src = root / "fp"
            board_path = root / "board" / "board.toml"
            base = routed_component_board(fp_src)
            via_pad = base.padstacks[0]
            local_pad = replace(via_pad, id=EntityId("local:pad"), name="LOCAL_PAD", usage="SMD")
            pin1, pin2 = "R1.1", "R1.2"
            pair = bm.PinPair((pin1, pin2))
            board = replace(
                base,
                padstacks=(via_pad, local_pad),
                technology=bm.BoardTechnology(
                    layers=(
                        bm.Layer("TOP", bm.LayerFunction.SIGNAL),
                        bm.Layer("INNER1", bm.LayerFunction.SIGNAL),
                        bm.Layer("BOTTOM", bm.LayerFunction.SIGNAL),
                    ),
                    stackups=(bm.Stackup("PRIMARY", ("TOP", "INNER1", "BOTTOM")),),
                ),
                logical=bm.BoardLogical(
                    nets=(bm.Net("NET_A", ("R1.1", "R1.2")),),
                    pin_pairs=(pair,),
                    match_groups=(bm.MatchGroup("MG1", pin_pairs=(pair.name,)),),
                ),
                placement=bm.BoardPlacement(
                    components=(
                        replace(
                            base.placement.components[0],
                            pin_overrides=(bm.PinOverride("2", padstack="LOCAL_PAD"),),
                        ),
                    )
                ),
                constraints=bm.BoardConstraints(
                    csets=(
                        CSet(
                            "PWR",
                            "physical",
                            layers=(
                                CSetLayerGroup(
                                    ("INNER1",), (ConstraintRule("width_min", Decimal("0.2")),)
                                ),
                            ),
                        ),
                    ),
                    regions=(
                        bm.Region(
                            "REG_A",
                            shapes=(
                                bm.RegionShape(
                                    "CONSTRAINT REGION/OUTER_LAYERS", Circle(ZERO, Decimal(5))
                                ),
                            ),
                        ),
                    ),
                    assignments=(
                        bm.ConstraintAssignment(set="PWR", target=bm.Target(region="REG_A")),
                    ),
                ),
            )
            write_board(board, board_path)
            apply(board_path, "board-layer", "INNER1", "INNER2", root)
            apply(board_path, "padstack", "LOCAL_PAD", "RENAMED_PAD", root)
            apply(board_path, "board-component", "R1", "R3", root)
            apply(board_path, "board-region", "REG_A", "REG_B", root)
            updated = load_board(board_path).value
            self.assertEqual(updated.constraints.csets[0].layers[0].names, ("INNER2",))
            self.assertEqual(
                updated.placement.components[0].pin_overrides[0].padstack, "RENAMED_PAD"
            )
            self.assertEqual(updated.logical.match_groups[0].pin_pairs, ("R3.1:R3.2",))
            self.assertEqual(updated.constraints.assignments[0].target.region, "REG_B")


if __name__ == "__main__":
    unittest.main()
