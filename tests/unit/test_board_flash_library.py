"""Focused Board library checks for shared thermal FLASH resources."""

import unittest
from dataclasses import replace
from decimal import Decimal as D
from unittest.mock import patch

from plaineda.board import model as m
from plaineda.board.source import blank, from_data
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import freeze, table
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Artwork, Circle, Entity, Kind, Point
from plaineda.footprint.masters import PadMaster
from plaineda.footprint.properties import Assignment, Definition
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.board import library
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.pad_masters import sources as master_sources
from tests.support import temporary_directory

SUFFIX = {"SHAPE": ".ssm", "FLASH": ".fsm"}
DEFAULT_UNITS = Units("mm", 4)


def _artwork(
    units: Units,
    *,
    flash_name: str = "PDM_FLASH",
    radius: D | None = None,
    include_void: bool = True,
    properties=None,
    duplicate_root: bool = False,
) -> tuple[PadMaster, PadMaster]:
    outer_radius, hole_radius = {
        "mm": (D("2.54"), D("1.27")),
        "mil": (D(100), D(50)),
        "in": (D("0.1"), D("0.05")),
        "um": (D(2540), D(1270)),
    }[units.name]
    selected = outer_radius if radius is None else radius
    center = Point(D(0), D(0))
    shape = PadMaster(
        "PDM_SHAPE",
        "SHAPE",
        Artwork(
            "master:shape",
            units,
            (
                Entity(
                    EntityId("shape"),
                    Kind.SHAPE,
                    "ETCH/TOP",
                    Circle(center, outer_radius),
                    filled=True,
                ),
            ),
        ),
    )
    outer = Entity(
        EntityId("flash"),
        Kind.SHAPE,
        "ETCH/TOP",
        Circle(center, selected),
        filled=True,
        properties=table(freeze(properties or {})),
    )
    entities: tuple[Entity, ...] = (outer,)
    if include_void:
        entities += (
            Entity(
                EntityId("void"),
                Kind.VOID,
                "ETCH/TOP",
                Circle(center, hole_radius),
                parent=outer.id.value,
            ),
        )
    if duplicate_root:
        copy = replace(outer, id=EntityId("flash-copy"))
        entities += (copy,)
        if include_void:
            entities += (
                Entity(
                    EntityId("void-copy"),
                    Kind.VOID,
                    "ETCH/TOP",
                    Circle(center, hole_radius),
                    owner=copy,
                ),
            )
    flash = PadMaster(flash_name, "FLASH", Artwork("master:flash", units, entities))
    return shape, flash


def _definition(
    root,
    name: str,
    units: Units = DEFAULT_UNITS,
    *,
    flash_name: str = "PDM_FLASH",
    radius: D | None = None,
    include_void: bool = True,
    properties=None,
    duplicate_root: bool = False,
    declarations: tuple[Definition, ...] | None = None,
    master_value: int | None = None,
) -> m.FootprintDefinition:
    base = master_sources(units)
    shape, flash = _artwork(
        units,
        flash_name=flash_name,
        radius=radius,
        include_void=include_void,
        properties=properties,
        duplicate_root=duplicate_root,
    )
    recipe = replace(base.padstacks[0], name="PAD_" + name)
    if declarations is None:
        declarations = tuple(
            Definition(key, "STRING", ("shapes",), False, "", None, None)
            for key in (properties or {})
        )
    assignments = (
        (Assignment(flash.source_key, "REVIEW", master_value),) if master_value is not None else ()
    )
    source = replace(
        base,
        id=EntityId(name),
        name=name,
        padstacks=(recipe,),
        masters=(shape, flash),
        definitions=declarations,
        assignments=assignments,
    )
    footprint = source.write(root / name, root / "state")
    return m.FootprintDefinition(footprint.id, footprint)


def _board(*definitions: m.FootprintDefinition) -> m.Board:
    return replace(from_data(blank("FLASH resources", "flash-resources")), footprints=definitions)


def _build(footprint, output, *args, **kwargs):
    output.mkdir(parents=True)
    source = Sources.resolved(footprint)
    (output / (kwargs["native_name"] + ".psm")).write_bytes(footprint.id.value.encode())
    for recipe in source.padstacks:
        (output / (recipe.name + ".pad")).write_bytes(footprint.id.value.encode())
    for master in source.masters:
        (output / (master.name + SUFFIX[master.kind])).write_bytes(
            (footprint.id.value + ":" + master.name).encode()
        )


