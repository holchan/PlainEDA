"""Protect authored geometry, metadata integrity, and explicit import decisions."""

import sys
import unittest
from dataclasses import replace
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, ROUND_UP, Decimal, localcontext
from pathlib import Path as FilePath

ROOT = FilePath(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import freeze, loads, table
from plaineda.core.values import EntityId, QuantizationPolicy, Units
from plaineda.footprint import artwork_io
from plaineda.footprint.artwork import (
    Arc,
    Artwork,
    Circle,
    Cubic,
    Entity,
    Kind,
    Line,
    Path,
    Point,
    artwork_data,
    artwork_from_data,
    compile_curve,
    convert_artwork_units,
    entity_data,
)
from tests.support import temporary_directory


def point(x, y):
    return Point(Decimal(str(x)), Decimal(str(y)))


class ArtworkTests(unittest.TestCase):
    def setUp(self):
        temporary = temporary_directory()
        self.root = temporary.__enter__()
        self.addCleanup(temporary.__exit__, None, None, None)
        self.path = self.root / "drawing.toml"
        self.line = Entity(
            EntityId("geometry:line"),
            Kind.LINE,
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            Path((Line(point(0, 0), point("1.123456789123456789", 2)),)),
            Decimal("0.2"),
            properties=table(freeze({"name": 'quote " æ—¥æœ¬èªž'})),
        )

    def test_text_roundtrip_preserves_exact_source_and_entity_semantics(self):
        arc = Entity(
            EntityId("geometry:arc"),
            Kind.ARC,
            "PACKAGE GEOMETRY/ASSEMBLY_TOP",
            Path((Arc(point(2, 0), point(0, 2), point(0, 0), True),)),
        )
        cubic = Entity(
            EntityId("geometry:curve"),
            Kind.LINE,
            self.line.layer,
            Path((Cubic(point(0, 0), point(1, 2), point(2, 2), point(3, 0)),)),
        )
        circle = Entity(
            EntityId("geometry:circle"),
            Kind.CIRCLE,
            self.line.layer,
            Circle(point(5, 5), Decimal("0.1234567890123456789")),
        )
        artwork = Artwork("artwork:test", Units("mm", 4), (self.line, arc, cubic, circle))
        artwork_io.write(self.path, artwork)
        decoded = artwork_io.read(self.path)
        self.assertEqual(artwork_io.source_data(decoded), artwork_io.source_data(artwork))
        self.assertNotIn('id = "geometry:', self.path.read_text(encoding="utf-8"))
        self.assertIn('kind = "cubic"', self.path.read_text(encoding="utf-8"))

    def test_units_key_migrates_legacy_spelling_and_layer_is_the_document_key(self):
        layer = "PACKAGE GEOMETRY/SILKSCREEN_TOP"
        scoped = Artwork(layer, Units("mm", 4), (replace(self.line, layer=layer),), layer)
        artwork_io.write(self.path, scoped)
        written = self.path.read_text(encoding="utf-8")
        self.assertIn('units = "mm"', written)
        self.assertIn("accuracy = 4", written)
        self.assertNotIn('unit = "mm"', written)
        self.assertIn(f'layer = "{layer}"', written)
        self.assertNotIn('id = "artwork:', written)

        legacy = written.replace('units = "mm"', 'unit = "mm"')
        self.path.write_text(legacy, encoding="utf-8")
        self.assertEqual(
            artwork_io.source_data(artwork_io.read(self.path)), artwork_io.source_data(scoped)
        )
        artwork_io.write(self.path, artwork_io.read(self.path))
        migrated = self.path.read_text(encoding="utf-8")
        self.assertIn('units = "mm"', migrated)
        self.assertNotIn('unit = "mm"', migrated)

        with self.assertRaises(PlainEDAError):
            artwork_from_data(loads(legacy.replace('unit = "mm"', 'unit = "mm"\nunits = "mil"')))

    def test_artwork_unit_conversion_covers_geometry_and_reports_grid_loss(self):
        scoped = Artwork(
            self.line.layer,
            Units("mil", 3),
            (
                replace(
                    self.line,
                    geometry=Path((Line(point("1.115", 0), point(2, 0)),)),
                    width=Decimal(0),
                ),
            ),
            self.line.layer,
        )
        converted, report = convert_artwork_units(
            scoped,
            Units("mm", 4),
            policies={
                (
                    scoped.id,
                    "geometry:line",
                    "geometry.segments[0].start.x",
                ): QuantizationPolicy("ROUND_HALF_UP", "native-reopen:artwork.coordinate.mm4")
            },
        )
        self.assertEqual(converted.units, Units("mm", 4))
        self.assertEqual(converted.entities[0].geometry.segments[0].start.x, Decimal("0.0283"))
        self.assertEqual(converted.entities[0].geometry.segments[0].end.x, Decimal("0.0508"))
        self.assertEqual(len(report), 5)
        changed = next(item for item in report if item.quantized)
        self.assertEqual(changed.difference_mm, Decimal("0.000021"))
        self.assertEqual(changed.owner, f"artwork[{scoped.id}]")

    def test_artwork_unit_conversion_refuses_uncharacterized_grid_loss(self):
        scoped = Artwork(
            self.line.layer,
            Units("mil", 3),
            (replace(self.line, geometry=Path((Line(point("1.115", 0), point(2, 0)),))),),
            self.line.layer,
        )
        with self.assertRaises(PlainEDAError) as caught:
            convert_artwork_units(scoped, Units("mm", 4))
        self.assertEqual(caught.exception.diagnostic.code, "UNCHARACTERIZED_QUANTIZATION")
        self.assertIn("geometry.segments[0].start.x", caught.exception.diagnostic.location)

    def test_artwork_unit_conversion_covers_circle_arc_cubic_and_variable_widths(self):
        layer = "ETCH/TOP"
        entities = (
            Entity(
                EntityId("geometry:circle"),
                Kind.CIRCLE,
                layer,
                Circle(point(1, 2), Decimal(3)),
            ),
            Entity(
                EntityId("geometry:arc"),
                Kind.ARC,
                layer,
                Path((Arc(point(1, 0), point(0, 1), point(0, 0)),)),
            ),
            Entity(
                EntityId("geometry:cubic"),
                Kind.LINE,
                layer,
                Path((Cubic(point(0, 0), point(1, 2), point(2, 2), point(3, 0)),)),
            ),
            Entity(
                EntityId("geometry:variable"),
                Kind.LINE,
                layer,
                Path((Line(point(0, 0), point(1, 0)), Line(point(1, 0), point(1, 1)))),
                Decimal(1),
                segment_widths=(Decimal(1), Decimal(2)),
            ),
        )
        scoped = Artwork(layer, Units("mil", 3), entities, layer)
        converted, report = convert_artwork_units(scoped, Units("mm", 4))
        self.assertEqual(converted.entities[0].geometry.radius, Decimal("0.0762"))
        self.assertEqual(converted.entities[1].geometry.segments[0].center, point(0, 0))
        self.assertEqual(
            converted.entities[2].geometry.segments[0].control1, point("0.0254", "0.0508")
        )
        self.assertEqual(converted.entities[3].width, Decimal("0.0254"))
        self.assertEqual(
            converted.entities[3].segment_widths, (Decimal("0.0254"), Decimal("0.0508"))
        )
        self.assertTrue(all(item.difference_mm == 0 for item in report))
        self.assertEqual(len(report), 31)

    def test_artwork_unit_conversion_rejects_conflicting_path_width_quantization(self):
        layer = "ETCH/TOP"
        scoped = Artwork(
            layer,
            Units("mil", 4),
            (
                Entity(
                    EntityId("geometry:variable"),
                    Kind.LINE,
                    layer,
                    Path(
                        (
                            Line(point(0, 0), point(1, 0)),
                            Line(point(1, 0), point(2, 0)),
                        )
                    ),
                    Decimal("1.1165"),
                    segment_widths=(Decimal("1.1165"), Decimal(2)),
                ),
            ),
            layer,
        )

        with self.assertRaises(PlainEDAError) as caught:
            convert_artwork_units(
                scoped,
                Units("mm", 4),
                policies={
                    (
                        layer,
                        "geometry:variable",
                        "width",
                    ): QuantizationPolicy("ROUND_HALF_UP", "fixture:width-half-up"),
                    (
                        layer,
                        "geometry:variable",
                        "segment_widths[0]",
                    ): QuantizationPolicy("ROUND_FLOOR", "fixture:first-segment-floor"),
                },
            )

        self.assertEqual(caught.exception.diagnostic.code, "CONFLICTING_WIDTH_QUANTIZATION")
        self.assertIn("width / segment_widths[0]", caught.exception.diagnostic.location)

    def test_artwork_unit_conversion_rejects_a_stale_owner_field_policy(self):
        scoped = Artwork(
            self.line.layer,
            Units("mil", 3),
            (
                replace(
                    self.line,
                    geometry=Path((Line(point(0, 0), point(2, 0)),)),
                    width=Decimal(0),
                ),
            ),
            self.line.layer,
        )
        with self.assertRaises(PlainEDAError) as caught:
            convert_artwork_units(
                scoped,
                Units("mm", 4),
                policies={
                    (
                        scoped.id,
                        "geometry:line",
                        "geometry.segments[0].missing.x",
                    ): QuantizationPolicy("ROUND_HALF_UP", "fixture:stale-policy")
                },
            )
        self.assertEqual(caught.exception.diagnostic.code, "UNUSED_QUANTIZATION_POLICY")

    def test_text_edit_changes_geometry_and_preserves_unrelated_authored_fields(self):
        artwork = Artwork("artwork:test", Units("mm", 4), (self.line,))
        artwork_io.write(self.path, artwork)
        data = self.path.read_text(encoding="utf-8").replace("1.123456789123456789", "4.0")
        self.path.write_text(data, encoding="utf-8")
        edited = artwork_io.read(self.path)
        self.assertEqual(edited.entities[0].geometry, Path((Line(point(0, 0), point(4, 2)),)))
        self.assertEqual(edited.entities[0].properties, self.line.properties)

    def test_unknown_schema_and_duplicate_identity_fail_closed(self):
        artwork_io.write(self.path, Artwork("artwork:test", Units("mm", 4), (self.line,)))
        value = self.path.read_text(encoding="utf-8")
        self.path.write_text(
            value.replace("plaineda/artwork/1", "plaineda/artwork/99"), encoding="utf-8"
        )
        with self.assertRaises(PlainEDAError):
            artwork_io.read(self.path)
        with self.assertRaises(PlainEDAError):
            Artwork("artwork:test", Units("mm", 4), (self.line, self.line))

    def test_closed_path_and_void_parent_invariants_are_enforced(self):
        with self.assertRaises(PlainEDAError):
            Path((Line(point(0, 0), point(1, 1)),), closed=True)
        with self.assertRaises(PlainEDAError):
            replace(self.line, kind=Kind.SHAPE)
        with self.assertRaises(PlainEDAError) as ownerless:
            Entity(
                EntityId("geometry:ownerless-void"),
                Kind.VOID,
                self.line.layer,
                Circle(point(0, 0), Decimal(1)),
            )
        self.assertEqual(ownerless.exception.diagnostic.code, "INVALID_VOID_PARENT")
        void = Entity(
            EntityId("geometry:void"),
            Kind.VOID,
            self.line.layer,
            Circle(point(0, 0), Decimal(1)),
            parent="geometry:missing",
        )
        with self.assertRaises(PlainEDAError):
            Artwork("artwork:test", Units("mm", 4), (void,))

    def test_void_parent_is_not_inferred_from_equal_shape_geometry(self):
        layer = "ETCH/TOP"
        outline = Circle(point(0, 0), Decimal(2))
        first = Entity(EntityId("shape:first"), Kind.SHAPE, layer, outline, filled=True)
        second = Entity(EntityId("shape:second"), Kind.SHAPE, layer, outline, filled=True)
        orphan = Entity(
            EntityId("void:orphan"),
            Kind.VOID,
            layer,
            Circle(point(0, 0), Decimal(1)),
            parent="shape:missing",
        )
        with self.assertRaises(PlainEDAError) as failure:
            Artwork("artwork:test", Units("mm", 4), (first, second, orphan))
        self.assertEqual(failure.exception.diagnostic.code, "INVALID_VOID_PARENT")

        authored = Artwork(
            "artwork:test", Units("mm", 4), (first, second, replace(orphan, parent="shape:first"))
        )
        rows = artwork_data(authored).get("entities")
        ownerless_row = entity_data(orphan).without("parent")
        with self.assertRaises(PlainEDAError) as source_failure:
            artwork_from_data(
                artwork_data(authored).with_field(
                    "entities", (rows[0], rows[1], ownerless_row)
                )
            )
        self.assertEqual(source_failure.exception.diagnostic.code, "INVALID_VOID_PARENT")

    def test_repeated_owner_object_with_void_is_rejected_as_ambiguous(self):
        layer = "ETCH/TOP"
        outline = Path(
            (
                Line(point(0, 0), point(4, 0)),
                Line(point(4, 0), point(4, 4)),
                Line(point(4, 4), point(0, 4)),
                Line(point(0, 4), point(0, 0)),
            ),
            closed=True,
        )
        repeated_owner = Entity(None, Kind.SHAPE, layer, outline, filled=True)
        child = Entity(
            None,
            Kind.VOID,
            layer,
            Circle(point(1, 1), Decimal("0.25")),
            owner=repeated_owner,
        )

        with self.assertRaises(PlainEDAError) as failure:
            Artwork(
                layer,
                Units("mm", 4),
                (repeated_owner, repeated_owner, child),
                layer,
            )

        self.assertEqual(failure.exception.diagnostic.code, "INVALID_VOID_PARENT")
        self.assertIn(
            "same owner object appears more than once",
            failure.exception.diagnostic.message,
        )

    def test_equal_but_distinct_shape_owners_keep_their_nested_void_bundles(self):
        layer = "ETCH/TOP"
        outline = Path(
            (
                Line(point(0, 0), point(4, 0)),
                Line(point(4, 0), point(4, 4)),
                Line(point(4, 4), point(0, 4)),
                Line(point(0, 4), point(0, 0)),
            ),
            closed=True,
        )
        left = Entity(None, Kind.SHAPE, layer, outline, filled=True)
        right = Entity(None, Kind.SHAPE, layer, outline, filled=True)
        left_void = Entity(
            None,
            Kind.VOID,
            layer,
            Circle(point(1, 1), Decimal("0.25")),
            owner=left,
        )
        right_void = Entity(
            None,
            Kind.VOID,
            layer,
            Circle(point(3, 3), Decimal("0.5")),
            owner=right,
        )
        source = Artwork(layer, Units("mm", 4), (left, right, left_void, right_void), layer)

        artwork_io.write(self.path, source)
        restored = artwork_io.read(self.path)
        restored_roots = tuple(item for item in restored.entities if item.owner is None)
        restored_voids = tuple(item for item in restored.entities if item.owner is not None)

        self.assertEqual(len(restored_roots), 2)
        self.assertEqual(len(restored_voids), 2)
        self.assertEqual(artwork_io.source_data(restored), artwork_io.source_data(source))
        self.assertEqual(
            frozenset(
                frozenset(
                    void.geometry.center
                    for void in restored_voids
                    if void.owner is owner and isinstance(void.geometry, Circle)
                )
                for owner in restored_roots
            ),
            frozenset({frozenset({point(1, 1)}), frozenset({point(3, 3)})}),
        )

    def test_void_source_is_nested_and_migrates_legacy_parent_ids(self):
        layer = "ETCH/TOP"
        outline = Path(
            (
                Line(point(0, 0), point(4, 0)),
                Line(point(4, 0), point(4, 4)),
                Line(point(4, 4), point(0, 4)),
                Line(point(0, 4), point(0, 0)),
            ),
            closed=True,
        )
        shape = Entity(
            EntityId("entity:private-shape"),
            Kind.SHAPE,
            layer,
            outline,
            filled=True,
            net="GND",
        )
        hole = Entity(
            EntityId("entity:private-void"),
            Kind.VOID,
            layer,
            Circle(point(2, 2), Decimal("0.25")),
            parent=shape.id.value,
        )
        second_hole = replace(
            hole,
            id=EntityId("entity:private-void-2"),
            geometry=Circle(point(1, 1), Decimal("0.125")),
        )
        legacy = Artwork(layer, Units("mm", 4), (shape, hole, second_hole), layer)
        artwork_io.write(self.path, artwork_from_data(artwork_data(legacy)))

        written = self.path.read_text(encoding="utf-8")
        self.assertIn('net = "GND"', written)
        self.assertIn("[[entities.voids]]", written)
        self.assertNotIn("parent =", written)
        self.assertNotIn('id = "entity:', written)
        restored = artwork_io.read(self.path)
        self.assertEqual(artwork_io.source_data(restored), artwork_io.source_data(legacy))
        self.assertTrue(all(entity.id is None for entity in restored.entities))
        self.assertEqual(sum(entity.kind is Kind.VOID for entity in restored.entities), 2)
        restored_shape = next(entity for entity in restored.entities if entity.kind is Kind.SHAPE)
        self.assertTrue(
            all(
                entity.owner is restored_shape
                for entity in restored.entities
                if entity.kind is Kind.VOID
            )
        )

    def test_circle_void_source_converges_with_the_reader_and_model(self):
        layer = "PACKAGE GEOMETRY/SILKSCREEN_TOP"
        circle = Entity(
            EntityId("shape:circle-owner"),
            Kind.CIRCLE,
            layer,
            Circle(point(0, 0), Decimal("2")),
            filled=True,
        )
        void = Entity(
            EntityId("shape:circle-void"),
            Kind.VOID,
            layer,
            Circle(point(0, 0), Decimal("0.25")),
            parent=circle.id.value,
        )
        artwork = Artwork(layer, Units("mm", 4), (circle, void), layer)

        artwork_io.write(self.path, artwork)

        written = self.path.read_text(encoding="utf-8")
        self.assertIn("[[entities.voids]]", written)
        self.assertNotIn("parent =", written)
        self.assertNotIn('id = "shape:', written)
        restored = artwork_io.read(self.path)
        self.assertEqual(artwork_io.source_data(restored), artwork_io.source_data(artwork))

    def test_cubic_compilation_respects_grid_budget_and_error_contract(self):
        curve = Cubic(point(0, 0), point(1, 2), point(2, 2), point(3, 0))
        lines = compile_curve(curve, Decimal("0.01"), Decimal("0.0001"))
        self.assertGreater(len(lines), 1)
        self.assertEqual(lines[0].start, curve.start)
        self.assertEqual(lines[-1].end, curve.end)
        self.assertTrue(all(a.end == b.start for a, b in zip(lines, lines[1:], strict=False)))
        with self.assertRaises(PlainEDAError):
            compile_curve(curve, Decimal("0.00001"), Decimal("0.0001"))
        with self.assertRaises(PlainEDAError):
            compile_curve(curve, Decimal("0.01"), Decimal("0.0001"), max_segments=2)

    def test_cubic_compilation_rounding_is_independent_of_caller_context_and_within_tolerance(self):
        # This is an exactly linear cubic, offset 0.04 from the 0.1 grid. Under
        # ROUND_UP, ambient quantize() used to shift both endpoints by 0.06 per
        # axis, exceeding the 0.08 geometric tolerance.
        curve = Cubic(
            point("0.04", "0.04"),
            point("0.14", "0.14"),
            point("0.24", "0.24"),
            point("0.34", "0.34"),
        )
        tolerance = Decimal("0.08")
        quantum = Decimal("0.1")

        outputs = []
        for rounding in (ROUND_HALF_EVEN, ROUND_UP, ROUND_DOWN):
            with localcontext() as context:
                context.rounding = rounding
                outputs.append(compile_curve(curve, tolerance, quantum))

        self.assertEqual(outputs[0], outputs[1])
        self.assertEqual(outputs[0], outputs[2])
        self.assertEqual(len(outputs[0]), 1)
        compiled = outputs[0][0]
        start_delta = (
            curve.start.x - compiled.start.x,
            curve.start.y - compiled.start.y,
        )
        end_delta = (
            curve.end.x - compiled.end.x,
            curve.end.y - compiled.end.y,
        )
        self.assertEqual(start_delta, end_delta)
        with localcontext() as context:
            context.prec = 64
            context.rounding = ROUND_HALF_EVEN
            parametric_error = (start_delta[0] ** 2 + start_delta[1] ** 2).sqrt()
        self.assertLessEqual(parametric_error, tolerance)


if __name__ == "__main__":
    unittest.main()
