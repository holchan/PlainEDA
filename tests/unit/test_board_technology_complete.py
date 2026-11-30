"""Comprehensive unit tests for Board Technology and Dynamic Copper transport."""

import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.board.comparison import compare, technology_state
from plaineda.board.source import blank, from_data
from plaineda.board.unit_conversion import convert_board_units
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Circle, Line, Path, Point
from plaineda.core.values import Units
from plaineda.footprint import materials as fp_materials
from plaineda.native.allegro import materials as allegro_materials
from plaineda.native.allegro.board import copper, stackups, technology
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation


def _xsection_object(
    locator: str,
    *,
    name: str | None,
    layer_type: str,
    position: int,
    material: str = "COPPER",
    thickness: D = D("0.035"),
    width: D | None = D("0.1"),
    conductivity: str = "595900 mho/cm",
    dielectric_const: D = D("1"),
    loss_tangent: D = D("0"),
    si_ignore: bool | None = None,
    embedded: str = "NOT_EMBEDDED",
    etch_factor: int = 90,
    diff_coupling: str | None = None,
    diff_spacing: D | None = None,
    freq_dep_file: str = "",
    shield: bool | None = None,
) -> NativeObject:
    conductor = True if layer_type in {"CONDUCTOR", "PLANE"} else None
    mask = name if layer_type == "MASK" else None
    return NativeObject(
        locator,
        Fields(
            (
                ("conductor", conductor),
                ("conductivity", conductivity),
                ("constraint", None),
                ("dielectricConst", dielectric_const),
                ("diffCouplingType", diff_coupling),
                ("diffSpacing", diff_spacing),
                ("embedded", embedded),
                ("embeddedAttach", None),
                ("etchFactor", etch_factor),
                ("fillinMaterial", None),
                ("freqDepFile", freq_dep_file),
                ("layerFunction", "SURFACE" if layer_type == "SURFACE" else None),
                ("layerId", None),
                ("layerType", layer_type),
                ("lossTangent", loss_tangent),
                ("maskLayer", mask),
                ("material", material),
                ("mfg", None),
                ("name", name),
                ("negativeArtwork", None),
                ("number", position),
                ("objType", "xsection"),
                ("polyCutLayer", None),
                ("position", position),
                ("prop", None),
                ("readOnly", None),
                ("shield", shield),
                ("siIgnore", si_ignore),
                ("thickness", thickness),
                ("tolMinus", D("0")),
                ("tolPlus", D("0")),
                ("unusedPin", None),
                ("unusedVia", None),
                ("width", width),
            )
        ),
        None,
    )


_DEFAULT_UNITS = Units("mm", 4)


def _base_observation(
    *,
    units: Units = _DEFAULT_UNITS,
    extra_layers: tuple[NativeObject, ...] = (),
    zones: tuple[NativeObject, ...] = (),
    zone_boundaries: tuple[NativeObject, ...] = (),
    shape_static: Fields | None = None,
    shape_dynamic: Fields | None = None,
    fillet: Fields | None = None,
    custom_smooth: Fields | None = None,
    inventory: tuple[tuple[str, object], ...] = (),
    extra_objects: tuple[NativeObject, ...] = (),
) -> Observation:
    top = _xsection_object("xs:top", name="TOP", layer_type="CONDUCTOR", position=1)
    diel = _xsection_object(
        "xs:diel",
        name=None,
        layer_type="DIELECTRIC",
        position=2,
        material="FR-4",
        thickness=D("0.2"),
        width=None,
        conductivity="0 mho/cm",
        dielectric_const=D("4.5"),
        loss_tangent=D("0.02"),
        etch_factor=90,
    )
    bottom = _xsection_object("xs:bot", name="BOTTOM", layer_type="CONDUCTOR", position=3)
    xsections = (top, diel, *extra_layers, bottom)
    unit_name = {"mm": "millimeters", "mil": "mils"}[units.name]
    params: list[tuple[str, Fields]] = [
        ("paramDesign", Fields((("accuracy", units.accuracy), ("units", unit_name)))),
    ]
    if shape_static is not None:
        params.append(("shapeStatic", shape_static))
    if shape_dynamic is not None:
        params.append(("shapeDynamic", shape_dynamic))
    if fillet is not None:
        params.append(("fillet", fillet))
    if custom_smooth is not None:
        params.append(("customSmooth", custom_smooth))
    inv: list[tuple[str, object]] = [
        ("xsection_objects", tuple(Foreign(item.locator) for item in xsections)),
        (
            "board_stackups",
            (("PRIMARY", tuple(Foreign(item.locator) for item in xsections)),),
        ),
        ("board_zone_index", tuple(Foreign(item.locator) for item in zones)),
        ("layers", (("ETCH", ("TOP", "BOTTOM"), ()),)),
        *inventory,
    ]
    return Observation(
        "dbid:design",
        ("LAYOUT", "BOARD"),
        (*xsections, *zones, *zone_boundaries, *extra_objects),
        tuple(params),
        (),
        tuple(inv),  # type: ignore[arg-type]
    )


