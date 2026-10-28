"""Board source descriptors derived from the same typed records as the decoder."""

from dataclasses import MISSING, fields

from plaineda.board import model as m
from plaineda.board._codec import encode
from plaineda.core.document import Table
from plaineda.core.source_reference import Contract, Field


def _fields(kind: type) -> tuple[Field, ...]:
    result: list[Field] = []
    for member in fields(kind):
        default = member.default
        if default is MISSING and member.default_factory is not MISSING:
            default = member.default_factory()
        result.append(
            Field(
                member.name,
                "value",
                default is MISSING,
                default=encode(default) if default is not MISSING and default is not None else None,
                policy=(
                    "TOP/BOTTOM bootstrap plus explicit additions/overrides"
                    if kind is m.BoardTechnology and member.name == "layers"
                    else "PRIMARY ordered TOP/BOTTOM unless explicitly overridden"
                    if kind is m.BoardTechnology and member.name == "stackups"
                    else "unspecified if absent"
                    if default is None
                    else "deterministic"
                ),
            )
        )
    return tuple(result)


ROOT_FIELDS = (
    Field("schema", "string", True),
    Field("id", "string", True, key="referenced"),
    Field("name", "string", True),
    Field("units", "string", True),
    Field("accuracy", "integer", True),
    *(
        Field(
            name,
            "table",
            items=f"plaineda/board-{name}/1",
            relationships=("inline", "file", "ref", "compose"),
        )
        for name in m.SECTIONS
    ),
    Field(
        "footprints",
        "array",
        default=(),
        items="plaineda/footprint/1",
        relationships=("inline", "file", "ref"),
    ),
    Field(
        "padstacks",
        "array",
        default=(),
        items="plaineda/footprint-padstack/1",
        relationships=("inline", "file", "ref"),
    ),
    Field(
        "module_definitions",
        "array",
        default=(),
        items="plaineda/board-module/1",
        relationships=("inline", "file", "ref"),
    ),
    Field(
        "via_structure_definitions",
        "array",
        default=(),
        items="plaineda/board-via-structure/1",
        relationships=("inline", "file", "ref"),
    ),
    Field("attachments", "array", default=(), items="Attachment"),
)

CONTRACTS = (
    Contract("board", m.SCHEMA, ROOT_FIELDS, "reference/board-sources.adoc"),
    *(
        Contract(
            name,
            f"plaineda/board-{name}/1",
            (Field("schema", "string", True), *_fields(kind)),
            "reference/board-sources.adoc",
            natural_key="",
        )
        for name, kind in m.SECTIONS.items()
    ),
    Contract(
        "module",
        "plaineda/board-module/1",
        (Field("schema", "string", True), *_fields(m.ModuleDefinition)),
        "reference/board-sources.adoc",
    ),
    Contract(
        "via-structure",
        "plaineda/board-via-structure/1",
        (Field("schema", "string", True), *_fields(m.ViaStructureDefinition)),
        "reference/board-sources.adoc",
    ),
)

# Empty sections are valid; the documented bootstrap belongs to the Board model.
EMPTY = Table()
