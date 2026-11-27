"""Project physical-terminal ownership across repeated nested Schematic occurrences."""

from __future__ import annotations

import hashlib
import unittest
from collections import Counter
from dataclasses import replace
from decimal import Decimal as D
from decimal import getcontext
from pathlib import Path

from plaineda import application
from plaineda.board import model as bm
from plaineda.board.source import write_source as write_board
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Point
from plaineda.core.resolution import Resolver
from plaineda.footprint.contacts import Pin as FootprintPin
from plaineda.schematic import connectivity, hierarchy
from plaineda.schematic import engine as schematic_engine
from plaineda.schematic.model import (
    Connection,
    ConnectionRole,
    Instance,
    OccurrenceOverride,
    Page,
    PinOverride,
    Scene,
    Schematic,
    TerminalOccurrenceOverride,
    Wire,
)
from plaineda.symbol.model import PhysicalMapping, Role, Symbol, Unit, View
from plaineda.symbol.model import Pin as SymbolPin
from tests.fixtures.board_component import component_board
from tests.support import temporary_directory

P = Point
CHILD_ONE = ("top", "X1", "child", "R1.DEV_A")
CHILD_TWO = ("top", "X2", "child", "R1.DEV_A")
NESTED_ONE = ("top", "X1", "child", "X3", "deep", "R2.DEV_X")
NESTED_TWO = ("top", "X2", "child", "X3", "deep", "R2.DEV_X")
REFERENCES = {
    CHILD_ONE: "U1",
    CHILD_TWO: "U2",
    NESTED_ONE: "U3",
    NESTED_TWO: "U4",
}
BOARD_NETS = (
    ("U1_A", ("U1.1",)),
    ("U1_B", ("U1.2",)),
    ("U2_A", ("U2.2",)),
    ("U2_B", ("U2.1",)),
    ("U3_A", ("U3.1",)),
    ("U3_B", ("U3.2",)),
    ("U4_A", ("U4.2",)),
    ("U4_B", ("U4.1",)),
)


def _device_symbol() -> Symbol:
    pins = (
        SymbolPin("a", "A", 0, P(D(0), D(0)), P(D(0), D(0))),
        SymbolPin("b", "B", 1, P(D(10), D(0)), P(D(10), D(0))),
    )
    return Symbol(
        "device",
        "Device",
        (Unit("main", (View("normal", pins=pins),)),),
        mappings=(
            PhysicalMapping("main", ((0, "1"), (1, "2")), designator="DEV_A"),
            PhysicalMapping("main", ((0, "2"), (1, "1")), designator="DEV_B"),
        ),
        footprint="R0402",
    )


def _deep_device_symbol() -> Symbol:
    pins = (
        SymbolPin("x", "X", 0, P(D(0), D(0)), P(D(0), D(0))),
        SymbolPin("y", "Y", 1, P(D(10), D(0)), P(D(10), D(0))),
    )
    return Symbol(
        "deep-device",
        "Deep Device",
        (Unit("main", (View("normal", pins=pins),)),),
        mappings=(PhysicalMapping("main", ((0, "2"), (1, "1")), designator="DEV_X"),),
        footprint="R0402",
    )


def _block(identity: str, name: str, pins: tuple[str, ...], contents: str) -> Symbol:
    terminals = tuple(
        SymbolPin(
            pin_name.casefold(),
            pin_name,
            index,
            P(D(index * 10), D(0)),
            P(D(index * 10), D(0)),
        )
        for index, pin_name in enumerate(pins)
    )
    return Symbol(
        identity,
        name,
        (Unit("main", (View("normal", pins=terminals, contents=contents),)),),
    )


def _port_symbol() -> Symbol:
    pin = SymbolPin("port", "PORT", 0, P(D(0), D(0)), P(D(0), D(0)))
    return Symbol("port", "Port", (Unit("main", (View("normal", pins=(pin,)),)),), role=Role.PORT)


