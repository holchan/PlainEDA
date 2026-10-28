"""Native Board comparison uses observed defaults, never source-spelling history."""

import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.board.comparison import compare, technology_state
from plaineda.board.source import blank, from_data


class BoardValueTests(unittest.TestCase):
    def test_equal_defaults_and_absence_compare_equal_but_changed_values_and_other_fields_do_not(
        self,
    ):
        base = from_data(blank())
        defaults = m.BoardTechnology(
            layers=(
                m.Layer(
                    "TOP",
                    width=D(".127"),
                    thickness=D(".0305"),
                    conductivity=D("596000"),
                    si_ignore=False,
                    etch_factor=D("90"),
                ),
            )
        )
        explicit = replace(base, technology=defaults)
        self.assertEqual(compare(base, explicit, technology_defaults=defaults), ())
        self.assertEqual(technology_state(defaults, defaults), m.BoardTechnology())
        for layer in (
            m.Layer("TOP", width=D(0)),
            m.Layer("TOP", si_ignore=True),
            m.Layer("TOP", thickness=D(".04")),
            m.Layer("TOP", conductivity=D("596000.5")),
            m.Layer("TOP", etch_factor=D("91")),
            m.Layer("TOP", native_code=0),
        ):
            changed = replace(base, technology=m.BoardTechnology(layers=(layer,)))
            with self.subTest(layer=layer):
                self.assertTrue(compare(base, changed, technology_defaults=defaults))

    def test_defaults_are_explicit_comparison_context_not_hardcoded_host_values(self):
        authored = m.BoardTechnology(layers=(m.Layer("TOP", width=D(".127")),))
        different_bootstrap = m.BoardTechnology(
            layers=(m.Layer("TOP", width=D(".2"), etch_factor=D("90")),)
        )
        self.assertEqual(technology_state(authored, different_bootstrap), authored)
        etch_default = m.BoardTechnology(layers=(m.Layer("TOP", etch_factor=D("90")),))
        self.assertEqual(technology_state(etch_default, different_bootstrap), m.BoardTechnology())
        # A native read cannot invent defaults for additional or unknown layers.
        custom = m.BoardTechnology(layers=(m.Layer("L3", width=D(0)),))
        self.assertEqual(technology_state(custom, different_bootstrap), custom)
