"""Test helper to check absence of retired PLAINEDA_ENTITY_ID and metadata attachments."""

from plaineda.native.allegro.observation import NativeObject

IDENTITY_PROPERTY = "PLAINEDA_ENTITY_ID"


def entity_identity(item: NativeObject | None) -> str:
    if item is None or item.properties is None:
        return ""
    if not isinstance(item.properties, tuple):
        return ""
    for pair in item.properties:
        if (
            isinstance(pair, tuple)
            and len(pair) == 2
            and isinstance(pair[0], str)
            and pair[0].upper() == IDENTITY_PROPERTY
        ):
            return str(pair[1])
    return ""


def read_metadata(observed: object = None) -> None:
    """Retired PLAINEDA_STATE_V1 attachment reader always returns None."""
    return None
