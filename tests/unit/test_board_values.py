"""Native Board comparison uses observed defaults, never source-spelling history."""

import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.board.comparison import compare, technology_state
from plaineda.board.source import blank, from_data
from plaineda.board.unit_conversion import convert_footprint
from plaineda.footprint.sources import Sources
from tests.fixtures.board_real_components import real_component_region_board
from tests.support import temporary_directory


class BoardValueTests(unittest.TestCase):
    def test_valid_component_reassociation_to_another_embedded_master_is_semantic(self) -> None:
        with temporary_directory() as root:
            authored = real_component_region_board(root)
            component = next(
                item for item in authored.placement.components if item.refdes == "C1"
            )
            self.assertEqual(component.footprint, "SMC0402")
            masters = {item.id.value for item in authored.footprints}
            self.assertIn("SMC0402", masters)
            self.assertIn("R0402", masters)

            reassigned = replace(
                authored,
                placement=replace(
                    authored.placement,
                    components=tuple(
                        replace(item, footprint="R0402") if item.refdes == "C1" else item
                        for item in authored.placement.components
                    ),
                ),
            )

        changes = compare(authored, reassigned)
        self.assertEqual(len(changes), 1)
        self.assertTrue(changes[0].path.startswith("placement.components["))
        self.assertTrue(changes[0].path.endswith(".footprint"))
        self.assertEqual((changes[0].before, changes[0].after), ("SMC0402", "R0402"))

        reversed_changes = compare(reassigned, authored)
        self.assertEqual(len(reversed_changes), 1)
        self.assertEqual(reversed_changes[0].path, changes[0].path)
        self.assertEqual(
            (reversed_changes[0].before, reversed_changes[0].after),
            ("R0402", "SMC0402"),
        )

    def test_embedded_package_comparison_normalizes_units_but_keeps_geometry(self):
        with temporary_directory() as root:
            authored = real_component_region_board(root)
            converted_definitions = tuple(
                convert_footprint(definition, authored.units, source_only=True)[0]
                for definition in authored.footprints
            )
            converted = replace(authored, footprints=converted_definitions)
            self.assertEqual(compare(authored, converted), ())

            # Standalone Footprint drawing extents are not an owner in the Board
            # symdef; the native package bBox is derived from actual geometry.
            changed_extents = []
            for definition in authored.footprints:
                design = definition.footprint.section("design")
                extents = design.require("extents")
                design = design.with_field(
                    "extents", extents.with_field("max_x", extents.require("max_x") + 1)
                )
                footprint = replace(
                    definition.footprint,
                    sections=tuple(
                        replace(section, document=design)
                        if section.name == "design"
                        else section
                        for section in definition.footprint.sections
                    ),
                )
                changed_extents.append(replace(definition, footprint=footprint))
            self.assertEqual(
                compare(authored, replace(authored, footprints=tuple(changed_extents))), ()
            )

            # Real package geometry remains semantic and a deliberate mutation is
            # still detected after the projection into Board units.
            definition = authored.footprints[0]
            sources = Sources.resolved(definition.footprint)
            artwork = sources.artworks[0]
            entity = artwork.entities[0]
            geometry = entity.geometry
            first, *middle, last = geometry.segments
            changed_start = replace(first.start, x=first.start.x + D("0.1"))
            changed_first = replace(first, start=changed_start)
            changed_last = replace(last, end=changed_start)
            changed_geometry = replace(
                geometry,
                segments=(changed_first, *middle, changed_last),
            )
            changed_entity = replace(entity, geometry=changed_geometry)
            changed_artwork = artwork.with_entities(
                tuple(changed_entity if item is entity else item for item in artwork.entities)
            )
            changed_sources = replace(
                sources,
                artworks=tuple(
                    changed_artwork if item is artwork else item for item in sources.artworks
                ),
            )
            changed_footprint = changed_sources.write(
                root / "changed-package", root / "changed-state"
            )
            changed_definition = replace(definition, footprint=changed_footprint)
            changed_definitions = (changed_definition, *authored.footprints[1:])
            self.assertTrue(compare(authored, replace(authored, footprints=changed_definitions)))

    def test_net_pin_membership_order_is_ignored_but_membership_changes_are_detected(self):
        with temporary_directory() as root:
            board = real_component_region_board(root)
            reordered = replace(
                board,
                logical=replace(
                    board.logical,
                    nets=tuple(
                        replace(net, pins=tuple(reversed(net.pins)))
                        for net in board.logical.nets
                    ),
                ),
            )
            self.assertEqual(compare(board, reordered), ())

            reassigned = replace(
                board,
                logical=replace(
                    board.logical,
                    nets=(
                        replace(board.logical.nets[0], pins=("R1.1", "C1.2")),
                        replace(board.logical.nets[1], pins=("R1.2", "C1.1")),
                    ),
                ),
            )
            self.assertTrue(compare(board, reassigned))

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
