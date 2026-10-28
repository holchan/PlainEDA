"""Read stable identity from a live native object's public property list."""

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId
from plaineda.native.allegro.observation import NativeObject

IDENTITY_PROPERTY = "PLAINEDA_ENTITY_ID"


def entity_identity(item: NativeObject) -> str:
    if item.properties is None:
        return ""
    if not isinstance(item.properties, tuple):
        raise PlainEDAError("INVALID_NATIVE_PROPERTIES", "Expected native property pairs.")
    identities: list[str] = []
    for pair in item.properties:
        if not isinstance(pair, tuple) or len(pair) != 2 or not isinstance(pair[0], str):
            raise PlainEDAError("INVALID_NATIVE_PROPERTIES", "Expected native property pairs.")
        if pair[0].upper() == IDENTITY_PROPERTY:
            if not isinstance(pair[1], str):
                raise PlainEDAError("INVALID_NATIVE_IDENTITY", "Native identity must be text.")
            identities.append(EntityId(pair[1]).value)
    if len(identities) > 1:
        raise PlainEDAError("INVALID_NATIVE_IDENTITY", "Duplicate native identity properties.")
    return identities[0] if identities else ""
