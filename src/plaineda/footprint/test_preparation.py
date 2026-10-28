"""Explicit test-preparation preferences, with portable padstack selections."""

from __future__ import annotations

from dataclasses import dataclass, fields
from decimal import Decimal

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, freeze, table, text
from plaineda.core.values import EntityId, integer, number
from plaineda.footprint.contacts import THROUGH_USAGES, Padstack, PadstackRef, padstack_registry


def _boolean(source: Table, name: str) -> bool | None:
    value = source.get(name)
    if value is not None and type(value) is not bool:
        raise PlainEDAError(
            "INVALID_BOOLEAN",
            "Use true or false for a Boolean field.",
            "test_preparation." + name,
            "Replace the value with true or false, or omit the field to use its default.",
        )
    return value


def _number(source: Table, name: str) -> Decimal | None:
    value = source.get(name)
    return number(value) if value is not None else None


def _text(source: Table, name: str) -> str | None:
    value = source.get(name)
    return text(value) if value is not None else None


def _document(value: Displacement | TestGrid | TestLabels) -> Table:
    return table(
        freeze(
            {
                field.name: item
                for field in fields(value)
                if (item := getattr(value, field.name)) is not None
            }
        )
    )


@dataclass(frozen=True)
class PadstackChoice:
    """An empty selection clears the preference; an absent choice inherits it."""

    id: EntityId | PadstackRef | None = None

    def __post_init__(self) -> None:
        if self.id is not None:
            object.__setattr__(self, "id", PadstackRef(self.id.value))

    @classmethod
    def read(cls, value: str) -> PadstackChoice:
        return cls(PadstackRef(value) if value else None)

    def document(self) -> str:
        return self.id.value if self.id is not None else ""


@dataclass(frozen=True)
class Displacement:
    minimum: Decimal | None = None
    maximum: Decimal | None = None

    def __post_init__(self) -> None:
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise PlainEDAError(
                "INVALID_TEST_DISPLACEMENT",
                "Test displacement minimum exceeds maximum.",
                "test_preparation.displacement",
            )

    @classmethod
    def read(cls, source: Table) -> Displacement:
        return cls(_number(source, "minimum"), _number(source, "maximum"))

    def document(self) -> Table:
        return _document(self)


@dataclass(frozen=True)
class TestGrid:
    x_spacing: Decimal | None = None
    y_spacing: Decimal | None = None

    @classmethod
    def read(cls, source: Table) -> TestGrid:
        return cls(_number(source, "x_spacing"), _number(source, "y_spacing"))

    def document(self) -> Table:
        return _document(self)


@dataclass(frozen=True)
class TestLabels:
    alphabetical: bool | None = None
    visible: bool | None = None
    offset_x: Decimal | None = None
    offset_y: Decimal | None = None
    rotation: int | None = None

    @classmethod
    def read(cls, source: Table) -> TestLabels:
        rotation = source.get("rotation")
        return cls(
            _boolean(source, "alphabetical"),
            _boolean(source, "visible"),
            _number(source, "offset_x"),
            _number(source, "offset_y"),
            integer(rotation) if rotation is not None else None,
        )

    def document(self) -> Table:
        return _document(self)


@dataclass(frozen=True)
class TestProbes:
    pad_type: str | None = None
    minimum_size: Decimal | None = None
    padstack: PadstackChoice | None = None
    via: PadstackChoice | None = None

    @classmethod
    def read(cls, source: Table) -> TestProbes:
        padstack, via = source.get("padstack"), source.get("via")
        return cls(
            _text(source, "pad_type"),
            _number(source, "minimum_size"),
            PadstackChoice.read(text(padstack)) if padstack is not None else None,
            PadstackChoice.read(text(via)) if via is not None else None,
        )

    def document(self) -> Table:
        result = Table()
        for name, value in (("pad_type", self.pad_type), ("minimum_size", self.minimum_size)):
            if value is not None:
                result = result.with_field(name, value)
        for name, choice in (("padstack", self.padstack), ("via", self.via)):
            if choice is not None:
                result = result.with_field(name, choice.document())
        return result

    def validate_context(self, padstacks: tuple[Padstack, ...]) -> None:
        recipes = padstack_registry(padstacks)
        for name, choice in (("padstack", self.padstack), ("via", self.via)):
            if choice is None or choice.id is None:
                continue
            recipe = recipes.get(choice.id.value)
            location = "test_preparation.probes." + name
            if recipe is None:
                raise PlainEDAError(
                    "PADSTACK_REFERENCE_UNRESOLVED",
                    "The selected test padstack is missing.",
                    location,
                )
            if name == "via" and recipe.usage not in THROUGH_USAGES:
                raise PlainEDAError(
                    "INVALID_TEST_PADSTACK",
                    "Test padstack usage conflicts with its selection.",
                    location,
                )


@dataclass(frozen=True)
class TestPreparation:
    side: str | None = None
    method: str | None = None
    pin_type: str | None = None
    allow_under_components: bool | None = None
    auto_insert: bool | None = None
    bare_board: bool | None = None
    direct_test: bool | None = None
    incremental: bool | None = None
    replace_vias: bool | None = None
    unused_pins: bool | None = None
    minimum_spacing: Decimal | None = None
    displacement: Displacement | None = None
    grid: TestGrid | None = None
    probes: TestProbes | None = None
    labels: TestLabels | None = None

    @classmethod
    def read(cls, source: Table) -> TestPreparation:
        displacement, grid = source.get("displacement"), source.get("grid")
        probes, labels = source.get("probes"), source.get("labels")
        return cls(
            _text(source, "side"),
            _text(source, "method"),
            _text(source, "pin_type"),
            _boolean(source, "allow_under_components"),
            _boolean(source, "auto_insert"),
            _boolean(source, "bare_board"),
            _boolean(source, "direct_test"),
            _boolean(source, "incremental"),
            _boolean(source, "replace_vias"),
            _boolean(source, "unused_pins"),
            _number(source, "minimum_spacing"),
            Displacement.read(table(displacement)) if displacement is not None else None,
            TestGrid.read(table(grid)) if grid is not None else None,
            TestProbes.read(table(probes)) if probes is not None else None,
            TestLabels.read(table(labels)) if labels is not None else None,
        )

    def document(self) -> Table:
        result = table(
            freeze(
                {
                    name: value
                    for name, value in (
                        ("side", self.side),
                        ("method", self.method),
                        ("pin_type", self.pin_type),
                        ("allow_under_components", self.allow_under_components),
                        ("auto_insert", self.auto_insert),
                        ("bare_board", self.bare_board),
                        ("direct_test", self.direct_test),
                        ("incremental", self.incremental),
                        ("replace_vias", self.replace_vias),
                        ("unused_pins", self.unused_pins),
                        ("minimum_spacing", self.minimum_spacing),
                    )
                    if value is not None
                }
            )
        )
        for name, value in (
            ("displacement", self.displacement),
            ("grid", self.grid),
            ("probes", self.probes),
            ("labels", self.labels),
        ):
            if value is not None:
                result = result.with_field(name, value.document())
        return result
