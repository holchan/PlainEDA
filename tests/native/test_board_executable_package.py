"""Native Allegro verification for executable TOP REGULAR SHAPE package poses."""

import os
import shutil
import unittest
from collections import Counter
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

from plaineda.board import engine
from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.placement import component_pin_position
from plaineda.board.source import load, write_source
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Circle, Line, Point
from plaineda.core.geometry import Path as GeometryPath
from plaineda.core.transactions import content_digest
from plaineda.footprint.artwork import Kind
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.board import connections, flash
from plaineda.native.allegro.board.observation import observe
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.contacts import native_point, related
from plaineda.native.allegro.observation import Foreign
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_reader import read_units
from tests.unit.test_board_executable_package import (
    mixed_shape_flash_board,
    shape_package_board,
)

ROOT = Path(__file__).resolve().parents[2]


def native_test_root(name: str) -> Path:
    configured = os.environ.get("PLAINEDA_NATIVE_TEST_ROOT")
    parent = Path(configured) if configured else ROOT / ".plaineda/native-tests"
    root = parent / name / str(uuid4())
    root.mkdir(parents=True)
    return root


def _compiled_artifacts(directory: Path) -> list[Path]:
    return [
        path
        for path in directory.rglob("*")
        if path.is_file() and path.suffix.lower() in {".psm", ".pad", ".ssm", ".fsm"}
    ]