def _shape_static_fields(**overrides: object) -> Fields:
    defaults: dict[str, object] = {
        "objType": "shapeStatic",
        "areaSuppress": D("0.635"),
        "shapeDefault": D("0.2"),
        "pinThermalType": "Orthogonal",
        "pinDefault": D("0.2"),
        "thermalWidth": D("0.25"),
        "thermalMax": 4,
        "xHatchFillPartial": "Off",
        "minAperture": D("0.1"),
        "allowSplit": "No",
    }
    defaults.update(overrides)
    return Fields(tuple(sorted(defaults.items())))  # type: ignore[arg-type]


def _shape_dynamic_fields(**overrides: object) -> Fields:
    defaults: dict[str, object] = {
        "objType": "shapeDynamic",
        "areaSuppress": D("0.635"),
        "shapeOversize": D("0.1"),
        "pinThermalType": "Orthogonal",
        "pinOversize": D("0.1"),
        "thermalWidthFixed": D("0.25"),
        "pinMaxTherms": 4,
        "fillStyle": "Solid",
        "xHatchLineSpacing1": D("0.5"),
        "deleteIsolatedShapes": None,
    }
    defaults.update(overrides)
    return Fields(tuple(sorted(defaults.items())))  # type: ignore[arg-type]


def _fillet_fields(**overrides: object) -> Fields:
    defaults: dict[str, object] = {
        "objType": "fillet",
        "dynamic": None,
        "pinMaxOffset": D("0.25"),
        "pinMaxLineWidth": D("1.0"),
        "pinDesiredAngle": 45,
    }
    defaults.update(overrides)
    return Fields(tuple(sorted(defaults.items())))  # type: ignore[arg-type]


def _smooth_fields(**overrides: object) -> Fields:
    defaults: dict[str, object] = {
        "objType": "customSmooth",
        "minPadEntryLength": D("0.1"),
        "maxIterations": 3,
    }
    defaults.update(overrides)
    return Fields(tuple(sorted(defaults.items())))  # type: ignore[arg-type]


