"""A Footprint conversion joins its typed owners without adding shadow source data."""

from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from decimal import localcontext
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.constraints import ConstraintRule, CSet, CSetLayerGroup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, load, sequence, table
from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId, QuantizationPolicy, Units
from plaineda.footprint.artwork import (
    Arc,
    Artwork,
    Circle,
    Cubic,
    Entity,
    Kind,
    Line,
    Point,
    convert_artwork_units,
)
from plaineda.footprint.artwork import (
    Path as ArtworkPath,
)
from plaineda.footprint.constraints import CONSTRAINTS_SCHEMA, Constraints
from plaineda.footprint.contacts import Drill, NamedFigure, Pad, Padstack
from plaineda.footprint.masters import PadMaster
from plaineda.footprint.package import blank
from plaineda.footprint.parameters import TextBlock
from plaineda.footprint.properties import Assignment, Definition
from plaineda.footprint.sources import Sources
from plaineda.footprint.text import Text
from plaineda.footprint.unit_conversion import convert_sources_units
from tests.fixtures.csets import cset_conversion_loss_fixture
from tests.support import temporary_directory


class FootprintUnitConversionTests(unittest.TestCase):
    def test_shared_artwork_property_policy_selects_only_its_actual_owner(self):
        units = Units("mm", 4)
        layer = "ETCH/TOP"
        entity = Entity(None, Kind.SHAPE, layer, Circle(Point(D(0), D(0)), D(2)), filled=True)
        artwork = Artwork("shared", units, (entity,))
        property_entity = replace(entity, properties=table(freeze({"height": D("2.5")})))
        authored = replace(
            Sources.empty(EntityId("footprint:shared-property"), "Shared property", units),
            masters=(
                PadMaster("SHAPE_ONE", "SHAPE", artwork),
                PadMaster("FLASH_ONE", "FLASH", replace(artwork, entities=(property_entity,))),
            ),
            definitions=(Definition("HEIGHT", "DESIGN_UNITS", ("shapes",), False, "", None, None),),
        )
        policy = QuantizationPolicy("ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even")
        address = ("artwork[shared]", "entities[id=entities[0]].properties[height]")
        converted = convert_sources_units(authored, Units("mm", 0), policies={address: policy})
        self.assertEqual(converted.sources.masters[0].artwork.entities[0].properties.entries, ())
        self.assertEqual(
            converted.sources.masters[1].artwork.entities[0].properties.require("height"), D(2)
        )
        row = next(item for item in converted.report if item.field.endswith("properties[height]"))
        self.assertEqual(row.field, "entities[0].properties[height]")
        self.assertEqual(row.quantization_evidence, policy.evidence)

        ambiguous = replace(
            authored,
            masters=tuple(
                replace(master, artwork=replace(artwork, entities=(property_entity,)))
                for master in authored.masters
            ),
        )
        with self.assertRaises(PlainEDAError) as caught:
            convert_sources_units(ambiguous, Units("mm", 0), policies={address: policy})
        self.assertEqual(caught.exception.diagnostic.code, "AMBIGUOUS_QUANTIZATION_POLICY")

    def test_layer_and_master_policy_address_collision_is_ambiguous(self):
        units = Units("mm", 4)
        layer = "ETCH/TOP"
        artwork = Artwork(
            layer,
            units,
            (Entity(None, Kind.SHAPE, layer, Circle(Point(D(0), D(0)), D(2)), filled=True),),
            layer,
        )
        authored = replace(
            Sources.empty(EntityId("footprint:layer-master-policy"), "Layer and master", units),
            artworks=(artwork,),
            masters=(PadMaster("SHAPE_ONE", "SHAPE", replace(artwork)),),
        )
        policy = QuantizationPolicy("ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even")
        with self.assertRaises(PlainEDAError) as caught:
            convert_sources_units(
                authored,
                Units("mm", 0),
                policies={(f"artwork[{layer}]", "entities[id=entities[0]].width"): policy},
            )
        self.assertEqual(caught.exception.diagnostic.code, "AMBIGUOUS_QUANTIZATION_POLICY")
        self.assertEqual(artwork.entities[0].width, D(0))

    def test_legacy_id_cannot_alias_an_occurrence_policy_address(self):
        units = Units("mm", 4)
        layer = "ETCH/TOP"
        entity = Entity(None, Kind.CIRCLE, layer, Circle(Point(D(0), D(0)), D(2)))
        artwork = Artwork(
            layer, units, (entity, replace(entity, id=EntityId("entities[0]"))), layer
        )
        authored = replace(
            Sources.empty(EntityId("footprint:occurrence-alias"), "Occurrence alias", units),
            artworks=(artwork,),
        )
        policy = QuantizationPolicy("ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even")
        with self.assertRaises(PlainEDAError) as caught:
            convert_sources_units(
                authored,
                Units("mm", 0),
                policies={
                    (f"artwork[{layer}]", "entities[id=entities[0]].geometry.radius"): policy
                },
            )
        self.assertEqual(caught.exception.diagnostic.code, "AMBIGUOUS_QUANTIZATION_POLICY")
        with self.assertRaises(PlainEDAError) as direct_caught:
            convert_artwork_units(
                artwork,
                Units("mm", 0),
                policies={(layer, "entities[0]", "geometry.radius"): policy},
            )
        self.assertEqual(direct_caught.exception.diagnostic.code, "AMBIGUOUS_QUANTIZATION_POLICY")

    def test_nested_cubic_and_segment_width_policies_keep_field_scope(self):
        units = Units("mm", 4)
        layer = "PACKAGE GEOMETRY/ASSEMBLY_TOP"
        geometry = ArtworkPath(
            (
                Cubic(
                    Point(D(0), D(0)), Point(D("1.5"), D(1)), Point(D(2), D(1)), Point(D(3), D(0))
                ),
                Line(Point(D(3), D(0)), Point(D(4), D(0))),
            )
        )
        artwork = Artwork(
            layer,
            units,
            (
                Entity(
                    EntityId("curve]"),
                    Kind.LINE,
                    layer,
                    geometry,
                    D(1),
                    segment_widths=(D(1), D("2.5")),
                ),
            ),
            layer,
        )
        authored = replace(
            Sources.empty(EntityId("footprint:nested-fields"), "Nested fields", units),
            artworks=(artwork,),
        )
        policy = QuantizationPolicy("ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even")
        fields = ("geometry.segments[0].control1.x", "segment_widths[1]")
        policies = {
            (f"artwork[{layer}]", f"entities[id=curve]].{field}"): policy for field in fields
        }
        converted = convert_sources_units(authored, Units("mm", 0), policies=policies)
        result = converted.sources.artworks[0].entities[0]
        self.assertEqual(result.geometry.segments[0].control1.x, D(2))
        self.assertEqual(result.segment_widths, (D(1), D(2)))
        self.assertEqual(sum(item.quantized for item in converted.report), 2)
        wrong_split = {(f"artwork[{layer}].entities[id=curve]]", fields[0]): policy}
        with self.assertRaises(PlainEDAError) as caught:
            convert_sources_units(
                authored, Units("mm", 0), policies=wrong_split, default_quantization=policy
            )
        self.assertEqual(caught.exception.diagnostic.code, "UNUSED_QUANTIZATION_POLICY")

    def test_arc_conversion_preserves_exact_translated_cross_unit_geometry(self):
        units = Units("in", 4)
        layer = "PACKAGE GEOMETRY/ASSEMBLY_TOP"
        arc = Arc(Point(D(4), D(6)), Point(D(-2), D(6)), Point(D(1), D(2)), True)
        artwork = Artwork(
            layer, units, (Entity(None, Kind.ARC, layer, ArtworkPath((arc,))),), layer
        )
        authored = replace(
            Sources.empty(EntityId("footprint:cross-unit-arc"), "Cross unit arc", units),
            artworks=(artwork,),
        )
        converted = convert_sources_units(authored, Units("mm", 4))
        result = converted.sources.artworks[0].entities[0].geometry.segments[0]
        self.assertEqual(result.start, Point(D("101.6"), D("152.4")))
        self.assertEqual(result.end, Point(D("-50.8"), D("152.4")))
        self.assertEqual(result.center, Point(D("25.4"), D("50.8")))
        self.assertTrue(result.clockwise)
        back = convert_sources_units(converted.sources, units)
        self.assertEqual(
            back.sources.artworks[0].entities[0].geometry, artwork.entities[0].geometry
        )
        self.assertFalse(any(item.quantized for item in (*converted.report, *back.report)))

    def test_arc_radius_check_is_independent_of_decimal_context(self):
        units = Units("mm", 4)
        layer = "PACKAGE GEOMETRY/ASSEMBLY_TOP"
        origin = "1000000000000000000000000000000"
        arc = Arc(
            Point(D(origin + ".5"), D("2.5")),
            Point(D(origin + ".5"), D("-2.5")),
            Point(D(origin + ".5"), D(0)),
        )
        artwork = Artwork(
            layer, units, (Entity(None, Kind.ARC, layer, ArtworkPath((arc,))),), layer
        )
        authored = replace(
            Sources.empty(
                EntityId("footprint:exact-radius-context"), "Exact radius context", units
            ),
            artworks=(artwork,),
        )
        policy = QuantizationPolicy("ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even")
        with localcontext() as context:
            context.prec = 6
            converted = convert_sources_units(authored, Units("mm", 0), default_quantization=policy)
        result = converted.sources.artworks[0].entities[0].geometry.segments[0]
        self.assertEqual(result.start, Point(D(origin), D(2)))
        self.assertEqual(result.end, Point(D(origin), D(-2)))
        self.assertEqual(result.center, Point(D(origin), D(0)))

    def test_large_arc_unequal_radii_are_not_hidden_by_decimal_rounding(self):
        units = Units("mm", 4)
        layer = "PACKAGE GEOMETRY/ASSEMBLY_TOP"
        radius = D("1000000000000000000000000000000.5")
        arc = Arc(Point(radius, D(0)), Point(D(0), radius), Point(D(0), D(0)))
        artwork = Artwork(
            layer, units, (Entity(None, Kind.ARC, layer, ArtworkPath((arc,))),), layer
        )
        authored = replace(
            Sources.empty(EntityId("footprint:large-radius"), "Large radius", units),
            artworks=(artwork,),
        )
        policies = {
            (
                f"artwork[{layer}]",
                f"entities[id=entities[0]].geometry.segments[0].{field}",
            ): QuantizationPolicy(rounding, "test:explicit-arc-rounding")
            for field, rounding in (("start.x", "ROUND_DOWN"), ("end.y", "ROUND_UP"))
        }
        with localcontext() as context:
            context.prec = 6
            with self.assertRaises(PlainEDAError) as caught:
                convert_sources_units(authored, Units("mm", 0), policies=policies)
        self.assertEqual(caught.exception.diagnostic.code, "INVALID_ARC")

    def test_preexisting_unequal_radius_arc_remains_exactly_convertible(self):
        units = Units("mm", 4)
        layer = "PACKAGE GEOMETRY/ASSEMBLY_TOP"
        arc = Arc(Point(D(2), D(0)), Point(D(0), D(3)), Point(D(0), D(0)))
        artwork = Artwork(
            layer, units, (Entity(None, Kind.ARC, layer, ArtworkPath((arc,))),), layer
        )
        authored = replace(
            Sources.empty(EntityId("footprint:existing-arc"), "Existing arc", units),
            artworks=(artwork,),
        )
        converted = convert_sources_units(authored, Units("mm", 0))
        self.assertEqual(converted.sources.artworks[0].entities[0].geometry.segments[0], arc)

    def test_shared_master_artwork_id_converts_without_an_explicit_policy(self):
        units = Units("mm", 4)
        target = Units("mm", 0)
        artwork = Artwork(
            "shared-master-artwork",
            units,
            (
                Entity(
                    None,
                    Kind.SHAPE,
                    "ETCH/TOP",
                    Circle(Point(D(0), D(0)), D(2)),
                    filled=True,
                ),
            ),
        )
        authored = replace(
            Sources.empty(EntityId("footprint:shared-master-artwork"), "Shared artwork", units),
            masters=(
                PadMaster("SHAPE_ONE", "SHAPE", artwork),
                PadMaster("FLASH_ONE", "FLASH", replace(artwork)),
            ),
        )
        default_policy = QuantizationPolicy(
            "ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even"
        )

        exact = convert_sources_units(authored, target)
        with_default = convert_sources_units(authored, target, default_quantization=default_policy)

        for converted in (exact, with_default):
            self.assertEqual(
                tuple((master.name, master.kind) for master in converted.sources.masters),
                (("SHAPE_ONE", "SHAPE"), ("FLASH_ONE", "FLASH")),
            )
            self.assertEqual(
                tuple(master.artwork.entities[0].geometry for master in converted.sources.masters),
                (Circle(Point(D(0), D(0)), D(2)), Circle(Point(D(0), D(0)), D(2))),
            )
        with temporary_directory() as temporary:
            package = exact.sources.write(temporary / "shared-masters", temporary / "state")
            reopened = Sources.resolved(package)
        self.assertEqual(
            tuple((master.name, master.kind) for master in reopened.masters),
            (("SHAPE_ONE", "SHAPE"), ("FLASH_ONE", "FLASH")),
        )

    def test_shared_master_artwork_address_refuses_an_explicit_ambiguity(self):
        units = Units("mm", 4)
        artwork = Artwork(
            "shared-master-artwork",
            units,
            (
                Entity(
                    None,
                    Kind.SHAPE,
                    "ETCH/TOP",
                    Circle(Point(D(0), D(0)), D("2.05")),
                    filled=True,
                ),
            ),
        )
        authored = replace(
            Sources.empty(EntityId("footprint:ambiguous-shared-master"), "Ambiguous master", units),
            masters=(
                PadMaster("SHAPE_ONE", "SHAPE", artwork),
                PadMaster("FLASH_ONE", "FLASH", replace(artwork)),
            ),
        )
        policy = QuantizationPolicy("ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even")

        with self.assertRaises(PlainEDAError) as caught:
            convert_sources_units(
                authored,
                Units("mm", 0),
                policies={
                    (
                        "artwork[shared-master-artwork]",
                        "entities[id=entities[0]].geometry.radius",
                    ): policy
                },
            )

        self.assertEqual(caught.exception.diagnostic.code, "AMBIGUOUS_QUANTIZATION_POLICY")

    def test_shared_master_artwork_policy_routes_to_its_unique_field_owner(self):
        units = Units("mm", 4)
        layer = "ETCH/TOP"
        shape_artwork = Artwork(
            "shared-master-artwork",
            units,
            (
                Entity(
                    None,
                    Kind.SHAPE,
                    layer,
                    Circle(Point(D(0), D(0)), D("2.05")),
                    filled=True,
                ),
            ),
        )
        corners = (Point(D(0), D(0)), Point(D(1), D(0)), Point(D(1), D(1)), Point(D(0), D(1)))
        square = Artwork(
            "shared-master-artwork",
            units,
            (
                Entity(
                    None,
                    Kind.SHAPE,
                    layer,
                    ArtworkPath(
                        tuple(
                            Line(corners[index], corners[(index + 1) % len(corners)])
                            for index in range(len(corners))
                        ),
                        closed=True,
                    ),
                    filled=True,
                ),
            ),
        )
        authored = replace(
            Sources.empty(EntityId("footprint:unique-shared-field"), "Unique field", units),
            masters=(
                PadMaster("SHAPE_ONE", "SHAPE", shape_artwork),
                PadMaster("FLASH_ONE", "FLASH", square),
            ),
        )
        policy = QuantizationPolicy("ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even")

        converted = convert_sources_units(
            authored,
            Units("mm", 0),
            policies={
                (
                    "artwork[shared-master-artwork]",
                    "entities[id=entities[0]].geometry.radius",
                ): policy
            },
        )

        self.assertEqual(converted.sources.masters[0].artwork.entities[0].geometry.radius, D(2))
        self.assertEqual(
            converted.sources.masters[1].artwork.entities[0].geometry,
            square.entities[0].geometry,
        )

    def test_exact_and_authorized_arc_rounding_preserve_equal_radii(self):
        units = Units("mil", 3)
        layer = "PACKAGE GEOMETRY/ASSEMBLY_TOP"
        exact_arc = Arc(Point(D(1), D(0)), Point(D(0), D(1)), Point(D(0), D(0)))
        rounded_arc = Arc(Point(D("2.5"), D(0)), Point(D(0), D("2.5")), Point(D(0), D(0)))
        artwork = Artwork(
            layer,
            units,
            (
                Entity(EntityId("exact"), Kind.ARC, layer, ArtworkPath((exact_arc,))),
                Entity(EntityId("rounded"), Kind.ARC, layer, ArtworkPath((rounded_arc,))),
            ),
            layer,
        )
        authored = replace(
            Sources.empty(EntityId("footprint:arc-preserving-rounding"), "Arc rounding", units),
            artworks=(artwork,),
        )
        policy = QuantizationPolicy("ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even")
        owner = f"artwork[{layer}]"
        converted = convert_sources_units(
            authored,
            Units("mil", 0),
            policies={
                (owner, "entities[id=rounded].geometry.segments[0].start.x"): policy,
                (owner, "entities[id=rounded].geometry.segments[0].end.y"): policy,
            },
        )

        exact_result, rounded_result = (
            entity.geometry.segments[0] for entity in converted.sources.artworks[0].entities
        )
        self.assertEqual(exact_result.start, Point(D(1), D(0)))
        self.assertEqual(exact_result.end, Point(D(0), D(1)))
        self.assertEqual(rounded_result.start, Point(D(2), D(0)))
        self.assertEqual(rounded_result.end, Point(D(0), D(2)))
        for result in (exact_result, rounded_result):
            self.assertEqual(
                (result.start.x - result.center.x) ** 2 + (result.start.y - result.center.y) ** 2,
                (result.end.x - result.center.x) ** 2 + (result.end.y - result.center.y) ** 2,
            )
        with temporary_directory() as temporary:
            package = converted.sources.write(temporary / "arcs", temporary / "state")
            reopened = Sources.resolved(package)
        self.assertEqual(
            tuple(item.geometry for item in reopened.artworks[0].entities),
            tuple(item.geometry for item in converted.sources.artworks[0].entities),
        )

    def test_nested_policy_address_supports_valid_delimiter_rich_entity_id(self):
        units = Units("mil", 3)
        target = Units("mil", 0)
        layer = "PACKAGE GEOMETRY/ASSEMBLY_TOP"
        entity_id = "arc].geometry.segments[0"
        path = ArtworkPath((Line(Point(D("2.5"), D(0)), Point(D(3), D(0))),))
        artwork = Artwork(
            layer,
            units,
            (Entity(EntityId(entity_id), Kind.LINE, layer, path),),
            layer,
        )
        authored = replace(
            Sources.empty(EntityId("footprint:bracket-id-policy"), "Bracket policy", units),
            artworks=(artwork,),
        )
        policy = QuantizationPolicy("ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even")
        owner = f"artwork[{layer}]"
        field = f"entities[id={entity_id}].geometry.segments[0].start.x"

        converted = convert_sources_units(authored, target, policies={(owner, field): policy})

        self.assertEqual(
            converted.sources.artworks[0].entities[0].geometry.segments[0].start.x,
            D(2),
        )
        report = next(row for row in converted.report if row.quantized and row.owner == owner)
        self.assertEqual(report.field, f"entities[{entity_id}].geometry.segments[0].start.x")
        self.assertEqual(report.emitted, D(2))
        with temporary_directory() as temporary:
            package = converted.sources.write(temporary / "bracket-id", temporary / "state")
            reopened = Sources.resolved(package)
        self.assertEqual(
            reopened.artworks[0].entities[0].geometry.segments[0].start.x,
            D(2),
        )

    def test_artwork_policy_with_wrong_entity_scope_is_refused(self):
        units = Units("mil", 3)
        layer = "PACKAGE GEOMETRY/ASSEMBLY_TOP"
        entity = Entity(
            EntityId("real-arc"),
            Kind.LINE,
            layer,
            ArtworkPath((Line(Point(D("2.5"), D(0)), Point(D(3), D(0))),)),
        )
        authored = replace(
            Sources.empty(EntityId("footprint:wrong-artwork-policy"), "Wrong policy", units),
            artworks=(Artwork(layer, units, (entity,), layer),),
        )
        policy = QuantizationPolicy("ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even")

        with self.assertRaises(PlainEDAError) as caught:
            convert_sources_units(
                authored,
                Units("mil", 0),
                policies={
                    (
                        f"artwork[{layer}]",
                        "entities[id=other-arc].geometry.segments[0].start.x",
                    ): policy
                },
                default_quantization=policy,
            )

        self.assertEqual(caught.exception.diagnostic.code, "UNUSED_QUANTIZATION_POLICY")

    def test_idless_arc_failure_uses_occurrence_in_location(self):
        units = Units("mil", 3)
        layer = "PACKAGE GEOMETRY/ASSEMBLY_TOP"
        arc = Arc(Point(D("2.5"), D(0)), Point(D("1.5"), D(2)), Point(D(0), D(0)))
        artwork = Artwork(
            layer,
            units,
            (Entity(None, Kind.ARC, layer, ArtworkPath((arc,))),),
            layer,
        )
        authored = replace(
            Sources.empty(EntityId("footprint:idless-arc"), "Idless arc", units),
            artworks=(artwork,),
        )
        policy = QuantizationPolicy("ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even")

        with self.assertRaises(PlainEDAError) as caught:
            convert_sources_units(authored, Units("mil", 0), default_quantization=policy)

        self.assertEqual(caught.exception.diagnostic.code, "INVALID_ARC")
        self.assertEqual(
            caught.exception.diagnostic.location,
            f"artwork[{layer}].entities[0].geometry.segments[0]",
        )

    def test_authorized_arc_rounding_refuses_radius_change_at_the_segment_owner(self):
        source_units = Units("mil", 3)
        target_units = Units("mil", 0)
        layer = "PACKAGE GEOMETRY/ASSEMBLY_TOP"
        arc = Arc(Point(D("2.5"), D(0)), Point(D("1.5"), D(2)), Point(D(0), D(0)))
        artwork = Artwork(
            layer,
            source_units,
            (Entity(EntityId("arc"), Kind.ARC, layer, ArtworkPath((arc,))),),
            layer,
        )
        authored = replace(
            Sources.empty(EntityId("footprint:arc-rounding"), "Arc rounding", source_units),
            artworks=(artwork,),
        )
        policy = QuantizationPolicy("ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even")
        owner = f"artwork[{layer}]"
        policies = {
            (owner, f"entities[id=arc].geometry.segments[0].{point}.x"): policy
            for point in ("start", "end")
        }

        source_arc = authored.artworks[0].entities[0].geometry.segments[0]
        self.assertEqual(
            (source_arc.start.x - source_arc.center.x) ** 2
            + (source_arc.start.y - source_arc.center.y) ** 2,
            (source_arc.end.x - source_arc.center.x) ** 2
            + (source_arc.end.y - source_arc.center.y) ** 2,
        )
        with self.assertRaises(PlainEDAError) as caught:
            convert_sources_units(authored, target_units, policies=policies)

        self.assertEqual(caught.exception.diagnostic.code, "INVALID_ARC")
        self.assertEqual(
            caught.exception.diagnostic.location,
            f"artwork[{layer}].entities[arc].geometry.segments[0]",
        )
        self.assertEqual(authored.artworks[0].entities[0].geometry.segments[0], arc)

    def test_named_master_rounding_preserves_void_owner_and_canonical_fixed_point(self):
        source_units = Units("mil", 3)
        target_units = Units("mm", 4)
        boundary = Entity(
            EntityId("boundary"),
            Kind.SHAPE,
            "ETCH/TOP",
            Circle(Point(D("1.115"), D("-2")), D("0.5")),
            filled=True,
        )
        void = Entity(
            EntityId("hole"),
            Kind.VOID,
            "ETCH/TOP",
            Circle(Point(D("1.115"), D("-2")), D("0.1")),
            owner=boundary,
        )
        master = PadMaster(
            "ring",
            "FLASH",
            Artwork("master:flash:ring", source_units, (boundary, void)),
        )
        authored = replace(
            Sources.empty(EntityId("footprint:master-unit-test"), "Master unit test", source_units),
            masters=(master,),
            padstacks=(
                Padstack(
                    EntityId("padstack:ring-reference"),
                    "RING_PAD",
                    "SMD",
                    Drill("NONE", D(0), D(0), "", Point(D(0), D(0))),
                    (
                        Pad(
                            "TOP",
                            "REGULAR",
                            "FLASH",
                            D(1),
                            D(1),
                            Point(D("10"), D("-20")),
                            NamedFigure("ring"),
                        ),
                    ),
                ),
            ),
        )
        policy = QuantizationPolicy("ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even")
        owner = "artwork[master:flash:ring]"
        policies = {
            (owner, "entities[id=boundary].geometry.center.x"): policy,
            (owner, "entities[id=hole].geometry.center.x"): policy,
            (owner, "entities[id=hole].geometry.radius"): policy,
        }

        converted = convert_sources_units(authored, target_units, policies=policies)
        converted_master = converted.sources.masters[0]
        converted_artwork = converted_master.artwork
        converted_boundary, converted_void = converted_artwork.entities
        self.assertEqual(authored.masters[0], master)
        self.assertEqual(converted_master.name, "ring")
        self.assertEqual(converted_master.kind, "FLASH")
        self.assertEqual(converted_artwork.units, target_units)
        converted_pad = converted.sources.padstacks[0].pads[0]
        self.assertEqual(converted_pad.detail, NamedFigure("ring"))
        self.assertEqual(converted_pad.offset, Point(D("0.254"), D("-0.508")))
        self.assertEqual(converted_boundary.geometry.center.x, D("0.0283"))
        self.assertEqual(converted_void.geometry.center.x, D("0.0283"))
        self.assertEqual(converted_void.geometry.radius, D("0.0025"))
        self.assertIs(converted_void.owner, converted_boundary)
        self.assertEqual(
            {
                (row.owner, row.field, row.emitted, row.quantization_evidence)
                for row in converted.report
                if row.quantized
            },
            {
                (owner, "entities[boundary].geometry.center.x", D("0.0283"), policy.evidence),
                (owner, "entities[hole].geometry.center.x", D("0.0283"), policy.evidence),
                (owner, "entities[hole].geometry.radius", D("0.0025"), policy.evidence),
            },
        )

        with temporary_directory() as temporary:
            package = converted.sources.write(temporary / "converted", temporary / "state")
            reopened = Sources.resolved(package)
            rewritten = reopened.write(temporary / "rewritten", temporary / "state")
            self.assertEqual(package.semantic_digest, rewritten.semantic_digest)
            self.assertEqual(reopened.padstacks[0].pads[0].detail, NamedFigure("ring"))
        reopened_void = reopened.masters[0].artwork.entities[1]
        reopened_boundary = reopened.masters[0].artwork.entities[0]
        self.assertIs(reopened_void.owner, reopened_boundary)

    def test_text_owner_policy_rejects_duplicate_legacy_indices(self):
        source_units = Units("mil", 3)
        authored = replace(
            Sources.empty(
                EntityId("footprint:ambiguous-text-policy"),
                "Ambiguous text policy",
                source_units,
            ),
            text_blocks=(
                TextBlock(
                    EntityId("textblock:default"),
                    0,
                    D("1"),
                    D("1"),
                    D("0"),
                    D("0"),
                    D("0"),
                ),
            ),
            texts=(
                Text(
                    EntityId("text:first"),
                    9,
                    "FIRST",
                    Point(D("1.115"), D(0)),
                    D(0),
                    False,
                    "PACKAGE GEOMETRY/SILKSCREEN_TOP",
                    EntityId("textblock:default"),
                ),
                Text(
                    EntityId("text:second"),
                    9,
                    "SECOND",
                    Point(D("1.125"), D(0)),
                    D(0),
                    False,
                    "PACKAGE GEOMETRY/SILKSCREEN_TOP",
                    EntityId("textblock:default"),
                ),
            ),
        )

        with self.assertRaises(PlainEDAError) as caught:
            convert_sources_units(
                authored,
                Units("mil", 2),
                policies={
                    ("text[index=9]", "position.x"): QuantizationPolicy(
                        "ROUND_HALF_EVEN", "fixture:text-owner-rounding"
                    )
                },
            )

        self.assertEqual(caught.exception.diagnostic.code, "AMBIGUOUS_TEXT_QUANTIZATION_OWNER")
        self.assertEqual(caught.exception.diagnostic.location, "text[index=9].position.x")

    def test_artwork_conversion_is_exact_or_requires_owner_scoped_quantization(self):
        units = Units("mm", 4)
        layer = "PACKAGE GEOMETRY/ASSEMBLY_TOP"
        artwork = Artwork(
            layer,
            units,
            (
                Entity(
                    EntityId("circle:exact"),
                    Kind.CIRCLE,
                    layer,
                    Circle(Point(D("0.0254"), D("-0.0508")), D("0.0254")),
                    D("0.0254"),
                ),
            ),
            layer,
        )
        source = replace(
            Sources.empty(EntityId("footprint:artwork-unit-test"), "Artwork units", units),
            artworks=(artwork,),
            design=Sources.empty(
                EntityId("footprint:artwork-unit-test"), "Artwork units", units
            ).design.with_field(
                "extents",
                table(freeze({"min_x": D(0), "min_y": D(0), "max_x": D(0), "max_y": D(0)})),
            ),
        )

        converted = convert_sources_units(source, Units("mil", 4))

        self.assertEqual(source.artworks[0], artwork)
        self.assertEqual(converted.sources.artworks[0].units, Units("mil", 4))
        self.assertEqual(
            converted.sources.artworks[0].entities[0].geometry,
            Circle(Point(D("1"), D("-2")), D("1")),
        )
        self.assertEqual(converted.sources.artworks[0].entities[0].width, D("1"))
        self.assertTrue(converted.report)
        self.assertTrue(all(not item.quantized for item in converted.report))

        unrepresentable = replace(
            source,
            artworks=(
                replace(
                    artwork,
                    entities=(
                        replace(
                            artwork.entities[0],
                            geometry=Circle(Point(D("1"), D("0")), D("1")),
                        ),
                    ),
                ),
            ),
        )
        with self.assertRaises(PlainEDAError) as caught:
            convert_sources_units(unrepresentable, Units("mil", 4))
        self.assertEqual(caught.exception.diagnostic.code, "UNCHARACTERIZED_QUANTIZATION")
        self.assertEqual(unrepresentable.units, units)
        self.assertEqual(unrepresentable.artworks[0].units, units)

    def test_dimensional_artwork_properties_follow_their_dictionary_owner(self):
        units = Units("mil", 1)
        layer = "PACKAGE GEOMETRY/PLACE_BOUND_TOP"
        entity = Entity(
            EntityId("place-bound"),
            Kind.SHAPE,
            layer,
            Circle(Point(D(0), D(0)), D(10)),
            filled=True,
            properties=table(freeze({"PACKAGE_HEIGHT_MAX": D("1.1")})),
        )
        source = replace(
            Sources.empty(EntityId("height-property"), "Height property", units),
            artworks=(Artwork(layer, units, (entity,), layer),),
            definitions=(
                Definition(
                    "PACKAGE_HEIGHT_MAX", "DESIGN_UNITS", ("shapes",), False, "", None, None
                ),
                Definition("BOM_NOTE", "STRING", ("shapes",), False, "", None, None),
            ),
        )

        with self.assertRaises(PlainEDAError) as caught:
            convert_sources_units(source, Units("mm", 3))
        self.assertEqual(caught.exception.diagnostic.code, "UNCHARACTERIZED_QUANTIZATION")
        self.assertEqual(
            caught.exception.diagnostic.location,
            f"artwork[{layer}].entities[place-bound].properties[PACKAGE_HEIGHT_MAX]",
        )

        policy = QuantizationPolicy("ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even")
        converted = convert_sources_units(
            source,
            Units("mm", 3),
            policies={
                (
                    f"artwork[{layer}]",
                    "entities[id=place-bound].properties[PACKAGE_HEIGHT_MAX]",
                ): policy
            },
        )
        converted_entity = converted.sources.artworks[0].entities[0]
        self.assertEqual(converted_entity.properties.get("PACKAGE_HEIGHT_MAX"), D("0.028"))
        self.assertEqual(converted_entity.properties.get("BOM_NOTE"), None)
        row = next(
            item
            for item in converted.report
            if item.field.endswith("properties[PACKAGE_HEIGHT_MAX]")
        )
        self.assertEqual((row.observed, row.observed_units), (D("1.1"), units))
        self.assertEqual((row.emitted, row.emitted_units), (D("0.028"), Units("mm", 3)))
        self.assertTrue(row.quantized)
        self.assertEqual(row.quantization_rounding, "ROUND_HALF_EVEN")
        self.assertEqual(row.quantization_evidence, "footprint/units.adoc#policy-a-half-even")

    def test_source_set_converts_design_and_emits_a_separate_loss_report(self):
        sources = Sources.empty(EntityId("footprint:unit-test"), "Unit test", Units("mm", 4))
        sources = replace(
            sources,
            design=sources.design.with_field(
                "extents",
                table(
                    freeze(
                        {
                            "min_x": D("-25.4"),
                            "min_y": D("-50.8"),
                            "max_x": D("25.4"),
                            "max_y": D("50.8"),
                        }
                    )
                ),
            ),
        )

        converted = convert_sources_units(sources, Units("in", 4))

        self.assertEqual(converted.sources.units, Units("in", 4))
        self.assertEqual(
            tuple(
                converted.sources.design.require("extents").require(field)
                for field in ("min_x", "min_y", "max_x", "max_y")
            ),
            (D("-1.0000"), D("-2.0000"), D("1.0000"), D("2.0000")),
        )
        self.assertEqual(len(converted.report), 4)
        document = converted.report_document(sources.units, converted.sources.units)
        self.assertEqual(document.require("schema"), "plaineda/length-conversion-report/1")
        self.assertEqual(document.require("converted_fields"), 4)
        self.assertEqual(document.require("quantized_fields"), 0)
        self.assertNotIn("native_", str(document.entries))

    def test_owner_specific_design_policy_reports_loss_and_rejects_stale_keys(self):
        sources = Sources.empty(EntityId("footprint:unit-test"), "Unit test", Units("mm", 4))
        sources = replace(
            sources,
            design=sources.design.with_field("extents", blank("design").require("extents")),
        )
        policy = QuantizationPolicy("ROUND_HALF_EVEN", "native-evidence:fixture")
        converted = convert_sources_units(
            sources,
            Units("in", 2),
            policies={
                ("design", "extents." + field): policy
                for field in ("min_x", "min_y", "max_x", "max_y")
            },
        )
        report = converted.report_document(sources.units, Units("in", 2))
        self.assertEqual(report.require("quantized_fields"), 4)
        self.assertEqual(report.require("converted_fields"), 4)
        rows = tuple(table(item) for item in sequence(report.require("conversions")))
        self.assertEqual(len(rows), len(converted.report))
        for conversion, serialized in zip(converted.report, rows, strict=True):
            self.assertEqual(serialized.require("owner"), conversion.owner)
            self.assertEqual(serialized.require("field"), conversion.field)
            self.assertEqual(serialized.require("observed"), conversion.observed)
            self.assertEqual(serialized.require("observed_unit"), conversion.observed_units.name)
            self.assertEqual(serialized.require("emitted"), conversion.emitted)
            self.assertEqual(serialized.require("emitted_unit"), conversion.emitted_units.name)
            self.assertEqual(serialized.require("difference_mm"), conversion.difference_mm)
            self.assertEqual(serialized.require("count"), conversion.count)
        with self.assertRaises(PlainEDAError) as caught:
            convert_sources_units(
                sources,
                Units("mm", 4),
                policies={("design", "extents.min_x"): policy},
            )
        self.assertEqual(caught.exception.diagnostic.code, "UNUSED_QUANTIZATION_POLICY")

    def test_persisted_quantization_keeps_original_only_in_separate_report(self):
        authored = Sources.empty(
            EntityId("footprint:source-report"), "Source/report separation", Units("mil", 3)
        )
        authored = replace(
            authored,
            design=authored.design.with_field(
                "extents",
                table(
                    freeze(
                        {
                            "min_x": D("1.115"),
                            "min_y": D("0"),
                            "max_x": D("3"),
                            "max_y": D("1"),
                        }
                    )
                ),
            ),
        )
        converted = convert_sources_units(
            authored,
            Units("mm", 4),
            policies={
                ("design", "extents.min_x"): QuantizationPolicy(
                    "ROUND_HALF_EVEN", "test-fixture:explicit-request"
                )
            },
        )

        with temporary_directory() as temporary:
            original = authored.write(temporary / "original", temporary / "original-state")
            emitted = converted.sources.write(
                temporary / "converted", temporary / "converted-state"
            )
            original_design_path = original.root / "footprint.sources" / "design.toml"
            emitted_design_path = emitted.root / "footprint.sources" / "design.toml"
            original_design = load(original_design_path)
            emitted_design = load(emitted_design_path)
            original_extents = table(original_design.get("extents"))
            emitted_extents = table(emitted_design.get("extents"))
            original_text = original_design_path.read_text(encoding="utf-8")
            emitted_source_text = "\n".join(
                path.read_text(encoding="utf-8")
                for path in (emitted.root / "footprint.sources").rglob("*.toml")
            )

        self.assertEqual(original_extents.get("min_x"), D("1.115"))
        self.assertEqual(emitted_design.require("units"), "mm")
        self.assertEqual(emitted_design.require("accuracy"), 4)
        self.assertEqual(emitted_extents.get("min_x"), D("0.0283"))
        self.assertIn("1.115", original_text)
        self.assertNotIn("1.115", emitted_source_text)
        self.assertNotIn("observed", emitted_source_text)

        report = converted.report_document(authored.units, converted.sources.units)
        report_rows = tuple(table(item) for item in sequence(report.require("conversions")))
        quantized_row = next(row for row in report_rows if row.get("field") == "extents.min_x")
        self.assertEqual(quantized_row.get("owner"), "design")
        self.assertEqual(quantized_row.get("observed"), D("1.115"))
        self.assertEqual(quantized_row.get("observed_unit"), "mil")
        self.assertEqual(quantized_row.get("emitted"), D("0.0283"))
        self.assertEqual(quantized_row.get("emitted_unit"), "mm")
        self.assertEqual(quantized_row.get("difference_mm"), D("0.000021"))

    def test_cset_and_dimension_property_values_follow_the_design_unit_change(self):
        sources = Sources.empty(EntityId("footprint:unit-test"), "Unit test", Units("mm", 4))
        cset = CSet(
            "POWER",
            "physical",
            layers=(CSetLayerGroup(("TOP",), (ConstraintRule("width_min", D("0.254")),)),),
        )
        sources = replace(
            sources,
            design=sources.design.with_field(
                "extents",
                table(
                    freeze(
                        {
                            "min_x": D("-25.4"),
                            "min_y": D("-25.4"),
                            "max_x": D("25.4"),
                            "max_y": D("25.4"),
                        }
                    )
                ),
            ),
            constraints=Constraints(csets=(cset,), source_schema=CONSTRAINTS_SCHEMA),
            definitions=(
                Definition(
                    "BoardClearance",
                    "DESIGN_UNITS",
                    ("designs",),
                    False,
                    "",
                    D("2.54"),
                    D("5.08"),
                ),
            ),
            assignments=(Assignment("design", "BoardClearance", D("1.27")),),
        )

        converted = convert_sources_units(sources, Units("in", 4))

        self.assertEqual(
            converted.sources.constraints.csets[0].layers[0].rules[0].value,
            D("0.0100"),
        )
        definition = converted.sources.definitions[0]
        self.assertEqual((definition.minimum, definition.maximum), (D("0.1000"), D("0.2000")))
        self.assertEqual(converted.sources.assignments[0].value, D("0.0500"))
        self.assertEqual(len(converted.report), 8)

    def test_cset_family_lengths_quantize_only_with_owner_scoped_policy(self):
        source_units = Units("mil", 3)
        target_units = Units("mil", 2)
        csets = cset_conversion_loss_fixture()
        authored = replace(
            Sources.empty(EntityId("footprint:cset-unit-loss"), "CSet unit loss", source_units),
            constraints=Constraints(csets=csets, source_schema=CONSTRAINTS_SCHEMA),
        )
        policy = QuantizationPolicy("ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even")
        policies = {
            ("cset[physical:PHYSICAL_UNIT]", "rules.width_min"): policy,
            ("cset[spacing:SPACING_UNIT]", "rules.line_line"): policy,
            ("cset[same_net:SAMENET_UNIT]", "rules.shape_shape"): policy,
        }

        converted = convert_sources_units(authored, target_units, policies=policies)

        authored_values = {
            (item.family, item.name): item.rules[0].value for item in authored.constraints.csets
        }
        self.assertEqual(
            authored_values,
            {
                ("physical", "PHYSICAL_UNIT"): D("0.205"),
                ("spacing", "SPACING_UNIT"): D("0.205"),
                ("same_net", "SAMENET_UNIT"): D("0.205"),
            },
        )
        converted_values = {
            (item.family, item.name): item.rules[0].value
            for item in converted.sources.constraints.csets
        }
        self.assertEqual(
            converted_values,
            {
                ("physical", "PHYSICAL_UNIT"): D("0.20"),
                ("spacing", "SPACING_UNIT"): D("0.20"),
                ("same_net", "SAMENET_UNIT"): D("0.20"),
            },
        )
        cset_rows = tuple(item for item in converted.report if item.owner.startswith("cset["))
        self.assertEqual(len(cset_rows), 3)
        for row in cset_rows:
            with self.subTest(owner=row.owner):
                expected_field = {
                    "cset[physical:PHYSICAL_UNIT]": "rules.width_min",
                    "cset[spacing:SPACING_UNIT]": "rules.line_line",
                    "cset[same_net:SAMENET_UNIT]": "rules.shape_shape",
                }[row.owner]
                self.assertEqual(row.field, expected_field)
                self.assertEqual((row.observed, row.observed_units), (D("0.205"), source_units))
                self.assertEqual((row.emitted, row.emitted_units), (D("0.20"), target_units))
                self.assertEqual(row.difference_mm, D("0.000127"))
                self.assertEqual(row.count, 1)
                self.assertTrue(row.quantized)
                self.assertEqual(row.quantization_rounding, "ROUND_HALF_EVEN")
                self.assertEqual(
                    row.quantization_evidence, "footprint/units.adoc#policy-a-half-even"
                )

        report = converted.report_document(source_units, target_units)
        serialized = tuple(table(item) for item in sequence(report.require("conversions")))
        serialized_csets = tuple(
            row for row in serialized if str(row.require("owner")).startswith("cset[")
        )
        self.assertEqual(len(serialized_csets), 3)
        self.assertTrue(all(row.require("count") == 1 for row in serialized_csets))
        with temporary_directory() as temporary:
            converted_package = converted.sources.write(
                temporary / "converted-sources", temporary / "state"
            )
            canonical = load(converted_package.root / "footprint.sources" / "constraints.toml")
            design = load(converted_package.root / "footprint.sources" / "design.toml")
        self.assertEqual(canonical.require("schema"), CONSTRAINTS_SCHEMA)
        self.assertEqual(
            {
                (table(row).require("family"), table(row).require("name")): table(
                    table(row).require("rules")
                ).entries[0][1]
                for row in sequence(canonical.require("csets"))
            },
            converted_values,
        )
        self.assertEqual(design.require("units"), "mil")
        self.assertEqual(design.require("accuracy"), 2)

    def test_physical_cset_layer_length_quantizes_and_reports_owner_loss(self):
        source_units = Units("mil", 3)
        target_units = Units("mil", 2)
        cset = CSet(
            "PHYSICAL_LAYER",
            "physical",
            layers=(CSetLayerGroup(("TOP",), (ConstraintRule("width_min", D("0.205")),)),),
        )
        authored = replace(
            Sources.empty(
                EntityId("footprint:cset-layer-unit-loss"), "CSet layer unit loss", source_units
            ),
            constraints=Constraints(csets=(cset,), source_schema=CONSTRAINTS_SCHEMA),
        )
        policy = QuantizationPolicy("ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even")
        owner = "cset[physical:PHYSICAL_LAYER]"
        field = "layers[0].width_min"

        with temporary_directory() as temporary:
            authored_package = authored.write(temporary / "authored", temporary / "authored-state")
            authored_digest = content_digest(authored_package.root)
            converted = convert_sources_units(
                authored,
                target_units,
                policies={(owner, field): policy},
            )

            self.assertEqual(authored.units, source_units)
            self.assertEqual(authored.constraints.csets[0].layers[0].rules[0].value, D("0.205"))
            self.assertEqual(converted.sources.units, target_units)
            self.assertEqual(
                converted.sources.constraints.csets[0].layers[0].rules[0].value,
                D("0.20"),
            )
            rows = [row for row in converted.report if row.owner == owner]
            self.assertEqual(len(rows), 1)
            row = rows[0]
            self.assertEqual(row.field, field)
            self.assertEqual((row.observed, row.observed_units), (D("0.205"), source_units))
            self.assertEqual((row.emitted, row.emitted_units), (D("0.20"), target_units))
            self.assertEqual(row.difference_mm, D("0.000127"))
            self.assertEqual(row.count, 1)
            self.assertTrue(row.quantized)
            self.assertEqual(row.quantization_rounding, "ROUND_HALF_EVEN")
            self.assertEqual(
                row.quantization_evidence,
                "footprint/units.adoc#policy-a-half-even",
            )

            converted_package = converted.sources.write(
                temporary / "converted", temporary / "converted-state"
            )
            canonical_path = converted_package.root / "footprint.sources" / "constraints.toml"
            canonical = load(canonical_path)
            canonical_cset = table(sequence(canonical.require("csets"))[0])
            canonical_layer = table(sequence(canonical_cset.require("layers"))[0])
            self.assertEqual(canonical_cset.require("name"), "PHYSICAL_LAYER")
            self.assertEqual(canonical_cset.require("family"), "physical")
            self.assertEqual(canonical_layer.require("names"), ("TOP",))
            self.assertEqual(canonical_layer.require("width_min"), D("0.20"))
            design = load(converted_package.root / "footprint.sources" / "design.toml")
            self.assertEqual((design.require("units"), design.require("accuracy")), ("mil", 2))
            report_path = temporary / "conversion-report.toml"
            report_path.write_text(
                dumps(converted.report_document(source_units, target_units)),
                encoding="utf-8",
                newline="\n",
            )
            self.assertTrue(converted_package.root.is_dir())
            self.assertTrue(report_path.is_file())
            self.assertEqual(content_digest(authored_package.root), authored_digest)

    def test_spacing_and_samenet_layer_lengths_quantize_and_report_separately(self):
        source_units = Units("mil", 3)
        target_units = Units("mil", 2)
        csets = (
            CSet(
                "SPACING_LAYER",
                "spacing",
                layers=(CSetLayerGroup(("TOP",), (ConstraintRule("line_line", D("0.205")),)),),
            ),
            CSet(
                "SAMENET_LAYER",
                "same_net",
                layers=(CSetLayerGroup(("TOP",), (ConstraintRule("shape_shape", D("0.205")),)),),
            ),
        )
        authored = replace(
            Sources.empty(
                EntityId("footprint:spacing-samenet-cset-layer-unit-loss"),
                "Spacing and SameNet layer CSet unit loss",
                source_units,
            ),
            constraints=Constraints(csets=csets, source_schema=CONSTRAINTS_SCHEMA),
        )
        policy = QuantizationPolicy("ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even")
        expected = {
            "cset[spacing:SPACING_LAYER]": ("layers[0].line_line", "line_line"),
            "cset[same_net:SAMENET_LAYER]": (
                "layers[0].shape_shape",
                "shape_shape",
            ),
        }

        with temporary_directory() as temporary:
            authored_package = authored.write(temporary / "authored", temporary / "authored-state")
            authored_digest = content_digest(authored_package.root)
            converted = convert_sources_units(
                authored,
                target_units,
                policies={(owner, field): policy for owner, (field, _) in expected.items()},
            )
            cset_rows = [row for row in converted.report if row.owner.startswith("cset[")]
            self.assertEqual(len(cset_rows), 2)
            self.assertEqual({row.owner for row in cset_rows}, set(expected))

            self.assertEqual(content_digest(authored_package.root), authored_digest)
            self.assertEqual(converted.sources.units, target_units)
            converted_values = {
                (cset.family, cset.name): {
                    (rule.name, layer): rule.value
                    for group in cset.layers
                    for layer in group.names
                    for rule in group.rules
                }
                for cset in converted.sources.constraints.csets
            }
            self.assertEqual(
                converted_values,
                {
                    ("spacing", "SPACING_LAYER"): {("line_line", "TOP"): D("0.20")},
                    ("same_net", "SAMENET_LAYER"): {("shape_shape", "TOP"): D("0.20")},
                },
            )

            for owner, (field, rule_name) in expected.items():
                with self.subTest(owner=owner):
                    rows = [row for row in converted.report if row.owner == owner]
                    self.assertEqual(len(rows), 1)
                    row = rows[0]
                    self.assertEqual(row.field, field)
                    self.assertEqual((row.observed, row.observed_units), (D("0.205"), source_units))
                    self.assertEqual((row.emitted, row.emitted_units), (D("0.20"), target_units))
                    self.assertEqual(row.difference_mm, D("0.000127"))
                    self.assertEqual(row.count, 1)
                    self.assertTrue(row.quantized)
                    self.assertEqual(row.quantization_rounding, "ROUND_HALF_EVEN")
                    self.assertEqual(
                        row.quantization_evidence,
                        "footprint/units.adoc#policy-a-half-even",
                    )
                    self.assertIn(rule_name, field)

            converted_package = converted.sources.write(
                temporary / "converted", temporary / "converted-state"
            )
            canonical = load(converted_package.root / "footprint.sources" / "constraints.toml")
            canonical_values = {}
            for source_cset in sequence(canonical.require("csets")):
                cset = table(source_cset)
                layer = table(sequence(cset.require("layers"))[0])
                rule_name = expected[f"cset[{cset.require('family')}:{cset.require('name')}]"][1]
                self.assertEqual(layer.require("names"), ("TOP",))
                canonical_values[(cset.require("family"), cset.require("name"), rule_name)] = (
                    layer.require(rule_name)
                )
            self.assertEqual(
                canonical_values,
                {
                    ("spacing", "SPACING_LAYER", "line_line"): D("0.20"),
                    ("same_net", "SAMENET_LAYER", "shape_shape"): D("0.20"),
                },
            )
            design = load(converted_package.root / "footprint.sources" / "design.toml")
            self.assertEqual((design.require("units"), design.require("accuracy")), ("mil", 2))
            self.assertEqual(content_digest(authored_package.root), authored_digest)

    def test_remaining_physical_and_spacing_layer_lengths_report_each_field(self):
        source_units = Units("mil", 3)
        target_units = Units("mil", 2)
        physical_rules = (
            "width_max",
            "dp_neck_gap",
            "dp_primary_gap",
            "neckwidth_min",
            "necklength_max",
        )
        physical_owner = "cset[physical:PHYSICAL_LAYER_REMAINING]"
        spacing_owner = "cset[spacing:SPACING_LAYER_REMAINING]"
        expected_fields = {(physical_owner, f"layers[0].{name}"): name for name in physical_rules}
        expected_fields[(spacing_owner, "layers[0].shape_shape")] = "shape_shape"
        csets = (
            CSet(
                "PHYSICAL_LAYER_REMAINING",
                "physical",
                layers=(
                    CSetLayerGroup(
                        ("TOP",),
                        tuple(ConstraintRule(name, D("0.205")) for name in physical_rules),
                    ),
                ),
            ),
            CSet(
                "SPACING_LAYER_REMAINING",
                "spacing",
                layers=(CSetLayerGroup(("TOP",), (ConstraintRule("shape_shape", D("0.205")),)),),
            ),
        )
        authored = replace(
            Sources.empty(
                EntityId("footprint:remaining-layer-cset-unit-loss"),
                "Remaining layer CSet unit loss",
                source_units,
            ),
            constraints=Constraints(csets=csets, source_schema=CONSTRAINTS_SCHEMA),
        )
        policy = QuantizationPolicy("ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even")

        with temporary_directory() as temporary:
            authored_package = authored.write(temporary / "authored", temporary / "authored-state")
            authored_digest = content_digest(authored_package.root)
            converted = convert_sources_units(
                authored,
                target_units,
                policies={key: policy for key in expected_fields},
            )
            cset_rows = [row for row in converted.report if row.owner.startswith("cset[")]
            self.assertEqual(len(cset_rows), 6)
            self.assertEqual({(row.owner, row.field) for row in cset_rows}, set(expected_fields))
            self.assertEqual(content_digest(authored_package.root), authored_digest)

            for row in cset_rows:
                with self.subTest(owner=row.owner, field=row.field):
                    self.assertEqual((row.observed, row.observed_units), (D("0.205"), source_units))
                    self.assertEqual((row.emitted, row.emitted_units), (D("0.20"), target_units))
                    self.assertEqual(row.difference_mm, D("0.000127"))
                    self.assertEqual(row.count, 1)
                    self.assertTrue(row.quantized)
                    self.assertEqual(row.quantization_rounding, "ROUND_HALF_EVEN")
                    self.assertEqual(
                        row.quantization_evidence,
                        "footprint/units.adoc#policy-a-half-even",
                    )

            converted_package = converted.sources.write(
                temporary / "converted", temporary / "converted-state"
            )
            canonical = load(converted_package.root / "footprint.sources" / "constraints.toml")
            canonical_csets = {
                (table(item).require("family"), table(item).require("name")): table(item)
                for item in sequence(canonical.require("csets"))
            }
            self.assertEqual(
                set(canonical_csets),
                {
                    ("physical", "PHYSICAL_LAYER_REMAINING"),
                    ("spacing", "SPACING_LAYER_REMAINING"),
                },
            )
            canonical_rules = {
                ("physical", "PHYSICAL_LAYER_REMAINING"): physical_rules,
                ("spacing", "SPACING_LAYER_REMAINING"): ("shape_shape",),
            }
            for key, cset in canonical_csets.items():
                with self.subTest(cset=cset.require("name")):
                    layer = table(sequence(cset.require("layers"))[0])
                    self.assertEqual(layer.require("names"), ("TOP",))
                    self.assertEqual(
                        {name for name, _ in layer.entries} - {"names"},
                        set(canonical_rules[key]),
                    )
                    for rule in canonical_rules[key]:
                        self.assertEqual(layer.require(rule), D("0.20"))
            design = load(converted_package.root / "footprint.sources" / "design.toml")
            self.assertEqual((design.require("units"), design.require("accuracy")), ("mil", 2))
            self.assertEqual(content_digest(authored_package.root), authored_digest)


if __name__ == "__main__":
    unittest.main()
