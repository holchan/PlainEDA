"""Read a bounded, immutable AP214 Part 21 reference graph without CAD healing."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from fractions import Fraction
from types import MappingProxyType
from typing import Literal

from plaineda.core.diagnostics import PlainEDAError

MAX_BYTES = 8 * 1024 * 1024
MAX_TOKENS = 1_000_000
MAX_ENTITIES = 50_000
MAX_REFERENCES = 500_000
MAX_DEPTH = 48
MAX_REFERENCE_DEPTH = 128
MAX_TOKEN_BYTES = 65_536

SUPPORTED_KINDS = frozenset(
    [
        "ADVANCED_BREP_SHAPE_REPRESENTATION",
        "ADVANCED_FACE",
        "APPLICATION_CONTEXT",
        "APPLICATION_PROTOCOL_DEFINITION",
        "AXIS2_PLACEMENT_3D",
        "CARTESIAN_POINT",
        "CLOSED_SHELL",
        "COLOUR_RGB",
        "CONVERSION_BASED_UNIT",
        "CURVE_STYLE",
        "DEFINITIONAL_REPRESENTATION",
        "DIMENSIONAL_EXPONENTS",
        "DIRECTION",
        "DRAUGHTING_PRE_DEFINED_CURVE_FONT",
        "EDGE_CURVE",
        "EDGE_LOOP",
        "FACE_BOUND",
        "FACE_OUTER_BOUND",
        "FACE_SURFACE",
        "FILL_AREA_STYLE",
        "FILL_AREA_STYLE_COLOUR",
        "GEOMETRIC_REPRESENTATION_CONTEXT",
        "GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT",
        "GLOBAL_UNIT_ASSIGNED_CONTEXT",
        "LENGTH_MEASURE_WITH_UNIT",
        "LENGTH_UNIT",
        "LINE",
        "MANIFOLD_SOLID_BREP",
        "MANIFOLD_SURFACE_SHAPE_REPRESENTATION",
        "MEASURE_WITH_UNIT",
        "MECHANICAL_DESIGN_GEOMETRIC_PRESENTATION_REPRESENTATION",
        "NAMED_UNIT",
        "ORIENTED_EDGE",
        "PARAMETRIC_REPRESENTATION_CONTEXT",
        "PCURVE",
        "PLANE",
        "PLANE_ANGLE_UNIT",
        "PRESENTATION_LAYER_ASSIGNMENT",
        "PRESENTATION_STYLE_ASSIGNMENT",
        "PRODUCT",
        "PRODUCT_CATEGORY",
        "PRODUCT_CATEGORY_RELATIONSHIP",
        "PRODUCT_CONTEXT",
        "PRODUCT_DEFINITION",
        "PRODUCT_DEFINITION_CONTEXT",
        "PRODUCT_DEFINITION_FORMATION",
        "PRODUCT_DEFINITION_FORMATION_WITH_SPECIFIED_SOURCE",
        "PRODUCT_DEFINITION_SHAPE",
        "PRODUCT_RELATED_PRODUCT_CATEGORY",
        "REPRESENTATION_CONTEXT",
        "SHAPE_DEFINITION_REPRESENTATION",
        "SHAPE_REPRESENTATION",
        "SHELL_BASED_SURFACE_MODEL",
        "SI_UNIT",
        "SOLID_ANGLE_UNIT",
        "STYLED_ITEM",
        "SURFACE_CURVE",
        "SURFACE_SIDE_STYLE",
        "SURFACE_STYLE_FILL_AREA",
        "SURFACE_STYLE_USAGE",
        "UNCERTAINTY_MEASURE_WITH_UNIT",
        "VECTOR",
        "VERTEX_POINT",
    ]
)
ROOT_KINDS = frozenset(
    [
        "APPLICATION_PROTOCOL_DEFINITION",
        "MECHANICAL_DESIGN_GEOMETRIC_PRESENTATION_REPRESENTATION",
        "PRODUCT_CATEGORY_RELATIONSHIP",
        "SHAPE_DEFINITION_REPRESENTATION",
        "PRESENTATION_LAYER_ASSIGNMENT",
        "PRESENTATION_STYLE_ASSIGNMENT",
        "PRODUCT_RELATED_PRODUCT_CATEGORY",
    ]
)


@dataclass(frozen=True)
class Reference:
    identifier: int


@dataclass(frozen=True)
class Enumeration:
    value: str


@dataclass(frozen=True)
class Special:
    value: Literal["$", "*"]


@dataclass(frozen=True)
class Typed:
    kind: str
    arguments: tuple[Value, ...]


type Value = str | Fraction | Reference | Enumeration | Special | Typed | tuple[Value, ...]
type Entity = Typed | tuple[Typed, ...]


@dataclass(frozen=True)
class Record:
    identifier: int
    value: Entity


@dataclass(frozen=True)
class Document:
    header: tuple[Typed, ...]
    records: tuple[Record, ...]
    sha256: str
    _index: Mapping[int, Entity] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "_index",
            MappingProxyType({record.identifier: record.value for record in self.records}),
        )

    def entity(self, reference: Reference) -> Entity:
        try:
            return self._index[reference.identifier]
        except KeyError as error:
            raise unsupported("A STEP reference has no declared entity.") from error

    def node(self, value: Value, *kinds: str) -> Typed:
        entity = self.entity(value) if isinstance(value, Reference) else value
        if not isinstance(entity, Typed) or (kinds and entity.kind not in kinds):
            raise unsupported("A STEP entity has an unsupported type or shape.")
        return entity

    def components(self, reference: Reference) -> Mapping[str, Typed]:
        entity = self.entity(reference)
        values = entity if isinstance(entity, tuple) else (entity,)
        result = {value.kind: value for value in values}
        if len(result) != len(values):
            raise unsupported("A STEP complex entity repeats a component.")
        return MappingProxyType(result)


def unsupported(message: str) -> PlainEDAError:
    return PlainEDAError("NATIVE_STEP_GEOMETRY_UNSUPPORTED", message)


TOKEN = re.compile(
    r"\s+|/\*[\s\S]*?\*/|'(?:''|[^'])*'|#[0-9]+|\.[A-Z_][A-Z_0-9]*\."
    r"|[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?|[A-Z_][A-Z0-9_]*|[(),;=$*]"
)
NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?\Z")


def _tokens(text: str) -> tuple[str, ...]:
    result: list[str] = []
    position = 0
    while position < len(text):
        match = TOKEN.match(text, position)
        if match is None:
            raise unsupported("STEP contains an unsupported token.")
        token = match.group()
        position = match.end()
        if len(token) > MAX_TOKEN_BYTES:
            raise unsupported("STEP token exceeds the supported size.")
        if token.isspace() or token.startswith("/*"):
            continue
        result.append(token)
        if len(result) > MAX_TOKENS:
            raise unsupported("STEP exceeds the supported token budget.")
    return tuple(result)


class _Reader:
    def __init__(self, tokens: tuple[str, ...]) -> None:
        self.tokens = tokens
        self.index = 0

    def peek(self) -> str:
        if self.index >= len(self.tokens):
            raise unsupported("STEP ends before its framed record is complete.")
        return self.tokens[self.index]

    def take(self, expected: str | None = None) -> str:
        value = self.peek()
        self.index += 1
        if expected is not None and value != expected:
            raise unsupported(f"STEP expected {expected!r}.")
        return value

    def arguments(self, depth: int) -> tuple[Value, ...]:
        if depth > MAX_DEPTH:
            raise unsupported("STEP nesting exceeds the supported depth.")
        self.take("(")
        result: list[Value] = []
        if self.peek() != ")":
            result.append(self.value(depth + 1))
            while self.peek() == ",":
                self.take(",")
                result.append(self.value(depth + 1))
        self.take(")")
        return tuple(result)

    def typed(self, depth: int = 0) -> Typed:
        kind = self.take()
        if re.fullmatch(r"[A-Z_][A-Z0-9_]*", kind) is None:
            raise unsupported("Invalid STEP entity name.")
        return Typed(kind, self.arguments(depth))

    def value(self, depth: int) -> Value:
        token = self.peek()
        if token == "(":
            return self.arguments(depth)
        if token.startswith("#"):
            self.take()
            if len(token) > 11 or not 0 < int(token[1:]) <= 1_000_000_000:
                raise unsupported("STEP entity identifier exceeds the supported range.")
            return Reference(int(token[1:]))
        if token.startswith("'"):
            self.take()
            return token[1:-1].replace("''", "'")
        if token in {"$", "*"}:
            self.take()
            return Special("$" if token == "$" else "*")
        if token.startswith(".") and token.endswith(".") and not NUMBER.fullmatch(token):
            self.take()
            return Enumeration(token)
        if NUMBER.fullmatch(token):
            self.take()
            exponent = re.search(r"[Ee]([+-]?\d+)\Z", token)
            if len(token) > 100 or (exponent and abs(int(exponent[1])) > 100):
                raise unsupported("STEP number exceeds the supported precision or exponent.")
            return Fraction(token)
        return self.typed(depth)


def references(value: Value) -> tuple[Reference, ...]:
    if isinstance(value, Reference):
        return (value,)
    if isinstance(value, Typed):
        return tuple(reference for item in value.arguments for reference in references(item))
    if isinstance(value, tuple):
        return tuple(reference for item in value for reference in references(item))
    return ()


def kinds(entity: Entity) -> tuple[str, ...]:
    return tuple(node.kind for node in entity) if isinstance(entity, tuple) else (entity.kind,)


def _strings(value: Value) -> bool:
    return isinstance(value, tuple) and bool(value) and all(isinstance(item, str) for item in value)


def _validate(document: Document) -> None:
    identifiers = {record.identifier for record in document.records}
    adjacency: dict[int, tuple[Reference, ...]] = {}
    total = 0
    for record in document.records:
        names = kinds(record.value)
        if len(set(names)) != len(names) or not set(names) <= SUPPORTED_KINDS:
            raise unsupported("STEP contains an unsupported or repeated entity component.")
        values = references(record.value)
        total += len(values)
        if total > MAX_REFERENCES or any(value.identifier not in identifiers for value in values):
            raise unsupported("STEP reference budget or declared membership is invalid.")
        adjacency[record.identifier] = values
    depths: dict[int, int] = {}
    visiting: set[int] = set()

    def visit(identifier: int, depth: int) -> int:
        if depth > MAX_REFERENCE_DEPTH or identifier in visiting:
            raise unsupported("STEP reference depth or cycle is outside the supported profile.")
        if identifier not in depths:
            visiting.add(identifier)
            depths[identifier] = 1 + max(
                (visit(value.identifier, depth + 1) for value in adjacency[identifier]), default=0
            )
            visiting.remove(identifier)
        if depth + depths[identifier] > MAX_REFERENCE_DEPTH:
            raise unsupported("STEP reference graph exceeds the supported depth.")
        return depths[identifier]

    for identifier in identifiers:
        visit(identifier, 0)


def read(raw: bytes) -> Document:
    """Read one complete ASCII AP214 document, with explicit resource budgets."""
    if not raw or len(raw) > MAX_BYTES:
        raise unsupported("STEP byte size is outside the supported budget.")
    try:
        text = raw.decode("ascii").strip()
    except UnicodeDecodeError as error:
        raise unsupported("STEP requires the supported ASCII Part 21 profile.") from error
    prefix, suffix = "ISO-10303-21;", "END-ISO-10303-21;"
    if not text.startswith(prefix) or not text.endswith(suffix):
        raise unsupported("STEP requires a complete Part 21 envelope.")
    reader = _Reader(_tokens(text[len(prefix) : -len(suffix)]))
    reader.take("HEADER")
    reader.take(";")
    header: list[Typed] = []
    for kind in ("FILE_DESCRIPTION", "FILE_NAME", "FILE_SCHEMA"):
        node = reader.typed()
        if node.kind != kind:
            raise unsupported("Unsupported STEP header profile.")
        header.append(node)
        reader.take(";")
    schema = header[2].arguments
    if schema not in {
        (("AUTOMOTIVE_DESIGN",),),
        (("AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }",),),
    }:
        raise unsupported("Unsupported STEP schema.")
    description, name = header[0].arguments, header[1].arguments
    if len(description) != 2 or not _strings(description[0]) or not isinstance(description[1], str):
        raise unsupported("Invalid STEP FILE_DESCRIPTION header.")
    if (
        len(name) != 7
        or any(not isinstance(name[index], str) for index in (0, 1, 4, 5, 6))
        or not _strings(name[2])
        or not _strings(name[3])
    ):
        raise unsupported("Invalid STEP FILE_NAME header.")
    reader.take("ENDSEC")
    reader.take(";")
    reader.take("DATA")
    reader.take(";")
    records: list[Record] = []
    identifiers: set[int] = set()
    while reader.peek() != "ENDSEC":
        reference = reader.value(0)
        if not isinstance(reference, Reference) or reference.identifier in identifiers:
            raise unsupported("Invalid or duplicated STEP entity identifier.")
        reader.take("=")
        if reader.peek() == "(":
            reader.take("(")
            components: list[Typed] = []
            while reader.peek() != ")":
                components.append(reader.typed())
            reader.take(")")
            if not components:
                raise unsupported("Empty STEP complex entity.")
            entity: Entity = tuple(components)
        else:
            entity = reader.typed()
        reader.take(";")
        identifiers.add(reference.identifier)
        records.append(Record(reference.identifier, entity))
        if len(records) > MAX_ENTITIES:
            raise unsupported("STEP entity count exceeds the supported budget.")
    reader.take("ENDSEC")
    reader.take(";")
    if reader.index != len(reader.tokens) or not records:
        raise unsupported("STEP has an extra section or an empty DATA graph.")
    document = Document(tuple(header), tuple(records), hashlib.sha256(raw).hexdigest())
    _validate(document)
    return document


@dataclass(frozen=True)
class Graph:
    roots: tuple[int, ...]
    entities: tuple[Entity, ...]
    header: tuple[Typed, ...]
    layers: tuple[str, ...]
    layer_descriptions: tuple[str, ...]


def graph(
    document: Document, *, default_layer: bool = False, default_layer_description: bool = False
) -> Graph:
    """Preserve every typed atom and sharing edge under a bijective ID renumbering."""
    referenced = {
        reference.identifier
        for record in document.records
        for reference in references(record.value)
    }
    roots = [record for record in document.records if record.identifier not in referenced]
    root_names = [kinds(record.value) for record in roots]
    if any(len(names) != 1 or names[0] not in ROOT_KINDS for names in root_names):
        raise unsupported("STEP has an unsupported unreferenced entity.")
    if len(set(root_names)) != len(root_names):
        raise unsupported("STEP has ambiguous graph roots.")
    roots.sort(key=lambda record: kinds(record.value))
    assigned: dict[int, int] = {}
    result: list[Entity] = []
    pending: list[Reference] = []
    layers: list[str] = []
    descriptions: list[str] = []

    def transform(value: Value) -> Value:
        if isinstance(value, Reference):
            return Reference(visit(value))
        if isinstance(value, Typed):
            arguments = value.arguments
            if value.kind == "PRESENTATION_LAYER_ASSIGNMENT":
                if (
                    len(arguments) != 3
                    or not isinstance(name := arguments[0], str)
                    or not isinstance(description := arguments[1], str)
                ):
                    raise unsupported("Unsupported STEP presentation layer.")
                layers.append(name)
                descriptions.append(description)
                if default_layer:
                    if name not in {"", "1"}:
                        raise unsupported("STEP layer is outside the observed default profile.")
                    arguments = ("__cadence_default_layer__",) + arguments[1:]
                if default_layer_description:
                    if name != "1" or description not in {"", "1"}:
                        raise unsupported("STEP layer description is outside the observed profile.")
                    arguments = (arguments[0], "__cadence_default_description__", arguments[2])
            return Typed(value.kind, tuple(transform(item) for item in arguments))
        if isinstance(value, tuple):
            return tuple(transform(item) for item in value)
        return value

    def visit(reference: Reference) -> int:
        if reference.identifier not in assigned:
            assigned[reference.identifier] = len(assigned)
            result.append(Typed("PLACEHOLDER", ()))
            pending.append(reference)
        return assigned[reference.identifier]

    indexes = tuple(visit(Reference(record.identifier)) for record in roots)
    index = 0
    while index < len(pending):
        entity = document.entity(pending[index])
        if isinstance(entity, tuple):
            components: list[Typed] = []
            for node in entity:
                transformed = transform(node)
                if not isinstance(transformed, Typed):
                    raise unsupported("Invalid complex STEP entity.")
                components.append(transformed)
            result[index] = tuple(components)
        else:
            transformed = transform(entity)
            if not isinstance(transformed, Typed):
                raise unsupported("Invalid STEP entity.")
            result[index] = transformed
        index += 1
    if len(assigned) != len(document.records):
        raise unsupported("STEP contains an unaccounted entity component.")
    name = document.header[1]
    header = (
        document.header[0],
        Typed(name.kind, ("__filename__", "__timestamp__") + name.arguments[2:]),
        document.header[2],
    )
    if (default_layer or default_layer_description) and len(layers) > 1:
        raise unsupported("Multiple STEP layers are outside the observed default profile.")
    return Graph(indexes, tuple(result), header, tuple(layers), tuple(descriptions))
