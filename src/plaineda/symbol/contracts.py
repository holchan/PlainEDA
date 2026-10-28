"""Public Symbol source fields and defaults used by decoding and reference."""

from plaineda.core.document import Table
from plaineda.core.source_reference import Contract, Field


def roles() -> tuple[str, ...]:
    from plaineda.symbol.model import Role

    return tuple(str(role) for role in Role)


LEGACY_UNIT = Contract(
    "unit",
    "plaineda/symbol-unit/1",
    (
        Field("schema", "string", True),
        Field("id", "string", True, key="referenced"),
        Field("views", "array", True, items="View"),
    ),
    "reference/capture-sources.adoc",
)

UNIT = Contract(
    "unit",
    "plaineda/symbol-unit/1",
    (
        Field("schema", "string", True),
        Field("id", "string", True, key="referenced"),
        Field("convert", "boolean", default=False),
        Field("views", "array", policy="legacy combined input", items="View"),
        Field("pins", "array", default=(), items="Pin"),
        Field("graphics", "array", default=(), items="Graphic"),
        Field("labels", "array", default=(), items="Label"),
        Field("images", "array", default=(), items="Image"),
        Field("groups", "array", default=(), items="GraphicGroup"),
        Field("properties", "table", default=Table(), items="Properties"),
        Field("displays", "array", default=(), items="Display"),
        Field("color", "integer", default=48),
        Field("bounds", "array", default=((0, 0), (0, 0)), items="point"),
        Field("numbers_visible", "boolean", default=True),
        Field("names_visible", "boolean", default=True),
        Field("names_rotated", "boolean", default=True),
        Field("value", "string", default=""),
        Field("reference", "string", default="U"),
        Field("contents", "string", default=""),
        Field("contents_library", "string", default=""),
        Field("contents_type", "integer", default=5),
    ),
    "reference/capture-sources.adoc",
)

SYMBOL = Contract(
    "symbol",
    "plaineda/symbol/1",
    (
        Field("schema", "string", True),
        Field("id", "string", True, key="referenced"),
        Field("name", "string", True, key="natural"),
        Field(
            "units",
            "array",
            True,
            items=UNIT.schema,
            relationships=("inline", "file", "ref", "compose"),
        ),
        Field("role", "string", default="normal", choices=roles),
        Field("reference", "string", default="U"),
        Field("footprint", "string", default=""),
        Field("footprint_library", "string", default=""),
        Field("homogeneous", "boolean", default=True),
        Field("numbering", "integer", default=2),
        Field("aliases", "array", default=(), items="string"),
        Field("properties", "table", default=Table(), items="Properties"),
        Field("mappings", "array", default=(), items="PhysicalMapping"),
    ),
    "reference/capture-sources.adoc",
)

COLLECTION = Contract(
    "collection",
    "plaineda/collection/1",
    (
        Field("schema", "string", True),
        Field("domain", "string", True),
        Field(
            "symbols", "array", True, items=SYMBOL.schema, relationships=("inline", "file", "ref")
        ),
        Field("defaults", "table", default=Table(), items="SymbolDefaults"),
    ),
    "reference/capture-sources.adoc",
    natural_key="",
)

CONTRACTS = (SYMBOL, UNIT, COLLECTION)
