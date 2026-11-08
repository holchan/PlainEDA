"""Layer appearance has one owner; native aggregates and physical views must agree."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import freeze, table
from plaineda.core.values import EntityId, Units
from plaineda.footprint.display import LayerStyle, Palette
from plaineda.footprint.parameters import Display, Settings
from plaineda.footprint.technology import DrawingLayer, PhysicalLayer, Technology
from plaineda.native.allegro import layer_coverage, layer_state
from plaineda.native.allegro.observation import Fields, Observation


def fields(**values):
    return Fields(tuple(sorted(values.items())))


def observation():
    selected = layer_state.profile()
    leaf = dict(
        objType="paramLayer",
        name="ALPHA",
        parentName="BOARD GEOMETRY",
        userDefined=True,
        isEtch=None,
        number=0,
        drcPhotoType="positive",
        nextLayer=None,
        thickness=None,
        fillinMaterial=None,
        material=None,
        type=None,
        color=24,
        pattern=0,
        visible=True,
    )
    return Observation(
        "root",
        ("SYMBOL", "PACKAGE"),
        (),
        (
            (
                "paramLayerGroup",
                fields(objType="paramLayerGroup", nChildren=1, groupMembers=("BOARD GEOMETRY",)),
            ),
            (
                "paramLayerGroup:BOARD GEOMETRY",
                fields(
                    objType="paramLayerGroup",
                    name="BOARD GEOMETRY",
                    nChildren=1,
                    groupMembers=("ALPHA",),
                    color=24,
                    pattern=0,
                    visible=True,
                ),
            ),
            ("paramLayerGroup:BOARD GEOMETRY/paramLayer:ALPHA", fields(**leaf)),
        ),
        (),
        (
            ("layers", (("BOARD GEOMETRY", ("ALPHA",), ("ALPHA",)),)),
            ("layer_palette", (selected.palette.background, selected.palette.colors, 192, 16)),
        ),
    )


def change(observed, name, **values):
    return replace(
        observed,
        parameters=tuple(
            (key, fields(**{**dict(row.entries), **values}) if key == name else row)
            for key, row in observed.parameters
        ),
    )


class LayerDisplayTests(unittest.TestCase):
    def setUp(self):
        self.observed = observation()
        self.layer = "paramLayerGroup:BOARD GEOMETRY/paramLayer:ALPHA"
        self.group = "paramLayerGroup:BOARD GEOMETRY"
        self.technology = Technology(
            (DrawingLayer(EntityId("layer:alpha"), 0, "BOARD GEOMETRY/ALPHA"),), ()
        )
        self.units = Units("mil", 2)

    def test_sparse_sources_and_equal_default_presence_have_live_values(self):
        self.assertEqual(layer_state.read(self.observed), Display())
        authored = Display(
            layers=(("BOARD GEOMETRY/ALPHA", LayerStyle(24, 0, True)),),
            palette=layer_state.profile().palette,
        )
        presence = layer_state.presence(authored)
        self.assertEqual(
            layer_state.read(self.observed, presence=presence, palette_present=True), authored
        )
        edited = change(self.observed, self.layer, color=27, pattern=3, visible=None)
        live = layer_state.read(edited, presence=presence, palette_present=True)
        self.assertEqual(live.layers, (("BOARD GEOMETRY/ALPHA", LayerStyle(27, 3, False)),))
        self.assertEqual(Settings.read(Settings(display=live).document()).display, live)
        with self.assertRaises(PlainEDAError):
            layer_state.read(self.observed, presence=(("BOARD GEOMETRY/MISSING", ("color",)),))

    def test_display_case_aliases_select_one_canonical_layer(self):
        display = Display(
            "etch/top", "Etch/Bottom", layers=(("Board Geometry/alpha", LayerStyle(27)),)
        )
        self.assertEqual(display.active_layer, "ETCH/TOP")
        self.assertEqual(display.alternate_layer, "ETCH/BOTTOM")
        self.assertEqual(display.layers, (("BOARD GEOMETRY/ALPHA", LayerStyle(27)),))
        self.assertIn('"BOARD GEOMETRY/ALPHA"', "\n".join(layer_state.plan(display)))
        self.assertEqual(Settings.read(Settings(display=display).document()).display, display)

    def test_nondefault_palette_is_exact_and_malformed_channels_fail(self):
        selected = layer_state.profile().palette
        colors = list(selected.colors)
        colors[0] = (13, 27, 191)
        palette = Palette((9, 17, 32), tuple(colors))
        observed = replace(
            self.observed,
            inventory=(
                self.observed.inventory[0],
                ("layer_palette", (palette.background, palette.colors, 192, 16)),
            ),
        )
        self.assertEqual(layer_state.read(observed).palette, palette)
        layer_state.verify(Display(palette=palette), observed)
        with self.assertRaisesRegex(PlainEDAError, "palette differs"):
            layer_state.verify(Display(), observed)
        for raw in (
            ((0, 0, 256), selected.colors, 192, 16),
            ((0, 0, 0), selected.colors, 191, 16),
            ((0, 0, 0), selected.colors, 192, 17),
        ):
            with self.subTest(raw=raw[0]), self.assertRaises(PlainEDAError):
                layer_state.palette(replace(observed, inventory=(("layer_palette", raw),)))

    def test_source_integral_numbers_follow_the_schema_integer_semantics(self):
        document = (
            Settings()
            .document()
            .with_field(
                "display",
                table(
                    freeze(
                        {
                            "layers": {"A/B": {"color": D("27.0"), "pattern": D("3.0")}},
                            "palette": {
                                "background": [D("0.0"), 0, 0],
                                "colors": [[1, D("2.0"), 3]],
                            },
                        }
                    )
                ),
            )
        )
        display = Settings.read(document).display
        self.assertEqual(display.layers, (("A/B", LayerStyle(27, 3)),))
        self.assertEqual(display.palette, Palette((0, 0, 0), ((1, 2, 3),)))
        self.assertIs(type(display.palette.colors[0][1]), int)

    def test_unknown_source_fields_and_invalid_names_do_not_disappear(self):
        for name, style in (
            ("BAD", {"color": 1}),
            ("A/B/C", {"color": 1}),
            ("A/B", {}),
            ("A/B", {"visible": 0}),
            ("A/B", {"color": True}),
            ("A/B", {"opacity": 1}),
        ):
            document = (
                Settings()
                .document()
                .with_field(
                    "display",
                    table(
                        freeze(
                            {
                                "layers": {name: style},
                            }
                        )
                    ),
                )
            )
            with self.subTest(name=name, style=style), self.assertRaises(PlainEDAError):
                Settings.read(document)
        with self.assertRaises(PlainEDAError):
            Display(layers=(("A/B", LayerStyle(1)), ("a/b", LayerStyle(2))))
        with self.assertRaises(PlainEDAError):
            layer_state.plan(Display(layers=(("A/B", LayerStyle(193)),)))
        with self.assertRaises(PlainEDAError):
            layer_state.plan(Display(layers=(("A/B", LayerStyle(pattern=16)),)))
        with self.assertRaises(PlainEDAError) as caught:
            Settings.read(
                Settings()
                .document()
                .with_field(
                    "display",
                    table(
                        freeze(
                            {
                                "layers": {"A/B": {"color": 1}, "BAD": {"color": 1}},
                            }
                        )
                    ),
                )
            )
        self.assertIn("['BAD']", caught.exception.diagnostic.location)

    def test_appearance_does_not_exempt_unknown_layer_fields_or_membership(self):
        safe = layer_coverage.classified(self.observed, self.observed, self.technology, self.units)
        self.assertEqual(safe, {self.group, self.layer})
        for changes in (
            {"newField": 1},
            {"material": "SILICON"},
            {"isEtch": True},
            {"number": True},
            {"nextLayer": "HIDDEN"},
        ):
            actual = layer_coverage.classified(
                change(self.observed, self.layer, **changes),
                self.observed,
                self.technology,
                self.units,
            )
            self.assertNotIn(self.layer, actual)
            self.assertNotIn(self.group, actual)

        for changes in ({"visible": -1}, {"color": 25}, {"newField": True}):
            actual = layer_coverage.classified(
                change(self.observed, self.group, **changes),
                self.observed,
                self.technology,
                self.units,
            )
            self.assertNotIn(self.group, actual)
        missing = replace(
            self.observed,
            inventory=(
                ("layers", (("BOARD GEOMETRY", ("ALPHA", "MISSING"), ("ALPHA",)),)),
            ),
        )
        with self.assertRaises(PlainEDAError):
            layer_coverage.classified(missing, self.observed, self.technology, self.units)

    def test_authored_drawing_parameters_are_covered_only_when_exactly_owned(self):
        owner = Technology(
            (
                DrawingLayer(
                    EntityId("layer:alpha"),
                    0,
                    "BOARD GEOMETRY/ALPHA",
                    is_etch=True,
                    drc_photo_type="negative",
                    next_layer="BETA",
                ),
            ),
            (),
        )
        authored = change(
            self.observed,
            self.layer,
            isEtch=True,
            drcPhotoType="negative",
            nextLayer="BETA",
        )
        self.assertEqual(
            layer_coverage.classified(authored, self.observed, owner, self.units),
            {self.group, self.layer},
        )
        for changes in (
            {"isEtch": None},
            {"drcPhotoType": "positive"},
            {"nextLayer": "OTHER"},
        ):
            changed = layer_coverage.classified(
                change(authored, self.layer, **changes), self.observed, owner, self.units
            )
            self.assertNotIn(self.layer, changed)
            self.assertNotIn(self.group, changed)
        self.assertFalse(
            layer_coverage.classified(authored, self.observed, Technology((), ()), self.units)
        )

    def test_custom_layer_membership_order_is_owned_by_the_source_array(self):
        member_order = ("Z_LAST", "A_FIRST")
        owner = Technology(
            (
                DrawingLayer(EntityId("layer:z"), 0, "BOARD GEOMETRY/Z_LAST"),
                DrawingLayer(EntityId("layer:a"), 1, "BOARD GEOMETRY/A_FIRST"),
            ),
            (),
        )
        base = dict(dict(self.observed.parameters)[self.layer].entries)
        z_fields = fields(**{**base, "name": member_order[0], "number": 0})
        a_fields = fields(**{**base, "name": member_order[1], "number": 1})
        group_fields = fields(
            **{
                **dict(dict(self.observed.parameters)[self.group].entries),
                "nChildren": 2,
                "groupMembers": member_order,
            }
        )
        authored = replace(
            self.observed,
            parameters=(
                self.observed.parameters[0],
                (self.group, group_fields),
                ("paramLayerGroup:BOARD GEOMETRY/paramLayer:Z_LAST", z_fields),
                ("paramLayerGroup:BOARD GEOMETRY/paramLayer:A_FIRST", a_fields),
            ),
            inventory=(
                ("layers", (("BOARD GEOMETRY", member_order, member_order),)),
                *self.observed.inventory[1:],
            ),
        )
        covered = layer_coverage.classified(authored, self.observed, owner, self.units)
        self.assertIn(self.group, covered)

        reversed_members = ("A_FIRST", "Z_LAST")
        reversed_observation = replace(
            authored,
            parameters=tuple(
                (
                    key,
                    fields(
                        **{
                            **dict(row.entries),
                            "groupMembers": reversed_members,
                        }
                    )
                    if key == self.group
                    else row,
                )
                for key, row in authored.parameters
            ),
            inventory=(
                ("layers", (("BOARD GEOMETRY", reversed_members, reversed_members),)),
                *authored.inventory[1:],
            ),
        )
        reversed_coverage = layer_coverage.classified(
            reversed_observation, self.observed, owner, self.units
        )
        self.assertNotIn(self.group, reversed_coverage)

    def test_missing_group_leaf_and_inventory_cannot_fall_through_to_defaults(self):
        changed = [
            replace(
                self.observed,
                parameters=tuple(
                    (name, value) for name, value in self.observed.parameters if name != removed
                ),
            )
            for removed in (self.group, self.layer)
        ]
        changed.extend(
            (
                replace(
                    self.observed,
                    parameters=(self.observed.parameters[0],),
                    inventory=(("layers", ()), self.observed.inventory[1]),
                ),
                change(self.observed, self.group, nChildren=2),
                change(self.observed, self.group, nChildren=True),
                change(self.observed, self.group, groupMembers=("ALPHA", "MISSING")),
                replace(self.observed, inventory=(self.observed.inventory[1],)),
                replace(self.observed, parameters=self.observed.parameters * 2),
            )
        )
        for observed in changed:
            for operation in (
                lambda value=observed: layer_state.read(value),
                lambda value=observed: layer_state.verify(Display(), value),
                lambda value=observed: layer_coverage.classified(
                    value, self.observed, self.technology, self.units
                ),
            ):
                with self.subTest(observed=observed), self.assertRaises(PlainEDAError) as caught:
                    operation()
                self.assertEqual(caught.exception.diagnostic.code, "NATIVE_LAYER_INVENTORY_INVALID")

    def test_new_drawing_layer_needs_a_canonical_owner(self):
        blank = replace(
            self.observed,
            parameters=(
                (
                    "paramLayerGroup",
                    fields(objType="paramLayerGroup", nChildren=0, groupMembers=None),
                ),
            ),
            inventory=(("layers", ()),),
        )
        self.assertEqual(
            layer_coverage.classified(self.observed, blank, self.technology, self.units),
            {self.group, self.layer},
        )
        self.assertFalse(
            layer_coverage.classified(self.observed, blank, Technology((), ()), self.units)
        )

    def test_registered_mask_views_need_exact_body_registration_and_typed_owner(self):
        layer = "paramLayerGroup:PIN/paramLayer:ALPHA"
        observed = replace(
            self.observed,
            parameters=tuple(
                (
                    name.replace("BOARD GEOMETRY", "PIN"),
                    fields(
                        **{
                            key: (
                                "PIN"
                                if value == "BOARD GEOMETRY"
                                else ("PIN",)
                                if value == ("BOARD GEOMETRY",)
                                else value
                            )
                            for key, value in row.entries
                        }
                    ),
                )
                for name, row in self.observed.parameters
            ),
            inventory=(("layers", (("PIN", ("ALPHA",), None),)), ("user_masks", ("ALPHA",))),
        )
        observed = change(observed, layer, userDefined=None, number=247)
        baseline = replace(
            observed,
            parameters=(
                (
                    "paramLayerGroup",
                    fields(objType="paramLayerGroup", nChildren=0, groupMembers=None),
                ),
            ),
            inventory=(("layers", ()),),
        )
        technology = Technology(
            (DrawingLayer(EntityId("layer:mask"), 0, "PIN/ALPHA", "PAD_MASK"),), ()
        )
        self.assertIn(layer, layer_coverage.classified(observed, baseline, technology, self.units))
        for value, owner in (
            (observed, Technology((), ())),
            (replace(observed, inventory=observed.inventory[:1]), technology),
            (change(observed, layer, material="unknown"), technology),
            (change(observed, layer, unknown=True), technology),
        ):
            self.assertNotIn(layer, layer_coverage.classified(value, baseline, owner, self.units))

    def test_physical_views_cannot_change_material_thickness_order_or_polarity(self):
        layers = tuple(
            PhysicalLayer(
                EntityId("layer:" + name.lower()), index, "CONDUCTOR", name, "COPPER", D("1.2")
            )
            for index, name in enumerate(("TOP", "BOTTOM"))
        )
        technology = Technology((), layers)
        leaf = dict(dict(self.observed.parameters)[self.layer].entries)
        rows = []
        for index, layer in enumerate(layers):
            values = {
                **leaf,
                "parentName": "ETCH",
                "name": layer.name,
                "isEtch": True,
                "number": index,
                "nextLayer": "BOTTOM" if index == 0 else None,
                "thickness": "1.200000 mil",
                "type": "CONDUCTOR",
                "material": "COPPER",
                "fillinMaterial": "",
            }
            rows.append(("paramLayerGroup:ETCH/paramLayer:" + layer.name, fields(**values)))
        group = "paramLayerGroup:ETCH"
        observed = replace(
            self.observed,
            parameters=(
                (
                    "paramLayerGroup",
                    fields(objType="paramLayerGroup", nChildren=1, groupMembers=("ETCH",)),
                ),
                (
                    group,
                    fields(
                        objType="paramLayerGroup",
                        name="ETCH",
                        nChildren=2,
                        groupMembers=("TOP", "BOTTOM"),
                        color=24,
                        pattern=0,
                        visible=True,
                    ),
                ),
                *rows,
            ),
            inventory=(("layers", (("ETCH", ("TOP", "BOTTOM"), ("TOP", "BOTTOM")),)),),
        )
        self.assertEqual(
            len(layer_coverage.classified(observed, observed, technology, self.units)), 3
        )
        metric = replace(
            technology,
            stackup=tuple(
                replace(layer, thickness=layer.thickness * D("0.0254")) for layer in layers
            ),
        )
        self.assertEqual(
            len(layer_coverage.classified(observed, observed, metric, Units("mm", 4))), 3
        )
        top = "paramLayerGroup:ETCH/paramLayer:TOP"
        for changes in (
            {"material": "SILVER"},
            {"thickness": "1.200001 mil"},
            {"number": 1},
            {"nextLayer": None},
            {"drcPhotoType": "negative"},
        ):
            broken = change(observed, top, **changes)
            self.assertNotIn(
                top, layer_coverage.classified(broken, observed, technology, self.units)
            )
        reversed_owner = replace(technology, stackup=tuple(reversed(layers)))
        self.assertNotIn(
            group, layer_coverage.classified(observed, observed, reversed_owner, self.units)
        )


if __name__ == "__main__":
    unittest.main()