class BoardMaterialTransportTests(unittest.TestCase):
    @staticmethod
    def _material_observation(library: fp_materials.Library) -> Observation:
        return _base_observation(
            inventory=(("material_library", allegro_materials.write(library).decode("utf-8")),)
        )

    @staticmethod
    def _dielectric_material(frequency: str = "1000") -> fp_materials.Material:
        return fp_materials.Material(
            "RF_LAM",
            (),
            (fp_materials.Model("dielectric", ((D(frequency), D("3.48"), D("0.0037")),)),),
        )

    def test_single_dielectric_sample_reencodes_complete_typed_record(self):
        material = self._dielectric_material()
        defaults = allegro_materials.defaults()
        observed = self._material_observation(fp_materials.Library((material,)).apply(defaults))
        decoded = technology.read(observed, self._material_observation(defaults))
        self.assertEqual(
            decoded.materials,
            (m.Material("RF_LAM", dielectric_constant=D("3.48"), loss_tangent=D("0.0037")),),
        )
        self.assertEqual(
            technology._to_footprint_library(decoded.materials), fp_materials.Library((material,))
        )

    def test_changed_dielectric_curve_or_coordinate_refuses_at_material_owner(self):
        defaults = allegro_materials.defaults()
        single = self._dielectric_material()
        curve = replace(
            single,
            models=(
                fp_materials.Model(
                    "dielectric", single.models[0].rows + ((D("2000"), D("3.20"), D("0.006")),)
                ),
            ),
        )
        for material in (curve, self._dielectric_material("800")):
            for baseline in (defaults, fp_materials.Library((single,)).apply(defaults)):
                with self.subTest(material=material, baseline=baseline == defaults):
                    observed = self._material_observation(
                        fp_materials.Library((material,)).apply(defaults)
                    )
                    with self.assertRaises(PlainEDAError) as caught:
                        technology.read(observed, self._material_observation(baseline))
                    diagnostic = caught.exception.diagnostic
                    self.assertEqual(diagnostic.code, "BOARD_NATIVE_TECHNOLOGY_UNCLASSIFIED")
                    self.assertEqual(diagnostic.location, "technology.materials[name=RF_LAM]")
                    self.assertIn("dielectric model", diagnostic.message)
                    self.assertIn("coordinates", diagnostic.message)

    def test_material_thickness_flags_and_non_scalar_models_refuse_at_owner(self):
        defaults = allegro_materials.defaults()
        single = self._dielectric_material()
        cases = (
            (replace(single, thickness=D("0.20"), thickness_unit="mm"), "thickness"),
            (replace(single, flags=("Used",)), "flags"),
            (
                replace(
                    single,
                    models=(fp_materials.Model("metal", ((D("20"), D("58000000")),)),),
                ),
                "metal model",
            ),
            (
                replace(
                    single,
                    models=(
                        fp_materials.Model(
                            "thermal", ((D("25"), D("0.69"), D("1860"), D("1"), D(0), D(0)),)
                        ),
                    ),
                ),
                "thermal model",
            ),
            (
                replace(
                    single,
                    models=(
                        fp_materials.Model(
                            "cte", ((D("25"), D("0.00001775")),), reference_temperature=D("20")
                        ),
                    ),
                ),
                "cte model",
            ),
            (
                replace(
                    single,
                    models=(fp_materials.Model("tension", ((D("1"),),), enabled=False),),
                ),
                "tension model",
            ),
            (replace(single, models=()), "missing model"),
        )
        for material, reason in cases:
            with self.subTest(reason=reason):
                observed = self._material_observation(
                    fp_materials.Library((material,)).apply(defaults)
                )
                with self.assertRaises(PlainEDAError) as caught:
                    technology.read(observed, self._material_observation(defaults))
                diagnostic = caught.exception.diagnostic
                self.assertEqual(diagnostic.code, "BOARD_NATIVE_TECHNOLOGY_UNCLASSIFIED")
                self.assertEqual(diagnostic.location, "technology.materials[name=RF_LAM]")
                self.assertIn(reason, diagnostic.message)

    def test_identical_inherited_curve_and_factory_library_elide(self):
        single = self._dielectric_material()
        curve = replace(
            single,
            models=(
                fp_materials.Model(
                    "dielectric", single.models[0].rows + ((D("2000"), D("3.20"), D("0.006")),)
                ),
            ),
        )
        defaults = allegro_materials.defaults()
        library = fp_materials.Library((curve,)).apply(defaults)
        self.assertEqual(
            technology.read(
                self._material_observation(library), self._material_observation(library)
            ).materials,
            (),
        )
        self.assertEqual(
            technology.read(
                self._material_observation(defaults), self._material_observation(defaults)
            ).materials,
            (),
        )

    def test_material_removals_refuse_and_identical_removals_elide(self):
        defaults = allegro_materials.defaults()
        custom = fp_materials.Library((self._dielectric_material(),)).apply(defaults)
        missing_air = fp_materials.Library(removed=("AIR",)).apply(defaults)
        for observed, baseline, name in (
            (missing_air, defaults, "AIR"),
            (defaults, custom, "RF_LAM"),
        ):
            with self.subTest(name=name):
                with self.assertRaises(PlainEDAError) as caught:
                    technology.read(
                        self._material_observation(observed), self._material_observation(baseline)
                    )
                diagnostic = caught.exception.diagnostic
                self.assertEqual(diagnostic.code, "BOARD_NATIVE_TECHNOLOGY_UNCLASSIFIED")
                self.assertEqual(diagnostic.location, f"technology.materials[name={name}]")
                self.assertIn("removal", diagnostic.message)
        self.assertEqual(
            technology.read(
                self._material_observation(missing_air), self._material_observation(missing_air)
            ).materials,
            (),
        )

    def test_factory_material_replacement_is_compared_as_complete_definition(self):
        defaults = allegro_materials.defaults()
        replacement = replace(self._dielectric_material(), name="AIR")
        changed = fp_materials.Library((replacement,)).apply(defaults)
        decoded = technology.read(
            self._material_observation(changed), self._material_observation(defaults)
        )
        self.assertEqual(
            decoded.materials,
            (m.Material("AIR", dielectric_constant=D("3.48"), loss_tangent=D("0.0037")),),
        )
        with self.assertRaises(PlainEDAError) as caught:
            technology.read(
                self._material_observation(defaults), self._material_observation(changed)
            )
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_NATIVE_TECHNOLOGY_UNCLASSIFIED")
        self.assertEqual(caught.exception.diagnostic.location, "technology.materials[name=AIR]")

    def test_material_plan_and_cmfdb_decode_with_baseline_elision(self):
        mat = m.Material(
            name="ROGERS_4350",
            dielectric_constant=D("3.48"),
            loss_tangent=D("0.0037"),
            conductivity=D("580000"),
            thermal_conductivity=D("0.0069"),
            density=D("1860"),
        )
        tech = m.BoardTechnology(materials=(mat,))
        code = "\n".join(technology.plan(tech, geometry=False, units=Units("mm", 4)))
        self.assertIn('axlGetAttachment "CMFDBAttachment"', code)
        self.assertIn("ROGERS_4350", code)
        self.assertIn("axlSetAttachment pedaMaterialAttachment", code)

        lib = technology._to_footprint_library((mat,)).apply(allegro_materials.defaults())
        xml_text = allegro_materials.write(lib).decode("utf-8")
        baseline = _base_observation(
            inventory=(
                (
                    "material_library",
                    allegro_materials.write(allegro_materials.defaults()).decode("utf-8"),
                ),
            )
        )
        observed = _base_observation(inventory=(("material_library", xml_text),))
        decoded = technology.read(observed, baseline)
        self.assertEqual(decoded.materials, (mat,))
        self.assertEqual(technology.read(baseline, baseline).materials, ())

    def test_axl_material_get_inventory_decode(self):
        entry = (
            "name",
            "ISOLA_FR408",
            "dielectric",
            D("3.66"),
            "lossTangent",
            D("0.011"),
            "electricalConductivity",
            "595900 mho/cm",
            "thermalConductivity",
            "0.0034 w/cm-degC",
        )
        baseline = _base_observation(inventory=(("board_materials", ()),))
        observed = _base_observation(inventory=(("board_materials", (entry,)),))
        decoded = technology.read(observed, baseline)
        self.assertEqual(
            decoded.materials,
            (
                m.Material(
                    name="ISOLA_FR408",
                    dielectric_constant=D("3.66"),
                    loss_tangent=D("0.011"),
                    conductivity=D("595900"),
                    thermal_conductivity=D("0.0034"),
                ),
            ),
        )


