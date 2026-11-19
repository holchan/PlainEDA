"""Occurrence-local state must persist without modifying the package definition."""

import os
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from plaineda.board import engine
from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.source import load, write_source
from plaineda.core.geometry import Path as Contour
from plaineda.core.transactions import content_digest
from plaineda.native.allegro.board import connections
from plaineda.native.allegro.board.observation import observe
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.contacts import native_point, related
from plaineda.native.allegro.geometry_reader import read as read_geometry
from plaineda.native.allegro.observation import Foreign
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_reader import read_units
from tests.fixtures.board_component import component_board
from tests.fixtures.board_scale import occurrence_closure_board
from tests.native.test_board import retire


def native_test_root(name: str) -> Path:
    configured = os.environ.get("PLAINEDA_NATIVE_TEST_ROOT")
    parent = Path(configured) if configured else ROOT / ".plaineda/native-tests"
    root = parent / name / str(uuid4())
    root.mkdir(parents=True)
    return root


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardOccurrenceTests(unittest.TestCase):
    def test_integrated_occurrence_closure_on_four_definitions_and_twelve_placements(self):
        root = native_test_root("occurrence-closure")
        print(f"Board integrated occurrence closure evidence: {root}", flush=True)
        authored = occurrence_closure_board(root)
        source = write_source(authored, root / "authored/board.toml")
        source_guard = content_digest(source.parent)
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "first.brd", root / "state", port)
        native_guard = content_digest(first)

        initial = observe(first, root / "first-independent", runtime)
        design = initial.object(initial.root)
        packages = tuple(
            item
            for item in related(design.attributes.get("symdefs"), initial)
            if item.attributes.get("type") == "PACKAGE"
        )
        self.assertCountEqual(
            [item.attributes.get("name") for item in packages],
            ["R0402", "C0402", "U0402", "J0402"],
        )
        self.assertEqual(len(related(design.attributes.get("components"), initial)), 12)
        occurrences = {
            item.attributes.get("name"): initial.object(
                item.attributes.get("symbol").representation
            )
            for item in related(design.attributes.get("components"), initial)
        }
        self.assertEqual(
            dict(occurrences["R1"].properties or ()),
            {
                "FIXED": True,
                "BOARD_OCC_NOTE": "source-value",
                "BOARD_OCC_COUNT": "7",
                "SYMBOL_EDITED": True,
            },
        )
        self.assertEqual(
            dict(occurrences["J3"].properties or ()).get("FIXED"), True
        )

        pins = connections.pins(initial)
        self.assertEqual(
            set(pins),
            {f"{refdes}.{number}" for refdes in occurrences for number in ("1", "2")},
        )
        local_pin = pins["R1.2"]
        self.assertEqual(local_pin.attributes.get("name"), "LOCAL_R1_PAD")
        self.assertIs(local_pin.attributes.get("isExploded"), True)
        self.assertEqual(
            dict(local_pin.properties or ()).get("BOARD_PIN_NOTE"), "source-pin"
        )
        package_r0402 = next(item for item in packages if item.attributes.get("name") == "R0402")
        package_pin_two = next(
            pin
            for pin in related(package_r0402.attributes.get("pins"), initial)
            if pin.attributes.get("number") == "2"
        )
        self.assertEqual(package_pin_two.attributes.get("name"), "SMD_SHARED")

        terminal = pins["R1.1"]
        branch = terminal.attributes.get("branch")
        self.assertIsInstance(branch, Foreign)
        branch_children = related(
            initial.object(branch.representation).attributes.get("children"), initial
        )
        self.assertCountEqual(
            [child.attributes.get("objType") for child in branch_children],
            ["pin", "path", "via", "shape"],
        )
        route_path = next(
            child for child in branch_children if child.attributes.get("objType") == "path"
        )
        geometry = read_geometry(route_path, initial, read_units(initial))
        self.assertIsInstance(geometry, Contour)
        pin_origin = native_point(terminal.attributes.get("xy"), read_units(initial))
        route_vertices = {
            point
            for segment in geometry.segments
            for point in (segment.start, segment.end)
        }
        self.assertIn(pin_origin, route_vertices)

        runtime.run(
            root / "native-property-edit",
            "\n".join(
                (
                    "(setq selected nil)",
                    "(foreach component (axlDBGetDesign)->components "
                    '(when (equal component->name "R1") (setq selected component)))',
                    '(unless selected (error "COMPONENT_MISSING"))',
                    '(unless (axlDBDeleteProp selected->symbol "BOARD_OCC_NOTE") '
                    '(error "PROPERTY_DELETE_FAILED"))',
                    '(unless (axlDBAddProp (list selected->symbol) '
                    '(list (list "BOARD_OCC_NOTE" "native-closure-edit"))) '
                    '(error "PROPERTY_EDIT_FAILED"))',
                    '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
                    '(error "SAVE_FAILED"))',
                )
            ),
            source=first,
            required=(*BASE_FUNCTIONS, "axlDBDeleteProp", "axlDBAddProp"),
        )
        edited = root / "native-property-edit/result.brd"
        expected_components = (
            replace(
                authored.placement.components[0],
                properties=(
                    m.Property("BOARD_OCC_NOTE", "native-closure-edit"),
                    m.Property("BOARD_OCC_COUNT", 7),
                ),
            ),
            *authored.placement.components[1:],
        )
        expected = replace(
            authored, placement=m.BoardPlacement(expected_components)
        )
        extracted = engine.extract(edited, root / "extracted", root / "state", port)
        self.assertEqual(compare(expected, load(extracted).value), ())
        self.assertEqual(content_digest(source.parent), source_guard)
        self.assertEqual(content_digest(first), native_guard)

        for path, name in (
            (source.parent, "retired-authored"),
            (root / "definitions", "retired-definitions"),
            (root / "definition-state", "retired-definition-state"),
            (root / "state", "retired-state"),
            (root / "first-independent", "retired-first-independent"),
            (first, "retired-first.brd"),
            (root / "native-property-edit", "retired-native-property-edit"),
        ):
            retire(root, path, name)
        extracted_guard = content_digest(extracted.parent)
        second = engine.build(extracted, root / "second.brd", root / "second-state", port)
        repeated = engine.extract(second, root / "repeated", root / "second-state", port)
        self.assertEqual(compare(expected, load(repeated).value), ())
        self.assertEqual(content_digest(extracted.parent), extracted_guard)

    def test_fixed_occurrence_source_positive_generation_two(self):
        root = native_test_root("fixed-positive")
        print(f"Board fixed occurrence positive evidence: {root}", flush=True)
        authored = component_board(root, 2)
        first, second = authored.placement.components
        authored = replace(
            authored,
            placement=m.BoardPlacement((replace(first, fixed=True), second)),
            logical=m.BoardLogical((m.Net("SIGNAL", ("R1.1", "R2.1")),)),
        )
        source = write_source(authored, root / "authored/board.toml")
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        first_native = engine.build(source, root / "first.brd", root / "state", port)

        # Read the reopened native owner graph independently of extraction.
        observed = observe(first_native, root / "independent", runtime)
        owners = related(observed.object(observed.root).attributes.get("components"), observed)
        symbols = {
            owner.attributes.get("name"): observed.object(
                owner.attributes.get("symbol").representation
            )
            for owner in owners
        }
        self.assertEqual(set(symbols), {"R1", "R2"})
        for owner in owners:
            self.assertNotIn(("FIXED", True), owner.properties or ())
            self.assertEqual(
                ("FIXED", True) in (symbols[owner.attributes.get("name")].properties or ()),
                owner.attributes.get("name") == "R1",
            )

        extracted = engine.extract(first_native, root / "extracted", root / "state", port)
        self.assertEqual(compare(authored, load(extracted).value), ())

        # Retire every source/native input used for generation one. Generation two
        # is then built only from the extracted canonical source package.
        for path, name in (
            (source.parent, "retired-authored"),
            (root / "definition-source", "retired-definition-source"),
            (root / "source-state", "retired-source-state"),
            (root / "state", "retired-state"),
            (root / "independent", "retired-independent"),
            (first_native, "retired-first.brd"),
        ):
            retire(root, path, name)

        extracted_guard = content_digest(extracted.parent)
        second_native = engine.build(
            extracted, root / "second.brd", root / "second-state", port
        )
        reopened = engine.extract(
            second_native, root / "reopened", root / "second-state", port
        )
        self.assertEqual(compare(authored, load(reopened).value), ())
        self.assertEqual(content_digest(extracted.parent), extracted_guard)

    def test_fixed_occurrence_native_toggle_and_source_only_generation(self):
        root = native_test_root("fixed-toggle")
        print(f"Board fixed occurrence evidence: {root}", flush=True)
        authored = component_board(root, 2)
        first, second = authored.placement.components
        authored = replace(
            authored,
            placement=m.BoardPlacement((replace(first, fixed=True), second)),
            logical=m.BoardLogical((m.Net("SIGNAL", ("R1.1", "R2.1")),)),
        )
        source = write_source(authored, root / "authored/board.toml")
        guard = content_digest(source.parent)
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        native = engine.build(source, root / "first.brd", root / "state", port)
        native_guard = content_digest(native)
        initial = engine.extract(native, root / "initial", root / "state", port)
        self.assertEqual(compare(authored, load(initial).value), ())
        observed = observe(native, root / "independent", runtime)
        owners = related(observed.object(observed.root).attributes.get("components"), observed)
        for owner in owners:
            symbol = observed.object(owner.attributes.get("symbol").representation)
            self.assertNotIn(("FIXED", True), owner.properties or ())
            self.assertEqual(
                ("FIXED", True) in (symbol.properties or ()), owner.attributes.get("name") == "R1"
            )
        runtime.run(
            root / "edit",
            """
(foreach component (axlDBGetDesign)->components
 (cond
  ((equal component->name "R1")
   (unless (equal (axlDBIsFixed component->symbol) component->symbol) (error "FIX_OWNER"))
   (when (car (axlTransformObject component->symbol ?move (list 3 2))) (error "FIX_MOVED"))
   (unless (axlDBDeleteProp component->symbol "FIXED") (error "UNFIX_FAILED")))
  ((equal component->name "R2")
   (when (axlDBIsFixed component->symbol) (error "CONTROL_FIXED"))
   (unless (axlDBAddProp (list component->symbol) (list (list "FIXED" t))) (error "FIX_FAILED")))))
(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) (error "SAVE_FAILED"))
""",
            source=native,
            required=(
                *BASE_FUNCTIONS,
                "axlDBIsFixed",
                "axlDBDeleteProp",
                "axlDBAddProp",
                "axlTransformObject",
            ),
        )
        expected = replace(
            authored,
            placement=m.BoardPlacement((first, replace(second, fixed=True))),
        )
        extracted = engine.extract(
            root / "edit/result.brd", root / "extracted", root / "state", port
        )
        self.assertEqual(compare(expected, load(extracted).value), ())
        self.assertEqual(content_digest(source.parent), guard)
        self.assertEqual(content_digest(native), native_guard)
        self.assertEqual(
            load(initial).value.footprints[0].footprint.definition_state,
            load(extracted).value.footprints[0].footprint.definition_state,
        )
        for path, name in (
            (source.parent, "retired-authored"),
            (root / "definition-source", "retired-definition"),
            (root / "source-state", "retired-source-state"),
            (root / "state", "retired-state"),
            (root / "initial", "retired-initial"),
            (root / "edit", "retired-edit"),
            (root / "independent", "retired-independent"),
            (native, "retired-first.brd"),
        ):
            retire(root, path, name)
        source_guard = content_digest(extracted.parent)
        second_native = engine.build(extracted, root / "second.brd", root / "second-state", port)
        repeated = engine.extract(second_native, root / "repeated", root / "second-state", port)
        self.assertEqual(compare(expected, load(repeated).value), ())
        self.assertEqual(content_digest(extracted.parent), source_guard)
