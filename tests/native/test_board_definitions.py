"""Shared resources and independent embedded definitions survive native editing."""

import os
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

from plaineda.board import engine
from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.source import blank, from_data, load, write_source
from plaineda.core.geometry import Point
from plaineda.core.transactions import content_digest
from plaineda.footprint.sources import Sources
from plaineda.native.allegro import textblocks
from plaineda.native.allegro.board import components
from plaineda.native.allegro.board.audit import differences
from plaineda.native.allegro.board.observation import observe
from plaineda.native.allegro.board.port import AllegroBoardPort, bootstrap
from plaineda.native.allegro.contacts import native_point, related
from plaineda.native.allegro.observation import Foreign
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_reader import read_units
from tests.fixtures.board_definitions import definition_board, package_sources
from tests.native.test_board import retire

ROOT = Path(__file__).resolve().parents[2]


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardDefinitionTests(unittest.TestCase):
    def check_native_membership(self, actual, *, moved=False, routed=True):
        root = actual.object(actual.root)
        packages = [
            item
            for item in related(root.attributes.get("symdefs"), actual)
            if item.attributes.get("type") == "PACKAGE"
        ]
        by_name = {item.attributes.get("name"): item for item in packages}
        self.assertEqual(len(packages), 2)
        self.assertEqual(set(by_name), {"R0402", "C0402"})
        instances = related(root.attributes.get("components"), actual)
        self.assertEqual(len(instances), 4)
        self.assertEqual(
            {item.attributes.get("name") for item in instances}, {"R1", "R2", "C1", "C2"}
        )
        pads = related(root.attributes.get("padstacks"), actual)
        self.assertEqual([item.attributes.get("name") for item in pads], ["SMD_SHARED"])
        coordinates = {
            "R1": (("23.5", "21.8"), ("22.3", "22.1"))
            if moved
            else (("19.8", "19.5"), ("20.1", "20.7")),
            "R2": (("20.2", "29.5"), ("19.9", "30.7")),
            "C1": (("39.8", "19.5"), ("41.8", "18.9")),
            "C2": (("39", "29.7"), ("41", "30.3")),
        }
        memberships = {}
        pins = {}
        for component in instances:
            refdes = component.attributes.get("name")
            symbol = actual.object(component.attributes.get("symbol").representation)
            definition = refdes[0] + "0402"
            self.assertEqual(
                symbol.attributes.get("definition"), Foreign(by_name[definition].locator)
            )
            for pin in related(component.attributes.get("pins"), actual):
                number = pin.attributes.get("number")
                xy = coordinates[refdes][int(number) - 1]
                self.assertEqual(
                    native_point(pin.attributes.get("xy"), read_units(actual)), Point(*map(D, xy))
                )
                selector = refdes + "." + number
                pins[selector] = pin
                net = pin.attributes.get("net")
                if isinstance(net, Foreign):
                    name = actual.object(net.representation).attributes.get("name")
                    if name:
                        memberships[selector] = name
        self.assertEqual(
            memberships, {"R1.1": "NET_A", "C1.1": "NET_A", "R2.2": "NET_B", "C2.2": "NET_B"}
        )
        if routed:
            branch = pins["R1.1"].attributes.get("branch")
            self.assertIsInstance(branch, Foreign)
            self.assertEqual(pins["C1.1"].attributes.get("branch"), branch)
            children = related(
                actual.object(branch.representation).attributes.get("children"), actual
            )
            self.assertCountEqual(
                [item.attributes.get("objType") for item in children], ["pin", "pin", "path"]
            )
            self.assertTrue(
                {pins["R1.1"].locator, pins["C1.1"].locator}.issubset(
                    {item.locator for item in children}
                )
            )
            for child in children:
                self.assertEqual(child.attributes.get("branch"), branch)
                self.assertEqual(
                    actual.object(child.attributes.get("net").representation).attributes.get(
                        "name"
                    ),
                    "NET_A",
                )

    def check_sources(self, original, recovered):
        self.assertEqual(compare(original, recovered), ())
        definitions = {item.id.value: item.footprint for item in recovered.footprints}
        self.assertEqual(set(definitions), {"R0402", "C0402"})
        self.assertNotEqual(
            definitions["R0402"].definition_state, definitions["C0402"].definition_state
        )
        self.assertEqual(len(recovered.placement.components), 4)
        self.assertEqual(
            {item.refdes: item.footprint for item in recovered.placement.components},
            {"R1": "R0402", "R2": "R0402", "C1": "C0402", "C2": "C0402"},
        )

    def retire_inputs(self, root, source, first, extra=()):
        for path, name in (
            (source.parent, "retired-authored"),
            (root / "definitions", "retired-definitions"),
            (root / "definition-state", "retired-definition-state"),
            (root / "state", "retired-native-state"),
            (first, "retired-first.brd"),
            *extra,
        ):
            retire(root, path, name)

    def test_two_embedded_definitions_and_cross_package_routing_source_only_generations(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board multiple-definition routing evidence: {root}", flush=True)
        authored = definition_board(root)
        source = write_source(authored, root / "authored/board.toml")
        guard = content_digest(source.parent)
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "first.brd", root / "state", port)
        self.check_native_membership(observe(first, root / "independent", runtime))
        extracted = engine.extract(first, root / "extracted", root / "state", port)
        self.check_sources(authored, load(extracted).value)
        self.assertEqual(content_digest(source.parent), guard)
        self.retire_inputs(root, source, first, ((root / "independent", "retired-observation"),))
        isolated = content_digest(extracted.parent)
        second = engine.build(extracted, root / "second.brd", root / "second-state", port)
        repeated = engine.extract(second, root / "repeated", root / "second-state", port)
        self.check_sources(authored, load(repeated).value)
        self.assertEqual(content_digest(extracted.parent), isolated)
        self.check_native_membership(observe(second, root / "second-independent", runtime))

    def test_native_occurrence_edits_preserve_both_definitions_and_source_only_reuse(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board multiple-definition edit evidence: {root}", flush=True)
        authored = replace(definition_board(root), routing=m.BoardRouting())
        source = write_source(authored, root / "authored/board.toml")
        source_guard = content_digest(source.parent)
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "first.brd", root / "state", port)
        native_guard = content_digest(first)
        initial = engine.extract(first, root / "initial", root / "state", port)
        self.check_sources(authored, load(initial).value)
        runtime.run(
            root / "move",
            """
(setq selected nil)
(foreach component (axlDBGetDesign)->components
 (when (equal component->name "R1") (setq selected component->symbol)))
(unless selected (error "R1_MISSING"))
(unless (axlTransformObject selected ?move (list 3 2)) (error "MOVE_FAILED"))
(unless (axlTransformObject selected ?angle 90) (error "ROTATE_FAILED"))
(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) (error "SAVE_FAILED"))
""",
            source=first,
            required=(*BASE_FUNCTIONS, "axlTransformObject"),
        )
        before = observe(root / "move/result.brd", root / "before", runtime)
        self.check_native_membership(before, moved=True, routed=False)
        expected = replace(
            authored,
            placement=m.BoardPlacement(
                tuple(
                    replace(item, at=Point(D(23), D(22)), rotation=D(180))
                    if item.refdes == "R1"
                    else item
                    for item in authored.placement.components
                )
            ),
        )
        moved_source = engine.extract(
            root / "move/result.brd", root / "moved-source", root / "state", port
        )
        self.check_sources(expected, load(moved_source).value)
        for original, actual in zip(
            sorted(load(initial).value.footprints, key=lambda item: item.id.value),
            sorted(load(moved_source).value.footprints, key=lambda item: item.id.value),
            strict=True,
        ):
            self.assertEqual(original.footprint.definition_state, actual.footprint.definition_state)
        runtime.run(
            root / "recreate",
            """
(setq selected nil)
(foreach component (axlDBGetDesign)->components
(when (equal component->name "C1") (setq selected component)))
(unless (axlDeleteObject selected) (error "DELETE_FAILED"))
(unless (axlDBCreateComponent "C1" "C0402_DEVICE" "C0402") (error "RECREATE_FAILED"))
(setq placed (car (axlDBCreateSymbol (list "C0402" "PACKAGE" "C1") (list 40.8 19.2) nil 0)))
(unless placed (error "PLACE_FAILED"))
(setq target nil)
(foreach pin placed->pins (when (equal pin->number "1") (setq target pin)))
(unless target (error "PIN_MISSING"))
(unless (axlDBAssignNet target "NET_A") (error "NET_ASSIGN_FAILED"))
(unless (equal target->net->name "NET_A") (error "NET_ASSIGN_NOT_OBSERVED"))
(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) (error "SAVE_FAILED"))
""",
            source=root / "move/result.brd",
            required=(
                *BASE_FUNCTIONS,
                "axlDeleteObject",
                "axlDBCreateComponent",
                "axlDBCreateSymbol",
                "axlDBAssignNet",
            ),
        )
        after = observe(root / "recreate/result.brd", root / "after", runtime)
        self.check_native_membership(after, moved=True, routed=False)

        def enumeration(observation):
            return tuple(
                item.attributes.get("name")
                for item in related(
                    observation.object(observation.root).attributes.get("components"), observation
                )
            )

        self.assertNotEqual(enumeration(before), enumeration(after))
        self.assertEqual(differences(before, after), ())
        extracted = engine.extract(
            root / "recreate/result.brd", root / "extracted", root / "state", port
        )
        self.check_sources(expected, load(extracted).value)
        self.assertEqual(content_digest(source.parent), source_guard)
        self.assertEqual(content_digest(first), native_guard)
        self.retire_inputs(
            root,
            source,
            first,
            tuple(
                (root / name, "retired-" + name)
                for name in ("initial", "move", "moved-source", "recreate", "before", "after")
            ),
        )
        isolated = content_digest(extracted.parent)
        second = engine.build(extracted, root / "second.brd", root / "second-state", port)
        repeated = engine.extract(second, root / "repeated", root / "second-state", port)
        self.check_sources(expected, load(repeated).value)
        self.assertEqual(content_digest(extracted.parent), isolated)
        self.check_native_membership(
            observe(second, root / "second-independent", runtime), moved=True, routed=False
        )

    def test_textblock_global_allocation_preserves_equal_values_but_changes_conflicting_index(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board TextBlock coexistence evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=240)
        for mode, height in (("same", D(".5")), ("conflict", D(".8"))):
            with self.subTest(mode=mode):
                case = root / mode
                originals = {}
                assets, body = [], []
                for index, (name, refdes, value) in enumerate(
                    (("R0402", "R1", D(".5")), ("C0402", "C1", height))
                ):
                    sources = package_sources(name, text_height=value, shared_pad=False)
                    footprint = sources.write(case / "authored" / name, case / "state")
                    originals[name] = footprint
                    single = replace(
                        from_data(blank()),
                        footprints=(m.FootprintDefinition(footprint.id, footprint),),
                        placement=m.BoardPlacement(
                            (m.Component(refdes, name, Point(D(20 + 20 * index), D(20))),)
                        ),
                    )
                    assets.extend(components.resources(single, case / "compiled" / name, runtime))
                    # Characterize Allegro's unprepared receiving table. The
                    # supported Board route now seeds the table before loading
                    # any PSM; that route has separate public acceptance tests.
                    setup = textblocks.plan(Sources.resolved(footprint).text_blocks, single.units)
                    body.extend(components.plan(single)[len(setup) :])
                # Deliberate characterization of a refused combined source:
                # construct native packages directly, never publish a Board source.
                runtime.run(
                    case / "native",
                    bootstrap(single.units, tuple(body)),
                    new_name="PlainEDATextBlocks",
                    new_kind="BOARD",
                    required=(*BASE_FUNCTIONS, *components.FUNCTIONS),
                    resources=tuple(assets),
                )
                actual = observe(case / "native/result.brd", case / "independent", runtime)
                native_blocks = {}
                for owner in related(
                    actual.object(actual.root).attributes.get("components"), actual
                ):
                    symbol = owner.attributes.get("symbol")
                    texts = [
                        item
                        for item in actual.objects
                        if item.attributes.get("objType") == "text"
                        and dict(item.attributes.entries).get("parent") == symbol
                        and dict(item.attributes.entries).get("layer") == "REF DES/ASSEMBLY_TOP"
                    ]
                    self.assertEqual(len(texts), 1)
                    block = texts[0].attributes.get("textBlock")
                    native_blocks[owner.attributes.get("name")] = block
                    metric = dict(actual.parameters)["paramTextBlock:" + block].get("height")
                    self.assertEqual(
                        metric.quantize(read_units(actual).quantum),
                        D(".5") if owner.attributes.get("name") == "R1" else height,
                    )
                if mode == "same":
                    self.assertEqual(native_blocks["R1"], native_blocks["C1"])
                else:
                    self.assertNotEqual(native_blocks["R1"], native_blocks["C1"])
                definitions, _ = components.read(
                    actual, case / "native/result.brd", case / "export", runtime
                )
                decoded = {item.id.value: item.footprint for item in definitions}
                self.assertEqual(
                    decoded["R0402"].definition_state, originals["R0402"].definition_state
                )
                blocks = Sources.resolved(decoded["C0402"]).text_blocks
                self.assertEqual(len(blocks), 1)
                self.assertEqual(blocks[0].height, height)
                if mode == "same":
                    self.assertEqual(blocks[0].index, 16)
                    self.assertEqual(
                        decoded["C0402"].definition_state, originals["C0402"].definition_state
                    )
                else:
                    self.assertNotEqual(blocks[0].index, 16)
                    self.assertNotEqual(
                        decoded["C0402"].definition_state, originals["C0402"].definition_state
                    )
