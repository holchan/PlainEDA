"""Materialize typed text blocks through documented setters and check persistence."""

from __future__ import annotations

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units
from plaineda.footprint.parameters import TextBlock
from plaineda.native.allegro.contacts import coordinate, numeric
from plaineda.native.allegro.observation import Observation
from plaineda.native.allegro.skill import string


def plan(blocks: tuple[TextBlock, ...], units: Units) -> list[str]:
    lines: list[str] = []
    for block in blocks:
        index = block.index + 1
        lines.extend(
            [
                f"(while (lessp (axlDBGetTextBlockCount) {index})",
                "  (unless (axlDBTextBlockCreate 0 ?width 1.0 ?height 1.0 ?lineSpace 1.0 "
                '?charSpace 0.0 ?photoWidth 0.0) (error "TEXT_BLOCK_CREATION_FAILED")))',
                f"(setq pedaTextBlock (axlGetParam {string(f'paramTextBlock:{index}')}))",
                '(unless pedaTextBlock (error "TEXT_BLOCK_MISSING"))',
            ]
        )
        for field, value in (
            ("width", block.width),
            ("height", block.height),
            ("photoWidth", block.line_width),
            ("charSpace", block.character_spacing),
            ("lineSpace", block.line_spacing),
        ):
            lines.append(f"pedaTextBlock->{field} = {coordinate(value, units)}")
        lines.append('(unless (axlSetParam pedaTextBlock) (error "TEXT_BLOCK_WRITE_FAILED"))')
        label = string(block.name) if block.name else "nil"
        lines.append(
            f'(unless (axlDBTextBlockSetName {index} {label}) (error "TEXT_BLOCK_NAME_FAILED"))'
        )
    return lines


def verify(blocks: tuple[TextBlock, ...], units: Units, observation: Observation) -> None:
    parameters = dict(observation.parameters)
    for block in blocks:
        fields = parameters.get(f"paramTextBlock:{block.index + 1}")
        if fields is None:
            raise PlainEDAError(
                "NATIVE_TEXT_BLOCK_MISSING", "A required text block was lost.", block.id.value
            )
        name_key = f"text-block-name:paramTextBlock:{block.index + 1}"
        inventory = dict(observation.inventory)
        if block.name and name_key not in inventory:
            raise PlainEDAError("NATIVE_TEXT_BLOCK_NAME_UNOBSERVED", "Missing public name witness.")
        if (inventory.get(name_key) or "") != block.name:
            raise PlainEDAError(
                "NATIVE_TEXT_BLOCK_NAME_MISMATCH", "Text block name changed.", block.id.value
            )
        for field, expected in (
            ("width", block.width),
            ("height", block.height),
            ("photoWidth", block.line_width),
            ("charSpace", block.character_spacing),
            ("lineSpace", block.line_spacing),
        ):
            if numeric(fields.get(field), units) != expected:
                raise PlainEDAError(
                    "NATIVE_TEXT_BLOCK_MISMATCH",
                    "Persisted text dimensions differ.",
                    block.id.value,
                )