class BoardFlashLibraryTests(unittest.TestCase):
    def test_equal_shared_flash_uses_one_fsm_even_with_different_bytes(self):
        with temporary_directory() as root:
            board = _board(_definition(root, "P1"), _definition(root, "P2"))
            with patch.object(library, "build_footprint", side_effect=_build):
                resources = library.resources(board, root / "native", Runtime(root, "Allegro_Test"))
            names = sorted(item.name.value for item in resources)
            self.assertEqual(
                names,
                [
                    "P1.psm",
                    "P2.psm",
                    "PAD_P1.pad",
                    "PAD_P2.pad",
                    "PDM_FLASH.fsm",
                    "PDM_SHAPE.ssm",
                ],
            )
            self.assertNotEqual(
                (root / "native/P1/library/PDM_FLASH.fsm").read_bytes(),
                (root / "native/P2/library/PDM_FLASH.fsm").read_bytes(),
            )

    def test_equal_shared_flash_across_mm_and_mil_is_unit_normalized(self):
        with temporary_directory() as root:
            for first, second in (
                (Units("mm", 2), Units("mil", 6)),
                (Units("mil", 6), Units("mm", 2)),
            ):
                case_root = root / first.name
                board = _board(
                    _definition(case_root, "P1", first),
                    _definition(case_root, "P2", second),
                )
                with (
                    self.subTest(first=first),
                    patch.object(library, "build_footprint", side_effect=_build),
                ):
                    resources = library.resources(
                        board, case_root / "native", Runtime(root, "Allegro_Test")
                    )
                self.assertEqual(
                    [item.name.value for item in resources if item.name.value.endswith(".fsm")],
                    ["PDM_FLASH.fsm"],
                )

    def test_conflicting_flash_geometry_void_property_and_spelling_refuse_before_build(self):
        with temporary_directory() as root:
            cases = (
                ("geometry", {"radius": D(3)}),
                ("void", {"include_void": False}),
                ("property", {"properties": {"REVIEW": "visible"}}),
                ("spelling", {"flash_name": "pdm_flash"}),
            )
            for label, options in cases:
                case_root = root / label
                board = _board(
                    _definition(case_root, "P1"),
                    _definition(case_root, "P2", **options),
                )
                with (
                    self.subTest(label=label),
                    patch.object(library, "build_footprint") as build,
                    self.assertRaises(PlainEDAError) as caught,
                ):
                    library.resources(
                        board,
                        root / ("native-" + label),
                        Runtime(root, "Allegro_Test"),
                    )
                build.assert_not_called()
                self.assertEqual(
                    caught.exception.diagnostic.code,
                    "BOARD_UNSUPPORTED_NATIVE_COMPONENT",
                )

    def test_fine_grid_geometry_cannot_alias_coarse_grid(self):
        with temporary_directory() as root:
            for units, radius in (
                (Units("mm", 6), D("2.540001")),
                (Units("mil", 6), D("100.000001")),
            ):
                case_root = root / units.name
                board = _board(
                    _definition(case_root, "P1", Units("mm", 2)),
                    _definition(case_root, "P2", units, radius=radius),
                )
                with (
                    self.subTest(units=units),
                    patch.object(library, "build_footprint") as build,
                    self.assertRaises(PlainEDAError) as caught,
                ):
                    library.resources(board, case_root / "native", Runtime(root, "Allegro_Test"))
                build.assert_not_called()
                self.assertEqual(
                    caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_NATIVE_COMPONENT"
                )

    def test_equal_visible_property_values_on_different_owners_refuse(self):
        declaration = Definition("REVIEW", "INTEGER", ("symdefs", "shapes"), False, "", None, None)
        with temporary_directory() as root:
            board = _board(
                _definition(root, "P1", declarations=(declaration,), master_value=1),
                _definition(root, "P2", declarations=(declaration,), properties={"REVIEW": 1}),
            )
            with (
                patch.object(library, "build_footprint") as build,
                self.assertRaises(PlainEDAError),
            ):
                library.resources(board, root / "native", Runtime(root, "Allegro_Test"))
            build.assert_not_called()

    def test_master_property_dictionaries_and_assignments_compare_before_build(self):
        original = Definition("REVIEW", "INTEGER", ("symdefs",), False, "", None, None)
        cases = (
            ("type", replace(original, data_type="REAL"), 1),
            ("units", replace(original, units="mm"), 1),
            ("ownership", replace(original, objects=("symdefs", "shapes")), 1),
            ("visibility", replace(original, hidden=True), 1),
            ("assignment", original, 2),
            ("missing-assignment", original, None),
        )
        with temporary_directory() as root:
            for label, declaration, value in cases:
                case_root = root / label
                board = _board(
                    _definition(case_root, "P1", declarations=(original,), master_value=1),
                    _definition(case_root, "P2", declarations=(declaration,), master_value=value),
                )
                with (
                    self.subTest(label=label),
                    patch.object(library, "build_footprint") as build,
                    self.assertRaises(PlainEDAError) as caught,
                ):
                    library.resources(board, case_root / "native", Runtime(root, "Allegro_Test"))
                build.assert_not_called()
                self.assertEqual(
                    caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_NATIVE_COMPONENT"
                )

    def test_equal_entity_values_with_different_declarations_refuse(self):
        original = Definition("REVIEW", "INTEGER", ("shapes",), False, "", None, None)
        with temporary_directory() as root:
            board = _board(
                _definition(root, "P1", properties={"REVIEW": 1}, declarations=(original,)),
                _definition(
                    root,
                    "P2",
                    properties={"REVIEW": 1},
                    declarations=(replace(original, data_type="REAL"),),
                ),
            )
            with (
                patch.object(library, "build_footprint") as build,
                self.assertRaises(PlainEDAError),
            ):
                library.resources(board, root / "native", Runtime(root, "Allegro_Test"))
            build.assert_not_called()

    def test_geometry_multiplicity_with_and_without_voids_is_preserved(self):
        with temporary_directory() as root:
            for include_void in (False, True):
                case_root = root / str(include_void)
                single = _definition(case_root, "P1", include_void=include_void)
                doubled = _definition(
                    case_root, "P2", include_void=include_void, duplicate_root=True
                )
                flash = next(item for item in doubled.footprint.masters if item.kind == "FLASH")
                self.assertEqual(sum(item.owner is None for item in flash.artwork.entities), 2)
                self.assertEqual(len(flash.artwork.entities), 4 if include_void else 2)
                with (
                    self.subTest(include_void=include_void),
                    patch.object(library, "build_footprint") as build,
                    self.assertRaises(PlainEDAError),
                ):
                    library.resources(
                        _board(single, doubled), case_root / "native", Runtime(root, "Allegro_Test")
                    )
                build.assert_not_called()

    def test_equal_owned_properties_and_repeated_geometry_reuse_master(self):
        declaration = Definition("REVIEW", "INTEGER", ("symdefs",), False, "", None, None)
        with temporary_directory() as root:
            board = _board(
                *(
                    _definition(
                        root, name, duplicate_root=True, declarations=(declaration,), master_value=1
                    )
                    for name in ("P1", "P2")
                )
            )
            with patch.object(library, "build_footprint", side_effect=_build):
                resources = library.resources(board, root / "native", Runtime(root, "Allegro_Test"))
            self.assertEqual(sum(item.name.value.endswith(".fsm") for item in resources), 1)

    def test_equal_masters_ignore_an_unrelated_package_declaration(self):
        owned = Definition("REVIEW", "INTEGER", ("symdefs",), False, "", None, None)
        unrelated = Definition("PACKAGE_NOTE", "STRING", ("shapes",), False, "", None, None)
        with temporary_directory() as root:
            board = _board(
                _definition(root, "P1", declarations=(owned,), master_value=1),
                _definition(root, "P2", declarations=(owned, unrelated), master_value=1),
            )
            with patch.object(library, "build_footprint", side_effect=_build) as build:
                resources = library.resources(board, root / "native", Runtime(root, "Allegro_Test"))
            self.assertEqual(build.call_count, 2)
            self.assertEqual(sum(item.name.value.endswith(".fsm") for item in resources), 1)
            self.assertEqual(sum(item.name.value.endswith(".ssm") for item in resources), 1)

    def test_used_master_declaration_conflict_refuses_before_build(self):
        owned = Definition("REVIEW", "INTEGER", ("symdefs",), False, "", None, None)
        with temporary_directory() as root:
            board = _board(
                _definition(root, "P1", declarations=(owned,), master_value=1),
                _definition(
                    root, "P2", declarations=(replace(owned, data_type="REAL"),), master_value=1
                ),
            )
            with (
                patch.object(library, "build_footprint") as build,
                self.assertRaises(PlainEDAError) as caught,
            ):
                library.resources(board, root / "native", Runtime(root, "Allegro_Test"))
            build.assert_not_called()
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_NATIVE_COMPONENT")

    def test_missing_fsm_and_unexpected_inventory_fail_explicitly(self):
        with temporary_directory() as root:
            board = _board(_definition(root, "P1"))

            def missing(footprint, output, *args, **kwargs):
                _build(footprint, output, *args, **kwargs)
                (output / "PDM_FLASH.fsm").unlink()

            def unexpected(footprint, output, *args, **kwargs):
                _build(footprint, output, *args, **kwargs)
                (output / "UNDECLARED.fsm").write_bytes(b"extra")

            for label, build in (("missing", missing), ("unexpected", unexpected)):
                with (
                    self.subTest(label=label),
                    patch.object(library, "build_footprint", side_effect=build),
                    self.assertRaises(PlainEDAError) as caught,
                ):
                    library.resources(
                        board, root / ("native-" + label), Runtime(root, "Allegro_Test")
                    )
                self.assertEqual(caught.exception.diagnostic.code, "NATIVE_RESOURCE_COLLISION")


if __name__ == "__main__":
    unittest.main()
