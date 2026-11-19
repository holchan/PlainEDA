"""Native component transforms and source-isolated routing to transformed pins."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import ROUND_HALF_UP, localcontext
from decimal import Decimal as D
from math import ulp
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from plaineda.board import engine
from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.placement import component_pin_position
from plaineda.board.ports import BoardBuildPlan
from plaineda.board.source import load, required_features, write_source
from plaineda.core.geometry import Point
from plaineda.core.transactions import content_digest
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.board import components, connections
from plaineda.native.allegro.board.observation import observe
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.contacts import native_point, related
from plaineda.native.allegro.observation import Foreign
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_reader import read_units
from tests.fixtures.board_transforms import PIN_OFFSETS, transform_board
from tests.native import test_board_connections as connection_tests
from tests.native.test_board import retire

PI = D(
    "3.1415926535897932384626433832795028841971693993751058209749445923078164062862089986280348253421170679"
)


def decimal_sin_cos_degrees(degrees):
    """High precision Decimal rotation for a probe with a stated native grid bound."""
    with localcontext() as context:
        context.prec = 100
        angle = (D(degrees) % D(360)) * PI / D(180)
        if angle > PI:
            angle -= D(2) * PI
        sine, sine_term = angle, angle
        cosine, cosine_term = D(1), D(1)
        index = 1
        while max(abs(sine_term), abs(cosine_term)) > D("1e-85"):
            sine_term *= -(angle * angle) / D((2 * index) * (2 * index + 1))
            cosine_term *= -(angle * angle) / D((2 * index - 1) * (2 * index))
            sine += sine_term
            cosine += cosine_term
            index += 1
        return sine, cosine


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardTransformTests(unittest.TestCase):
    def check_pose_and_logical_relations(self, board, actual):
        decoded = components.read_placement(actual)
        self.assertEqual(
            {item.refdes: item for item in decoded.components},
            {item.refdes: item for item in board.placement.components},
        )
        expected_components = {item.refdes: item for item in board.placement.components}
        units = read_units(actual)
        for component in related(actual.object(actual.root).attributes.get("components"), actual):
            refdes = component.attributes.get("name")
            expected = expected_components[refdes]
            definition = actual.object(component.attributes.get("compdef").representation)
            for owner in (component, definition):
                self.assertEqual(owner.attributes.get("class"), "IC")
                self.assertEqual(owner.attributes.get("deviceType"), expected.footprint + "_DEVICE")
                self.assertEqual(owner.attributes.get("package"), expected.footprint)
                self.assertIsNone(owner.properties)
            functions = related(component.attributes.get("functions"), actual)
            self.assertEqual(len(functions), 1)
            function = functions[0]
            self.assertEqual(function.attributes.get("parent"), Foreign(component.locator))
            self.assertEqual(function.attributes.get("slot"), "G1")
            self.assertEqual(function.attributes.get("type"), "MODEL")
            self.assertIsNone(function.properties)
            function_pins = related(function.attributes.get("pins"), actual)
            self.assertEqual({pin.attributes.get("name") for pin in function_pins}, {"1", "2"})
            for logical in function_pins:
                physical = actual.object(logical.attributes.get("pin").representation)
                self.assertEqual(logical.attributes.get("parent"), Foreign(function.locator))
                self.assertEqual(logical.attributes.get("name"), physical.attributes.get("number"))
                self.assertEqual(logical.attributes.get("use"), "BI")
                self.assertEqual(logical.attributes.get("swapCode"), D(0))
                self.assertIsNone(logical.properties)
            pins = related(component.attributes.get("pins"), actual)
            self.assertEqual({pin.attributes.get("number") for pin in pins}, {"1", "2"})
            footprint = board.footprints[0].footprint
            source_pins = {pin.number: pin for pin in Sources.resolved(footprint).pins}
            for pin in pins:
                number = pin.attributes.get("number")
                source_pin = source_pins[number]
                if expected.rotation % 90 == 0:
                    x, y = PIN_OFFSETS[expected.side, int(expected.rotation)][int(number) - 1]
                    independent = Point(expected.at.x + D(x), expected.at.y + D(y))
                else:
                    local_x = footprint.units.convert(source_pin.position.x, board.units)
                    local_y = footprint.units.convert(source_pin.position.y, board.units)
                    if expected.side == m.Side.BOTTOM:
                        local_x = -local_x
                    sine, cosine = decimal_sin_cos_degrees(expected.rotation)
                    with localcontext() as context:
                        context.prec = 100
                        projected_x = expected.at.x + local_x * cosine - local_y * sine
                        projected_y = expected.at.y + local_x * sine + local_y * cosine
                        quantum = units.quantum
                        independent = Point(
                            (projected_x / quantum).to_integral_value(rounding=ROUND_HALF_UP)
                            * quantum,
                            (projected_y / quantum).to_integral_value(rounding=ROUND_HALF_UP)
                            * quantum,
                        )
                actual_pin_position = native_point(pin.attributes.get("xy"), units)
                self.assertLessEqual(abs(actual_pin_position.x - independent.x), D("1e-12"))
                self.assertLessEqual(abs(actual_pin_position.y - independent.y), D("1e-12"))
                self.assertEqual(
                    component_pin_position(board, expected, footprint, source_pin), independent
                )
                relation = pin.attributes.get("net")
                self.assertIsInstance(relation, Foreign)
                self.assertEqual(
                    actual.object(relation.representation).attributes.get("name"),
                    "NET_A" if number == "1" else "NET_B",
                )

    def test_all_eight_native_constructor_poses_and_causal_mirror_rotation(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board transform matrix evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        for angle in (0, 90, 180, 270):
            with self.subTest(angle=angle):
                case = root / str(angle)
                board = transform_board(case, angle, count=2)
                native = port.materialize(
                    BoardBuildPlan(board, "pose-characterization", required_features(board)),
                    case / "materialized",
                )
                self.check_pose_and_logical_relations(
                    board, observe(native, case / "independent", runtime)
                )
                if angle == 0:
                    runtime.run(
                        case / "edit",
                        """
