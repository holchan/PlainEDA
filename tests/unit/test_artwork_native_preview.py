"""Keep incomplete moved-artwork previews outside the preservation proof."""

import json
import sys
import unittest
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal, localcontext
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Artwork, Circle, Entity, Kind, Point
from plaineda.footprint.sources import Sources
from plaineda.native.allegro import foreign_attachments, layer_state
from plaineda.native.allegro.observation import Fields, Observation
from plaineda.native.allegro.source_reader import Decoded


class MovedArtworkPreviewTests(unittest.TestCase):
    def setUp(self):
        self.units = Units("mm", 4)
        self.assembly = "PACKAGE GEOMETRY/ASSEMBLY_TOP"
        self.silk = "PACKAGE GEOMETRY/SILKSCREEN_TOP"
        self.circles = (
            Entity(None, Kind.CIRCLE, self.assembly, Circle(Point(2, 4), Decimal("0.5"))),
            Entity(None, Kind.CIRCLE, self.silk, Circle(Point(2, 2), Decimal("0.5"))),
        )
        self.body = Entity(
            None, Kind.SHAPE, "ETCH/TOP", Circle(Point(0, 0), Decimal(2)), filled=True
        )
        self.etch = Artwork(
            "ETCH/TOP",
            self.units,
            (
                self.body,
                Entity(
                    None,
                    Kind.VOID,
                    "ETCH/TOP",
                    Circle(Point(-1, 0), Decimal("0.25")),
                    owner=self.body,
                ),
                Entity(
                    None,
                    Kind.VOID,
                    "ETCH/TOP",
                    Circle(Point(1, 0), Decimal("0.5")),
                    owner=self.body,
                ),
            ),
            "ETCH/TOP",
        )
        sources = replace(
            Sources.empty(EntityId("preview"), "edited", self.units),
            artworks=tuple(Artwork(e.layer, self.units, (e,), e.layer) for e in self.circles),
        )
        self.decoded = Decoded(sources, (), ())
        palette = layer_state.profile().palette
        styles = (
            ("PACKAGE GEOMETRY", "ASSEMBLY_TOP", 74),
            ("PACKAGE GEOMETRY", "SILKSCREEN_TOP", 24),
            ("ETCH", "TOP", 57),
        )
        self.observed = Observation(
            "root",
            ("SYMBOL", "PACKAGE"),
            (),
            (
                ("paramDesign", Fields(())),
                *(
                    (
                        f"paramLayerGroup:{group}/paramLayer:{name}",
                        Fields(
                            (
                                ("color", color),
                                ("name", name),
                                ("objType", "paramLayer"),
                                ("parentName", group),
                                ("visible", True),
                            )
                        ),
                    )
                    for group, name, color in styles
                ),
            ),
            (),
            (
                (
                    "layer_palette",
                    (
                        palette.background,
                        palette.colors,
                        len(palette.colors),
                        layer_state.profile().patterns,
                    ),
                ),
            ),
        )
        # Literal acquired package rows after the move; no ETCH rows were emitted.
        self.value = {
            "design": {
                "comps": [
                    {
                        "points": [{"x": 15000, "y": 15000}, {"x": 25000, "y": 25000}],
                        "type": 3,
                        "text": "",
                        "orientation": 3,
                        "radius": 5000,
                        "width": 0.0,
                        "color": [{"r": 99, "g": 139, "b": 58, "a": 255}],
                        "class": "PACKAGE GEOMETRY",
                        "subclass": "SILKSCREEN_TOP",
                    },
                    {
                        "points": [{"x": 15000, "y": 35000}, {"x": 25000, "y": 45000}],
                        "type": 3,
                        "text": "",
                        "orientation": 3,
                        "radius": 5000,
                        "width": 0.0,
                        "color": [{"r": 117, "g": 255, "b": 217, "a": 255}],
                        "class": "PACKAGE GEOMETRY",
                        "subclass": "ASSEMBLY_TOP",
                    },
                    {},
                ]
            },
            "text": {
                "comps": [
                    {
                        "name": "input",
                        "type": "Package",
                        "units": "Millimeters",
                        "accuracy": 4,
                        "pins": 0,
                    }
                ]
            },
        }

    def accepts(self, value, decoded=None, **kwargs):
        return foreign_attachments.generated_preview(
            "_QuickViewJson",
            json.dumps(value).encode(),
            self.observed,
            decoded or self.decoded,
            **kwargs,
        )

    def full_source(self):
        return replace(
            self.decoded,
            sources=replace(
                self.decoded.sources, artworks=(*self.decoded.sources.artworks, self.etch)
            ),
        )

    def test_exact_moved_package_rows_match_in_either_order_with_explicit_name(self):
        with localcontext() as context:
            context.clear_flags()
            self.assertTrue(self.accepts(self.value, design_name="input"))
            self.assertFalse(any(context.flags.values()))
        reordered = deepcopy(self.value)
        reordered["design"]["comps"][:2] = reversed(reordered["design"]["comps"][:2])
        self.assertTrue(self.accepts(reordered, design_name="input"))

    def test_complete_native_source_refuses_missing_shape_and_both_voids(self):
        self.assertFalse(self.accepts(self.value, self.full_source(), design_name="input"))
        self.assertFalse(self.accepts(self.value, self.full_source()))

    def test_native_input_label_is_not_the_default_generated_label(self):
        self.assertFalse(self.accepts(self.value))
        self.assertFalse(self.accepts(self.value, design_name="edited"))
        candidate = deepcopy(self.value)
        candidate["text"]["comps"][0]["name"] = "plaineda_build"
        self.assertTrue(self.accepts(candidate))
        self.assertFalse(self.accepts(candidate, self.full_source()))

    def complete_value(self):
        # Constructed matcher control, not evidence that native emitted these rows.
        result = deepcopy(self.value)
        red, green, blue = layer_state.profile().palette.colors[56]
        for left, bottom, right, top, radius, filled in (
            (-20000, -20000, 20000, 20000, 20000, True),
            (-12500, -2500, -7500, 2500, 2500, False),
            (5000, -5000, 15000, 5000, 5000, False),
        ):
            row = {
                "points": [{"x": left, "y": bottom}, {"x": right, "y": top}],
                "type": 3,
                "text": "",
                "orientation": 3,
                "radius": radius,
                "width": 0,
                "color": [{"r": red, "g": green, "b": blue, "a": 255}],
                "class": "ETCH",
                "subclass": "TOP",
            }
            if filled:
                row["bgcolor"] = [{"r": red, "g": green, "b": blue, "a": 127}]
            result["design"]["comps"].insert(-1, row)
        return result

    def test_constructed_complete_preview_requires_every_shape_and_void(self):
        complete = self.complete_value()
        self.assertTrue(self.accepts(complete, self.full_source(), design_name="input"))
        for index in range(5):
            with self.subTest(missing=index):
                candidate = deepcopy(complete)
                del candidate["design"]["comps"][index]
                self.assertFalse(self.accepts(candidate, self.full_source(), design_name="input"))

    def test_stale_or_cross_layer_circle_geometry_refuses(self):
        for points in (
            [{"x": 5000, "y": 15000}, {"x": 15000, "y": 25000}],
            [{"x": 15000, "y": 15000}, {"x": 25000, "y": 25000}],
            [{"x": 15000, "y": 35000}, {"x": 25000, "y": 45001}],
        ):
            with self.subTest(points=points):
                candidate = deepcopy(self.value)
                candidate["design"]["comps"][1]["points"] = points
                self.assertFalse(self.accepts(candidate, design_name="input"))

    def test_row_grammar_geometry_layer_color_and_types_remain_exact(self):
        for key, value in (
            ("radius", 5001),
            ("radius", False),
            ("width", 1),
            ("width", False),
            ("type", 2),
            ("type", True),
            ("orientation", 1),
            ("text", "authored"),
            ("class", "ETCH"),
            ("subclass", "ASSEMBLY_BOTTOM"),
            ("extra", 0),
            ("points", [{"x": 15000, "y": 15000, "z": 0}, {"x": 25000, "y": 25000}]),
            ("color", [{"r": 99, "g": 139, "b": 59, "a": 255}]),
            ("color", [{"r": 99, "g": 139, "b": 58, "a": 254}]),
            ("color", [{"r": 99, "g": 139, "b": 58, "a": 255, "extra": 0}]),
        ):
            with self.subTest(field=key, value=value):
                candidate = deepcopy(self.value)
                candidate["design"]["comps"][0][key] = value
                self.assertFalse(self.accepts(candidate, design_name="input"))

    def test_preview_and_source_multiplicity_must_agree(self):
        candidate = deepcopy(self.value)
        candidate["design"]["comps"].insert(0, deepcopy(candidate["design"]["comps"][0]))
        self.assertFalse(self.accepts(candidate, design_name="input"))
        silk = self.decoded.sources.artworks[1]
        repeated = replace(
            self.decoded,
            sources=replace(
                self.decoded.sources,
                artworks=(
                    self.decoded.sources.artworks[0],
                    replace(silk, entities=silk.entities * 2),
                ),
            ),
        )
        self.assertTrue(self.accepts(candidate, repeated, design_name="input"))
        self.assertFalse(self.accepts(self.value, repeated, design_name="input"))

    def test_complete_framing_and_unknown_payload_refusal(self):
        for rows in (self.value["design"]["comps"][:-1], [*self.value["design"]["comps"], {}]):
            candidate = deepcopy(self.value)
            candidate["design"]["comps"] = rows
            self.assertFalse(self.accepts(candidate, design_name="input"))
        for payload in (b"{}", b"[]", b"null", b'{"design":{},"design":{}}'):
            self.assertFalse(
                foreign_attachments.generated_preview(
                    "_QuickViewJson", payload, self.observed, self.decoded
                )
            )
        self.assertFalse(
            foreign_attachments.generated_preview(
                "unowned", json.dumps(self.value).encode(), self.observed, self.decoded
            )
        )


if __name__ == "__main__":
    unittest.main()