class BoardLayerTransportTests(unittest.TestCase):
    def test_layer_fields_and_internal_layer_overrides_plan_and_read(self):
        custom_mat = m.Material(name="CUSTOM_CU", conductivity=D("500000"))
        inner_sig = m.Layer(
            "INNER1",
            function=m.LayerFunction.SIGNAL,
            material="CUSTOM_CU",
            thickness=D("0.018"),
            width=D("0.12"),
            conductivity=D("500000"),
            si_ignore=True,
            embedded=True,
            etch_factor=D("120"),
            coupling=D("1"),
            spacing=D("0.15"),
            frequency=D("1000"),
        )
        inner_plane = m.Layer(
            "GND",
            function=m.LayerFunction.PLANE,
            shield=True,
        )
        inner_diel = m.Layer(
            "CORE1",
            function=m.LayerFunction.DIELECTRIC,
            thickness=D("0.15"),
        )
        tech = m.BoardTechnology(
            materials=(custom_mat,),
            layers=(inner_sig, inner_plane, inner_diel),
            stackups=(m.Stackup("PRIMARY", ("TOP", "INNER1", "GND", "CORE1", "BOTTOM")),),
        )
        tech_code = "\n".join(technology.plan(tech, geometry=False, units=Units("mm", 4)))
        stack_code = "\n".join(stackups.plan(tech, Units("mm", 4)))
        self.assertIn('?material "CUSTOM_CU"', tech_code)
        self.assertIn('?embedded "BODY_UP"', tech_code)
        self.assertIn('?diffCouplingType "EDGE"', tech_code)
        self.assertIn("?diffSpacing 0.15", tech_code)
        self.assertIn('?freqDepFile "1000"', tech_code)
        self.assertIn("?shield t", tech_code)
        self.assertIn('?name "CORE1" ?layerType "DIELECTRIC"', stack_code)

        extra = (
            _xsection_object(
                "xs:inner1",
                name="INNER1",
                layer_type="CONDUCTOR",
                position=3,
                material="CUSTOM_CU",
                thickness=D("0.018"),
                width=D("0.12"),
                conductivity="500000 mho/cm",
                si_ignore=True,
                embedded="BODY_UP",
                etch_factor=120,
                diff_coupling="EDGE",
                diff_spacing=D("0.15"),
                freq_dep_file="1000",
            ),
            _xsection_object(
                "xs:gnd",
                name="GND",
                layer_type="PLANE",
                position=4,
                shield=True,
            ),
            _xsection_object(
                "xs:core1",
                name="CORE1",
                layer_type="DIELECTRIC",
                position=5,
                material="FR-4",
                thickness=D("0.15"),
                width=None,
                conductivity="0 mho/cm",
            ),
        )
        baseline = _base_observation()
        observed = _base_observation(extra_layers=extra)
        decoded = technology.read(observed, baseline)
        decoded_by_name = {layer.name: layer for layer in decoded.layers}
        self.assertIn("INNER1", decoded_by_name)
        self.assertEqual(decoded_by_name["INNER1"].material, "CUSTOM_CU")
        self.assertEqual(decoded_by_name["INNER1"].embedded, True)
        self.assertEqual(decoded_by_name["INNER1"].coupling, D("1"))
        self.assertEqual(decoded_by_name["INNER1"].spacing, D("0.15"))
        self.assertEqual(decoded_by_name["INNER1"].frequency, D("1000"))
        self.assertEqual(decoded_by_name["GND"].function, m.LayerFunction.PLANE)
        self.assertIsNone(decoded_by_name["GND"].shield)
        self.assertEqual(decoded_by_name["CORE1"].function, m.LayerFunction.DIELECTRIC)
        self.assertEqual(decoded_by_name["CORE1"].thickness, D("0.15"))

    def test_shield_on_signal_layer_refused(self):
        tech = m.BoardTechnology(
            layers=(m.Layer("INNER1", function=m.LayerFunction.SIGNAL, shield=True),),
            stackups=(m.Stackup("PRIMARY", ("TOP", "INNER1", "BOTTOM")),),
        )
        with self.assertRaises(PlainEDAError):
            technology.validate(tech, geometry=False, units=Units("mm", 4))

    def test_layer_unit_conversion_and_semantic_comparison(self):
        base = from_data(blank(unit="mm", accuracy=4))
        board = replace(
            base,
            technology=m.BoardTechnology(
                layers=(m.Layer("TOP", thickness=D("0.0254"), spacing=D("0.254")),),
            ),
        )
        converted = convert_board_units(board, Units("mil", 3))
        top = converted.board.technology.layers[0]
        self.assertEqual(top.thickness, D("1"))
        self.assertEqual(top.spacing, D("10"))

        defaults = m.BoardTechnology(
            materials=(m.Material("COPPER"),),
            layers=(
                m.Layer("TOP", thickness=D("0.035"), material="COPPER", shield=False),
                m.Layer("BOTTOM", thickness=D("0.035"), material="COPPER", shield=False),
            ),
        )
        actual = m.BoardTechnology(
            materials=(m.Material("COPPER"),),
            layers=(
                m.Layer("TOP", thickness=D("0.035"), material="COPPER", shield=False),
                m.Layer("BOTTOM", thickness=D("0.05"), material="COPPER", shield=False),
            ),
        )
        elided = technology_state(actual, defaults)
        self.assertEqual(elided.layers, (m.Layer("BOTTOM", thickness=D("0.05")),))
        self.assertEqual(
            compare(
                replace(base, technology=elided),
                replace(base, technology=actual),
                technology_defaults=defaults,
            ),
            (),
        )


