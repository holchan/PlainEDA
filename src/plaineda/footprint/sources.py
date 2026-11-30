"""Materialize shared Footprint values as portable, independently editable sources."""

from __future__ import annotations

import hashlib
import re
import shutil
from dataclasses import dataclass, field
from dataclasses import replace as updated
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import (
    Table,
    canonical_json,
    dumps,
    equal,
    freeze,
    sequence,
    table,
    text,
)
from plaineda.core.source_clone import Relocate, Rewritten, Visit
from plaineda.core.source_encoding import filenames
from plaineda.core.source_graph import Snapshot
from plaineda.core.transactions import Publication, content_digest
from plaineda.core.values import EntityId, Units
from plaineda.footprint import artwork_io
from plaineda.footprint.artwork import Artwork, Entity
from plaineda.footprint.constraints import Assignment as ConstraintAssignment
from plaineda.footprint.constraints import Constraints
from plaineda.footprint.contacts import (
    Padstack,
    Pin,
    Via,
    padstack_references,
    padstack_targets,
    pin_source_reference,
    via_source_reference,
)
from plaineda.footprint.electrical import Electrical
from plaineda.footprint.masters import PadMaster
from plaineda.footprint.materials import Library
from plaineda.footprint.package import (
    Asset,
    Footprint,
    blank,
    canonical_design_units,
    constraint_layer_context,
    read,
)
from plaineda.footprint.parameters import Settings, TextBlock
from plaineda.footprint.properties import Assignment, Definition
from plaineda.footprint.step import Model, Step
from plaineda.footprint.technology import Technology
from plaineda.footprint.text import (
    TEXT_REFERENCE_PREFIX,
    FontStyle,
    Text,
    TextReference,
    matching_text_ids,
    validate_font_style_references,
)


def _numbered_text(item: Text, block_numbers: dict[EntityId, int]) -> Text:
    if item.block_number is not None:
        return updated(item, block_number=item.block_number)
    if item.block is None:
        return item
    return updated(item, block_number=block_numbers.get(item.block))


def clone_document(value: Table, relocate: Relocate, visit: Visit) -> Rewritten:
    """Keep Footprint locator syntax in its domain, including owned shorthand and assets."""
    schema = text(value.get("schema", ""))
    handled: set[str] = set()
    if schema == "plaineda/footprint/1":
        domains = table(value.require("domains"))
        for key, child in domains.entries:
            if isinstance(child, str):
                domains = domains.with_field(key, relocate(child, "file"))
            elif key == "padstacks":
                domains = domains.with_field(
                    key,
                    tuple(
                        relocate(row, "file") if isinstance(row, str) else visit(row)
                        for row in sequence(child)
                    ),
                )
            else:
                domains = domains.with_field(key, visit(child))
        value = value.with_field("domains", domains)
        handled.add("domains")
    if schema == "plaineda/footprint-step/1" and value.get("models") is not None:
        value = value.with_field(
            "models",
            tuple(
                table(row).with_field("file", relocate(text(table(row).require("file")), "asset"))
                for row in sequence(value.get("models", ()))
            ),
        )
        handled.add("models")
    fields = {key for key, _ in value.entries}
    if (
        (fields & {"id", "layer"} or value.get("role") in {"SHAPE", "FLASH"} and "name" in fields)
        and fields & {"file", "ref"}
        and fields <= {"id", "layer", "file", "ref", "role", "name"}
        and value.get("role", "ARTWORK") in {"ARTWORK", "SHAPE", "FLASH"}
    ):
        kind = "file" if value.get("file") is not None else "ref"
        value = value.with_field(kind, relocate(text(value.require(kind)), kind))
        handled.add(kind)
    if schema.startswith("plaineda/footprint-") and value.get("source") is not None:
        inherited = text(value.require("source"))
        if inherited:
            value = value.with_field("source", relocate(inherited, "compose"))
        handled.add("source")
    return Rewritten(value, frozenset(handled))


