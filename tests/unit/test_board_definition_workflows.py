"""Reusable definitions keep local references, placement and source ownership."""

import shutil
import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.board import source
from plaineda.board.unit_conversion import convert_board_units
from plaineda.commands.refactor import prepare
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, load, table
from plaineda.core.geometry import Line, Point
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.core.values import EntityId, Units
from tests.fixtures.board_component import component_board
from tests.support import temporary_directory


def definition_board(root, *, repeated=False):
    base = component_board(root, count=2 if repeated else 1)
    pins = ("R1.1", "R2.1" if repeated else "R1.2")
    pair = m.PinPair(pins)
    module = m.ModuleDefinition(
        EntityId("channel"),
        components=base.placement.components,
        logical=m.BoardLogical(
            nets=(m.Net("LOCAL", pins, properties=(m.Property("note", pair.name),)),),
            pin_pairs=(pair,),
            match_groups=(m.MatchGroup("lengths", pin_pairs=(pair.name,)),),
        ),
    )
    return replace(
        base,
        logical=m.BoardLogical((m.Net("LOCAL"), m.Net("POWER"))),
        placement=m.BoardPlacement(
            modules=(
                m.ModuleOccurrence(
                    "M1",
                    "channel",
                    Point(D(100), D(200)),
                    D(90),
                    m.Side.BOTTOM,
                    (m.NetGroup("LOCAL", ("POWER",)),),
                ),
                m.ModuleOccurrence("M2", "channel", Point(D(-10), D(30))),
            ),
            via_structures=(m.ViaStructureOccurrence("transition", Point(D(5), D(6)), "POWER"),),
        ),
        module_definitions=(module, replace(module, id=EntityId("independent"))),
        via_structure_definitions=(
            m.ViaStructureDefinition(
                EntityId("transition"),
                logical=m.BoardLogical((m.Net("LOCAL"),)),
            ),
        ),
    )