class BoardPolicyAndZoneTransportTests(unittest.TestCase):
    def test_shape_policy_dynamic_and_static_all_fields_plan_and_read(self):
        policy = m.ShapePolicy(
            clearance=D("0.3"),
            connection=m.Connection.THERMAL,
            thermal_gap=D("0.25"),
            thermal_width=D("0.35"),
            thermal_spokes=2,
            fill=m.Fill.HATCHED,
            hatch_pitch=D("0.8"),
            minimum_island_area=D("0.25"),
            remove_islands=True,
        )
        tech = m.BoardTechnology(shape_static=policy, shape_dynamic=policy)
        code = "\n".join(technology.plan(tech, geometry=True, units=Units("mm", 4)))
        self.assertIn('(axlGetParam "shapeStatic")', code)
        self.assertIn('(axlGetParam "shapeDynamic")', code)
        self.assertIn("shapeOversize = 0.3", code)
        self.assertIn("xHatchLineSpacing1 = 0.8", code)
        self.assertIn("deleteIsolatedShapes = t", code)

        baseline = _base_observation(
            shape_static=_shape_static_fields(),
            shape_dynamic=_shape_dynamic_fields(),
        )
        observed = _base_observation(
            shape_static=_shape_static_fields(
                shapeDefault=D("0.3"),
                pinThermalType="Full contact",
                pinDefault=D("0.25"),
                thermalWidth=D("0.35"),
                thermalMax=2,
                xHatchFillPartial="Medium",
                areaSuppress=D("0.5"),
            ),
            shape_dynamic=_shape_dynamic_fields(
                shapeOversize=D("0.3"),
                pinThermalType="Full contact",
                pinOversize=D("0.25"),
                thermalWidthFixed=D("0.35"),
                pinMaxTherms=2,
                fillStyle="XHatch",
                xHatchLineSpacing1=D("0.8"),
                areaSuppress=D("0.5"),
                deleteIsolatedShapes=True,
            ),
        )
        decoded = technology.read(observed, baseline)
        expected_static = replace(
            policy, connection=m.Connection.DIRECT, hatch_pitch=None, remove_islands=None
        )
        expected_dynamic = replace(policy, connection=m.Connection.DIRECT)
        self.assertEqual(decoded.shape_static, expected_static)
        self.assertEqual(decoded.shape_dynamic, expected_dynamic)
        self.assertIsNone(technology.read(baseline, baseline).shape_dynamic)

    def test_dynamic_fillet_and_custom_smooth_plan_read_and_units(self):
        fillet = m.DynamicFilletPolicy(
            enabled=True,
            radius=D("0.5"),
            maximum_length=D("2.0"),
            minimum_angle=D("30"),
        )
        smooth = m.SmoothSettings(radius=D("0.25"), minimum_angle=D("5"))
        tech = m.BoardTechnology(dynamic_fillet=fillet, custom_smooth=smooth)
        code = "\n".join(technology.plan(tech, geometry=False, units=Units("mm", 4)))
        self.assertIn('(axlGetParam "fillet")', code)
        self.assertIn("pedaFilletParam->dynamic = t", code)
        self.assertIn("pedaFilletParam->pinMaxOffset = 0.5", code)
        self.assertIn("pedaFilletParam->pinMaxLineWidth = 2.0", code)
        self.assertIn("pedaFilletParam->pinDesiredAngle = 30", code)

        baseline = _base_observation(fillet=_fillet_fields(), custom_smooth=_smooth_fields())
        observed = _base_observation(
            fillet=_fillet_fields(
                dynamic=True,
                pinMaxOffset=D("0.5"),
                pinMaxLineWidth=D("2.0"),
                pinDesiredAngle=30,
            ),
            custom_smooth=_smooth_fields(),
        )
        decoded = technology.read(observed, baseline)
        self.assertEqual(decoded.dynamic_fillet, fillet)
        self.assertIsNone(decoded.custom_smooth)

        base = from_data(blank(unit="mm", accuracy=4))
        converted = convert_board_units(
            replace(
                base,
                technology=m.BoardTechnology(
                    dynamic_fillet=replace(fillet, radius=D("0.254"), maximum_length=D("2.54")),
                    custom_smooth=replace(smooth, radius=D("0.254")),
                ),
            ),
            Units("mil", 3),
        )
        self.assertEqual(converted.board.technology.dynamic_fillet.radius, D("10"))  # type: ignore[union-attr]
        self.assertEqual(converted.board.technology.dynamic_fillet.maximum_length, D("100"))  # type: ignore[union-attr]
        self.assertEqual(converted.board.technology.custom_smooth.radius, D("10"))  # type: ignore[union-attr]

    def test_zone_bend_radius_plan_read_and_units(self):
        boundary = Path(
            (
                Line(Point(D("0"), D("0")), Point(D("10"), D("0"))),
                Line(Point(D("10"), D("0")), Point(D("10"), D("10"))),
                Line(Point(D("10"), D("10")), Point(D("0"), D("0"))),
            ),
            True,
        )
        zone = m.Zone("FLEX", boundary, bend_radius=D("2.54"), name="BEND_ZONE")
        tech = m.BoardTechnology(
            stackups=(
                m.Stackup("PRIMARY", ("TOP", "BOTTOM")),
                m.Stackup("FLEX", ("TOP",)),
            ),
            zones=(zone,),
        )
        code = "\n".join(stackups.plan(tech, Units("mm", 4)))
        self.assertIn("axlZoneSet pedaZone 'bendRadius 2.54", code)

        zone_obj = NativeObject(
            "zone:1",
            Fields(
                (
                    ("bendRadius", D("2.54")),
                    ("name", "BEND_ZONE"),
                    ("objType", "group"),
                    ("shapeBoundary", (Foreign("shape:zone1"),)),
                    ("stackup", "FLEX"),
                    ("type", "ZONE_GROUP"),
                )
            ),
            None,
        )
        boundary_obj = NativeObject(
            "shape:zone1",
            Fields(
                (
                    ("layer", "RIGID FLEX/ZONE_OUTLINE"),
                    ("objType", "shape"),
                    ("segments", (Foreign("seg:1"), Foreign("seg:2"), Foreign("seg:3"))),
                )
            ),
            None,
        )
        segs = (
            NativeObject(
                "seg:1",
                Fields((("objType", "line"), ("startEnd", ((D("0"), D("0")), (D("10"), D("0")))))),
                None,
            ),
            NativeObject(
                "seg:2",
                Fields(
                    (("objType", "line"), ("startEnd", ((D("10"), D("0")), (D("10"), D("10")))))
                ),
                None,
            ),
            NativeObject(
                "seg:3",
                Fields((("objType", "line"), ("startEnd", ((D("10"), D("10")), (D("0"), D("0")))))),
                None,
            ),
        )
        obs = _base_observation(
            zones=(zone_obj,),
            zone_boundaries=(boundary_obj,),
            extra_objects=segs,
        )
        obs = replace(
            obs,
            inventory=tuple(
                (
                    k,
                    (
                        (
                            ("PRIMARY", (Foreign("xs:top"), Foreign("xs:diel"), Foreign("xs:bot"))),
                            ("FLEX", (Foreign("xs:top"),)),
                        )
                        if k == "board_stackups"
                        else v
                    ),
                )
                for k, v in obs.inventory
            ),
        )
        decoded = stackups.read(obs, Units("mm", 4))
        self.assertEqual(decoded.zones[0].bend_radius, D("2.54"))

        base = from_data(blank(unit="mm", accuracy=4))
        converted = convert_board_units(replace(base, technology=tech), Units("mil", 3))
        self.assertEqual(converted.board.technology.zones[0].bend_radius, D("100"))


