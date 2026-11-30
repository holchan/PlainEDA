"""Decode framed public-API observations; native handles remain ephemeral."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from string import Template
from types import MappingProxyType

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.transactions import content_digest
from plaineda.core.values import number
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.skill import ByteString, SkillValue, Symbol, literal, parse_frame


@dataclass(frozen=True)
class Foreign:
    """Preserve an opaque native locator for classification, never as canonical source."""

    representation: str


type NativeValue = (
    str | int | Decimal | bool | Foreign | ByteString | tuple[NativeValue, ...] | None
)


def _decode(value: SkillValue) -> NativeValue:
    if isinstance(value, Symbol):
        if value != Symbol("t"):
            raise PlainEDAError("INVALID_NATIVE_RECORD", "Unframed native symbol in observation.")
        return True
    if isinstance(value, tuple):
        if len(value) == 2 and value[0] in {"decimal", "foreign"} and isinstance(value[1], str):
            return number(value[1]) if value[0] == "decimal" else Foreign(value[1])
        return tuple(_decode(item) for item in value)
    if value is None or isinstance(value, str | int | Decimal | ByteString):
        return value
    raise PlainEDAError("INVALID_NATIVE_RECORD", "Unframed native object in observation.")


@dataclass(frozen=True)
class Fields:
    entries: tuple[tuple[str, NativeValue], ...]

    @classmethod
    def decode(cls, value: SkillValue) -> Fields:
        if value is None:
            return cls(())
        if not isinstance(value, tuple) or len(value) % 2:
            raise PlainEDAError(
                "INVALID_NATIVE_RECORD", "Native attributes must be complete name/value pairs."
            )
        entries: list[tuple[str, NativeValue]] = []
        for index in range(0, len(value), 2):
            key = value[index]
            if not isinstance(key, str) or any(key == old for old, _ in entries):
                raise PlainEDAError(
                    "INVALID_NATIVE_RECORD", "Invalid or duplicated native attribute."
                )
            entries.append((key, _decode(value[index + 1])))
        return cls(tuple(sorted(entries)))

    def get(self, name: str) -> NativeValue:
        for key, value in self.entries:
            if key == name:
                return value
        raise PlainEDAError(
            "NATIVE_ATTRIBUTE_MISSING", f"Required native attribute {name!r} is absent."
        )

    @classmethod
    def from_native(cls, value: NativeValue) -> Fields:
        if value is None:
            return cls(())
        if not isinstance(value, tuple) or len(value) % 2:
            raise PlainEDAError("INVALID_NATIVE_RECORD", "Incomplete native field pairs.")
        entries: list[tuple[str, NativeValue]] = []
        for index in range(0, len(value), 2):
            key = value[index]
            if not isinstance(key, str) or any(key == old for old, _ in entries):
                raise PlainEDAError("INVALID_NATIVE_RECORD", "Invalid native field name.")
            entries.append((key, value[index + 1]))
        return cls(tuple(sorted(entries)))


@dataclass(frozen=True)
class NativeObject:
    locator: str
    attributes: Fields
    properties: NativeValue


@dataclass(frozen=True)
class Observation:
    root: str
    design_type: tuple[str, str]
    objects: tuple[NativeObject, ...]
    parameters: tuple[tuple[str, Fields], ...]
    selected: tuple[NativeValue, ...]
    inventory: tuple[tuple[str, NativeValue], ...] = ()
    _objects: Mapping[str, NativeObject] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        index = {item.locator: item for item in self.objects}
        if len(index) != len(self.objects):
            raise PlainEDAError("INVALID_NATIVE_RECORD", "Duplicate native object locator.")
        object.__setattr__(self, "_objects", MappingProxyType(index))

    def object(self, locator: str) -> NativeObject:
        if locator in self._objects:
            return self._objects[locator]
        raise PlainEDAError(
            "NATIVE_REFERENCE_MISSING",
            "A native observation references an unobserved object.",
            locator,
        )


def read(path: Path) -> Observation:
    with path.open(encoding="utf-8") as stream:
        return _read(parse_frame(stream))


def _read(data: Iterator[SkillValue]) -> Observation:
    if next(data, None) != "plaineda/allegro-observation/1":
        raise PlainEDAError("INVALID_NATIVE_RECORD", "Unknown observation frame.")
    objects: list[NativeObject] = []
    parameters: list[tuple[str, Fields]] = []
    inventory: list[tuple[str, NativeValue]] = []
    root, design_type, selected, complete = "", (), (), False
    seen: set[str] = set()
    keys: set[tuple[str, str]] = set()
    for raw in data:
        if not isinstance(raw, tuple) or not raw or not isinstance(raw[0], str) or complete:
            raise PlainEDAError("INVALID_NATIVE_RECORD", "Invalid or trailing observation record.")
        tag = raw[0]
        if tag in {"object", "parameter", "inventory"} and len(raw) > 1:
            if not isinstance(raw[1], str) or (tag, raw[1]) in keys:
                raise PlainEDAError("INVALID_NATIVE_RECORD", "Duplicate or invalid record key.")
            keys.add((tag, raw[1]))
        if tag in {"root", "type", "selected", "complete"}:
            if tag in seen:
                raise PlainEDAError("INVALID_NATIVE_RECORD", "Duplicated observation header.")
            seen.add(tag)
        if tag == "root" and len(raw) == 2 and isinstance(raw[1], str):
            root = raw[1]
        elif (
            tag == "type" and len(raw) == 3 and isinstance(raw[1], str) and isinstance(raw[2], str)
        ):
            design_type = (raw[1], raw[2])
        elif tag == "object" and len(raw) == 4 and isinstance(raw[1], str):
            objects.append(NativeObject(raw[1], Fields.decode(raw[2]), _decode(raw[3])))
        elif tag == "parameter" and len(raw) == 3 and isinstance(raw[1], str):
            parameters.append((raw[1], Fields.decode(raw[2])))
        elif tag == "inventory" and len(raw) == 3 and isinstance(raw[1], str):
            inventory.append((raw[1], _decode(raw[2])))
        elif tag == "selected" and len(raw) == 2:
            value = _decode(raw[1])
            if value is not None and not isinstance(value, tuple):
                raise PlainEDAError("INVALID_NATIVE_RECORD", "Invalid geometry enumeration.")
            selected = value or ()
        elif tag == "complete" and raw == ("complete", Symbol("t")):
            complete = True
        else:
            raise PlainEDAError("INVALID_NATIVE_RECORD", f"Unknown or malformed record {tag!r}.")
    if not complete or seen != {"root", "type", "selected", "complete"} or len(design_type) != 2:
        raise PlainEDAError("NATIVE_OBSERVATION_INCOMPLETE", "Native observation is incomplete.")
    result = Observation(
        root, design_type, tuple(objects), tuple(parameters), selected, tuple(inventory)
    )
    result.object(root)
    return result


@dataclass(frozen=True)
class Read:
    code: str
    required: tuple[str, ...] = ()
    definitions: str = ""


SINGLE_RELATIONS = ("net", "branch", "definition", "autoObject")
COLLECTION_RELATIONS = (
    "children",
    "segments",
    "voids",
    "pins",
    "padstacks",
    "symdefs",
    "symbols",
    "nets",
    "branches",
    "ecsets",
    "groups",
    "components",
    "compdefs",
    "parentGroups",
    "groupMembers",
)


def resource(name: str) -> str:
    return (Path(__file__).parent / "resources" / name).read_text(encoding="utf-8")


def record_writer() -> str:
    """Serialize framed records without selecting or traversing native objects."""
    return resource("observe-records.il")


def traversal_functions() -> tuple[str, ...]:
    return (
        *BASE_FUNCTIONS,
        "axlDBGetProperties",
        "axlDBGetAttachedText",
        "axlDBTextBlockGetName",
        "axlDBGetPad",
        "axlPathGetWidth",
        "axlPathGetPathSegs",
        "axlPathSegGetEndPoint",
        "axlPathSegGetArcCenter",
        "axlPathSegGetArcClockwise",
        "axlPathSegGetWidth",
    )


def inventory_functions() -> tuple[str, ...]:
    return (
        "axlDBGetShapes",
        "axlDBRefreshId",
        "axlVisibleDesign",
        "axlClearSelSet",
        "axlSetFindFilter",
        "axlAddSelectAll",
        "axlGetSelSet",
        "axlClasses",
        "axlColorGet",
        "axlSubclasses",
        "axlXSectionGet",
        "axlPadUserMaskLayers",
        "axlDBGridGet",
        "axlDBGetPropDict",
        "axlDBGetPropDictEntry",
        "axlGetAllAttachmentNames",
        "axlGetAttachment",
        "axlDBGetTextStyleCharacteristics",
        "axlStepGet",
        "axlDBGetTextStyle",
        "axlCNSEcsetValueGet",
        "axlCNSEcsetModeGet",
        "axlCnsList",
        "axlCNSGetPhysical",
        "axlCNSGetSpacing",
        "axlCNSGetSameNet",
        "axlCNSPhysicalModeGet",
        "axlCNSSpacingModeGet",
        "axlCNSSameNetModeGet",
        "axlCNSIsCsetLocked",
    )


def compose(
    *,
    property_names: tuple[str, ...] = (),
    single_relations: tuple[str, ...] = SINGLE_RELATIONS,
    collection_relations: tuple[str, ...] = COLLECTION_RELATIONS,
    mixed_relations: tuple[str, ...] = (),
    pad_reads: tuple[Read, ...] = (),
    final_inventories: tuple[Read, ...] = (),
) -> tuple[str, tuple[str, ...]]:
    """Close one observation after all selected traversal and inventory reads."""
    from plaineda.native.allegro import shape_ownership

    ownership = Read(
        '(pedaRecord "inventory" (list "dynamic_shape_ownership" (pedaObserveShapeOwnership)))',
        ("axlSetParam",),
        shape_ownership.program(),
    )
    reads = (
        Read("", traversal_functions()),
        Read("", inventory_functions()),
        ownership,
        *pad_reads,
        *final_inventories,
    )
    code = Template(resource("observe.il")).substitute(
        single_relations=literal(tuple(Symbol(name) for name in single_relations)),
        collection_relations=literal(tuple(Symbol(name) for name in collection_relations)),
        mixed_relations=literal(tuple(Symbol(name) for name in mixed_relations)),
        pad_reads="\n".join(read.code for read in pad_reads),
        final_inventories="\n".join(read.code for read in (ownership, *final_inventories)),
    )
    definitions = "\n".join(read.definitions for read in reads if read.definitions)
    return (
        f"(setq pedaRequiredProperties {literal(property_names)})\n"
        + record_writer()
        + "\n"
        + definitions
        + "\n"
        + code,
        tuple(dict.fromkeys(function for read in reads for function in read.required)),
    )


def program(property_names: tuple[str, ...] = ()) -> tuple[str, tuple[str, ...]]:
    """Observe originals through disposable copies, never save diagnostic changes."""
    return compose(property_names=property_names)


def observe(
    source: Path,
    directory: Path,
    runtime: Runtime,
    *,
    property_names: tuple[str, ...] = (),
    supplement_string_property_ranges: bool = False,
    required_string_property_ranges: tuple[str, ...] = (),
) -> Observation:
    fingerprint = content_digest(source)
    code, required = program(property_names)
    runtime.run(directory, code, source=source, required=required)
    result = read(directory / "observation.sexp")
    if content_digest(source) != fingerprint:
        raise PlainEDAError(
            "INPUT_CHANGED", "The native source changed during observation.", str(source)
        )
    if supplement_string_property_ranges:
        from plaineda.native.allegro.techfile_properties import observe_string_ranges

        result = observe_string_ranges(
            source,
            directory / "techfile-string-properties",
            runtime,
            result,
            required_names=required_string_property_ranges,
        )
    return result