def _schematic() -> Schematic:
    outer = _block(
        "outer",
        "Outer block",
        ("R1_A", "R1_B", "NESTED_A", "NESTED_B"),
        "child",
    )
    nested = _block("nested", "Nested block", ("NESTED_A", "NESTED_B"), "deep")
    top_instances = (
        Instance("X1", "outer", "main", P(D(0), D(0)), primitive=False),
        Instance("X2", "outer", "main", P(D(100), D(0)), primitive=False),
    )
    top_wires = tuple(
        Wire(
            (P(D(origin + index * 10), D(0)), P(D(origin + index * 10), D(-10))),
            name=name,
        )
        for origin, names in (
            (0, ("U1_A", "U1_B", "U3_A", "U3_B")),
            (100, ("U2_A", "U2_B", "U4_A", "U4_B")),
        )
        for index, name in enumerate(names)
    )
    child = Page(
        "child",
        "Child",
        instances=(
            Instance(
                "R1",
                "device",
                "main",
                P(D(0), D(0)),
                device="DEV_A",
                pins=(PinOverride("a", name="CHILD_PIN_ALIAS"),),
            ),
            Instance("X3", "nested", "main", P(D(100), D(0)), primitive=False),
        ),
        connections=tuple(
            Connection(ConnectionRole.PORT, name, "port", P(D(x), D(0)))
            for name, x in (
                ("R1_A", 0),
                ("R1_B", 10),
                ("NESTED_A", 100),
                ("NESTED_B", 110),
            )
        ),
    )
    deep = Page(
        "deep",
        "Deep child",
        instances=(Instance("R2", "deep-device", "main", P(D(0), D(0)), device="DEV_X"),),
        connections=(
            Connection(ConnectionRole.PORT, "NESTED_A", "port", P(D(0), D(0))),
            Connection(ConnectionRole.PORT, "NESTED_B", "port", P(D(10), D(0))),
        ),
    )
    return Schematic(
        "nested-ownership",
        "Nested ownership",
        (Page("top", "Top", top_instances, wires=top_wires), child, deep),
        symbols=(_device_symbol(), _deep_device_symbol(), outer, nested, _port_symbol()),
        root="top",
        scenes=(Scene("top", ("top",)), Scene("child", ("child",)), Scene("deep", ("deep",))),
        occurrence_overrides=(
            OccurrenceOverride(CHILD_ONE, reference="U1"),
            OccurrenceOverride(
                CHILD_TWO,
                reference="U2",
                pins=(
                    TerminalOccurrenceOverride("a", name="U2_ONLY_A", number="2"),
                    TerminalOccurrenceOverride("b", name="U2_ONLY_B", number="1"),
                ),
            ),
            OccurrenceOverride(
                NESTED_ONE,
                reference="U3",
                pins=(
                    TerminalOccurrenceOverride("x", name="U3_ONLY_X", number="1"),
                    TerminalOccurrenceOverride("y", number="2"),
                ),
            ),
            OccurrenceOverride(NESTED_TWO, reference="U4"),
        ),
    )


def _board(root: Path, net_rows=BOARD_NETS) -> bm.Board:
    board = component_board(root / "fixture", count=4)
    components = tuple(
        replace(component, refdes=refdes)
        for component, refdes in zip(
            board.placement.components, ("U1", "U2", "U3", "U4"), strict=True
        )
    )
    return replace(
        board,
        placement=replace(board.placement, components=components),
        logical=bm.BoardLogical(tuple(bm.Net(name, pins) for name, pins in net_rows)),
    )


def _write_project(root: Path, schematic: Schematic, board: bm.Board) -> Path:
    schematic_path = schematic_engine.write_source(schematic, root / "schematic" / "design.toml")
    board_path = write_board(board, root / "board" / "board.toml")
    project_path = root / "project.toml"
    project_path.write_text(
        'schema = "plaineda/project/1"\n'
        'name = "Nested terminal ownership"\n'
        f'schematic = "{schematic_path.relative_to(root).as_posix()}"\n'
        f'board = "{board_path.relative_to(root).as_posix()}"\n',
        encoding="utf-8",
    )
    return project_path


def _validate(project_path: Path):
    getcontext().clear_flags()
    return application.validate_project(
        project_path, application.Context(Resolver(())), portable=True
    )


def _toml_bytes(root: Path) -> dict[str, bytes]:
    selected = (
        root / "project.toml",
        *root.glob("schematic/**/*.toml"),
        *root.glob("board/**/*.toml"),
    )
    return {
        path.relative_to(root).as_posix(): path.read_bytes() for path in selected if path.is_file()
    }


def _digests(files: dict[str, bytes]) -> dict[str, str]:
    return {name: hashlib.sha256(content).hexdigest() for name, content in files.items()}


def _nets_with(board: bm.Board, replacements: dict[str, tuple[str, ...]]) -> bm.Board:
    return replace(
        board,
        logical=replace(
            board.logical,
            nets=tuple(
                bm.Net(net.name, replacements.get(net.name, net.pins)) for net in board.logical.nets
            ),
        ),
    )


