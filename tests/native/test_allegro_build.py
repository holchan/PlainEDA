"""Opt-in source-isolated Allegro persistence tests using authored public fixtures."""

import os
import shutil
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.native.allegro.identities import entity_identity

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, freeze, load, table
from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId, Units
from plaineda.footprint import artwork_io
from plaineda.footprint.artwork import Arc, Artwork, Circle, Cubic, Entity, Kind, Line, Point
from plaineda.footprint.artwork import Path as Curve
from plaineda.footprint.contacts import Padstack, Pin
from plaineda.footprint.fillets import FilletContact, FilletPad, FilletPads, Fillets, Taper
from plaineda.footprint.grids import Grid, Grids, LayerGrid
from plaineda.footprint.package import blank, read
from plaineda.footprint.parameters import Display, Settings, Smoothing, TextBlock
from plaineda.footprint.properties import Definition
from plaineda.footprint.shape_parameters import (
    DynamicShapes,
    Hatch,
    ShapeConnection,
    ShapeOverride,
    Shapes,
    StaticShapes,
    ThermalWidth,
)
from plaineda.footprint.sources import Sources
from plaineda.footprint.test_preparation import (
    Displacement,
    PadstackChoice,
)
from plaineda.footprint.test_preparation import (
    TestGrid as PreparationGrid,
)
from plaineda.footprint.test_preparation import (
    TestLabels as PreparationLabels,
)
from plaineda.footprint.test_preparation import (
    TestPreparation as PreparationSettings,
)
from plaineda.footprint.test_preparation import (
    TestProbes as PreparationProbes,
)
from plaineda.footprint.text import Text
from plaineda.native.allegro import (
    artwork_reader,
    contact_reader,
    fillet_parameters,
    grids,
    presentation_reader,
    property_reader,
    settings,
    shape_overrides,
    shape_parameters,
    source_reader,
    test_preparation,
)
from plaineda.native.allegro.build import build
from plaineda.native.allegro.contacts import angle
from plaineda.native.allegro.extraction import extract
from plaineda.native.allegro.observation import Foreign, observe
from plaineda.native.allegro.observation import read as read_observation
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import verify as verify_sources
from plaineda.native.allegro.techfile_properties import parse_user_property_definitions
from tests.fixtures.board_component import component_sources
from tests.fixtures.legacy_footprint import create


def p(x, y):
    return Point(D(x), D(y))


def bind_sections(root, **locators):
    """Additional authored files participate only through explicit manifest bindings."""
    manifest = load(root / "footprint.toml")
    domains = table(manifest.require("domains"))
    for domain, locator in locators.items():
        domains = domains.with_field(domain, locator)
    (root / "footprint.toml").write_text(
        dumps(manifest.with_field("domains", domains)), encoding="utf-8"
    )


