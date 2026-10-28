"""Explicit Allegro symbol families represented by the Footprint design owner."""

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, text
from plaineda.native.allegro.skill import string

FAMILIES = frozenset({"PACKAGE", "SHAPE", "FLASH", "MECHANICAL", "FORMAT"})


def selected(design: Table) -> str:
    value = text(design.require("design_type"))
    if value not in FAMILIES:
        raise PlainEDAError("NATIVE_TYPE_UNSUPPORTED", "Unknown Footprint symbol family.", value)
    return value


def plan(design: Table) -> tuple[str, ...]:
    value = selected(design)
    return (
        ()
        if value == "PACKAGE"
        else (f'(unless (axlSetSymbolType {string(value.lower())}) (error "SYMBOL_TYPE_FAILED"))',)
    )


def verify(design: Table, observed: tuple[str, str]) -> None:
    if observed != ("SYMBOL", selected(design)):
        raise PlainEDAError("NATIVE_TYPE_MISMATCH", "Reopened symbol family differs.")