class ProjectNestedPhysicalOwnershipTests(unittest.TestCase):
    def test_repeated_and_nested_paths_preserve_natural_pin_identity_and_relocate(self):
        with temporary_directory() as root:
            original = root / "original"
            board = _board(original)
            schematic = _schematic()
            project = _write_project(original, schematic, board)

            oracle = {refdes: frozenset(("1", "2")) for refdes in ("U1", "U2", "U3", "U4")}
            definitions = {definition.id.value: definition for definition in board.footprints}
            for refdes, expected in oracle.items():
                definition = definitions["R0402"]
                observed = frozenset(
                    pin.number
                    for pin in FootprintPin.read_all(definition.footprint.section("pins"))
                    if pin.kind == "NUMBERED"
                )
                self.assertEqual(observed, expected, refdes)

            compiled = connectivity.compile(schematic)
            flat = hierarchy.resolve(schematic, compiled)
            path_references = {
                override.path: override.reference for override in schematic.occurrence_overrides
            }
            observed_identities = Counter(
                (pin.occurrence, path_references[pin.occurrence], pin.number)
                for net in flat.nets
                for pin in net.pins
            )
            expected_identities = Counter(
                (path, refdes, number)
                for path, refdes, numbers in (
                    (CHILD_ONE, "U1", ("1", "2")),
                    (CHILD_TWO, "U2", ("2", "1")),
                    (NESTED_ONE, "U3", ("1", "2")),
                    (NESTED_TWO, "U4", ("2", "1")),
                )
                for number in numbers
            )
            self.assertEqual(observed_identities, expected_identities)
            self.assertEqual(set(path_references), {CHILD_ONE, CHILD_TWO, NESTED_ONE, NESTED_TWO})
            observed_names = {(pin.occurrence, pin.name) for net in flat.nets for pin in net.pins}
            self.assertIn((CHILD_ONE, "CHILD_PIN_ALIAS"), observed_names)
            self.assertIn((CHILD_TWO, "U2_ONLY_A"), observed_names)
            self.assertNotIn((CHILD_ONE, "U2_ONLY_A"), observed_names)
            self.assertIn((NESTED_ONE, "U3_ONLY_X"), observed_names)
            self.assertIn((NESTED_TWO, "X"), observed_names)

            authored = _toml_bytes(original)
            authored_digests = _digests(authored)
            self.assertTrue(_validate(project).require("valid"))
            self.assertEqual(_digests(_toml_bytes(original)), authored_digests)

            relocated = root / "relocated"
            for relative, content in authored.items():
                target = relocated / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
            self.assertEqual(_digests(_toml_bytes(relocated)), authored_digests)
            original.rename(root / "original-unavailable")
            report = _validate(relocated / "project.toml")
            self.assertTrue(report.require("valid"))
            self.assertEqual(report.require("components"), 4)
            self.assertEqual(report.require("nets"), 8)
            self.assertEqual(_digests(_toml_bytes(relocated)), authored_digests)

    def test_public_project_validation_rejects_ownership_and_membership_controls(self):
        baseline = _schematic()
        baseline_board = _board
        controls = (
            (
                "swapped physical numbers",
                baseline,
                lambda board: _nets_with(board, {"U4_A": ("U4.1",), "U4_B": ("U4.2",)}),
                "PROJECT_CONNECTIVITY_MISMATCH",
            ),
            (
                "cross-net component assignment",
                baseline,
                lambda board: _nets_with(board, {"U2_A": ("U3.2",), "U3_B": ("U2.2",)}),
                "PROJECT_CONNECTIVITY_MISMATCH",
            ),
            (
                "leaked sibling number override",
                baseline,
                lambda board: _nets_with(board, {"U1_A": ("U1.2",), "U1_B": ("U1.1",)}),
                "PROJECT_CONNECTIVITY_MISMATCH",
            ),
        )
        with temporary_directory() as root:
            for index, (label, schematic, mutation, diagnostic) in enumerate(controls):
                with self.subTest(control=label):
                    with self.assertRaises(PlainEDAError) as caught:
                        _validate(
                            _write_project(
                                root / f"net-control-{index}",
                                schematic,
                                mutation(baseline_board(root / f"board-{index}")),
                            )
                        )
                    self.assertEqual(caught.exception.diagnostic.code, diagnostic)

            missing_board = baseline_board(root / "missing-board")
            missing_components = tuple(
                item for item in missing_board.placement.components if item.refdes != "U4"
            )
            missing_nets = tuple(
                net for net in missing_board.logical.nets if not net.name.startswith("U4_")
            )
            missing_board = replace(
                missing_board,
                placement=replace(missing_board.placement, components=missing_components),
                logical=replace(missing_board.logical, nets=missing_nets),
            )
            with self.assertRaises(PlainEDAError) as caught_missing:
                _validate(_write_project(root / "missing-occurrence", baseline, missing_board))
            self.assertEqual(caught_missing.exception.diagnostic.code, "PROJECT_COMPONENT_MISMATCH")

            dangling = replace(
                baseline,
                occurrence_overrides=(
                    *baseline.occurrence_overrides,
                    OccurrenceOverride(("top", "X9", "child", "R1.DEV_A"), reference="U9"),
                ),
            )
            with self.assertRaises(PlainEDAError) as caught_dangling:
                _validate(
                    _write_project(
                        root / "missing-schematic-occurrence",
                        dangling,
                        baseline_board(root / "dangling-board"),
                    )
                )
            self.assertEqual(caught_dangling.exception.diagnostic.code, "REFERENCE_NOT_FOUND")

            wrong_owner = replace(
                baseline,
                occurrence_overrides=(
                    OccurrenceOverride(
                        CHILD_ONE,
                        reference="U1",
                        pins=(TerminalOccurrenceOverride("x", number="2"),),
                    ),
                    *baseline.occurrence_overrides[1:],
                ),
            )
            with self.assertRaises(PlainEDAError) as caught_owner:
                _validate(
                    _write_project(
                        root / "wrong-definition-owner",
                        wrong_owner,
                        baseline_board(root / "owner-board"),
                    )
                )
            self.assertEqual(caught_owner.exception.diagnostic.code, "REFERENCE_NOT_FOUND")


if __name__ == "__main__":
    unittest.main()
