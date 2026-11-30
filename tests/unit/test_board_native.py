"""Blank native audit cannot hide persistent state behind empty geometry collections."""

import re
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from plaineda.board import model as m
from plaineda.board import source as board_source
from plaineda.board.capabilities import Feature, Status
from plaineda.board.ports import BoardBuildPlan
from plaineda.board.source import blank, from_data, required_features
from plaineda.core.constraints import ConstraintRule, CSet, CSetLayerGroup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, loads
from plaineda.core.geometry import Arc as GeometryArc
from plaineda.core.geometry import Line as GeometryLine
from plaineda.core.geometry import Path as GeometryPath
from plaineda.core.geometry import Point as GeometryPoint
from plaineda.core.values import EntityId, Units
from plaineda.footprint.constraints import Definition
from plaineda.native.allegro import observation as shared_observation
from plaineda.native.allegro import profile
from plaineda.native.allegro.board import (
    connections,
    drawing,
    property_dictionary,
    stackups,
    technology,
)
from plaineda.native.allegro.board import constraints as board_constraints
from plaineda.native.allegro.board import observation as board_observation
from plaineda.native.allegro.board.audit import differences, records
from plaineda.native.allegro.board.port import (
    PROFILE,
    SUPPORTED,
    AllegroBoardPort,
    bootstrap,
    preflight,
)
from plaineda.native.allegro.board.routing import plan
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from plaineda.native.allegro.observation import read as read_observation
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.skill import string
from tests.fixtures.board_native import connected_board
from tests.fixtures.board_rigid_flex import rigid_flex_board
from tests.support import temporary_directory


def observation(locator="dbid:first", **changes):
    root = NativeObject(
        locator,
        Fields(
            (
                ("nets", None),
                ("objType", "design"),
                ("prop", Foreign("propList:ephemeral")),
                ("readOnly", True),
            )
        ),
        (("VERSION_ID", "generated-save-time"), ("AUTHOR_INTENT", "keep")),
    )
    base = Observation(
        locator,
        ("LAYOUT", "BOARD"),
        (root,),
        (("paramDesign", Fields((("accuracy", 4), ("units", "millimeters")))),),
        (),
        (
            ("attachments", None),
            ("property_definitions", ()),
            ("property_user", ()),
            ("property_visibility", ()),
            ("test-setting", False),
            ("root-ref", Foreign(locator)),
        ),
    )
    return replace(base, **changes)


