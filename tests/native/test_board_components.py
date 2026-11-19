"""Embedded local Footprints must outlive original libraries and native working files."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from plaineda.board import engine
from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.source import load, write_source
from plaineda.core.geometry import Point
from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId
from plaineda.footprint.contacts import PadstackRef
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.board import connections
from plaineda.native.allegro.board.audit import differences
from plaineda.native.allegro.board.observation import observe
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.board_component import component_board, component_sources
from tests.native.test_board import retire


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardComponentTests(unittest.TestCase):
    def test_local_pin_padstack_native_edit_reopens_and_source_only_generation_two(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board local pin padstack generation evidence: {root}", flush=True)
        authored = component_board(root, 2)
        recipe = component_sources().padstacks[0]
        local_a = replace(
            recipe,
            id=EntityId("LOCAL_PAD_A"),
            name="LOCAL_PAD_A",
            pads=tuple(replace(pad, width=D(".9"), height=D(".8")) for pad in recipe.pads),
        )
        local_b = replace(
            recipe,
            id=EntityId("LOCAL_PAD_B"),
            name="LOCAL_PAD_B",
            pads=tuple(replace(pad, width=D("1.0"), height=D(".7")) for pad in recipe.pads),
        )
        first_component, second_component = authored.placement.components
        first_component = replace(
            first_component,
            pin_overrides=(m.PinOverride("2", padstack=local_a.name),),
        )
        controls = (
            m.Component(
                "C1",
                "R0402",
                Point(D("50"), D("50")),
                pin_overrides=(m.PinOverride("2", padstack=local_a.name),),
            ),
            m.Component(
                "C2",
                "R0402",
                Point(D("70"), D("50")),
                pin_overrides=(m.PinOverride("2", padstack=local_b.name),),
            ),
        )
        authored = replace(
            authored,
            padstacks=(local_a, local_b),
            placement=m.BoardPlacement((first_component, second_component, *controls)),
        )
        source = write_source(authored, root / "authored/board.toml")
        source_guard = content_digest(source.parent)
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "first.brd", root / "state", port)
        first_guard = content_digest(first)
        initial = engine.extract(first, root / "initial", root / "state", port)
        self.assertEqual(compare(authored, load(initial).value), ())
        before = observe(first, root / "before", runtime)
        first_pins = connections.pins(before)
        self.assertTrue(first_pins["R1.2"].attributes.get("isExploded"))
        self.assertIsNone(first_pins["R2.2"].attributes.get("isExploded"))

        runtime.run(
            root / "native-edit",
            connections.LOOKUP
            + "\n(setq targetPin (pedaBoardPin \"R1\" \"2\"))\n"
            + '(unless (axlReplacePadstack targetPin "LOCAL_PAD_B") '
            + '(error "LOCAL_PADSTACK_REPLACE_FAILED"))\n'
            + '(unless (and (equal targetPin->name "LOCAL_PAD_B") targetPin->isExploded) '
            + '(error "LOCAL_PADSTACK_NOT_OBSERVED"))\n'
            + '(unless (equal (pedaBoardPin "R1" "1")->name "R0402_PAD") '
            + '(error "SIBLING_PIN_CHANGED"))\n'
            + '(unless (equal (pedaBoardPin "R2" "2")->name "R0402_PAD") '
            + '(error "OTHER_OCCURRENCE_CHANGED"))\n'
            + '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
            + '(error "SAVE_FAILED"))',
            source=first,
            required=(*BASE_FUNCTIONS, "axlReplacePadstack"),
        )
        edited = root / "native-edit/result.brd"
        after = observe(edited, root / "after", runtime)
        edited_pins = connections.pins(after)
        self.assertEqual(edited_pins["R1.2"].attributes.get("name"), "LOCAL_PAD_B")
        self.assertTrue(edited_pins["R1.2"].attributes.get("isExploded"))
        for selector in ("R1.1", "R2.1", "R2.2"):
            self.assertEqual(edited_pins[selector].attributes.get("name"), "R0402_PAD")
            self.assertIsNone(edited_pins[selector].attributes.get("isExploded"))
        for selector, expected in (
            ("R1.2", (D("1.0"), D(".7"))),
            ("R2.2", (D(".5"), D(".6"))),
            ("C1.2", (D(".9"), D(".8"))),
            ("C2.2", (D("1.0"), D(".7"))),
        ):
            for actual, dimension in zip(
                self.top_regular_size(after, selector), expected, strict=True
            ):
                self.assertLessEqual(abs(actual - dimension), D("1e-12"))

        expected_component = replace(
            first_component,
            pin_overrides=(m.PinOverride("2", padstack=local_b.name),),
        )
        expected = replace(
            authored,
            placement=m.BoardPlacement((expected_component, second_component, *controls)),
        )
        extracted = engine.extract(edited, root / "extracted", root / "state", port)
        self.assertEqual(compare(expected, load(extracted).value), ())
        self.assertEqual(content_digest(source.parent), source_guard)
        self.assertEqual(content_digest(first), first_guard)
        for path, name in (
            (source.parent, "retired-authored"),
            (root / "definition-source", "retired-definition"),
            (root / "source-state", "retired-source-state"),
            (root / "state", "retired-native-state"),
            (root / "initial", "retired-initial"),
            (root / "before", "retired-before"),
            (root / "after", "retired-after"),
            (root / "native-edit", "retired-native-edit"),
            (first, "retired-first.brd"),
        ):
            retire(root, path, name)
        extracted_guard = content_digest(extracted.parent)
        second = engine.build(extracted, root / "second.brd", root / "second-state", port)
        repeated = engine.extract(second, root / "repeated", root / "second-state", port)
        self.assertEqual(compare(expected, load(repeated).value), ())
        self.assertEqual(content_digest(extracted.parent), extracted_guard)

    def test_circular_local_pin_padstack_reopens_and_source_only_generation_two(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board circular local pin padstack evidence: {root}", flush=True)
        authored = component_board(root, 2)
        base_recipe = component_sources().padstacks[0]
        circular = replace(
            base_recipe,
            id=EntityId("BOARD_CIRCULAR_PAD"),
            name="BOARD_CIRCULAR_PAD",
            pads=tuple(
                replace(pad, shape="CIRCLE", width=D(".9"), height=D(".9"))
                for pad in base_recipe.pads
            ),
        )
        first_component, second_component = authored.placement.components
        first_component = replace(
            first_component,
            pin_overrides=(m.PinOverride("2", padstack=circular.name),),
        )
        authored = replace(
            authored,
            padstacks=(circular,),
            placement=m.BoardPlacement((first_component, second_component)),
        )
        source = write_source(authored, root / "authored/board.toml")
        source_guard = content_digest(source.parent)
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)

        first = engine.build(source, root / "first.brd", root / "state", port)
        first_guard = content_digest(first)
        observed = observe(first, root / "first-observation", runtime)
        pins = connections.pins(observed)
        self.assertEqual(pins["R1.2"].attributes.get("name"), circular.name)
        self.assertTrue(pins["R1.2"].attributes.get("isExploded"))
        self.assertEqual(pins["R2.2"].attributes.get("name"), "R0402_PAD")
        self.assertIsNone(pins["R2.2"].attributes.get("isExploded"))
        for actual, expected in zip(
            self.top_regular_size(observed, "R1.2"), (D(".9"), D(".9")), strict=True
        ):
            self.assertLessEqual(abs(actual - expected), D("1e-12"))

        extracted = engine.extract(first, root / "first-extracted", root / "state", port)
        extracted_board = load(extracted).value
        self.assertEqual(compare(authored, extracted_board), ())
        self.assertIn(
            "CIRCLE",
            {pad.shape for pad in extracted_board.padstacks[0].pads},
        )
        self.assertEqual(content_digest(source.parent), source_guard)
        self.assertEqual(content_digest(first), first_guard)
        for path, name in (
            (source.parent, "retired-authored"),
            (root / "definition-source", "retired-definition"),
            (root / "source-state", "retired-source-state"),
            (root / "state", "retired-native-state"),
            (root / "first-observation", "retired-first-observation"),
            (first, "retired-first.brd"),
        ):
            retire(root, path, name)
        extracted_guard = content_digest(extracted.parent)

        second = engine.build(extracted, root / "second.brd", root / "second-state", port)
        repeated = engine.extract(
            second, root / "second-extracted", root / "second-state", port
        )
        self.assertEqual(compare(authored, load(repeated).value), ())
        self.assertEqual(content_digest(extracted.parent), extracted_guard)

    @staticmethod
    def top_regular_size(observed, selector):
        pin = connections.pins(observed)[selector]
        pad = next(
            item
            for item in related(pin.attributes.get("pads"), observed)
            if item.attributes.get("layer") == "ETCH/TOP"
            and item.attributes.get("type") == "REGULAR"
        )
        bounds = pad.attributes.get("bBox")
        return bounds[1][0] - bounds[0][0], bounds[1][1] - bounds[0][1]

    def test_native_occurrence_local_padstack_replacement_and_exploded_state(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board local pin padstack evidence: {root}", flush=True)
        authored = component_board(root, 2)
        shared = authored.footprints[0]
        sources = Sources.resolved(shared.footprint)
        local_recipe = replace(
            sources.padstacks[0],
            name="R0402_LOCAL_PAD",
            pads=tuple(
                replace(pad, width=D(".9"), height=D(".8"))
                for pad in sources.padstacks[0].pads
            ),
        )
        local_sources = replace(
            sources,
            id=EntityId("ALT0402"),
            name="ALT0402",
            padstacks=(local_recipe,),
            pins=tuple(
                replace(pin, padstack=PadstackRef(local_recipe.name))
                for pin in sources.pins
            ),
        )
        local_footprint = local_sources.write(
            root / "local-definition-source", root / "local-source-state"
        )
        local_definition = m.FootprintDefinition(EntityId("ALT0402"), local_footprint)
        control = m.Component("C1", "ALT0402", Point(D("50"), D("50")))
        authored = replace(
            authored,
            footprints=(*authored.footprints, local_definition),
            placement=replace(
                authored.placement,
                components=(*authored.placement.components, control),
            ),
        )
        source = write_source(authored, root / "authored/board.toml")
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "first.brd", root / "state", port)
        before = observe(first, root / "before", runtime)
        original_pins = connections.pins(before)

        def top_regular_size(observed, selector):
            pin = connections.pins(observed)[selector]
            pad = next(
                item
                for item in related(pin.attributes.get("pads"), observed)
                if item.attributes.get("layer") == "ETCH/TOP"
                and item.attributes.get("type") == "REGULAR"
            )
            bounds = pad.attributes.get("bBox")
            return (
                bounds[1][0] - bounds[0][0],
                bounds[1][1] - bounds[0][1],
            )

        self.assertEqual(original_pins["R1.2"].attributes.get("name"), "R0402_PAD")
        self.assertIsNone(original_pins["R1.2"].attributes.get("isExploded"))
        self.assertEqual(original_pins["R2.2"].attributes.get("name"), "R0402_PAD")
        self.assertEqual(original_pins["C1.2"].attributes.get("name"), "R0402_LOCAL_PAD")
        initial_size = top_regular_size(before, "R1.2")
        for actual, expected in zip(initial_size, (D(".5"), D(".6")), strict=True):
            self.assertLessEqual(abs(actual - expected), D("1e-12"))

        runtime.run(
            root / "native-edit",
            connections.LOOKUP
            + "\n(setq targetPin (pedaBoardPin \"R1\" \"2\"))\n"
            + '(unless (axlReplacePadstack targetPin "R0402_LOCAL_PAD") '
            + '(error "LOCAL_PADSTACK_REPLACE_FAILED"))\n'
            + '(unless (equal targetPin->name "R0402_LOCAL_PAD") '
            + '(error "LOCAL_PADSTACK_NAME_NOT_OBSERVED"))\n'
            + '(unless targetPin->isExploded (error "LOCAL_PIN_NOT_EXPLODED"))\n'
            + '(unless (equal (pedaBoardPin "R1" "1")->name "R0402_PAD") '
            + '(error "SIBLING_PIN_CHANGED"))\n'
            + '(unless (equal (pedaBoardPin "R2" "2")->name "R0402_PAD") '
            + '(error "OTHER_OCCURRENCE_CHANGED"))\n'
            + '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
            + '(error "SAVE_FAILED"))',
            source=first,
            required=(*BASE_FUNCTIONS, "axlReplacePadstack"),
        )
        edited = root / "native-edit/result.brd"
        after = observe(edited, root / "after", runtime)
        edited_pins = connections.pins(after)
        self.assertEqual(edited_pins["R1.2"].attributes.get("name"), "R0402_LOCAL_PAD")
        self.assertTrue(edited_pins["R1.2"].attributes.get("isExploded"))
        for selector in ("R1.1", "R2.1", "R2.2"):
            self.assertEqual(edited_pins[selector].attributes.get("name"), "R0402_PAD")
            self.assertIsNone(edited_pins[selector].attributes.get("isExploded"))
        for selector in ("C1.1", "C1.2"):
            self.assertEqual(edited_pins[selector].attributes.get("name"), "R0402_LOCAL_PAD")
            self.assertIsNone(edited_pins[selector].attributes.get("isExploded"))
        for selector, expected in (
            ("R1.2", (D(".9"), D(".8"))),
            ("R2.2", (D(".5"), D(".6"))),
            ("C1.2", (D(".9"), D(".8"))),
        ):
            for actual, dimension in zip(top_regular_size(after, selector), expected, strict=True):
                self.assertLessEqual(abs(actual - dimension), D("1e-12"))
        changed = differences(before, after)
        self.assertTrue(changed)
        self.assertTrue(any(item.category == "objects" for item in changed))
        self.assertTrue(any(item.category == "inventory" for item in changed))

    def test_one_local_component_native_move_and_source_only_second_generation(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board local component evidence: {root}", flush=True)
        authored = component_board(root)
        source = write_source(authored, root / "authored/board.toml")
        source_guard = content_digest(source.parent)
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "first.brd", root / "state", port)
        native_guard = content_digest(first)
        initial = engine.extract(first, root / "initial", root / "state", port)
        self.assertEqual(compare(authored, load(initial).value), ())
        runtime.run(
            root / "edit",
            """
