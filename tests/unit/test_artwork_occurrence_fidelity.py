"""Canonical occurrence ownership survives source and immutable collection edits."""

import tomllib
import unittest
from dataclasses import replace
from decimal import Decimal as D
from decimal import localcontext
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, loads, sequence, table
from plaineda.core.values import EntityId, QuantizationPolicy, Units
from plaineda.footprint.artwork import (
    Artwork,
    Circle,
    Entity,
    Kind,
    Point,
    artwork_from_data,
    convert_artwork_units,
)
from plaineda.footprint.artwork_io import by_layer, read, source_data, write
from tests.support import temporary_directory

LAYER = "ETCH/TOP"


def drawing() -> Artwork:
    left = Entity(
        None,
        Kind.SHAPE,
        LAYER,
        Circle(Point(D(0), D(0)), D(5)),
        D("0.1234"),
        True,
        "LEFT",
        properties=Table((("OWNER", "left"),)),
    )
    right = replace(left, width=D("0.2345"), net="RIGHT", properties=Table((("OWNER", "right"),)))
    hole = Entity(
        None,
        Kind.VOID,
        LAYER,
        Circle(Point(D(0), D(0)), D(1)),
        D("0.0123"),
        net="HOLE",
        properties=Table((("VALUE", D("1.23456789")),)),
        owner=left,
    )
    other_hole = replace(hole, width=D("0.0234"), net="OTHER_HOLE", owner=right)
    return Artwork(LAYER, Units("mm", 4), (left, right, hole, other_hole), LAYER)


