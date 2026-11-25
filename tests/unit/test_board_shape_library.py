"""Focused Board library checks for shared embedded SHAPE resources."""

import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path as FilePath
from unittest.mock import patch

from plaineda.board import model as m
from plaineda.board.source import blank, from_data
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Artwork, Circle, Entity, Kind, Line, Path, Point
from plaineda.footprint.contacts import NamedFigure, Pad
from plaineda.footprint.masters import PadMaster, translate
from plaineda.footprint.package import Footprint
from plaineda.footprint.properties import Assignment, Definition
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.board import library
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.pad_masters import sources as master_sources
from tests.support import temporary_directory

SUFFIX = {"SHAPE": ".ssm", "FLASH": ".fsm"}
MIL2 = Units("mil", 2)


def _shape145_artwork(units: Units = MIL2, *, registered: bool = True) -> Artwork:
    pts = [
        Point(D("-72.5"), D("-30")),
        Point(D("72.5"), D("-30")),
        Point(D("72.5"), D("87")),
        Point(D("42.75"), D("87")),
        Point(D("42.75"), D("47")),
        Point(D("-42.75"), D("47")),
        Point(D("-42.75"), D("87")),
        Point(D("-72.5"), D("87")),
    ]
    segs = tuple(Line(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts)))
    geometry = Path(segs, True)
    if not registered:
        geometry = translate(geometry, Point(D(0), D("-28.5")))
    if units.name == "mm":
        scale = D("0.0254")
        if isinstance(geometry, Path):
            geometry = Path(
                tuple(
                    Line(
                        Point(s.start.x * scale, s.start.y * scale),
                        Point(s.end.x * scale, s.end.y * scale),
                    )
                    for s in geometry.segments
                    if isinstance(s, Line)
                ),
                True,
            )
    entity = Entity(
        EntityId("entity:shape145"),
        Kind.SHAPE,
        "ETCH/TOP",
        geometry,
        filled=True,
    )
    return Artwork("master:shape145", units, (entity,))


def _definition(
    root: FilePath,
    name: str,
    units: Units = MIL2,
    *,
    shape_name: str = "SHAPE145X117",
    registered: bool = True,
    declarations: tuple[Definition, ...] = (),
    assignments: tuple[Assignment, ...] = (),
    include_flash_same_name: bool = False,
) -> m.FootprintDefinition:
    base = master_sources(units)
    shape = PadMaster(shape_name, "SHAPE", _shape145_artwork(units, registered=registered))
    masters: tuple[PadMaster, ...] = (shape,)
    pads = (
        Pad(
            "TOP",
            "REGULAR",
            "SHAPE",
            D(0),
            D(0),
            Point(D(0), D("28.5") if units.name == "mil" else D("0.7239")),
            NamedFigure(shape_name),
        ),
    )
    if include_flash_same_name:
        flash = replace(base.masters[1], name=shape_name)
        masters = (shape, flash)
        pads = (
            *pads,
            replace(base.padstacks[0].pads[1], detail=NamedFigure(shape_name)),
        )
    recipe = replace(base.padstacks[0], name="PAD_" + name, pads=pads)
    source = replace(
        base,
        id=EntityId(name),
        name=name,
        padstacks=(recipe,),
        masters=masters,
        definitions=declarations,
        assignments=assignments,
    )
    footprint = source.write(root / name, root / "state")
    return m.FootprintDefinition(footprint.id, footprint)


def _board(*definitions: m.FootprintDefinition) -> m.Board:
    return replace(from_data(blank("SHAPE resources", "shape-resources")), footprints=definitions)


def _build(
    footprint: Footprint, output: FilePath, *args: object, **kwargs: str
) -> None:
    output.mkdir(parents=True)
    source = Sources.resolved(footprint)
    (output / (kwargs["native_name"] + ".psm")).write_bytes(footprint.id.value.encode())
    for recipe in source.padstacks:
        (output / (recipe.name + ".pad")).write_bytes(footprint.id.value.encode())
    for master in source.masters:
        (output / (master.name + SUFFIX[master.kind])).write_bytes(
            (footprint.id.value + ":" + master.name).encode()
        )