(setq selected nil)
(foreach component (axlDBGetDesign()->components)
 (when (equal component->name "R1") (setq selected component->symbol)))
(unless selected (error "COMPONENT_MISSING"))
(unless (axlTransformObject selected ?move (list 3 2)) (error "MOVE_FAILED"))
(unless (equal selected->xy (list 23 22)) (error "MOVE_NOT_OBSERVED"))
(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) (error "SAVE_FAILED"))
""",
            source=first,
            required=(*BASE_FUNCTIONS, "axlTransformObject"),
        )
        edited = root / "edit/result.brd"
        expected = replace(
            authored,
            placement=replace(
                authored.placement,
                components=(replace(authored.placement.components[0], at=Point(D(23), D(22))),),
            ),
        )
        extracted = engine.extract(edited, root / "extracted", root / "state", port)
        self.assertEqual(compare(expected, load(extracted).value), ())
        self.assertEqual(content_digest(source.parent), source_guard)
        self.assertEqual(content_digest(first), native_guard)
        self.assertTrue(
            all(path.suffix == ".toml" for path in extracted.parent.rglob("*") if path.is_file())
        )
        for path, name in (
            (source.parent, "retired-authored"),
            (root / "definition-source", "retired-definition"),
            (root / "source-state", "retired-source-state"),
            (root / "state", "retired-native-state"),
            (root / "edit", "retired-edit"),
            (first, "retired-first.brd"),
        ):
            retire(root, path, name)
        guard = content_digest(extracted.parent)
        second = engine.build(extracted, root / "second.brd", root / "second-state", port)
        repeated = engine.extract(second, root / "repeated", root / "second-state", port)
        self.assertEqual(compare(expected, load(repeated).value), ())
        self.assertEqual(content_digest(extracted.parent), guard)

    def test_two_instances_reuse_one_embedded_definition_after_native_recreation(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board repeated component evidence: {root}", flush=True)
        authored = component_board(root, 2)
        source = write_source(authored, root / "authored/board.toml")
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "first.brd", root / "state", port)
        before = observe(first, root / "before", runtime)
        runtime.run(
            root / "edit",
            """
