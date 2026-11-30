"""Board transformations preserve semantic references and literal source ownership."""

import shutil
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from decimal import Decimal as D
from io import StringIO
from pathlib import Path

from plaineda.board import model as m
from plaineda.board import source
from plaineda.board.comparison import compare
from plaineda.board.placement import component_pin_position
from plaineda.board.unit_conversion import convert_board_units
from plaineda.cli import main
from plaineda.commands.refactor import prepare
from plaineda.core.constraints import ConstraintRule, CSet
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, load, sequence, table
from plaineda.core.geometry import Circle, Line, Point
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.core.values import EntityId, Units
from plaineda.core.workspace import initialize_workspace
from plaineda.footprint.contacts import Pin
from plaineda.footprint.package import read as read_footprint
from tests.fixtures.board_component import component_board
from tests.support import temporary_directory


def region_board():
    domain = m.NetClassDomain.SPACING
    return m.Board(
        EntityId("region-rename"),
        "Region rename",
        Units("mm", 4),
        logical=m.BoardLogical(nets=(m.Net("N", classes=m.NetClassMemberships(spacing="POWER")),)),
        constraints=m.BoardConstraints(
            csets=(CSet("CLEARANCE", "spacing", (ConstraintRule("shape_shape", D("0.2")),)),),
            net_classes=(m.NetClass("POWER", domain), m.NetClass("OTHER", domain)),
            class_pairs=(m.ClassPair(("POWER", "OTHER"), "CLEARANCE", "REGION"),),
            regions=(
                m.Region(
                    "REGION",
                    shapes=(
                        m.RegionShape(
                            "CONSTRAINT REGION/OUTER_LAYERS", Circle(Point(D(0), D(0)), D(1))
                        ),
                    ),
                    class_rules=(m.RegionClassRule(domain, "POWER", "CLEARANCE"),),
                ),
            ),
        ),
    )


def write(path, document):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dumps(document), encoding="utf-8")


def tree(root):
    return {path.relative_to(root): path.read_bytes() for path in root.rglob("*.toml")}


def class_spelling(document, field, *, shadow=False):
    regions = []
    for raw_region in sequence(document.require("regions")):
        region = table(raw_region)
        rules = []
        for raw_rule in sequence(region.require("class_rules")):
            rule = table(raw_rule)
            name = rule.require("class")
            rule = rule.without("class").with_field(field, name)
            if shadow:
                rule = rule.with_field("class_name", "unselected literal")
            rules.append(rule)
        regions.append(region.with_field("class_rules", tuple(rules)))
    return document.with_field("regions", tuple(regions))