class BoardDynamicCopperTests(unittest.TestCase):
    def test_dynamic_copper_plan_read_voids_priority_and_policy(self):
        policy = m.ShapePolicy(
            clearance=D("0.25"),
            connection=m.Connection.THERMAL,
            thermal_gap=D("0.2"),
            thermal_width=D("0.3"),
            thermal_spokes=4,
            fill=m.Fill.SOLID,
            hatch_pitch=D("0.5"),
            minimum_island_area=D("1.0"),
            remove_islands=True,
        )
        shape = m.CopperShape(
            "GND",
            "TOP",
            Circle(Point(D("0"), D("0")), D("10")),
            kind=m.ShapeKind.DYNAMIC,
            voids=(Circle(Point(D("0"), D("0")), D("2")),),
            priority=3,
            parameters=policy,
        )
        code = "\n".join(copper.plan(shape, Units("mm", 4)))
        self.assertIn('"BOUNDARY/TOP"', code)
        self.assertIn("axlDBCreateVoid", code)
        self.assertIn("DYN_CLEARANCE_OVERSIZE", code)
        self.assertIn("axlShapeRaisePriority", code)
        self.assertIn("axlShapeDynamicUpdate", code)

        with self.assertRaises(PlainEDAError):
            copper.validate(replace(shape, priority=-1))
        with self.assertRaises(PlainEDAError):
            copper.validate(replace(shape, kind=m.ShapeKind.STATIC, priority=1))

        outer_seg = NativeObject(
            "seg:outer",
            Fields(
                (
                    ("isCircle", True),
                    ("isClockwise", None),
                    ("objType", "arc"),
                    ("radius", D("10")),
                    ("xy", (D("0"), D("0"))),
                )
            ),
            None,
        )
        void_seg = NativeObject(
            "seg:void",
            Fields(
                (
                    ("isCircle", True),
                    ("isClockwise", None),
                    ("objType", "arc"),
                    ("radius", D("2")),
                    ("xy", (D("0"), D("0"))),
                )
            ),
            None,
        )
        void_obj = NativeObject(
            "shape:void",
            Fields(
                (
                    ("layer", "BOUNDARY/TOP"),
                    ("objType", "shape"),
                    ("segments", (Foreign("seg:void"),)),
                )
            ),
            None,
        )
        shape_obj = NativeObject(
            "shape:dyn",
            Fields(
                (
                    ("layer", "BOUNDARY/TOP"),
                    ("objType", "shape"),
                    ("priority", 3),
                    ("segments", (Foreign("seg:outer"),)),
                    ("voids", (Foreign("shape:void"),)),
                )
            ),
            (
                ("DYN_CLEARANCE_OVERSIZE", "0.25"),
                ("DYN_THERMAL_CON_TYPE", "thermal"),
                ("DYN_THERMAL_GAP", "0.2"),
                ("DYN_FIXED_THERMAL_WIDTH", "0.3"),
                ("DYN_MAX_THERMAL_CONNS", 4),
                ("DYN_FILL_STYLE", "solid"),
                ("DYN_HATCH_PITCH", "0.5"),
                ("DYN_ISLAND_AREA_SUPPRESS", "1.0"),
                ("DYN_DELETE_ISLANDS", True),
            ),
        )
        obs = Observation(
            "dbid:design",
            ("LAYOUT", "BOARD"),
            (shape_obj, void_obj, outer_seg, void_seg),
            (),
            (),
            (),
        )
        decoded = copper.read(shape_obj, obs, Units("mm", 4), "GND")
        self.assertEqual(decoded, shape)

    def test_internal_plane_defaults_and_stub_materials_normalize_to_bootstrap(self):
        from plaineda.board.comparison import technology_state

        defaults = m.BoardTechnology(
            layers=(
                m.Layer(
                    "TOP",
                    function=m.LayerFunction.SIGNAL,
                    material="COPPER",
                    thickness=D("0.03048"),
                    conductivity=D("596000"),
                    shield=False,
                ),
                m.Layer(
                    "BOTTOM",
                    function=m.LayerFunction.SIGNAL,
                    material="COPPER",
                    thickness=D("0.03048"),
                    conductivity=D("596000"),
                    shield=False,
                ),
            ),
            materials=(m.Material("COPPER"),),
        )
        observed = m.BoardTechnology(
            layers=(
                m.Layer(
                    "GND",
                    function=m.LayerFunction.PLANE,
                    material="COPPER",
                    thickness=D("0.03048"),
                    conductivity=D("596000"),
                    shield=True,
                ),
            ),
            materials=(m.Material("COPPER"),),
        )
        normalized = technology_state(observed, defaults)
        self.assertEqual(normalized.layers, (m.Layer("GND", function=m.LayerFunction.PLANE),))
        self.assertEqual(normalized.materials, ())
        # Stub materials with no explicit physical properties must not overwrite native tables
        stub_only = m.BoardTechnology(materials=(m.Material("COPPER"),))
        self.assertEqual(technology.plan(stub_only, geometry=False), ())


if __name__ == "__main__":
    unittest.main()