(setq selected nil)
(foreach component (axlDBGetDesign()->components)
 (when (equal component->name "R1") (setq selected component)))
(unless (axlDeleteObject selected) (error "DELETE_FAILED"))
(unless (axlDBCreateComponent "R1" "R0402_DEVICE" "R0402") (error "RECREATE_FAILED"))
(unless (axlDBCreateSymbol (list "R0402" "PACKAGE" "R1") (list 20 20) nil 0) (error "PLACE_FAILED"))
(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) (error "SAVE_FAILED"))
""",
            source=first,
            required=(
                *BASE_FUNCTIONS,
                "axlDeleteObject",
                "axlDBCreateComponent",
                "axlDBCreateSymbol",
            ),
        )
        edited = root / "edit/result.brd"
        after = observe(edited, root / "after", runtime)

        def names(value):
            return tuple(
                item.attributes.get("name")
                for item in related(value.object(value.root).attributes.get("components"), value)
            )

        self.assertEqual(set(names(before)), {"R1", "R2"})
        self.assertNotEqual(
            names(before), names(after), "Exercise real native enumeration changes."
        )
        self.assertEqual(differences(before, after), ())
        extracted = engine.extract(edited, root / "extracted", root / "state", port)
        value = load(extracted).value
        self.assertEqual(len(value.footprints), 1)
        self.assertEqual(len(value.placement.components), 2)
        self.assertEqual(compare(authored, value), ())
        for path, name in (
            (source.parent, "retired-authored"),
            (root / "definition-source", "retired-definition"),
            (root / "source-state", "retired-source-state"),
            (root / "state", "retired-native-state"),
            (root / "edit", "retired-edit"),
            (root / "before", "retired-before"),
            (root / "after", "retired-after"),
            (first, "retired-first.brd"),
        ):
            retire(root, path, name)
        second = engine.build(extracted, root / "second.brd", root / "second-state", port)
        repeated = engine.extract(second, root / "repeated", root / "second-state", port)
        self.assertEqual(compare(authored, load(repeated).value), ())
        self.assertEqual(len(load(repeated).value.footprints), 1)