(setq selected nil)
(foreach component (axlDBGetDesign)->components
 (when (equal component->name "R1") (setq selected component->symbol)))
(unless selected (error "COMPONENT_MISSING"))
(unless (axlTransformObject selected ?mirror t) (error "MIRROR_FAILED"))
(unless (axlTransformObject selected ?angle 270) (error "ROTATE_FAILED"))
(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) (error "SAVE_FAILED"))
""",
                        source=native,
                        required=(*BASE_FUNCTIONS, "axlTransformObject"),
                    )
                    changed = replace(
                        board,
                        placement=m.BoardPlacement(
                            (
                                replace(
                                    board.placement.components[0],
                                    side=m.Side.BOTTOM,
                                    rotation=D(270),
                                ),
                                board.placement.components[1],
                            )
                        ),
                    )
                    self.check_pose_and_logical_relations(
                        changed,
                        observe(case / "edit/result.brd", case / "edited-independent", runtime),
                    )

    def test_nonquarter_rotation_persistence_and_exact_pin_projection_probe(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board non-quarter rotation characterization: {root}", flush=True)
        specs = (
            ("R1", D(15), m.Side.TOP),
            ("R2", D(15), m.Side.BOTTOM),
            ("R3", D("37.5"), m.Side.TOP),
            ("R4", D("37.5"), m.Side.BOTTOM),
            ("R5", D(123), m.Side.TOP),
            ("R6", D(123), m.Side.BOTTOM),
            ("R7", D("225.5"), m.Side.TOP),
            ("R8", D("225.5"), m.Side.BOTTOM),
            ("R9", D("15.1234"), m.Side.TOP),
            ("R10", D("359.9999"), m.Side.BOTTOM),
            ("R11", D("15.123"), m.Side.TOP),
            ("R12", D("359.999"), m.Side.BOTTOM),
            ("R13", D("15.123456"), m.Side.TOP),
            ("R14", D("359.999999"), m.Side.BOTTOM),
        )
        board = transform_board(root, 0, count=len(specs))
        board = replace(
            board,
            placement=m.BoardPlacement(
                tuple(
                    replace(component, rotation=D(0), side=specs[index][2])
                    for index, component in enumerate(board.placement.components)
                )
            ),
        )
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        native = port.materialize(
            BoardBuildPlan(board, "nonquarter-rotation-probe", required_features(board)),
            root / "initial",
        )
        program: list[str] = []
        for index, (refdes, angle, _) in enumerate(specs):
            program.extend(
                (
                    "(setq selected nil)",
                    "(foreach component (axlDBGetDesign)->components "
                    f'(when (equal component->name "{refdes}") '
                    "(setq selected component->symbol)))",
                    f'(unless selected (error "COMPONENT_MISSING_{index}"))',
                    f"(unless (axlTransformObject selected ?angle {angle}) "
                    f'(error "ROTATION_FAILED_{index}"))',
                )
            )
            if index < 8 or 10 <= index < 12:
                program.append(
                    f"(unless (equal selected->rotation {angle}) "
                    f'(error "ROTATION_NOT_OBSERVED_{index}"))'
                )
        program.append(
            '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
            '(error "SAVE_FAILED"))'
        )
        runtime.run(
            root / "nonquarter-edit",
            "\n".join(program),
            source=native,
            required=(*BASE_FUNCTIONS, "axlTransformObject"),
        )
        edited = root / "nonquarter-edit/result.brd"
        observed = observe(edited, root / "independent", runtime)
        by_refdes = {
            item.attributes.get("name"): observed.object(
                item.attributes.get("symbol").representation
            )
            for item in related(
                observed.object(observed.root).attributes.get("components"), observed
            )
        }
        native_pins = connections.pins(observed)
        units = read_units(observed)
        locations = {
            item.refdes: item.at for item in board.placement.components
        }
        offsets = ((D("-.5"), D(".2")), (D(".7"), D("-.1")))
        for index, (refdes, angle, side) in enumerate(specs):
            symbol = by_refdes[refdes]
            native_angle = symbol.attributes.get("rotation")
            self.assertIsInstance(native_angle, D)
            delta = abs(native_angle - angle)
            delta = min(delta, D(360) - delta)
            if index in {8, 9, 12, 13}:
                self.assertLessEqual(delta, D("0.0005"))
            else:
                self.assertLessEqual(delta, D("0.000000001"))
            self.assertEqual(symbol.attributes.get("layer"), side.value.upper())
            self.assertEqual(
                symbol.attributes.get("mirrorType"),
                "YES" if side == m.Side.BOTTOM else "NO",
            )
            self.assertEqual(
                symbol.attributes.get("isMirrored"), True if side == m.Side.BOTTOM else None
            )
            sine, cosine = decimal_sin_cos_degrees(native_angle)
            origin = locations[refdes]
            for number, (local_x, local_y) in enumerate(offsets, start=1):
                if side == m.Side.BOTTOM:
                    local_x = -local_x
                expected_x = origin.x + local_x * cosine - local_y * sine
                expected_y = origin.y + local_x * sine + local_y * cosine
                raw = native_pins[f"{refdes}.{number}"].attributes.get("xy")
                self.assertIsInstance(raw, tuple)
                self.assertEqual(len(raw), 2)
                for actual, expected in zip(raw, (expected_x, expected_y), strict=True):
                    self.assertIsInstance(actual, D)
                    allowance = units.quantum / 2 + D.from_float(2 * ulp(float(actual)))
                    self.assertLessEqual(abs(actual - expected), allowance)

        decoded = components.read_placement(observed)
        actual_angles = {item.refdes: item.rotation for item in decoded.components}
        for refdes, angle, _ in specs:
            with self.subTest(refdes=refdes, angle=angle):
                self.assertIsInstance(actual_angles[refdes], D)
                canonical = angle.quantize(D("0.001"), rounding=ROUND_HALF_UP) % D(360)
                self.assertEqual(actual_angles[refdes], canonical)

    def check_transformed_pin_route_source_only_generations(self, side, angle):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board transformed route evidence ({side}/{angle}): {root}", flush=True)
        authored = transform_board(root, angle, side, routed=True)
        source = write_source(authored, root / "authored/board.toml")
        guard = content_digest(source.parent)
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "first.brd", root / "state", port)
        actual = observe(first, root / "independent", runtime)
        self.check_pose_and_logical_relations(authored, actual)
        connection_tests.NativeBoardConnectionTests.check_connected_native_branch(self, actual)
        extracted = engine.extract(first, root / "extracted", root / "state", port)
        self.assertEqual(compare(authored, load(extracted).value), ())
        self.assertEqual(content_digest(source.parent), guard)
        for path, name in (
            (source.parent, "retired-authored"),
            (root / "definition-source", "retired-definition"),
            (root / "source-state", "retired-source-state"),
            (root / "asymmetric-definition", "retired-asymmetric-definition"),
            (root / "asymmetric-state", "retired-asymmetric-state"),
            (root / "state", "retired-native-state"),
            (root / "independent", "retired-observation"),
            (first, "retired-first.brd"),
        ):
            retire(root, path, name)
        isolated = content_digest(extracted.parent)
        second = engine.build(extracted, root / "second.brd", root / "second-state", port)
        repeated = engine.extract(second, root / "repeated", root / "second-state", port)
        self.assertEqual(compare(authored, load(repeated).value), ())
        self.assertEqual(content_digest(extracted.parent), isolated)
        actual = observe(second, root / "second-independent", runtime)
        self.check_pose_and_logical_relations(authored, actual)
        connection_tests.NativeBoardConnectionTests.check_connected_native_branch(self, actual)

    def test_transformed_pin_route_via_copper_source_only_generations(self):
        for side, angle in ((m.Side.TOP, 90), (m.Side.BOTTOM, 270)):
            with self.subTest(side=side, angle=angle):
                self.check_transformed_pin_route_source_only_generations(side, angle)

    def test_nonquarter_transformed_pin_route_source_only_generations(self):
        for side, angle in ((m.Side.TOP, D("37.5")), (m.Side.BOTTOM, D(123))):
            with self.subTest(side=side, angle=angle):
                self.check_transformed_pin_route_source_only_generations(side, angle)

    def test_nonquarter_native_rotation_edit_extract_and_source_only_generation(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board non-quarter causal rotation evidence: {root}", flush=True)
        authored = transform_board(root, D("37.5"), m.Side.TOP, count=2, routed=True)
        second = replace(
            authored.placement.components[1], rotation=D(0), side=m.Side.BOTTOM
        )
        authored = replace(
            authored,
            placement=m.BoardPlacement((authored.placement.components[0], second)),
        )
        source = write_source(authored, root / "authored/board.toml")
        guard = content_digest(source.parent)
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "first.brd", root / "state", port)
        initial = observe(first, root / "independent", runtime)
        self.check_pose_and_logical_relations(authored, initial)

        runtime.run(
            root / "edit",
            """
