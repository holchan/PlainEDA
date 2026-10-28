"""Small deterministic sources shared by creation and the blank reference."""

from plaineda.core.document import Table
from plaineda.schematic.model import PAGE_SCHEMA, SCHEMA, from_data, page_from_data


def blank_page(identity: str = "main", name: str = "main") -> Table:
    document = Table((("id", identity), ("name", name), ("schema", PAGE_SCHEMA)))
    page_from_data(document)
    return document


def blank(identity: str = "schematic", name: str = "Schematic") -> Table:
    document = Table(
        (("id", identity), ("name", name), ("pages", (blank_page(),)), ("schema", SCHEMA))
    )
    from_data(document)
    return document