@unittest.skipUnless(
    os.environ.get("PLAINEDA_NATIVE_TESTS") == "1",
    "Set PLAINEDA_NATIVE_TESTS=1 to launch isolated Allegro sessions.",
)
class AllegroPersistenceTests(unittest.TestCase):
    def test_blank_footprint_extraction_modes_report_gap_and_publish_observed_source(self):
        runtime = Runtime.discover(timeout=120)
        root = ROOT / ".plaineda/native-tests/extraction-modes" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Blank Footprint extraction-mode evidence: {root}", flush=True)

        authored = Sources.empty(
            EntityId("footprint:blank-extraction"), "Blank extraction", Units("mm", 4)
        ).write(root / "blank-source", root / "source-state")
        built = build(authored, root / "result.dra", root / "build-state", runtime)
        input_digest = content_digest(built.output)
        reports = {}
        refusals = {}

        for mode in ("normal", "debug"):
            destination = root / mode
            state = root / f"{mode}-state"
            report_path = root / f"{mode}-report.toml"
            with self.subTest(mode=mode):
                try:
                    extracted = extract(
                        built.output,
                        destination,
                        state,
                        runtime,
                        mode=mode,
                        report_output=report_path,
                    )
                except PlainEDAError as exc:
                    report = load(report_path)
                    refusals[mode] = {
                        "error_code": exc.diagnostic.code,
                        "failed_stage": report.get("failed_stage"),
                        "error_location": report.get("error_location"),
                    }
                    continue
                self.assertTrue((extracted.root / "footprint.toml").is_file())
                report = load(report_path)
                reports[mode] = report
                self.assertEqual(report.require("operation_status"), "SUCCEEDED")
                self.assertTrue(report.require("canonical_source_published"))
                self.assertEqual(
                    report.require("hidden_unused_property_dictionary_completeness"),
                    "NOT_GUARANTEED",
                )
                self.assertEqual(
                    report.require("extraction_fidelity_scope"),
                    "OBSERVABLE_AND_REPRESENTABLE_FACTS",
                )
                self.assertFalse(report.require("full_fidelity_claimed"))
                self.assertTrue(report.require("input_unchanged"))

        self.assertEqual(refusals, {}, f"Extraction mode refusals: {refusals}")
        normal_source = read(root / "normal")
        debug_source = read(root / "debug")
        self.assertEqual(normal_source.semantic_state, debug_source.semantic_state)
        self.assertEqual(content_digest(built.output), input_digest)
        debug_stages = {
            row.require("name"): row.require("status") for row in reports["debug"].require("stages")
        }
        for stage in (
            "generation_1_source_write",
            "generation_1_build",
            "generation_1_reopen",
            "generation_1_comparison",
            "source_relocation",
            "generation_2_build",
            "generation_2_reopen",
            "generation_2_comparison",
            "canonical_source_publication",
        ):
            self.assertEqual(debug_stages[stage], "COMPLETED")
        normal_stages = {
            row.require("name"): row.require("status")
            for row in reports["normal"].require("stages")
        }
        self.assertEqual(normal_stages["canonical_source_publication"], "COMPLETED")
        self.assertEqual(normal_stages["generation_1_build"], "NOT_RUN")

    def test_r0402_extraction_modes_preserve_generated_quickview_and_rebuild_source_only(self):
        runtime = Runtime.discover(timeout=120)
        root = ROOT / ".plaineda/native-tests/extraction-modes" / str(uuid4())
        root.mkdir(parents=True)
        print(f"R0402 Footprint extraction-mode evidence: {root}", flush=True)

        authored = component_sources().write(root / "r0402-source", root / "source-state")
        built = build(authored, root / "result.dra", root / "build-state", runtime)
        input_digest = content_digest(built.output)
        reports = {}
        extracted_sources = {}

        for mode in ("normal", "debug"):
            destination = root / mode
            state = root / f"{mode}-state"
            report_path = root / f"{mode}-report.toml"
            with self.subTest(mode=mode):
                extracted = extract(
                    built.output,
                    destination,
                    state,
                    runtime,
                    mode=mode,
                    artifact_tier="diagnostics",
                    report_output=report_path,
                )
                self.assertTrue((extracted.root / "footprint.toml").is_file())
                report = load(report_path)
                reports[mode] = report
                self.assertEqual(report.require("operation_status"), "SUCCEEDED")
                self.assertTrue(report.require("canonical_source_published"))
                self.assertEqual(
                    report.require("hidden_unused_property_dictionary_completeness"),
                    "NOT_GUARANTEED",
                )
                self.assertEqual(
                    report.require("extraction_fidelity_scope"),
                    "OBSERVABLE_AND_REPRESENTABLE_FACTS",
                )
                self.assertFalse(report.require("full_fidelity_claimed"))
                self.assertTrue(report.require("input_unchanged"))
                extracted_sources[mode] = Sources.resolved(read(destination))

                preservation_path = next((state / "extractions").glob("*/preservation.toml"))
                preservation = load(preservation_path)
                attachments = {
                    row.require("surface"): row for row in preservation.require("surfaces")
                }
                for attachment in ("attachment._QuickViewJson", "attachment._QuickViewText"):
                    self.assertEqual(attachments[attachment].require("classification"), "DERIVED")

        self.assertEqual(
            verify_sources(extracted_sources["normal"], extracted_sources["debug"]),
            (),
        )
        recovered = extracted_sources["debug"]
        self.assertEqual({pin.number for pin in recovered.pins}, {"1", "2"})
        self.assertEqual(len(recovered.texts), 1)
        self.assertEqual(recovered.texts[0].value, "REF*")
        self.assertEqual(recovered.texts[0].block_number, 17)
        self.assertEqual(recovered.texts[0].font_style, None)
        self.assertEqual({padstack.name for padstack in recovered.padstacks}, {"R0402_PAD"})
        self.assertEqual(content_digest(built.output), input_digest)
        debug_stages = {
            row.require("name"): row.require("status") for row in reports["debug"].require("stages")
        }
        for stage in (
            "generation_1_source_write",
            "generation_1_build",
            "generation_1_reopen",
            "generation_1_comparison",
            "source_relocation",
            "generation_2_build",
            "generation_2_reopen",
            "generation_2_comparison",
            "canonical_source_publication",
        ):
            self.assertEqual(debug_stages[stage], "COMPLETED")
        normal_stages = {
            row.require("name"): row.require("status")
            for row in reports["normal"].require("stages")
        }
        self.assertEqual(normal_stages["canonical_source_publication"], "COMPLETED")
        self.assertEqual(normal_stages["generation_1_build"], "NOT_RUN")

    def test_internal_null_pads_preserve_defaults_and_readable_generations(self):
        runtime = Runtime.discover(timeout=90)
        for unit, accuracy in (("mm", 4), ("mil", 2), ("in", 4), ("um", 2)):
            with self.subTest(unit=unit):
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                print(f"Internal NULL-pad engine evidence: {root}", flush=True)
                authored = create(
                    root / "authored",
                    "Internal NULL pads",
                    root / "state",
                    units=Units(unit, accuracy),
                )
                q = authored.units.quantum
                if unit == "um":
                    # Exercise a placed pin with practical micrometer dimensions.
                    q *= 100
                design = authored.section("design").with_field(
                    "extents",
                    table(
                        freeze(
                            {
                                "min_x": -100000 * q,
                                "min_y": -100000 * q,
                                "max_x": 100000 * q,
                                "max_y": 100000 * q,
                            }
                        )
                    ),
                )
                (authored.root / "design.toml").write_text(dumps(design), encoding="utf-8")
                rows = [{"kind": "SURFACE", "material": "AIR", "thickness": 0}]
                for ordinal, name in enumerate(("TOP", "L2_NULL", "L3_INHERITED", "BOTTOM")):
                    if ordinal:
                        rows.append(
                            {"kind": "DIELECTRIC", "material": "FR-4", "thickness": 2000 * q}
                        )
                    rows.append(
                        {
                            "kind": "CONDUCTOR",
                            "name": name,
                            "material": "COPPER",
                            "thickness": 350 * q,
                        }
                    )
                rows.append({"kind": "SURFACE", "material": "AIR", "thickness": 0})
                for index, row in enumerate(rows):
                    row.update(id=f"layer:null-{index}", index=index)
                (authored.root / "technology.toml").write_text(
                    dumps(
                        table(
                            freeze(
                                {
                                    "schema": "plaineda/footprint-technology/1",
                                    "stackup": rows,
                                    "layers": [],
                                }
                            )
                        )
                    ),
                    encoding="utf-8",
                )
                directory = authored.root / "padstacks"
                directory.mkdir()
                defaults = [
                    {
                        "selector": layer,
                        "category": category,
                        "shape": "CIRCLE",
                        "offset_x": 0,
                        "offset_y": 0,
                        "diameter": (2000 + ordinal * 1000) * q,
                    }
                    for layer in ("TOP", "BOTTOM", "DEFAULT_INTERNAL")
                    for ordinal, category in enumerate(("REGULAR", "ANTIPAD", "THERMAL"))
                ]
                drill = {"kind": "CIRCLE_DRILL", "diameter": 500 * q, "plating": "PLATED"}
                if unit in {"mm", "in"}:
                    drill["symbol"] = {
                        "shape": "CIRCLE",
                        "width": 750 * q,
                        "height": 750 * q,
                        "characters": "+",
                    }
                pins = []
                for ordinal, categories in enumerate(
                    (
                        ("REGULAR", "ANTIPAD", "THERMAL"),
                        ("REGULAR",),
                        ("ANTIPAD",),
                        ("THERMAL",),
                    )
                ):
                    key = "all" if len(categories) == 3 else categories[0].lower()
                    pads = [
                        *defaults,
                        *(
                            {
                                "selector": "L2_NULL",
                                "category": category,
                                "shape": "NULL",
                                "offset_x": 0,
                                "offset_y": 0,
                            }
                            for category in categories
                        ),
                    ]
                    if key == "regular":
                        pads.append(
                            {
                                "selector": "L3_INHERITED",
                                "category": "REGULAR",
                                "shape": "CIRCLE",
                                "diameter": 5000 * q,
                                "offset_x": 0,
                                "offset_y": 0,
                            }
                        )
                    identity = "padstack:null-" + key
                    (directory / (key + ".toml")).write_text(
                        dumps(
                            table(
                                freeze(
                                    {
                                        "schema": "plaineda/footprint-padstack/1",
                                        "id": identity,
                                        "name": "Null_" + key.capitalize(),
                                        "usage": "THROUGH_PIN",
                                        "drill": drill,
                                        "pads": pads,
                                    }
                                )
                            )
                        ),
                        encoding="utf-8",
                    )
                    pins.append(
                        {
                            "id": "pin:null-" + key,
                            "index": ordinal,
                            "kind": "NUMBERED",
                            "number": str(ordinal + 1),
                            "padstack": identity,
                            "x": ordinal * 7000 * q,
                            "y": 0,
                            "rotation": 0,
                            "mirrored": False,
                        }
                    )
                (authored.root / "pins.toml").write_text(
                    dumps(
                        table(
                            freeze(
                                {
                                    "schema": "plaineda/footprint-pins/1",
                                    "pins": pins,
                                }
                            )
                        )
                    ),
                    encoding="utf-8",
                )
                domains = (
                    table(authored.manifest.require("domains"))
                    .with_field(
                        "padstacks",
                        tuple(
                            p.relative_to(authored.root).as_posix()
                            for p in sorted((authored.root / "padstacks").glob("*.toml"))
                        ),
                    )
                    .with_field("technology", "technology.toml")
                    .with_field("pins", "pins.toml")
                )
                if unit == "mm":
                    parameters = (
                        Settings()
                        .document()
                        .with_field(
                            "text_blocks",
                            (
                                table(
                                    freeze(
                                        {
                                            "id": "textblock:reference",
                                            "index": 16,
                                            "width": 1,
                                            "height": 1,
                                            "line_width": D("0.1"),
                                            "character_spacing": D("0.1"),
                                            "line_spacing": 2,
                                        }
                                    )
                                ),
                            ),
                        )
                    )
                    texts = table(
                        freeze(
                            {
                                "schema": "plaineda/footprint-text/1",
                                "texts": [
                                    {
                                        "id": "text:reference",
                                        "index": 0,
                                        "value": "REF*",
                                        "x": 0,
                                        "y": -1,
                                        "rotation": 0,
                                        "mirrored": False,
                                        "layer": "REF DES/ASSEMBLY_TOP",
                                        "text_block": "textblock:reference",
                                    }
                                ],
                            }
                        )
                    )
                    (authored.root / "parameters.toml").write_text(
                        dumps(parameters), encoding="utf-8"
                    )
                    (authored.root / "text.toml").write_text(dumps(texts), encoding="utf-8")
                    domains = domains.with_field("parameters", "parameters.toml").with_field(
                        "text", "text.toml"
                    )
                (authored.root / "footprint.toml").write_text(
                    dumps(authored.manifest.with_field("domains", domains)), encoding="utf-8"
                )
                authored = read(authored.root)
                before = content_digest(authored.root)
                initial = build(authored, root / "initial.dra", root / "state", runtime)
                decoded = source_reader.read(
                    read_observation(initial.diagnostics / "reopen/observation.sexp"),
                    authored.id,
                    authored.name,
                ).sources
                self.assertEqual(
                    tuple(recipe.document(compact=False) for recipe in decoded.padstacks),
                    tuple(
                        Padstack.read(item.document).document(compact=False)
                        for item in authored.padstacks
                    ),
                )
                for generation in ("recovered", "repeated"):
                    package = decoded.write(root / generation, root / "state")
                    result = build(package, root / (generation + ".dra"), root / "state", runtime)
                    actual = source_reader.read(
                        read_observation(result.diagnostics / "reopen/observation.sexp"),
                        authored.id,
                        authored.name,
                    ).sources
                    self.assertEqual(verify_sources(decoded, actual), ())
                    self.assertEqual(decoded.documents(), actual.documents())
                self.assertEqual(content_digest(authored.root), before)
                if unit == "mm":
                    compiled = build(
                        authored,
                        root / "compiled",
                        root / "state",
                        runtime,
                        library=True,
                        native_name="null-pads",
                    )
                    self.assertTrue((compiled.library / "null-pads.psm").is_file())
                    self.assertEqual(len(tuple(compiled.library.glob("*.pad"))), 4)
                    self.assertEqual(content_digest(authored.root), before)

    def test_test_preparation_preserves_recipes_units_and_readable_generations(self):
        runtime = Runtime.discover(timeout=90)
        for index, (unit, accuracy) in enumerate((("mm", 4), ("mil", 2), ("in", 4), ("um", 2))):
            with self.subTest(unit=unit):
                units, flag = Units(unit, accuracy), index % 2 == 0
                q = units.quantum
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                print(f"Test preparation native evidence: {root}", flush=True)
                authored = create(
                    root / "authored", "Test preparation", root / "state", units=units
                )
                directory = authored.root / "padstacks"
                directory.mkdir()
                for name, usage in (("probe", "SMD"), ("via", "THROUGH_VIA")):
                    probe_layers = ("BOTTOM",) if index == 1 else ("TOP",)
                    recipe = table(
                        freeze(
                            {
                                "schema": "plaineda/footprint-padstack/1",
                                "id": "padstack:test-" + name,
                                "name": "Test_" + name.capitalize(),
                                "usage": usage,
                                "drill": {"kind": "NONE"}
                                if usage == "SMD"
                                else {
                                    "kind": "CIRCLE_DRILL",
                                    "diameter": 500 * q,
                                    "plating": "PLATED",
                                },
                                "pads": [
                                    {
                                        "selector": selector,
                                        "category": "REGULAR",
                                        "shape": "CIRCLE",
                                        "diameter": 2000 * q,
                                        "offset_x": 0,
                                        "offset_y": 0,
                                    }
                                    for selector in (
                                        probe_layers if usage == "SMD" else ("TOP", "BOTTOM")
                                    )
                                ],
                            }
                        )
                    )
                    (directory / (name + ".toml")).write_text(dumps(recipe), encoding="utf-8")
                requested = PreparationSettings(
                    side=("TOP", "BOTTOM", "EITHER", "TOP")[index],
                    method=("SINGLE", "NODE", "FLOOD", "SINGLE")[index],
                    pin_type=("INPUT", "OUTPUT", "VIA", "POINT")[index],
                    allow_under_components=flag,
                    auto_insert=not flag,
                    bare_board=flag,
                    direct_test=not flag,
                    incremental=flag,
                    replace_vias=not flag,
                    unused_pins=False,
                    minimum_spacing=789 * q,
                    displacement=Displacement(123 * q, 234 * q),
                    grid=PreparationGrid(12 * q, 34 * q),
                    probes=PreparationProbes(
                        ("SMD", "THROUGH", "EITHER", "EITHER")[index],
                        456 * q,
                        PadstackChoice(EntityId("padstack:test-probe"))
                        if index not in {1, 2}
                        else PadstackChoice(),
                        PadstackChoice(EntityId("padstack:test-via"))
                        if index != 0
                        else PadstackChoice(),
                    ),
                    labels=PreparationLabels(flag, not flag, -56 * q, 78 * q, index * 90),
                )
                (authored.root / "parameters.toml").write_text(
                    dumps(Settings(test_preparation=requested).document()), encoding="utf-8"
                )
                manifest = authored.manifest.with_field(
                    "domains",
                    table(authored.manifest.require("domains"))
                    .with_field("parameters", "parameters.toml")
                    .with_field(
                        "padstacks",
                        tuple(
                            p.relative_to(authored.root).as_posix()
                            for p in sorted((authored.root / "padstacks").glob("*.toml"))
                        ),
                    ),
                )
                (authored.root / "footprint.toml").write_text(dumps(manifest), encoding="utf-8")
                authored = read(authored.root)
                before = content_digest(authored.root)
                initial = build(authored, root / "initial.dra", root / "state", runtime)
                observed = read_observation(initial.diagnostics / "reopen/observation.sexp")
                recipes = tuple(Padstack.read(item.document) for item in authored.padstacks)
                self.assertEqual(test_preparation.read(observed, units, recipes), requested)
                decoded = source_reader.read(observed, authored.id, authored.name).sources
                self.assertEqual(decoded.settings.test_preparation, requested)
                for generation in ("recovered", "repeated"):
                    package = decoded.write(root / generation, root / "state")
                    result = build(package, root / (generation + ".dra"), root / "state", runtime)
                    actual = source_reader.read(
                        read_observation(result.diagnostics / "reopen/observation.sexp"),
                        authored.id,
                        authored.name,
                    ).sources
                    self.assertEqual(verify_sources(decoded, actual), ())
                    self.assertEqual(decoded.documents(), actual.documents())
                cleared = replace(
                    decoded,
                    settings=replace(
                        decoded.settings,
                        test_preparation=replace(
                            requested,
                            pin_type="PIN",
                            minimum_spacing=D(0),
                            displacement=Displacement(D(0), D(0)),
                            grid=PreparationGrid(D(0), D(0)),
                            labels=PreparationLabels(False, False, D(0), D(0), 0),
                            probes=PreparationProbes(
                                "SMD" if flag else "THROUGH",
                                D(0),
                                PadstackChoice(),
                                PadstackChoice(),
                            ),
                        ),
                    ),
                )
                package = cleared.write(root / "cleared", root / "state")
                result = build(package, root / "cleared.dra", root / "state", runtime)
                actual = source_reader.read(
                    read_observation(result.diagnostics / "reopen/observation.sexp"),
                    authored.id,
                    authored.name,
                ).sources
                self.assertEqual(verify_sources(cleared, actual), ())
                self.assertEqual(cleared.documents(), actual.documents())
                self.assertEqual(content_digest(authored.root), before)

    def test_sparse_test_preferences_preserve_sources_and_existing_destination(self):
        runtime = Runtime.discover(timeout=90)
        for label, requested, expected in (
            (
                "range",
                PreparationSettings(displacement=Displacement(minimum=D(9999))),
                "INVALID_TEST_DISPLACEMENT",
            ),
            (
                "side",
                PreparationSettings(
                    probes=PreparationProbes(
                        "EITHER", padstack=PadstackChoice(EntityId("MISSING_PROBE_PAD"))
                    )
                ),
                "INVALID_TEST_PADSTACK",
            ),
        ):
            with self.subTest(label=label):
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                print(f"Sparse test preference refusal evidence: {root}", flush=True)
                directory = root / "authored"
                shutil.copytree(ROOT / "docs/examples/footprint/contacts-basics", directory)
                (directory / "parameters.toml").write_text(
                    dumps(Settings(test_preparation=requested).document()), encoding="utf-8"
                )
                bind_sections(directory, parameters="parameters.toml")
                before = content_digest(directory)
                destination = root / "existing.dra"
                destination.write_bytes(b"previous native work")
                with self.assertRaises(PlainEDAError) as caught:
                    authored = read(directory)
                    build(authored, destination, root / "state", runtime, replace=True)
                self.assertEqual(caught.exception.diagnostic.code, expected)
                self.assertEqual(content_digest(directory), before)
                self.assertEqual(destination.read_bytes(), b"previous native work")

    def test_shape_overrides_preserve_sparse_presence_and_converge_in_each_unit(self):
        runtime = Runtime.discover(timeout=90)
        for index, (unit, accuracy) in enumerate((("mm", 4), ("mil", 2), ("in", 4), ("um", 2))):
            with self.subTest(unit=unit):
                units = Units(unit, accuracy)
                q = units.quantum
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                print(f"Shape override native evidence: {root}", flush=True)
                full = DynamicShapes(
                    minimum_aperture=345 * q,
                    suppress_below_length=678 * q,
                    combine_pin_voids_distance=89 * q,
                    acute_corners="CHAMFERED",
                    hatch=Hatch(
                        2346 * q,
                        123 * q,
                        678 * q,
                        D("11.123") if index else D(0),
                        124 * q,
                        789 * q,
                        D("22.456"),
                        p(123 * q, -234 * q) if index else p(0, 0),
                        index % 2 == 0,
                    ),
                    pins=ShapeConnection(
                        "THERMAL_ANTIPAD",
                        thermal="EIGHT_WAY",
                        minimum_connections=5,
                        maximum_connections=7,
                    ),
                    smd=ShapeConnection(
                        "DRC", thermal="DIAGONAL", minimum_connections=1, maximum_connections=3
                    ),
                    vias=ShapeConnection(
                        "DRC", thermal="FULL_CONTACT", minimum_connections=1, maximum_connections=2
                    ),
                    thermal_width=ThermalWidth(index % 2 == 0, index % 2 != 0, 456 * q, 123 * q),
                )
                requested = Shapes(
                    overrides=(
                        ShapeOverride("ETCH/TOP", full, "HIGH"),
                        ShapeOverride(
                            "ETCH/BOTTOM",
                            DynamicShapes(
                                thermal_width=ThermalWidth(
                                    use_fixed_width=False, extra_width=789 * q
                                ),
                            ),
                            "OFF",
                        ),
                        ShapeOverride(
                            "ETCH/L2_SIG",
                            DynamicShapes(
                                thermal_width=ThermalWidth(use_hatch_width=False),
                            ),
                        ),
                        ShapeOverride(
                            "ETCH/L3_GND",
                            DynamicShapes(
                                pins=ShapeConnection(
                                    thermal="EIGHT_WAY",
                                    minimum_connections=6,
                                    maximum_connections=7,
                                ),
                            ),
                        ),
                    )
                )
                authored = create(
                    root / "authored", "Shape layer defaults", root / "state", units=units
                )
                rows = [{"kind": "SURFACE", "material": "AIR", "thickness": 0}]
                for ordinal, (name, kind) in enumerate(
                    (
                        ("TOP", "CONDUCTOR"),
                        ("L2_SIG", "CONDUCTOR"),
                        ("L3_GND", "PLANE"),
                        ("BOTTOM", "CONDUCTOR"),
                    )
                ):
                    if ordinal:
                        rows.append(
                            {"kind": "DIELECTRIC", "material": "FR-4", "thickness": 2000 * q}
                        )
                    rows.append(
                        {"kind": kind, "name": name, "material": "COPPER", "thickness": 350 * q}
                    )
                rows.append({"kind": "SURFACE", "material": "AIR", "thickness": 0})
                for position, row in enumerate(rows):
                    row.update(id=f"layer:shape-{position}", index=position)
                (authored.root / "technology.toml").write_text(
                    dumps(
                        table(
                            freeze(
                                {
                                    "schema": "plaineda/footprint-technology/1",
                                    "stackup": rows,
                                    "layers": [],
                                }
                            )
                        )
                    ),
                    encoding="utf-8",
                )
                (authored.root / "parameters.toml").write_text(
                    dumps(Settings(shapes=requested).document()), encoding="utf-8"
                )
                manifest = authored.manifest.with_field(
                    "domains",
                    table(authored.manifest.require("domains"))
                    .with_field("parameters", "parameters.toml")
                    .with_field("technology", "technology.toml"),
                )
                (authored.root / "footprint.toml").write_text(dumps(manifest), encoding="utf-8")
                authored = read(authored.root)
                before = content_digest(authored.root)
                initial = build(authored, root / "initial.dra", root / "state", runtime)
                observed = read_observation(initial.diagnostics / "reopen/observation.sexp")
                self.assertEqual(shape_overrides.read(observed, units), requested.overrides)
                decoded = source_reader.read(observed, authored.id, authored.name).sources
                self.assertEqual(decoded.settings.shapes.overrides, requested.overrides)
                self.assertFalse(decoded.settings.shapes.dynamic.thermal_width.use_fixed_width)
                for generation in ("recovered", "repeated"):
                    package = decoded.write(root / generation, root / "state")
                    result = build(package, root / (generation + ".dra"), root / "state", runtime)
                    actual = source_reader.read(
                        read_observation(result.diagnostics / "reopen/observation.sexp"),
                        authored.id,
                        authored.name,
                    ).sources
                    self.assertEqual(verify_sources(decoded, actual), ())
                    self.assertEqual(actual.technology.document(), decoded.technology.document())
                self.assertEqual(content_digest(authored.root), before)

    def test_shape_group_ownership_preserves_equal_locals_and_converges_in_each_unit(self):
        runtime = Runtime.discover(timeout=90)
        for index, (unit, accuracy) in enumerate((("mm", 4), ("mil", 2), ("in", 4), ("um", 2))):
            with self.subTest(unit=unit):
                units = Units(unit, accuracy)
                q = units.quantum
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                print(f"Shape group ownership native evidence: {root}", flush=True)
                full = DynamicShapes(
                    minimum_aperture=345 * q,
                    suppress_below_length=678 * q,
                    combine_pin_voids_distance=89 * q,
                    acute_corners="CHAMFERED",
                    hatch=Hatch(
                        2346 * q,
                        123 * q,
                        678 * q,
                        D("11.123") if index else D(0),
                        124 * q,
                        789 * q,
                        D("22.456"),
                        p(123 * q, -234 * q) if index else p(0, 0),
                        index % 2 == 0,
                    ),
                    pins=ShapeConnection(
                        "THERMAL_ANTIPAD",
                        thermal="EIGHT_WAY",
                        minimum_connections=5,
                        maximum_connections=7,
                    ),
                    smd=ShapeConnection(
                        "DRC", thermal="DIAGONAL", minimum_connections=1, maximum_connections=3
                    ),
                    vias=ShapeConnection(
                        "DRC", thermal="FULL_CONTACT", minimum_connections=1, maximum_connections=2
                    ),
                    thermal_width=ThermalWidth(index % 2 == 0, index % 2 != 0, 456 * q, 123 * q),
                )
                requested = Shapes(
                    overrides=(
                        ShapeOverride("OUTER", full, "HIGH"),
                        ShapeOverride(
                            "INNER_SIGNAL",
                            DynamicShapes(
                                thermal_width=ThermalWidth(
                                    use_hatch_width=False, extra_width=56 * q
                                ),
                            ),
                        ),
                        ShapeOverride(
                            "INNER_PLANE",
                            DynamicShapes(
                                hatch=Hatch(
                                    line_width_1=30 * q, line_spacing_1=60 * q, line_angle_1=D(0)
                                ),
                            ),
                        ),
                        ShapeOverride("ETCH/TOP", full, "HIGH"),
                        ShapeOverride(
                            "ETCH/BOTTOM",
                            DynamicShapes(
                                thermal_width=ThermalWidth(
                                    use_fixed_width=False, extra_width=789 * q
                                ),
                            ),
                            "OFF",
                        ),
                        ShapeOverride(
                            "ETCH/L2_SIG",
                            DynamicShapes(
                                thermal_width=ThermalWidth(use_hatch_width=False),
                            ),
                        ),
                        ShapeOverride(
                            "ETCH/L3_GND",
                            DynamicShapes(
                                pins=ShapeConnection(
                                    thermal="EIGHT_WAY",
                                    minimum_connections=6,
                                    maximum_connections=7,
                                ),
                            ),
                        ),
                    )
                )
                authored = create(
                    root / "authored", "Shape layer defaults", root / "state", units=units
                )
                rows = [{"kind": "SURFACE", "material": "AIR", "thickness": 0}]
                for ordinal, (name, kind) in enumerate(
                    (
                        ("TOP", "CONDUCTOR"),
                        ("L2_SIG", "CONDUCTOR"),
                        ("L3_GND", "PLANE"),
                        ("BOTTOM", "CONDUCTOR"),
                    )
                ):
                    if ordinal:
                        rows.append(
                            {"kind": "DIELECTRIC", "material": "FR-4", "thickness": 2000 * q}
                        )
                    rows.append(
                        {
                            "kind": kind,
                            "name": name,
                            "material": "COPPER",
                            "negative": name == "L2_SIG" or name == "L3_GND" and index % 2 == 0,
                            "thickness": 350 * q,
                        }
                    )
                rows.append({"kind": "SURFACE", "material": "AIR", "thickness": 0})
                for position, row in enumerate(rows):
                    row.update(id=f"layer:shape-{position}", index=position)
                (authored.root / "technology.toml").write_text(
                    dumps(
                        table(
                            freeze(
                                {
                                    "schema": "plaineda/footprint-technology/1",
                                    "stackup": rows,
                                    "layers": [],
                                }
                            )
                        )
                    ),
                    encoding="utf-8",
                )
                (authored.root / "parameters.toml").write_text(
                    dumps(Settings(shapes=requested).document()), encoding="utf-8"
                )
                manifest = authored.manifest.with_field(
                    "domains",
                    table(authored.manifest.require("domains"))
                    .with_field("parameters", "parameters.toml")
                    .with_field("technology", "technology.toml"),
                )
                (authored.root / "footprint.toml").write_text(dumps(manifest), encoding="utf-8")
                authored = read(authored.root)
                before = content_digest(authored.root)
                initial = build(authored, root / "initial.dra", root / "state", runtime)
                observed = read_observation(initial.diagnostics / "reopen/observation.sexp")
                self.assertEqual(shape_overrides.read(observed, units), requested.overrides)
                decoded = source_reader.read(observed, authored.id, authored.name).sources
                self.assertEqual(decoded.settings.shapes.overrides, requested.overrides)
                self.assertFalse(decoded.settings.shapes.dynamic.thermal_width.use_fixed_width)
                for generation in ("recovered", "repeated"):
                    package = decoded.write(root / generation, root / "state")
                    result = build(package, root / (generation + ".dra"), root / "state", runtime)
                    actual = source_reader.read(
                        read_observation(result.diagnostics / "reopen/observation.sexp"),
                        authored.id,
                        authored.name,
                    ).sources
                    self.assertEqual(verify_sources(decoded, actual), ())
                    self.assertEqual(actual.technology.document(), decoded.technology.document())
                self.assertEqual(content_digest(authored.root), before)

    def test_shape_ownership_at_count_and_hatch_limits(self):
        runtime = Runtime.discover(timeout=90)
        for unit, accuracy in (("mm", 4), ("mil", 2), ("in", 4), ("um", 2)):
            with self.subTest(unit=unit):
                units = Units(unit, accuracy)
                q = units.quantum
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                print(f"Shape ownership limits native evidence: {root}", flush=True)
                width = 0 * q if unit == "mm" else q
                hatch = Hatch(q, width, 2 * q, D(0), width, 3 * q, D(90))
                requested = Shapes(
                    overrides=(
                        ShapeOverride(
                            "OUTER",
                            DynamicShapes(
                                hatch=hatch,
                                pins=ShapeConnection(
                                    thermal="EIGHT_WAY",
                                    minimum_connections=1,
                                    maximum_connections=8,
                                ),
                                thermal_width=ThermalWidth(
                                    use_hatch_width=False, use_fixed_width=False
                                ),
                            ),
                        ),
                        ShapeOverride(
                            "ETCH/TOP",
                            DynamicShapes(
                                pins=ShapeConnection(maximum_connections=1),
                                thermal_width=ThermalWidth(use_hatch_width=False),
                            ),
                        ),
                        ShapeOverride(
                            "ETCH/BOTTOM",
                            DynamicShapes(
                                hatch=hatch,
                                pins=ShapeConnection(minimum_connections=1),
                            ),
                        ),
                    )
                )
                authored = create(
                    root / "authored", "Shape ownership limits", root / "state", units=units
                )
                (authored.root / "parameters.toml").write_text(
                    dumps(Settings(shapes=requested).document()), encoding="utf-8"
                )
                manifest = authored.manifest.with_field(
                    "domains",
                    table(authored.manifest.require("domains")).with_field(
                        "parameters", "parameters.toml"
                    ),
                )
                (authored.root / "footprint.toml").write_text(dumps(manifest), encoding="utf-8")
                authored = read(authored.root)
                before = content_digest(authored.root)
                initial = build(authored, root / "initial.dra", root / "state", runtime)
                observation = read_observation(initial.diagnostics / "reopen/observation.sexp")
                self.assertEqual(shape_overrides.read(observation, units), requested.overrides)
                decoded = source_reader.read(observation, authored.id, authored.name).sources
                rebuilt = build(
                    decoded.write(root / "recovered", root / "state"),
                    root / "recovered.dra",
                    root / "state",
                    runtime,
                )
                actual = source_reader.read(
                    read_observation(rebuilt.diagnostics / "reopen/observation.sexp"),
                    authored.id,
                    authored.name,
                ).sources
                self.assertEqual(verify_sources(decoded, actual), ())
                self.assertEqual(actual, decoded)
                self.assertEqual(content_digest(authored.root), before)

    def test_sparse_shape_override_conflicts_preserve_source_and_destination(self):
        runtime = Runtime.discover(timeout=90)
        for controls, expected in (
            (DynamicShapes(hatch=Hatch(border_width=D("0.0003"))), "INVALID_SHAPE_HATCH"),
            (DynamicShapes(hatch=Hatch(border_width=D(0))), "NATIVE_CAPABILITY_UNAVAILABLE"),
            (DynamicShapes(hatch=Hatch(line_angle_1=D(0))), "NATIVE_CAPABILITY_UNAVAILABLE"),
            (
                DynamicShapes(hatch=Hatch(line_width_2=D("0.01"), line_spacing_2=D("0.02"))),
                "NATIVE_CAPABILITY_UNAVAILABLE",
            ),
            (DynamicShapes(pins=ShapeConnection(minimum_connections=5)), "INVALID_SHAPE_THERMALS"),
        ):
            with self.subTest(expected=expected):
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                print(f"Sparse shape conflict evidence: {root}", flush=True)
                authored = create(
                    root / "authored", "Sparse shape conflict", root / "state", units=Units("mm", 4)
                )
                (authored.root / "parameters.toml").write_text(
                    dumps(
                        Settings(
                            shapes=Shapes(
                                overrides=(ShapeOverride("ETCH/TOP", controls),),
                            )
                        ).document()
                    ),
                    encoding="utf-8",
                )
                manifest = authored.manifest.with_field(
                    "domains",
                    table(authored.manifest.require("domains")).with_field(
                        "parameters", "parameters.toml"
                    ),
                )
                (authored.root / "footprint.toml").write_text(dumps(manifest), encoding="utf-8")
                authored = read(authored.root)
                before = content_digest(authored.root)
                destination = root / "existing.dra"
                destination.write_bytes(b"previous native work")
                with self.assertRaises(PlainEDAError) as caught:
                    build(authored, destination, root / "state", runtime, replace=True)
                self.assertEqual(caught.exception.diagnostic.code, expected)
                self.assertEqual(destination.read_bytes(), b"previous native work")
                self.assertEqual(content_digest(authored.root), before)

    def test_grid_origins_and_ordered_patterns_converge_in_each_unit(self):
        runtime = Runtime.discover(timeout=90)
        for unit, accuracy in (("mm", 4), ("mil", 2), ("in", 4), ("um", 2)):
            with self.subTest(unit=unit):
                units = Units(unit, accuracy)
                q = units.quantum
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                print(f"Grid native evidence: {root}", flush=True)
                requested = Grids(
                    Grid(0 * q, -789 * q, (123 * q,), (456 * q,)),
                    (
                        LayerGrid(
                            "ETCH/TOP",
                            Grid(
                                -789 * q, 890 * q, (234 * q, 345 * q), (456 * q, 567 * q, 678 * q)
                            ),
                        ),
                        LayerGrid(
                            "ETCH/BOTTOM", Grid(890 * q, -789 * q, (789 * q,), (123 * q, 234 * q))
                        ),
                    ),
                )
                authored = create(root / "authored", "Editing grids", root / "state", units=units)
                (authored.root / "parameters.toml").write_text(
                    dumps(Settings(grids=requested).document()), encoding="utf-8"
                )
                manifest = authored.manifest.with_field(
                    "domains",
                    table(authored.manifest.require("domains")).with_field(
                        "parameters", "parameters.toml"
                    ),
                )
                (authored.root / "footprint.toml").write_text(dumps(manifest), encoding="utf-8")
                authored = read(authored.root)
                before = content_digest(authored.root)
                initial = build(authored, root / "initial.dra", root / "state", runtime)
                observed = read_observation(initial.diagnostics / "reopen/observation.sexp")
                self.assertEqual(grids.read(observed, units), requested)
                decoded = source_reader.read(observed, authored.id, authored.name).sources
                for generation in ("recovered", "repeated"):
                    package = decoded.write(root / generation, root / "state")
                    result = build(package, root / (generation + ".dra"), root / "state", runtime)
                    actual = source_reader.read(
                        read_observation(result.diagnostics / "reopen/observation.sexp"),
                        authored.id,
                        authored.name,
                    ).sources
                    self.assertEqual(verify_sources(decoded, actual), ())
                    self.assertEqual(actual, decoded)
                self.assertEqual(content_digest(authored.root), before)

    def test_fillet_controls_preserve_all_fields_units_and_readable_generations(self):
        runtime = Runtime.discover(timeout=90)
        for index, (unit, accuracy) in enumerate((("mm", 4), ("mil", 2), ("in", 4), ("um", 2))):
            with self.subTest(unit=unit):
                units = Units(unit, accuracy)
                q = units.quantum
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                print(f"Fillet native evidence: {root}", flush=True)
                flag = index % 2 == 0
                requested = Fillets(
                    dynamic=flag,
                    allow_drcs=not flag,
                    curved=flag,
                    unused_nets=not flag,
                    bond_fingers=flag,
                    undrilled_pads=not flag,
                    pins=FilletContact(
                        not flag,
                        60 + index,
                        85 + index,
                        4567 * q,
                        123 * q,
                        2345 * q,
                        234 * q,
                        1234 * q,
                    ),
                    vias=FilletContact(
                        flag, 61 + index, 86 + index, 4568 * q, 124 * q, 2346 * q, 235 * q, 1235 * q
                    ),
                    junctions=FilletContact(
                        not flag, 62 + index, 87 + index, 4569 * q, 125 * q, 2347 * q
                    ),
                    pads=FilletPads(
                        FilletPad(not flag, 678 * q),
                        FilletPad(flag, 679 * q),
                        FilletPad(not flag, 680 * q),
                        FilletPad(flag, 681 * q),
                        FilletPad(not flag, 682 * q),
                        flag,
                    ),
                    taper=Taper(flag, 55 + index, 3456 * q),
                )
                authored = create(root / "authored", "Fillet controls", root / "state", units=units)
                (authored.root / "parameters.toml").write_text(
                    dumps(Settings(fillets=requested).document()), encoding="utf-8"
                )
                manifest = authored.manifest.with_field(
                    "domains",
                    table(authored.manifest.require("domains")).with_field(
                        "parameters", "parameters.toml"
                    ),
                )
                (authored.root / "footprint.toml").write_text(dumps(manifest), encoding="utf-8")
                authored = read(authored.root)
                input_digest = content_digest(authored.root)
                initial = build(authored, root / "initial.dra", root / "state", runtime)
                observed = read_observation(initial.diagnostics / "reopen/observation.sexp")
                self.assertEqual(fillet_parameters.read(observed, units), requested)
                decoded = source_reader.read(observed, authored.id, authored.name).sources
                self.assertEqual(decoded.settings.fillets, requested)
                for generation in ("recovered", "repeated"):
                    package = decoded.write(root / generation, root / "state")
                    result = build(package, root / (generation + ".dra"), root / "state", runtime)
                    actual = source_reader.read(
                        read_observation(result.diagnostics / "reopen/observation.sexp"),
                        authored.id,
                        authored.name,
                    ).sources
                    self.assertEqual(verify_sources(decoded, actual), ())
                    self.assertEqual(actual, decoded)
                self.assertEqual(content_digest(authored.root), input_digest)

    def test_sparse_fillet_range_does_not_silently_clamp_inherited_values(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Sparse fillet refusal evidence: {root}", flush=True)
        authored = create(
            root / "authored", "Sparse fillet range", root / "state", units=Units("mm", 4)
        )
        (authored.root / "parameters.toml").write_text(
            dumps(
                Settings(fillets=Fillets(pins=FilletContact(minimum_line_width=D(9999)))).document()
            ),
            encoding="utf-8",
        )
        manifest = authored.manifest.with_field(
            "domains",
            table(authored.manifest.require("domains")).with_field("parameters", "parameters.toml"),
        )
        (authored.root / "footprint.toml").write_text(dumps(manifest), encoding="utf-8")
        authored = read(authored.root)
        before = content_digest(authored.root)
        destination = root / "existing.dra"
        destination.write_bytes(b"previous native work")
        with self.assertRaises(PlainEDAError) as caught:
            build(authored, destination, root / "state", Runtime.discover(timeout=90), replace=True)
        self.assertEqual(caught.exception.diagnostic.code, "INVALID_FILLET_RANGE")
        self.assertEqual(caught.exception.diagnostic.location, "fillets.pins")
        self.assertEqual(destination.read_bytes(), b"previous native work")
        self.assertEqual(content_digest(authored.root), before)

    def test_analytic_centers_and_circle_radius_survive_readable_reconstruction(self):
        self.analytic_geometry_case(Units("mil", 2))

    def test_observed_analytic_sources_converge_in_each_unit(self):
        from plaineda.native.allegro.observation import program

        runtime = Runtime.discover(timeout=120)
        for unit, native_unit, accuracy in (
            ("mil", "mils", 2),
            ("mm", "millimeters", 4),
            ("in", "inches", 4),
            ("um", "microns", 2),
        ):
            with self.subTest(unit=unit):
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                print(f"Observed analytic geometry evidence: {root}", flush=True)
                observer, required = program()
                reference = f'''(axlDBChangeDesignUnits "{native_unit}" {accuracy} nil)
(unless (axlDBChangeDesignExtents (list (list -10000 -10000) (list 10000 10000)))
 (error "EXTENTS_FAILED"))
(setq path (axlPathStartCircle
 (list (list -149.74259842519686 41.46173228346456) 5.002598725121572) 10.0))
(unless (axlDBCreatePath path "PACKAGE GEOMETRY/ASSEMBLY_TOP" 'line nil)
 (error "CIRCLE_FAILED"))
(setq path (axlPathStart (list (list -213.78 119.09)) 0.1))
(unless (axlPathArcCenter path nil (list -250.20 155.51) nil
 (list -250.19656165506382 119.09343834493619)) (error "ARC_FAILED"))
(unless (axlDBCreatePath path "PACKAGE GEOMETRY/SILKSCREEN_TOP" 'line nil)
 (error "ARC_FAILED"))
(setq path (axlPathStartCircle
 (list (list -127.95275590551181 127.95275590551181) 236.22275592158778) 0.0))
(setq shape (axlDBCreateOpenShape path t "ETCH/TOP" nil nil))
(unless shape (error "SHAPE_FAILED"))
(unless (axlDBCreateVoidCircle shape
 (list (list -49.809527559055134 34.50897637795277) 4.9995276638452415) 0.0)
 (error "VOID_FAILED"))
(unless (axlDBCreateCloseShape shape t) (error "CLOSE_FAILED"))
(unless (axlSaveDesign ?design "result.dra" ?noMru t ?noConfirm t) (error "SAVE_FAILED"))
'''
                runtime.run(
                    root / "reference",
                    reference + observer,
                    new_name="analytic_reference",
                    required=(
                        *required,
                        "axlDBChangeDesignUnits",
                        "axlDBChangeDesignExtents",
                        "axlPathStartCircle",
                        "axlPathStart",
                        "axlPathArcCenter",
                        "axlDBCreatePath",
                        "axlDBCreateOpenShape",
                        "axlDBCreateVoidCircle",
                        "axlDBCreateCloseShape",
                    ),
                )
                observed = observe(root / "reference/result.dra", root / "original", runtime)
                identity = EntityId("footprint:analytic-reference")
                baseline = source_reader.read(observed, identity, "Analytic reference").sources
                original_digest = content_digest(root / "reference/result.dra")
                for generation in ("recovered", "repeated"):
                    package = baseline.write(root / generation, root / "state")
                    result = build(package, root / (generation + ".dra"), root / "state", runtime)
                    actual = source_reader.read(
                        read_observation(result.diagnostics / "reopen/observation.sexp"),
                        identity,
                        "Analytic reference",
                    ).sources
                    self.assertEqual(verify_sources(baseline, actual), ())
                    self.assertEqual(actual, baseline)
                self.assertEqual(content_digest(root / "reference/result.dra"), original_digest)

    def test_analytic_grid_anchor_preserves_previously_unrepresentable_circle(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Analytic grid-anchor evidence: {root}", flush=True)
        package = create(
            root / "authored", "Analytic grid anchor", root / "state", units=Units("mm", 4)
        )
        design = package.section("design").with_field(
            "extents",
            table(
                freeze(
                    {
                        "min_x": -10000,
                        "min_y": -10000,
                        "max_x": 10000,
                        "max_y": 10000,
                    }
                )
            ),
        )
        (package.root / "design.toml").write_text(dumps(design), encoding="utf-8")
        path, art = package.artworks[0]
        artwork_io.write(
            path,
            replace(
                art,
                entities=(
                    Entity(
                        EntityId("art:unrepresentable"),
                        Kind.CIRCLE,
                        "PACKAGE GEOMETRY/ASSEMBLY_TOP",
                        Circle(
                            p("-49.809527559055134", "34.50897637795277"), D("4.9995276638452415")
                        ),
                        D("0.1"),
                    ),
                ),
            ),
            preserve_id=True,
        )
        package = read(package.root)
        before = content_digest(package.root)
        runtime = Runtime.discover(timeout=120)
        baseline = None
        for generation in ("first", "second"):
            result = build(package, root / (generation + ".dra"), root / "state", runtime)
            actual = source_reader.read(
                observe(result.output, root / (generation + "-independent"), runtime),
                package.id,
                package.name,
            ).sources
            if baseline is None:
                # The bounded endpoint search now preserves this legacy circle.
                # Its analytic centre must remain exact; only the existing
                # two-ULP scalar-radius contract permits native normalization.
                self.assertEqual(
                    actual.artworks[0].entities[0].geometry.center,
                    package.artworks[0][1].entities[0].geometry.center,
                )
                from plaineda.native.allegro.source_comparator import artwork

                artwork(package.artworks[0][1], actual.artworks[0])
                baseline = actual
                package = actual.write(root / "relocated", root / "state")
            else:
                verify_sources(baseline, actual)
        self.assertEqual(content_digest(root / "authored"), before)

    def test_unrepresentable_subgrid_circle_preserves_existing_work(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Subgrid circle refusal evidence: {root}", flush=True)
        package = create(
            root / "authored", "Subgrid circle refusal", root / "state", units=Units("mm", 4)
        )
        path, art = package.artworks[0]
        artwork_io.write(
            path,
            replace(
                art,
                entities=(
                    Entity(
                        EntityId("art:subgrid"),
                        Kind.CIRCLE,
                        "PACKAGE GEOMETRY/ASSEMBLY_TOP",
                        Circle(p("0", "0"), D("0.00001")),
                        D("0.1"),
                    ),
                ),
            ),
            preserve_id=True,
        )
        package = read(package.root)
        before = content_digest(package.root)
        destination = root / "existing.dra"
        destination.write_bytes(b"previous native work")
        with self.assertRaises(PlainEDAError) as caught:
            build(package, destination, root / "state", Runtime.discover(timeout=120), replace=True)
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_CIRCLE_PRECISION_UNSUPPORTED")
        self.assertEqual(destination.read_bytes(), b"previous native work")
        self.assertEqual(content_digest(package.root), before)

    def analytic_geometry_case(self, units):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Analytic geometry evidence: {root}", flush=True)
        original = create(root / "authored", "Analytic precision", root / "state", units=units)
        design = original.section("design").with_field(
            "extents",
            table(
                freeze(
                    {
                        "min_x": -10000,
                        "min_y": -10000,
                        "max_x": 10000,
                        "max_y": 10000,
                    }
                )
            ),
        )
        (original.root / "design.toml").write_text(dumps(design), encoding="utf-8")
        path, artwork = original.artworks[0]
        entities = (
            Entity(
                EntityId("art:analytic-circle"),
                Kind.CIRCLE,
                "PACKAGE GEOMETRY/SILKSCREEN_TOP",
                Circle(p("-49.809527559055134", "34.50897637795277"), D("4.9995276638452415")),
                D("0.1"),
            ),
            Entity(
                EntityId("art:analytic-arc"),
                Kind.ARC,
                "PACKAGE GEOMETRY/ASSEMBLY_TOP",
                Curve(
                    (
                        Arc(
                            p("-213.78", "119.09"),
                            p("-250.20", "155.51"),
                            p("-250.19656165506382", "119.09343834493619"),
                        ),
                    )
                ),
                D("0.1"),
            ),
            Entity(
                EntityId("art:analytic-qfn-circle"),
                Kind.CIRCLE,
                "PACKAGE GEOMETRY/ASSEMBLY_TOP",
                Circle(p("-149.74259842519686", "41.46173228346456"), D("5.002598725121572")),
                D("10"),
            ),
            Entity(
                EntityId("art:analytic-shape"),
                Kind.SHAPE,
                "ETCH/TOP",
                Circle(p("-127.95275590551181", "127.95275590551181"), D("236.22275592158778")),
                filled=True,
            ),
            Entity(
                EntityId("art:analytic-void"),
                Kind.VOID,
                "ETCH/TOP",
                Circle(p("-49.809527559055134", "34.50897637795277"), D("4.9995276638452415")),
                parent="art:analytic-shape",
            ),
        )
        artwork_io.write(path, replace(artwork, entities=entities), preserve_id=True)
        original = read(original.root)
        runtime = Runtime.discover(timeout=90)
        result = build(original, root / "initial.dra", root / "state", runtime)
        observed = read_observation(result.diagnostics / "reopen/observation.sexp")
        decoded = source_reader.read(observed, original.id, original.name).sources
        authored = replace(
            decoded,
            artworks=artwork_io.by_layer((Artwork("legacy:analytic", original.units, entities),)),
        )
        normalized = verify_sources(authored, decoded)
        if units.name == "mil":
            self.assertEqual(len(normalized), 1)
            self.assertEqual(normalized[0].identity, "art:analytic-qfn-circle")
        self.assertEqual(result.geometry_normalizations, normalized)
        for generation in ("recovered", "repeated"):
            package = decoded.write(root / generation, root / "state")
            result = build(package, root / (generation + ".dra"), root / "state", runtime)
            observed = read_observation(result.diagnostics / "reopen/observation.sexp")
            actual = source_reader.read(observed, original.id, original.name).sources
            self.assertEqual(verify_sources(decoded, actual), ())
            self.assertEqual(actual, decoded)

    def test_assembled_sources_converge_and_apply_an_actual_edit(self):
        runtime = Runtime.discover(timeout=90)
        for unit, accuracy in (("mm", 4), ("mil", 2), ("in", 4), ("um", 2)):
            with self.subTest(unit=unit):
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                print(f"Assembled source evidence: {root}", flush=True)
                package = root / "authored"
                shutil.copytree(ROOT / "docs/examples/footprint/contacts-basics", package)
                units = Units(unit, accuracy)
                q = units.quantum
                design = (
                    load(package / "footprint.sources/design.toml")
                    .with_field("units", unit)
                    .with_field("accuracy", accuracy)
                    .with_field(
                        "extents",
                        table(
                            freeze(
                                {
                                    "min_x": -10000,
                                    "min_y": -10000,
                                    "max_x": 10000,
                                    "max_y": 10000,
                                }
                            )
                        ),
                    )
                )
                (package / "footprint.sources/design.toml").write_text(
                    dumps(design), encoding="utf-8"
                )
                block = TextBlock(
                    EntityId("textblock:authored"), 20, 30 * q, 60 * q, q, 3 * q, 70 * q
                )
                controls = Settings(
                    Display("ETCH/BOTTOM", "ETCH/TOP"),
                    Smoothing("ARC", "ALL", 7, 100 * q, True),
                    Shapes(
                        dynamic=DynamicShapes(
                            minimum_aperture=123 * q,
                            thermal_width=ThermalWidth(use_fixed_width=True, fixed_width=20 * q),
                        )
                    ),
                )
                bundle = package / "footprint.sources"
                (bundle / "parameters.toml").write_text(
                    dumps(controls.document((block,))), encoding="utf-8"
                )
                label = Text(
                    EntityId("text:authored"),
                    0,
                    "Editable package",
                    p("0", "3"),
                    D(90),
                    True,
                    "PACKAGE GEOMETRY/ASSEMBLY_TOP",
                    block.id,
                    "CENTER",
                )
                (bundle / "text.toml").write_text(
                    dumps(
                        Table(
                            (
                                ("schema", "plaineda/footprint-text/1"),
                                ("texts", (label.document(),)),
                            )
                        )
                    ),
                    encoding="utf-8",
                )
                definitions = (
                    Definition("PEDA_AUTHOR", "STRING", ("designs", "lines"), True, "", None, None),
                    Definition("PEDA_UNUSED", "STRING_ID", ("designs",), True, "", None, None),
                )
                (bundle / "properties.toml").write_text(
                    dumps(
                        table(
                            freeze(
                                {
                                    "schema": "plaineda/footprint-properties/1",
                                    "assignments": [
                                        {
                                            "target": "design",
                                            "property": "PEDA_AUTHOR",
                                            "value": "Original authorship",
                                        }
                                    ],
                                }
                            )
                        ).with_field("definitions", tuple(item.document() for item in definitions))
                    ),
                    encoding="utf-8",
                )
                outline = Artwork(
                    "artwork:outline",
                    units,
                    (
                        Entity(
                            EntityId("art:line"),
                            Kind.LINE,
                            "PACKAGE GEOMETRY/ASSEMBLY_TOP",
                            Curve((Line(p("-1", "0"), p("1", "0")),)),
                            10 * q,
                            properties=table(freeze({"PEDA_AUTHOR": "Editable outline"})),
                        ),
                        Entity(
                            EntityId("art:curve"),
                            Kind.LINE,
                            "PACKAGE GEOMETRY/ASSEMBLY_TOP",
                            Curve((Cubic(p("-2", "0"), p("-2", "1"), p("-1", "1"), p("-1", "2")),)),
                            10 * q,
                        ),
                    ),
                )
                boundary = Artwork(
                    "artwork:boundary",
                    units,
                    (
                        Entity(
                            EntityId("art:boundary"),
                            Kind.SHAPE,
                            "ETCH/TOP",
                            Circle(p("3", "0"), D(1)),
                            filled=True,
                        ),
                        Entity(
                            EntityId("art:void"),
                            Kind.VOID,
                            "ETCH/TOP",
                            Circle(p("3", "0"), D("0.25")),
                            parent="art:boundary",
                        ),
                    ),
                )
                layer_sources = bundle / "artwork/layers"
                for filename, artwork in (("outline.toml", outline), ("boundary.toml", boundary)):
                    artwork_io.write(layer_sources / filename, artwork)
                artwork_index = (
                    blank("artwork")
                    .without("source")
                    .with_field(
                        "documents",
                        (
                            table(
                                freeze(
                                    {
                                        "layer": "ETCH/TOP",
                                        "file": "artwork/layers/boundary.toml",
                                    }
                                )
                            ),
                            table(
                                freeze(
                                    {
                                        "layer": "PACKAGE GEOMETRY/ASSEMBLY_TOP",
                                        "file": "artwork/layers/outline.toml",
                                    }
                                )
                            ),
                        ),
                    )
                )
                (bundle / "artwork.toml").write_text(dumps(artwork_index), encoding="utf-8")
                bind_sections(
                    package,
                    parameters="footprint.sources/parameters.toml",
                    text="footprint.sources/text.toml",
                    properties="footprint.sources/properties.toml",
                    artwork="footprint.sources/artwork.toml",
                )
                authored = read(package)
                self.assertEqual(
                    tuple(art.id for _, art in authored.artworks),
                    ("ETCH/TOP", "PACKAGE GEOMETRY/ASSEMBLY_TOP"),
                )
                initial = build(
                    authored, root / "initial.dra", root / "state", runtime, curve_tolerance=10 * q
                )
                observed = read_observation(initial.diagnostics / "reopen/observation.sexp")
                decoded = source_reader.read(observed, authored.id, authored.name).sources
                self.assertEqual(
                    tuple(art.id for art in decoded.artworks),
                    ("ETCH/TOP", "PACKAGE GEOMETRY/ASSEMBLY_TOP"),
                )
                self.assertEqual(len(decoded.pins), 3)
                self.assertEqual(len(decoded.padstacks), 2)
                self.assertEqual(len(decoded.texts), 1)
                self.assertIn("PEDA_UNUSED", tuple(item.name for item in decoded.definitions))
                self.assertFalse(any(item.target == "art:line" for item in decoded.assignments))
                outline = next(
                    art for art in decoded.artworks if art.layer == "PACKAGE GEOMETRY/ASSEMBLY_TOP"
                )
                line = next(entity for entity in outline.entities if entity.id.value == "art:line")
                self.assertEqual(line.properties.get("PEDA_AUTHOR"), "Editable outline")
                for generation in ("recovered", "repeated"):
                    recovered = decoded.write(root / generation, root / "state")
                    self.assertTrue(
                        all(path.is_relative_to(recovered.root) for path, _ in recovered.inputs)
                    )
                    result = build(
                        recovered,
                        root / (generation + ".dra"),
                        root / "state",
                        runtime,
                        curve_tolerance=10 * q,
                    )
                    live = read_observation(result.diagnostics / "reopen/observation.sexp")
                    self.assertEqual(
                        source_reader.read(live, authored.id, authored.name).sources, decoded
                    )
                moved = replace(
                    decoded,
                    pins=(replace(decoded.pins[0], position=p("-4", "2")), *decoded.pins[1:]),
                )
                edited = moved.write(root / "edited", root / "state")
                result = build(
                    edited, root / "edited.dra", root / "state", runtime, curve_tolerance=10 * q
                )
                live = read_observation(result.diagnostics / "reopen/observation.sexp")
                self.assertEqual(
                    source_reader.read(live, authored.id, authored.name).sources, moved
                )

    def test_dynamic_refusals_explain_the_source_and_preserve_existing_work(self):
        runtime = Runtime.discover(timeout=90)
        for owner, requested, code, location in (
            (
                "drc",
                DynamicShapes(
                    minimum_aperture=D("0.0123"),
                    thermal_width=ThermalWidth(use_fixed_width=False),
                ),
                "NATIVE_CAPABILITY_UNAVAILABLE",
                "shapes.dynamic.thermal_width.use_fixed_width",
            ),
            *(
                (
                    owner,
                    DynamicShapes.read(table(freeze({owner: {"maximum_connections": 7}}))),
                    "INVALID_SHAPE_THERMALS",
                    "shapes.dynamic." + owner,
                )
                for owner in ("pins", "smd", "vias")
            ),
        ):
            with self.subTest(owner=owner):
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                print(f"Dynamic refusal evidence: {root}", flush=True)
                footprint = create(root / "source", "Refusal", root / "state")
                (footprint.root / "parameters.toml").write_text(
                    dumps(Settings(shapes=Shapes(dynamic=requested)).document()), encoding="utf-8"
                )
                manifest = footprint.manifest.with_field(
                    "domains",
                    table(footprint.manifest.require("domains")).with_field(
                        "parameters", "parameters.toml"
                    ),
                )
                (footprint.root / "footprint.toml").write_text(dumps(manifest), encoding="utf-8")
                footprint = read(footprint.root)
                source_hashes = {path: content_digest(path) for path, _ in footprint.inputs}
                destination = root / "existing.dra"
                destination.write_bytes(b"existing authored generation")
                digest = content_digest(destination)
                with self.assertRaises(PlainEDAError) as caught:
                    build(footprint, destination, root / "state", runtime, replace=True)
                diagnostic = caught.exception.diagnostic
                self.assertEqual(diagnostic.code, code)
                self.assertEqual(diagnostic.location, location)
                self.assertIn("Native diagnostics:", diagnostic.remedy)
                self.assertEqual(content_digest(destination), digest)
                self.assertEqual(
                    {path: content_digest(path) for path, _ in footprint.inputs}, source_hashes
                )
                records = tuple((root / "state").rglob("operation-error.sexp"))
                self.assertEqual(len(records), 1)
                self.assertFalse(tuple((root / "state").rglob("result.dra")))

    def test_complete_shape_defaults_converge_without_mutating_false_controls(self):
        runtime = Runtime.discover(timeout=90)
        for unit, accuracy in (("mm", 4), ("mil", 2), ("in", 4), ("um", 2)):
            with self.subTest(unit=unit):
                units = Units(unit, accuracy)
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                print(f"Shape default convergence: {root}", flush=True)
                original = create(root / "initial", "Shape default", root / "state", units=units)
                first = build(original, root / "initial.dra", root / "state", runtime)
                observed = read_observation(first.diagnostics / "reopen/observation.sexp")
                decoded = shape_parameters.read(observed, units)
                self.assertFalse(decoded.dynamic.thermal_width.use_fixed_width)
                self.assertFalse(decoded.dynamic.void_suppressed_pads)
                recovered = create(root / "recovered", "Shape default", root / "state", units=units)
                (recovered.root / "parameters.toml").write_text(
                    dumps(Settings(shapes=decoded).document()), encoding="utf-8"
                )
                manifest = recovered.manifest.with_field(
                    "domains",
                    table(recovered.manifest.require("domains")).with_field(
                        "parameters", "parameters.toml"
                    ),
                )
                (recovered.root / "footprint.toml").write_text(dumps(manifest), encoding="utf-8")
                second = build(
                    read(recovered.root), root / "recovered.dra", root / "state", runtime
                )
                live = read_observation(second.diagnostics / "reopen/observation.sexp")
                self.assertEqual(shape_parameters.read(live, units), decoded)

    def test_dynamic_shape_controls_preserve_all_fields_across_units_and_generations(self):
        runtime = Runtime.discover(timeout=90)
        for index, (unit, accuracy) in enumerate((("mm", 4), ("mil", 2), ("in", 4), ("um", 2))):
            with self.subTest(unit=unit):
                units = Units(unit, accuracy)
                q = units.quantum
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                print(f"Dynamic shape native evidence: {root}", flush=True)
                pattern = ("EIGHT_WAY", "ORTHOGONAL", "FULL_CONTACT", "NONE")[index]
                requested = DynamicShapes(
                    artwork_format=("NON_GERBER", "GERBER_4X00", "GERBER_6X00", "BARCO_DPF")[index],
                    minimum_aperture=123 * q,
                    suppress_below_length=456 * q,
                    combine_pin_voids_distance=234 * q if index != 3 else D(0),
                    acute_corners=("ROUND", "CHAMFERED", "FULL_ROUND", "ROUND")[index],
                    delete_antenna_shapes=index % 2 == 0,
                    delete_isolated_shapes=True,
                    combine_return_path_voids=index % 2 == 0,
                    fill_style="SOLID",
                    pad_void_corners="SQUARE" if index % 2 == 0 else "ROUND",
                    void_suppressed_pads=index % 2 == 0,
                    line_extra_clearance=404 * q,
                    text_extra_clearance=505 * q,
                    shape_extra_clearance=606 * q,
                    hatch=Hatch(
                        567 * q,
                        234 * q,
                        678 * q,
                        D("10.123") + index,
                        345 * q,
                        789 * q,
                        D("110.568") + index,
                        p(1234 * q, -2345 * q),
                        index % 2 == 0,
                    ),
                    pins=ShapeConnection(
                        "THERMAL_ANTIPAD", 101 * q, pattern, True, 1, 7 if index == 0 else 3
                    ),
                    smd=ShapeConnection("DRC", 202 * q, "DIAGONAL", False, 2, 4),
                    vias=ShapeConnection("THERMAL_ANTIPAD", 303 * q, "ORTHOGONAL", True, 1, 3),
                    thermal_width=ThermalWidth(
                        index % 2 == 0, True, 707 * q if index != 3 else D(0), 808 * q
                    ),
                )
                footprint = create(
                    root / "package", "Dynamic controls", root / "state", units=units
                )
                parameters = Settings(shapes=Shapes("MEDIUM", dynamic=requested)).document()
                (footprint.root / "parameters.toml").write_text(dumps(parameters), encoding="utf-8")
                manifest = footprint.manifest.with_field(
                    "domains",
                    table(footprint.manifest.require("domains")).with_field(
                        "parameters", "parameters.toml"
                    ),
                )
                (footprint.root / "footprint.toml").write_text(dumps(manifest), encoding="utf-8")
                built = build(read(footprint.root), root / "initial.dra", root / "state", runtime)
                observed = read_observation(built.diagnostics / "reopen/observation.sexp")
                decoded = shape_parameters.read(observed, units)
                self.assertEqual(decoded.dynamic, requested)
                self.assertEqual(decoded.partial_hatch_fill, "MEDIUM")
                if index == 0:
                    recovered = create(
                        root / "recovered", "Recovered controls", root / "state", units=units
                    )
                    (recovered.root / "parameters.toml").write_text(
                        dumps(Settings(shapes=decoded).document()), encoding="utf-8"
                    )
                    manifest = recovered.manifest.with_field(
                        "domains",
                        table(recovered.manifest.require("domains")).with_field(
                            "parameters", "parameters.toml"
                        ),
                    )
                    (recovered.root / "footprint.toml").write_text(
                        dumps(manifest), encoding="utf-8"
                    )
                    rebuilt = build(
                        read(recovered.root), root / "recovered.dra", root / "state", runtime
                    )
                    live = read_observation(rebuilt.diagnostics / "reopen/observation.sexp")
                    self.assertEqual(shape_parameters.read(live, units), decoded)

    def test_static_shape_sparse_defaults_and_explicit_zero_converge(self):
        runtime = Runtime.discover(timeout=90)
        for requested in (
            Shapes("MEDIUM", StaticShapes(splitting="YES")),
            Shapes(
                static=StaticShapes(
                    pin_clearance="DEFAULT",
                    pin_default_clearance=D(0),
                    line_clearance="DEFAULT",
                    line_default_clearance=D(0),
                    trace_clearance="DEFAULT",
                    trace_default_clearance=D(0),
                    text_clearance="DEFAULT",
                    text_default_clearance=D(0),
                    shape_clearance="DEFAULT",
                    shape_default_clearance=D(0),
                    rectangle_clearance="DEFAULT",
                    rectangle_default_clearance=D(0),
                    thermal_width=D(0),
                    thermal_connections=1,
                )
            ),
        ):
            with self.subTest(requested=requested):
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                print(f"Sparse shape native evidence: {root}", flush=True)
                decoded = requested
                for generation in ("initial", "recovered"):
                    footprint = create(
                        root / generation, "Shape settings", root / "state", units=Units("mm", 4)
                    )
                    (footprint.root / "parameters.toml").write_text(
                        dumps(Settings(shapes=decoded).document()), encoding="utf-8"
                    )
                    manifest = footprint.manifest.with_field(
                        "domains",
                        table(footprint.manifest.require("domains")).with_field(
                            "parameters", "parameters.toml"
                        ),
                    )
                    (footprint.root / "footprint.toml").write_text(
                        dumps(manifest), encoding="utf-8"
                    )
                    built = build(
                        read(footprint.root), root / (generation + ".dra"), root / "state", runtime
                    )
                    observed = read_observation(built.diagnostics / "reopen/observation.sexp")
                    live = shape_parameters.read(observed, footprint.units)
                    if generation == "recovered":
                        self.assertEqual(live, decoded)
                    decoded = live

    def test_static_shape_controls_preserve_all_fields_and_shared_hatch_owner(self):
        runtime = Runtime.discover(timeout=90)
        for index, (unit, accuracy) in enumerate((("mm", 4), ("mil", 2), ("in", 4), ("um", 2))):
            with self.subTest(unit=unit):
                units = Units(unit, accuracy)
                q = units.quantum
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                print(f"Static shape native evidence: {root}", flush=True)
                static = StaticShapes(
                    minimum_aperture=123 * q,
                    suppress_below_length=456 * q,
                    splitting=("NO", "YES", "CONFIRM", "YES")[index],
                    combine_pin_voids=index % 2 == 0,
                    acute_corners=("ROUND", "CHAMFERED", "FULL_ROUND", "ROUND")[index],
                    snap_hatch_voids=False,
                    pin_clearance=("THERMAL_ANTIPAD", "DRC", "DEFAULT", "NONE")[index],
                    pin_default_clearance=51 * q if index == 2 else None,
                    pin_thermal=("DIAGONAL", "ORTHOGONAL", "FULL_CONTACT", "EIGHT_WAY")[index],
                    via_thermal=("EIGHT_WAY", "FULL_CONTACT", "ORTHOGONAL", "DIAGONAL")[index],
                    line_clearance=("DRC", "DEFAULT", "NONE", "DRC")[index],
                    line_default_clearance=52 * q if index == 1 else None,
                    trace_clearance=("NONE", "DRC", "DEFAULT", "NONE")[index],
                    trace_default_clearance=53 * q if index == 2 else None,
                    text_clearance=("DEFAULT", "NONE", "DRC", "DEFAULT")[index],
                    text_default_clearance=54 * q if index in (0, 3) else None,
                    shape_clearance=("NONE", "DEFAULT", "DRC", "NONE")[index],
                    shape_default_clearance=55 * q if index == 1 else None,
                    rectangle_clearance=("DRC", "NONE", "DEFAULT", "DRC")[index],
                    rectangle_default_clearance=56 * q if index == 2 else None,
                    thermal_connections=(8, 4, 1, 7)[index],
                    thermal_width=0 * q if index == 3 else 57 * q,
                )
                requested = Shapes(("LOW", "MEDIUM", "HIGH", "OFF")[index], static)
                footprint = create(
                    root / "package", "Static shape controls", root / "state", units=units
                )
                (footprint.root / "parameters.toml").write_text(
                    dumps(Settings(shapes=requested).document()), encoding="utf-8"
                )
                manifest = footprint.manifest.with_field(
                    "domains",
                    table(footprint.manifest.require("domains")).with_field(
                        "parameters", "parameters.toml"
                    ),
                )
                (footprint.root / "footprint.toml").write_text(dumps(manifest), encoding="utf-8")
                result = build(read(footprint.root), root / "result.dra", root / "state", runtime)
                observed = read_observation(result.diagnostics / "reopen/observation.sexp")
                decoded = shape_parameters.read(observed, units)
                self.assertEqual(decoded.static, requested.static)
                self.assertEqual(decoded.partial_hatch_fill, requested.partial_hatch_fill)
                if index == 0:
                    recovered = create(
                        root / "recovered", "Recovered controls", root / "state", units=units
                    )
                    (recovered.root / "parameters.toml").write_text(
                        dumps(Settings(shapes=decoded).document()), encoding="utf-8"
                    )
                    manifest = recovered.manifest.with_field(
                        "domains",
                        table(recovered.manifest.require("domains")).with_field(
                            "parameters", "parameters.toml"
                        ),
                    )
                    (recovered.root / "footprint.toml").write_text(
                        dumps(manifest), encoding="utf-8"
                    )
                    rebuilt = build(
                        read(recovered.root), root / "rebuilt.dra", root / "state", runtime
                    )
                    reobserved = read_observation(rebuilt.diagnostics / "reopen/observation.sexp")
                    self.assertEqual(shape_parameters.read(reobserved, units), decoded)

    def test_editing_controls_preserve_values_and_unlimited_entry_length(self):
        runtime = Runtime.discover(timeout=90)
        for unit, accuracy, corner, entry, length, drcs in (
            ("mm", 4, "ARC", "ALL", D("1.25"), True),
            ("mil", 2, "DEG90", "NONE", None, False),
            ("in", 4, "ANY", "RECTANGULAR", D("0.025"), False),
            ("um", 2, "DEG45", "RECTANGULAR", D(1250), True),
        ):
            with self.subTest(unit=unit):
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                print(f"Editing controls native evidence: {root}", flush=True)
                footprint = create(
                    root / "package",
                    "Editing controls",
                    root / "state",
                    units=Units(unit, accuracy),
                )
                controls = Settings(
                    Display("PACKAGE GEOMETRY/SILKSCREEN_TOP", "ETCH/BOTTOM"),
                    Smoothing(corner, entry, 7, length, drcs),
                )
                (footprint.root / "parameters.toml").write_text(
                    dumps(controls.document()), encoding="utf-8"
                )
                manifest = footprint.manifest.with_field(
                    "domains",
                    table(footprint.manifest.require("domains")).with_field(
                        "parameters", "parameters.toml"
                    ),
                )
                (footprint.root / "footprint.toml").write_text(dumps(manifest), encoding="utf-8")
                result = build(read(footprint.root), root / "result.dra", root / "state", runtime)
                observed = read_observation(result.diagnostics / "reopen/observation.sexp")
                self.assertEqual(settings.read(observed, footprint.units), controls)

    def assert_live_presentation(self, footprint, result):
        observation = read_observation(result.diagnostics / "reopen/observation.sexp")
        recipes = contact_reader.read(observation, footprint.units, footprint.id)
        live = presentation_reader.read(observation, footprint.units, footprint.id, recipes)
        expected_pins = tuple(
            replace(
                pin,
                name="",
                rotation=angle(pin.rotation),
                presentation=replace(pin.presentation, rotation=angle(pin.presentation.rotation)),
            )
            for pin in Pin.read_all(footprint.section("pins"))
        )
        self.assertEqual(
            len(presentation_reader.match_pin_owners(expected_pins, live)), len(expected_pins)
        )
        expected_blocks = TextBlock.read_all(footprint.section("parameters"))
        expected_texts = tuple(
            replace(item, rotation=angle(item.rotation))
            for item in Text.read_all(footprint.section("text"))
        )
        self.assertEqual(
            len(presentation_reader.match_text_owners(expected_texts, live, expected_blocks)),
            len(expected_texts),
        )
        actual_blocks = {block.index + 1: block for block in live.blocks}
        for block in expected_blocks:
            self.assertEqual(actual_blocks[block.index + 1].document(), block.document())
        self.assertEqual(
            tuple(recipe.document(compact=False) for recipe in recipes.padstacks),
            tuple(
                Padstack.read(section.document).document(compact=False)
                for section in footprint.padstacks
            ),
        )
        return live

    def test_pad_defaults_overrides_special_selectors_flags_and_user_masks(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Pad selectors native evidence: {root}", flush=True)
        footprint = create(root / "package", "Pad selector controls", root / "state")
        rows = [{"kind": "SURFACE", "material": "AIR", "thickness": 0}]
        for ordinal, name in enumerate(("TOP", "L2_SIG", "L3_GND", "BOTTOM")):
            if ordinal:
                rows.append(
                    {
                        "kind": "DIELECTRIC",
                        "material": "FR-4",
                        "thickness": D("0.2"),
                        "dielectric_constant": D("4.5"),
                    }
                )
            rows.append(
                {"kind": "CONDUCTOR", "name": name, "material": "COPPER", "thickness": D("0.035")}
            )
        rows.append({"kind": "SURFACE", "material": "AIR", "thickness": 0})
        for index, row in enumerate(rows):
            row.update(id=f"layer:selector-{index}", index=index)
        technology = table(
            freeze(
                {
                    "schema": "plaineda/footprint-technology/1",
                    "stackup": rows,
                    "layers": [
                        {
                            "id": "layer:ink",
                            "index": 0,
                            "kind": "PAD_MASK",
                            "name": "PIN/INK_MASK_TOP",
                        }
                    ],
                }
            )
        )
        (footprint.root / "technology.toml").write_text(dumps(technology), encoding="utf-8")
        directory = footprint.root / "padstacks"
        directory.mkdir()

        def pad(selector, category="REGULAR", diameter="1.2"):
            return {
                "selector": selector,
                "category": category,
                "shape": "CIRCLE",
                "diameter": D(diameter),
                "offset_x": 0,
                "offset_y": 0,
            }

        default_pads = [
            pad("TOP"),
            pad("BOTTOM"),
            pad("DEFAULT_INTERNAL"),
            pad("DEFAULT_INTERNAL", "ANTIPAD", "1.8"),
            pad("DEFAULT_INTERNAL", "THERMAL", "1.6"),
        ]
        recipes = [
            {"name": "DEFAULT_OVERRIDES", "pads": [*default_pads, pad("L2_SIG", diameter="1.4")]},
            {
                "name": "SPECIAL_PADS",
                "pads": [
                    *default_pads,
                    pad("ADJACENT", "KEEPOUT", "1.8"),
                    pad("BACKDRILL_START", diameter="1.6"),
                    pad("BACKDRILL_START", "ANTIPAD", "1.8"),
                    pad("BACKDRILL_CLEARANCE", "ANTIPAD", "1.8"),
                    pad("BACKDRILL_CLEARANCE", "KEEPOUT", "1.9"),
                    pad("BACKDRILL_SOLDERMASK", "MASK", "2.0"),
                    pad("COVERLAY_TOP", "MASK", "2.2"),
                    pad("INK_MASK_TOP", "MASK", "2.4"),
                ],
            },
            {
                "name": "FIXED_LOCKED_PLURAL",
                "fixed": True,
                "span_locked": True,
                "plural_via": True,
                "pads": default_pads,
            },
            {
                "name": "FIXED_SMD",
                "fixed": True,
                "usage": "SMD",
                "pads": [pad("TOP"), pad("INK_MASK_TOP", "MASK", "1.4")],
            },
        ]
        pins = []
        for index, recipe in enumerate(recipes):
            recipe.update(schema="plaineda/footprint-padstack/1", id=f"padstack:selectors-{index}")
            recipe.setdefault("usage", "THROUGH")
            recipe["drill"] = (
                {"kind": "NONE"}
                if recipe["usage"] == "SMD"
                else {"kind": "CIRCLE_DRILL", "diameter": D("0.5"), "plating": "PLATED"}
            )
            (directory / f"recipe-{index}.toml").write_text(
                dumps(table(freeze(recipe))), encoding="utf-8"
            )
            pins.append(
                {
                    "id": f"pin:selectors-{index}",
                    "index": index,
                    "kind": "NUMBERED",
                    "number": str(index + 1),
                    "padstack": recipe["name"],
                    "x": index * 4 - 6,
                    "y": 0,
                    "rotation": 0,
                    "mirrored": False,
                }
            )
        (footprint.root / "pins.toml").write_text(
            dumps(table(freeze({"schema": "plaineda/footprint-pins/1", "pins": pins}))),
            encoding="utf-8",
        )
        domains = (
            table(footprint.manifest.require("domains"))
            .with_field("technology", "technology.toml")
            .with_field(
                "padstacks",
                tuple(
                    p.relative_to(footprint.root).as_posix()
                    for p in sorted((footprint.root / "padstacks").glob("*.toml"))
                ),
            )
            .with_field("pins", "pins.toml")
        )
        (footprint.root / "footprint.toml").write_text(
            dumps(footprint.manifest.with_field("domains", domains)), encoding="utf-8"
        )
        result = build(
            read(footprint.root), root / "result.dra", root / "state", Runtime.discover(timeout=90)
        )
        self.assertTrue(result.output.is_file())
        decoded = contact_reader.read(
            read_observation(result.diagnostics / "reopen/observation.sexp"),
            footprint.units,
            footprint.id,
        )
        expected = read(footprint.root)
        self.assertEqual(
            tuple(recipe.document(compact=False) for recipe in decoded.padstacks),
            tuple(
                Padstack.read(section.document).document(compact=False)
                for section in expected.padstacks
            ),
        )

    def test_explicit_padstack_usage_survives_canonical_construction_and_live_read(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Padstack usage engine evidence: {root}", flush=True)
        footprint = create(root / "package", "Padstack usage", root / "state")
        # Author the physical context independently from the backend blank.
        rows = [
            {
                "id": "layer:surface-a",
                "index": 0,
                "kind": "SURFACE",
                "material": "AIR",
                "thickness": 0,
            }
        ]
        for index, name in enumerate(("TOP", "L2", "BOTTOM")):
            if index:
                rows.append(
                    {
                        "id": f"layer:dielectric-{index}",
                        "index": len(rows),
                        "kind": "DIELECTRIC",
                        "material": "FR-4",
                        "thickness": D("0.2"),
                    }
                )
            rows.append(
                {
                    "id": f"layer:conductor-{index}",
                    "index": len(rows),
                    "kind": "CONDUCTOR",
                    "name": name,
                    "material": "COPPER",
                    "thickness": D("0.035"),
                }
            )
        rows.append(
            {
                "id": "layer:surface-b",
                "index": len(rows),
                "kind": "SURFACE",
                "material": "AIR",
                "thickness": 0,
            }
        )
        (footprint.root / "technology.toml").write_text(
            dumps(
                table(
                    freeze(
                        {"schema": "plaineda/footprint-technology/1", "layers": [], "stackup": rows}
                    )
                )
            ),
            encoding="utf-8",
        )
        directory = footprint.root / "padstacks"
        directory.mkdir()
        usages = (
            "SMD",
            "SURFACE_PIN",
            "DIE_PAD",
            "BOND_FINGER",
            "FIDUCIAL",
            "THROUGH",
            "THROUGH_PIN",
            "THROUGH_VIA",
            "MECHANICAL",
            "TOOLING_HOLE",
            "MOUNTING_HOLE",
            "SLOT",
            "BBVIA",
            "MICRO_VIA",
        )
        for index, usage in enumerate(usages):
            pads = [
                table(
                    freeze(
                        {
                            "selector": "TOP",
                            "category": "REGULAR",
                            "shape": "CIRCLE",
                            "diameter": D("1.2"),
                            "offset_x": 0,
                            "offset_y": 0,
                        }
                    )
                )
            ]
            drill = {"kind": "NONE"}
            if index >= 5:
                pads.append(
                    pads[0].with_field(
                        "selector", "L2" if usage in {"BBVIA", "MICRO_VIA"} else "BOTTOM"
                    )
                )
                drill = {"kind": "CIRCLE_DRILL", "diameter": D("0.5"), "plating": "PLATED"}
                if usage not in {"BBVIA", "MICRO_VIA"}:
                    pads.extend(
                        pads[0]
                        .with_field("selector", "DEFAULT_INTERNAL")
                        .with_field("category", category)
                        for category in ("REGULAR", "ANTIPAD", "THERMAL")
                    )
                if usage == "SLOT":
                    drill = {
                        "kind": "OVAL_SLOT",
                        "width": D("0.3"),
                        "height": D("0.8"),
                        "plating": "NON_PLATED",
                    }
            recipe = table(
                freeze(
                    {
                        "schema": "plaineda/footprint-padstack/1",
                        "id": f"padstack:usage-{index}",
                        "name": "USAGE_" + usage,
                        "usage": usage,
                        "drill": drill,
                    }
                )
            ).with_field("pads", tuple(pads))
            (directory / f"recipe-{index:02d}.toml").write_text(dumps(recipe), encoding="utf-8")
        domains = (
            table(footprint.manifest.require("domains"))
            .with_field("technology", "technology.toml")
            .with_field(
                "padstacks",
                tuple(
                    p.relative_to(footprint.root).as_posix()
                    for p in sorted((footprint.root / "padstacks").glob("*.toml"))
                ),
            )
        )
        (footprint.root / "footprint.toml").write_text(
            dumps(footprint.manifest.with_field("domains", domains)), encoding="utf-8"
        )
        expected = read(footprint.root)
        result = build(expected, root / "result.dra", root / "state", Runtime.discover(timeout=90))
        decoded = contact_reader.read(
            read_observation(result.diagnostics / "reopen/observation.sexp"),
            expected.units,
            expected.id,
        )
        self.assertEqual({recipe.usage for recipe in decoded.padstacks}, set(usages))
        self.assertEqual(
            tuple(recipe.document(compact=False) for recipe in decoded.padstacks),
            tuple(
                Padstack.read(section.document).document(compact=False)
                for section in expected.padstacks
            ),
        )

    def test_physical_layers_preserve_higher_precision_in_each_design_unit(self):
        runtime = Runtime.discover(timeout=90)
        for unit, accuracy in (("mm", 4), ("mil", 2), ("in", 4), ("um", 2)):
            with self.subTest(unit=unit):
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                print(f"Technology {unit} evidence: {root}", flush=True)
                footprint = create(
                    root / "package",
                    "Physical precision",
                    root / "state",
                    units=Units(unit, accuracy),
                )
                rows = [
                    {"kind": "SURFACE", "material": "AIR", "thickness": 0},
                    {
                        "kind": "CONDUCTOR",
                        "name": "TOP",
                        "material": "COPPER",
                        "thickness": D("1.2"),
                        "tolerance_minus": D("0.01234567"),
                        "tolerance_plus": D("0.02345678"),
                        "label": "T1",
                        "typical_width": 5,
                    },
                    {
                        "kind": "DIELECTRIC",
                        "material": "FR-4",
                        "thickness": D("8.12345678"),
                        "dielectric_constant": D("4.5"),
                        "loss_tangent": D("0.035"),
                    },
                    {
                        "kind": "CONDUCTOR",
                        "name": "BOTTOM",
                        "material": "COPPER",
                        "thickness": D("1.2"),
                        "label": "B1",
                        "typical_width": 5,
                    },
                    {"kind": "SURFACE", "material": "AIR", "thickness": 0},
                ]
                for index, row in enumerate(rows):
                    row.update(id=f"layer:unit-{index}", index=index)
                technology = table(
                    freeze(
                        {"schema": "plaineda/footprint-technology/1", "layers": [], "stackup": rows}
                    )
                )
                (footprint.root / "technology.toml").write_text(dumps(technology), encoding="utf-8")
                domains = table(footprint.manifest.require("domains")).with_field(
                    "technology", "technology.toml"
                )
                (footprint.root / "footprint.toml").write_text(
                    dumps(footprint.manifest.with_field("domains", domains)), encoding="utf-8"
                )
                result = build(read(footprint.root), root / "result.dra", root / "state", runtime)
                self.assertTrue(result.output.is_file())

    def test_stackup_and_custom_layers_use_natural_layer_identity(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Technology native evidence: {root}", flush=True)
        package = root / "package"
        footprint = create(package, "Physical stackup", root / "state")
        rows = [
            {"kind": "SURFACE", "material": "AIR", "thickness": 0},
            {
                "kind": "MASK",
                "name": "SOLDERMASK_TOP",
                "material": "MASK_MATERIAL",
                "function": "SOLDER_MASK",
                "thickness": D("0.01234568"),
                "dielectric_constant": D("3.8"),
                "loss_tangent": D("0.004"),
            },
            {
                "kind": "CONDUCTOR",
                "name": "TOP",
                "material": "COPPER",
                "thickness": D("0.035"),
                "tolerance_minus": D("0.001"),
                "tolerance_plus": D("0.002"),
                "label": "T1",
                "typical_width": D("0.127"),
                "conductivity": 550000,
                "dielectric_constant": D("2.8"),
                "loss_tangent": D("0.005"),
                "etch_angle": 84,
                "differential_coupling": "EDGE",
                "differential_spacing": D("0.2"),
            },
            {
                "kind": "DIELECTRIC",
                "material": "FR-4",
                "thickness": D("0.2"),
                "dielectric_constant": D("4.2"),
                "loss_tangent": D("0.02"),
                "tolerance_minus": D("0.004"),
                "tolerance_plus": D("0.005"),
            },
            {
                "kind": "CONDUCTOR",
                "name": "L3_SIG",
                "material": "COPPER",
                "thickness": D("0.018"),
                "label": "S3",
                "typical_width": D("0.1357"),
                "suppress_unused_pins": True,
                "suppress_unused_vias": True,
                "embedded": "BODY_UP",
                "attachment": "DIRECT_ATTACH",
                "etch_angle": 225,
            },
            {
                "kind": "DIELECTRIC",
                "material": "FR-4",
                "thickness": D("0.15"),
                "dielectric_constant": D("4.5"),
                "loss_tangent": D("0.035"),
            },
            {
                "kind": "PLANE",
                "name": "L4_SGND",
                "material": "COPPER",
                "thickness": D("0.018"),
                "label": "P4",
                "manufacturing_group": "RF stack",
                "constraint": "RF_REFERENCE",
                "typical_width": D("0.2"),
                "negative": True,
                "shield": True,
                "ignore_in_analysis": True,
            },
            {
                "kind": "DIELECTRIC",
                "material": "FR-4",
                "thickness": D("0.3"),
                "dielectric_constant": D("4.5"),
                "loss_tangent": D("0.035"),
            },
            {
                "kind": "CONDUCTOR",
                "name": "BOTTOM",
                "material": "COPPER",
                "thickness": D("0.035"),
                "label": "B1",
                "typical_width": D("0.127"),
            },
            {"kind": "SURFACE", "material": "AIR", "thickness": 0},
        ]
        for index, row in enumerate(rows):
            row.update(id=f"layer:physical-{index}", index=index)
        technology = table(
            freeze(
                {
                    "schema": "plaineda/footprint-technology/1",
                    "layers": [
                        {
                            "id": "layer:notes",
                            "index": 0,
                            "kind": "NON_CONDUCTOR",
                            "name": "BOARD GEOMETRY/PLAINEDA_NOTES",
                        }
                    ],
                    "stackup": rows,
                    "locks": ["LAYER", "VALUE"],
                }
            )
        )
        (package / "technology.toml").write_text(dumps(technology), encoding="utf-8")
        manifest = load(package / "footprint.toml")
        domains = table(manifest.require("domains")).with_field("technology", "technology.toml")
        (package / "footprint.toml").write_text(
            dumps(manifest.with_field("domains", domains)), encoding="utf-8"
        )
        original = footprint.artworks[0][1]
        artwork_io.write(
            package / "artwork.toml",
            replace(
                original,
                entities=(
                    Entity(
                        EntityId("entity:custom-layer"),
                        Kind.CIRCLE,
                        "BOARD GEOMETRY/PLAINEDA_NOTES",
                        Circle(p(0, 0), D("1")),
                        D("0.1"),
                    ),
                ),
            ),
            preserve_id=True,
        )
        result = build(read(package), root / "result.dra", root / "state", Runtime.discover())
        self.assertTrue(result.output.is_file())
        from plaineda.native.allegro import technology as native_technology
        from plaineda.native.allegro.observation import read as read_observation

        observed = read_observation(result.diagnostics / "reopen/observation.sexp")
        extracted = native_technology.read(observed, footprint.units, footprint.id)
        from plaineda.footprint.technology import Technology, locator

        xsections = dict(observed.inventory)["xsection_objects"]
        self.assertIsInstance(xsections, tuple)
        self.assertTrue(all(isinstance(item, Foreign) for item in xsections))
        self.assertTrue(
            all(
                not entity_identity(observed.object(item.representation))
                for item in xsections
                if isinstance(item, Foreign)
            )
        )
        self.assertEqual(
            [(layer.id.value, layer.name) for layer in extracted.layers],
            [("layer:notes", "BOARD GEOMETRY/PLAINEDA_NOTES")],
        )
        self.assertEqual(
            [row.id.value for row in extracted.stackup],
            [
                locator("stackup", layer.name, index).value
                for index, layer in enumerate(extracted.stackup)
            ],
        )
        self.assertEqual(extracted.stackup[6].constraint, "RF_REFERENCE")
        self.assertEqual(extracted.stackup[2].conductivity, D(550000))
        self.assertEqual(extracted.stackup[1].thickness, D("0.01234568"))
        self.assertEqual(
            Technology.read(native_technology.document(extracted)).document(), extracted.document()
        )

    def test_voids_preserve_circular_polygon_boundaries_and_parent_ownership(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Void native evidence: {root}", flush=True)
        package = root / "package"
        footprint = create(package, "Voided artwork", root / "state")

        def rectangle(x1, y1, x2, y2):
            points = (p(x1, y1), p(x2, y1), p(x2, y2), p(x1, y2))
            return Curve(tuple(Line(points[i], points[(i + 1) % 4]) for i in range(4)), True)

        layer = "ETCH/TOP"
        entities = (
            Entity(
                EntityId("entity:unfilled-rectangle"),
                Kind.RECTANGLE,
                "PACKAGE GEOMETRY/ASSEMBLY_TOP",
                rectangle(-4, 6, 4, 8),
            ),
            Entity(
                EntityId("entity:unfilled-shape"),
                Kind.SHAPE,
                "PACKAGE GEOMETRY/ASSEMBLY_TOP",
                rectangle(-4, 4.5, -1, 5.5),
            ),
            Entity(
                EntityId("entity:true-rectangle"),
                Kind.SHAPE,
                "PACKAGE GEOMETRY/ASSEMBLY_TOP",
                rectangle(-4, -8, 4, -6),
                filled=True,
            ),
            Entity(
                EntityId("entity:parent"), Kind.SHAPE, layer, rectangle(-4, -4, 4, 4), filled=True
            ),
            Entity(
                EntityId("entity:circle-void"),
                Kind.VOID,
                layer,
                Circle(p(-2, 0), D("0.5")),
                parent="entity:parent",
            ),
            Entity(
                EntityId("entity:polygon-void"),
                Kind.VOID,
                layer,
                rectangle(0, -1, 2, 1),
                parent="entity:parent",
            ),
            Entity(
                EntityId("entity:circular-shape"),
                Kind.SHAPE,
                layer,
                Circle(p(7, 0), D("2")),
                filled=True,
            ),
            Entity(
                EntityId("entity:circular-shape-void"),
                Kind.VOID,
                layer,
                Circle(p(7, 0), D("0.5")),
                parent="entity:circular-shape",
            ),
        )
        original = footprint.artworks[0][1]
        artwork_io.write(
            package / "artwork.toml", replace(original, entities=entities), preserve_id=True
        )
        result = build(read(package), root / "result.dra", root / "state", Runtime.discover())
        self.assertTrue(result.output.is_file())
        from plaineda.footprint.artwork import semantic_data
        from plaineda.native.allegro.artwork_reader import read as read_artwork
        from plaineda.native.allegro.observation import read as read_observation

        observed = read_observation(result.diagnostics / "reopen/observation.sexp")
        extracted = read_artwork(observed, footprint.units, footprint.id)
        expected = artwork_io.by_layer((read(package).artworks[0][1],))
        self.assertEqual(
            tuple(semantic_data(art) for art in extracted.documents),
            tuple(semantic_data(art) for art in expected),
        )

    def test_manufacturing_drill_data_preserves_tolerances_actual_holes_and_secondary_features(
        self,
    ):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Manufacturing native evidence: {root}", flush=True)
        package = root / "package"
        footprint = create(package, "Manufacturing holes", root / "state")
        common = {"kind": "CIRCLE_DRILL", "diameter": D("0.5"), "plating": "PLATED"}
        specs = (
            common
            | {
                "tool_size": "T05",
                "tolerance": [D("0.03"), D("0.04")],
                "actual": {"diameter": D("0.58"), "tolerance": [D("0.02"), D("0.03")]},
                "nonstandard": "LASER_DRILL",
                "symbol": {
                    "shape": "CIRCLE",
                    "width": D("0.7"),
                    "height": D("0.7"),
                    "characters": "A",
                },
            },
            {
                "kind": "OVAL_SLOT",
                "width": D("0.5"),
                "height": D("1.4"),
                "plating": "NON_PLATED",
                "tolerance": [D("0.05"), D("0.04")],
                "tolerance_y": [D("0.03"), D("0.02")],
                "actual": {
                    "width": D("0.58"),
                    "height": D("1.52"),
                    "tolerance": [D("0.02"), D("0.03")],
                    "tolerance_y": [D("0.04"), D("0.05")],
                },
            },
            common
            | {
                "counter": {
                    "kind": "BORE",
                    "diameter": D("1.2"),
                    "depth": D("0.250123"),
                    "tolerance": [D("0.03"), D("0.04")],
                    "from_bottom": True,
                }
            },
            common
            | {
                "counter": {
                    "kind": "SINK",
                    "diameter": D("1.2"),
                    "angle": 82,
                    "tolerance": [D("0.03"), D("0.04")],
                    "from_bottom": False,
                }
            },
            common
            | {
                "backdrill": {
                    "diameter": D("0.8"),
                    "symbol": {
                        "shape": "CIRCLE",
                        "width": D("0.9"),
                        "height": D("0.9"),
                        "characters": "BD",
                    },
                }
            },
            common
            | {
                "multidrill": {
                    "rows": 2,
                    "columns": 3,
                    "clearance_x": D("0.6"),
                    "clearance_y": D("0.7"),
                    "staggered": True,
                }
            },
        )
        (package / "padstacks").mkdir()
        pins = []
        for index, drill in enumerate(specs):
            recipe = {
                "schema": "plaineda/footprint-padstack/1",
                "name": f"MANUFACTURING_{index}",
                "usage": "THROUGH",
                "drill": drill,
                "pads": [
                    {
                        "selector": layer,
                        "category": "REGULAR",
                        "shape": "CIRCLE",
                        "diameter": 2,
                        "offset_x": 0,
                        "offset_y": 0,
                    }
                    for layer in ("TOP", "BOTTOM")
                ],
            }
            (package / "padstacks" / f"manufacturing-{index}.toml").write_text(
                dumps(table(freeze(recipe))), encoding="utf-8"
            )
            pins.append(
                {
                    "id": f"pin:manufacturing-{index}",
                    "index": index,
                    "kind": "NUMBERED",
                    "number": str(index + 1),
                    "padstack": recipe["name"],
                    "x": index * 3 - 8,
                    "y": 0,
                    "rotation": 0,
                    "mirrored": False,
                }
            )
        (package / "pins.toml").write_text(
            dumps(
                table(
                    freeze(
                        {
                            "schema": "plaineda/footprint-pins/1",
                            "pins": pins,
                        }
                    )
                )
            ),
            encoding="utf-8",
        )
        domains = table(footprint.manifest.require("domains"))
        domains = domains.with_field("pins", "pins.toml").with_field(
            "padstacks",
            tuple(
                p.relative_to(package).as_posix()
                for p in sorted((package / "padstacks").glob("*.toml"))
            ),
        )
        (package / "footprint.toml").write_text(
            dumps(footprint.manifest.with_field("domains", domains)), encoding="utf-8"
        )
        result = build(
            read(package), root / "result.dra", root / "state", Runtime.discover(timeout=90)
        )
        self.assertTrue(result.output.is_file())

        self.assert_live_presentation(read(package), result)

    def test_advanced_pad_figures_preserve_dimensions_offsets_and_variant_controls(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Advanced native pad evidence: {root}", flush=True)
        package = root / "package"
        footprint = create(package, "Advanced pads", root / "state")
        specs = (
            {"shape": "SQUARE", "width": D("1.2")},
            {"shape": "OCTAGON", "diameter": D("1.2")},
            {"shape": "OBLONG_X", "width": D("1.6"), "height": D("1.2")},
            {"shape": "OBLONG_Y", "width": D("1.2"), "height": D("1.6")},
            {
                "shape": "ROUNDED_RECTANGLE",
                "width": D("1.6"),
                "height": D("1.2"),
                "radius": D("0.2"),
                "corners": ["UR", "UL", "LR", "LL"],
            },
            {
                "shape": "CHAMFERED_RECTANGLE",
                "width": D("1.6"),
                "height": D("1.2"),
                "radius": D("0.2"),
                "corners": ["UR", "LR"],
            },
            {"shape": "DONUT", "diameter": D("1.6"), "inside": D("0.6")},
            {"shape": "N_SIDED_POLY", "diameter": D("1.4"), "sides": 10},
        )
        (package / "padstacks").mkdir()
        pins = []
        for index, specification in enumerate(specs):
            pad = {
                "selector": "TOP",
                "category": "REGULAR",
                "offset_x": D("0.1"),
                "offset_y": D("-0.2"),
            } | specification
            recipe = {
                "schema": "plaineda/footprint-padstack/1",
                "name": f"ADVANCED_{index}",
                "usage": "SMD",
                "drill": {"kind": "NONE"},
                "pads": [pad],
            }
            (package / "padstacks" / f"advanced-{index}.toml").write_text(
                dumps(table(freeze(recipe))), encoding="utf-8"
            )
            pins.append(
                {
                    "id": f"pin:advanced-{index}",
                    "index": index,
                    "kind": "NUMBERED",
                    "number": str(index + 1),
                    "padstack": recipe["name"],
                    "x": (index % 4) * 4 - 6,
                    "y": (index // 4) * 4 - 2,
                    "rotation": index * 45,
                    "mirrored": False,
                }
            )
        (package / "pins.toml").write_text(
            dumps(
                table(
                    freeze(
                        {
                            "schema": "plaineda/footprint-pins/1",
                            "pins": pins,
                        }
                    )
                )
            ),
            encoding="utf-8",
        )
        domains = table(footprint.manifest.require("domains"))
        domains = domains.with_field("pins", "pins.toml").with_field(
            "padstacks",
            tuple(
                p.relative_to(package).as_posix()
                for p in sorted((package / "padstacks").glob("*.toml"))
            ),
        )
        (package / "footprint.toml").write_text(
            dumps(footprint.manifest.with_field("domains", domains)), encoding="utf-8"
        )
        result = build(
            read(package), root / "result.dra", root / "state", Runtime.discover(timeout=90)
        )
        self.assertTrue(result.output.is_file())

    def test_library_contains_compiled_symbol_and_pads_and_loads_in_an_empty_board(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Native library evidence: {root}", flush=True)
        package = root / "package"
        shutil.copytree(ROOT / "docs/examples/footprint/contacts-basics", package)
        parameters = (
            blank("parameters")
            .without("source")
            .with_field(
                "text_blocks",
                (
                    table(
                        freeze(
                            {
                                "id": "textblock:reference",
                                "index": 16,
                                "width": 1,
                                "height": 1,
                                "line_width": D("0.1"),
                                "character_spacing": D("0.1"),
                                "line_spacing": 2,
                            }
                        )
                    ),
                ),
            )
        )
        texts = (
            blank("text")
            .without("source")
            .with_field(
                "texts",
                (
                    table(
                        freeze(
                            {
                                "id": "text:reference",
                                "index": 0,
                                "value": "REF*",
                                "x": 0,
                                "y": -3,
                                "rotation": 0,
                                "mirrored": False,
                                "layer": "REF DES/ASSEMBLY_TOP",
                                "text_block": "textblock:reference",
                            }
                        )
                    ),
                ),
            )
        )
        (package / "parameters.toml").write_text(dumps(parameters), encoding="utf-8")
        (package / "text.toml").write_text(dumps(texts), encoding="utf-8")
        bind_sections(package, parameters="parameters.toml", text="text.toml")
        result = build(
            read(package),
            root / "library",
            root / "state",
            Runtime.discover(timeout=90),
            library=True,
        )
        self.assertEqual(result.library, root / "library")
        self.assertTrue(result.output.is_file())
        self.assertTrue((result.library / "contacts-basics.psm").is_file())
        self.assertEqual(len(list(result.library.glob("*.pad"))), 2)

    def test_freeform_curves_preserve_exact_sources_and_certified_native_proxies(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Native curve evidence: {root}", flush=True)
        footprint = create(root / "package", "Freeform artwork", root / "state")
        path, artwork = footprint.artworks[0]
        entities = (
            Entity(
                EntityId("art:curve-open"),
                Kind.LINE,
                "PACKAGE GEOMETRY/ASSEMBLY_TOP",
                Curve((Cubic(p("-2", "0"), p("-1", "3"), p("1", "-3"), p("2", "0")),)),
                D("0.1"),
            ),
            Entity(
                EntityId("art:curve-shape"),
                Kind.SHAPE,
                "PACKAGE GEOMETRY/ASSEMBLY_TOP",
                Curve(
                    (
                        Cubic(p("-2", "5"), p("-2", "9"), p("2", "9"), p("2", "5")),
                        Line(p("2", "5"), p("-2", "5")),
                    ),
                    True,
                ),
                filled=True,
            ),
        )
        artwork_io.write(path, replace(artwork, entities=entities), preserve_id=True)
        runtime = Runtime.discover(timeout=90)
        tolerance = D("0.001")
        result = build(
            read(footprint.root),
            root / "result.dra",
            root / "state",
            runtime,
            curve_tolerance=tolerance,
        )
        self.assertTrue(result.output.is_file())
        generation_two = root / "generation-two"
        generation_two.mkdir()
        second = build(
            read(footprint.root),
            generation_two / "result.dra",
            root / "second-state",
            runtime,
            curve_tolerance=tolerance,
        )
        self.assertTrue(second.output.is_file())

        for generation, native in (("first", result.output), ("second", second.output)):
            observed = observe(native, root / f"{generation}-independent", runtime)
            inventory = dict(observed.inventory)
            self.assertFalse(any(entity_identity(item) for item in observed.objects))
            self.assertIsNone(inventory.get("plaineda_state"))
            self.assertIsNone(inventory.get("plaineda_state_parts"))
            self.assertIsNone(inventory.get("exact_curves"))
            definitions = inventory.get("property_definitions")
            self.assertIsInstance(definitions, tuple)
            names = {
                str(dict(zip(row[::2], row[1::2], strict=True)).get("name", "")).upper()
                for row in definitions
                if isinstance(row, tuple) and len(row) % 2 == 0
            }
            self.assertNotIn("PLAINEDA_ENTITY_ID", names)

        source_footprint = read(footprint.root)
        extracted_first = extract(
            result.output,
            root / "first-extracted",
            root / "extract-state",
            runtime,
            mode="debug",
        )
        public_entities = tuple(
            entity for _, art in extracted_first.artworks for entity in art.entities
        )
        self.assertEqual(sum(entity.kind is Kind.LINE for entity in public_entities), 1)
        self.assertEqual(sum(entity.kind is Kind.SHAPE for entity in public_entities), 1)
        self.assertTrue(
            all(
                isinstance(segment, Line)
                for entity in public_entities
                for segment in entity.geometry.segments
            )
        )
        extracted = source_reader.read(
            read_observation(root / "first-independent/observation.sexp"),
            source_footprint.id,
            source_footprint.name,
        ).sources
        extracted_entities = tuple(
            entity for artwork in extracted.artworks for entity in artwork.entities
        )
        self.assertEqual(sum(entity.kind is Kind.LINE for entity in extracted_entities), 1)
        self.assertEqual(sum(entity.kind is Kind.SHAPE for entity in extracted_entities), 1)
        extracted_segments = tuple(
            segment
            for entity in extracted_entities
            if isinstance(entity.geometry, Curve)
            for segment in entity.geometry.segments
        )
        self.assertGreater(len(extracted_segments), 4)
        self.assertTrue(all(isinstance(segment, Line) for segment in extracted_segments))
        self.assertFalse(any(isinstance(segment, Cubic) for segment in extracted_segments))
        authored_entities = tuple(
            entity for _, artwork in read(footprint.root).artworks for entity in artwork.entities
        )
        self.assertEqual(
            sum(
                isinstance(entity.geometry, Curve)
                and any(isinstance(segment, Cubic) for segment in entity.geometry.segments)
                for entity in authored_entities
            ),
            2,
        )
        extracted_second = extract(
            second.output,
            root / "second-extracted",
            root / "second-extract-state",
            runtime,
            mode="debug",
        )
        self.assertEqual(
            verify_sources(Sources.resolved(extracted_first), Sources.resolved(extracted_second)),
            (),
        )

    def test_properties_preserve_definitions_visibility_ranges_and_final_targets(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Native property evidence: {root}", flush=True)
        package = root / "package"
        footprint = create(package, "Property ownership", root / "state")
        path, artwork = footprint.artworks[0]
        entity = Entity(
            EntityId("art:properties"),
            Kind.LINE,
            "PACKAGE GEOMETRY/ASSEMBLY_TOP",
            Curve((Line(p("-1", "0"), p("1", "0")),)),
            D("0.1"),
            properties=table(freeze({"PEDA_HIDDEN": "Private authorship", "PEDA_REAL": D("1.25")})),
        )
        height = Entity(
            EntityId("art:height"),
            Kind.SHAPE,
            "PACKAGE GEOMETRY/PLACE_BOUND_TOP",
            Circle(p("3", "0"), D(1)),
            filled=True,
            properties=table(freeze({"PACKAGE_HEIGHT_MAX": D("3.5")})),
        )
        artwork_io.write(path, replace(artwork, entities=(entity, height)), preserve_id=True)
        definitions = [
            {
                "name": "PEDA_HIDDEN",
                "data_type": "STRING",
                "objects": ["designs", "lines"],
                "hidden": True,
            },
            {
                "name": "PEDA_UNUSED",
                "data_type": "STRING_ID",
                "objects": ["designs"],
                "hidden": True,
            },
            {
                "name": "PEDA_INTEGER",
                "data_type": "INTEGER",
                "objects": ["designs"],
                "hidden": False,
                "minimum": -10,
                "maximum": 10,
                "units": "count",
            },
            {
                "name": "PEDA_REAL",
                "data_type": "REAL",
                "objects": ["lines"],
                "hidden": False,
                "minimum": -5,
                "maximum": 5,
                "units": "ratio",
            },
            {"name": "PEDA_BOOL", "data_type": "BOOLEAN", "objects": ["designs"], "hidden": False},
            {"name": "PEDA_FALSE", "data_type": "BOOLEAN", "objects": ["designs"], "hidden": False},
            {
                "name": "DP_PHASE_TUNE_ANG_TOL",
                "data_type": "MILDEGREE",
                "objects": ["designs", "layouts"],
                "hidden": True,
            },
            {
                "name": "PACKAGE_HEIGHT_MAX",
                "data_type": "DESIGN_UNITS",
                "objects": ["compdefs", "shapes"],
                "hidden": False,
            },
        ]
        assignments = [
            {"target": "design", "property": "PEDA_INTEGER", "value": 3},
            {"target": "design", "property": "PEDA_BOOL", "value": True},
            {"target": "design", "property": "DP_PHASE_TUNE_ANG_TOL", "value": D("0.125")},
        ]
        document = table(
            freeze(
                {
                    "schema": "plaineda/footprint-properties/1",
                    "definitions": definitions,
                    "assignments": assignments,
                }
            )
        )
        (package / "properties.toml").write_text(dumps(document), encoding="utf-8")
        domains = table(footprint.manifest.require("domains")).with_field(
            "properties", "properties.toml"
        )
        (package / "footprint.toml").write_text(
            dumps(footprint.manifest.with_field("domains", domains)), encoding="utf-8"
        )
        result = build(
            read(package), root / "result.dra", root / "state", Runtime.discover(timeout=90)
        )
        self.assertTrue(result.output.is_file())

        # No caller-selected names or private identity catalog may be assumed
        # complete for hidden unused STRING_ID definitions during extraction.
        extraction_state = root / "unrequested-extraction-state"
        extraction_report = root / "unrequested-extraction-status.toml"
        extraction_destination = root / "unrequested-extraction"
        with self.assertRaises(PlainEDAError) as caught:
            extract(
                result.output,
                extraction_destination,
                extraction_state,
                Runtime.discover(timeout=90),
                report_output=extraction_report,
            )
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_HIDDEN_DICTIONARY_UNOBSERVED")
        self.assertFalse(extraction_destination.exists())
        status = load(extraction_report)
        self.assertEqual(status.require("property_definition_discovery"), "NOT_CERTIFIED")
        self.assertEqual(status.require("hidden_string_id_discovery"), "INCOMPLETE")
        self.assertEqual(status.require("canonical_source_published"), False)
        extraction_runs = tuple((extraction_state / "extractions").iterdir())
        self.assertEqual(len(extraction_runs), 1)
        unrequested = read_observation(extraction_runs[0] / "original" / "observation.sexp")
        unrequested_inventory = dict(unrequested.inventory)
        self.assertIsNone(unrequested_inventory.get("plaineda_state"))
        self.assertFalse(unrequested_inventory.get("plaineda_state_parts"))
        user_names = unrequested_inventory.get("property_user")
        self.assertIsInstance(user_names, tuple)
        self.assertNotIn("PEDA_UNUSED", {str(name).upper() for name in user_names})
        unrequested_rows = unrequested_inventory["property_definitions"]
        unrequested_names = {
            str(dict(zip(row[::2], row[1::2], strict=True)).get("name", "")).upper()
            for row in unrequested_rows
            if isinstance(row, tuple) and len(row) % 2 == 0
        }
        self.assertNotIn("PEDA_UNUSED", unrequested_names)

        # A source-authored name list still permits exact build verification.
        requested_properties = tuple(item.name for item in Definition.read_all(document))
        observation = observe(
            result.output,
            root / "read-live-with-source-names",
            Runtime.discover(timeout=90),
            property_names=requested_properties,
        )
        artwork = artwork_reader.read(observation, footprint.units, footprint.id)
        live = property_reader.read(observation, footprint.units, artwork.locators)
        by_name = {definition.name: definition for definition in live.definitions}
        for definition in Definition.read_all(document):
            self.assertEqual(by_name[definition.name], definition)
        from plaineda.native.allegro import properties as native_properties

        property_rows = dict(observation.inventory)["property_definitions"]
        without_string_id = tuple(
            row
            for row in property_rows
            if dict(zip(row[::2], row[1::2], strict=True)).get("name") != "PEDA_UNUSED"
        )
        incomplete = replace(
            observation,
            inventory=tuple(
                (key, without_string_id if key == "property_definitions" else value)
                for key, value in observation.inventory
            ),
        )
        with self.assertRaises(PlainEDAError) as caught:
            native_properties.verify((by_name["PEDA_UNUSED"],), (), footprint.units, incomplete, {})
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_HIDDEN_DICTIONARY_UNOBSERVED")
        dictionary_rows = dict(observation.inventory).get("property_definitions")
        dictionary_names = {
            str(dict(zip(row[::2], row[1::2], strict=True)).get("name", "")).upper()
            for row in dictionary_rows
            if isinstance(row, tuple) and len(row) % 2 == 0
        }
        self.assertNotIn("PLAINEDA_ENTITY_ID", dictionary_names)
        values = {(item.target, item.property): item.value for item in live.assignments}
        self.assertEqual(values[("design", "PEDA_INTEGER")], 3)
        self.assertEqual(values[("design", "PEDA_BOOL")], True)
        self.assertNotIn(("design", "PEDA_FALSE"), values)
        self.assertEqual(values[("design", "DP_PHASE_TUNE_ANG_TOL")], D("0.125"))
        line_owner = next(
            entity
            for source_art in artwork.documents
            for entity in source_art.entities
            if entity.properties.get("PEDA_REAL") == D("1.25")
        )
        self.assertEqual(values[(line_owner.id.value, "PEDA_REAL")], D("1.25"))
        self.assertEqual(values[(line_owner.id.value, "PEDA_HIDDEN")], "Private authorship")
        self.assertTrue((root / "read-live-with-source-names/operation.complete").is_file())

        height_owner = next(
            entity
            for source_art in artwork.documents
            for entity in source_art.entities
            if entity.properties.get("PACKAGE_HEIGHT_MAX") == D("3.5")
        )
        self.assertEqual(values[(height_owner.id.value, "PACKAGE_HEIGHT_MAX")], D("3.5"))
        sources = property_reader.route_artwork(live, artwork.documents)
        self.assertFalse(
            any(item.target.startswith("art:") for item in sources.properties.assignments)
        )
        # Rebuild the extracted property/artwork slice from readable files in a
        # fresh package. Neither the original DRA nor the old canonical files
        # are inputs to this construction or its independent reopen.
        recovered = create(root / "recovered", footprint.name, root / "recovered-state")
        artwork_documents = []
        for index, source_artwork in enumerate(sources.artworks):
            relative_path = f"artwork/layers/artwork-{index}.toml"
            artwork_io.write(recovered.root / relative_path, source_artwork)
            artwork_documents.append(
                table(freeze({"layer": source_artwork.layer, "file": relative_path}))
            )
        art_manifest = table(
            freeze(
                {
                    "schema": "plaineda/footprint-artwork/1",
                    "documents": artwork_documents,
                }
            )
        )
        (recovered.root / "artwork-index.toml").write_text(dumps(art_manifest), encoding="utf-8")
        (recovered.root / "properties.toml").write_text(
            dumps(sources.properties.document()), encoding="utf-8"
        )
        manifest = recovered.manifest.with_field("id", footprint.id.value).with_field(
            "domains",
            table(recovered.manifest.require("domains"))
            .with_field("properties", "properties.toml")
            .with_field("artwork", "artwork-index.toml"),
        )
        (recovered.root / "footprint.toml").write_text(dumps(manifest), encoding="utf-8")
        rebuilt = build(
            read(recovered.root),
            root / "rebuilt.dra",
            root / "recovered-state",
            Runtime.discover(timeout=90),
        )
        final_observation = observe(
            rebuilt.output,
            root / "read-rebuilt",
            Runtime.discover(timeout=90),
            property_names=tuple(item.name for item in sources.properties.definitions),
        )
        final_art = artwork_reader.read(final_observation, footprint.units, footprint.id)
        final_properties = property_reader.read(
            final_observation, footprint.units, final_art.locators
        )
        self.assertEqual({item.name: item for item in final_properties.definitions}, by_name)
        self.assertEqual(final_properties.assignments, live.assignments)

    def test_string_property_range_roundtrips_through_techfile_xml(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Native STRING property range evidence: {root}", flush=True)
        package = root / "package"
        footprint = create(package, "String property range", root / "state")
        definition = Definition(
            "PEDA_STRING_RANGE",
            "STRING",
            ("designs",),
            False,
            "",
            D("-2.5"),
            D("8.75"),
        )
        properties_document = table(
            freeze(
                {
                    "schema": "plaineda/footprint-properties/1",
                    "assignments": [],
                    "definitions": [definition.document()],
                }
            )
        )
        properties_path = package / "properties.toml"
        properties_path.write_text(dumps(properties_document), encoding="utf-8")
        domains = table(footprint.manifest.require("domains")).with_field(
            "properties", "properties.toml"
        )
        (package / "footprint.toml").write_text(
            dumps(footprint.manifest.with_field("domains", domains)), encoding="utf-8"
        )
        source_digest = content_digest(properties_path)
        runtime = Runtime.discover(timeout=120)
        built = build(read(package), root / "result.dra", root / "build-state", runtime)
        self.assertTrue(built.output.is_file())
        self.assertEqual(content_digest(properties_path), source_digest)
        reopened_paths = tuple(
            (root / "build-state" / "transactions").glob("*/reopen/observation.sexp")
        )
        self.assertEqual(len(reopened_paths), 1)
        reopened = read_observation(reopened_paths[0])
        records = dict(reopened.inventory)["property_definitions"]
        native_record = next(
            dict(zip(row[::2], row[1::2], strict=True))
            for row in records
            if dict(zip(row[::2], row[1::2], strict=True)).get("name") == "PEDA_STRING_RANGE"
        )
        self.assertEqual(native_record["dataType"], "STRING")
        self.assertEqual(native_record["range"], None)

        report_path = root / "debug-report.toml"
        original_digest = content_digest(built.output)
        extracted = extract(
            built.output,
            root / "debug-source",
            root / "debug-state",
            runtime,
            mode="debug",
            report_output=report_path,
        )
        self.assertTrue((extracted.root / "footprint.toml").is_file())
        self.assertEqual(content_digest(built.output), original_digest)
        recovered = Definition.read_all(read(root / "debug-source").section("properties"))
        self.assertEqual(
            {item.name: item for item in recovered},
            {definition.name: definition},
        )
        report = load(report_path)
        self.assertEqual(report.require("operation_status"), "SUCCEEDED")
        self.assertTrue(report.require("canonical_source_published"))
        stages = {row.require("name"): row.require("status") for row in report.require("stages")}
        for stage in (
            "generation_1_build",
            "generation_1_reopen",
            "generation_1_comparison",
            "generation_2_build",
            "generation_2_reopen",
            "generation_2_comparison",
            "canonical_source_publication",
        ):
            self.assertEqual(stages[stage], "COMPLETED")
        techfiles = tuple((root / "debug-state" / "extractions").rglob("technology.tcf"))
        self.assertGreaterEqual(len(techfiles), 3)
        for techfile_path in techfiles:
            self.assertEqual(
                parse_user_property_definitions(techfile_path.read_bytes())[
                    "peda_string_range"
                ].bounds,
                (D("-2.5"), D("8.75")),
            )

    def test_standalone_text_preserves_content_block_alignment_and_transform(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Native text evidence: {root}", flush=True)
        package = root / "package"
        footprint = create(package, "Text presentation", root / "state")
        design = footprint.section("design").with_field(
            "extents",
            table(
                freeze(
                    {
                        "min_x": -100,
                        "min_y": -100,
                        "max_x": 100,
                        "max_y": 100,
                    }
                )
            ),
        )
        (package / "design.toml").write_text(dumps(design), encoding="utf-8")
        blocks = [
            {
                "id": "textblock:notes",
                "index": 20,
                "width": 1,
                "height": 2,
                "line_width": D("0.1"),
                "character_spacing": D("0.2"),
                "line_spacing": 3,
            }
        ]
        parameters = {
            "schema": "plaineda/footprint-parameters/1",
            "display": {},
            "text_blocks": blocks,
        }
        texts = [
            {
                "id": f"text:note-{index}",
                "index": index,
                "value": value,
                "x": -4 + index * 4,
                "y": 0,
                "rotation": index * 90,
                "mirrored": index % 2 == 1,
                "layer": "PACKAGE GEOMETRY/ASSEMBLY_TOP",
                "text_block": "textblock:notes",
                "justify": justify,
            }
            for index, (value, justify) in enumerate(
                (('Value "A"', "LEFT"), ("Path \\ library", "CENTER"), ("PlainEDA 2D", "RIGHT"))
            )
        ]
        (package / "parameters.toml").write_text(dumps(table(freeze(parameters))), encoding="utf-8")
        (package / "text.toml").write_text(
            dumps(
                table(
                    freeze(
                        {
                            "schema": "plaineda/footprint-text/1",
                            "texts": texts,
                        }
                    )
                )
            ),
            encoding="utf-8",
        )
        domains = (
            table(footprint.manifest.require("domains"))
            .with_field("parameters", "parameters.toml")
            .with_field("text", "text.toml")
        )
        (package / "footprint.toml").write_text(
            dumps(footprint.manifest.with_field("domains", domains)), encoding="utf-8"
        )
        result = build(
            read(package), root / "result.dra", root / "state", Runtime.discover(timeout=90)
        )
        self.assertTrue(result.output.is_file())

        self.assert_live_presentation(read(package), result)

    def test_drills_and_slots_preserve_sizes_offsets_and_plating(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Native drill evidence: {root}", flush=True)
        package = root / "package"
        footprint = create(package, "Drilled contacts", root / "state")
        (package / "padstacks").mkdir()
        pins = []
        for index, kind in enumerate(
            ("CIRCLE_DRILL", "SQUARE_DRILL", "OVAL_SLOT", "RECTANGLE_SLOT")
        ):
            drill = {
                "kind": kind,
                "plating": "PLATED" if index % 2 == 0 else "NON_PLATED",
                "offset_x": D("0.1"),
                "offset_y": D("-0.2"),
            }
            if kind == "CIRCLE_DRILL":
                drill["diameter"] = D("0.8")
            else:
                drill["width"] = D("0.8")
                if kind != "SQUARE_DRILL":
                    drill["height"] = D("1.2")
            recipe = table(
                freeze(
                    {
                        "schema": "plaineda/footprint-padstack/1",
                        "name": f"DRILL_{index}",
                        "usage": "THROUGH" if index % 2 == 0 else "MECHANICAL",
                        "drill": drill,
                        "pads": [
                            {
                                "selector": selector,
                                "category": "REGULAR",
                                "shape": "RECTANGLE",
                                "width": 2,
                                "height": 3,
                                "offset_x": 0,
                                "offset_y": 0,
                            }
                            for selector in ("TOP", "BOTTOM")
                        ],
                    }
                )
            )
            (package / f"padstacks/drill-{index}.toml").write_text(dumps(recipe), encoding="utf-8")
            pins.append(
                table(
                    freeze(
                        {
                            "id": f"pin:drill-{index}",
                            "index": index,
                            "kind": "NUMBERED",
                            "number": str(index + 1),
                            "padstack": f"DRILL_{index}",
                            "x": index * 4 - 6,
                            "y": 0,
                            "rotation": index * 90,
                            "mirrored": False,
                        }
                    )
                )
            )
        (package / "pins.toml").write_text(
            dumps(Table((("pins", tuple(pins)), ("schema", "plaineda/footprint-pins/1")))),
            encoding="utf-8",
        )
        domains = (
            table(footprint.manifest.require("domains"))
            .with_field("pins", "pins.toml")
            .with_field(
                "padstacks",
                tuple(
                    p.relative_to(package).as_posix()
                    for p in sorted((package / "padstacks").glob("*.toml"))
                ),
            )
        )
        (package / "footprint.toml").write_text(
            dumps(footprint.manifest.with_field("domains", domains)), encoding="utf-8"
        )
        result = build(
            read(package), root / "result.dra", root / "state", Runtime.discover(timeout=90)
        )
        self.assertTrue(result.output.is_file())
        self.assertTrue((result.diagnostics / "reopen/operation.complete").is_file())

    def test_runtime_error_retains_evidence_without_a_success_marker(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Native failure evidence: {root}", flush=True)
        with self.assertRaises(PlainEDAError) as caught:
            Runtime.discover(timeout=30).run(root, '(error "EXPECTED_REGRESSION_FAILURE")')
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_EXECUTION_FAILED")
        self.assertTrue((root / "execution.json").is_file())
        self.assertNotEqual(
            (root / "operation.complete").read_text(), "plaineda/operation-complete/1\n"
        )

    def test_contacts_preserve_pads_masks_pins_and_number_presentation(self):
        runtime = Runtime.discover(timeout=90)
        for unit, accuracy in (("mm", 4), ("mil", 2), ("in", 4), ("um", 2)):
            with self.subTest(unit=unit):
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                root.mkdir(parents=True)
                print(f"Native contact evidence: {root}", flush=True)
                package = root / "package"
                shutil.copytree(ROOT / "docs/examples/footprint/contacts-basics", package)
                authored = read(package)
                design_section = next(
                    section for section in authored.sections if section.name == "design"
                )
                pins_section = next(
                    section for section in authored.sections if section.name == "pins"
                )
                padstack_section = next(
                    section
                    for section in authored.padstacks
                    if section.document.get("name") == "SMD_1_0x1_2"
                )
                if design_section.path is None:
                    self.fail("The authored design section must have a source path.")
                if pins_section.path is None:
                    self.fail("The authored pins section must have a source path.")
                if padstack_section.path is None:
                    self.fail("The selected natural padstack source must have a path.")
                design_path = design_section.path
                pins_path = pins_section.path
                path = padstack_section.path
                design = (
                    load(design_path).with_field("units", unit).with_field("accuracy", accuracy)
                )
                design = design.with_field(
                    "extents",
                    table(
                        freeze(
                            {
                                "min_x": -10000,
                                "min_y": -10000,
                                "max_x": 10000,
                                "max_y": 10000,
                            }
                        )
                    ),
                )
                design_path.write_text(dumps(design), encoding="utf-8")
                # Odd database-unit widths exercise half-grid native pad bounds.
                recipe = load(path)
                pads = list(recipe.require("pads"))
                regular = next(
                    index
                    for index, pad in enumerate(pads)
                    if table(pad).require("category") == "REGULAR"
                )
                pads[regular] = table(pads[regular]).with_field(
                    "width", D(1) + Units(unit, accuracy).quantum
                )
                path.write_text(dumps(recipe.with_field("pads", tuple(pads))), encoding="utf-8")
                # Real DFNs contain equal-sided RECTANGLE pads. Preserve that
                # primitive after reopen rather than changing it to SQUARE.
                equal_pad = table(pads[regular]).with_field("width", 1).with_field("height", 1)
                equal_recipe = recipe.with_field("name", "EQUAL_RECTANGLE").with_field(
                    "pads", (equal_pad,)
                )
                (package / "padstacks/equal.toml").write_text(dumps(equal_recipe), encoding="utf-8")
                parameters = (
                    blank("parameters")
                    .without("source")
                    .with_field(
                        "text_blocks",
                        (
                            table(
                                freeze(
                                    {
                                        "id": "textblock:authored",
                                        "index": 20,
                                        "width": 1,
                                        "height": 2,
                                        "line_width": D("0.1"),
                                        "character_spacing": D("0.2"),
                                        "line_spacing": 3,
                                    }
                                )
                            ),
                        ),
                    )
                )
                (package / "parameters.toml").write_text(dumps(parameters), encoding="utf-8")
                pins = load(pins_path)
                rows = list(pins.require("pins"))
                rows[0] = table(rows[0]).with_field(
                    "presentation",
                    table(table(rows[0]).require("presentation")).with_field("text_block", 21),
                )
                rows.append(
                    table(
                        freeze(
                            {
                                "id": "pin:equal",
                                "index": 3,
                                "kind": "NUMBERED",
                                "number": "3",
                                "padstack": "EQUAL_RECTANGLE",
                                "x": -3,
                                "y": -3,
                                "rotation": 0,
                                "mirrored": False,
                            }
                        )
                    )
                )
                pins_path.write_text(dumps(pins.with_field("pins", tuple(rows))), encoding="utf-8")
                manifest = load(package / "footprint.toml")
                padstacks = tuple(table(manifest.require("domains")).require("padstacks"))
                bind_sections(
                    package,
                    parameters="parameters.toml",
                    padstacks=(*padstacks, "padstacks/equal.toml"),
                )
                result = build(read(package), root / "result.dra", root / "state", runtime)
                self.assertTrue(result.output.is_file())
                self.assertTrue((result.diagnostics / "reopen/operation.complete").is_file())
                self.assert_live_presentation(read(package), result)

    def test_primitives_preserve_identity_geometry_kind_layer_fill_and_width(self):
        runtime = Runtime.discover(timeout=90)
        for unit, accuracy in (("mm", 4), ("mil", 2), ("in", 4), ("um", 2)):
            with self.subTest(unit=unit):
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                root.mkdir(parents=True)
                print(f"Native evidence: {root}", flush=True)
                footprint = create(
                    root / "package", "Persistence", root / "state", units=Units(unit, accuracy)
                )
                path, artwork = footprint.artworks[0]
                triangle = Curve(
                    (
                        Line(p("-4", "3"), p("-2", "3")),
                        Line(p("-2", "3"), p("-3", "5")),
                        Line(p("-3", "5"), p("-4", "3")),
                    ),
                    True,
                )
                rectangle = Curve(
                    (
                        Line(p("2", "-4"), p("4", "-4")),
                        Line(p("4", "-4"), p("4", "-2")),
                        Line(p("4", "-2"), p("2", "-2")),
                        Line(p("2", "-2"), p("2", "-4")),
                    ),
                    True,
                )
                entities = (
                    Entity(
                        EntityId("art:line"),
                        Kind.LINE,
                        "PACKAGE GEOMETRY/ASSEMBLY_TOP",
                        Curve((Line(p("-4", "-4"), p("-2", "-2")),)),
                        D("0.1"),
                    ),
                    Entity(
                        EntityId("art:arc"),
                        Kind.ARC,
                        "PACKAGE GEOMETRY/ASSEMBLY_TOP",
                        Curve((Arc(p("2", "0"), p("0", "2"), p("0", "0"), False),)),
                        D("0.1"),
                    ),
                    Entity(
                        EntityId("art:circle"),
                        Kind.CIRCLE,
                        "PACKAGE GEOMETRY/SILKSCREEN_TOP",
                        Circle(p("4", "4"), D("1")),
                        D("0.12"),
                    ),
                    Entity(
                        EntityId("art:shape"),
                        Kind.SHAPE,
                        "PACKAGE GEOMETRY/ASSEMBLY_TOP",
                        triangle,
                        filled=True,
                    ),
                    Entity(
                        EntityId("art:rectangle"),
                        Kind.RECTANGLE,
                        "PACKAGE GEOMETRY/PLACE_BOUND_TOP",
                        rectangle,
                        filled=True,
                    ),
                )
                artwork_io.write(path, replace(artwork, entities=entities), preserve_id=True)
                result = build(read(footprint.root), root / "result.dra", root / "state", runtime)
                self.assertTrue(result.output.is_file())
                self.assertTrue((result.diagnostics / "reopen/operation.complete").is_file())


if __name__ == "__main__":
    unittest.main()
