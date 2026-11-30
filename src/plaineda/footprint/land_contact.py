"""Exact contact of placed, plain SMD lands on a Footprint's own grid."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from itertools import combinations

from plaineda.core.diagnostics import PlainEDAError
from plaineda.footprint.contacts import (
    PadContext,
    pad_slots,
    padstack_registry,
    pin_padstack,
)
from plaineda.footprint.sources import Sources


@dataclass(frozen=True)
class _Land:
    layer: str
    disk: bool
    x: Fraction
    y: Fraction
    half_width: Fraction
    half_height: Fraction


def _lands(sources: Sources, numbers: set[str]) -> dict[str, _Land]:
    registry = padstack_registry(sources.padstacks)
    conductors = tuple(
        layer.name for layer in sources.technology.stackup if layer.kind in {"CONDUCTOR", "PLANE"}
    ) or ("TOP", "BOTTOM")
    context = PadContext(conductors)
    result: dict[str, _Land] = {}
    for pin in sources.pins:
        rotation = Fraction(pin.rotation)
        if pin.kind != "NUMBERED" or pin.number not in numbers or pin.mirrored or rotation % 90:
            continue
        recipe = pin_padstack(pin.padstack.value, registry)
        if recipe is None or recipe.usage != "SMD" or recipe.drill.kind != "NONE":
            continue
        regular = tuple(
            (layer, pad)
            for layer, category, pad in pad_slots(recipe, context)
            if layer in conductors and category == "REGULAR" and pad is not None
        )
        if len(regular) != 1:
            continue
        layer, pad = regular[0]
        if layer not in {"TOP", "BOTTOM"} or pad.flash is not None:
            continue
        if pad.shape not in {"CIRCLE", "SQUARE", "RECTANGLE"}:
            continue
        x, y = Fraction(pad.offset.x), Fraction(pad.offset.y)
        width, height = Fraction(pad.width), Fraction(pad.height)
        turns = int(rotation / 90) % 4
        for _ in range(turns):
            x, y = -y, x
            width, height = height, width
        result[pin.number] = _Land(
            layer,
            pad.shape == "CIRCLE",
            Fraction(pin.position.x) + x,
            Fraction(pin.position.y) + y,
            width / 2,
            height / 2,
        )
    return result


def _touches(first: _Land, second: _Land) -> bool:
    dx, dy = abs(first.x - second.x), abs(first.y - second.y)
    if first.disk and second.disk:
        return dx * dx + dy * dy <= (first.half_width + second.half_width) ** 2
    if not first.disk and not second.disk:
        return dx <= first.half_width + second.half_width and dy <= (
            first.half_height + second.half_height
        )
    disk, rectangle = (first, second) if first.disk else (second, first)
    corner_x = max(abs(disk.x - rectangle.x) - rectangle.half_width, Fraction(0))
    corner_y = max(abs(disk.y - rectangle.y) - rectangle.half_height, Fraction(0))
    return corner_x * corner_x + corner_y * corner_y <= disk.half_width**2


def check_land_separation(original: Sources, emitted: Sources) -> None:
    """Refuse newly touching covered lands on distinct declared nets before publication."""
    nets = {
        member.pin.number: member.net.name
        for member in original.net_members.members
        if member.pin.kind == "NUMBERED"
    }
    if len(set(nets.values())) < 2:
        return
    before, after = _lands(original, set(nets)), _lands(emitted, set(nets))
    for first, second in combinations(sorted(nets.keys() & before.keys() & after.keys()), 2):
        if nets[first] == nets[second]:
            continue
        old_first, old_second = before[first], before[second]
        new_first, new_second = after[first], after[second]
        if old_first.layer != old_second.layer or new_first.layer != new_second.layer:
            continue
        if not _touches(old_first, old_second) and _touches(new_first, new_second):
            raise PlainEDAError(
                "FOOTPRINT_UNIT_CONVERSION_PAD_COLLISION",
                f"Pin '{first}' (net '{nets[first]}') and pin '{second}' "
                f"(net '{nets[second]}') acquire copper contact on {new_first.layer}.",
                f"pins[number={first}], pins[number={second}]",
                "Choose a finer target grid to retain the source land clearance.",
            )
