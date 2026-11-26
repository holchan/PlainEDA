"""Opt-in normal-mode TOP180 SHAPE proof with a literal native oracle."""

import os
import shutil
import unittest
from decimal import Decimal as D

from plaineda.board import engine
from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.source import load, write_source
from plaineda.core.geometry import Point
from plaineda.core.transactions import content_digest
from plaineda.native.allegro.board.observation import observe
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.observation import Foreign
from plaineda.native.allegro.runtime import Runtime
from tests.native.test_board_executable_package import (
    _retire,
    native_test_root,
)
from tests.unit.test_board_executable_package import shape_package_board


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def require_xy(actual, expected):
    require(isinstance(actual, tuple) and len(actual) == 2, f"Invalid native xy: {actual}")
    require(all(isinstance(x, D) for x in actual), "Native coordinates must be Decimal.")
    require(
        all(abs(a - D(b)) <= D("1e-12") for a, b in zip(actual, expected, strict=True)),
        f"Independent coordinate mismatch: {actual} != {expected}",
    )


def independent_facts(
    observed,
    *,
    rotation=D(180),
    pin_coordinates=(("20.5", "20"), ("19.5", "20")),
):
    """Literal native oracle; shares the production observer/exporter, not pose logic."""
    design = observed.object(observed.root)
    symdefs = related(design.attributes.get("symdefs"), observed)
    packages = [x for x in symdefs if x.attributes.get("type") == "PACKAGE"]
    masters = [x for x in symdefs if x.attributes.get("type") in {"SHAPE", "FLASH"}]
    require(
        len(packages) == 1 and packages[0].attributes.get("name") == "PKG_SHAPE_MIXED",
        "Package inventory differs.",
    )
    require(
        len(masters) == 1
        and masters[0].attributes.get("name") == "SHAPE_TOP_REG_MM4"
        and masters[0].attributes.get("type") == "SHAPE",
        "Named-master inventory differs.",
    )
    package = packages[0]
    package_pins = {
        p.attributes.get("number"): p for p in related(package.attributes.get("pins"), observed)
    }
    require(set(package_pins) == {"1", "2"}, "Package physical terminals differ.")
    for number, xy in [("1", ("-.5", "0")), ("2", (".5", "0"))]:
        require_xy(package_pins[number].attributes.get("xy"), xy)
        require(
            package_pins[number].attributes.get("net") is None, "Logical Net leaked into master."
        )

    instances = related(design.attributes.get("components"), observed)
    require(
        len(instances) == 1 and instances[0].attributes.get("name") == "R1", "Occurrence differs."
    )
    symbol_ref = instances[0].attributes.get("symbol")
    require(isinstance(symbol_ref, Foreign), "Placed symbol missing.")
    symbol = observed.object(symbol_ref.representation)
    for field, value in [
        ("name", "PKG_SHAPE_MIXED"),
        ("rotation", rotation),
        ("layer", "TOP"),
        ("mirrorType", "NO"),
        ("isMirrored", None),
    ]:
        require(symbol.attributes.get(field) == value, f"Native pose field differs: {field}")
    require(
        symbol.attributes.get("definition") == Foreign(package.locator), "Package binding differs."
    )
    require_xy(symbol.attributes.get("xy"), ("20", "20"))
    props = dict(symbol.properties or ())
    require(not props.get("FIXED"), "Unexpected native fixed state.")
    physical = {
        p.attributes.get("number"): p for p in related(symbol.attributes.get("pins"), observed)
    }
    require(set(physical) == {"1", "2"}, "Occurrence physical terminals differ.")
    pin_facts = {}
    for number, xy, net_name, recipe in [
        ("1", pin_coordinates[0], "NET_A", "PAD_SHAPE_REG"),
        ("2", pin_coordinates[1], "NET_B", "R0402_PAD"),
    ]:
        pin = physical[number]
        require_xy(pin.attributes.get("xy"), xy)
        require(pin.attributes.get("name") == recipe, "Physical pin recipe binding differs.")
        require(
            pin.attributes.get("isExploded") in {None, False}, "Unexpected occurrence-local recipe."
        )
        ref = pin.attributes.get("net")
        require(isinstance(ref, Foreign), "Physical pin Net missing.")
        require(
            observed.object(ref.representation).attributes.get("name") == net_name,
            "Pin Net differs.",
        )
        pin_facts["R1." + number] = {"xy": xy, "net": net_name, "recipe": recipe}
    require(
        {n.attributes.get("name") for n in related(design.attributes.get("nets"), observed)}
        == {"NET_A", "NET_B"},
        "Net inventory differs.",
    )

    master = masters[0]
    props = dict(master.properties or ())
    for key, value in [("SHAPE_X_OFF", D(".25")), ("SHAPE_Y_OFF", D("-.15"))]:
        fields = props.get(key, "").split()
        require(
            len(fields) == 2 and fields[1] == "MILLIMETERS" and D(fields[0]) == value,
            f"Master registration differs: {key}",
        )
    children = related(master.attributes.get("children"), observed)
    require(len(children) == 1, "Master must have one filled boundary.")
    boundary = children[0]
    require(
        boundary.attributes.get("fill") is True and boundary.attributes.get("layer") == "ETCH/TOP",
        "SHAPE fill or conductor differs.",
    )
    require(not related(boundary.attributes.get("voids"), observed), "Unexpected SHAPE void.")
    segments = related(boundary.attributes.get("segments"), observed)
    require(
        len(segments) == 4 and boundary.attributes.get("nSegs") == 4, "Master edge count differs."
    )
    vertices = [("-0.35", "-0.25"), ("0.35", "-0.25"), ("0.35", "0.25"), ("-0.35", "0.25")]
    remaining = [(vertices[i], vertices[(i + 1) % 4]) for i in range(4)]
    for segment in segments:
        require(
            segment.attributes.get("objType") == "line" and segment.attributes.get("width") == D(0),
            "Master must retain plain zero-width lines.",
        )
        points = segment.attributes.get("startEnd")
        require(isinstance(points, tuple) and len(points) == 2, "Native edge endpoints missing.")
        found = None
        for index, (a, b) in enumerate(remaining):
            try:
                require_xy(points[0], a)
                require_xy(points[1], b)
            except AssertionError:
                try:
                    require_xy(points[0], b)
                    require_xy(points[1], a)
                except AssertionError:
                    continue
            found = index
            break
        require(found is not None, "Independent SHAPE master edge mismatch.")
        remaining.pop(found)
    stacks = {
        p.attributes.get("name"): p for p in related(design.attributes.get("padstacks"), observed)
    }
    require(set(stacks) == {"PAD_SHAPE_REG", "R0402_PAD"}, "Recipe inventory differs.")
    stack = stacks["PAD_SHAPE_REG"]
    pads = [
        p
        for p in related(stack.attributes.get("pads"), observed)
        if p.attributes.get("layer") == "ETCH/TOP" and p.attributes.get("type") == "REGULAR"
    ]
    require(len(pads) == 1, "TOP REGULAR recipe pad is missing or ambiguous.")
    pad = pads[0]
    require(
        pad.attributes.get("figureName") == "SHAPE"
        and pad.attributes.get("name") == "SHAPE_TOP_REG_MM4",
        "Named SHAPE recipe link differs.",
    )
    require_xy(pad.attributes.get("offset"), (".25", "-.15"))
    geometry = dict(observed.inventory).get("board-pad-geometry:" + pad.locator)
    require(isinstance(geometry, tuple) and len(geometry) == 1, "Effective pad path missing.")
    _, (width, path_segments) = geometry[0]
    require(width == D(0) and len(path_segments) == 5, "Effective SHAPE path differs.")
    expected_path = [
        ("-0.10", "-0.40"),
        ("0.60", "-0.40"),
        ("0.60", "0.10"),
        ("-0.10", "0.10"),
        ("-0.10", "-0.40"),
    ]
    actual_points = []
    for xy, center, clockwise, width in path_segments:
        require(
            center is None and clockwise is None and width == D(0),
            "Unexpected effective pad curve.",
        )
        actual_points.append(xy)

    # Compare an undirected edge multiset: Allegro may reverse boundary traversal.
    def edges(points):
        return sorted(
            tuple(
                sorted(
                    (
                        (D(a[0]), D(a[1])),
                        (D(b[0]), D(b[1])),
                    )
                )
            )
            for a, b in zip(points[:-1], points[1:], strict=True)
        )

    for actual_edge, expected_edge in zip(edges(actual_points), edges(expected_path), strict=True):
        for actual, expected in zip(actual_edge, expected_edge, strict=True):
            require_xy(actual, expected)
    return {
        "pose": f"TOP/{rotation}",
        "origin": ["20", "20"],
        "pins": pin_facts,
        "package_pins_netless": True,
        "master": "SHAPE_TOP_REG_MM4",
        "registration_mm": [".25", "-.15"],
        "master_edges": 4,
        "master_voids": 0,
    }


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardTop180Tests(unittest.TestCase):
    rotation = D(180)
    pin_coordinates = (("20.5", "20"), ("19.5", "20"))
    evidence_name = "shape-top180"

    def native_facts(self, observed):
        return independent_facts(
            observed, rotation=self.rotation, pin_coordinates=self.pin_coordinates
        )

    def test_top_180_normal_and_source_only_relocated_generation_two(self):
        root = native_test_root(self.evidence_name)
        print(f"SHAPE TOP{self.rotation} evidence: {root}", flush=True)
        board = shape_package_board(
            root / "authored",
            (m.Component("R1", "PKG_SHAPE_MIXED", Point(D(20), D(20)), self.rotation, m.Side.TOP),),
            (m.Net("NET_A", ("R1.1",)), m.Net("NET_B", ("R1.2",))),
        )
        source = write_source(board, root / "source/board.toml")
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "g1/first.brd", root / "g1/state", port)
        first_hash = content_digest(first)
        facts = self.native_facts(observe(first, root / "g1/reopen", runtime))
        extracted = engine.extract(
            first, root / "extracted", root / "extract-state", port, mode="normal"
        )
        self.assertEqual(compare(board, load(extracted).value), ())
        self.assertEqual(content_digest(first), first_hash)
        relocated = root / "relocated"
        shutil.copytree(extracted.parent, relocated)
        self.assertTrue(all(p.suffix == ".toml" for p in relocated.rglob("*") if p.is_file()))
        source_hash = content_digest(relocated)
        retired = root / "retired"
        for name in ("authored", "source", "g1", "extracted", "extract-state"):
            _retire(root / name, retired / name)
            self.assertFalse((root / name).exists())
        self.assertEqual(content_digest(retired / "g1/first.brd"), first_hash)
        second = engine.build(
            relocated / "board.toml", root / "g2/second.brd", root / "g2/state", port
        )
        second_hash = content_digest(second)
        self.assertEqual(facts, self.native_facts(observe(second, root / "g2/reopen", runtime)))
        final = engine.extract(
            second, root / "final", root / "final-state", port, mode="normal"
        )
        self.assertEqual(compare(load(relocated / "board.toml").value, load(final).value), ())
        self.assertEqual(content_digest(second), second_hash)
        self.assertEqual(content_digest(relocated), source_hash)


if __name__ == "__main__":
    unittest.main()
