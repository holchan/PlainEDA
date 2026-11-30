"""Artwork source comparison uses multiplicity and owners instead of occurrence IDs."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from decimal import localcontext
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Arc, Artwork, Circle, Entity, Kind, Line, Point
from plaineda.footprint.artwork import Path as GeometryPath
from plaineda.footprint.operations import create
from plaineda.native.allegro import artwork_reader, library
from plaineda.native.allegro.artwork_relationships import relation
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from plaineda.native.allegro.source_comparator import artwork as compare
from tests.support import temporary_directory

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


def void_case(
    *,
    owner_x="1",
    owner_radius="0.5",
    hole_x="0.749975",
    hole_y="0",
    radius="0.24997499999999997",
    second_x=None,
    boundary=None,
):
    owner = Entity(
        None,
        Kind.SHAPE,
        "ETCH/TOP",
        boundary or Circle(Point(D(owner_x), D(0)), D(owner_radius)),
        filled=True,
    )
    hole = Entity(
        None, Kind.VOID, owner.layer, Circle(Point(D(hole_x), D(hole_y)), D(radius)), owner=owner
    )
    children = (hole,)
    if second_x is not None:
        children += (replace(hole, geometry=Circle(Point(D(second_x), D(0)), D("0.25"))),)
    return drawing((owner, *children))


class VoidRelationshipTests(unittest.TestCase):
    def test_compiled_definition_comparison_checks_decoded_void_relationships(self):
        board = NativeObject(
            "board",
            Fields(
                (
                    ("objType", "design"),
                    ("symdefs", (Foreign("definition"),)),
                    ("padstacks", None),
                    ("pins", None),
                    ("text", None),
                )
            ),
            None,
        )
        definition = NativeObject(
            "definition",
            Fields(
                (("objType", "symdef"), ("type", "PACKAGE"), ("pins", None), ("children", None))
            ),
            None,
        )
        observed = Observation(
            "board",
            ("LAYOUT", "BOARD"),
            (board, definition),
            (),
            (),
            (("pin_text", ()), ("text_style_owners", ())),
        )
        placed = NativeObject(
            "instance",
            Fields(
                (
                    ("objType", "symbol"),
                    ("xy", (0, 0)),
                    ("rotation", 0),
                    ("isMirrored", False),
                    ("pins", None),
                    ("symdef", Foreign("definition")),
                )
            ),
            None,
        )
        compiled = replace(
            observed,
            objects=(
                replace(
                    board,
                    attributes=Fields(
                        (*board.attributes.entries, ("symbols", (Foreign("instance"),)))
                    ),
                ),
                definition,
                placed,
            ),
        )
        with temporary_directory() as root:
            footprint = create(root / "source", "Compiled void", root / "state")
            for owner_x, refused in (("1", True), ("0.9999", False)):
                source = void_case(owner_x=owner_x)
                actual = void_case(owner_x=owner_x, radius="0.24997500000000009")
                package = replace(footprint, artworks=((root / "artwork.toml", source),))
                snapshot = artwork_reader.Snapshot((actual,), (), frozenset())
                with patch.object(artwork_reader, "read", return_value=snapshot):
                    if refused:
                        with self.assertRaises(PlainEDAError) as caught:
                            library.verify(package, compiled, observed)
                        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_VOID_MISMATCH")
                    else:
                        self.assertEqual(len(library.verify(package, compiled, observed)), 1)

    def test_exact_circle_relation_vocabulary(self):
        left = Circle(Point(D(0), D(0)), D(1))
        for x, radius, state in (
            ("3", "1", "separate"),
            ("2", "1", "externally tangent"),
            ("1", "1", "crossing"),
            ("0.5", "0.5", "internally tangent"),
            ("0", "0.5", "left contains right"),
            ("0", "2", "right contains left"),
            ("0", "1", "coincident"),
        ):
            with self.subTest(state=state), localcontext() as context:
                context.prec = 2
                self.assertEqual(relation(left, Circle(Point(D(x), D(0)), D(radius))), state)

    def test_sibling_tangency_and_coincidence_changes_are_refused(self):
        for x, radius, persisted, before, after in (
            ("0.5", "0.24999999999999997", "0.25", "separate", "externally tangent"),
            ("0", "0.24999999999999997", "0.25", "right contains left", "coincident"),
            ("0", "0.25000000000000006", "0.25", "left contains right", "coincident"),
        ):
            source = void_case(owner_x="0", owner_radius="2", hole_x="0", radius=radius, second_x=x)
            observed = void_case(
                owner_x="0", owner_radius="2", hole_x="0", radius=persisted, second_x=x
            )
            self.assert_refused(source, observed, before, after)
            self.assertEqual(compare(observed, observed), ())

    def assert_refused(self, source, observed, before, after):
        with self.assertRaises(PlainEDAError) as caught:
            compare(source, observed)
        diagnostic = caught.exception.diagnostic
        self.assertEqual(diagnostic.code, "NATIVE_VOID_MISMATCH")
        self.assertIn(before, diagnostic.message)
        self.assertIn(after, diagnostic.message)
        self.assertIn("radius", diagnostic.message)
        self.assertIn("ETCH/TOP", diagnostic.message)
        self.assertIn("owner SHAPE entities[0]", diagnostic.location)
        self.assertIn("VOID entities[", diagnostic.location)
        return diagnostic

    def test_opening_crossing_and_grid_step_control(self):
        for owner_x, refused in (("1", True), ("0.9999", False)):
            source = void_case(owner_x=owner_x)
            observed = void_case(owner_x=owner_x, radius="0.24997500000000009")
            if refused:
                diagnostic = self.assert_refused(
                    source, observed, "left contains right", "crossing"
                )
                self.assertIn("0.24997499999999997 -> 0.24997500000000009", diagnostic.message)
            else:
                records = compare(source, observed)
                self.assertEqual(len(records), 1)
                self.assertEqual(records[0].persisted, D("0.24997500000000009"))
                self.assertIsNotNone(records[0].bound)

    def test_inside_and_crossing_become_tangent_but_exact_tangent_matches(self):
        observed = void_case(hole_x="0.75", radius="0.25")
        for radius, before in (
            ("0.24999999999999997", "left contains right"),
            ("0.25000000000000006", "crossing"),
        ):
            self.assert_refused(
                void_case(hole_x="0.75", radius=radius), observed, before, "internally tangent"
            )
        self.assertEqual(compare(observed, observed), ())

    def test_changed_owner_radius_and_clear_control(self):
        for radius, persisted, refused in (
            ("1.5000000000000002", "1.5", True),
            ("1.5001000000000002", "1.5001", False),
        ):
            source = void_case(
                owner_x="0", owner_radius=radius, hole_x="0.75", hole_y="1", radius="0.25"
            )
            observed = void_case(
                owner_x="0", owner_radius=persisted, hole_x="0.75", hole_y="1", radius="0.25"
            )
            if refused:
                self.assert_refused(source, observed, "left contains right", "internally tangent")
            else:
                self.assertEqual(len(compare(source, observed)), 1)

    def test_line_and_arc_boundaries_use_strict_containment(self):
        for left_x, refused in (("0.5", True), ("0.4999", False)):
            points = tuple(
                Point(D(x), D(y))
                for x, y in ((left_x, "-0.5"), ("1.5", "-0.5"), ("1.5", "0.5"), (left_x, "0.5"))
            )
            rectangle = GeometryPath(
                tuple(Line(points[i], points[(i + 1) % 4]) for i in range(4)), closed=True
            )
            source = void_case(boundary=rectangle)
            observed = void_case(boundary=rectangle, radius="0.24997500000000009")
            if refused:
                self.assert_refused(
                    source, observed, "strictly contained", "not strictly contained"
                )
            else:
                self.assertEqual(len(compare(source, observed)), 1)
        # A closed two-semicircle owner exercises the shared exact arc predicate.
        boundary = GeometryPath(
            (
                Arc(Point(D("0.5"), D(0)), Point(D("1.5"), D(0)), Point(D(1), D(0)), False),
                Arc(Point(D("1.5"), D(0)), Point(D("0.5"), D(0)), Point(D(1), D(0)), False),
            ),
            closed=True,
        )
        self.assert_refused(
            void_case(boundary=boundary),
            void_case(boundary=boundary, radius="0.24997500000000009"),
            "strictly contained",
            "not strictly contained",
        )

    def test_changed_circle_owner_checks_owned_path(self):
        points = tuple(
            Point(D(x), D(y))
            for x, y in (("0.5", "-0.8"), ("0.6", "-0.8"), ("0.6", "0.8"), ("0.5", "0.8"))
        )
        path = GeometryPath(tuple(Line(points[i], points[(i + 1) % 4]) for i in range(4)), True)
        for radius, persisted, refused in (
            ("1.0000000000000002", "1", True),
            ("1.0001000000000002", "1.0001", False),
        ):
            source = void_case(owner_x="0", owner_radius=radius)
            source = drawing((source.entities[0], replace(source.entities[1], geometry=path)))
            actual = void_case(owner_x="0", owner_radius=persisted)
            actual = drawing((actual.entities[0], replace(actual.entities[1], geometry=path)))
            if refused:
                self.assert_refused(source, actual, "strictly contained", "not strictly contained")
            else:
                self.assertEqual(len(compare(source, actual)), 1)

    def test_siblings_reorder_unrelated_owner_and_clear_control(self):
        for second_x, refused in (("0.25", True), ("0.2499", False)):
            source = void_case(owner_x="0", owner_radius="2", second_x=second_x)
            observed = void_case(
                owner_x="0", owner_radius="2", second_x=second_x, radius="0.24997500000000009"
            )
            unrelated = replace(source.entities[0], geometry=Circle(Point(D(20), D(0)), D(1)))
            for reordered in (False, True):
                expected = drawing((*source.entities, unrelated))
                actual_entities = (*observed.entities, replace(unrelated))
                actual = drawing(tuple(reversed(actual_entities)) if reordered else actual_entities)
                if refused:
                    diagnostic = self.assert_refused(expected, actual, "separate", "crossing")
                    self.assertIn("left VOID entities[1]", diagnostic.location)
                    self.assertIn("right VOID entities[2]", diagnostic.location)
                else:
                    self.assertEqual(len(compare(expected, actual)), 1)
                source_reordered = drawing(
                    (source.entities[0], source.entities[2], source.entities[1], unrelated)
                )
                if refused:
                    diagnostic = self.assert_refused(
                        source_reordered, actual, "separate", "crossing"
                    )
                    self.assertIn("left VOID entities[1]", diagnostic.location)
                    self.assertIn("right VOID entities[2]", diagnostic.location)
                    self.assertIn("0.24997499999999997 -> 0.24997500000000009", diagnostic.message)
                else:
                    self.assertEqual(len(compare(source_reordered, actual)), 1)

    def test_ambiguous_siblings_choose_relationship_preserving_correspondence(self):
        source = void_case(owner_x="0", owner_radius="2", hole_x="0", radius="0.25")
        owner, hole = source.entities
        source = drawing(
            (owner, hole, replace(hole, geometry=Circle(Point(0, 0), D("0.25000000000000006"))))
        )
        actual_owner = replace(owner)
        actual_hole = replace(hole, owner=actual_owner)
        observed = drawing(
            (
                actual_owner,
                replace(actual_hole, geometry=Circle(Point(0, 0), D("0.2500000000000001"))),
                actual_hole,
            )
        )
        self.assertEqual(len(compare(source, observed)), 1)

    def test_relationship_checks_are_decimal_context_independent_and_bounded(self):
        source = void_case(owner_x="0", owner_radius="2", second_x="0.2499")
        observed = void_case(
            owner_x="0", owner_radius="2", second_x="0.2499", radius="0.24997500000000009"
        )
        with localcontext() as context:
            context.prec = 3
            self.assertEqual(len(compare(source, observed)), 1)
        with (
            patch("plaineda.native.allegro.source_comparator.ARTWORK_MATCH_EDGE_VISIT_LIMIT", 1),
            self.assertRaises(PlainEDAError) as caught,
        ):
            compare(source, observed)
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_MATCH_COMPLEXITY")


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