def authored_tree(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*.toml")}


class BoardDefinitionWorkflowTests(unittest.TestCase):
    def assert_relocated_fixed_point(self, board, root):
        first = source.write_source(board, root / "first/board.toml")
        expected = source.load(first).value
        self.assertEqual(
            source.data(expected).without("footprints"), source.data(board).without("footprints")
        )
        shutil.copytree(first.parent, root / "relocated")
        shutil.rmtree(first.parent)
        relocated = source.load(root / "relocated/board.toml").value
        self.assertEqual(source.data(relocated), source.data(expected))
        second = source.write_source(relocated, root / "second/board.toml")
        self.assertEqual(authored_tree(second.parent), authored_tree(root / "relocated"))
        self.assertEqual(source.data(source.load(second).value), source.data(expected))

    def test_pin_rename_closes_nested_matchgroups_and_preserves_literal_bindings_and_poses(self):
        for repeated in (False, True):
            for inline in (False, True):
                with self.subTest(repeated=repeated, inline=inline), temporary_directory() as root:
                    board = definition_board(root / "fixture", repeated=repeated)
                    path = source.write_source(board, root / "design/board.toml")
                    if inline:
                        document = load(path)
                        document = document.with_field(
                            "module_definitions",
                            tuple(
                                table(row).with_field("schema", source.section_schema("module"))
                                for row in source.data(board).require("module_definitions")
                            ),
                        )
                        path.write_text(dumps(document), encoding="utf-8")
                    before = source.load(path).value
                    plan, validate = prepare(path, "pin-number", "1", "3", EMPTY_RESOLVER)
                    plan.apply(root / "state", validate)
                    changed = source.load(path).value
                    expected = "R1.3:R2.3" if repeated else "R1.2:R1.3"
                    for module in changed.module_definitions:
                        self.assertEqual(module.logical.match_groups[0].pin_pairs, (expected,))
                        self.assertEqual(module.logical.pin_pairs[0].name, expected)
                        self.assertEqual(
                            module.logical.nets[0].properties,
                            board.module_definitions[0].logical.nets[0].properties,
                        )
                    self.assertEqual(changed.placement, before.placement)
                    self.assertEqual(changed.logical, board.logical)
                    self.assertEqual(
                        changed.via_structure_definitions, board.via_structure_definitions
                    )
                    self.assert_relocated_fixed_point(changed, root / "fixed")

    def test_alias_file_chain_preserves_relationships(self):
        with temporary_directory() as root:
            path = source.write_source(definition_board(root / "fixture"), root / "board.toml")
            document = load(path)
            relationship = table(document.require("module_definitions")[0])
            alias = root / "alias.toml"
            alias.write_text(dumps(relationship), encoding="utf-8")
            document = document.with_field(
                "module_definitions",
                (
                    relationship.with_field("file", "alias.toml"),
                    *document.require("module_definitions")[1:],
                ),
            )
            path.write_text(dumps(document), encoding="utf-8")
            plan, validate = prepare(path, "pin-number", "1", "3", EMPTY_RESOLVER)
            plan.apply(root / "state", validate)
            changed = source.load(path).value
            self.assertEqual(load(path), document)
            self.assertEqual(load(alias), relationship)
            self.assertEqual(
                changed.module_definitions[0].logical.match_groups[0].pin_pairs, ("R1.2:R1.3",)
            )

    def test_shared_module_refuses_implicit_mutation_and_accepts_explicit_owner(self):
        with temporary_directory() as root:
            path = source.write_source(definition_board(root / "fixture"), root / "board.toml")
            owned = load(path)
            owner = root / "owner.toml"
            owner.write_text(dumps(owned), encoding="utf-8")
            relationship = table(owned.require("module_definitions")[0])
            shared = relationship.without("file").with_field("ref", relationship.require("file"))
            path.write_text(
                dumps(
                    owned.with_field(
                        "module_definitions",
                        (shared, *owned.require("module_definitions")[1:]),
                    )
                ),
                encoding="utf-8",
            )
            before = authored_tree(root)
            with self.assertRaises(PlainEDAError) as error:
                prepare(path, "pin-number", "1", "3", EMPTY_RESOLVER)
            self.assertEqual(error.exception.diagnostic.code, "REFACTOR_SHARED_SOURCE")
            self.assertEqual(authored_tree(root), before)
            plan, validate = prepare(path, "pin-number", "1", "3", EMPTY_RESOLVER, within=(owner,))
            plan.apply(root / "state", validate)
            self.assertEqual(
                source.load(path).value.module_definitions,
                source.load(owner).value.module_definitions,
            )
            self.assertEqual(table(load(path).require("module_definitions")[0]), shared)

    def test_conflicting_pin_number_and_concurrent_source_edit_do_not_publish(self):
        with temporary_directory() as root:
            path = source.write_source(definition_board(root / "fixture"), root / "board.toml")
            before = authored_tree(root)
            with self.assertRaises(PlainEDAError) as error:
                prepare(path, "pin-number", "1", "2", EMPTY_RESOLVER)
            self.assertEqual(error.exception.diagnostic.code, "REFACTOR_KEY_COLLISION")
            self.assertEqual(authored_tree(root), before)
            plan, validate = prepare(path, "pin-number", "1", "3", EMPTY_RESOLVER)
            path.write_text(
                path.read_text(encoding="utf-8") + "\n# concurrent edit\n", encoding="utf-8"
            )
            before = authored_tree(root)
            with self.assertRaises(PlainEDAError) as error:
                plan.apply(root / "state", validate)
            self.assertEqual(error.exception.diagnostic.code, "INPUT_CHANGED")
            self.assertEqual(authored_tree(root), before)

    def test_conversion_keeps_definition_coordinates_local_and_nets_independent(self):
        with temporary_directory() as root:
            board = definition_board(root / "fixture")

            def routing(net):
                return m.BoardRouting(
                    routes=(
                        m.Route(
                            net,
                            "TOP",
                            D("0.2"),
                            (m.RouteSegment(Line(Point(D(1), D(2)), Point(D(3), D(2)))),),
                        ),
                    )
                )

            board = replace(
                board,
                module_definitions=tuple(
                    replace(module, routing=routing("LOCAL")) for module in board.module_definitions
                ),
                via_structure_definitions=(
                    replace(
                        board.via_structure_definitions[0],
                        routing=routing("LOCAL"),
                    ),
                ),
                routing=routing("POWER"),
            )
            converted = convert_board_units(board, Units("um", 2), source_only=True).board
            for definition in (*converted.module_definitions, *converted.via_structure_definitions):
                self.assertEqual(
                    definition.routing.routes[0].segments[0].geometry.start, Point(D(1000), D(2000))
                )
                self.assertEqual(
                    definition.logical,
                    board.module_definitions[0].logical
                    if isinstance(definition, m.ModuleDefinition)
                    else board.via_structure_definitions[0].logical,
                )
            occurrence = converted.placement.modules[0]
            self.assertEqual(occurrence.at, Point(D(100000), D(200000)))
            self.assertEqual(
                (occurrence.rotation, occurrence.side, occurrence.net_bindings),
                (D(90), m.Side.BOTTOM, board.placement.modules[0].net_bindings),
            )
            self.assert_relocated_fixed_point(converted, root / "fixed")
