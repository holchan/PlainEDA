"""Join explicit assignments from their shared-model semantic owners."""

from decimal import Decimal

from plaineda.core.diagnostics import PlainEDAError
from plaineda.footprint.contacts import Padstack, padstack_targets
from plaineda.footprint.package import Footprint
from plaineda.footprint.parameters import TextBlock
from plaineda.footprint.properties import Assignment
from plaineda.footprint.technology import Technology
from plaineda.footprint.text import Text, resolve_text_target_ids
from plaineda.native.allegro import parameter_properties
from plaineda.native.allegro.artwork_runtime import handle as artwork_handle


def assignments(footprint: Footprint) -> tuple[Assignment, ...]:
    technology = Technology.read(footprint.section("technology"))
    result = list(
        Assignment.read_all(
            padstack_targets(
                technology.targets(footprint.section("properties"), bind=True),
                tuple(Padstack.read(section.document) for section in footprint.padstacks),
                bind=True,
            )
        )
    )
    if any(
        item.target == "design" and item.property.upper() in parameter_properties.NAMES
        for item in result
    ):
        raise PlainEDAError(
            "PARAMETER_PROPERTY_OWNER", "Global shape controls belong in parameters.toml."
        )
    artworks = (
        *(art for _, art in footprint.artworks),
        *(master.artwork for master in footprint.masters),
    )
    artwork_ids = {artwork_handle(entity) for art in artworks for entity in art.entities}
    if any(item.target in artwork_ids for item in result):
        raise PlainEDAError(
            "ARTWORK_PROPERTY_OWNER", "Artwork assignments belong in the canonical artwork entity."
        )
    for layer in technology.stackup:
        if any(
            item.target == layer.id.value and item.property.upper() == "CONS_SUB_TYPE_ID"
            for item in result
        ):
            raise PlainEDAError(
                "TECHNOLOGY_PROPERTY_OWNER", "Layer constraints belong in technology.toml."
            )
        if layer.constraint is not None:
            result.append(Assignment(layer.id.value, "CONS_SUB_TYPE_ID", layer.constraint))
    for art in artworks:
        for entity in art.entities:
            for name, value in entity.properties.entries:
                if not isinstance(value, str | int | Decimal | bool):
                    raise PlainEDAError(
                        "INVALID_PROPERTY_VALUE", "Artwork properties require scalar values."
                    )
                if name.upper().startswith("PLAINEDA_"):
                    raise PlainEDAError(
                        "PROPERTY_NAME_CONFLICT", "Owned metadata cannot be assigned here."
                    )
                result.append(Assignment(artwork_handle(entity), name, value))
    texts = Text.read_all(footprint.section("text"))
    block_numbers = {
        block.id: block.index + 1
        for block in TextBlock.read_all(footprint.section("parameters"))
    }
    return tuple(
        Assignment(identity, item.property, item.value)
        for item in result
        for identity in resolve_text_target_ids(item.target, texts, block_numbers)
    )
