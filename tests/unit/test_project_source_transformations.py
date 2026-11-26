"""Project reconstruction preserves selected physical devices and source relationships."""

from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda import application
from plaineda.board import model as bm
from plaineda.board import source as board_source
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, load, sequence, table
from plaineda.core.geometry import Point
from plaineda.core.resolution import Resolver
from plaineda.schematic import connectivity, engine
from plaineda.schematic.model import (
    Alias,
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
from plaineda.symbol.model import PhysicalMapping, Pin, Symbol, Unit, View
from tests.fixtures.board_component import component_board
from tests.support import temporary_directory
from tests.unit.test_project_cross_domain import write_project
from tests.unit.test_project_named_partitions import _port_symbol


def _devices():
    zero = Point(D(0), D(0))
    symbol = Symbol(
        "dual",
        "Dual",
        (
            Unit(
                "main",
                (
                    View(
                        "normal",
                        pins=(
                            Pin("contact", "SIGNAL", 0, zero, zero),
                            Pin("unused", "SPARE", 1, Point(D(10), D(0)), Point(D(10), D(0))),
                        ),
                    ),
                ),
            ),
        ),
        mappings=(
            PhysicalMapping("main", ((0, "1"), (1, "2")), "A"),
            PhysicalMapping("main", ((0, "2"), (1, "1")), "B"),
        ),
        footprint="R0402",
        aliases=("Dual Alias",),
    )
    page = Page(
        "main",
        "Main",
        instances=tuple(
            Instance(
                "R1",
                "dual",
                "main",
                Point(D(x), D(0)),
                device=device,
                pins=(PinOverride("unused", no_connect=True),),
            )
            for x, device in ((0, "A"), (100, "B"))
        ),
        wires=tuple(
            Wire(
                (Point(D(x), D(0)), Point(D(x), D(20))),
                name=name,
                aliases=(Alias(f"ALIAS_{name}", Point(D(x), D(20))),),
            )
            for x, name in ((0, "NET_A"), (100, "NET_B"))
        ),
    )
    return Schematic("sch", "Dual devices", (page,), symbols=(symbol,))


def _hierarchical_devices():
    schematic = _devices()
    child = replace(
        schematic.pages[0],
        connections=tuple(
            Connection(ConnectionRole.PORT, name, "port", Point(D(x), D(20)))
            for x, name in ((0, "NET_A"), (100, "NET_B"))
        ),
    )
    block = Symbol(
        "block",
        "Block",
        (
            Unit(
                "main",
                (
                    View(
                        "normal",
                        pins=tuple(
                            Pin(name, name, i, Point(D(x), D(0)), Point(D(x), D(0)))
                            for i, (x, name) in enumerate(((0, "NET_A"), (100, "NET_B")))
                        ),
                    ),
                ),
            ),
        ),
    )
    top = Page(
        "top",
        "Top",
        instances=tuple(
            Instance(
                f"X{i + 1}",
                "block",
                "main",
                Point(D(i * 300), D(0)),
                primitive=False,
                contents="child",
            )
            for i in range(2)
        ),
        wires=tuple(
            Wire(
                (Point(D(i * 300 + x), D(0)), Point(D(i * 300 + x), D(-20))),
                name=f"{name}_{i + 1}",
                aliases=(Alias(f"ALIAS_{name}_{i + 1}", Point(D(i * 300 + x), D(-20))),),
            )
            for i in range(2)
            for x, name in ((0, "A"), (100, "B"))
        ),
    )
    return replace(
        schematic,
        pages=(top, child),
        symbols=(*schematic.symbols, block, _port_symbol()),
        scenes=(Scene("top", ("top",)), Scene("child", ("main",))),
        root="top",
        occurrence_overrides=tuple(
            OccurrenceOverride(
                ("top", f"X{i + 1}", "main", f"R1.{device}"),
                reference=f"R{i + 1}",
                pins=(
                    TerminalOccurrenceOverride("contact", number=number),
                    TerminalOccurrenceOverride("unused", number=other),
                )
                if i
                else (),
            )
            for i in range(2)
            for device, number, other in (("A", "2", "1"), ("B", "1", "2"))
        ),
    )


def _validate(path):
    return application.validate_project(path, application.Context(Resolver(())), portable=True)


class ProjectSourceTransformationTests(unittest.TestCase):
    def test_devices_reusing_one_unit_match_one_board_package(self):
        with temporary_directory() as root:
            schematic = _devices()
            flat = connectivity.compile(schematic).flat
            self.assertEqual(len(flat.no_connect), 2)
            self.assertEqual(
                {(n.names, tuple(p.number for p in n.pins)) for n in flat.nets},
                {(("ALIAS_NET_A", "NET_A"), ("1",)), (("ALIAS_NET_B", "NET_B"), ("2",))},
            )
            board = replace(
                component_board(root / "fixture"),
                logical=bm.BoardLogical(
                    (bm.Net("alias_net_a", ("R1.1",)), bm.Net("NET_B", ("R1.2",)))
                ),
            )
            path = write_project(root / "package", schematic, board)
            result = _validate(path)
            self.assertEqual(result.require("components"), 1)
            self.assertEqual(result.require("nets"), 2)

    def test_linked_hierarchy_aliases_and_no_connect_reconstruct_after_relocation(self):
        with temporary_directory() as root:
            schematic = _hierarchical_devices()
            board = replace(
                component_board(root / "fixture", count=2),
                logical=bm.BoardLogical(
                    (
                        bm.Net("ALIAS_A_1", ("R1.1",)),
                        bm.Net("B_1", ("R1.2",)),
                        bm.Net("A_2", ("R2.2",)),
                        bm.Net("alias_b_2", ("R2.1",)),
                    )
                ),
            )
            original = root / "original"
            project = write_project(original, schematic, board)
            sch_path = original / "schematic/design.toml"
            document = load(sch_path)
            symbols = tuple(table(s) for s in sequence(document.require("symbols")))
            document = document.with_field(
                "symbols",
                tuple(s.without("file").with_field("ref", s.require("file")) for s in symbols),
            )
            sch_path.write_text(dumps(document), encoding="utf-8")
            authored = {p.relative_to(original): p.read_bytes() for p in original.rglob("*.toml")}
            self.assertTrue(_validate(project).require("valid"))
            linked = engine.load(sch_path)
            self.assertEqual(
                {edge.relationship for edge in linked.snapshot.edges}, {"root", "file", "ref"}
            )
            self.assertEqual(
                authored,
                {p.relative_to(original): p.read_bytes() for p in original.rglob("*.toml")},
            )
            relocated = root / "relocated"
            for relative, content in authored.items():
                destination = relocated / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(content)
            original.rename(root / "unavailable")
            result = _validate(relocated / "project.toml")
            self.assertEqual(result.require("components"), 2)
            loaded_schematic = engine.load(relocated / "schematic/design.toml").value
            loaded_board = board_source.load(relocated / "board/board.toml").value
            self.assertEqual(loaded_schematic, schematic)
            self.assertEqual(len(connectivity.compile(loaded_schematic).flat.no_connect), 4)
            canonical = write_project(root / "canonical", loaded_schematic, loaded_board)
            canonical_schematic = engine.load(canonical.parent / "schematic/design.toml").value
            canonical_board = board_source.load(canonical.parent / "board/board.toml").value
            rewritten = write_project(root / "rewritten", canonical_schematic, canonical_board)
            self.assertEqual(
                {
                    p.relative_to(canonical.parent): p.read_bytes()
                    for p in canonical.parent.rglob("*.toml")
                },
                {
                    p.relative_to(rewritten.parent): p.read_bytes()
                    for p in rewritten.parent.rglob("*.toml")
                },
            )
            self.assertTrue(_validate(rewritten).require("valid"))

    def test_device_rename_requires_updating_instance_selectors(self):
        with temporary_directory() as root:
            schematic = _devices()
            board = replace(
                component_board(root / "fixture"),
                logical=bm.BoardLogical((bm.Net("NET_A", ("R1.1",)), bm.Net("NET_B", ("R1.2",)))),
            )
            project = write_project(root / "package", schematic, board)
            sch_path = project.parent / "schematic/design.toml"
            root_document = load(sch_path)
            symbol_ref = table(sequence(root_document.require("symbols"))[0])
            symbol_path = sch_path.parent / str(symbol_ref.require("file"))
            original = symbol_path.read_text(encoding="utf-8")
            self.assertIn('designator = "B"', original)
            symbol_path.write_text(
                original.replace('designator = "B"', 'designator = "RIGHT"'), encoding="utf-8"
            )
            with self.assertRaises(PlainEDAError) as caught:
                _validate(project)
            self.assertEqual(caught.exception.diagnostic.code, "INVALID_PHYSICAL_MAPPING")
            page_ref = table(sequence(root_document.require("pages"))[0])
            page_path = sch_path.parent / str(page_ref.require("file"))
            original = page_path.read_text(encoding="utf-8")
            self.assertIn('device = "B"', original)
            page_path.write_text(
                original.replace('device = "B"', 'device = "RIGHT"'), encoding="utf-8"
            )
            self.assertTrue(_validate(project).require("valid"))

    def test_conflicting_footprints_across_selected_devices_are_refused(self):
        with temporary_directory() as root:
            schematic = _devices()
            page = schematic.pages[0]
            other = replace(page.instances[1], properties=Table((("footprint", "R0603"),)))
            schematic = replace(
                schematic, pages=(replace(page, instances=(page.instances[0], other)),)
            )
            path = write_project(root / "package", schematic, component_board(root / "fixture"))
            with self.assertRaises(PlainEDAError) as caught:
                _validate(path)
            self.assertEqual(caught.exception.diagnostic.code, "PROJECT_FOOTPRINT_MISMATCH")

    def test_duplicate_selected_device_and_implicit_explicit_singleton_are_refused(self):
        with temporary_directory() as root:
            schematic = _devices()
            board = component_board(root / "fixture")
            page = schematic.pages[0]
            for singleton in (False, True):
                symbol = schematic.symbols[0]
                first = page.instances[0]
                if singleton:
                    symbol = replace(symbol, mappings=symbol.mappings[:1])
                    first = replace(first, device="")
                second = replace(page.instances[0], at=Point(D(200), D(0)))
                duplicate = replace(
                    schematic,
                    pages=(
                        replace(page, instances=(first,)),
                        Page("other", "Other", instances=(second,)),
                    ),
                    symbols=(symbol,),
                )
                path = write_project(root / str(singleton), duplicate, board)
                with self.assertRaises(PlainEDAError) as caught:
                    _validate(path)
                self.assertEqual(caught.exception.diagnostic.code, "PROJECT_COMPONENT_DUPLICATE")

    def test_device_net_swaps_alias_splits_and_missing_membership_are_refused(self):
        with temporary_directory() as root:
            board = component_board(root / "fixture")
            for index, nets in enumerate(
                (
                    (bm.Net("NET_A", ("R1.2",)), bm.Net("NET_B", ("R1.1",))),
                    (bm.Net("NET_A", ("R1.1",)), bm.Net("ALIAS_NET_A", ("R1.2",))),
                    (bm.Net("NET_A", ("R1.1",)),),
                )
            ):
                path = write_project(
                    root / str(index), _devices(), replace(board, logical=bm.BoardLogical(nets))
                )
                with self.assertRaises(PlainEDAError) as caught:
                    _validate(path)
                self.assertEqual(caught.exception.diagnostic.code, "PROJECT_CONNECTIVITY_MISMATCH")

    def test_explicit_no_connect_excludes_contacts_until_cleared(self):
        with temporary_directory() as root:
            schematic = _devices()
            page = schematic.pages[0]
            page = replace(
                page,
                wires=(
                    *page.wires,
                    *(
                        Wire((Point(D(x), D(0)), Point(D(x), D(20))), name=f"SPARE_{index}")
                        for index, x in enumerate((10, 110))
                    ),
                ),
            )
            schematic = replace(schematic, pages=(page,))
            board = replace(
                component_board(root / "fixture"),
                logical=bm.BoardLogical((bm.Net("NET_A", ("R1.1",)), bm.Net("NET_B", ("R1.2",)))),
            )
            path = write_project(root / "marked", schematic, board)
            self.assertTrue(_validate(path).require("valid"))
            cleared = replace(
                schematic,
                pages=(
                    replace(
                        page,
                        instances=tuple(
                            replace(instance, pins=(PinOverride("unused", no_connect=False),))
                            for instance in page.instances
                        ),
                    ),
                ),
            )
            path = write_project(root / "cleared", cleared, board)
            with self.assertRaises(PlainEDAError) as caught:
                _validate(path)
            self.assertEqual(caught.exception.diagnostic.code, "PROJECT_CONNECTIVITY_MISMATCH")

    def test_linked_symbol_conflicting_forms_and_dangling_ref_are_refused(self):
        with temporary_directory() as root:
            path = write_project(root / "package", _devices(), component_board(root / "fixture"))
            sch_path = path.parent / "schematic/design.toml"
            document = load(sch_path)
            symbol = table(sequence(document.require("symbols"))[0])
            for invalid, code in (
                (symbol.with_field("ref", symbol.require("file")), "INVALID_SOURCE"),
                (symbol.without("file").with_field("ref", "missing.toml"), "SOURCE_NOT_FOUND"),
            ):
                sch_path.write_text(
                    dumps(document.with_field("symbols", (invalid,))), encoding="utf-8"
                )
                with self.subTest(code=code), self.assertRaises(PlainEDAError) as caught:
                    _validate(path)
                self.assertEqual(caught.exception.diagnostic.code, code)


if __name__ == "__main__":
    unittest.main()
