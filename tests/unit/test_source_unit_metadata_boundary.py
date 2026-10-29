"""Adversarial source boundaries for unit and native-shadow metadata."""

from __future__ import annotations

import unittest
from collections.abc import Callable, Iterator
from dataclasses import replace
from decimal import Decimal

from plaineda.board import model as board_model
from plaineda.board import source as board_source
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, freeze, sequence, table
from plaineda.core.values import EntityId, Units
from plaineda.footprint.package import blank as blank_footprint_document
from plaineda.footprint.schema import validate as validate_footprint_document
from plaineda.footprint.sources import Sources
from plaineda.schematic.model import blank as blank_schematic
from plaineda.schematic.model import data as schematic_data
from plaineda.schematic.model import from_data as schematic_from_data
from plaineda.symbol.model import Unit, View
from plaineda.symbol.model import blank as blank_symbol
from plaineda.symbol.model import data as symbol_data
from plaineda.symbol.model import from_data as symbol_from_data

FORBIDDEN_SOURCE_FIELDS = (
    "native",
    "original_units",
    "original_accuracy",
    "native_accuracy",
)


def nested_keys(value: Value) -> Iterator[str]:
    if isinstance(value, Table):
        for key, child in value.entries:
            yield key
            yield from nested_keys(child)
    elif isinstance(value, tuple):
        for child in value:
            yield from nested_keys(child)


class SourceUnitMetadataBoundaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.footprint_root = table(
            freeze(
                {
                    "schema": "plaineda/footprint/1",
                    "id": "footprint:metadata-test",
                    "name": "Metadata test",
                    "requires": {"allegro_profile": "25.1-2025-s010"},
                    "domains": {"design": "design.toml"},
                }
            )
        )
        self.footprint_design = blank_footprint_document("design")

        self.board_root = board_source.blank()
        self.board_technology = board_source.section_data(
            "technology",
            board_model.BoardTechnology(layers=(board_model.Layer("SIGNAL1"),)),
        )
        self.board_with_technology = self.board_root.with_field("technology", self.board_technology)

        self.symbol = replace(
            blank_symbol("Metadata test"),
            units=(Unit("1", (View("normal"),)),),
        )
        self.symbol_root = symbol_data(self.symbol)
        self.symbol_unit = table(sequence(self.symbol_root.require("units"))[0])

        self.schematic = blank_schematic("Metadata test")
        self.schematic_root = schematic_data(self.schematic)
        self.schematic_page = table(sequence(self.schematic_root.require("pages"))[0])

    def test_valid_domain_roots_and_nested_documents_are_accepted_before_mutation(self) -> None:
        validate_footprint_document(self.footprint_root)
        validate_footprint_document(self.footprint_design)
        board_source.from_data(self.board_root)
        board_source.from_data(self.board_with_technology)
        symbol_from_data(self.symbol_root)
        schematic_from_data(self.schematic_root)

    def test_forbidden_unit_shadow_fields_fail_at_each_source_root(self) -> None:
        roots: tuple[tuple[str, Table, Callable[[Table], object]], ...] = (
            ("Footprint", self.footprint_root, validate_footprint_document),
            ("Board", self.board_root, board_source.from_data),
            ("Symbol", self.symbol_root, symbol_from_data),
            ("Schematic", self.schematic_root, schematic_from_data),
        )
        for domain, document, decode in roots:
            decode(document)
            for field in FORBIDDEN_SOURCE_FIELDS:
                with self.subTest(domain=domain, field=field), self.assertRaises(PlainEDAError):
                    decode(document.with_field(field, "shadow"))

    def test_forbidden_unit_shadow_fields_fail_at_nested_typed_owners(self) -> None:
        footprint_extents = table(self.footprint_design.require("extents"))
        layers = tuple(table(row) for row in sequence(self.board_technology.require("layers")))
        for field in FORBIDDEN_SOURCE_FIELDS:
            with (
                self.subTest(domain="Footprint.design.extents", field=field),
                self.assertRaises(PlainEDAError),
            ):
                validate_footprint_document(
                    self.footprint_design.with_field(
                        "extents", footprint_extents.with_field(field, Decimal("1"))
                    )
                )

            with self.subTest(domain="Board.technology.layers[0]", field=field):
                changed_layer = layers[0].with_field(field, "shadow")
                changed_technology = self.board_technology.with_field("layers", (changed_layer,))
                with self.assertRaises(PlainEDAError):
                    board_source.from_data(
                        self.board_root.with_field("technology", changed_technology)
                    )

            with self.subTest(domain="Symbol.units[0]", field=field):
                changed_unit = self.symbol_unit.with_field(field, "shadow")
                units = sequence(self.symbol_root.require("units"))
                changed_root = self.symbol_root.with_field("units", (changed_unit, *units[1:]))
                with self.assertRaises(PlainEDAError):
                    symbol_from_data(changed_root)

            with self.subTest(domain="Schematic.pages[0]", field=field):
                changed_page = self.schematic_page.with_field(field, "shadow")
                pages = sequence(self.schematic_root.require("pages"))
                changed_root = self.schematic_root.with_field("pages", (changed_page, *pages[1:]))
                with self.assertRaises(PlainEDAError):
                    schematic_from_data(changed_root)

    def test_canonical_source_documents_never_emit_unit_shadow_fields(self) -> None:
        footprint_sources = Sources.empty(
            EntityId("footprint:metadata-test"), "Metadata test", Units("mm", 4)
        )
        board_value = board_source.from_data(self.board_with_technology)
        documents = [document for _, document in footprint_sources.documents()]
        documents.extend(
            (
                board_source.data(board_value),
                symbol_data(self.symbol),
                schematic_data(self.schematic),
            )
        )
        for document in documents:
            present = set(nested_keys(document)) & set(FORBIDDEN_SOURCE_FIELDS)
            self.assertFalse(
                present,
                f"Canonical source emitted forbidden structural fields: {present}",
            )
