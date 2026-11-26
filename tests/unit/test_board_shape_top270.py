"""Synthetic TOP270 oracle controls; these checks never discover or run CAD."""

import shutil
import unittest
from dataclasses import replace
from decimal import Decimal as D
from unittest.mock import patch

from plaineda.board.comparison import compare
from plaineda.board.source import load
from plaineda.native.allegro.board.port import preflight
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from plaineda.native.allegro.runtime import Runtime
from tests.native import test_board_shape_top180 as top180
from tests.native import test_board_shape_top270 as top270
from tests.support import temporary_directory


def raw_fixture():
    def refs(*names):
        return tuple(Foreign(name) for name in names)

    def point(x, y):
        return D(x), D(y)

    def obj(key, **fields):
        return NativeObject(
            key, Fields(tuple({"isExploded": None, "voids": None, **fields}.items())), None
        )

    vertices = [
        point("-.35", "-.25"),
        point(".35", "-.25"),
        point(".35", ".25"),
        point("-.35", ".25"),
    ]
    path = [
        point("-.1", "-.4"),
        point(".6", "-.4"),
        point(".6", ".1"),
        point("-.1", ".1"),
        point("-.1", "-.4"),
    ]
    objects = [
        obj(
            "design",
            symdefs=refs("pkg", "master"),
            components=refs("comp"),
            nets=refs("net_a", "net_b"),
            padstacks=refs("shape_stack", "scalar_stack"),
        ),
        obj("pkg", name="PKG_SHAPE_MIXED", type="PACKAGE", pins=refs("p1", "p2")),
        obj("p1", number="1", xy=point("-.5", "0"), net=None),
        obj("p2", number="2", xy=point(".5", "0"), net=None),
        obj("comp", name="R1", symbol=Foreign("symbol")),
        obj(
            "symbol",
            name="PKG_SHAPE_MIXED",
            rotation=D(270),
            layer="TOP",
            mirrorType="NO",
            isMirrored=None,
            definition=Foreign("pkg"),
            xy=point("20", "20"),
            pins=refs("physical1", "physical2"),
        ),
        obj(
            "physical1",
            number="1",
            name="PAD_SHAPE_REG",
            xy=point("20", "20.5"),
            net=Foreign("net_a"),
        ),
        obj(
            "physical2", number="2", name="R0402_PAD", xy=point("20", "19.5"), net=Foreign("net_b")
        ),
        obj("net_a", name="NET_A"),
        obj("net_b", name="NET_B"),
        NativeObject(
            "master",
            Fields(
                (("name", "SHAPE_TOP_REG_MM4"), ("type", "SHAPE"), ("children", refs("boundary")))
            ),
            (("SHAPE_X_OFF", "0.250000 MILLIMETERS"), ("SHAPE_Y_OFF", "-0.150000 MILLIMETERS")),
        ),
        obj(
            "boundary", fill=True, layer="ETCH/TOP", nSegs=4, segments=refs("e0", "e1", "e2", "e3")
        ),
        obj("shape_stack", name="PAD_SHAPE_REG", pads=refs("pad")),
        obj("scalar_stack", name="R0402_PAD"),
        obj(
            "pad",
            layer="ETCH/TOP",
            type="REGULAR",
            figureName="SHAPE",
            name="SHAPE_TOP_REG_MM4",
            offset=point(".25", "-.15"),
        ),
    ]
    for index in range(4):
        objects.append(
            obj(
                "e" + str(index),
                objType="line",
                width=D(0),
                startEnd=(vertices[index], vertices[(index + 1) % 4]),
            )
        )
    geometry = ((Foreign("path"), (D(0), tuple((xy, None, None, D(0)) for xy in path))),)
    return Observation(
        "design",
        ("BOARD", "BOARD"),
        tuple(objects),
        (),
        (),
        (("board-pad-geometry:pad", geometry),),
    )


def changed(observed, key, **fields):
    original = observed.object(key)
    values = dict(original.attributes.entries)
    values.update(fields)
    replacement = replace(original, attributes=Fields(tuple(values.items())))
    return replace(
        observed, objects=tuple(replacement if x.locator == key else x for x in observed.objects)
    )


