"""Load, resolve, and validate a complete Footprint package independently from CAD."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path

from plaineda.core.composition import Origin
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import (
    Table,
    Value,
    canonical_json,
    digest,
    freeze,
    sequence,
    table,
    text,
)
from plaineda.core.resolution import EMPTY_RESOLVER, Reference, Resolver
from plaineda.core.source_documents import resolve_document, resource_key
from plaineda.core.source_graph import (
    File,
    Inline,
    Ref,
    Snapshot,
    Source,
    SourceGraph,
    SourceScope,
    source,
)
from plaineda.core.transactions import content_digest
from plaineda.core.values import CanonicalPath, EntityId, Units, integer, number
from plaineda.footprint.artwork import Artwork, Kind, semantic_data
from plaineda.footprint.artwork_io import by_layer
from plaineda.footprint.constraints import Constraints
from plaineda.footprint.contacts import (
    NamedFigure,
    Padstack,
    Pin,
    Via,
    contact_reference_matches,
    padstack_references,
    padstack_registry,
    padstack_targets,
    pin_padstack,
    pin_source_reference,
    via_source_reference,
)
from plaineda.footprint.electrical import Electrical
from plaineda.footprint.masters import PadMaster
from plaineda.footprint.materials import Library
from plaineda.footprint.parameters import Settings, TextBlock
from plaineda.footprint.properties import (
    Assignment,
    Definition,
    validate_assignments,
)
from plaineda.footprint.schema import validate
from plaineda.footprint.step import Step
from plaineda.footprint.technology import Technology
from plaineda.footprint.text import (
    FontStyle,
    Text,
    TextReference,
    matching_text_ids,
    source_target,
    target_document,
    validate_font_style_references,
)

DOMAINS = (
    "design",
    "technology",
    "materials",
    "parameters",
    "properties",
    "constraints",
    "electrical",
    "pins",
    "text",
    "artwork",
    "step",
)

_PACKAGE_HEIGHT_PROPERTIES = frozenset({"package_height_min", "package_height_max"})
_PACKAGE_HEIGHT_ARTWORK_LAYERS = frozenset(
    {
        "package keepout/any",
        "package keepout/all",
        "package keepout/top",
        "package keepout/bottom",
        "package geometry/place_bound_top",
        "package geometry/place_bound_bottom",
    }
)
# Only owner-to-dictionary mappings with current native evidence are enforced.
# Cadence also defines the broad ``figures`` target class for geometry owners.
_ARTWORK_PROPERTY_CLASSES = {
    Kind.LINE: frozenset({"figures", "lines"}),
    Kind.SHAPE: frozenset({"figures", "shapes"}),
    Kind.RECTANGLE: frozenset({"figures", "shapes"}),
}


def blank(domain: str) -> Table:
    fields: dict[str, object] = {"schema": f"plaineda/footprint-{domain}/1", "source": ""}
    match domain:
        case "design":
            fields.update(
                units="mm",
                accuracy=4,
                design_type="PACKAGE",
                extents={"min_x": -10, "min_y": -10, "max_x": 10, "max_y": 10},
            )
        case "technology":
            fields.update(layers=[])
        case "materials":
            fields.update(materials=[])
        case "parameters":
            fields.update(display={}, text_blocks=[])
        case "properties":
            fields.update(definitions=[], assignments=[])
        case "constraints":
            fields.update(modes=[], sets=[], assignments=[])
        case "electrical":
            fields.update(nets=[], relations=[])
        case "pins":
            fields.update(pins=[])
        case "text":
            fields.update(texts=[])
        case "artwork":
            fields.update(documents=[])
        case "step":
            fields.update(models=[])
        case "padstack":
            fields.update(name="", usage="SMD", drill={"kind": "NONE"}, pads=[])
        case _:
            raise PlainEDAError("UNKNOWN_DOMAIN", f"Unknown Footprint section {domain!r}.")
    return table(freeze(fields))


def canonical_design_units(document: Table) -> Table:
    """Normalize the v1 legacy alias at the document boundary."""
    legacy = document.get("unit")
    authored = document.get("units")
    if legacy is not None and authored is not None:
        raise PlainEDAError(
            "DUPLICATE_DESIGN_UNITS",
            "Use only 'units'; the legacy 'unit' key cannot appear beside it.",
            "units",
        )
    if legacy is not None:
        return document.without("unit").with_field("units", legacy)
    return document


def constraint_layer_context(technology: Technology) -> tuple[tuple[str, ...], tuple[str, ...]]:
    stackup = tuple(layer.name for layer in technology.stackup if layer.name)
    eligible = tuple(
        layer.name for layer in technology.stackup if layer.kind in {"CONDUCTOR", "PLANE"}
    )
    if not stackup:
        return ("TOP", "BOTTOM"), ("TOP", "BOTTOM")
    return stackup, eligible


def resource(root: Path, relative: str) -> Path:
    path = root / CanonicalPath(relative).value
    if not path.resolve().is_relative_to(root.resolve()):
        raise PlainEDAError("PACKAGE_PATH_ESCAPE", "A resource escapes its package.", relative)
    if path.is_symlink():
        raise PlainEDAError(
            "SYMLINK_NOT_ALLOWED", "Canonical resources cannot be symlinks.", relative
        )
    return path


@dataclass(frozen=True)
class Section:
    name: str
    document: Table
    path: Path | None
    resources: tuple[tuple[str, Path], ...] = ()
    origins: tuple[Origin, ...] = ()


@dataclass(frozen=True)
class Asset:
    id: str
    path: Path
    sha256: str

    def __post_init__(self) -> None:
        EntityId(self.id)
        if not self.path.is_absolute() or not re.fullmatch(r"[a-f0-9]{64}", self.sha256):
            raise PlainEDAError(
                "INVALID_ASSET", "An asset needs an absolute resolved path and SHA-256 digest."
            )


@dataclass(frozen=True)
class Footprint:
    root: Path
    id: EntityId
    name: str
    manifest: Table
    sections: tuple[Section, ...]
    padstacks: tuple[Section, ...]
    artworks: tuple[tuple[Path, Artwork], ...]
    assets: tuple[Asset, ...]
    inputs: tuple[tuple[Path, str], ...]
    masters: tuple[PadMaster, ...] = ()
    snapshot: Snapshot | None = None
    manifest_path: Path | None = None

    @property
    def origins(self) -> tuple[Origin, ...]:
        return tuple(
            Origin(
                (section.name, *origin.path),
                origin.source,
                origin.operation,
                origin.default_source,
            )
            for section in self.sections
            for origin in section.origins
        )

    def section(self, name: str) -> Table:
        for section in self.sections:
            if section.name == name:
                return section.document
        raise PlainEDAError("UNKNOWN_SECTION", f"Unknown Footprint section {name!r}.")

    @property
    def units(self) -> Units:
        design = self.section("design")
        accuracy = design.require("accuracy")
        name = design.get("units", design.get("unit"))
        return Units(text(name), integer(accuracy))

    @property
    def definition_state(self) -> Table:
        """Definition comparison resolves local text-block keys to their native indices.

        This is a comparison projection, not a source writer. Names, values,
        references and multiplicity remain checked; source key spelling does
        not add a second native text-block identity beside its numeric index.
        """
        value = self.semantic_state
        parameters = table(value.require("parameters"))
        blocks = tuple(table(row) for row in sequence(parameters.get("text_blocks", ())))
        indices: dict[str, int] = {}
        numbered: list[tuple[int, Table]] = []
        for row in blocks:
            if row.get("number") is not None:
                native_number = integer(row.require("number"))
            else:
                native_number = integer(row.require("index")) + 1
                indices[text(row.require("id"))] = native_number
            numbered.append((native_number, row))
        parameters = parameters.with_field(
            "text_blocks",
            tuple(
                row.without("id", "index").with_field("number", native_number)
                for native_number, row in sorted(numbered, key=lambda item: item[0])
            ),
        )
        texts = table(value.require("text"))
        numbered_texts: list[Table] = []
        for raw in sequence(texts.get("texts", ())):
            row = table(raw)
            reference = row.get("text_block")
            if reference is None:
                numbered_texts.append(row)
                continue
            number = (
                integer(reference) if not isinstance(reference, str) else indices[text(reference)]
            )
            numbered_texts.append(row.with_field("text_block", number))
        texts = texts.with_field("texts", tuple(numbered_texts))
        return value.with_field("parameters", parameters).with_field("text", texts)

    @property
    def semantic_state(self) -> Table:
        fields: list[tuple[str, Value]] = [
            (
                section.name,
                (
                    Library.read(section.document).document()
                    if section.name == "materials"
                    else section.document
                ).without("schema", "source"),
            )
            for section in self.sections
            if section.name not in {"artwork", "text"}
        ]
        text_rows = tuple(
            sorted(
                (
                    item.document().without("id", "index")
                    for item in Text.read_all(self.section("text"))
                ),
                key=canonical_json,
            )
        )
        font_styles = tuple(style.document() for style in FontStyle.read_all(self.section("text")))
        fields.append(
            (
                "text",
                blank("text").with_field("font_styles", font_styles).with_field("texts", text_rows),
            )
        )
        # Compare effective typed values: explicitly writing a default must not
        # turn an unchanged pin presentation into a semantic edit.
        pins = blank("pins").with_field(
            "pins",
            tuple(
                sorted(
                    (pin.document() for pin in Pin.read_all(self.section("pins"))),
                    key=canonical_json,
                )
            ),
        )
        vias = Via.read_all(self.section("pins"))
        if vias:
            pins = pins.with_field(
                "vias",
                tuple(sorted((via.document() for via in vias), key=canonical_json)),
            )
        fields = [
            (key, pins.without("schema", "source") if key == "pins" else value)
            for key, value in fields
        ]
        fields.append(
            (
                "padstacks",
                tuple(
                    Padstack.read(section.document).document(compact=False).without("schema")
                    for section in self.padstacks
                ),
            )
        )
        technology_model = Technology.read(self.section("technology"))
        technology = technology_model.document(compact=False)
        fields = [
            (key, technology.without("schema") if key == "technology" else value)
            for key, value in fields
        ]
        fields.append(
            (
                "artwork",
                tuple(
                    semantic_data(artwork).without("id", "schema")
                    for artwork in by_layer(tuple(art for _, art in self.artworks))
                    if artwork.entities
                ),
            )
        )
        if self.masters:
            fields.append(
                (
                    "pad_masters",
                    tuple(
                        master.semantic_state
                        for master in sorted(
                            self.masters, key=lambda item: (item.kind, item.name.casefold())
                        )
                    ),
                )
            )
        hashes = {asset.id: asset.sha256 for asset in self.assets}
        step = self.section("step").without("schema", "source")
        models = tuple(
            table(row).with_field("file", "sha256:" + hashes[text(table(row).get("id"))])
            for row in sequence(step.get("models"))
        )
        fields = [
            (key, step.with_field("models", models) if key == "step" else value)
            for key, value in fields
        ]
        properties = self.section("properties").without("schema", "source")
        definitions = tuple(
            definition.document() for definition in Definition.read_all(self.section("properties"))
        )
        properties = technology_model.targets(properties.with_field("definitions", definitions))
        recipes = tuple(Padstack.read(section.document) for section in self.padstacks)
        contact_pins = Pin.read_all(self.section("pins"))
        contact_vias = Via.read_all(self.section("pins"))
        block_numbers = {
            item.id: item.index + 1 for item in TextBlock.read_all(self.section("parameters"))
        }
        text_references = {
            item.id.value: TextReference.for_text(item, block_numbers)
            for item in Text.read_all(self.section("text"))
        }

        def contact_reference(target: Value) -> Value:
            if not isinstance(target, str):
                return target
            matches = contact_reference_matches(target, contact_pins, contact_vias, recipes)
            if len(matches) > 1:
                raise PlainEDAError(
                    "AMBIGUOUS_CONTACT_OWNER_REFERENCE",
                    "A contact reference has more than one observable source owner.",
                    target,
                )
            if not matches:
                return target
            identity = matches[0]
            pin = next((item for item in contact_pins if item.id == identity), None)
            if pin is not None:
                return pin_source_reference(pin, recipes)
            via = next((item for item in contact_vias if item.id == identity), None)
            if via is not None:
                return via_source_reference(via, recipes)
            return target

        def semantic_target(target: Value) -> Value:
            selected = source_target(target)
            reference = text_references.get(selected)
            if reference is not None:
                return reference.document()
            if selected.startswith("text-selector:"):
                return target_document(selected)
            return contact_reference(selected)

        properties = properties.with_field(
            "assignments",
            tuple(
                table(raw).with_field("target", semantic_target(table(raw).require("target")))
                for raw in sequence(properties.get("assignments", ()))
            ),
        )
        constraints = technology_model.targets(self.section("constraints"))
        constraints = constraints.with_field(
            "assignments",
            tuple(
                table(raw).with_field("target", semantic_target(table(raw).require("target")))
                for raw in sequence(constraints.get("assignments", ()))
            ),
        )
        electrical = self.section("electrical")
        electrical = electrical.with_field(
            "relations",
            tuple(
                table(raw).with_field(
                    "members",
                    tuple(
                        contact_reference(text(member))
                        for member in sequence(table(raw).require("members"))
                    ),
                )
                for raw in sequence(electrical.get("relations", ()))
            ),
        )
        fields = [
            (
                key,
                properties
                if key == "properties"
                else constraints
                if key == "constraints"
                else electrical
                if key == "electrical"
                else value,
            )
            for key, value in fields
        ]
        return Table(
            tuple(
                sorted(
                    (
                        key,
                        padstack_targets(padstack_references(table(value), recipes), recipes)
                        if key in {"pins", "parameters", "properties", "constraints"}
                        else value,
                    )
                    for key, value in fields
                )
            )
        )

    @property
    def semantic_digest(self) -> str:
        return digest(self.semantic_state)


def _unique(rows: tuple[Value, ...], label: str, *, check_names: bool = True) -> None:
    for field in ("id", "index", "name"):
        if field == "name" and not check_names:
            continue
        values = [
            table(row).get(field)
            for row in rows
            if table(row).get(field) is not None
            and not (field == "name" and table(row).get(field) == "")
        ]
        if len(values) != len(set(values)):
            raise PlainEDAError("DUPLICATE_ENTITY_FIELD", f"Duplicate {label}.{field}.", label)
    for row in rows:
        identity = table(row).get("id")
        if isinstance(identity, str):
            EntityId(identity)


def validate_state(footprint: Footprint) -> None:
    texts = Text.read_all(footprint.section("text"))
    font_styles = FontStyle.read_all(footprint.section("text"))
    text_blocks = TextBlock.read_all(footprint.section("parameters"))
    validate_font_style_references(texts, font_styles)
    property_definitions = Definition.read_all(footprint.section("properties"))
    definitions_by_name = {
        definition.name.casefold(): definition for definition in property_definitions
    }
    Assignment.read_all(footprint.section("properties"))
    technology = Technology.read(footprint.section("technology"))
    all_layers, eligible_layers = constraint_layer_context(technology)
    Constraints.read(
        footprint.section("constraints"), layers=all_layers, eligible_layers=eligible_layers
    )
    Library.read(footprint.section("materials"))
    step = Step.read(footprint.section("step"))
    electrical = Electrical.read(footprint.section("electrical"))
    Settings.read(footprint.section("parameters"))
    pins = Pin.read_all(footprint.section("pins"))
    vias = Via.read_all(footprint.section("pins"))
    for section in footprint.padstacks:
        Padstack.read(section.document)
    design = footprint.section("design")
    extents = table(design.get("extents"))
    for minimum, maximum in (("min_x", "max_x"), ("min_y", "max_y")):
        low, high = number(extents.require(minimum)), number(extents.require(maximum))
        if low >= high:
            raise PlainEDAError("INVALID_EXTENTS", "Design extents must have positive area.")
    units = footprint.units
    masters = {(master.kind, master.name.casefold()): master for master in footprint.masters}
    if len(masters) != len(footprint.masters):
        raise PlainEDAError(
            "DUPLICATE_MASTER", "Pad master names must be unique within their native role."
        )
    master_targets = {master.source_key for master in footprint.masters}
    for section in footprint.padstacks:
        for pad in Padstack.read(section.document).pads:
            if isinstance(pad.detail, NamedFigure):
                master = masters.get((pad.shape, pad.detail.master.casefold()))
                if master is None:
                    raise PlainEDAError(
                        "PAD_MASTER_NOT_FOUND",
                        "Pad master name is missing or has another native role.",
                        pad.detail.master,
                    )
    for section in footprint.sections:
        for key, value in section.document.entries:
            if isinstance(value, tuple) and all(isinstance(row, Table) for row in value):
                typed_cset_names = section.name == "constraints" and key in {"sets", "csets"}
                typed_master_names = section.name == "artwork" and key == "documents"
                # Constraints.read above already enforces (family, casefolded name)
                # for both the legacy ``sets`` owner and canonical ``csets`` owner.
                # Pad master names are unique within SHAPE/FLASH, matching the
                # native symdef type-scoped name and pad figureName reference.
                _unique(
                    value,
                    f"{section.name}.{key}",
                    check_names=not (typed_cset_names or typed_master_names),
                )
    recipes = tuple(Padstack.read(section.document) for section in footprint.padstacks)
    padstacks = padstack_registry(
        recipes, documents=tuple(section.document for section in footprint.padstacks)
    )
    private_pad_ids = {recipe.id.value for recipe in recipes} - set(padstacks)
    for domain in ("properties", "constraints"):
        for raw in sequence(footprint.section(domain).get("assignments", ())):
            if table(raw).get("target") in private_pad_ids:
                raise PlainEDAError(
                    "UNDECLARED_PADSTACK_REFERENCE",
                    "Use the declared padstack name, not a private transport identity.",
                )
    if len({recipe.id for recipe in recipes}) != len(recipes):
        raise PlainEDAError("DUPLICATE_ID", "Padstack identities must be unique.")
    pin_numbers: set[str] = set()
    entity_ids = {recipe.id.value for recipe in recipes}
    if len(
        {text(section.document.get("name")).casefold() for section in footprint.padstacks}
    ) != len(recipes):
        raise PlainEDAError("DUPLICATE_PADSTACK_NAME", "Padstack names must be unique.")
    for identity in entity_ids:
        EntityId(identity)

    def claim(identity: str) -> None:
        if identity in entity_ids:
            raise PlainEDAError(
                "DUPLICATE_ID", "An identity has multiple semantic owners.", identity
            )
        entity_ids.add(identity)

    entity_ids.update(master_targets)
    technology = Technology.read(footprint.section("technology"))
    all_layers, eligible_layers = constraint_layer_context(technology)
    constraints = Constraints.read(
        footprint.section("constraints"), layers=all_layers, eligible_layers=eligible_layers
    )
    for definition in constraints.definitions:
        claim(definition.id.value)

    Constraints.read(
        padstack_targets(technology.targets(footprint.section("constraints")), recipes),
        layers=all_layers,
        eligible_layers=eligible_layers,
    )
    controls = Settings.read(footprint.section("parameters"))
    conductors = tuple(
        "ETCH/" + layer.name for layer in technology.stackup if layer.kind in {"CONDUCTOR", "PLANE"}
    )
    if controls.shapes is not None:
        controls.shapes.validate_layers(
            conductors if technology.stackup else ("ETCH/TOP", "ETCH/BOTTOM")
        )
    if controls.grids is not None:
        controls.grids.validate_context(
            units, extents, conductors if technology.stackup else ("ETCH/TOP", "ETCH/BOTTOM")
        )
    if controls.test_preparation is not None and controls.test_preparation.probes is not None:
        probes = controls.test_preparation.probes
        for choice in (probes.padstack, probes.via):
            if choice is not None and choice.id is not None and choice.id.value not in padstacks:
                raise PlainEDAError(
                    "INVALID_TEST_PADSTACK",
                    "A selected probe padstack is not declared.",
                    choice.id.value,
                )
        controls.test_preparation.probes.validate_context(
            tuple(Padstack.read(item.document) for item in footprint.padstacks)
        )
    for layer in (*technology.layers, *technology.stackup):
        claim(layer.id.value)
    entity_ids.update(technology.selectors().values())
    entity_ids.update(f"padstacks[name={recipe.name}]" for recipe in recipes)
    for net in electrical.nets:
        claim(net.id.value)
    for relation in electrical.relations:
        claim(relation.id.value)
    for model in step.models:
        claim(model.id.value)
    if len({asset.id for asset in footprint.assets}) != len(footprint.assets) or {
        asset.id for asset in footprint.assets
    } != {model.id.value for model in step.models}:
        raise PlainEDAError(
            "ASSET_OWNERSHIP_MISMATCH", "Every STEP model needs exactly one resolved asset."
        )

    for row in sequence(footprint.section("pins").get("pins")):
        pin = table(row)
        if pin.get("id") is not None:
            claim(text(pin.require("id")))
        reference = text(pin.get("padstack"))
        if pin_padstack(reference, padstacks) is None:
            raise PlainEDAError(
                "PIN_PADSTACK_NOT_FOUND",
                f"Pin {pin.get('number')!r} uses missing padstack {reference!r}.",
                text(pin.get("id")) if pin.get("id") is not None else text(pin.get("number", "")),
                "Add the padstack or replace this pin's reference.",
            )
        if pin.get("kind") == "NUMBERED":
            pin_number = text(pin.get("number"))
            if not pin_number or pin_number in pin_numbers:
                raise PlainEDAError(
                    "PIN_NUMBER_COLLISION", f"Duplicate or empty pin number {pin_number!r}."
                )
            pin_numbers.add(pin_number)
    text_block_ids: set[str] = set()
    text_block_numbers: set[int] = set()
    for raw in sequence(footprint.section("parameters").get("text_blocks")):
        block = table(raw)
        if block.get("number") is not None:
            native_number = integer(block.require("number"))
            text_block_numbers.add(native_number)
            text_block_ids.add(f"text-block:{native_number}")
        else:
            text_block_ids.add(text(block.require("id")))
            text_block_numbers.add(integer(block.require("index")) + 1)
    block_numbers = {item.id: item.index + 1 for item in text_blocks}
    font_style_names = {style.name for style in font_styles}
    for row in sequence(footprint.section("text").get("texts")):
        entity = table(row)
        if entity.get("id") is not None:
            claim(text(entity.require("id")))
        font_style = entity.get("font_style")
        if font_style is not None:
            if text(font_style) not in font_style_names:
                raise PlainEDAError(
                    "FONT_STYLE_NOT_FOUND",
                    "Text refers to a missing Font Style.",
                    text(font_style),
                )
            continue
        reference = entity.get("text_block")
        if reference is None:
            # Omission of both selectors is an explicit request for the native
            # default presentation; it has no source owner to resolve here.
            continue
        valid_reference = (
            reference in text_block_ids
            if isinstance(reference, str)
            else integer(reference) in text_block_numbers
        )
        if not valid_reference:
            raise PlainEDAError(
                "TEXT_BLOCK_NOT_FOUND",
                "Text refers to a missing text block.",
                text(entity.get("id")),
            )
    nets = {table(row).get("name") for row in sequence(footprint.section("electrical").get("nets"))}
    for raw, via in zip(sequence(footprint.section("pins").get("vias", ())), vias, strict=True):
        if table(raw).get("id") is not None:
            claim(via.id.value)
        if via.padstack.value not in padstacks:
            raise PlainEDAError(
                "VIA_PADSTACK_NOT_FOUND", "Via uses a missing padstack.", via.id.value
            )
        if via.net and via.net not in nets:
            raise PlainEDAError("NET_NOT_FOUND", "Via uses an undeclared net.", via.id.value)
    artwork_property_assignments: list[Assignment] = []
    for artwork in (
        *(artwork for _, artwork in footprint.artworks),
        *(master.artwork for master in footprint.masters),
    ):
        if artwork.units != units:
            raise PlainEDAError(
                "ARTWORK_UNIT_MISMATCH", "Artwork and Footprint unit/accuracy contracts differ."
            )
        for entity in artwork.entities:
            if entity.id is not None and entity.id.value in entity_ids:
                raise PlainEDAError(
                    "DUPLICATE_ID",
                    "Entity identity appears in multiple semantic owners.",
                    entity.id.value,
                )
            if entity.id is not None:
                entity_ids.add(entity.id.value)
            if entity.net and entity.net not in nets:
                raise PlainEDAError(
                    "NET_NOT_FOUND",
                    f"Artwork uses undeclared net {entity.net!r}.",
                    entity.id.value if entity.id is not None else entity.layer,
                )
            for property_name, property_value in entity.properties.entries:
                if not isinstance(property_value, str | int | Decimal | bool):
                    raise PlainEDAError(
                        "INVALID_PROPERTY_VALUE",
                        "Artwork properties require scalar values.",
                        f"{entity.layer} {property_name}",
                    )
                definition = definitions_by_name.get(property_name.casefold())
                native_class = _ARTWORK_PROPERTY_CLASSES.get(entity.kind)
                if (
                    definition is not None
                    and native_class is not None
                    and not native_class.intersection(definition.objects)
                ):
                    raise PlainEDAError(
                        "PROPERTY_TARGET_CLASS_MISMATCH",
                        f"Artwork {entity.kind.value} properties require one of the "
                        f"'{', '.join(sorted(native_class))}' target classes in their definition.",
                        f"{entity.layer} {property_name}",
                    )
                artwork_property_assignments.append(
                    Assignment("artwork", property_name, property_value)
                )
                if property_name.casefold() in _PACKAGE_HEIGHT_PROPERTIES and (
                    entity.kind not in {Kind.SHAPE, Kind.RECTANGLE}
                    or entity.layer.casefold() not in _PACKAGE_HEIGHT_ARTWORK_LAYERS
                ):
                    raise PlainEDAError(
                        "PROPERTY_TARGET_CLASS_MISMATCH",
                        "Package height properties require a shape or rectangle on a "
                        "PACKAGE_KEEPOUT or PACKAGE_GEOMETRY/PLACE_BOUND layer.",
                        f"{entity.kind.value} {entity.layer} {property_name}",
                        "Move PACKAGE_HEIGHT_MIN/MAX to PACKAGE_KEEPOUT/ANY, ALL, TOP, "
                        "BOTTOM or PACKAGE_GEOMETRY/PLACE_BOUND_TOP/BOTTOM.",
                    )
    pin_ids = {pin.id for pin in pins}
    for relation in electrical.relations:
        for member in relation.members:
            matches = contact_reference_matches(member.value, pins, vias, recipes)
            if len(matches) > 1:
                raise PlainEDAError(
                    "AMBIGUOUS_CONTACT_OWNER_REFERENCE",
                    "An electrical member resolves to more than one native owner.",
                    member.value,
                )
            pin_matches = tuple(identity for identity in matches if identity in pin_ids)
            if member not in pin_ids and not pin_matches:
                raise PlainEDAError(
                    "RELATION_TARGET_NOT_FOUND",
                    "Net membership selects a missing pin.",
                    relation.id.value,
                )
    validate_assignments(
        property_definitions,
        (
            *Assignment.read_all(
                padstack_targets(technology.targets(footprint.section("properties")), recipes)
            ),
            *artwork_property_assignments,
        ),
    )
    for assignment in Assignment.read_all(footprint.section("properties")):
        target = assignment.target
        if matching_text_ids(target, texts, block_numbers):
            continue
        matches = contact_reference_matches(target, pins, vias, recipes)
        if len(matches) > 1:
            raise PlainEDAError(
                "AMBIGUOUS_CONTACT_OWNER_REFERENCE",
                "A Pin/Via reference resolves to more than one native owner.",
                target,
            )
        if target != "design" and target not in entity_ids and not matches:
            raise PlainEDAError(
                "PROPERTY_TARGET_NOT_FOUND", "Property target does not exist.", target
            )
    for assignment in constraints.assignments:
        if matching_text_ids(assignment.target, texts, block_numbers):
            continue
        matches = contact_reference_matches(assignment.target, pins, vias, recipes)
        if len(matches) > 1:
            raise PlainEDAError(
                "AMBIGUOUS_CONTACT_OWNER_REFERENCE",
                "A Pin/Via reference resolves to more than one native owner.",
                assignment.target,
            )
        if assignment.target != "design" and assignment.target not in entity_ids and not matches:
            raise PlainEDAError(
                "CONSTRAINT_TARGET_NOT_FOUND",
                "Constraint target does not exist.",
                assignment.target,
            )


def read(
    root: Path,
    resolver: Resolver = EMPTY_RESOLVER,
    *,
    portable: bool = False,
    location: Path | None = None,
    graph: SourceGraph | None = None,
    manifest: Table | None = None,
    selection_scope: SourceScope | None = None,
) -> Footprint:
    """Resolve all declared sections and assets, then validate cross-owner relationships."""
    manifest_path = (root if root.is_file() else root / "footprint.toml").resolve()
    root = manifest_path.parent
    if not manifest_path.is_file():
        raise PlainEDAError(
            "FOOTPRINT_NOT_FOUND", "This directory has no footprint.toml.", str(root)
        )
    if graph is not None and (location is not None or portable and not graph.portable):
        raise PlainEDAError("INVALID_SOURCE_CONTEXT", "Select one consistent source graph context.")
    graph = (
        graph
        if graph is not None
        else resolver.source_graph(
            portable=portable,
            locations=((root, location),) if location is not None else (),
        )
    )
    with graph.scope() as scope:
        graph.observe(manifest_path)
        return _read(root, manifest_path, resolver, graph, selection_scope or scope, manifest)


def _read(
    root: Path,
    manifest_path: Path,
    resolver: Resolver,
    graph: SourceGraph,
    scope: SourceScope,
    manifest: Table | None,
) -> Footprint:
    nested = manifest is not None
    # A containing engine can supply an already resolved Inline Footprint using
    # its declaring source as path context. All semantic decoding stays shared.
    manifest = (
        manifest
        if manifest is not None
        else graph.resolve_table(
            manifest_path, expected_schema="plaineda/footprint/1", allow_compose=False
        )
    )
    validate(manifest, "footprint.toml")
    resources = table(manifest.get("domains"))
    inputs: dict[Path, str] = {}
    assets: list[Asset] = []

    def section_file(selected: Source | Table, domain: str, owner: Path) -> Section:
        def locate(reference: str, context: Path):
            if reference.partition(":")[0].partition("@")[0] != "footprint":
                return Ref(reference), context
            logical = Reference.parse(reference)
            if logical.section not in {"", domain} or domain == "padstack":
                raise PlainEDAError("SOURCE_DOMAIN_MISMATCH", "Select the same declared section.")
            artifact = resolver.artifact(logical, graph)
            selected_manifest = artifact if artifact.is_file() else artifact / "footprint.toml"
            other = graph.document(selected_manifest)
            validate(other, str(selected_manifest))
            relationship = table(other.require("domains")).get(domain, "")
            target = (
                source(relationship)
                if isinstance(relationship, Table)
                else File(text(relationship))
                if relationship
                else Inline(blank(domain))
            )
            return target, selected_manifest

        declared = source(selected) if isinstance(selected, Table) else selected
        baseline = blank(domain)
        if domain == "design":
            # Avoid merging the new default with a legacy `unit` source before migration.
            baseline = baseline.without("units")
        elif domain == "constraints":
            selected_document = (
                declared.document
                if isinstance(declared, Inline)
                else graph.document(graph.locator(declared.locator, owner))
                if isinstance(declared, File | Ref)
                else None
            )
            if (
                selected_document is not None
                and selected_document.get("schema") == "plaineda/constraints/1"
            ):
                baseline = Table((("csets", ()), ("schema", "plaineda/constraints/1")))
        resolved = resolve_document(
            graph,
            declared,
            baseline,
            owner=owner,
            resource_field={"artwork": "documents", "step": "models"}.get(domain, ""),
            locator=locate,
        )
        if domain == "design":
            resolved = replace(resolved, document=canonical_design_units(resolved.document))
        validate(resolved.document, str(resolved.path or owner))
        return Section(
            domain, resolved.document, resolved.path, resolved.resources, resolved.origins
        )

    sections: list[Section] = []
    for domain in DOMAINS:
        selected = resources.get(domain, "")
        context = graph.field_owner(resources, domain, manifest_path)
        sections.append(
            section_file(
                selected if isinstance(selected, Table) else File(text(selected)),
                domain,
                graph.owner(selected, context) if isinstance(selected, Table) else context,
            )
            if selected
            else Section(domain, blank(domain), None)
        )
    padstacks = [
        section_file(
            selected if isinstance(selected, Table) else File(text(selected)),
            "padstack",
            graph.owner(selected, manifest_path)
            if isinstance(selected, Table)
            else graph.field_owner(resources, "padstacks", manifest_path),
        )
        for selected in sequence(resources.get("padstacks", ()))
    ]
    artworks: list[tuple[Path, Artwork]] = []
    masters: list[PadMaster] = []
    artwork_section = next(section for section in sections if section.name == "artwork")
    artwork_rows: list[Table] = []
    artwork_resources: list[tuple[str, Path]] = []
    legacy_master_ids: dict[str, tuple[str, str]] = {}
    ordinary_layers: set[str] = set()
    for raw in sequence(artwork_section.document.get("documents")):
        item = table(raw)
        path = dict(artwork_section.resources)[resource_key(item)]
        if not path.is_file():
            raise PlainEDAError(
                "ARTWORK_NOT_FOUND", "A declared artwork file is missing.", str(path)
            )
        from plaineda.footprint.artwork import artwork_from_data

        raw_artwork = graph.resolve_table(path)
        role = text(item.get("role", "ARTWORK"))
        name = text(item.get("name", ""))
        if (
            item.get("id") is not None
            and raw_artwork.get("id") is not None
            and raw_artwork.get("id") != item.get("id")
        ):
            raise PlainEDAError(
                "ARTWORK_ID_MISMATCH", "Legacy Artwork identity differs from its manifest entry."
            )
        artwork = (
            artwork_from_data(raw_artwork)
            if role == "ARTWORK"
            else artwork_from_data(
                raw_artwork, identity=f"master:{role.casefold()}:{name.casefold()}"
            )
        )
        if role == "ARTWORK":
            from plaineda.footprint.artwork_io import by_layer

            leaves = by_layer((artwork,))
            if item.get("layer") is not None and (
                len(leaves) != 1 or leaves[0].layer != item.get("layer")
            ):
                raise PlainEDAError(
                    "ARTWORK_LAYER_MISMATCH", "Artwork differs from its declared layer.", str(path)
                )
            layers = {leaf.layer for leaf in leaves}
            if ordinary_layers & layers:
                raise PlainEDAError(
                    "DUPLICATE_ARTWORK_LAYER",
                    "Declare one ordinary artwork source per layer.",
                    sorted(ordinary_layers & layers)[0],
                )
            ordinary_layers.update(layers)
            if len(leaves) == 1:
                artwork = leaves[0]
                if item.get("id") is not None:
                    item = item.without("id").with_field("layer", artwork.layer)
            artworks.append((path, artwork))
        else:
            if item.get("layer") is not None:
                raise PlainEDAError("INVALID_MASTER_KIND", "A pad master selects its own key.")
            if role not in {"SHAPE", "FLASH"} or not name:
                raise PlainEDAError(
                    "INVALID_MASTER_KIND", "A named master needs a SHAPE/FLASH role and name."
                )
            master = PadMaster(name, role, artwork)
            if item.get("id") is not None:
                old_id = text(item.require("id"))
                previous = legacy_master_ids.get(old_id)
                if previous is not None and previous != (master.name, master.kind):
                    raise PlainEDAError(
                        "DUPLICATE_MASTER_ID", "A legacy master ID selects multiple masters."
                    )
                legacy_master_ids[old_id] = (master.name, master.kind)
            masters.append(master)
            if item.get("id") is not None:
                item = item.without("id")
        artwork_rows.append(item)
        artwork_resources.append((resource_key(item), path))
        inputs[path] = graph.observe(path)
    sections[sections.index(artwork_section)] = Section(
        artwork_section.name,
        artwork_section.document.with_field("documents", tuple(artwork_rows)),
        artwork_section.path,
        tuple(artwork_resources),
        artwork_section.origins,
    )

    def migrate_master_references(document: Table, *, assignments: bool = False) -> Table:
        if assignments:
            rows = sequence(document.get("assignments", ()))
            if not rows or not any(
                isinstance((target := table(raw).require("target")), str)
                and legacy_master_ids.get(target) is not None
                for raw in rows
            ):
                return document
            return document.with_field(
                "assignments",
                tuple(
                    row.with_field("target", mapped)
                    if isinstance((target := row.require("target")), str)
                    and (
                        mapped := next(
                            (
                                master.source_key
                                for master in masters
                                if legacy_master_ids.get(target) == (master.name, master.kind)
                            ),
                            target,
                        )
                    )
                    != target
                    else row
                    for raw in rows
                    for row in (table(raw),)
                ),
            )
        pads = sequence(document.get("pads", ()))
        changed: list[Table] = []
        for raw in pads:
            row = table(raw)
            shape = text(row.require("shape"))
            reference = text(row.get("master", ""))
            legacy = legacy_master_ids.get(reference)
            if legacy is not None:
                if legacy[1] != shape:
                    raise PlainEDAError(
                        "PAD_MASTER_KIND_MISMATCH",
                        "A legacy master reference selects another native role.",
                        reference,
                    )
                row = row.with_field("master", legacy[0])
            changed.append(row)
        return document.with_field("pads", tuple(changed)) if pads else document

    padstacks = [
        replace(section, document=migrate_master_references(section.document))
        for section in padstacks
    ]
    sections = [
        replace(
            section,
            document=migrate_master_references(section.document, assignments=True),
        )
        if section.name in {"properties", "constraints"}
        else section
        for section in sections
    ]
    step_section = next(section for section in sections if section.name == "step")
    for raw in sequence(step_section.document.get("models")):
        item = table(raw)
        path = dict(step_section.resources)[text(item.get("id"))]
        if not path.is_file():
            raise PlainEDAError("STEP_NOT_FOUND", "A declared STEP asset is missing.", str(path))
        payload = graph.read_bytes(path)
        inputs[path] = graph.observe(path)
        assets.append(Asset(text(item.get("id")), path, hashlib.sha256(payload).hexdigest()))
    # Standalone loads retain caller selection guards. Embedded definitions retain
    # the selection scope supplied by their owner, including forwarding documents.
    snapshot = graph.snapshot(scope) if nested else graph.snapshot()
    inputs.update(snapshot.publication_inputs)
    result = Footprint(
        root,
        EntityId(text(manifest.get("id"))),
        text(manifest.get("name")),
        manifest,
        tuple(sections),
        tuple(padstacks),
        tuple(artworks),
        tuple(assets),
        tuple(sorted(inputs.items(), key=lambda item: str(item[0]))),
        tuple(masters),
        snapshot,
        manifest_path,
    )
    validate_state(result)
    if any(content_digest(path) != expected for path, expected in result.inputs):
        raise PlainEDAError("INPUT_CHANGED", "Footprint changed while it was being loaded.")
    return result