class ArtworkOccurrenceFidelityTests(unittest.TestCase):
    def assert_edges(self, artwork: Artwork) -> None:
        roots = {entity.net: entity for entity in artwork.entities if entity.owner is None}
        for entity in artwork.entities:
            if entity.owner is not None:
                expected = "LEFT" if entity.net == "HOLE" else "RIGHT"
                self.assertIs(entity.owner, roots[expected])

    def assert_relocated_fixed_point(self, root: Path, artwork: Artwork) -> Artwork:
        first = root / "first" / "drawing.toml"
        relocated = root / "elsewhere" / "renamed.toml"
        write(first, artwork)
        expected = first.read_bytes()
        relocated.parent.mkdir(parents=True)
        first.replace(relocated)
        restored = read(relocated)
        write(relocated, restored)
        self.assertEqual(relocated.read_bytes(), expected)
        self.assertEqual(source_data(restored), source_data(artwork))
        self.assertNotIn("id =", expected.decode())
        self.assertNotIn("parent =", expected.decode())
        parsed = tomllib.loads(expected.decode(), parse_float=D)
        self.assertEqual(
            len(parsed["entities"]), sum(entity.owner is None for entity in artwork.entities)
        )
        for owner_row in parsed["entities"]:
            matching = [
                entity
                for entity in artwork.entities
                if entity.owner is None and entity.net == owner_row.get("net", "")
            ]
            self.assertTrue(matching)
            self.assertEqual(owner_row.get("width", 0), matching[0].width)
            self.assertEqual(owner_row.get("properties", {}), dict(matching[0].properties.entries))
        return restored

    def test_reorder_retains_direct_edges_and_exact_independent_facts(self):
        original = drawing()
        left, right, hole, other_hole = original.entities
        before = source_data(original)
        changed = original.with_entities((right, left, hole, other_hole))
        self.assert_edges(changed)
        self.assertEqual(source_data(changed), before)
        self.assertEqual(source_data(original), before)

    def test_arbitrary_row_reorder_keeps_roots_and_voids(self):
        original = drawing()
        changed = original.with_entities(tuple(reversed(original.entities)))
        self.assert_edges(changed)
        self.assertEqual(source_data(changed), source_data(original))

    def test_explicit_reparent_is_not_overwritten_by_previous_owner(self):
        original = drawing()
        left, right, hole, other_hole = original.entities
        changed = original.with_entities((left, right, replace(hole, owner=right), other_hole))
        self.assertIs(changed.entities[2].owner, right)
        self.assertIs(original.entities[2].owner, left)
        self.assertNotEqual(source_data(changed), source_data(original))

    def test_explicit_replacement_edges_win_over_positional_history(self):
        original = drawing()
        left, right, hole, other_hole = original.entities
        new_left, new_right = replace(left, width=D("0.3456")), replace(right)
        changed = original.with_entities(
            (
                new_right,
                new_left,
                replace(hole, owner=new_left),
                replace(other_hole, owner=new_right),
            )
        )
        self.assert_edges(changed)
        with temporary_directory() as root:
            self.assert_edges(self.assert_relocated_fixed_point(root, changed))

    def test_positional_immutable_replacements_rewire_stale_direct_edges(self):
        original = drawing()
        changed = original.with_entities(tuple(replace(entity) for entity in original.entities))
        self.assert_edges(changed)
        self.assertIsNot(changed.entities[2].owner, original.entities[0])
        self.assertEqual(source_data(changed), source_data(original))

    def test_equal_independent_rows_and_void_multiplicity_survive_source(self):
        original = drawing()
        left, _, hole, _ = original.entities
        right = replace(left)
        repeated = Artwork(
            LAYER,
            original.units,
            (
                left,
                right,
                hole,
                replace(hole),
                replace(hole, owner=right),
            ),
            LAYER,
        )
        with temporary_directory() as root:
            restored = self.assert_relocated_fixed_point(root, repeated)
        roots = [entity for entity in restored.entities if entity.owner is None]
        self.assertEqual(len(roots), 2)
        self.assertIsNot(roots[0], roots[1])
        self.assertEqual(
            sorted(sum(child.owner is owner for child in restored.entities) for owner in roots),
            [1, 2],
        )
        self.assertEqual(len(restored.entities), 5)

    def test_group_and_split_layers_preserve_explicit_bundles(self):
        original = drawing()
        bottom_owner = replace(original.entities[0], layer="ETCH/BOTTOM")
        bottom_void = replace(original.entities[2], layer="ETCH/BOTTOM", owner=bottom_owner)
        mixed = Artwork("mixed", original.units, (*original.entities, bottom_void, bottom_owner))
        grouped = by_layer((mixed,))
        self.assertEqual([item.layer for item in grouped], ["ETCH/BOTTOM", LAYER])
        for index, artwork in enumerate(grouped):
            self.assertTrue(all(entity.layer == artwork.layer for entity in artwork.entities))
            with temporary_directory() as root:
                self.assert_relocated_fixed_point(root / str(index), artwork)
        self.assertIs(grouped[0].entities[0].owner, bottom_owner)
        self.assertEqual(source_data(grouped[1]), source_data(original))

    def test_grouping_refuses_mixed_unit_or_accuracy_contracts_without_mutation(self):
        original = drawing()
        before = source_data(original)
        for units in (Units("mil", 4), Units("mm", 3)):
            with self.subTest(units=units):
                other = replace(
                    original,
                    units=units,
                    entities=tuple(
                        replace(entity) for entity in original.entities if entity.owner is None
                    ),
                )
                with self.assertRaises(PlainEDAError) as caught:
                    by_layer((original, other))
                self.assertEqual(caught.exception.diagnostic.code, "ARTWORK_UNIT_MISMATCH")
                self.assertEqual(source_data(original), before)

    def test_conversion_preserves_owner_edges_properties_nets_and_exact_widths(self):
        original = drawing()
        with localcontext() as context:
            context.clear_flags()
            converted, report = convert_artwork_units(original, Units("um", 4))
            self.assertFalse(any(context.flags.values()))
        self.assert_edges(converted)
        for source, target in zip(original.entities, converted.entities, strict=True):
            self.assertEqual(target.width, source.width * 1000)
            self.assertEqual(target.properties, source.properties)
            self.assertEqual(target.net, source.net)
        self.assertTrue(all(item.difference_mm == 0 for item in report))
        restored, _ = convert_artwork_units(converted, original.units)
        self.assertEqual(source_data(restored), source_data(original))
        with temporary_directory() as root:
            self.assert_edges(self.assert_relocated_fixed_point(root, converted))

    def test_failed_conversion_and_policy_alias_leave_original_untouched(self):
        original = drawing()
        before = source_data(original)
        with self.assertRaises(PlainEDAError) as caught:
            convert_artwork_units(original, Units("mm", 0))
        self.assertEqual(caught.exception.diagnostic.code, "UNCHARACTERIZED_QUANTIZATION")
        owner = original.entities[0]
        aliased = replace(original, entities=(owner, replace(owner, id=EntityId("entities[0]"))))
        with self.assertRaises(PlainEDAError) as caught:
            convert_artwork_units(
                aliased,
                original.units,
                policies={
                    (LAYER, "entities[0]", "width"): QuantizationPolicy(
                        "ROUND_HALF_EVEN", "test:alias"
                    ),
                },
            )
        self.assertEqual(caught.exception.diagnostic.code, "AMBIGUOUS_QUANTIZATION_POLICY")
        self.assertEqual(source_data(original), before)

    def test_invalid_explicit_owner_is_refused_without_mutation(self):
        original = drawing()
        left, right, hole, other_hole = original.entities
        before = source_data(original)
        foreign = replace(left)
        with self.assertRaises(PlainEDAError) as caught:
            original.with_entities((left, right, replace(hole, owner=foreign), other_hole))
        self.assertEqual(caught.exception.diagnostic.code, "INVALID_VOID_PARENT")
        self.assertEqual(source_data(original), before)

    def test_source_alias_and_nested_owner_conflicts_refuse_without_file_mutation(self):
        original = drawing()
        document = source_data(original)
        rows = sequence(document.require("entities"))
        row = table(rows[0])
        voids = sequence(row.require("voids"))
        conflicts = (
            document.with_field("unit", "mil"),
            document.with_field(
                "entities",
                (
                    row.with_field("voids", (table(voids[0]).with_field("parent", "missing"),)),
                    *rows[1:],
                ),
            ),
            document.with_field("entities", (row.with_field("layer", "ETCH/BOTTOM"), *rows[1:])),
        )
        with temporary_directory() as root:
            for index, conflict in enumerate(conflicts):
                path = root / f"conflict-{index}.toml"
                path.write_text(dumps(conflict), encoding="utf-8")
                before = path.read_bytes()
                with self.assertRaises(PlainEDAError):
                    read(path)
                self.assertEqual(path.read_bytes(), before)
        legacy = dumps(document).replace('units = "mm"', 'unit = "mm"')
        self.assertEqual(source_data(artwork_from_data(loads(legacy))), document)

    def test_repeated_source_owner_cannot_choose_one_of_distinct_replacements(self):
        owner = drawing().entities[0]
        third = replace(owner)
        original = Artwork(LAYER, Units("mm", 4), (owner, owner, third), LAYER)
        left, right = replace(owner), replace(owner)
        hole = replace(drawing().entities[2], owner=owner)
        before = source_data(original)
        with self.assertRaises(PlainEDAError) as caught:
            original.with_entities((left, right, hole))
        self.assertEqual(caught.exception.diagnostic.code, "INVALID_VOID_PARENT")
        self.assertEqual(source_data(original), before)
        explicit = original.with_entities((left, right, replace(hole, owner=right)))
        self.assertIs(explicit.entities[2].owner, right)

    def test_grouping_distinct_equal_owners_keeps_occurrences_but_shared_alias_refuses(self):
        original = drawing()
        copied = original.with_entities(tuple(replace(entity) for entity in original.entities))
        grouped = by_layer((original, copied))[0]
        self.assertEqual(len(grouped.entities), 8)
        self.assertIs(grouped.entities[2].owner, original.entities[0])
        self.assertIs(grouped.entities[6].owner, copied.entities[0])
        self.assertIsNot(grouped.entities[2].owner, grouped.entities[6].owner)
        with temporary_directory() as root:
            self.assert_relocated_fixed_point(root, grouped)
        before = source_data(original)
        with self.assertRaises(PlainEDAError) as caught:
            by_layer((original, original))
        self.assertEqual(caught.exception.diagnostic.code, "INVALID_VOID_PARENT")
        self.assertEqual(source_data(original), before)

    def test_grouping_disjoint_layers_keeps_independent_units_and_empty_layers(self):
        original = drawing()
        empty = Artwork("ETCH/BOTTOM", Units("mil", 2), (), "ETCH/BOTTOM")
        grouped = by_layer((original, empty))
        self.assertEqual(grouped[0], empty)
        self.assertEqual(grouped[1].units, original.units)
        with temporary_directory() as root:
            self.assert_relocated_fixed_point(root, grouped[0])

    def test_empty_replacement_and_cardinality_refusal_do_not_mutate_source(self):
        original = drawing()
        before = source_data(original)
        with self.assertRaises(ValueError):
            original.with_entities(original.entities[:-1])
        self.assertEqual(source_data(original), before)
        empty = replace(original, entities=())
        self.assertEqual(empty.with_entities(()), empty)