class BoardShapeLibraryTests(unittest.TestCase):
    def test_equal_shared_shape_uses_one_ssm_across_exact_units(self):
        with temporary_directory() as root:
            board = _board(
                _definition(root, "P1", MIL2),
                _definition(root, "P2", Units("mm", 5)),
            )
            with patch.object(library, "build_footprint", side_effect=_build):
                resources = library.resources(board, root / "native", Runtime(root, "Allegro_Test"))
            names = sorted(item.name.value for item in resources)
            self.assertEqual(
                names,
                ["P1.psm", "P2.psm", "PAD_P1.pad", "PAD_P2.pad", "SHAPE145X117.ssm"],
            )

    def test_unregistered_shape_counterexample_refuses_against_registered_shape(self):
        with temporary_directory() as root:
            board = _board(
                _definition(root, "P1", MIL2, registered=True),
                _definition(root, "P2", MIL2, registered=False),
            )
            with (
                patch.object(library, "build_footprint") as build,
                self.assertRaises(PlainEDAError) as caught,
            ):
                library.resources(board, root / "native", Runtime(root, "Allegro_Test"))
            build.assert_not_called()
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_NATIVE_COMPONENT")
            self.assertEqual(
                caught.exception.diagnostic.message, "Shared pad master source values differ."
            )

    def test_same_name_in_shape_and_flash_roles_coexist_without_collision(self):
        with temporary_directory() as root:
            board = _board(_definition(root, "P1", MIL2, include_flash_same_name=True))
            with patch.object(library, "build_footprint", side_effect=_build):
                resources = library.resources(board, root / "native", Runtime(root, "Allegro_Test"))
            self.assertEqual(
                sorted(item.name.value for item in resources),
                ["P1.psm", "PAD_P1.pad", "SHAPE145X117.fsm", "SHAPE145X117.ssm"],
            )

    def test_shared_shape_ignores_definition_ordering(self):
        def_a = Definition("PROP_A", "STRING", ("symbols",), False, "", None, None)
        def_b = Definition("PROP_B", "INTEGER", ("symbols",), False, "", None, None)
        key = "padmasters[name=SHAPE145X117,role=SHAPE]"
        assigns = (Assignment(key, "PROP_A", "x"), Assignment(key, "PROP_B", 2))
        with temporary_directory() as root:
            board = _board(
                _definition(root, "P1", MIL2, declarations=(def_a, def_b), assignments=assigns),
                _definition(root, "P2", MIL2, declarations=(def_b, def_a), assignments=assigns),
            )
            with patch.object(library, "build_footprint", side_effect=_build):
                resources = library.resources(board, root / "native", Runtime(root, "Allegro_Test"))
            self.assertEqual(
                [item.name.value for item in resources if item.name.value.endswith(".ssm")],
                ["SHAPE145X117.ssm"],
            )

    def test_void_bearing_shape_master_is_refused_by_padmaster_boundary(self):
        outer = Entity(
            EntityId("outer"),
            Kind.SHAPE,
            "ETCH/TOP",
            Circle(Point(D(0), D(0)), D("37.5")),
            filled=True,
        )
        assert outer.id is not None
        void = Entity(
            EntityId("void"),
            Kind.VOID,
            "ETCH/TOP",
            Circle(Point(D(0), D(0)), D(25)),
            parent=outer.id.value,
        )
        with self.assertRaises(PlainEDAError) as caught:
            PadMaster(
                "SHAPE75X50_TPFILMMASK",
                "SHAPE",
                Artwork("master:shape75x50", Units("mil", 1), (outer, void)),
            )
        self.assertEqual(caught.exception.diagnostic.code, "INVALID_MASTER_GEOMETRY")

    def test_footprint_semantic_state_sorts_pad_masters_canonically_without_weakening_diff(self):
        with temporary_directory() as root:
            base = master_sources(MIL2)
            shape = PadMaster("SHAPE_Z", "SHAPE", _shape145_artwork(MIL2))
            flash = replace(base.masters[1], name="FLASH_A")
            pads = (
                Pad(
                    "TOP",
                    "REGULAR",
                    "SHAPE",
                    D(0),
                    D(0),
                    Point(D(0), D("28.5")),
                    NamedFigure("SHAPE_Z"),
                ),
                replace(base.padstacks[0].pads[1], detail=NamedFigure("FLASH_A")),
            )
            recipe = replace(base.padstacks[0], pads=pads)
            fp_a = replace(base, masters=(shape, flash), padstacks=(recipe,)).write(
                root / "a", root / "state-a"
            )
            fp_b = replace(base, masters=(flash, shape), padstacks=(recipe,)).write(
                root / "b", root / "state-b"
            )
            self.assertEqual(fp_a.semantic_digest, fp_b.semantic_digest)
            altered_shape = PadMaster("SHAPE_Z", "SHAPE", _shape145_artwork(MIL2, registered=False))
            fp_c = replace(base, masters=(altered_shape, flash), padstacks=(recipe,)).write(
                root / "c", root / "state-c"
            )
            self.assertNotEqual(fp_a.semantic_digest, fp_c.semantic_digest)


if __name__ == "__main__":
    unittest.main()