@dataclass(frozen=True)
class Sources:
    """One shared source set; it makes no claim about native extraction coverage."""

    id: EntityId
    name: str
    design: Table
    technology: Technology
    padstacks: tuple[Padstack, ...]
    pins: tuple[Pin, ...]
    texts: tuple[Text, ...]
    artworks: tuple[Artwork, ...]
    settings: Settings
    text_blocks: tuple[TextBlock, ...]
    definitions: tuple[Definition, ...]
    assignments: tuple[Assignment, ...]
    masters: tuple[PadMaster, ...] = ()
    constraints: Constraints = Constraints()
    materials: Library = Library()
    electrical: Electrical = Electrical()
    step: Step = Step()
    assets: tuple[Asset, ...] = field(default=(), compare=False)
    vias: tuple[Via, ...] = ()
    font_styles: tuple[FontStyle, ...] = ()
    allegro_profile: str = "25.1-2025-s010"

    def __post_init__(self) -> None:
        # Dictionary declarations are keyed by name; declaration order has no meaning.
        object.__setattr__(
            self,
            "definitions",
            tuple(sorted(self.definitions, key=lambda item: item.name.casefold())),
        )
        object.__setattr__(
            self,
            "font_styles",
            tuple(
                sorted(
                    self.font_styles,
                    key=lambda item: (item.name.casefold(), item.name, item.font),
                )
            ),
        )
        style_names = tuple(item.name.casefold() for item in self.font_styles)
        if len(style_names) != len(set(style_names)):
            raise PlainEDAError("DUPLICATE_FONT_STYLE_NAME", "Font Style names must be unique.")
        validate_font_style_references(self.texts, self.font_styles)
        block_ids = tuple(block.id for block in self.text_blocks)
        if len(block_ids) != len(set(block_ids)):
            raise PlainEDAError("DUPLICATE_TEXT_BLOCK_ID", "Text Block source IDs must be unique.")
        block_numbers = tuple(block.index + 1 for block in self.text_blocks)
        if len(block_numbers) != len(set(block_numbers)):
            raise PlainEDAError(
                "DUPLICATE_TEXT_BLOCK_NUMBER", "A native Text Block number may be defined once."
            )
        block_names = tuple(block.name.casefold() for block in self.text_blocks if block.name)
        if len(block_names) != len(set(block_names)):
            raise PlainEDAError("DUPLICATE_TEXT_BLOCK_NAME", "Text Block names must be unique.")
        blocks_by_id = {block.id: block for block in self.text_blocks}
        for item in self.texts:
            if item.block is None:
                continue
            block = blocks_by_id.get(item.block)
            if block is None:
                raise PlainEDAError(
                    "TEXT_BLOCK_NOT_FOUND",
                    "Text references an undeclared numeric Text Block.",
                    item.block.value,
                )
            if item.block_number is not None and item.block_number != block.index + 1:
                raise PlainEDAError(
                    "TEXT_BLOCK_NUMBER_MISMATCH",
                    "Text Block reference and its native number disagree.",
                    item.id.value,
                )
        if self.assignments:
            all_entity_ids: list[str] = [
                entity.id.value
                for artwork in (*self.artworks, *(master.artwork for master in self.masters))
                for entity in artwork.entities
                if entity.id is not None
            ]
            for assignment in self.assignments:
                target = assignment.target
                count = all_entity_ids.count(target)
                if count > 1:
                    raise PlainEDAError(
                        "AMBIGUOUS_ASSIGNMENT_TARGET",
                        f"Assignment target '{target}' matches multiple entities "
                        f"({count} owners) across artworks.",
                    )

        owners: dict[str, list[Assignment]] = {}
        artwork_ids = {
            entity.id.value
            for artwork in (*self.artworks, *(master.artwork for master in self.masters))
            for entity in artwork.entities
            if entity.id is not None
        }
        for assignment in self.assignments:
            if assignment.target in artwork_ids:
                owners.setdefault(assignment.target, []).append(assignment)
        if owners:

            def bind(artwork: Artwork) -> Artwork:
                entities: list[Entity] = []
                for entity in artwork.entities:
                    seen_prop_names: set[str] = set()
                    for name, _ in entity.properties.entries:
                        cf = name.casefold()
                        if cf in seen_prop_names:
                            raise PlainEDAError(
                                "ARTWORK_PROPERTY_COLLISION",
                                f"Casefold colliding inline property '{name}' "
                                f"in entity {entity.id}.",
                            )
                        seen_prop_names.add(cf)
                    rows = {
                        name.casefold(): (name, value) for name, value in entity.properties.entries
                    }
                    for assignment in owners.get(
                        entity.id.value if entity.id is not None else "", ()
                    ):
                        key = assignment.property.casefold()
                        previous = rows.get(key)
                        if previous is not None and previous[1] != assignment.value:
                            raise PlainEDAError(
                                "ARTWORK_PROPERTY_CONFLICT",
                                "An artwork property has conflicting owners.",
                                assignment.property,
                            )
                        rows[key] = (assignment.property, assignment.value)
                    properties = Table(tuple(sorted(rows.values())))
                    entities.append(updated(entity, properties=properties))
                return artwork.with_entities(tuple(entities))

            object.__setattr__(self, "artworks", tuple(bind(item) for item in self.artworks))
            object.__setattr__(
                self,
                "masters",
                tuple(updated(master, artwork=bind(master.artwork)) for master in self.masters),
            )
            object.__setattr__(
                self,
                "assignments",
                tuple(item for item in self.assignments if item.target not in artwork_ids),
            )
        if any(item.target in artwork_ids for item in self.constraints.assignments):
            raise PlainEDAError(
                "ARTWORK_CONSTRAINT_TARGET_UNSUPPORTED",
                "A native constraint target needs an observable natural owner before "
                "Artwork IDs can be removed.",
            )

    @property
    def units(self) -> Units:
        accuracy = self.design.require("accuracy")
        if type(accuracy) is not int:
            raise PlainEDAError("INVALID_ACCURACY", "Accuracy must be an integer.")
        name = self.design.get("units", self.design.get("unit"))
        return Units(text(name), accuracy)

    @classmethod
    def empty(cls, identity: EntityId, name: str, units: Units) -> Sources:
        design = (
            blank("design")
            .without("source")
            .with_field("units", units.name)
            .with_field("accuracy", units.accuracy)
        )
        return cls(
            identity,
            name,
            design,
            Technology.read(blank("technology")),
            (),
            (),
            (),
            (),
            Settings(),
            (),
            (),
            (),
        )

    @classmethod
    def resolved(cls, footprint: Footprint) -> Sources:
        """Encode effective typed state; intentional sharing is retained by graph cloning."""
        technology = Technology.read(footprint.section("technology"))
        layers, eligible = constraint_layer_context(technology)
        text_blocks = TextBlock.read_all(footprint.section("parameters"))
        font_styles = FontStyle.read_all(footprint.section("text"))
        text_blocks_by_number = {block.index + 1: block.id for block in text_blocks}
        texts = tuple(
            updated(item, block=text_blocks_by_number.get(item.block_number, item.block))
            if item.block_number is not None
            else item
            for item in Text.read_all(footprint.section("text"))
        )
        return cls(
            footprint.id,
            footprint.name,
            _canonical_design(footprint.section("design")),
            technology,
            tuple(Padstack.read(item.document) for item in footprint.padstacks),
            Pin.read_all(footprint.section("pins")),
            texts,
            tuple(artwork for _, artwork in footprint.artworks),
            Settings.read(footprint.section("parameters")),
            text_blocks,
            Definition.read_all(footprint.section("properties")),
            Assignment.read_all(footprint.section("properties")),
            masters=footprint.masters,
            constraints=Constraints.read(
                footprint.section("constraints"), layers=layers, eligible_layers=eligible
            ),
            materials=Library.read(footprint.section("materials")),
            electrical=Electrical.read(footprint.section("electrical")),
            step=Step.read(footprint.section("step")),
            assets=footprint.assets,
            vias=Via.read_all(footprint.section("pins")),
            font_styles=font_styles,
            allegro_profile=text(
                table(footprint.manifest.require("requires")).require("allegro_profile")
            ),
        )

    def documents(self) -> tuple[tuple[str, Table], ...]:
        text_id_counts: dict[str, int] = {}
        for item in self.texts:
            text_id_counts[item.id.value] = text_id_counts.get(item.id.value, 0) + 1
        for assignment in self.assignments:
            if text_id_counts.get(assignment.target, 0) > 1:
                raise PlainEDAError(
                    "AMBIGUOUS_TEXT_OWNER_REFERENCE",
                    f"Duplicate text ID '{assignment.target}' "
                    "cannot be targeted uniquely by assignment.",
                    assignment.target,
                )
        padstacks = tuple(self.padstacks)
        owner_references: dict[str, str] = {}
        factual_references: dict[str, str] = {}
        reference_counts: dict[str, int] = {}
        for pin in self.pins:
            if pin.id.value in owner_references:
                raise PlainEDAError(
                    "DUPLICATE_ID", "Duplicate contact owner identity.", pin.id.value
                )
            reference = pin_source_reference(pin, padstacks)
            factual_references[pin_source_reference(pin)] = reference
            owner_references[pin.id.value] = reference
            reference_counts[reference] = reference_counts.get(reference, 0) + 1
        for via in self.vias:
            if via.id.value in owner_references:
                raise PlainEDAError(
                    "DUPLICATE_ID", "Duplicate contact owner identity.", via.id.value
                )
            reference = via_source_reference(via, padstacks)
            factual_references[via_source_reference(via)] = reference
            owner_references[via.id.value] = reference
            reference_counts[reference] = reference_counts.get(reference, 0) + 1

        master_targets = {master.id.value: master.source_key for master in self.masters}

        def owner_source_target(target: str) -> str:
            reference = master_targets.get(
                target, owner_references.get(target, factual_references.get(target, target))
            )
            if reference_counts.get(reference, 0) > 1:
                raise PlainEDAError(
                    "AMBIGUOUS_CONTACT_OWNER_REFERENCE",
                    "A legacy Pin/Via owner reference cannot be represented uniquely in source.",
                    reference,
                    "Give the owner a real native name/number or preserve the source unchanged.",
                )
            return reference

        block_numbers = {block.id: block.index + 1 for block in self.text_blocks}
        normalized_texts = tuple(
            item if item.font_style is not None else _numbered_text(item, block_numbers)
            for item in self.texts
        )
        references = {
            item.id.value: TextReference.for_text(item, block_numbers) for item in normalized_texts
        }
        text_groups: dict[str, list[str]] = {}
        for identity, reference in references.items():
            text_groups.setdefault(reference.key, []).append(identity)

        def relation_texts(target: str) -> tuple[str, ...]:
            if target.startswith(TEXT_REFERENCE_PREFIX):
                return matching_text_ids(target, normalized_texts, block_numbers)
            return (target,) if target in references else ()

        relation_profiles: dict[str, set[str]] = {identity: set() for identity in references}
        for assignment in self.assignments:
            relation = canonical_json((assignment.property.casefold(), assignment.value))
            for identity in relation_texts(assignment.target):
                relation_profiles[identity].add("property:" + relation)
        constraint_definitions = {item.id: item for item in self.constraints.definitions}
        for assignment in self.constraints.assignments:
            definition = constraint_definitions.get(assignment.definition)
            if definition is None:
                raise PlainEDAError(
                    "CONSTRAINT_REFERENCE_MISSING", "A Text constraint definition is missing."
                )
            relation = canonical_json((definition.family, definition.name.casefold()))
            for identity in relation_texts(assignment.target):
                relation_profiles[identity].add("constraint:" + relation)

        for identities in text_groups.values():
            if len({frozenset(relation_profiles[identity]) for identity in identities}) > 1:
                raise PlainEDAError(
                    "AMBIGUOUS_TEXT_OWNER_REFERENCE",
                    "Indistinguishable Text occurrences have different "
                    "property or constraint owners.",
                    references[identities[0]].key,
                    "Preserve the source unchanged; these native Text facts "
                    "cannot distinguish the owners.",
                )

        def source_target(target: str) -> str:
            if target.startswith(TEXT_REFERENCE_PREFIX):
                relation_texts(target)
                return target
            if target in references:
                return references[target].key
            if target.startswith("text:runtime:"):
                raise PlainEDAError(
                    "TEXT_REFERENCE_NOT_FOUND",
                    "A native Text relation refers to an occurrence absent from the source set.",
                    target,
                )
            return owner_source_target(target)

        def source_property_assignments() -> tuple[Assignment, ...]:
            by_owner: dict[tuple[str, str], Assignment] = {}
            for item in self.assignments:
                target = source_target(item.target)
                key = (target, item.property.casefold())
                previous = by_owner.get(key)
                if previous is not None and (previous.property.casefold(), previous.value) != (
                    item.property.casefold(),
                    item.value,
                ):
                    raise PlainEDAError(
                        "AMBIGUOUS_TEXT_OWNER_REFERENCE",
                        "One source Text selector would receive conflicting native assignments.",
                        target,
                    )
                if previous is None:
                    by_owner[key] = updated(item, target=target)
            return tuple(
                sorted(by_owner.values(), key=lambda item: canonical_json(item.document()))
            )

        def source_constraint_assignments() -> tuple[ConstraintAssignment, ...]:
            by_owner: dict[tuple[str, str], ConstraintAssignment] = {}
            for item in self.constraints.assignments:
                target = source_target(item.target)
                definition = constraint_definitions[item.definition]
                key = (target, definition.family.casefold())
                previous = by_owner.get(key)
                if previous is not None and previous.definition != item.definition:
                    raise PlainEDAError(
                        "AMBIGUOUS_TEXT_OWNER_REFERENCE",
                        "One source Text selector would receive conflicting "
                        "constraint assignments.",
                        target,
                    )
                if previous is None:
                    by_owner[key] = updated(item, target=target)
            return tuple(
                sorted(by_owner.values(), key=lambda item: canonical_json(item.document()))
            )

        property_assignments = source_property_assignments()
        constraint_assignments = source_constraint_assignments()
        text_rows = tuple(
            document
            for _, document in sorted(
                (
                    (canonical_json(document), document)
                    for document in (item.source_document() for item in normalized_texts)
                ),
                key=lambda pair: pair[0],
            )
        )
        contacts = (
            blank("pins")
            .without("source")
            .with_field(
                "pins",
                tuple(
                    item.source_document() for item in sorted(self.pins, key=pin_source_reference)
                ),
            )
        )
        if self.vias:
            contacts = contacts.with_field(
                "vias",
                tuple(
                    item.document()
                    for item in sorted(
                        self.vias, key=lambda value: via_source_reference(value, padstacks)
                    )
                ),
            )
        text_document = blank("text").without("source").with_field("texts", text_rows)
        if self.font_styles:
            text_document = text_document.with_field(
                "font_styles", tuple(item.document() for item in self.font_styles)
            )
        documents = (
            ("design", _canonical_design(self.design)),
            ("technology", self.technology.document()),
            ("materials", self.materials.document()),
            ("pins", contacts),
            ("text", text_document),
            ("parameters", self.settings.document(self.text_blocks)),
            (
                "constraints",
                self.technology.targets(
                    updated(
                        self.constraints,
                        assignments=constraint_assignments,
                    ).document()
                ),
            ),
            (
                "electrical",
                updated(
                    self.electrical,
                    relations=tuple(
                        updated(
                            item,
                            members=tuple(
                                EntityId(source_target(member.value)) for member in item.members
                            ),
                        )
                        for item in self.electrical.relations
                    ),
                ).document(),
            ),
            ("step", self.step.document()),
            (
                "properties",
                self.technology.targets(
                    blank("properties")
                    .without("source")
                    .with_field("definitions", tuple(item.document() for item in self.definitions))
                    .with_field(
                        "assignments",
                        tuple(item.document() for item in property_assignments),
                    )
                ),
            ),
        )
        return tuple(
            (name, padstack_targets(padstack_references(document, self.padstacks), self.padstacks))
            for name, document in documents
        )

    def write(
        self,
        destination: Path,
        state: Path,
        *,
        replace: bool = False,
        inputs: tuple[tuple[Path, str], ...] = (),
    ) -> Footprint:
        """Validate the whole package before publishing; retain previous generations."""
        return self._write(destination, state, replace=replace, inputs=inputs)

    def write_extracted(
        self,
        destination: Path,
        state: Path,
        *,
        inputs: tuple[tuple[Path, str], ...] = (),
        project_snapshot: Snapshot | None = None,
        keep_previous: bool = False,
    ) -> Footprint:
        """Publish extracted Footprint sources with canonical-identity protection."""
        return self._write(
            destination,
            state,
            replace=True,
            inputs=inputs,
            project_snapshot=project_snapshot,
            extraction_identity=True,
            keep_previous=keep_previous,
        )

    def _write(
        self,
        destination: Path,
        state: Path,
        *,
        replace: bool,
        inputs: tuple[tuple[Path, str], ...],
        project_snapshot: Snapshot | None = None,
        extraction_identity: bool = False,
        keep_previous: bool = True,
    ) -> Footprint:
        if not self.name.strip() or any(ord(character) < 32 for character in self.name):
            raise PlainEDAError("INVALID_NAME", "A Footprint requires a display name.")
        if any(artwork.units != self.units for artwork in self.artworks):
            raise PlainEDAError("ARTWORK_UNITS_MISMATCH", "Artwork units differ from the design.")
        for art in self.artworks:
            for ent in art.entities:
                seen_props: set[str] = set()
                for name, _ in ent.properties.entries:
                    cf = name.casefold()
                    if cf in seen_props:
                        raise PlainEDAError(
                            "ARTWORK_PROPERTY_COLLISION",
                            f"Casefold colliding inline property '{name}' in entity {ent.id}.",
                        )
                    seen_props.add(cf)
        assets = {asset.id: asset for asset in self.assets}
        if len(assets) != len(self.assets) or set(assets) != {
            model.id.value for model in self.step.models
        }:
            raise PlainEDAError(
                "ASSET_OWNERSHIP_MISMATCH",
                "Every STEP model needs exactly one resolved asset.",
            )
        guarded = dict(inputs)
        if project_snapshot is not None:
            for path, digest in project_snapshot.publication_inputs:
                previous = guarded.get(path)
                if previous is not None and previous != digest:
                    raise PlainEDAError(
                        "INPUT_CHANGED", "A selected input changed before publication.", str(path)
                    )
                guarded[path] = digest
        for asset in self.assets:
            _verify_asset(asset)
            fingerprint = content_digest(asset.path)
            if asset.path in guarded and guarded[asset.path] != fingerprint:
                raise PlainEDAError(
                    "INPUT_CHANGED", "A declared asset has changed.", str(asset.path)
                )
            guarded[asset.path] = fingerprint
        with Publication(
            destination,
            state,
            replace=replace,
            inputs=tuple(guarded.items()),
            input_guard=(
                project_snapshot.verify_bindings if project_snapshot is not None else None
            ),
            keep_previous=keep_previous,
        ) as publication:
            if extraction_identity and publication.initial != "absent":
                self._require_same_extraction_identity(destination)
            self.stage(publication.staged)
            publication.commit(read)
        return read(destination)

    def _require_same_extraction_identity(self, destination: Path) -> None:
        if not destination.is_dir():
            raise PlainEDAError(
                "EXTRACTION_DESTINATION_INVALID",
                "The occupied destination is not a canonical Footprint package directory.",
                str(destination),
                "Choose another destination or move a complete Footprint package into place.",
            )
        try:
            existing = read(destination)
        except (OSError, PlainEDAError) as error:
            raise PlainEDAError(
                "EXTRACTION_DESTINATION_INVALID",
                "The occupied destination is not a valid canonical Footprint package.",
                str(destination),
                "Choose another destination or repair the existing Footprint package first.",
            ) from error

        previous_id = existing.id.value
        selected_id = self.id.value
        if previous_id == selected_id:
            return
        if previous_id.casefold() == selected_id.casefold():
            code = "EXTRACTION_IDENTITY_CASE_COLLISION"
            message = "The existing Footprint identity differs only by letter case."
        else:
            code = "EXTRACTION_IDENTITY_MISMATCH"
            message = "The destination belongs to a different Footprint identity."
        raise PlainEDAError(
            code,
            message,
            str(destination),
            "Extract to another destination; only an exact canonical identity can be replaced.",
        )

    def stage(self, target: Path) -> None:
        """Write the canonical package inside caller-owned transaction staging."""
        assets = {asset.id: asset for asset in self.assets}
        target.mkdir()
        bundle = target / "footprint.sources"
        bundle.mkdir()
        domains: dict[str, object] = {}
        for name, document in self.documents():
            if document.get("source") == "":
                document = document.without("source")
            if name != "design" and equal(
                document.without("source"), blank(name).without("source")
            ):
                continue
            if name == "step" and self.step.models:
                document = self._stage_step(bundle, assets).document()
            domains[name] = "footprint.sources/" + name + ".toml"
            (bundle / (name + ".toml")).write_text(dumps(document), encoding="utf-8", newline="\n")
        if self.padstacks:
            declared_padstacks: list[str] = []
            domains["padstacks"] = declared_padstacks
            (bundle / "padstacks").mkdir()
            names = filenames(tuple((recipe.name, recipe.name) for recipe in self.padstacks))
            for recipe in self.padstacks:
                path = bundle / "padstacks" / names[recipe.name]
                path.write_text(dumps(recipe.document()), encoding="utf-8", newline="\n")
                declared_padstacks.append(path.relative_to(target).as_posix())
        artworks = artwork_io.by_layer(self.artworks)
        if artworks or self.masters:
            rows: list[Table] = []
            names = filenames(
                tuple((master.source_key, master.name) for master in self.masters),
                reserved=("artwork.toml",),
            )
            layer_paths = _layer_paths(artworks)
            for artwork in artworks:
                filename = "artwork/layers/" + layer_paths[artwork.layer]
                artwork_io.write_sources(bundle / filename, artwork)
                rows.append(table(freeze({"layer": artwork.layer, "file": filename})))
            for master in self.masters:
                filename = "artwork/masters/" + names[master.source_key]
                artwork_io.write_sources(bundle / filename, master.artwork)
                rows.append(master.document(filename))
            document = blank("artwork").without("source").with_field("documents", tuple(rows))
            (bundle / "artwork.toml").write_text(dumps(document), encoding="utf-8", newline="\n")
            domains["artwork"] = "footprint.sources/artwork.toml"
        manifest = table(
            freeze(
                {
                    "schema": "plaineda/footprint/1",
                    "id": self.id.value,
                    "name": self.name,
                    "requires": {"allegro_profile": self.allegro_profile},
                    "domains": domains,
                }
            )
        )
        (target / "footprint.toml").write_text(dumps(manifest), encoding="utf-8", newline="\n")

    def _stage_step(self, target: Path, assets: dict[str, Asset]) -> Step:
        """Copy resolved bytes; source locators are never interpreted against the CWD."""
        (target / "assets").mkdir()
        models: list[Model] = []
        for model in self.step.models:
            asset = assets[model.id.value]
            suffix = asset.path.suffix.lower()
            filename = asset.sha256 + (suffix if suffix in {".step", ".stp"} else ".step")
            path = target / "assets" / filename
            shutil.copyfile(asset.path, path)
            _verify_asset(updated(asset, path=path))
            models.append(updated(model, file="assets/" + filename))
        return Step(tuple(models))


