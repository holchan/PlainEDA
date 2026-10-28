"""Group fillet and taper preferences as explicit, sparse source values."""

from __future__ import annotations

from dataclasses import dataclass, fields
from decimal import Decimal

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, freeze, table
from plaineda.core.values import integer, number


def _boolean(source: Table, name: str) -> bool | None:
    value = source.get(name)
    if value is not None and type(value) is not bool:
        raise PlainEDAError(
            "INVALID_BOOLEAN",
            "Use true or false for a Boolean field.",
            "fillets." + name,
            "Replace the value with true or false, or omit the field to use its default.",
        )
    return value


def _number(source: Table, name: str) -> Decimal | None:
    value = source.get(name)
    return number(value) if value is not None else None


def _integer(source: Table, name: str) -> int | None:
    value = source.get(name)
    return integer(value) if value is not None else None


def _document(value: FilletContact | FilletPad | Taper) -> Table:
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
class FilletContact:
    enabled: bool | None = None
    desired_angle: int | None = None
    maximum_angle: int | None = None
    maximum_offset: Decimal | None = None
    minimum_line_width: Decimal | None = None
    maximum_line_width: Decimal | None = None
    minimum_arc_offset: Decimal | None = None
    maximum_arc_offset: Decimal | None = None

    def __post_init__(self) -> None:
        for low, high in (
            (self.minimum_line_width, self.maximum_line_width),
            (self.minimum_arc_offset, self.maximum_arc_offset),
        ):
            if low is not None and high is not None and low > high:
                raise PlainEDAError("INVALID_FILLET_RANGE", "Fillet minimum exceeds maximum.")

    @classmethod
    def read(cls, source: Table) -> FilletContact:
        return cls(
            _boolean(source, "enabled"),
            _integer(source, "desired_angle"),
            _integer(source, "maximum_angle"),
            _number(source, "maximum_offset"),
            _number(source, "minimum_line_width"),
            _number(source, "maximum_line_width"),
            _number(source, "minimum_arc_offset"),
            _number(source, "maximum_arc_offset"),
        )

    def document(self) -> Table:
        return _document(self)


@dataclass(frozen=True)
class FilletPad:
    enabled: bool | None = None
    minimum_size: Decimal | None = None

    @classmethod
    def read(cls, source: Table) -> FilletPad:
        return cls(_boolean(source, "enabled"), _number(source, "minimum_size"))

    def document(self) -> Table:
        return _document(self)


@dataclass(frozen=True)
class FilletPads:
    round: FilletPad | None = None
    square: FilletPad | None = None
    rectangular: FilletPad | None = None
    oblong: FilletPad | None = None
    octagonal: FilletPad | None = None
    custom_shape: bool | None = None

    @classmethod
    def read(cls, source: Table) -> FilletPads:
        def pad(name: str) -> FilletPad | None:
            value = source.get(name)
            return FilletPad.read(table(value)) if value is not None else None

        return cls(
            pad("round"),
            pad("square"),
            pad("rectangular"),
            pad("oblong"),
            pad("octagonal"),
            _boolean(source, "custom_shape"),
        )

    def document(self) -> Table:
        result = Table()
        for name, value in (
            ("round", self.round),
            ("square", self.square),
            ("rectangular", self.rectangular),
            ("oblong", self.oblong),
            ("octagonal", self.octagonal),
        ):
            if value is not None:
                result = result.with_field(name, value.document())
        if self.custom_shape is not None:
            result = result.with_field("custom_shape", self.custom_shape)
        return result


@dataclass(frozen=True)
class Taper:
    enabled: bool | None = None
    angle: int | None = None
    maximum_offset: Decimal | None = None

    @classmethod
    def read(cls, source: Table) -> Taper:
        return cls(
            _boolean(source, "enabled"),
            _integer(source, "angle"),
            _number(source, "maximum_offset"),
        )

    def document(self) -> Table:
        return _document(self)


@dataclass(frozen=True)
class Fillets:
    dynamic: bool | None = None
    allow_drcs: bool | None = None
    curved: bool | None = None
    unused_nets: bool | None = None
    bond_fingers: bool | None = None
    undrilled_pads: bool | None = None
    pins: FilletContact | None = None
    vias: FilletContact | None = None
    junctions: FilletContact | None = None
    pads: FilletPads | None = None
    taper: Taper | None = None

    @classmethod
    def read(cls, source: Table) -> Fillets:
        def contact(name: str) -> FilletContact | None:
            value = source.get(name)
            return FilletContact.read(table(value)) if value is not None else None

        pads, taper = source.get("pads"), source.get("taper")
        return cls(
            _boolean(source, "dynamic"),
            _boolean(source, "allow_drcs"),
            _boolean(source, "curved"),
            _boolean(source, "unused_nets"),
            _boolean(source, "bond_fingers"),
            _boolean(source, "undrilled_pads"),
            contact("pins"),
            contact("vias"),
            contact("junctions"),
            FilletPads.read(table(pads)) if pads is not None else None,
            Taper.read(table(taper)) if taper is not None else None,
        )

    def document(self) -> Table:
        result = table(
            freeze(
                {
                    name: value
                    for name, value in (
                        ("dynamic", self.dynamic),
                        ("allow_drcs", self.allow_drcs),
                        ("curved", self.curved),
                        ("unused_nets", self.unused_nets),
                        ("bond_fingers", self.bond_fingers),
                        ("undrilled_pads", self.undrilled_pads),
                    )
                    if value is not None
                }
            )
        )
        for name, value in (
            ("pins", self.pins),
            ("vias", self.vias),
            ("junctions", self.junctions),
            ("pads", self.pads),
            ("taper", self.taper),
        ):
            if value is not None:
                result = result.with_field(name, value.document())
        return result
