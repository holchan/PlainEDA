"""Public Schematic source fields and defaults used by decoding and reference."""

from plaineda.core.document import Table
from plaineda.core.source_reference import Contract, Field
from plaineda.symbol.contracts import SYMBOL

PAGE = Contract(
    "page",
    "plaineda/schematic-page/1",
    (
        Field("schema", "string", True),
        Field("id", "string", True, key="referenced"),
        Field("name", "string", True, key="natural"),
        *(
            Field(name, "array", default=(), items=item)
            for name, item in (
                ("instances", "Instance"),
                ("wires", "Wire"),
                ("connections", "Connection"),
                ("graphics", "Graphic"),
                ("labels", "Label"),
                ("bus_entries", "BusEntry"),
                ("images", "Image"),
            )
        ),
        Field("settings", "table", default=Table(), items="PageSettings"),
        Field("properties", "table", default=Table(), items="Properties"),
        Field(
            "symbols",
            "array",
            default=(),
            items=SYMBOL.schema,
            relationships=("inline", "file", "ref"),
        ),
    ),
    "reference/capture-sources.adoc",
)

SCHEMATIC = Contract(
    "schematic",
    "plaineda/schematic/1",
    (
        Field("schema", "string", True),
        Field("id", "string", True, key="natural"),
        Field("name", "string", True, key="natural"),
        Field(
            "pages",
            "array",
            True,
            items=PAGE.schema,
            relationships=("inline", "file", "ref", "compose"),
        ),
        Field(
            "symbols",
            "array",
            default=(),
            items=SYMBOL.schema,
            relationships=("inline", "file", "ref"),
        ),
        Field("root", "string", default="main"),
        Field("defaults", "table", default=Table(), items="SchematicDefaults"),
        Field("properties", "table", default=Table(), items="Properties"),
        Field("occurrence_overrides", "array", default=(), items="OccurrenceOverride"),
        Field(
            "scenes",
            "array",
            default=(),
            policy="derive one root scene from declared pages",
            items="Scene",
        ),
    ),
    "reference/capture-sources.adoc",
)

CONTRACTS = (SCHEMATIC, PAGE)