def _retire(source: Path, destination: Path) -> Path:
    src_resolved = source.resolve()
    dst_resolved = destination.resolve()
    if dst_resolved == src_resolved or dst_resolved.is_relative_to(src_resolved):
        raise ValueError(f"Retirement destination {dst_resolved} must be outside {src_resolved}.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(source), str(destination))
    return destination


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardExecutablePackageTests(unittest.TestCase):
    def _assert_definition_and_occurrences(
        self,
        observed_path: Path,
        obs_dir: Path,
        runtime: Runtime,
        expected_board: m.Board,
        expected_nets: dict[str, str],
    ) -> None:
        observed = observe(observed_path, obs_dir, runtime)
        units = read_units(observed)
        design = observed.object(observed.root)
        packages = [
            item
            for item in related(design.attributes.get("symdefs"), observed)
            if item.attributes.get("type") == "PACKAGE"
        ]
        self.assertEqual([p.attributes.get("name") for p in packages], ["PKG_SHAPE_MIXED"])
        pkg_pins = {
            pin.attributes.get("number"): pin
            for pin in related(packages[0].attributes.get("pins"), observed)
        }
        self.assertEqual(set(pkg_pins), {"1", "2"})
        for number, local_xy in (("1", Point(D("-0.5"), D(0))), ("2", Point(D("0.5"), D(0)))):
            self.assertEqual(native_point(pkg_pins[number].attributes.get("xy"), units), local_xy)
            self.assertIsNone(pkg_pins[number].attributes.get("net"))

        shapes = [
            item
            for item in related(design.attributes.get("symdefs"), observed)
            if item.attributes.get("type") == "SHAPE"
        ]
        self.assertEqual([s.attributes.get("name") for s in shapes], ["SHAPE_TOP_REG_MM4"])
        raw_props = shapes[0].properties
        assert isinstance(raw_props, tuple)
        shape_props = {
            row[0]: row[1]
            for row in raw_props
            if isinstance(row, tuple) and len(row) == 2 and isinstance(row[0], str)
        }
        self.assertIn("SHAPE_X_OFF", shape_props)
        self.assertIn("SHAPE_Y_OFF", shape_props)

        masters, recipes = flash.resources(observed)
        expected_offset = Point(D("0.25"), D("-0.15"))
        self.assertEqual(
            dict(masters.frames).get(masters.values[0].id),
            expected_offset,
        )
        fp = expected_board.footprints[0].footprint
        authored_sources = Sources.resolved(fp)
        authored_shape_pad = next(
            pad
            for recipe in authored_sources.padstacks
            if recipe.name == "PAD_SHAPE_REG"
            for pad in recipe.pads
            if (pad.selector, pad.category, pad.shape) == ("TOP", "REGULAR", "SHAPE")
        )
        observed_shape_recipe = next(
            recipe for recipe in recipes.padstacks if recipe.name == "PAD_SHAPE_REG"
        )
        observed_shape_pad = next(
            pad
            for pad in observed_shape_recipe.pads
            if (pad.selector, pad.category, pad.shape) == ("TOP", "REGULAR", "SHAPE")
        )
        self.assertEqual(authored_shape_pad.offset, expected_offset)
        self.assertEqual(observed_shape_pad.offset, authored_shape_pad.offset)

        occ_pins = connections.pins(observed)
        self.assertEqual(set(occ_pins), set(expected_nets))
        for selector, net_name in expected_nets.items():
            pin = occ_pins[selector]
            net_ref = pin.attributes.get("net")
            assert isinstance(net_ref, Foreign)
            actual_net = observed.object(net_ref.representation).attributes.get("name")
            self.assertEqual(actual_net, net_name)

        fp = expected_board.footprints[0].footprint
        source_pins = {pin.number: pin for pin in Sources.resolved(fp).pins}
        for comp in expected_board.placement.components:
            for number, source_pin in source_pins.items():
                expected_xy = component_pin_position(expected_board, comp, fp, source_pin)
                actual_xy = native_point(
                    occ_pins[f"{comp.refdes}.{number}"].attributes.get("xy"), units
                )
                self.assertEqual(actual_xy, expected_xy)

    def test_two_occurrences_top_90_normal_debug_and_relocated_g2(self):
        root = native_test_root("shape-two-occ-top90")
        print(f"SHAPE 2-occ TOP/90 evidence: {root}", flush=True)
        placements = (
            m.Component("R1", "PKG_SHAPE_MIXED", Point(D(20), D(20)), D(0), m.Side.TOP),
            m.Component("R2", "PKG_SHAPE_MIXED", Point(D(30), D(25)), D(90), m.Side.TOP),
        )
        nets = (
            m.Net("NET_A", ("R1.1",)),
            m.Net("NET_B", ("R1.2",)),
            m.Net("NET_C", ("R2.1",)),
            m.Net("NET_D", ("R2.2",)),
        )
        expected_nets = {
            "R1.1": "NET_A",
            "R1.2": "NET_B",
            "R2.1": "NET_C",
            "R2.2": "NET_D",
        }
        board = shape_package_board(root / "authored", placements, nets)
        src_path = write_source(board, root / "source/board.toml")
        self.assertEqual(_compiled_artifacts(src_path.parent), [])

        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        first_brd = engine.build(src_path, root / "g1/first.brd", root / "g1/state", port)
        first_hash = content_digest(first_brd)

        self._assert_definition_and_occurrences(
            first_brd, root / "g1/observe", runtime, board, expected_nets
        )

        normal_dir = root / "extract-normal"
        debug_dir = root / "extract-debug"
        engine.extract(first_brd, normal_dir, root / "extract-normal-state", port, mode="normal")
        engine.extract(first_brd, debug_dir, root / "extract-debug-state", port, mode="debug")
        self.assertEqual(content_digest(first_brd), first_hash)
        self.assertEqual(_compiled_artifacts(normal_dir), [])
        self.assertEqual(_compiled_artifacts(debug_dir), [])

        normal_loaded = load(normal_dir / "board.toml").value
        debug_loaded = load(debug_dir / "board.toml").value
        self.assertEqual(compare(normal_loaded, debug_loaded), ())
        self.assertEqual(compare(board, normal_loaded), ())

        relocated = root / "relocated-source"
        shutil.copytree(normal_dir, relocated)
        retired = root / "retired"
        _retire(root / "authored", retired / "authored")
        _retire(root / "source", retired / "source")
        retired_g1 = _retire(first_brd.parent, retired / "g1")
        self.assertFalse((root / "authored").exists())
        self.assertFalse((root / "source").exists())
        self.assertFalse(first_brd.exists())
        self.assertEqual(content_digest(retired_g1 / "first.brd"), first_hash)

        second_brd = engine.build(
            relocated / "board.toml", root / "g2/second.brd", root / "g2/state", port
        )
        self._assert_definition_and_occurrences(
            second_brd, root / "g2/observe", runtime, board, expected_nets
        )

    def _assert_mixed_shape_flash_observation(
        self,
        observed_path: Path,
        obs_dir: Path,
        runtime: Runtime,
        expected_board: m.Board,
        *,
        shape_name: str,
        flash_name: str,
    ) -> None:
        observed = observe(observed_path, obs_dir, runtime)
        units = read_units(observed)
        design = observed.object(observed.root)
        packages = [
            item
            for item in related(design.attributes.get("symdefs"), observed)
            if item.attributes.get("type") == "PACKAGE"
        ]
        self.assertEqual([p.attributes.get("name") for p in packages], ["R0402"])
        pkg_pins = {
            pin.attributes.get("number"): pin
            for pin in related(packages[0].attributes.get("pins"), observed)
        }
        self.assertEqual(set(pkg_pins), {"1", "2"})
        for number, x in (("1", D("-0.5")), ("2", D("0.5"))):
            self.assertIsNone(pkg_pins[number].attributes.get("net"))
            self.assertEqual(
                native_point(pkg_pins[number].attributes.get("xy"), units), Point(x, D(0))
            )

        masters, recipes = flash.resources(observed)
        expected_reg = Point(D("1.25"), D("-0.75"))
        frames = dict(masters.frames)
        by_role = {(item.kind, item.name): item for item in masters.values}
        self.assertEqual(set(by_role), {("SHAPE", shape_name), ("FLASH", flash_name)})
        shape_master = by_role[("SHAPE", shape_name)]
        flash_master = by_role[("FLASH", flash_name)]
        self.assertEqual(frames.get(shape_master.id), expected_reg)
        self.assertEqual(frames.get(flash_master.id), expected_reg)
        self.assertEqual(len(shape_master.artwork.entities), 1)
        shape_entity = shape_master.artwork.entities[0]
        self.assertEqual(shape_entity.kind, Kind.SHAPE)
        self.assertEqual(shape_entity.layer, "ETCH/TOP")
        self.assertTrue(shape_entity.filled)
        self.assertIsNone(shape_entity.owner)
        shape_geom = shape_entity.geometry
        assert isinstance(shape_geom, GeometryPath)
        self.assertTrue(shape_geom.closed)
        vertices = (
            Point(D("-0.25"), D("-1.75")), Point(D("2.75"), D("-1.75")),
            Point(D("2.75"), D("0.25")), Point(D("1.95"), D("0.25")),
            Point(D("1.95"), D("-0.35")), Point(D("0.55"), D("-0.35")),
            Point(D("0.55"), D("0.25")), Point(D("-0.25"), D("0.25")),
        )
        self.assertTrue(all(isinstance(segment, Line) for segment in shape_geom.segments))
        self.assertEqual(
            Counter(frozenset((line.start, line.end)) for line in shape_geom.segments),
            Counter(frozenset((point, vertices[(index + 1) % len(vertices)]))
                    for index, point in enumerate(vertices)),
        )
        self.assertEqual(len(flash_master.artwork.entities), 2)
        self.assertEqual(
            [e.kind for e in flash_master.artwork.entities], [Kind.SHAPE, Kind.VOID]
        )
        outer, void = flash_master.artwork.entities
        self.assertIsNone(outer.owner)
        self.assertEqual(outer.layer, "ETCH/TOP")
        self.assertEqual(void.layer, "ETCH/TOP")
        self.assertIs(void.owner, outer)
        self.assertEqual(void.parent, "")
        for entity, radius in ((outer, D(3)), (void, D(1))):
            geometry = entity.geometry
            assert isinstance(geometry, Circle)
            self.assertEqual(geometry.center, expected_reg)
            self.assertEqual(geometry.radius, radius)

        observed_pads = {
            (pad.selector, pad.category, pad.shape): pad
            for recipe in recipes.padstacks
            if recipe.name == "R0402_PAD"
            for pad in recipe.pads
        }
        self.assertEqual(observed_pads[("TOP", "REGULAR", "SHAPE")].offset, expected_reg)
        self.assertEqual(observed_pads[("TOP", "THERMAL", "FLASH")].offset, expected_reg)

        occ_pins = connections.pins(observed)
        expected_nets = {"R1.1": "NET_A", "R1.2": "NET_B"}
        self.assertEqual(set(occ_pins), set(expected_nets))
        for selector, x in (("R1.1", D("19.5")), ("R1.2", D("20.5"))):
            self.assertEqual(
                native_point(occ_pins[selector].attributes.get("xy"), units), Point(x, D(20))
            )
        for selector, net_name in expected_nets.items():
            net_ref = occ_pins[selector].attributes.get("net")
            assert isinstance(net_ref, Foreign)
            self.assertEqual(
                observed.object(net_ref.representation).attributes.get("name"), net_name
            )
        fp = expected_board.footprints[0].footprint
        source_pins = {pin.number: pin for pin in Sources.resolved(fp).pins}
        comp = expected_board.placement.components[0]
        for number, source_pin in source_pins.items():
            self.assertEqual(
                native_point(occ_pins[f"R1.{number}"].attributes.get("xy"), units),
                component_pin_position(expected_board, comp, fp, source_pin),
            )

    def _run_mixed_shape_flash_roundtrip(
        self, name: str, *, shape_name: str, flash_name: str
    ) -> None:
        root = native_test_root(name)
        print(f"Mixed SHAPE+FLASH evidence ({name}): {root}", flush=True)
        board = mixed_shape_flash_board(
            root / "authored", shape_name=shape_name, flash_name=flash_name
        )
        src_path = write_source(board, root / "source/board.toml")
        self.assertEqual(_compiled_artifacts(src_path.parent), [])

        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        first_brd = engine.build(src_path, root / "g1/first.brd", root / "g1/state", port)
        first_hash = content_digest(first_brd)
        self._assert_mixed_shape_flash_observation(
            first_brd,
            root / "g1/observe",
            runtime,
            board,
            shape_name=shape_name,
            flash_name=flash_name,
        )

        normal_dir = root / "extract-normal"
        debug_dir = root / "extract-debug"
        engine.extract(first_brd, normal_dir, root / "extract-normal-state", port, mode="normal")
        engine.extract(first_brd, debug_dir, root / "extract-debug-state", port, mode="debug")
        self.assertEqual(content_digest(first_brd), first_hash)
        self.assertEqual(_compiled_artifacts(normal_dir), [])
        self.assertEqual(_compiled_artifacts(debug_dir), [])

        normal_loaded = load(normal_dir / "board.toml").value
        debug_loaded = load(debug_dir / "board.toml").value
        self.assertEqual(compare(normal_loaded, debug_loaded), ())
        self.assertEqual(compare(board, normal_loaded), ())

        relocated = root / "relocated-source"
        shutil.copytree(normal_dir, relocated)
        retired = root / "retired"
        _retire(root / "authored", retired / "authored")
        _retire(root / "source", retired / "source")
        retired_g1 = _retire(first_brd.parent, retired / "g1")
        self.assertFalse((root / "authored").exists())
        self.assertFalse((root / "source").exists())
        self.assertFalse(first_brd.exists())
        self.assertEqual(content_digest(retired_g1 / "first.brd"), first_hash)

        second_brd = engine.build(
            relocated / "board.toml", root / "g2/second.brd", root / "g2/state", port
        )
        self._assert_mixed_shape_flash_observation(
            second_brd,
            root / "g2/observe",
            runtime,
            board,
            shape_name=shape_name,
            flash_name=flash_name,
        )

    def test_mixed_top_regular_shape_and_thermal_flash_distinct_names(self):
        self._run_mixed_shape_flash_roundtrip(
            "mixed-shape-flash-distinct",
            shape_name="SHAPE_TOP_REG_MM4",
            flash_name="PDM_FLASH",
        )

    def test_mixed_top_regular_shape_and_thermal_flash_same_basename(self):
        self._run_mixed_shape_flash_roundtrip(
            "mixed-shape-flash-same-basename",
            shape_name="PDM_COMMON",
            flash_name="PDM_COMMON",
        )

    def test_bottom_mirrored_pose_normal_and_relocated_g2_while_debug_refuses(self):
        root = native_test_root("shape-bottom-mirrored")
        print(f"SHAPE BOTTOM mirrored evidence: {root}", flush=True)
        placements = (
            m.Component("R1", "PKG_SHAPE_MIXED", Point(D(25), D(30)), D(0), m.Side.BOTTOM),
        )
        nets = (m.Net("NET_A", ("R1.1",)), m.Net("NET_B", ("R1.2",)))
        expected_nets = {"R1.1": "NET_A", "R1.2": "NET_B"}
        board = shape_package_board(root / "authored", placements, nets)
        src_path = write_source(board, root / "source/board.toml")
        self.assertEqual(_compiled_artifacts(src_path.parent), [])

        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        first_brd = engine.build(src_path, root / "g1/first.brd", root / "g1/state", port)
        first_hash = content_digest(first_brd)
        self._assert_definition_and_occurrences(
            first_brd, root / "g1/observe", runtime, board, expected_nets
        )

        with self.assertRaises(PlainEDAError) as caught:
            engine.extract(
                first_brd,
                root / "extract-debug",
                root / "extract-debug-state",
                port,
                mode="debug",
            )
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_DEBUG_PROFILE_UNSUPPORTED")

        normal_dir = root / "extract-normal"
        engine.extract(first_brd, normal_dir, root / "extract-normal-state", port, mode="normal")
        self.assertEqual(_compiled_artifacts(normal_dir), [])
        normal_loaded = load(normal_dir / "board.toml").value
        self.assertEqual(compare(board, normal_loaded), ())

        relocated = root / "relocated-source"
        shutil.copytree(normal_dir, relocated)
        retired = root / "retired"
        _retire(root / "authored", retired / "authored")
        _retire(root / "source", retired / "source")
        retired_g1 = _retire(first_brd.parent, retired / "g1")
        self.assertFalse((root / "authored").exists())
        self.assertFalse((root / "source").exists())
        self.assertFalse(first_brd.exists())
        self.assertEqual(content_digest(retired_g1 / "first.brd"), first_hash)

        second_brd = engine.build(
            relocated / "board.toml", root / "g2/second.brd", root / "g2/state", port
        )
        self._assert_definition_and_occurrences(
            second_brd, root / "g2/observe", runtime, board, expected_nets
        )


if __name__ == "__main__":
    unittest.main()