class BoardNativeAuditTests(unittest.TestCase):
    def test_builtin_maximum_via_count_is_a_typed_net_owner_not_a_user_dictionary(self):
        authored = replace(
            connected_board(),
            logical=m.BoardLogical(
                nets=(m.Net("SIG_A", properties=(m.Property("MAX_VIA_COUNT", 1),)),)
            ),
        )

        preflight(authored)
        self.assertEqual(authored.properties.definitions, ())
        self.assertEqual(property_dictionary.plan(authored.properties.definitions), ())

        for value in (True, "1", D("1")):
            invalid = replace(
                authored,
                logical=m.BoardLogical(
                    nets=(m.Net("SIG_A", properties=(m.Property("MAX_VIA_COUNT", value),)),)
                ),
            )
            with self.subTest(value=value), self.assertRaises(PlainEDAError):
                preflight(invalid)

        redeclared = replace(
            authored,
            properties=m.BoardProperties(
                definitions=(m.PropertyDefinition("MAX_VIA_COUNT", "INTEGER", ("nets",)),)
            ),
        )
        with self.assertRaises(PlainEDAError) as caught:
            preflight(redeclared)
        self.assertIn("built-in Net property", caught.exception.diagnostic.message)
        with self.assertRaises(PlainEDAError) as caught:
            property_dictionary.plan(redeclared.properties.definitions)
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_PROPERTY_DEFINITION_UNSUPPORTED")

    def test_builtin_maximum_via_count_native_assignment_reads_only_on_nets(self):
        decoded = property_dictionary.read_assignments(
            (("MAX_VIA_COUNT", "1"),), (), Units("mm", 4), "nets", "logical.nets[SIG_A]"
        )
        self.assertEqual(decoded, (m.Property("MAX_VIA_COUNT", 1),))

        with self.assertRaises(PlainEDAError) as caught:
            property_dictionary.read_assignments(
                (("MAX_VIA_COUNT", "1"),), (), Units("mm", 4), "pins", "pins[R1.1]"
            )
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_NATIVE_PROPERTIES_UNCLASSIFIED")
        with self.assertRaises(PlainEDAError) as caught:
            property_dictionary.read_assignments(
                (("MAX_VIA_COUNT", "1.5"),), (), Units("mm", 4), "nets", "logical.nets[SIG_A]"
            )
        self.assertEqual(caught.exception.diagnostic.code, "INVALID_NATIVE_PROPERTY")

    def test_native_nil_property_lists_are_empty_but_missing_inventory_stays_unclassified(self):
        empty_fields = {"property_user", "property_visibility", "property_definitions"}
        value = observation(
            inventory=tuple(
                (key, None if key in empty_fields else data)
                for key, data in observation().inventory
            )
        )
        self.assertEqual(property_dictionary.read(value, from_data(blank())), ())

        missing = replace(
            value,
            inventory=tuple((key, data) for key, data in value.inventory if key != "property_user"),
        )
        with self.assertRaises(PlainEDAError) as caught:
            property_dictionary.read(missing, from_data(blank()))
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_NATIVE_PROPERTIES_UNCLASSIFIED")

    def test_board_observer_acquires_named_order_and_zone_boundaries_before_completion(self):
        code, required = board_observation.program()
        marker = '(pedaRecord "complete" (list t))'
        self.assertEqual(code.count(marker), 1)
        self.assertLess(code.index('"board_stackups"'), code.index(marker))
        self.assertLess(code.index('"board_zone_index"'), code.index(marker))
        self.assertIn("pedaZone->shapeBoundary", code)
        self.assertIn("(foreach field (list 'bus)", code)
        self.assertIn("(axlSchedule net t)", code)
        self.assertIn('"board_net_classes"', code)
        self.assertIn("(axlNetClassGet net domain nil)", code)
        self.assertIn("axlSchedule", required)
        self.assertIn("axlNetClassGet", required)
        self.assertIn("axlXSectionGet", required)

    def test_observer_composition_preserves_reads_under_line_wrapping(self):
        controls = (shared_observation.program(("CALLER_PROPERTY",)), board_observation.program())
        original_literal = shared_observation.literal

        def wrapped(value):
            return original_literal(value).replace("'branch ", "'branch\n  ")

        original_resource = shared_observation.resource

        def wrapped_resource(name):
            return (
                original_resource(name)
                .replace(
                    "(foreach field ${single_relations}",
                    "(foreach field\n  ${single_relations}",
                )
                .replace(
                    "(foreach field ${collection_relations}",
                    "(foreach field\n  ${collection_relations}",
                )
            )

        with (
            patch.object(shared_observation, "literal", side_effect=wrapped),
            patch.object(shared_observation, "resource", side_effect=wrapped_resource),
        ):
            wrapped_programs = (
                shared_observation.program(("CALLER_PROPERTY",)),
                board_observation.program(),
            )
        for (control, expected), (code, required) in zip(controls, wrapped_programs, strict=True):
            with self.subTest(board="axlMaterialGet" in required):
                self.assertEqual(required, expected)
                self.assertEqual(" ".join(code.split()), " ".join(control.split()))
                self.assertIn("'branch\n", code)
                self.assertEqual(code.count('(pedaRecord "complete" (list t))'), 1)
                self.assertEqual(code.count("(close pedaObservation)"), 1)
                self.assertIn("plaineda/allegro-observation/1", code)
                singles, collections, mixed = re.findall(
                    r"foreach field\s+\(list (.*?)\)\s*\(when", code, re.S
                )
                is_board = "axlMaterialGet" in required
                self.assertEqual(
                    singles.split(),
                    [
                        "'" + name
                        for name in (
                            *shared_observation.SINGLE_RELATIONS,
                            *(("compdef", "symbol") if is_board else ()),
                        )
                    ],
                )
                self.assertEqual(
                    collections.split(),
                    [
                        "'" + name
                        for name in (
                            *shared_observation.COLLECTION_RELATIONS,
                            *(
                                (
                                    "region",
                                    "functions",
                                    "instances",
                                    "ratsnest",
                                    "netGroup",
                                    "pinpair",
                                )
                                if is_board
                                else ()
                            ),
                        )
                    ],
                )
                self.assertEqual(mixed.split(), ["'bus"] if is_board else [])
                self.assertEqual('"board_materials"' in code, is_board)
                self.assertEqual('"board-pad-geometry:"' in code, is_board)
                self.assertIn('"dynamic_shape_ownership"', code)
                self.assertIn("(axlDBGetProperties object)", code)
        self.assertIn('(setq pedaRequiredProperties (list "CALLER_PROPERTY"))', controls[0][0])
        self.assertIn("(foreach name pedaRequiredProperties", controls[0][0])
        board_code = controls[1][0]
        pad_body = board_code.split("(defun pedaPad (pad)", 1)[1].split("(defun ", 1)[0]
        self.assertEqual(pad_body.count("(pedaBoardPadGeometry pad)"), 1)
        self.assertLess(
            pad_body.index("(unless (arrayref pedaObserved key)"),
            pad_body.index("(pedaBoardPadGeometry pad)"),
        )
        self.assertIn("(if (listp value)", board_code)
        self.assertIn("(foreach child value (pedaObject child))", board_code)
        self.assertIn("(pedaObject value)", board_code)

    def test_runtime_material_capability_is_required_only_for_board(self):
        with temporary_directory() as root:
            path = root / "runtime.sexp"
            for operation, required in (
                ("footprint", shared_observation.program()[1]),
                ("board", board_observation.program()[1]),
            ):
                for missing in (None, "axlMaterialGet"):
                    with self.subTest(operation=operation, missing=missing):
                        rows = " ".join(
                            f"({string(name)} {'nil' if name == missing else 't'})"
                            for name in required
                        )
                        path.write_text(
                            f'("plaineda/allegro-runtime/1" {string(profile.release())} ({rows}))',
                            encoding="utf-8",
                        )
                        if operation == "board" and missing:
                            with self.assertRaises(PlainEDAError) as caught:
                                profile.verify(path, required)
                            self.assertEqual(
                                caught.exception.diagnostic.code, "CAPABILITY_PROFILE_MISMATCH"
                            )
                        else:
                            self.assertEqual(profile.verify(path, required), profile.release())

    def test_footprint_requirement_order_matches_saved_runtime_fingerprint(self):
        # This is the public sequence recorded by existing Footprint observations.
        prior = (
            *profile.BASE_FUNCTIONS,
            "axlDBGetProperties",
            "axlDBGetAttachedText",
            "axlDBTextBlockGetName",
            "axlDBGetPad",
            "axlPathGetWidth",
            "axlPathGetPathSegs",
            "axlPathSegGetEndPoint",
            "axlPathSegGetArcCenter",
            "axlPathSegGetArcClockwise",
            "axlPathSegGetWidth",
            "axlDBGetShapes",
            "axlDBRefreshId",
            "axlVisibleDesign",
            "axlClearSelSet",
            "axlSetFindFilter",
            "axlAddSelectAll",
            "axlGetSelSet",
            "axlClasses",
            "axlColorGet",
            "axlSubclasses",
            "axlXSectionGet",
            "axlPadUserMaskLayers",
            "axlDBGridGet",
            "axlDBGetPropDict",
            "axlDBGetPropDictEntry",
            "axlGetAllAttachmentNames",
            "axlGetAttachment",
            "axlDBGetTextStyleCharacteristics",
            "axlStepGet",
            "axlDBGetTextStyle",
            "axlCNSEcsetValueGet",
            "axlCNSEcsetModeGet",
            "axlCnsList",
            "axlCNSGetPhysical",
            "axlCNSGetSpacing",
            "axlCNSGetSameNet",
            "axlCNSPhysicalModeGet",
            "axlCNSSpacingModeGet",
            "axlCNSSameNetModeGet",
            "axlCNSIsCsetLocked",
            "axlSetParam",
        )
        self.assertEqual(shared_observation.program()[1], prior)

    def test_named_stackup_zone_plan_uses_authored_names_and_an_unfilled_outline(self):
        program = "\n".join(plan(rigid_flex_board()))
        self.assertIn('axlXSectionCreateStackup "FLEX"', program)
        self.assertIn('axlXSectionAssign "FLEX" "TOP"', program)
        self.assertIn('axlZoneCreate "FLEX_TAIL" pedaZoneOutline', program)
        self.assertIn('axlZoneSet pedaZone \'stackup "FLEX"', program)
        self.assertIn('axlDBCreateOpenShape pedaPath nil "RIGID FLEX/ZONE_OUTLINE"', program)
        self.assertNotIn("PLAINEDA_ZONE_", program)
        self.assertEqual(PROFILE.gate(Feature.RIGID_FLEX).status, Status.SUPPORTED)

    def test_primary_multilayer_stackup_plan_adds_named_conductors_and_dielectric_gaps(self):
        for names in (
            ("TOP", "INNER1", "BOTTOM"),
            ("TOP", "INNER1", "INNER2", "BOTTOM"),
        ):
            with self.subTest(names=names):
                authored = m.BoardTechnology(
                    layers=tuple(m.Layer(name) for name in names[1:-1]),
                    stackups=(m.Stackup("PRIMARY", names),),
                )
                technology.validate(authored, geometry=False)
                program = "\n".join(stackups.plan(authored, Units("mm", 4)))
                self.assertEqual(
                    program.count("BOARD_INTERNAL_CONDUCTOR_CREATE_FAILED"), len(names) - 2
                )
                self.assertEqual(
                    program.count("BOARD_INTERNAL_DIELECTRIC_CREATE_FAILED"), len(names) - 2
                )
                for name in names[1:-1]:
                    self.assertIn(f'?name "{name}" ?layerType "CONDUCTOR"', program)
                self.assertIn('?layerType "DIELECTRIC" ?material "FR-4"', program)

    def test_primary_six_conductor_stackup_preserves_signal_and_plane_kinds(self):
        names = ("TOP", "GND", "INNER1", "INNER2", "POWER", "BOTTOM")
        authored = m.BoardTechnology(
            layers=(
                m.Layer("GND", function=m.LayerFunction.PLANE),
                m.Layer("INNER1"),
                m.Layer("INNER2"),
                m.Layer("POWER", function=m.LayerFunction.PLANE),
            ),
            stackups=(m.Stackup("PRIMARY", names),),
        )
        technology.validate(authored, geometry=False)
        program = "\n".join(stackups.plan(authored, Units("mm", 4)))
        for name, layer_type in (
            ("GND", "PLANE"),
            ("INNER1", "CONDUCTOR"),
            ("INNER2", "CONDUCTOR"),
            ("POWER", "PLANE"),
        ):
            with self.subTest(name=name):
                self.assertIn(f'?name "{name}" ?layerType "{layer_type}"', program)
        self.assertEqual(program.count("BOARD_INTERNAL_CONDUCTOR_CREATE_FAILED"), 4)
        self.assertEqual(program.count("BOARD_INTERNAL_DIELECTRIC_CREATE_FAILED"), 4)

    def test_primary_stackup_reader_preserves_named_plane_owners(self):
        names_and_types = (
            ("TOP", "CONDUCTOR"),
            ("GND", "PLANE"),
            ("INNER1", "CONDUCTOR"),
            ("INNER2", "CONDUCTOR"),
            ("POWER", "PLANE"),
            ("BOTTOM", "CONDUCTOR"),
        )
        objects = tuple(
            NativeObject(
                f"xsection:{name}",
                Fields((("layerType", layer_type), ("name", name), ("objType", "xsection"))),
                None,
            )
            for name, layer_type in names_and_types
        )
        source = replace(
            observation(),
            objects=objects,
            inventory=(
                (
                    "board_stackups",
                    (("PRIMARY", tuple(Foreign(item.locator) for item in objects)),),
                ),
                ("board_zone_index", None),
            ),
        )
        acquired = stackups.read(source, Units("mm", 4))
        self.assertEqual(
            acquired.effective_stackups[0].layers,
            tuple(name for name, _ in names_and_types),
        )
        self.assertEqual(
            tuple((layer.name, layer.function) for layer in acquired.layers),
            (
                ("GND", m.LayerFunction.PLANE),
                ("INNER1", m.LayerFunction.SIGNAL),
                ("INNER2", m.LayerFunction.SIGNAL),
                ("POWER", m.LayerFunction.PLANE),
            ),
        )

    def test_primary_stackup_rejects_plane_outer_layers_and_more_than_four_internal(self):
        plane_top = m.BoardTechnology(
            layers=(m.Layer("TOP", function=m.LayerFunction.PLANE),),
        )
        with self.assertRaises(PlainEDAError):
            technology.validate(plane_top, geometry=False)

        names = ("TOP", "I1", "I2", "I3", "I4", "I5", "BOTTOM")
        seven_layer = m.BoardTechnology(
            layers=tuple(m.Layer(name) for name in names[1:-1]),
            stackups=(m.Stackup("PRIMARY", names),),
        )
        technology.validate(seven_layer, geometry=False)

    def test_cset_planning_runs_after_primary_multilayer_creation(self):
        board = from_data(blank())
        board = replace(
            board,
            technology=m.BoardTechnology(
                layers=(m.Layer("INNER1"),),
                stackups=(m.Stackup("PRIMARY", ("TOP", "INNER1", "BOTTOM")),),
            ),
            constraints=m.BoardConstraints(
                csets=(CSet("POWER", "physical", (ConstraintRule("width_min", D("0.30")),)),)
            ),
        )
        port = AllegroBoardPort(Runtime(Path("cadence"), "Allegro_Test"))
        captured: list[str] = []

        def run(output: Path, code: str, **kwargs) -> None:
            captured.append(code)
            result = output / "result.brd"
            result.parent.mkdir(parents=True, exist_ok=True)
            result.write_bytes(b"fixture")

        with temporary_directory() as staging, patch.object(Runtime, "run", side_effect=run):
            port.materialize(
                BoardBuildPlan(board, "source-digest", required_features(board)), staging
            )
        self.assertEqual(len(captured), 1)
        code = captured[0]
        self.assertLess(
            code.index("BOARD_INTERNAL_CONDUCTOR_CREATE_FAILED"),
            code.index("axlCNSSetPhysical"),
        )

    def test_live_board_layer_acquisition_follows_primary_conductor_order(self):
        names = ("TOP", "GND", "INNER1", "INNER2", "POWER", "BOTTOM")
        primary = m.Stackup("PRIMARY", names)
        physical_layers = tuple(
            SimpleNamespace(
                name=name,
                kind=kind,
                thickness=D("0"),
                typical_width=None,
                conductivity=D("0"),
                ignore_in_analysis=False,
                etch_angle=None,
                embedded=None,
                differential_coupling=None,
                differential_spacing=None,
                material="",
                dielectric_constant=None,
                loss_tangent=None,
                frequency_table=(),
                shield=None,
            )
            for name, kind in (
                ("TOP", "CONDUCTOR"),
                ("", "DIELECTRIC"),
                ("GND", "PLANE"),
                ("", "DIELECTRIC"),
                ("INNER1", "CONDUCTOR"),
                ("", "DIELECTRIC"),
                ("INNER2", "CONDUCTOR"),
                ("", "DIELECTRIC"),
                ("POWER", "PLANE"),
                ("", "DIELECTRIC"),
                ("BOTTOM", "CONDUCTOR"),
            )
        )
        with (
            patch(
                "plaineda.native.allegro.board.technology.stackups.read",
                return_value=m.BoardTechnology(
                    layers=(
                        m.Layer("GND", function=m.LayerFunction.PLANE),
                        m.Layer("INNER1"),
                        m.Layer("INNER2"),
                        m.Layer("POWER", function=m.LayerFunction.PLANE),
                    ),
                    stackups=(primary,),
                ),
            ),
            patch(
                "plaineda.native.allegro.board.technology.physical.read",
                return_value=SimpleNamespace(stackup=physical_layers),
            ),
        ):
            acquired = technology.layers(observation())
        self.assertEqual(tuple(layer.name for layer in acquired.layers), names)
        self.assertEqual(
            (acquired.layers[1].name, acquired.layers[1].function), ("GND", m.LayerFunction.PLANE)
        )
        self.assertEqual(
            (acquired.layers[2].name, acquired.layers[2].function),
            ("INNER1", m.LayerFunction.SIGNAL),
        )
        self.assertEqual(
            (acquired.layers[4].name, acquired.layers[4].function), ("POWER", m.LayerFunction.PLANE)
        )

    def test_internal_signal_layer_overrides_remain_outside_the_profile(self):
        authored = m.BoardTechnology(
            layers=(m.Layer("INNER1", width=D("0.2")),),
            stackups=(m.Stackup("PRIMARY", ("TOP", "INNER1", "BOTTOM")),),
        )
        code = "\n".join(technology.plan(authored, geometry=False))
        self.assertIn("?width 0.2", code)

    def test_zone_accepts_simple_line_polygons_and_rejects_invalid_boundary_geometry(self):
        a, b, c = (GeometryPoint(D(x), D(y)) for x, y in ((0, 0), (10, 0), (5, 8)))
        triangle = GeometryPath(
            (GeometryLine(a, b), GeometryLine(b, c), GeometryLine(c, a)), closed=True
        )
        base = rigid_flex_board().technology
        technology = replace(base, zones=(replace(base.zones[0], boundary=triangle),))
        stackups.validate(technology)
        program = "\n".join(stackups.plan(technology, Units("mm", 4)))
        self.assertIn('axlZoneCreate "FLEX_TAIL" pedaZoneOutline', program)

        d, e, f, g = (GeometryPoint(D(x), D(y)) for x, y in ((0, 0), (10, 8), (0, 8), (6, 0)))
        bowtie = GeometryPath(
            (
                GeometryLine(d, e),
                GeometryLine(e, f),
                GeometryLine(f, g),
                GeometryLine(g, d),
            ),
            closed=True,
        )
        self.assertFalse(stackups.simple_polygon(bowtie))

        h, i, j = (GeometryPoint(D(x), D(y)) for x, y in ((0, 0), (10, 0), (5, 8)))
        curved = GeometryPath(
            (GeometryArc(h, i, GeometryPoint(D(5), D(0))), GeometryLine(i, j), GeometryLine(j, h)),
            closed=True,
        )
        self.assertFalse(stackups.simple_polygon(curved))

        collinear = GeometryPath(
            (
                GeometryLine(GeometryPoint(D(0), D(0)), GeometryPoint(D(5), D(0))),
                GeometryLine(GeometryPoint(D(5), D(0)), GeometryPoint(D(10), D(0))),
                GeometryLine(GeometryPoint(D(10), D(0)), GeometryPoint(D(0), D(0))),
            ),
            closed=True,
        )
        self.assertFalse(stackups.simple_polygon(collinear))

        lower = [GeometryPoint(D(index), D(0)) for index in range(257)]
        upper = [GeometryPoint(D(index), D(100)) for index in range(256, -1, -1)]
        many_vertices = lower + upper
        bounded = GeometryPath(
            tuple(
                GeometryLine(point, many_vertices[(index + 1) % len(many_vertices)])
                for index, point in enumerate(many_vertices)
            ),
            closed=True,
        )
        self.assertFalse(stackups.simple_polygon(bounded))

    def test_unsupported_zone_fields_and_stackup_order_fail_before_native_mutation(self):
        board = rigid_flex_board()
        base = board.technology
        cases = (
            (
                replace(base, stackups=(), zones=(replace(base.zones[0], stackup="PRIMARY"),)),
                "BOARD_NATIVE_STACKUP_UNCLASSIFIED",
            ),
            (
                replace(base, zones=(replace(base.zones[0], name=None),)),
                "BOARD_NATIVE_ZONE_NAME_REQUIRED",
            ),
            (
                replace(
                    base,
                    stackups=(m.Stackup("PRIMARY", ("BOTTOM", "TOP")), m.Stackup("FLEX", ("TOP",))),
                ),
                "BOARD_NATIVE_STACKUP_UNCLASSIFIED",
            ),
            (
                replace(
                    base,
                    stackups=(
                        m.Stackup("PRIMARY", ("TOP", "BOTTOM")),
                        m.Stackup("FLEX", ("BOTTOM",)),
                    ),
                ),
                "BOARD_NATIVE_STACKUP_UNCLASSIFIED",
            ),
            (
                replace(base, zones=(base.zones[0], replace(base.zones[0], name="OTHER"))),
                "BOARD_NATIVE_STACKUP_UNCLASSIFIED",
            ),
        )
        port = AllegroBoardPort(Runtime(Path("cadence"), "Allegro_Test"))
        for tech, code in cases:
            authored = replace(board, technology=tech)
            with (
                self.subTest(technology=tech),
                patch.object(Runtime, "run") as run,
                self.assertRaises(PlainEDAError) as caught,
            ):
                port.materialize(
                    BoardBuildPlan(authored, "digest", required_features(authored)), Path("unused")
                )
            run.assert_not_called()
            self.assertEqual(caught.exception.diagnostic.code, code)

    def test_missing_native_stackup_and_zone_acquisition_fails_closed(self):
        with self.assertRaises(PlainEDAError):
            stackups.read(observation(), Units("mm", 4))

    def test_zone_generated_keepout_is_owned_by_the_zone_reader(self):
        units = Units("mm", 4)
        expected = rigid_flex_board().technology.zones[0]
        properties = (("FIXED_PRIVATE", True), ("ZONE_OUTLINE_ID", "0"))
        zone = NativeObject(
            "zone",
            Fields(
                (
                    ("objType", "group"),
                    ("type", "ZONE_GROUP"),
                    ("name", "FLEX_TAIL"),
                    ("stackup", "FLEX"),
                    ("shapeBoundary", (Foreign("boundary"),)),
                    ("groupMembers", (Foreign("boundary"), Foreign("keepout"))),
                )
            ),
            None,
        )
        layers = tuple(
            NativeObject(
                name,
                Fields(
                    (("objType", "xsection"), ("name", name), ("layerType", "CONDUCTOR"))
                ),
                None,
            )
            for name in ("TOP", "BOTTOM")
        )
        geometry = []
        for locator, kind, layer in (
            ("boundary", "polygon", "RIGID FLEX/ZONE_OUTLINE"),
            ("keepout", "shape", "ROUTE KEEPOUT/BOTTOM"),
        ):
            segments = tuple(
                NativeObject(
                    f"{locator}-{index}",
                    Fields(
                        (
                            ("objType", "line"),
                            ("parent", Foreign(locator)),
                            ("startEnd", (
                                (segment.start.x, segment.start.y),
                                (segment.end.x, segment.end.y),
                            )),
                        )
                    ),
                    None,
                )
                for index, segment in enumerate(expected.boundary.segments)
            )
            geometry.extend(
                (
                    NativeObject(
                        locator,
                        Fields(
                            (
                                ("objType", kind),
                                ("layer", layer),
                                ("net", None),
                                ("parent", None),
                                ("parentGroups", (Foreign("zone"),)),
                                ("segments", tuple(Foreign(s.locator) for s in segments)),
                            )
                        ),
                        properties,
                    ),
                    *segments,
                )
            )
        observed = observation(
            objects=(zone, *layers, *geometry),
            inventory=(
                (
                    "board_stackups",
                    (
                        ("PRIMARY", (Foreign("TOP"), Foreign("BOTTOM"))),
                        ("FLEX", (Foreign("TOP"),)),
                    ),
                ),
                ("board_zone_index", (Foreign("zone"),)),
            ),
        )
        self.assertEqual(stackups.read(observed, units).zones, (expected,))
        self.assertEqual(drawing.read(observed, units), m.BoardDrawing())

        keepout = observed.object("keepout")
        duplicate = replace(keepout, locator="other-keepout")
        duplicate_zone = replace(
            zone,
            attributes=Fields(tuple(
                (key, (*value, Foreign("other-keepout")) if key == "groupMembers" else value)
                for key, value in zone.attributes.entries
            )),
        )
        duplicate_observation = replace(
            observed, objects=(duplicate_zone, *observed.objects[1:], duplicate)
        )
        with self.assertRaises(PlainEDAError) as caught:
            drawing.read(duplicate_observation, units)
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_NATIVE_DRAWING_UNCLASSIFIED")

        def changed(item, **fields):
            return replace(
                item,
                attributes=Fields(tuple(
                    (key, fields.get(key, value)) for key, value in item.attributes.entries
                )),
            )

        negatives = (
            ("unknown group", changed(zone, type="OTHER_GROUP")),
            ("unowned lookalike", changed(keepout, parentGroups=None)),
            ("nonreciprocal membership", changed(zone, groupMembers=(Foreign("boundary"),))),
            ("unknown property", replace(keepout, properties=(*properties, ("UNKNOWN", True)))),
            ("malformed properties", replace(keepout, properties="FIXED_PRIVATE")),
            ("duplicate property", replace(keepout, properties=(properties[0], properties[0]))),
            (
                "wrong outline identity",
                replace(keepout, properties=(
                    ("FIXED_PRIVATE", True), ("ZONE_OUTLINE_ID", "other"),
                )),
            ),
            ("other drawing layer", changed(keepout, layer="PACKAGE KEEPOUT/TOP")),
            ("different geometry", changed(keepout, segments=(Foreign("keepout-0"),))),
        )
        for label, replacement in negatives:
            candidate = replace(
                observed,
                objects=tuple(
                    replacement if item.locator == replacement.locator else item
                    for item in observed.objects
                ),
            )
            with self.subTest(case=label), self.assertRaises(PlainEDAError) as caught:
                drawing.read(candidate, units)
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_NATIVE_DRAWING_UNCLASSIFIED")

        unindexed = replace(
            observed, inventory=(observed.inventory[0], ("board_zone_index", None))
        )
        with self.assertRaises(PlainEDAError):
            drawing.read(unindexed, units)

        invalid_zone = changed(zone, shapeBoundary=None)
        candidate = replace(observed, objects=(invalid_zone, *observed.objects[1:]))
        with self.assertRaises(PlainEDAError) as caught:
            drawing.read(candidate, units)
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_NATIVE_STACKUP_UNCLASSIFIED")

        ordinary = replace(keepout, properties=())
        candidate = replace(
            observed,
            objects=tuple(
                ordinary if item.locator == "keepout" else item for item in observed.objects
            ),
        )
        self.assertEqual(
            drawing.read(candidate, units).geometry,
            (m.Drawing(m.MechanicalRole.ROUTE_KEEPOUT, expected.boundary, "ROUTE KEEPOUT/BOTTOM"),),
        )

    def test_native_change_during_live_technology_acquisition_is_rejected(self):
        with temporary_directory() as root:
            native = root / "authored.brd"
            native.write_bytes(b"original native")
            port = AllegroBoardPort(Runtime(root / "cadence", "Allegro_Test"))

            def changed(*args, **kwargs):
                native.write_bytes(b"changed during technology acquisition")
                return m.BoardTechnology()

            with (
                patch("plaineda.native.allegro.board.port.observe", return_value=observation()),
                patch(
                    "plaineda.native.allegro.board.components.read_definitions",
                    return_value=(),
                ),
                patch(
                    "plaineda.native.allegro.board.property_dictionary.read",
                    return_value=(),
                ),
                patch(
                    "plaineda.native.allegro.board.components.read_placement",
                    return_value=m.BoardPlacement(),
                ),
                patch("plaineda.native.allegro.board.connections.read", return_value=()),
                patch("plaineda.native.allegro.board.connections.read_diff_pairs", return_value=()),
                patch("plaineda.native.allegro.board.connections.read_net_groups", return_value=()),
                patch("plaineda.native.allegro.board.connections.read_buses", return_value=()),
                patch("plaineda.native.allegro.board.connections.read_schedules", return_value=()),
                patch("plaineda.native.allegro.board.connections.read_pin_pairs", return_value=()),
                patch(
                    "plaineda.native.allegro.board.connections.read_match_groups",
                    return_value=(),
                ),
                patch(
                    "plaineda.native.allegro.board.port.read_board", return_value=from_data(blank())
                ),
                patch("plaineda.native.allegro.board.technology.read", side_effect=changed),
                patch(
                    "plaineda.native.allegro.board.technology.layers",
                    return_value=m.BoardTechnology(),
                ),
                patch.object(AllegroBoardPort, "_reference", return_value=observation()),
                self.assertRaises(PlainEDAError) as caught,
            ):
                port.inspect_native(native, root / "state")
            self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")

    def test_interrupted_acquisition_keeps_its_operational_error_and_diagnostics(self):
        with temporary_directory() as root:
            native = root / "authored.brd"
            native.write_bytes(b"native input")
            port = AllegroBoardPort(Runtime(root / "cadence", "Allegro_Test"))
            for code in ("NATIVE_TIMEOUT", "CANCELLED", "INPUT_CHANGED"):
                failure = PlainEDAError(
                    code, "Interrupted acquisition.", "native/run", "Keep logs."
                )
                with (
                    self.subTest(code=code),
                    patch("plaineda.native.allegro.board.port.observe", return_value=observation()),
                    patch(
                        "plaineda.native.allegro.board.port.read_board",
                        return_value=from_data(blank()),
                    ),
                    patch(
                        "plaineda.native.allegro.board.components.read_definitions",
                        side_effect=failure,
                    ),
                    self.assertRaises(PlainEDAError) as caught,
                ):
                    port.inspect_native(native, root / "state")
                self.assertIs(caught.exception, failure)
                self.assertEqual(caught.exception.diagnostic.remedy, "Keep logs.")

    def test_property_dictionary_order_is_not_authored_but_every_field_is_compared(self):
        first = ("name", "FIRST", "dataType", "STRING")
        second = ("dataType", "INTEGER", "name", "SECOND")
        before = observation(inventory=(("property_definitions", (first, second)),))
        reordered = observation(inventory=(("property_definitions", (second, first)),))
        self.assertEqual(differences(before, reordered), ())
        edited = observation(
            inventory=(("property_definitions", (second, (*first, "newAuthoredField", 3))),)
        )
        self.assertEqual(differences(before, edited)[0].category, "property")
        duplicated = observation(inventory=(("property_definitions", (first, first)),))
        self.assertEqual(differences(before, duplicated)[0].category, "unclassified-native-state")

    def test_layer_plan_mutates_values_without_private_attachment_functions(self):
        authored = m.BoardTechnology(
            layers=(
                m.Layer(
                    "TOP",
                    thickness=D(".04"),
                    width=D(".18"),
                    conductivity=D("580000"),
                    si_ignore=False,
                    etch_factor=D("84"),
                ),
            )
        )
        code = "\n".join(technology.plan(authored, geometry=False))
        self.assertIn("?thickness 0.04", code)
        self.assertIn("?width 0.18", code)
        self.assertIn('?conductivity "580000 mho/cm"', code)
        self.assertIn("?siIgnore nil", code)
        self.assertIn("?etchFactor 84", code)
        self.assertNotIn("Attachment", code)
        self.assertEqual(
            set(technology.FUNCTIONS),
            {
                "axlXSectionGet",
                "axlXSectionSet",
                "axlXSectionModify",
                "axlGetParam",
                "axlSetParam",
                "axlMaterialGet",
            },
        )

    def test_fractional_conductivity_is_refused_before_native_mutation(self):
        authored = m.BoardTechnology(layers=(m.Layer("TOP", conductivity=D("580000.5")),))
        with self.assertRaises(PlainEDAError) as caught:
            technology.plan(authored, geometry=False)
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_NATIVE_CONDUCTIVITY_PRECISION")

    def test_etch_factor_requires_a_native_integer_in_one_of_the_supported_ranges(self):
        for value in (D("44"), D("136"), D("224"), D("316"), D("90.5")):
            authored = m.BoardTechnology(layers=(m.Layer("TOP", etch_factor=value),))
            with self.subTest(value=value), self.assertRaises(PlainEDAError) as caught:
                technology.plan(authored, geometry=False)
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_NATIVE_ETCH_FACTOR")
        for value in (D("45"), D("135"), D("225"), D("315")):
            with self.subTest(value=value):
                authored = m.BoardTechnology(layers=(m.Layer("TOP", etch_factor=value),))
                self.assertIn("?etchFactor", "\n".join(technology.plan(authored, geometry=False)))

    def test_every_extra_attachment_remains_a_residual_difference(self):
        before = observation(inventory=(("attachments", ("NATIVE",)),))
        extra = observation(inventory=(("attachments", ("NATIVE", "AUTHOR_STATE")),))
        self.assertTrue(differences(before, extra))
        self.assertEqual(differences(before, extra)[0].category, "attachment")

    def test_unsupported_technology_attributes_are_refused_before_native_mutation(self):
        board = connected_board()
        layer = replace(board.technology.layers[0], native_code=7)
        authored = replace(
            board, technology=m.BoardTechnology(layers=(layer, board.technology.layers[1]))
        )
        port = AllegroBoardPort(Runtime(Path("cadence"), "Allegro_Test"))
        with patch.object(Runtime, "run") as run, self.assertRaises(PlainEDAError) as caught:
            port.materialize(
                BoardBuildPlan(authored, "source-digest", required_features(authored)),
                Path("unused"),
            )
        run.assert_not_called()
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_NATIVE_TECHNOLOGY_UNCLASSIFIED")

    def test_ephemeral_handles_and_save_metadata_do_not_become_source_state(self):
        before = observation()
        after = observation("dbid:different")
        obj = replace(
            after.objects[0],
            properties=(("VERSION_ID", "other-save-time"), ("AUTHOR_INTENT", "keep")),
        )
        self.assertEqual(differences(before, replace(after, objects=(obj,))), ())

    def test_root_fixed_property_differs_in_decoded_board_observations(self):
        raw = (
            '("plaineda/allegro-observation/1" ("root" "root") '
            '("type" "LAYOUT" "BOARD") '
            '("object" "root" ("objType" "design") nil) '
            '("selected" nil) ("complete" t))'
        )
        with temporary_directory() as root:
            left, right = root / "left.sexp", root / "right.sexp"
            left.write_text(raw, encoding="utf-8")
            right.write_text(raw, encoding="utf-8")
            before = read_observation(left)
            self.assertEqual(differences(before, read_observation(right)), ())

            right.write_text(
                raw.replace('"design") nil', '"design") (("FIXED" t))'), encoding="utf-8"
            )
            unknowns = differences(before, read_observation(right))
            self.assertEqual(len(unknowns), 1)
            self.assertEqual(unknowns[0].location, "properties/0:design/FIXED")
            self.assertEqual(unknowns[0].category, "property")

    def test_an_authored_property_is_not_hidden_by_a_property_list_pointer(self):
        before = observation()
        obj = replace(before.objects[0], properties=(("AUTHOR_INTENT", "changed"),))
        unknowns = differences(before, replace(before, objects=(obj,)))
        self.assertEqual(len(unknowns), 1)
        self.assertEqual(unknowns[0].category, "property")
        self.assertIn("AUTHOR_INTENT", unknowns[0].location)

    def test_empty_geometry_does_not_hide_attachment_or_parameter_changes(self):
        before = observation()
        after = replace(
            before,
            parameters=(*before.parameters, ("newPersistentSetting", Fields((("value", D(2)),)))),
            inventory=tuple(
                (name, ("author-data",) if name == "attachments" else value)
                for name, value in before.inventory
            ),
        )
        unknowns = differences(before, after)
        self.assertEqual({item.category for item in unknowns}, {"attachment", "parameters"})
        self.assertEqual(
            {item.location for item in unknowns},
            {"inventory/attachments", "parameters/newPersistentSetting"},
        )

    def test_unconsumed_object_and_removed_parameter_are_unknown(self):
        before = observation()
        extra = NativeObject("dbid:net", Fields((("name", "AUTH_NET"), ("objType", "net"))), None)
        after = replace(before, objects=(*before.objects, extra), parameters=())
        unknowns = differences(before, after)
        self.assertTrue(any(item.location == "objects/1:net" for item in unknowns))
        self.assertTrue(any(item.location == "parameters/paramDesign" for item in unknowns))

    def test_boolean_and_numeric_native_facts_are_not_conflated(self):
        before = observation()
        after = replace(
            before,
            inventory=tuple(
                (name, 0 if name == "test-setting" else value) for name, value in before.inventory
            ),
        )
        self.assertTrue(differences(before, after))

    def test_unobserved_native_reference_fails_closed(self):
        before = observation()
        after = replace(before, inventory=(("hidden", Foreign("dbid:unobserved")),))
        unknowns = differences(before, after)
        self.assertEqual(unknowns[0].category, "unclassified-native-state")
        self.assertIn("outside", unknowns[0].reason)

    def test_record_projection_keeps_every_parameter_inventory_and_object(self):
        actual = records(observation())
        self.assertEqual(
            set(actual),
            {
                "design-type",
                "objects/0:design",
                "properties/0:design/AUTHOR_INTENT",
                "parameters/paramDesign",
                "inventory/attachments",
                "inventory/property_definitions",
                "inventory/property_user",
                "inventory/property_visibility",
                "inventory/test-setting",
                "inventory/root-ref",
                "selected",
            },
        )

    def test_profile_is_host_independent_and_remaining_families_are_gated(self):
        self.assertEqual(PROFILE.gate(Feature.BLANK).status, Status.SUPPORTED)
        self.assertEqual(PROFILE.gate(Feature.VIA_STRUCTURE).status, Status.EXPERIMENTAL)
        for feature in Feature:
            if feature not in SUPPORTED:
                with self.subTest(feature=feature), self.assertRaises(PlainEDAError):
                    PROFILE.require((feature,))

    def test_unit_preconditions_precede_native_mutation(self):
        with self.assertRaises(PlainEDAError) as caught:
            bootstrap(Units("mm", 0))
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_UNITS")
        with self.assertRaises(PlainEDAError) as caught_mil_five:
            bootstrap(Units("mil", 5))
        self.assertEqual(caught_mil_five.exception.diagnostic.code, "BOARD_ACCURACY_NOT_CERTIFIED")
        self.assertIn("mil/5", caught_mil_five.exception.diagnostic.message)
        self.assertIn("not certified", caught_mil_five.exception.diagnostic.message)
        program = bootstrap(Units("mm", 4), ("BOARD_GEOMETRY_SENTINEL",))
        self.assertIn('"millimeters" 4 nil', program)
        self.assertIn(
            "axlDBChangeDesignExtents (list (list -10000 -10000) (list 10000 10000))",
            program,
        )
        self.assertLess(
            program.index("axlDBChangeDesignExtents"),
            program.index("BOARD_GEOMETRY_SENTINEL"),
        )
        self.assertIn('axlSaveDesign ?design "result.brd"', program)

    def test_board_cset_preflight_is_bounded_to_supported_generic_families(self):
        base = from_data(blank(unit="mm", accuracy=4))
        authored = replace(
            base,
            constraints=m.BoardConstraints(
                csets=(CSet("POWER", "physical", (ConstraintRule("width_min", D("0.25")),)),)
            ),
        )
        self.assertIn(Feature.CONSTRAINT_CSETS, required_features(authored))
        self.assertNotIn(Feature.CONSTRAINTS, required_features(authored))
        preflight(authored)

        # Board Via List has a characterization but needs source-only proof
        # before it can move out of the experimental runtime profile.
        for via_names in ((), ("VIA_A",)):
            with self.subTest(via_names=via_names):
                physical_vias = replace(
                    base,
                    constraints=m.BoardConstraints(
                        csets=(
                            CSet(
                                "UNVERIFIED_VIAS",
                                "physical",
                                (ConstraintRule("vias", via_names),),
                            ),
                        )
                    ),
                )
                with self.assertRaises(PlainEDAError) as caught:
                    preflight(physical_vias)
                self.assertEqual(
                    caught.exception.diagnostic.code,
                    "BOARD_CSET_RULE_UNVERIFIED",
                )
                self.assertEqual(
                    caught.exception.diagnostic.location,
                    PROFILE.name,
                )

        electrical = replace(
            base,
            constraints=m.BoardConstraints(csets=(CSet("SIGNAL", "electrical"),)),
        )
        with self.assertRaises(PlainEDAError) as caught:
            preflight(electrical)
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_CSET_FAMILY_UNSUPPORTED")

        typed_values = replace(
            base,
            constraints=m.BoardConstraints(
                sets=(
                    m.ConstraintSet(
                        name="PHYSICAL",
                        family=m.ConstraintFamily.PHYSICAL,
                        minimum_width=D("0.25"),
                    ),
                )
            ),
        )
        self.assertIn(Feature.CONSTRAINTS, required_features(typed_values))
        with self.assertRaises(PlainEDAError) as caught:
            preflight(typed_values)
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_CAPABILITY")

    def test_board_native_cset_reader_preserves_generic_lock_owners(self):
        definitions = (
            Definition(EntityId("constraint:physical:POWER"), "Physical", "POWER", locked=True),
            Definition(
                EntityId("constraint:spacing:CLEARANCE"), "Spacing", "CLEARANCE", locked=True
            ),
            Definition(EntityId("constraint:same_net:LOCAL"), "SameNet", "LOCAL", locked=True),
        )
        expected = (
            CSet("POWER", "physical", locked=True),
            CSet("CLEARANCE", "spacing", locked=True),
            CSet("LOCAL", "same_net", locked=True),
        )
        board = from_data(blank(unit="mm", accuracy=4))
        with patch(
            "plaineda.native.allegro.board.constraints.native.read_generic",
            return_value=(definitions, ()),
        ):
            observed = board_constraints.read(observation(), Units("mm", 4), board)
        self.assertEqual(
            observed,
            tuple(sorted(expected, key=lambda item: (item.family, item.name))),
        )

    def test_board_cset_reader_and_writer_are_order_independent_fixed_points(self):
        units = Units("mm", 4)
        layers = ("TOP", "INNER1", "BOTTOM")
        stackup = m.Stackup("PRIMARY", layers)
        base = from_data(blank(unit="mm", accuracy=4))
        board = replace(
            base,
            technology=m.BoardTechnology(
                layers=tuple(m.Layer(name) for name in layers),
                stackups=(stackup,),
            ),
        )
        defaults = {
            layer: board_constraints.native.default_values("Physical", layer, units)
            for layer in layers
        }
        shared_width = max(values["width_min"] for values in defaults.values()) + D("0.1")
        bottom_width = shared_width + D("0.1")

        def observation_with_order(scope_order, reverse_rule_rows):
            scopes = []
            for layer in scope_order:
                values = dict(defaults[layer])
                values["width_min"] = bottom_width if layer == "BOTTOM" else shared_width
                rows = tuple(values.items())
                scopes.append((layer, tuple(reversed(rows)) if reverse_rule_rows else rows))
            generic = (
                ("physical", (("POWER", None, tuple(scopes)),)),
                ("spacing", ()),
                ("sameNet", ()),
            )
            mode_groups = {}
            for (family, name), value in board_constraints.native.generic_modes().items():
                mode_groups.setdefault(family, []).append((name, value))
            modes = tuple((family, tuple(rows)) for family, rows in mode_groups.items())
            if reverse_rule_rows:
                modes = tuple((family, tuple(reversed(rows))) for family, rows in reversed(modes))
            base_observation = observation()
            inventory = dict(base_observation.inventory)
            inventory["generic_constraints"] = generic
            inventory["generic_constraint_modes"] = modes
            return replace(base_observation, inventory=tuple(inventory.items()))

        first = observation_with_order(layers, False)
        shuffled = observation_with_order(tuple(reversed(layers)), True)
        first_csets = board_constraints.read(first, units, board)
        shuffled_csets = board_constraints.read(shuffled, units, board)
        self.assertEqual(first_csets, shuffled_csets)
        self.assertEqual(
            first_csets[0].layers,
            (
                CSetLayerGroup(
                    ("TOP", "INNER1"),
                    (ConstraintRule("width_min", shared_width),),
                ),
                CSetLayerGroup(
                    ("BOTTOM",),
                    (ConstraintRule("width_min", bottom_width),),
                ),
            ),
        )

        first_source = dumps(
            board_source.data(replace(board, constraints=m.BoardConstraints(csets=first_csets)))
        )
        shuffled_source = dumps(
            board_source.data(replace(board, constraints=m.BoardConstraints(csets=shuffled_csets)))
        )
        self.assertEqual(first_source, shuffled_source)
        reopened = board_source.from_data(loads(first_source))
        second_source = dumps(board_source.data(reopened))
        self.assertEqual(first_source, second_source)
        self.assertEqual(reopened.constraints.csets, first_csets)

    def test_board_mode_reader_preserves_family_and_check_owner(self):
        from plaineda.native.allegro import constraints as native_constraints

        defaults = native_constraints.generic_modes()
        selected = {
            ("Physical", "allow_ts"): "off",
            ("Spacing", "shape_shape"): "off",
            ("SameNet", "shape_shape"): "on",
        }
        by_family = {}
        for (family, name), default in defaults.items():
            by_family.setdefault(family, []).append((name, selected.get((family, name), default)))
        modes = tuple((family, tuple(rows)) for family, rows in by_family.items())
        base = observation()
        inventory = dict(base.inventory)
        inventory["generic_constraints"] = (
            ("physical", ()),
            ("spacing", ()),
            ("sameNet", ()),
        )
        inventory["generic_constraint_modes"] = modes
        board = from_data(blank(unit="mm", accuracy=4))

        decoded = board_constraints.read_state(
            replace(base, inventory=tuple(inventory.items())), board.units, board
        )

        self.assertEqual(
            decoded.modes,
            (
                m.ConstraintMode("Physical", "allow_ts", "off"),
                m.ConstraintMode("SameNet", "shape_shape", "on"),
                m.ConstraintMode("Spacing", "shape_shape", "off"),
            ),
        )
        self.assertEqual(decoded.csets, ())

    def test_board_generic_mode_reader_refuses_batch_for_every_generic_family(self):
        defaults = board_constraints.native.generic_modes()
        base = observation()
        board = from_data(blank(unit="mm", accuracy=4))
        for selected in (
            ("Physical", "allow_ts"),
            ("Spacing", "shape_shape"),
            ("SameNet", "shape_shape"),
        ):
            with self.subTest(selected=selected):
                by_family = {}
                for (family, name), value in defaults.items():
                    if (family, name) == selected:
                        value = "batch"
                    by_family.setdefault(family, []).append((name, value))
                inventory = dict(base.inventory)
                inventory["generic_constraints"] = (
                    ("physical", ()),
                    ("spacing", ()),
                    ("sameNet", ()),
                )
                inventory["generic_constraint_modes"] = tuple(
                    (family, tuple(rows)) for family, rows in by_family.items()
                )

                with self.assertRaises(PlainEDAError) as caught:
                    board_constraints.read_state(
                        replace(base, inventory=tuple(inventory.items())), board.units, board
                    )

                self.assertEqual(
                    caught.exception.diagnostic.code,
                    "BOARD_NATIVE_CONSTRAINT_MODE_UNCLASSIFIED",
                )
                self.assertEqual(
                    caught.exception.diagnostic.location,
                    f"{selected[0]}.{selected[1]}=batch",
                )

    def test_board_mode_reader_preserves_characterized_electrical_owner(self):
        defaults = board_constraints.native.DEFAULT_MODES
        electrical_modes = tuple(
            (
                name,
                "batch"
                if name
                in {
                    "Impedance",
                    "Maximum_Via_Count",
                    "Relative_Propagation_Delay",
                }
                else value,
            )
            for name, value in defaults.items()
        )
        base = observation()
        inventory = dict(base.inventory)
        inventory["generic_constraints"] = (
            ("physical", ()),
            ("spacing", ()),
            ("sameNet", ()),
        )
        generic_modes = board_constraints.native.generic_modes()
        by_family = {}
        for (family, name), value in generic_modes.items():
            by_family.setdefault(family, []).append((name, value))
        inventory["generic_constraint_modes"] = tuple(
            (family, tuple(rows)) for family, rows in by_family.items()
        )
        inventory["electrical_constraint_modes"] = electrical_modes
        board = from_data(blank(unit="mm", accuracy=4))

        decoded = board_constraints.read_state(
            replace(base, inventory=tuple(inventory.items())), board.units, board
        )

        self.assertEqual(
            decoded.modes,
            (
                m.ConstraintMode("Electrical", "Impedance", "batch"),
                m.ConstraintMode("Electrical", "Maximum_Via_Count", "batch"),
                m.ConstraintMode("Electrical", "Relative_Propagation_Delay", "batch"),
            ),
        )

    def test_board_cset_reader_classifies_only_validated_netclass_group_owners(self):
        base = observation()
        root = base.objects[0]
        root = replace(
            root,
            attributes=Fields(tuple(sorted((*root.attributes.entries, ("ecsets", None))))),
        )
        net = NativeObject("net:NET_A", Fields((("name", "NET_A"), ("objType", "net"))), None)
        net_class = NativeObject(
            "group:POWER_RAILS",
            Fields(
                (
                    ("groupMembers", (Foreign("net:NET_A"),)),
                    ("name", "POWER_RAILS"),
                    ("objType", "group"),
                    ("type", "NETCLASS"),
                )
            ),
            (("PHYSICAL_CONSTRAINT_SET", "CLASS_POWER"),),
        )
        inventory = dict(base.inventory)
        inventory["board_net_classes"] = (
            (
                "POWER_RAILS",
                (("physical", ("NET_A",)), ("spacing", ()), ("electrical", ())),
            ),
        )
        inventory["electrical_constraints"] = ()
        observed = replace(
            base,
            objects=(root, net, net_class),
            inventory=tuple(inventory.items()),
        )
        board = from_data(blank(unit="mm", accuracy=4))

        decoded = board_constraints.read_state(observed, board.units, board)
        classes, memberships = connections.read_net_classes(observed)

        self.assertEqual(decoded.csets, ())
        self.assertEqual(
            classes,
            (m.NetClass("POWER_RAILS", m.NetClassDomain.PHYSICAL, "CLASS_POWER"),),
        )
        self.assertEqual(memberships["NET_A"].physical, "POWER_RAILS")

    def test_generic_cset_reader_still_rejects_unclassified_group_owners(self):
        from plaineda.native.allegro import constraints as native_constraints

        root = NativeObject(
            "design",
            Fields((("ecsets", None), ("objType", "design"))),
            None,
        )
        group = NativeObject(
            "group:UNCLASSIFIED",
            Fields((("name", "UNCLASSIFIED"), ("objType", "group"))),
            (("PHYSICAL_CONSTRAINT_SET", "CLASS_POWER"),),
        )
        observed = Observation(
            "design",
            ("LAYOUT", "BOARD"),
            (root, group),
            (),
            (),
            (("electrical_constraints", ()),),
        )

        for properties in (
            (("PHYSICAL_CONSTRAINT_SET", "CLASS_POWER"),),
            (("ELECTRICAL_CONSTRAINT_SET", "PAIR_TIMING"),),
        ):
            with self.subTest(properties=properties):
                unclassified = replace(group, properties=properties)
                candidate = replace(observed, objects=(root, unclassified))
                with self.assertRaises(PlainEDAError) as caught:
                    native_constraints.read(candidate, Units("mm", 4))
                self.assertEqual(
                    caught.exception.diagnostic.code,
                    "NATIVE_CONSTRAINT_ASSIGNMENT_UNCLASSIFIED",
                )

    def test_board_mode_reader_rejects_unprofiled_electrical_check(self):
        base = observation()
        inventory = dict(base.inventory)
        inventory["electrical_constraint_modes"] = (("Not_A_Check", "batch"),)
        with self.assertRaises(PlainEDAError) as caught:
            board_constraints.native.read_electrical_modes(
                replace(base, inventory=tuple(inventory.items()))
            )
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_CONSTRAINT_UNCLASSIFIED")

    def test_board_mode_plan_supports_only_profile_enumerated_generic_on_off(self):
        authored = replace(
            from_data(blank(unit="mm", accuracy=4)),
            constraints=m.BoardConstraints(
                modes=(
                    m.ConstraintMode("Physical", "allow_ts", "off"),
                    m.ConstraintMode("Spacing", "shape_shape", "off"),
                    m.ConstraintMode("SameNet", "shape_shape", "on"),
                )
            ),
        )

        self.assertIn(Feature.CONSTRAINT_MODES, required_features(authored))
        self.assertNotIn(Feature.CONSTRAINTS, required_features(authored))
        preflight(authored)
        program = "\n".join(board_constraints.plan(authored))
        self.assertIn('(axlCNSPhysicalModeSet "allow_ts" "off")', program)
        self.assertIn('(axlCNSSpacingModeSet "shape_shape" "off")', program)
        self.assertIn('(axlCNSSameNetModeSet "shape_shape" "on")', program)
        self.assertNotIn("axlCNSCreate", program)

    def test_analysis_mode_change_preserves_physical_cset_source_and_plan(self):
        base = from_data(blank(unit="mm", accuracy=4))
        cset = CSet("POWER", "physical", (ConstraintRule("width_min", D("0.25")),))
        without_mode = replace(
            base,
            constraints=m.BoardConstraints(csets=(cset,)),
        )
        mode_off = replace(
            without_mode,
            constraints=replace(
                without_mode.constraints,
                modes=(m.ConstraintMode("Physical", "allow_ts", "off"),),
            ),
        )
        mode_on = replace(
            without_mode,
            constraints=replace(
                without_mode.constraints,
                modes=(m.ConstraintMode("Physical", "allow_ts", "on"),),
            ),
        )

        expected_cset_payload = board_source.section_data(
            "constraints", without_mode.constraints
        ).require("csets")
        self.assertEqual(without_mode.constraints.csets, (cset,))
        self.assertEqual(mode_off.constraints.csets, without_mode.constraints.csets)
        self.assertEqual(mode_on.constraints.csets, without_mode.constraints.csets)
        self.assertEqual(
            board_source.section_data("constraints", mode_off.constraints).require("csets"),
            expected_cset_payload,
        )
        self.assertEqual(
            board_source.section_data("constraints", mode_on.constraints).require("csets"),
            expected_cset_payload,
        )

        cset_plan = board_constraints.plan(without_mode)
        off_plan = board_constraints.plan(mode_off)
        on_plan = board_constraints.plan(mode_on)
        self.assertEqual(off_plan[:-1], cset_plan)
        self.assertEqual(on_plan[:-1], cset_plan)
        self.assertIn('(axlCNSPhysicalModeSet "allow_ts" "off")', off_plan[-1])
        self.assertIn('(axlCNSPhysicalModeSet "allow_ts" "on")', on_plan[-1])
        self.assertNotEqual(off_plan[-1], on_plan[-1])

    def test_board_mode_plan_supports_only_characterized_electrical_checks(self):
        for name in ("Impedance", "Maximum_Via_Count", "Relative_Propagation_Delay"):
            for value in ("on", "off", "batch"):
                with self.subTest(name=name, value=value):
                    authored = replace(
                        from_data(blank(unit="mm", accuracy=4)),
                        constraints=m.BoardConstraints(
                            modes=(m.ConstraintMode("Electrical", name, value),)
                        ),
                    )
                    preflight(authored)
                    program = "\n".join(board_constraints.plan(authored))
                    self.assertIn(
                        f'(axlCNSEcsetModeSet "{name}" "{value}")',
                        program,
                    )

        for mode in (
            m.ConstraintMode("Electrical", "Not_A_Documented_Check", "batch"),
            m.ConstraintMode("Electrical", "Impedance", "invalid"),
            m.ConstraintMode("Electrical", "Maximum_Via_Count", "invalid"),
            m.ConstraintMode("Electrical", "Relative_Propagation_Delay", "invalid"),
            m.ConstraintMode("SameNet", "shape_shape", "batch"),
        ):
            with self.subTest(mode=mode):
                rejected = replace(
                    from_data(blank(unit="mm", accuracy=4)),
                    constraints=m.BoardConstraints(modes=(mode,)),
                )
                with self.assertRaises(PlainEDAError) as caught:
                    preflight(rejected)
                self.assertEqual(
                    caught.exception.diagnostic.code,
                    "BOARD_CONSTRAINT_MODE_UNSUPPORTED",
                )

    def test_materialization_requires_only_apis_emitted_for_selected_modes(self):
        cases = (
            (
                (m.ConstraintMode("Electrical", "Impedance", "batch"),),
                {"axlCNSEcsetModeSet"},
            ),
            (
                (m.ConstraintMode("Physical", "allow_ts", "off"),),
                {"axlCNSPhysicalModeSet"},
            ),
            (
                (m.ConstraintMode("SameNet", "shape_shape", "on"),),
                {"axlCNSSameNetModeSet"},
            ),
            (
                (
                    m.ConstraintMode("Electrical", "Maximum_Via_Count", "on"),
                    m.ConstraintMode("Spacing", "shape_shape", "off"),
                ),
                {"axlCNSEcsetModeSet", "axlCNSSpacingModeSet"},
            ),
            (
                (m.ConstraintMode("Electrical", "Relative_Propagation_Delay", "batch"),),
                {"axlCNSEcsetModeSet"},
            ),
        )
        mode_api_names = {
            "axlCNSEcsetModeSet",
            "axlCNSPhysicalModeSet",
            "axlCNSSpacingModeSet",
            "axlCNSSameNetModeSet",
        }
        for modes, expected in cases:
            with self.subTest(modes=modes):
                authored = replace(
                    from_data(blank(unit="mm", accuracy=4)),
                    constraints=m.BoardConstraints(modes=modes),
                )
                captured: dict[str, object] = {}

                def run(output: Path, code: str, _captured=captured, **kwargs) -> None:
                    _captured.update(kwargs)
                    _captured["code"] = code
                    result = output / "result.brd"
                    result.parent.mkdir(parents=True, exist_ok=True)
                    result.write_bytes(b"fixture")

                port = AllegroBoardPort(Runtime(Path("cadence"), "Allegro_Test"))
                with (
                    temporary_directory() as staging,
                    patch.object(Runtime, "run", side_effect=run),
                ):
                    port.materialize(
                        BoardBuildPlan(authored, "source-digest", required_features(authored)),
                        staging,
                    )

                required = set(captured["required"])
                emitted = {name for name in mode_api_names if name in str(captured["code"])}
                self.assertEqual(emitted, expected)
                self.assertEqual(required & mode_api_names, expected)

    def test_materialization_attests_unconditional_bootstrap_apis(self):
        authored = from_data(blank(unit="mm", accuracy=4))
        captured: dict[str, object] = {}

        def run(output: Path, code: str, _captured=captured, **kwargs) -> None:
            _captured.update(kwargs)
            _captured["code"] = code
            result = output / "result.brd"
            result.parent.mkdir(parents=True, exist_ok=True)
            result.write_bytes(b"fixture")

        port = AllegroBoardPort(Runtime(Path("cadence"), "Allegro_Test"))
        with temporary_directory() as staging, patch.object(Runtime, "run", side_effect=run):
            port.materialize(
                BoardBuildPlan(authored, "source-digest", required_features(authored)), staging
            )

        api = "axlDBChangeDesignExtents"
        self.assertIn(api, str(captured["code"]))
        self.assertIn(api, set(captured["required"]))

    def test_board_mode_plan_rejects_unknown_and_uncharacterized_values(self):
        for mode in (
            m.ConstraintMode("Electrical", "Not_A_Documented_Check", "off"),
            m.ConstraintMode("Spacing", "not_a_check", "off"),
            m.ConstraintMode("Spacing", "shape_shape", "batch"),
        ):
            with self.subTest(mode=mode):
                authored = replace(
                    from_data(blank(unit="mm", accuracy=4)),
                    constraints=m.BoardConstraints(modes=(mode,)),
                )
                with self.assertRaises(PlainEDAError) as caught:
                    preflight(authored)
                self.assertEqual(
                    caught.exception.diagnostic.code,
                    "BOARD_CONSTRAINT_MODE_UNSUPPORTED",
                )

    def test_heterogeneous_physical_cset_keeps_new_layer_at_native_default(self):
        base = from_data(blank(unit="mm", accuracy=4))
        cset = CSet(
            "POWER",
            "physical",
            layers=(
                CSetLayerGroup(("TOP", "INNER1"), (ConstraintRule("width_min", D("0.30")),)),
                CSetLayerGroup(("BOTTOM",), (ConstraintRule("width_min", D("0.25")),)),
            ),
        )
        second = replace(
            base,
            technology=m.BoardTechnology(
                layers=(m.Layer("INNER1"), m.Layer("INNER2")),
                stackups=(m.Stackup("PRIMARY", ("TOP", "INNER1", "INNER2", "BOTTOM")),),
            ),
            constraints=m.BoardConstraints(csets=(cset,)),
        )
        preflight(second)
        plan = "\n".join(board_constraints.plan(second))
        for layer, value in (("TOP", "0.3"), ("INNER1", "0.3"), ("BOTTOM", "0.25")):
            self.assertIn(f'(axlCNSSetPhysical "POWER" "{layer}" \'width_min {value})', plan)
        inner2_default = board_constraints.native.default_values(
            "Physical", "INNER2", Units("mm", 4)
        )["width_min"]
        self.assertNotEqual(inner2_default, D("0.30"))
        self.assertNotIn('(axlCNSSetPhysical "POWER" "INNER2" \'width_min', plan)

    def test_net_owned_cset_assignments_are_limited_to_supported_families(self):
        base = from_data(blank(unit="mm", accuracy=4))
        cset = CSet("POWER", "physical", (ConstraintRule("width_min", D("0.25")),))
        authored = replace(
            base,
            logical=m.BoardLogical(
                nets=(
                    m.Net(
                        "VCORE",
                        csets=m.NetCSetAssignments(physical="POWER"),
                    ),
                )
            ),
            constraints=m.BoardConstraints(csets=(cset,)),
        )
        self.assertIn(Feature.CONSTRAINT_CSETS, required_features(authored))
        self.assertIn(Feature.CONSTRAINT_ASSIGNMENTS, required_features(authored))
        program = "\n".join((*board_constraints.plan(authored), *plan(authored)))
        self.assertIn("(defun pedaBoardNet (name)", program)
        self.assertIn('"PHYSICAL_CONSTRAINT_SET" "POWER"', program)

        electrical = replace(
            base,
            logical=m.BoardLogical(
                nets=(m.Net("VCORE", csets=m.NetCSetAssignments(electrical="PAIR_TIMING")),)
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        "PAIR_TIMING",
                        "electrical",
                        (ConstraintRule("Maximum_Via_Count", 2),),
                        locked=True,
                    ),
                )
            ),
        )
        preflight(electrical)
        electrical_program = "\n".join((*board_constraints.plan(electrical), *plan(electrical)))
        self.assertIn('(axlCNSEcsetCreate "PAIR_TIMING")', electrical_program)
        self.assertIn(
            '(axlCNSEcsetValueSet "PAIR_TIMING" \'Maximum_Via_Count 2)', electrical_program
        )
        self.assertIn('(axlCNSCsetLock \'electrical "PAIR_TIMING" t)', electrical_program)
        self.assertIn('"ELECTRICAL_CONSTRAINT_SET" "PAIR_TIMING"', electrical_program)
        self.assertIn(Feature.CONSTRAINT_CSETS, required_features(electrical))
        self.assertIn(Feature.CONSTRAINT_ASSIGNMENTS, required_features(electrical))

        with self.assertRaises(PlainEDAError):
            replace(
                electrical,
                logical=replace(
                    electrical.logical,
                    nets=(m.Net("VCORE", csets=m.NetCSetAssignments(physical="PAIR_TIMING")),),
                ),
            )
        with self.assertRaises(PlainEDAError):
            replace(
                electrical,
                logical=replace(
                    electrical.logical,
                    nets=(m.Net("VCORE", csets=m.NetCSetAssignments(electrical="MISSING")),),
                ),
            )

        non_net = replace(
            base,
            constraints=m.BoardConstraints(
                csets=(cset,),
                assignments=(
                    m.ConstraintAssignment(
                        "POWER", m.Target(layer="TOP"), m.ConstraintFamily.PHYSICAL
                    ),
                ),
            ),
        )
        with self.assertRaises(PlainEDAError) as caught:
            preflight(non_net)
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_CAPABILITY")

    def test_connected_route_plan_preserves_explicit_net_geometry_and_segment_widths(self):
        board = connected_board()
        program = "\n".join(plan(board))
        self.assertIn('axlDBCreateNet "SIG_A"', program)
        self.assertIn('axlDBCreateNet "SIG_EMPTY"', program)
        self.assertIn('axlDBCreateOpenShape pedaPath t "ETCH/TOP" "SIG_A"', program)
        self.assertIn('axlDBCreatePath pedaPath "ETCH/TOP" "SIG_A"', program)
        self.assertIn("axlPathArcCenter pedaPath 0.3", program)
        self.assertIn("axlPathLine pedaPath 0.4", program)
        self.assertEqual(program.count("axlDBCreateOpenShape"), len(board.copper.shapes))

    def test_floating_named_route_is_refused_before_native_mutation(self):
        board = replace(connected_board(), copper=m.BoardCopper())
        port = AllegroBoardPort(Runtime(Path("cadence"), "Allegro_Test"))
        with patch.object(Runtime, "run") as run, self.assertRaises(PlainEDAError) as caught:
            port.materialize(
                BoardBuildPlan(board, "source-digest", required_features(board)), Path("unused")
            )
        run.assert_not_called()
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_FLOATING_ROUTE")

    def test_extra_copper_semantics_refuse_before_mutation_but_net_properties_have_a_plan(self):
        board = connected_board()
        cases = (
            replace(board, copper=m.BoardCopper((replace(board.copper.shapes[0], priority=1),))),
        )
        port = AllegroBoardPort(Runtime(Path("cadence"), "Allegro_Test"))
        for authored in cases:
            with (
                self.subTest(board=authored),
                patch.object(Runtime, "run") as run,
                self.assertRaises(PlainEDAError) as caught,
            ):
                port.materialize(
                    BoardBuildPlan(authored, "source-digest", required_features(authored)),
                    Path("unused"),
                )
            run.assert_not_called()
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_NATIVE_SLICE")
        net_property = replace(
            board,
            logical=m.BoardLogical(
                (
                    m.Net("SIG_A", properties=(m.Property("AUTHOR", "keep"),)),
                    m.Net("SIG_EMPTY"),
                )
            ),
            properties=m.BoardProperties(
                definitions=(m.PropertyDefinition("AUTHOR", "STRING", ("nets",)),)
            ),
        )
        code = "\n".join(plan(net_property))
        self.assertIn('(axlDBCreatePropDictEntry "AUTHOR" "STRING" (list "nets")', code)
        self.assertIn('(pedaBoardNet "SIG_A")', code)
        self.assertIn('(list "AUTHOR" "keep")', code)
