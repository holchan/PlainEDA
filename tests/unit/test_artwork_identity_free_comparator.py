"""Artwork source comparison uses multiplicity and owners instead of occurrence IDs."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Artwork, Circle, Entity, Kind, Line, Point
from plaineda.footprint.artwork import Path as GeometryPath
from plaineda.native.allegro.source_comparator import artwork as compare

LAYER = "PACKAGE GEOMETRY/SILKSCREEN_TOP"


def circle(identity: str, x: str, *, radius: str = "1", kind: Kind = Kind.CIRCLE) -> Entity:
    return Entity(
        EntityId(identity),
        kind,
        LAYER,
        Circle(Point(D(x), D(0)), D(radius)),
    )


def drawing(entities: tuple[Entity, ...]) -> Artwork:
    layers = {entity.layer for entity in entities}
    if len(layers) == 1:
        layer = next(iter(layers))
        return Artwork(layer, Units("mm", 4), entities, layer)
    return Artwork("artwork:fixture", Units("mm", 4), entities)


class ArtworkIdentityFreeComparatorTests(unittest.TestCase):
    def test_owner_matches_return_temporary_source_to_observation_pairs(self):
        source = drawing((circle("source:left", "0"), circle("source:right", "10")))
        observed = drawing((circle("native:right", "10"), circle("native:left", "0")))
        matches = []

        self.assertEqual(compare(source, observed, matched_owners=matches), ())
        self.assertEqual(
            {expected.id.value: actual.id.value for expected, actual in matches},
            {"source:left": "native:left", "source:right": "native:right"},
        )

    def test_layer_scope_matches_even_when_legacy_document_keys_differ(self):
        layer = "PACKAGE GEOMETRY/SILKSCREEN_TOP"
        source = Artwork(
            "artwork:3069cedc169457350709ae47",
            Units("mm", 4),
            (circle("a", "0"),),
            layer,
        )
        observed = Artwork("artwork:reopened-hash", Units("mm", 4), (circle("b", "0"),), layer)

        self.assertEqual(compare(source, observed), ())

    def test_layer_mismatch_still_fails_when_document_ids_are_equal(self):
        source_layer = "ETCH/TOP"
        observed_layer = "ETCH/BOTTOM"
        source = Artwork(
            "artwork:legacy",
            Units("mm", 4),
            (replace(circle("a", "0"), layer=source_layer),),
            source_layer,
        )
        observed = Artwork(
            "artwork:legacy",
            Units("mm", 4),
            (replace(circle("b", "0"), layer=observed_layer),),
            observed_layer,
        )

        with self.assertRaises(PlainEDAError) as failure:
            compare(source, observed)
        self.assertEqual(failure.exception.diagnostic.code, "NATIVE_SOURCE_MISMATCH")

    def test_unscoped_legacy_documents_still_require_their_document_key(self):
        source = Artwork("artwork:legacy-a", Units("mm", 4), (circle("a", "0"),))
        observed = Artwork("artwork:legacy-b", Units("mm", 4), (circle("b", "0"),))

        with self.assertRaises(PlainEDAError) as failure:
            compare(source, observed)
        self.assertEqual(failure.exception.diagnostic.code, "NATIVE_SOURCE_MISMATCH")

    def test_reordered_sources_with_changed_entity_ids_match_by_semantics(self):
        source = drawing((circle("entity:source-a", "0"), circle("entity:source-b", "10")))
        observed = drawing((circle("entity:reopened-b", "10"), circle("entity:reopened-a", "0")))

        self.assertEqual(compare(source, observed), ())

    def test_duplicate_geometry_keeps_exact_multiplicity(self):
        source = drawing((circle("entity:a", "0"), circle("entity:b", "0")))
        observed = drawing((circle("entity:x", "0"), circle("entity:y", "0")))
        missing_duplicate = drawing((circle("entity:x", "0"),))

        self.assertEqual(compare(source, observed), ())
        with self.assertRaises(PlainEDAError):
            compare(source, missing_duplicate)

    def test_identity_free_direct_ownership_survives_reorder_and_detects_a_real_swap(self):
        left = Entity(
            None,
            Kind.SHAPE,
            "ETCH/TOP",
            Circle(Point(D(0), D(0)), D(2)),
            filled=True,
            properties=Table((("OWNER", "LEFT"),)),
        )
        right = replace(left, properties=Table((("OWNER", "RIGHT"),)))
        left_hole = Entity(
            None,
            Kind.VOID,
            "ETCH/TOP",
            Circle(Point(D(-1), D(0)), D("0.25")),
            owner=left,
        )
        right_hole = Entity(
            None,
            Kind.VOID,
            "ETCH/TOP",
            Circle(Point(D(1), D(0)), D("0.25")),
            owner=right,
        )
        source = drawing((left, right, left_hole, right_hole))

        actual_left, actual_right = replace(left), replace(right)
        actual_left_hole = replace(left_hole, owner=actual_left)
        actual_right_hole = replace(right_hole, owner=actual_right)
        reordered = drawing((actual_right, actual_left, actual_right_hole, actual_left_hole))
        swapped = drawing(
            (
                actual_left,
                actual_right,
                replace(actual_left_hole, owner=actual_right),
                replace(actual_right_hole, owner=actual_left),
            )
        )

        self.assertEqual(compare(source, reordered), ())
        with self.assertRaises(PlainEDAError):
            compare(source, swapped)

    def test_identical_identity_free_voids_keep_multiplicity_under_one_owner(self):
        owner = Entity(
            None,
            Kind.SHAPE,
            "ETCH/TOP",
            Circle(Point(D(0), D(0)), D(2)),
            filled=True,
        )
        void = Entity(
            None,
            Kind.VOID,
            "ETCH/TOP",
            Circle(Point(D(0), D(0)), D("0.25")),
            owner=owner,
        )
        source = drawing((owner, void, replace(void)))
        reopened_owner = replace(owner)
        reopened_void = replace(void, owner=reopened_owner)
        complete = drawing((reopened_void, reopened_owner, replace(reopened_void)))
        incomplete = drawing((reopened_owner, reopened_void))

        self.assertEqual(compare(source, complete), ())
        with self.assertRaises(PlainEDAError):
            compare(source, incomplete)

    def test_equal_shapes_with_distinct_voids_allow_only_semantically_equivalent_permutations(self):
        left_shape = Entity(
            None,
            Kind.SHAPE,
            "ETCH/TOP",
            Circle(Point(D(0), D(0)), D(2)),
            filled=True,
        )
        right_shape = replace(left_shape)
        left_void = Entity(
            None,
            Kind.VOID,
            "ETCH/TOP",
            Circle(Point(D(-1), D(0)), D("0.25")),
            owner=left_shape,
        )
        right_void = Entity(
            None,
            Kind.VOID,
            "ETCH/TOP",
            Circle(Point(D(1), D(0)), D("0.25")),
            owner=right_shape,
        )
        source = drawing((left_shape, right_shape, left_void, right_void))

        observed_left, observed_right = replace(left_shape), replace(right_shape)
        observed = drawing(
            (
                observed_right,
                observed_left,
                replace(right_void, owner=observed_left),
                replace(left_void, owner=observed_right),
            )
        )
        both_under_one_owner = drawing(
            (
                observed_left,
                observed_right,
                replace(left_void, owner=observed_left),
                replace(right_void, owner=observed_left),
            )
        )

        # The two shape occurrences have no observable distinction, so assigning
        # each distinct void bundle to the opposite occurrence is the same
        # semantic multiset. Collapsing both children under one shape is different.
        self.assertEqual(compare(source, observed), ())
        with self.assertRaises(PlainEDAError):
            compare(source, both_under_one_owner)

    def test_ten_identical_circles_do_not_match_nine(self):
        source = drawing(tuple(circle(f"source:{index}", "0") for index in range(10)))
        observed = drawing(tuple(circle(f"observed:{index}", "0") for index in range(9)))

        with self.assertRaises(PlainEDAError) as failure:
            compare(source, observed)
        self.assertEqual(failure.exception.diagnostic.code, "NATIVE_SOURCE_MISMATCH")

    def test_equal_shapes_keep_void_attached_to_the_owner_properties(self):
        ground = replace(
            circle("source:ground", "0", kind=Kind.SHAPE),
            layer="ETCH/TOP",
            filled=True,
            net="GND",
            properties=Table((("OWNER", "A"),)),
        )
        supply = replace(
            circle("source:supply", "0", kind=Kind.SHAPE),
            layer="ETCH/TOP",
            filled=True,
            net="GND",
            properties=Table((("OWNER", "B"),)),
        )
        hole = Entity(
            EntityId("source:hole"),
            Kind.VOID,
            "ETCH/TOP",
            Circle(Point(D(0), D(0)), D("0.25")),
            net="GND",
            parent=ground.id.value,
        )
        source = drawing((ground, supply, hole))
        observed_ground = replace(ground, id=EntityId("observed:ground"))
        observed_supply = replace(supply, id=EntityId("observed:supply"))
        observed_hole = replace(hole, id=EntityId("observed:hole"))
        correct = drawing(
            (
                observed_supply,
                observed_ground,
                replace(observed_hole, parent=observed_ground.id.value),
            )
        )
        wrong_owner = drawing(
            (
                observed_ground,
                observed_supply,
                replace(observed_hole, parent=observed_supply.id.value),
            )
        )

        self.assertEqual(compare(source, correct), ())
        with self.assertRaises(PlainEDAError):
            compare(source, wrong_owner)

    def test_duplicate_shape_void_sets_follow_properties_and_reject_a_full_swap(self):
        left = replace(
            circle("source:left-shape", "0", kind=Kind.SHAPE),
            layer="ETCH/TOP",
            filled=True,
            net="GND",
            properties=Table((("OWNER", "A"),)),
        )
        right = replace(
            circle("source:right-shape", "0", kind=Kind.SHAPE),
            layer="ETCH/TOP",
            filled=True,
            net="GND",
            properties=Table((("OWNER", "B"),)),
        )
        left_hole = Entity(
            EntityId("source:left-hole"),
            Kind.VOID,
            "ETCH/TOP",
            Circle(Point(D("-1"), D(0)), D("0.25")),
            net="GND",
            parent=left.id.value,
        )
        right_hole = Entity(
            EntityId("source:right-hole"),
            Kind.VOID,
            "ETCH/TOP",
            Circle(Point(D("1"), D(0)), D("0.25")),
            net="GND",
            parent=right.id.value,
        )
        source = drawing((left, right, left_hole, right_hole))

        observed_left = replace(left, id=EntityId("observed:left-shape"))
        observed_right = replace(right, id=EntityId("observed:right-shape"))
        observed_left_hole = replace(left_hole, id=EntityId("observed:left-hole"))
        observed_right_hole = replace(right_hole, id=EntityId("observed:right-hole"))
        correct = drawing(
            (
                observed_right,
                observed_left,
                replace(observed_right_hole, parent=observed_right.id.value),
                replace(observed_left_hole, parent=observed_left.id.value),
            )
        )
        swapped = drawing(
            (
                observed_right,
                observed_left,
                replace(observed_right_hole, parent=observed_left.id.value),
                replace(observed_left_hole, parent=observed_right.id.value),
            )
        )

        self.assertEqual(compare(source, correct), ())
        with self.assertRaises(PlainEDAError):
            compare(source, swapped)

    def test_equal_shape_owners_keep_public_nets_attached_to_their_voids(self):
        left = replace(
            circle("source:left", "0", kind=Kind.SHAPE),
            layer="ETCH/TOP",
            filled=True,
            net="NET_A",
        )
        right = replace(
            circle("source:right", "0", kind=Kind.SHAPE),
            layer="ETCH/TOP",
            filled=True,
            net="NET_B",
        )
        left_hole = Entity(
            EntityId("source:left-hole"),
            Kind.VOID,
            "ETCH/TOP",
            Circle(Point(D("-1"), D(0)), D("0.25")),
            parent=left.id.value,
        )
        right_hole = Entity(
            EntityId("source:right-hole"),
            Kind.VOID,
            "ETCH/TOP",
            Circle(Point(D("1"), D(0)), D("0.25")),
            parent=right.id.value,
        )
        source = drawing((left, right, left_hole, right_hole))
        reopened_left = replace(left, id=EntityId("native:left"))
        reopened_right = replace(right, id=EntityId("native:right"))
        reopened_left_hole = replace(
            left_hole, id=EntityId("native:left-hole"), parent=reopened_left.id.value
        )
        reopened_right_hole = replace(
            right_hole, id=EntityId("native:right-hole"), parent=reopened_right.id.value
        )
        correct = drawing((reopened_right, reopened_left, reopened_right_hole, reopened_left_hole))
        swapped = drawing(
            (
                replace(reopened_left, net="NET_B"),
                replace(reopened_right, net="NET_A"),
                reopened_left_hole,
                reopened_right_hole,
            )
        )

        self.assertEqual(compare(source, correct), ())
        with self.assertRaises(PlainEDAError):
            compare(source, swapped)

    def test_ambiguous_normalization_matching_fails_closed_at_its_cost_limit(self):
        source = drawing(
            tuple(
                circle(f"source:{index}", "-149.74259842519686", radius="5.002598725121572")
                for index in range(2)
            )
        )
        observed = drawing(
            tuple(
                circle(f"observed:{index}", "-149.74259842519686", radius="5.00259872512159")
                for index in range(2)
            )
        )

        with (
            patch("plaineda.native.allegro.source_comparator.ARTWORK_MATCH_CANDIDATE_LIMIT", 3),
            self.assertRaises(PlainEDAError) as failure,
        ):
            compare(source, observed)
        self.assertEqual(failure.exception.diagnostic.code, "NATIVE_MATCH_COMPLEXITY")

    def test_normalized_matching_reassigns_candidates_to_find_a_complete_match(self):
        center = "-149.74259842519686"
        source = drawing(
            tuple(
                circle(f"source:{index}", center, radius=radius)
                for index, radius in enumerate(("5", "5.00000000000008", "5"))
            )
        )
        observed = drawing(
            tuple(
                circle(f"observed:{index}", center, radius=radius)
                for index, radius in enumerate(
                    ("4.99999999999996", "5.00000000000004", "5.00000000000012")
                )
            )
        )

        self.assertEqual(len(compare(source, observed)), 3)

    def test_exact_multisets_bypass_normalized_matching_limits(self):
        source = drawing(tuple(circle(f"source:{index}", "0") for index in range(10)))
        observed = drawing(tuple(circle(f"observed:{index}", "0") for index in range(10)))

        with patch("plaineda.native.allegro.source_comparator.ARTWORK_MATCH_CANDIDATE_LIMIT", 0):
            self.assertEqual(compare(source, observed), ())

    def test_normalized_matching_also_bounds_graph_traversal(self):
        source = drawing(
            tuple(
                circle(f"source:{index}", "-149.74259842519686", radius="5.002598725121572")
                for index in range(2)
            )
        )
        observed = drawing(
            tuple(
                circle(f"observed:{index}", "-149.74259842519686", radius="5.00259872512159")
                for index in range(2)
            )
        )

        with (
            patch("plaineda.native.allegro.source_comparator.ARTWORK_MATCH_EDGE_VISIT_LIMIT", 1),
            self.assertRaises(PlainEDAError) as failure,
        ):
            compare(source, observed)
        self.assertEqual(failure.exception.diagnostic.code, "NATIVE_MATCH_COMPLEXITY")

    def test_characterized_circle_roundoff_matches_without_entity_identity(self):
        source_circle = circle(
            "entity:source-circle",
            "-149.74259842519686",
            radius="5.002598725121572",
        )
        persisted_circle = circle(
            "entity:reopened-circle",
            "-149.74259842519686",
            radius="5.00259872512159",
        )

        result = compare(drawing((source_circle,)), drawing((persisted_circle,)))

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].identity, "CIRCLE on PACKAGE GEOMETRY/SILKSCREEN_TOP")
        self.assertEqual(result[0].source, D("5.002598725121572"))
        self.assertEqual(result[0].persisted, D("5.00259872512159"))

    def test_uncharacterized_circle_edit_is_rejected_without_entity_identity(self):
        source_circle = circle("entity:source-circle", "0", radius="5")
        persisted_circle = circle("entity:reopened-circle", "0", radius="5.000000000001")

        with self.assertRaises(PlainEDAError):
            compare(drawing((source_circle,)), drawing((persisted_circle,)))

    def test_void_membership_belongs_to_the_matching_shape_owner(self):
        left = circle("entity:left", "0")
        right = circle("entity:right", "10")
        source = drawing(
            (
                left,
                right,
                Entity(
                    EntityId("entity:left-void"),
                    Kind.VOID,
                    LAYER,
                    Circle(Point(D(0), D(0)), D("0.25")),
                    parent=left.id.value,
                ),
                Entity(
                    EntityId("entity:right-void"),
                    Kind.VOID,
                    LAYER,
                    Circle(Point(D(10), D(0)), D("0.25")),
                    parent=right.id.value,
                ),
            )
        )
        reopened_left = circle("entity:new-left", "0")
        reopened_right = circle("entity:new-right", "10")
        observed = drawing(
            (
                reopened_left,
                reopened_right,
                Entity(
                    EntityId("entity:new-left-void"),
                    Kind.VOID,
                    LAYER,
                    Circle(Point(D(10), D(0)), D("0.25")),
                    parent=reopened_left.id.value,
                ),
                Entity(
                    EntityId("entity:new-right-void"),
                    Kind.VOID,
                    LAYER,
                    Circle(Point(D(0), D(0)), D("0.25")),
                    parent=reopened_right.id.value,
                ),
            )
        )

        correct = drawing(
            (
                reopened_left,
                reopened_right,
                Entity(
                    EntityId("entity:correct-left-void"),
                    Kind.VOID,
                    LAYER,
                    Circle(Point(D(0), D(0)), D("0.25")),
                    parent=reopened_left.id.value,
                ),
                Entity(
                    EntityId("entity:correct-right-void"),
                    Kind.VOID,
                    LAYER,
                    Circle(Point(D(10), D(0)), D("0.25")),
                    parent=reopened_right.id.value,
                ),
            )
        )

        with self.assertRaises(PlainEDAError):
            compare(source, observed)

        matches = []
        compare(source, correct, matched_owners=matches)
        mapped = {expected.id.value: actual.id.value for expected, actual in matches}
        self.assertEqual(mapped["entity:left"], "entity:new-left")
        self.assertEqual(mapped["entity:right"], "entity:new-right")
        self.assertEqual(mapped["entity:left-void"], "entity:correct-left-void")
        self.assertEqual(mapped["entity:right-void"], "entity:correct-right-void")

    def test_wrong_net_is_detected_when_geometry_and_ids_are_equal_or_replaced(self):
        geometry = GeometryPath((Line(Point(D(0), D(0)), Point(D(2), D(0))),))
        source = drawing(
            (
                Entity(
                    EntityId("entity:source"),
                    Kind.CLINE,
                    "ETCH/TOP",
                    geometry,
                    D("0.2"),
                    net="GND",
                ),
            )
        )
        for identity in ("entity:source", "entity:reopened"):
            observed = drawing(
                (
                    Entity(
                        EntityId(identity),
                        Kind.CLINE,
                        "ETCH/TOP",
                        geometry,
                        D("0.2"),
                        net="VCC",
                    ),
                )
            )
            with self.subTest(identity=identity), self.assertRaises(PlainEDAError):
                compare(source, observed)


if __name__ == "__main__":
    unittest.main()
