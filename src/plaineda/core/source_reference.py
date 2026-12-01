"""Small source contracts shared by typed boundaries and machine/human reference."""

from collections.abc import Callable
from dataclasses import dataclass

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, freeze, table


@dataclass(frozen=True)
class ReferenceRequest:
    schema: str | None = None
    blank: str | None = None
    format: str | None = None

    def __post_init__(self) -> None:
        if self.schema is not None and self.blank is not None:
            raise PlainEDAError(
                "INVALID_REFERENCE_REQUEST", "Select a structure or a blank source."
            )
        if self.format is not None and (
            self.schema is None or self.format not in {"typed", "json-schema"}
        ):
            raise PlainEDAError(
                "INVALID_REFERENCE_REQUEST", "Select --schema with --format typed or json-schema."
            )


type ReferenceProvider = Callable[[ReferenceRequest], Table]


def source_tag(document: Table) -> str:
    """Read the authored tag from a source descriptor or an existing JSON Schema."""
    tag = document.get("schema")
    if isinstance(tag, str):
        return tag
    properties = document.get("properties")
    selected = properties.get("schema") if isinstance(properties, Table) else None
    constant = selected.get("const") if isinstance(selected, Table) else None
    return constant if isinstance(constant, str) else ""


@dataclass(frozen=True)
class Field:
    name: str
    kind: str
    required: bool = False
    default: Value | None = None
    policy: str = "deterministic"
    items: str = ""
    relationships: tuple[str, ...] = ()
    choices: Callable[[], tuple[str, ...]] | None = None
    structure: Table | None = None
    key: str = ""

    def document(self) -> Table:
        result = table(
            freeze(
                {
                    "name": self.name,
                    "kind": self.kind,
                    "required": self.required,
                    "default_policy": "required" if self.required else self.policy,
                }
            )
        )
        for key, value in (
            ("default", self.default),
            ("items", self.items or None),
            ("relationships", self.relationships or None),
            ("choices", self.choices() if self.choices is not None else None),
            ("type", self.structure),
            ("key", self.key or None),
        ):
            result = result.with_field(key, value)
        return result


@dataclass(frozen=True)
class Contract:
    section: str
    schema: str
    fields: tuple[Field, ...]
    reference: str
    natural_key: str = "id"

    def __post_init__(self) -> None:
        if len({field.name for field in self.fields}) != len(self.fields):
            raise PlainEDAError(
                "DUPLICATE_SOURCE_FIELD", "A contract repeats a field.", self.schema
            )

    def check_fields(self, document: Table) -> None:
        extra = {key for key, _ in document.entries} - {field.name for field in self.fields}
        if extra:
            raise PlainEDAError("UNKNOWN_AUTHORED_FIELD", ", ".join(sorted(extra)))

    def default(self, name: str) -> Value:
        for field in self.fields:
            if field.name == name and not field.required and field.default is not None:
                return field.default
        raise PlainEDAError(
            "SOURCE_CONTRACT_DEFAULT", "No deterministic default is declared.", name
        )

    def document(self) -> Table:
        return table(
            freeze(
                {
                    "format": "plaineda/source-reference/1",
                    "section": self.section,
                    "schema": self.schema,
                    "natural_key": self.natural_key,
                    "reference": self.reference,
                    "fields": tuple(field.document() for field in self.fields),
                    "semantic_validation": (
                        "Typed decoder and resolved source closure; "
                        "this descriptor is not a complete semantic validator."
                    ),
                }
            )
        )