class BoardSourceTransformationTests(unittest.TestCase):
    def test_public_conversion_preserves_owned_footprint_required_profile(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            path = source.write_source(
                component_board(root / "definition"), root / "authored/board.toml"
            )
            row = table(sequence(load(path).require("footprints"))[0])
            manifest = path.parent / str(row.require("file"))
            document = load(manifest)
            write(
                manifest,
                document.with_field(
                    "requires",
                    table(document.require("requires")).with_field(
                        "allegro_profile", "25.1-2025-s011"
                    ),
                ),
            )
            before = tree(root / "authored")
            original_pins = Pin.read_all(read_footprint(manifest).section("pins"))
            output = StringIO()
            with redirect_stdout(output):
                code = main(
                    [
                        "convert",
                        str(path),
                        "--unit",
                        "um",
                        "--accuracy",
                        "4",
                        "--output",
                        str(root / "converted"),
                        "--workspace",
                        str(workspace.root),
                    ],
                    checkout=Path(__file__).resolve().parents[2],
                )
            self.assertEqual(code, 0, output.getvalue())
            self.assertEqual(tree(root / "authored"), before)
            shutil.move(root / "converted", root / "relocated")
            shutil.rmtree(root / "authored")
            shutil.rmtree(root / "definition")
            loaded = source.load(root / "relocated/board.toml")
            self.assertTrue(
                all(item.path.is_relative_to(root / "relocated") for item in loaded.snapshot.inputs)
            )
            child = loaded.value.footprints[0].footprint
            self.assertEqual(child.units, Units("um", 4))
            self.assertEqual(
                table(child.manifest.require("requires")).require("allegro_profile"),
                "25.1-2025-s011",
            )
            pins = Pin.read_all(child.section("pins"))
            self.assertEqual(len(pins), len(original_pins))
            for original, converted in zip(original_pins, pins, strict=True):
                self.assertEqual(converted.number, original.number)
                self.assertEqual(
                    converted.position,
                    Point(original.position.x * 1000, original.position.y * 1000),
                )

    def test_class_rename_closes_both_accepted_spellings_and_preserves_shadowed_field(self):
        for field, shadow in (("class", False), ("class_name", False), ("class", True)):
            for inline in (False, True):
                with (
                    self.subTest(field=field, shadow=shadow, inline=inline),
                    temporary_directory() as root,
                ):
                    path = source.write_source(region_board(), root / "board.toml")
                    child = root / "board.sources/constraints.toml"
                    document = class_spelling(load(child), field, shadow=shadow)
                    if inline:
                        write(path, load(path).with_field("constraints", document))
                        child.unlink()
                        target = path
                    else:
                        write(child, document)
                        target = child
                    original = source.load(path).value
                    before = tree(root)
                    plan, validate = prepare(
                        path, "board-net-class", "POWER", "RAILS", EMPTY_RESOLVER
                    )
                    self.assertEqual(tree(root), before)
                    self.assertEqual(len(plan.changes), 4)
                    plan.apply(root / "state", validate)
                    changed = source.load(path).value
                    self.assertEqual(changed.logical.nets[0].classes.spacing, "RAILS")
                    constraints = changed.constraints
                    self.assertEqual(constraints.regions[0].class_rules[0].class_name, "RAILS")
                    self.assertEqual(constraints.class_pairs[0].classes, ("OTHER", "RAILS"))
                    self.assertEqual(changed.logical.nets[0].pins, original.logical.nets[0].pins)
                    raw = load(target)
                    if inline:
                        raw = table(raw.require("constraints"))
                    rule = table(
                        sequence(table(sequence(raw.require("regions"))[0]).require("class_rules"))[
                            0
                        ]
                    )
                    self.assertEqual(rule.require(field), "RAILS")
                    if shadow:
                        self.assertEqual(rule.require("class_name"), "unselected literal")
                    self.assert_relocated_fixed_point(changed, root)

    def assert_relocated_fixed_point(self, board, root):
        first = root / "first"
        source.write_source(board, first / "board.toml")
        before = tree(first)
        relocated = root / "relocated"
        shutil.copytree(first, relocated)
        shutil.rmtree(first)
        resolved = source.load(relocated / "board.toml")
        for item in resolved.snapshot.inputs:
            self.assertTrue(item.path.is_relative_to(relocated))
            self.assertEqual(item.path.suffix, ".toml")
        reopened = resolved.value
        self.assertEqual(compare(board, reopened), ())
        second = root / "second"
        source.write_source(reopened, second / "board.toml")
        self.assertEqual(tree(second), before)

    def test_file_alias_chain_preserves_relationships_during_class_rename(self):
        with temporary_directory() as root:
            path = source.write_source(region_board(), root / "board.toml")
            child = root / "board.sources/constraints.toml"
            write(child, class_spelling(load(child), "class_name"))
            alias = root / "alias.toml"
            write(alias, Table((("file", "board.sources/constraints.toml"),)))
            document = load(path).with_field("constraints", Table((("file", "alias.toml"),)))
            write(path, document)
            before = (path.read_bytes(), alias.read_bytes())
            plan, validate = prepare(path, "board-net-class", "POWER", "RAILS", EMPTY_RESOLVER)
            plan.apply(root / "state", validate)
            self.assertEqual((path.read_bytes(), alias.read_bytes()), before)
            self.assertEqual(
                source.load(path).value.constraints.regions[0].class_rules[0].class_name, "RAILS"
            )

    def test_ref_consumer_requires_explicit_selection_and_key_collision_is_atomic(self):
        with temporary_directory() as root:
            path = source.write_source(region_board(), root / "board.toml")
            child = root / "board.sources/constraints.toml"
            write(child, class_spelling(load(child), "class_name"))
            write(
                path,
                load(path).with_field(
                    "constraints", Table((("ref", "board.sources/constraints.toml"),))
                ),
            )
            before = tree(root)
            with self.assertRaises(PlainEDAError) as caught:
                prepare(path, "board-net-class", "POWER", "RAILS", EMPTY_RESOLVER)
            self.assertEqual(caught.exception.diagnostic.code, "REFACTOR_SHARED_SOURCE")
            self.assertEqual(tree(root), before)
            consumer = root / "consumer.toml"
            write(
                consumer,
                load(path).with_field(
                    "constraints", Table((("file", "board.sources/constraints.toml"),))
                ),
            )
            before = tree(root)
            with self.assertRaises(PlainEDAError) as caught:
                prepare(
                    path, "board-net-class", "POWER", "OTHER", EMPTY_RESOLVER, within=(consumer,)
                )
            self.assertEqual(caught.exception.diagnostic.code, "REFACTOR_KEY_COLLISION")
            self.assertEqual(tree(root), before)
            plan, validate = prepare(
                path, "board-net-class", "POWER", "RAILS", EMPTY_RESOLVER, within=(consumer,)
            )
            plan.apply(root / "state", validate)
            self.assertEqual(
                load(path).require("constraints").require("ref"), "board.sources/constraints.toml"
            )
            self.assertEqual(
                source.load(path).value.constraints, source.load(consumer).value.constraints
            )

    def test_stale_source_blocks_alias_rename_without_overwriting_user_edit(self):
        with temporary_directory() as root:
            path = source.write_source(region_board(), root / "board.toml")
            child = root / "board.sources/constraints.toml"
            write(child, class_spelling(load(child), "class_name"))
            plan, validate = prepare(path, "board-net-class", "POWER", "RAILS", EMPTY_RESOLVER)
            child.write_text(
                child.read_text(encoding="utf-8") + "\n# user edit\n", encoding="utf-8"
            )
            before = tree(root)
            with self.assertRaises(PlainEDAError) as caught:
                plan.apply(root / "state", validate)
            self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
            self.assertEqual(tree(root), before)

    def test_composed_constraints_keep_explicit_refactor_refusal(self):
        with temporary_directory() as root:
            path = source.write_source(region_board(), root / "board.toml")
            child = root / "board.sources/constraints.toml"
            write(child, class_spelling(load(child), "class_name"))
            compose = Table(
                (("compose", (Table((("source", "board.sources/constraints.toml"),)),)),)
            )
            write(path, load(path).with_field("constraints", compose))
            self.assertEqual(compare(source.load(path).value, region_board()), ())
            before = tree(root)
            with self.assertRaises(PlainEDAError) as caught:
                prepare(path, "board-net-class", "POWER", "RAILS", EMPTY_RESOLVER)
            self.assertEqual(caught.exception.diagnostic.code, "REFACTOR_COMPOSITION_UNSUPPORTED")
            self.assertEqual(tree(root), before)

    def test_exact_conversion_and_renames_preserve_routes_schedules_and_physical_pin_poses(self):
        with temporary_directory() as root:
            base = component_board(root / "definition", count=2)
            components = tuple(
                replace(component, side=side, rotation=D(angle))
                for component, side, angle in zip(
                    base.placement.components, (m.Side.BOTTOM, m.Side.TOP), (270, 90), strict=True
                )
            )
            footprint = base.footprints[0].footprint
            pin = Pin.read_all(footprint.section("pins"))[0]
            positions = tuple(component_pin_position(base, c, footprint, pin) for c in components)
            self.assertEqual(positions, (Point(D(20), D("19.5")), Point(D(30), D("24.5"))))
            board = replace(
                base,
                placement=m.BoardPlacement(components),
                constraints=region_board().constraints,
                logical=m.BoardLogical(
                    nets=(
                        m.Net(
                            "N", ("R1.1", "R2.1"), classes=m.NetClassMemberships(spacing="POWER")
                        ),
                        m.Net("M", ("R1.2", "R2.2")),
                    ),
                    schedules=(m.Schedule("N", ("R2.1", "R1.1")),),
                    buses=(m.Bus("BUS", ("N", "M")),),
                ),
                routing=m.BoardRouting(
                    routes=(
                        m.Route(
                            "N",
                            "TOP",
                            D("0.2"),
                            (m.RouteSegment(Line(*positions)),),
                            start_pin="R1.1",
                            end_pin="R2.1",
                        ),
                    )
                ),
            )
            path = source.write_source(board, root / "authored/board.toml")
            for kind, old, new in (
                ("board-component", "R1", "J1"),
                ("board-net", "N", "SIGNAL"),
                ("board-region", "REGION", "AREA"),
            ):
                plan, validate = prepare(path, kind, old, new, EMPTY_RESOLVER)
                plan.apply(root / "state", validate)
            authored = source.load(path).value
            self.assertEqual(authored.logical.schedules, (m.Schedule("SIGNAL", ("R2.1", "J1.1")),))
            self.assertEqual(authored.logical.buses[0].nets, ("SIGNAL", "M"))
            self.assertEqual(
                {net.name: net.pins for net in authored.logical.nets},
                {"SIGNAL": ("J1.1", "R2.1"), "M": ("J1.2", "R2.2")},
            )
            self.assertEqual(authored.constraints.class_pairs[0].region, "AREA")
            converted = convert_board_units(authored, Units("um", 4), source_only=True)
            self.assertFalse(any(row.quantized for row in converted.report))
            self.assertEqual(converted.board.logical, authored.logical)
            self.assertEqual(
                converted.board.routing.routes[0].segments[0].geometry,
                Line(Point(D(20000), D(19500)), Point(D(30000), D(24500))),
            )
            self.assertEqual(
                compare(
                    authored,
                    convert_board_units(converted.board, authored.units, source_only=True).board,
                ),
                (),
            )
            self.assert_relocated_fixed_point(converted.board, root)


if __name__ == "__main__":
    unittest.main()