def _canonical_design(document: Table) -> Table:
    """Read the legacy singular key, but emit only the authoritative v1 spelling."""
    return canonical_design_units(document)


def _layer_paths(artworks: tuple[Artwork, ...]) -> dict[str, str]:
    def slug(name: str) -> str:
        return re.sub(r"[^a-z0-9_.-]+", "_", name.lower()).strip("._") or "layer"

    classes = sorted({artwork.layer.split("/")[0] for artwork in artworks})
    folders = filenames(tuple((name, slug(name)) for name in classes))
    result: dict[str, str] = {}
    for name in classes:
        layers = tuple(art.layer for art in artworks if art.layer.split("/")[0] == name)
        leaves = filenames(tuple((layer, slug(layer.split("/")[1])) for layer in layers))
        for layer in layers:
            result[layer] = folders[name].removesuffix(".toml") + "/" + leaves[layer]
    return result


def _verify_asset(asset: Asset) -> None:
    if not asset.path.is_file():
        raise PlainEDAError("ASSET_NOT_FOUND", "A declared asset is missing.", str(asset.path))
    if asset.path.is_symlink() or asset.path.is_junction():
        raise PlainEDAError(
            "SYMLINK_NOT_ALLOWED", "An asset must be a regular file.", str(asset.path)
        )
    with asset.path.open("rb") as stream:
        observed = hashlib.file_digest(stream, "sha256").hexdigest()
    if observed != asset.sha256:
        raise PlainEDAError("INPUT_CHANGED", "An asset differs from its snapshot.", str(asset.path))
