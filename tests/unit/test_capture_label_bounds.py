"""Native generated Page text extents never erase explicitly authored presentation."""

import unittest
from dataclasses import replace

from plaineda.core.geometry import Point
from plaineda.native.capture.semantics import (
    page_labels,
    schematic_state,
    symbol_labels,
    symbol_state,
)
from plaineda.schematic.model import Page, Schematic
from plaineda.symbol.model import Label, Symbol, Unit, View


class LabelBoundsTests(unittest.TestCase):
    def test_independent_page_text_order_is_irrelevant_but_each_full_record_is_exact(self):
        first = Label("Title", Point(10, 20), bounds=(Point(10, 20), Point(40, 30)))
        second = replace(first, content="Note", at=Point(50, 60), color=7)
        value = Schematic("s", "S", (Page("p", "Page", labels=(first, second, first)),))

        def reordered(labels):
            return replace(value, pages=(replace(value.pages[0], labels=labels),))

        self.assertEqual(schematic_state(value), schematic_state(reordered((second, first, first))))
        for bad in (
            (first, second),
            (first, first, first),
            (replace(second, color=48), first, first),
            (replace(second, content="Changed"), first, first),
            (replace(second, bounds=(Point(10, 20), Point(41, 30))), first, first),
            (replace(second, font=replace(second.font, weight=700)), first, first),
        ):
            with self.subTest(bad=bad):
                self.assertNotEqual(schematic_state(value), schematic_state(reordered(bad)))

    def test_page_order_and_path_vertex_order_do_not_become_unordered(self):
        first = Page("first", "First", labels=(Label("Text", Point(10, 20)),))
        second = Page("second", "Second")
        value = Schematic("s", "S", (first, second))
        self.assertNotEqual(
            schematic_state(value), schematic_state(replace(value, pages=(second, first)))
        )
        from plaineda.core.geometry import DrawingPolyline
        from plaineda.symbol.model import Graphic

        points = (Point(0, 0), Point(10, 10), Point(20, 0))
        page = replace(first, graphics=(Graphic(DrawingPolyline(points)),))
        changed = replace(
            page, graphics=(Graphic(DrawingPolyline((points[0], points[2], points[1]))),)
        )
        self.assertNotEqual(
            schematic_state(replace(value, pages=(page, second))),
            schematic_state(replace(value, pages=(changed, second))),
        )

    def test_generated_bounds_are_contextual_and_other_fields_remain_exact(self):
        label = Label("Text", Point(10, 20))
        source = Schematic("s", "S", (Page("p", "Page", labels=(label,)),))
        observed = replace(
            source,
            pages=(
                replace(
                    source.pages[0], labels=(replace(label, bounds=(Point(10, 20), Point(40, 30))),)
                ),
            ),
        )
        self.assertNotEqual(schematic_state(source), schematic_state(observed))
        self.assertEqual(schematic_state(source), schematic_state(observed, expected=source))
        for changed in (
            replace(label, content="Changed"),
            replace(label, at=Point(11, 20)),
            replace(label, rotation=1),
            replace(label, color=7),
        ):
            with self.subTest(changed=changed):
                actual = replace(
                    observed,
                    pages=(
                        replace(
                            observed.pages[0],
                            labels=(replace(changed, bounds=observed.pages[0].labels[0].bounds),),
                        ),
                    ),
                )
                self.assertNotEqual(
                    schematic_state(source), schematic_state(actual, expected=source)
                )

    def test_duplicate_labels_reserve_authored_extents_before_generated_matches(self):
        label = Label("Text", Point(10, 20))
        explicit = replace(label, bounds=(Point(10, 20), Point(40, 30)))
        generated = replace(label, bounds=(Point(10, 20), Point(50, 40)))
        self.assertEqual(page_labels((label, explicit), (explicit, generated)), (explicit, label))
        self.assertNotEqual(page_labels((explicit,), (generated,)), (explicit,))
        self.assertEqual(len(page_labels((label,), (generated, generated))), 2)

    def test_symbol_generated_bounds_are_contextual_but_authored_bounds_stay_exact(self):
        label = Label("AMP", Point(10, 20))
        authored = Symbol("amp", "Amp", (Unit("main", (View("normal", labels=(label,)),)),))

        def with_labels(value, labels):
            unit = value.units[0]
            view = unit.views[0]
            return replace(value, units=(replace(unit, views=(replace(view, labels=labels),)),))

        generated = replace(label, bounds=(Point(10, 20), Point(10, 20)))
        observed = with_labels(authored, (generated,))

        self.assertNotEqual(symbol_state(authored), symbol_state(observed))
        self.assertEqual(symbol_state(authored), symbol_state(observed, expected=authored))

        for changed in (
            replace(generated, content="CHANGED"),
            replace(generated, at=Point(11, 20)),
            replace(generated, rotation=90),
            replace(generated, color=7),
            replace(generated, font=replace(generated.font, weight=700)),
        ):
            with self.subTest(changed=changed):
                candidate = with_labels(observed, (changed,))
                self.assertNotEqual(
                    symbol_state(authored), symbol_state(candidate, expected=authored)
                )

        explicit = replace(label, bounds=(Point(1, 2), Point(30, 40)))
        explicit_source = with_labels(authored, (explicit,))
        changed_extent = replace(explicit, bounds=(Point(1, 2), Point(31, 40)))
        explicit_observed = with_labels(explicit_source, (changed_extent,))
        self.assertNotEqual(
            symbol_state(explicit_source),
            symbol_state(explicit_observed, expected=explicit_source),
        )

    def test_symbol_duplicate_labels_reserve_explicit_extents(self):
        label = Label("Text", Point(10, 20))
        explicit = replace(label, bounds=(Point(10, 20), Point(40, 30)))
        generated = replace(label, bounds=(Point(10, 20), Point(50, 40)))
        self.assertEqual(symbol_labels((label, explicit), (explicit, generated)), (explicit, label))
        self.assertEqual(len(symbol_labels((label,), (generated, generated))), 2)
        self.assertEqual(symbol_labels((explicit,), (explicit,)), (explicit,))
        self.assertEqual(symbol_labels((explicit,), (generated,)), (generated,))
