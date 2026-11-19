"""Unmanaged native layer values need no PlainEDA history or presence attachment."""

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
from plaineda.board.source import blank, from_data, load, write_source
from plaineda.core.transactions import content_digest
from plaineda.core.values import Units
from plaineda.native.allegro.board import stackups as board_stackups
from plaineda.native.allegro.board.audit import differences
from plaineda.native.allegro.board.observation import observe
from plaineda.native.allegro.board.port import AllegroBoardPort, bootstrap
from plaineda.native.allegro.board.technology import layers
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.skill import literal
from tests.native.test_board import retire


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardTechnologyTests(unittest.TestCase):
    def test_primary_six_layer_mixed_signal_plane_stackup_source_only_generation_two(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Board mixed signal/plane stackup evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)
        base = from_data(blank(unit="mm", accuracy=4))
        expected = replace(
            base,
            technology=m.BoardTechnology(
                layers=(
                    m.Layer("GND", function=m.LayerFunction.PLANE),
                    m.Layer("INNER1"),
                    m.Layer("INNER2"),
                    m.Layer("POWER", function=m.LayerFunction.PLANE),
                ),
                stackups=(
                    m.Stackup(
                        "PRIMARY", ("TOP", "GND", "INNER1", "INNER2", "POWER", "BOTTOM")
                    ),
                ),
            ),
        )
        source = write_source(expected, root / "authoring" / "board.toml")
        source_digest = content_digest(source)
        first = engine.build(source, root / "generation-1.brd", root / "state", port)

        reopened = port.observe_reopened(first, root / "generation-1-reopen")
        self.assertEqual(reopened.unknowns, ())
        self.assertEqual(compare(expected, reopened.board), ())
        raw = observe(first, root / "generation-1-raw", runtime)
        stackup = board_stackups.read(raw, Units("mm", 4))
        primary = next(item for item in stackup.effective_stackups if item.name == "PRIMARY")
        self.assertEqual(primary.layers, ("TOP", "GND", "INNER1", "INNER2", "POWER", "BOTTOM"))
        self.assertEqual(
            tuple((layer.name, layer.function) for layer in stackup.layers),
            (
                ("GND", m.LayerFunction.PLANE),
                ("INNER1", m.LayerFunction.SIGNAL),
                ("INNER2", m.LayerFunction.SIGNAL),
                ("POWER", m.LayerFunction.PLANE),
            ),
        )

        extracted = engine.extract(first, root / "generation-1-extracted", root / "state", port)
        self.assertEqual(content_digest(source), source_digest)
        self.assertEqual(compare(expected, load(extracted).value), ())
        retire(root, source.parent, "retired-generation-1-authoring")
        retire(root, first, "retired-generation-1.brd")

        second = engine.build(extracted, root / "generation-2.brd", root / "state", port)
        second_reopened = port.observe_reopened(second, root / "generation-2-reopen")
        self.assertEqual(second_reopened.unknowns, ())
        self.assertEqual(compare(expected, second_reopened.board), ())
        second_extracted = engine.extract(
            second, root / "generation-2-extracted", root / "state", port
        )
        self.assertEqual(compare(expected, load(second_extracted).value), ())

    def test_primary_three_layer_stackup_build_reopen_and_source_roundtrip(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Board primary multilayer evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)
        base = from_data(blank(unit="mm", accuracy=4))
        expected = replace(
            base,
            technology=m.BoardTechnology(
                layers=(m.Layer("INNER1"),),
                stackups=(m.Stackup("PRIMARY", ("TOP", "INNER1", "BOTTOM")),),
            ),
        )
        source_path = write_source(expected, root / "authoring" / "board.toml")
        native = engine.build(source_path, root / "generation-1.brd", root / "state", port)
        before_extract = content_digest(native)

        reopened = port.observe_reopened(native, root / "independent-reopen")
        self.assertEqual(reopened.unknowns, ())
        self.assertEqual(compare(expected, reopened.board), ())
        raw = observe(native, root / "raw-stackup-observation", runtime)
        observed_technology = board_stackups.read(raw, Units("mm", 4))
        primary = next(
            stack for stack in observed_technology.effective_stackups if stack.name == "PRIMARY"
        )
        self.assertEqual(primary.layers, ("TOP", "INNER1", "BOTTOM"))

        extracted = engine.extract(
            native, root / "extracted", root / "state", port
        )
        self.assertEqual(content_digest(native), before_extract)
        recovered = load(extracted)
        self.assertEqual(compare(expected, recovered.value), ())
        canonical = write_source(recovered.value, root / "canonical" / "board.toml")
        self.assertEqual(load(canonical).document, recovered.document)

    def test_conductivity_mho_per_cm_native_edit_and_two_unit_source_only_generations(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Board conductivity transport evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)
        required = (*BASE_FUNCTIONS, "axlXSectionGet", "axlXSectionSet", "axlXSectionModify")
        target = D("580001")
        observed_targets = []
        select = """
(setq layer nil)
(foreach candidate (axlXSectionGet nil 'all)
 (when (equal candidate->name "TOP") (setq layer candidate)))
(unless layer (error "LAYER_MISSING"))
"""
        save = (
            '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
            '(error "SAVE_FAILED"))'
        )

        for unit, accuracy in (("mm", 4), ("mil", 3)):
            with self.subTest(unit=unit, accuracy=accuracy):
                case = root / f"{unit}-{accuracy}"
                case.mkdir()
                authored = from_data(blank(unit=unit, accuracy=accuracy))
                source_path = write_source(authored, case / "authoring" / "board.toml")
                original = engine.build(source_path, case / "initial.brd", case / "state", port)
                before = observe(original, case / "before", runtime)
                defaults = layers(before)
                top_default = next(
                    layer.conductivity for layer in defaults.layers if layer.name == "TOP"
                )
                self.assertIsInstance(top_default, D)
                conductivity_edit_value = literal(f"{target} mho/cm")

                write_edit = (
                    f"\n(unless (axlXSectionSet layer (axlXSectionModify "
                    f"?conductivity {conductivity_edit_value})) "
                    '(error "CONDUCTIVITY_EDIT_FAILED"))\n'
                )

                runtime.run(
                    case / "edit",
                    select + write_edit + save,
                    source=original,
                    required=required,
                )
                edited = case / "edit" / "result.brd"
                live = layers(observe(edited, case / "edited-observation", runtime))
                actual = next(layer.conductivity for layer in live.layers if layer.name == "TOP")
                self.assertEqual(actual, target)
                observed_targets.append(actual)

                expected = replace(
                    authored,
                    technology=m.BoardTechnology(
                        layers=(m.Layer("TOP", conductivity=target),)
                    ),
                )
                extracted = engine.extract(
                    edited, case / "extracted", case / "state", port
                )
                self.assertEqual(compare(expected, load(extracted).value), ())

                conductivity_default_value = literal(f"{top_default} mho/cm")
                restore_edit = (
                    f"\n(unless (axlXSectionSet layer (axlXSectionModify "
                    f"?conductivity {conductivity_default_value})) "
                    '(error "CONDUCTIVITY_DEFAULT_RESTORE_FAILED"))\n'
                )

                runtime.run(
                    case / "restore-default",
                    select + restore_edit + save,
                    source=original,
                    required=required,
                )
                restored = observe(
                    case / "restore-default" / "result.brd",
                    case / "restored-observation",
                    runtime,
                )
                self.assertEqual(differences(before, restored), ())
                default_source = engine.extract(
                    case / "restore-default" / "result.brd",
                    case / "restored-source",
                    case / "state",
                    port,
                )
                self.assertEqual(load(default_source).value.technology, m.BoardTechnology())

                retire(case, case / "authoring", "retired-authoring")
                retire(case, original, "retired-initial.brd")
                retire(case, case / "edit", "retired-edit")
                retire(case, case / "restore-default", "retired-default")
                second = engine.build(extracted, case / "second.brd", case / "state", port)
                second_values = layers(observe(second, case / "second-observation", runtime))
                second_actual = next(
                    layer.conductivity for layer in second_values.layers if layer.name == "TOP"
                )
                self.assertEqual(second_actual, target)
                repeated = engine.extract(
                    second, case / "repeated", case / "state", port
                )
                self.assertEqual(compare(expected, load(repeated).value), ())

        self.assertEqual(observed_targets, [target, target])

    def test_etch_factor_build_edit_reopen_and_source_only_generation_two(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Board etch-factor transport evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)
        required = (*BASE_FUNCTIONS, "axlXSectionGet", "axlXSectionSet", "axlXSectionModify")
        authored = replace(
            from_data(blank(unit="mm", accuracy=4)),
            technology=m.BoardTechnology(
                layers=(m.Layer("TOP", etch_factor=D("120")),)
            ),
        )
        source_path = write_source(authored, root / "authored" / "board.toml")
        first = engine.build(source_path, root / "initial.brd", root / "state", port)
        source_digest = content_digest(source_path)
        first_digest = content_digest(first)
        observed = layers(observe(first, root / "initial-observation", runtime))
        self.assertEqual(
            next(layer.etch_factor for layer in observed.layers if layer.name == "TOP"), D("120")
        )

        edit = """
(setq layer nil)
(foreach candidate (axlXSectionGet nil 'all)
 (when (equal candidate->name "TOP") (setq layer candidate)))
(unless layer (error "LAYER_MISSING"))
(unless (axlXSectionSet layer (axlXSectionModify ?etchFactor 270))
 (error "ETCH_FACTOR_EDIT_FAILED"))
(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t)
 (error "SAVE_FAILED"))
"""
        runtime.run(root / "native-edit", edit, source=first, required=required)
        edited = root / "native-edit" / "result.brd"
        self.assertEqual(content_digest(source_path), source_digest)
        self.assertEqual(content_digest(first), first_digest)
        reopened = layers(observe(edited, root / "edited-observation", runtime))
        self.assertEqual(
            next(layer.etch_factor for layer in reopened.layers if layer.name == "TOP"), D("270")
        )

        expected = replace(
            authored,
            technology=m.BoardTechnology(
                layers=(m.Layer("TOP", etch_factor=D("270")),)
            ),
        )
        extracted = engine.extract(edited, root / "extracted", root / "state", port)
        self.assertEqual(compare(expected, load(extracted).value), ())

        retire(root, source_path.parent, "retired-authored")
        retire(root, first, "retired-initial.brd")
        retire(root, root / "native-edit", "retired-native-edit")
        second = engine.build(extracted, root / "second.brd", root / "state", port)
        second_layers = layers(observe(second, root / "second-observation", runtime))
        self.assertEqual(
            next(layer.etch_factor for layer in second_layers.layers if layer.name == "TOP"),
            D("270"),
        )
        repeated = engine.extract(second, root / "repeated", root / "state", port)
        self.assertEqual(compare(expected, load(repeated).value), ())

    def test_explicit_native_defaults_and_absence_build_and_extract_identically(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board by-value bootstrap evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)
        native_bootstrap = port._reference(from_data(blank()), root / "bootstrap")
        defaults = layers(native_bootstrap)
        source_a = write_source(from_data(blank()), root / "a/board.toml")
        source_b = write_source(
            replace(from_data(blank()), technology=defaults), root / "b/board.toml"
        )
        native_a = engine.build(source_a, root / "a.brd", root / "state", port)
        native_b = engine.build(source_b, root / "b.brd", root / "state", port)
        observed_a = observe(native_a, root / "observe-a", runtime)
        observed_b = observe(native_b, root / "observe-b", runtime)
        self.assertEqual(differences(observed_a, observed_b), ())
        for value in (observed_a, observed_b):
            names = dict(value.inventory)["attachments"]
            self.assertFalse(any(str(name).startswith("PLAINEDA_BOARD_") for name in names))
        extracted_a = engine.extract(native_a, root / "extracted-a", root / "state", port)
        extracted_b = engine.extract(native_b, root / "extracted-b", root / "state", port)
        self.assertEqual(load(extracted_a).document, load(extracted_b).document)
        self.assertEqual(load(extracted_b).value.technology, m.BoardTechnology())
        self.assertNotIn("technology", extracted_b.read_text())

    def test_unmanaged_layer_edit_and_equal_default_assignment_through_source_isolated_gen2(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board unmanaged technology evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)
        required = (*BASE_FUNCTIONS, "axlXSectionGet", "axlXSectionSet", "axlXSectionModify")
        runtime.run(
            root / "original",
            bootstrap(Units("mm", 4)),
            new_name="Unmanaged",
            new_kind="BOARD",
            required=(*BASE_FUNCTIONS, "axlDBChangeDesignUnits"),
        )
        original = root / "original/result.brd"
        guard = content_digest(original)
        before = observe(original, root / "before", runtime)
        self.assertFalse(
            any(
                str(name).startswith("PLAINEDA_BOARD_")
                for name in dict(before.inventory)["attachments"]
            )
        )
        select = """
(setq layer nil)
(foreach candidate (axlXSectionGet nil 'all)
 (when (equal candidate->name "TOP") (setq layer candidate)))
(unless layer (error "LAYER_MISSING"))
"""
        save = (
            '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
            '(error "SAVE_FAILED"))'
        )
        runtime.run(
            root / "equal-default",
            select
            + """
(unless (axlXSectionSet layer (axlXSectionModify
 ?width layer->width ?thickness layer->thickness ?siIgnore layer->siIgnore))
 (error "DEFAULT_SET_FAILED"))
"""
            + save,
            source=original,
            required=required,
        )
        assigned = observe(root / "equal-default/result.brd", root / "after-default", runtime)
        # No independently observable native authored-presence distinction.
        self.assertEqual(differences(before, assigned), ())
        equal_source = engine.extract(
            root / "equal-default/result.brd", root / "equal-extracted", root / "state", port
        )
        self.assertEqual(load(equal_source).value.technology, m.BoardTechnology())
        self.assertNotIn("technology", equal_source.read_text())
        runtime.run(
            root / "edit",
            select
            + """
(unless (axlXSectionSet layer (axlXSectionModify
 ?width 0.18 ?thickness 0.04 ?siIgnore t)) (error "EDIT_FAILED"))
"""
            + save,
            source=original,
            required=required,
        )
        edited = root / "edit/result.brd"
        edited_guard = content_digest(edited)
        expected = replace(
            from_data(blank()),
            technology=m.BoardTechnology(
                layers=(m.Layer("TOP", width=D(".18"), thickness=D(".04"), si_ignore=True),)
            ),
        )
        extracted = engine.extract(edited, root / "extracted", root / "state", port)
        self.assertEqual(compare(expected, load(extracted).value), ())
        self.assertEqual(content_digest(original), guard)
        self.assertEqual(content_digest(edited), edited_guard)
        retire(root, root / "original", "retired-original")
        retire(root, root / "equal-default", "retired-default")
        retire(root, root / "edit", "retired-edit")
        second = engine.build(extracted, root / "second.brd", root / "state", port)
        repeated = engine.extract(second, root / "repeated", root / "state", port)
        self.assertEqual(compare(expected, load(repeated).value), ())