class Top270OracleTests(unittest.TestCase):
    def oracle(self, observed):
        return top270.NativeBoardTop270Tests().native_facts(observed)

    def test_literal_expected_facts_and_default_top180_are_distinct(self):
        observed = raw_fixture()
        facts = self.oracle(observed)
        self.assertEqual(facts["pose"], "TOP/270")
        self.assertEqual(facts["pins"]["R1.1"]["xy"], ("20", "20.5"))
        with self.assertRaises(AssertionError):
            top180.independent_facts(observed)
        observed = changed(observed, "symbol", rotation=D(180))
        observed = changed(observed, "physical1", xy=(D("20.5"), D(20)))
        observed = changed(observed, "physical2", xy=(D("19.5"), D(20)))
        self.assertEqual(top180.independent_facts(observed)["pose"], "TOP/180")

    def test_oracle_rejects_physical_logical_and_master_corruption(self):
        observed = raw_fixture()
        variations = [
            ("physical1", {"xy": (D("19.5"), D(20))}),
            ("physical1", {"net": Foreign("net_b")}),
            ("physical1", {"name": "R0402_PAD"}),
            ("p1", {"net": Foreign("net_a")}),
            ("symbol", {"rotation": D(0)}),
            ("symbol", {"rotation": D(180)}),
            ("symbol", {"isMirrored": True}),
            ("physical2", {"xy": (D(20), D("20.5"))}),
            ("symbol", {"layer": "BOTTOM"}),
            ("symbol", {"definition": Foreign("master")}),
            ("boundary", {"fill": False}),
            ("boundary", {"voids": (Foreign("p1"),)}),
            ("boundary", {"nSegs": 3}),
            ("e0", {"width": D(".0001")}),
            ("symbol", {"pins": (Foreign("physical1"),)}),
            ("pad", {"figureName": "CIRCLE"}),
            ("e0", {"startEnd": ((D("-.35"), D("-.25")), (D(".36"), D("-.25")))}),
            ("pad", {"offset": (D(".2501"), D("-.15"))}),
            ("pad", {"name": "OTHER_SHAPE"}),
        ]
        for key, delta in variations:
            with self.subTest(key=key, delta=delta), self.assertRaises(AssertionError):
                self.oracle(changed(observed, key, **delta))

    def test_effective_pad_geometry_drift_is_not_rounded_away(self):
        observed = raw_fixture()
        geometry = observed.inventory[0][1]
        ref, (width, segments) = geometry[0]
        point, center, clockwise, segment_width = segments[1]
        changed_segment = ((point[0] + D(".000001"), point[1]), center, clockwise, segment_width)
        geometry = ((ref, (width, (segments[0], changed_segment, *segments[2:]))),)
        with self.assertRaises(AssertionError):
            self.oracle(replace(observed, inventory=(("board-pad-geometry:pad", geometry),)))

    def test_selected_inherited_node_executes_and_rejects_corruption_in_each_generation(self):
        node = "test_top_180_normal_and_source_only_relocated_generation_two"
        self.assertIs(
            getattr(top270.NativeBoardTop270Tests, node),
            getattr(top180.NativeBoardTop180Tests, node),
        )
        for corrupt_generation in (None, "g1", "g2"):
            with self.subTest(corrupt_generation=corrupt_generation), temporary_directory() as root:
                calls = []

                def build(source, destination, state, port, *, calls=calls):
                    preflight(load(source).value)
                    if "g2" in destination.parts:
                        for name in ("authored", "source", "g1", "extracted", "extract-state"):
                            self.assertFalse((root / name).exists())
                        self.assertTrue(
                            all(
                                p.suffix == ".toml" for p in source.parent.rglob("*") if p.is_file()
                            )
                        )
                    calls.append(("build", destination.parent.name))
                    destination.parent.mkdir(parents=True)
                    destination.write_bytes(b"synthetic-test-only")
                    return destination

                def observe(
                    native,
                    destination,
                    runtime,
                    *,
                    calls=calls,
                    corrupt_generation=corrupt_generation,
                ):
                    generation = native.parent.name
                    calls.append(("observe", generation))
                    facts = raw_fixture()
                    if generation == corrupt_generation:
                        return changed(facts, "physical1", net=Foreign("net_b"))
                    return facts

                def extract(native, destination, state, port, *, mode, calls=calls):
                    self.assertEqual(mode, "normal")
                    calls.append(("extract", native.parent.name))
                    source = root / ("relocated" if native.parent.name == "g2" else "source")
                    state.mkdir(parents=True)
                    shutil.copytree(source, destination)
                    return destination / "board.toml"

                case = top270.NativeBoardTop270Tests(node)
                result = unittest.TestResult()
                with (
                    patch.object(top270.NativeBoardTop270Tests, "__unittest_skip__", False),
                    patch.object(top180, "native_test_root", return_value=root),
                    patch.object(top180.Runtime, "discover", return_value=object()),
                    patch.object(top180, "AllegroBoardPort", return_value=object()),
                    patch.object(top180.engine, "build", side_effect=build),
                    patch.object(top180.engine, "extract", side_effect=extract),
                    patch.object(top180, "observe", side_effect=observe),
                    patch.object(Runtime, "_run", side_effect=AssertionError("CAD forbidden")),
                ):
                    case.run(result)
                self.assertEqual(result.testsRun, 1)
                self.assertEqual(result.skipped, [])
                self.assertEqual(result.errors, [])
                if corrupt_generation:
                    self.assertEqual(len(result.failures), 1)
                    self.assertIn("Pin Net differs", result.failures[0][1])
                    self.assertNotIn(("extract", corrupt_generation), calls)
                else:
                    self.assertEqual(result.failures, [])
                    self.assertEqual(
                        calls,
                        [
                            ("build", "g1"),
                            ("observe", "g1"),
                            ("extract", "g1"),
                            ("build", "g2"),
                            ("observe", "g2"),
                            ("extract", "g2"),
                        ],
                    )
                    self.assertEqual(
                        compare(
                            load(root / "relocated/board.toml").value,
                            load(root / "final/board.toml").value,
                        ),
                        (),
                    )