(setq selected nil)
(foreach component (axlDBGetDesign)->components
 (when (equal component->name "R2") (setq selected component->symbol)))
(unless selected (error "COMPONENT_MISSING_R2"))
(unless (axlTransformObject selected ?angle 123.456) (error "ROTATION_FAILED_R2"))
(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) (error "SAVE_FAILED"))
""",
            source=first,
            required=(*BASE_FUNCTIONS, "axlTransformObject"),
        )
        edited = root / "edit/result.brd"
        actual = observe(edited, root / "edited-independent", runtime)
        changed = replace(
            authored,
            placement=m.BoardPlacement(
                (authored.placement.components[0], replace(second, rotation=D("123.456")))
            ),
        )
        self.check_pose_and_logical_relations(changed, actual)
        connection_tests.NativeBoardConnectionTests.check_connected_native_branch(self, actual)
        extracted = engine.extract(edited, root / "extracted", root / "state", port)
        self.assertEqual(compare(changed, load(extracted).value), ())
        self.assertEqual(content_digest(source.parent), guard)

        for path, name in (
            (source.parent, "retired-authored"),
            (root / "definition-source", "retired-definition"),
            (root / "source-state", "retired-source-state"),
            (root / "asymmetric-definition", "retired-asymmetric-definition"),
            (root / "asymmetric-state", "retired-asymmetric-state"),
            (root / "state", "retired-native-state"),
            (root / "independent", "retired-initial-observation"),
            (root / "edited-independent", "retired-edited-observation"),
            (root / "edit", "retired-edit"),
            (first, "retired-first.brd"),
        ):
            retire(root, path, name)
        isolated = content_digest(extracted.parent)
        second_generation = engine.build(
            extracted, root / "second.brd", root / "second-state", port
        )
        repeated = engine.extract(
            second_generation, root / "repeated", root / "second-state", port
        )
        self.assertEqual(compare(changed, load(repeated).value), ())
        self.assertEqual(content_digest(extracted.parent), isolated)
        final = observe(second_generation, root / "second-independent", runtime)
        self.check_pose_and_logical_relations(changed, final)
        connection_tests.NativeBoardConnectionTests.check_connected_native_branch(self, final)
