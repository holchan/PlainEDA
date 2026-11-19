"""Build supported canonical semantics and require independent persistence evidence."""

from __future__ import annotations

import shutil
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path as FilePath

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, canonical_json, dumps, equal, sequence, table
from plaineda.core.document import text as source_text
from plaineda.core.transactions import Publication, content_digest
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import (
    Entity,
    Point,
)
from plaineda.footprint.artwork_io import by_layer
from plaineda.footprint.constraints import Constraints
from plaineda.footprint.contacts import (
    PadContext,
    Padstack,
    Pin,
    Via,
    contact_reference_matches,
)
from plaineda.footprint.electrical import Electrical
from plaineda.footprint.materials import Library as MaterialLibrary
from plaineda.footprint.package import Footprint, blank, constraint_layer_context
from plaineda.footprint.parameters import Settings, TextBlock
from plaineda.footprint.properties import Definition
from plaineda.footprint.step import Step
from plaineda.footprint.technology import Technology
from plaineda.footprint.text import FontStyle, Text
from plaineda.native.allegro import (
    artwork_plan,
    artwork_reader,
    automatic_keepouts,
    constraints,
    contact_reader,
    contacts,
    curves,
    families,
    fontstyles,
    layer_state,
    master_compiler,
    master_reader,
    materials,
    padstack_xml,
    presentation_reader,
    properties,
    settings,
    shape_parameters,
    source_comparator,
    step,
    text,
    textblocks,
    vias,
)
from plaineda.native.allegro import electrical as native_electrical
from plaineda.native.allegro import observation as native_observation
from plaineda.native.allegro import technology as native_technology
from plaineda.native.allegro.artwork_plan import point, unsupported
from plaineda.native.allegro.artwork_runtime import handle as artwork_handle
from plaineda.native.allegro.artwork_verifier import verify as verify_artwork
from plaineda.native.allegro.assets import Resource
from plaineda.native.allegro.contacts import native_point
from plaineda.native.allegro.contacts import (
    related as objects_related,
)
from plaineda.native.allegro.geometry_comparator import Normalization
from plaineda.native.allegro.identity_requirements import artwork_ids, constraint_state
from plaineda.native.allegro.names import NativeName
from plaineda.native.allegro.observation import (
    Fields,
    Foreign,
    NativeObject,
    Observation,
    observe,
)
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.profile import require as require_profile
from plaineda.native.allegro.property_owners import assignments as property_assignments
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.skill import string

NATIVE_UNITS = {"mm": "millimeters", "mil": "mils", "in": "inches", "um": "microns"}
NATIVE_ACCURACY_RANGES = {"mm": (1, 4), "mil": (0, 4), "in": (2, 4), "um": (0, 4)}


def require_certified_accuracy(units: Units) -> None:
    """Require a documented Allegro Footprint geometry-build profile."""
    minimum, maximum = NATIVE_ACCURACY_RANGES[units.name]
    if not minimum <= units.accuracy <= maximum:
        raise PlainEDAError(
            "NATIVE_ACCURACY_NOT_CERTIFIED",
            f"Allegro 25.1 Footprint geometry is not certified for "
            f"{units.name}/{units.accuracy}; the documented range is "
            f"{minimum}–{maximum}.",
            f"design.units={units.name}, design.accuracy={units.accuracy}",
            "Keep the source unchanged and select a documented design grid. "
            "Extraction may quantize only when an explicit target is requested "
            "and its loss report is retained.",
        )


def _constraint_state(footprint: Footprint) -> Constraints:
    return constraint_state(footprint)


def plan(footprint: Footprint, curve_tolerance: Decimal | None = None) -> str:
    """Reject unsupported required state before launching or publishing anything."""
    require_profile(
        source_text(table(footprint.manifest.require("requires")).require("allegro_profile"))
    )
    for section in footprint.sections:
        if section.name in {
            "design",
            "artwork",
            "pins",
            "text",
            "properties",
            "technology",
            "constraints",
            "materials",
            "electrical",
            "step",
        }:
            continue
        if section.name == "parameters":
            continue
        if not equal(section.document.without("source"), blank(section.name).without("source")):
            raise unsupported(
                f"Native {section.name} construction is not available yet.", section.name
            )
    units = footprint.units
    step_state = Step.read(footprint.section("step"))
    placed_vias = Via.read_all(footprint.section("pins"))
    if placed_vias and families.selected(footprint.section("design")) != "PACKAGE":
        raise unsupported("Standalone via construction is characterized for PACKAGE.", "pins.vias")
    if step_state.models and families.selected(footprint.section("design")) != "PACKAGE":
        raise unsupported("STEP cache construction is characterized for PACKAGE drawings.", "step")
    for master in footprint.masters:
        master_compiler.plan(footprint, master)
    require_certified_accuracy(units)
    design = footprint.section("design")
    extents = table(design.get("extents"))
    low = Point(
        Decimal(text_number(extents.require("min_x"))),
        Decimal(text_number(extents.require("min_y"))),
    )
    high = Point(
        Decimal(text_number(extents.require("max_x"))),
        Decimal(text_number(extents.require("max_y"))),
    )
    lines = [
        '(setq pedaEntities (makeTable "plaineda_entities" nil))',
        *families.plan(design),
        f"(axlDBChangeDesignUnits {string(NATIVE_UNITS[units.name])} {units.accuracy} nil)",
        f"(unless (axlDBChangeDesignExtents (list {point(low, units)} {point(high, units)}))",
        '  (error "DESIGN_EXTENTS_FAILED"))',
    ]
    blocks = TextBlock.read_all(footprint.section("parameters"))
    styles = FontStyle.read_all(footprint.section("text"))
    definitions = Definition.read_all(footprint.section("properties"))
    pins = Pin.read_all(footprint.section("pins"))
    padstack_recipes = tuple(Padstack.read(section.document) for section in footprint.padstacks)

    def bind_contact_target(target: str) -> str:
        owners = contact_reference_matches(target, pins, placed_vias, padstack_recipes)
        if len(owners) > 1:
            raise PlainEDAError(
                "AMBIGUOUS_CONTACT_OWNER_REFERENCE",
                "A Pin/Via selector resolves to more than one native owner.",
                target,
            )
        return owners[0].value if owners else target

    master_targets = {master.source_key: master.id.value for master in footprint.masters}

    def bind_native_target(target: str) -> str:
        return master_targets.get(target, bind_contact_target(target))

    assignments = tuple(
        replace(item, target=bind_native_target(item.target))
        for item in property_assignments(footprint)
    )
    raw_constraint_state = _constraint_state(footprint)
    constraint_state = replace(
        raw_constraint_state,
        assignments=tuple(
            replace(item, target=bind_native_target(item.target))
            for item in raw_constraint_state.assignments
        ),
    )
    texts = Text.read_all(footprint.section("text"))
    text_owner_ids = {item.id.value for item in texts}
    unsupported_text_constraints = tuple(
        item for item in constraint_state.assignments if item.target in text_owner_ids
    )
    if unsupported_text_constraints:
        relation = unsupported_text_constraints[0]
        raise PlainEDAError(
            "NATIVE_TEXT_RELATION_UNAVAILABLE",
            "This Allegro build path cannot prove a persisted standalone Text constraint owner.",
            relation.target,
            "Keep the source unchanged; Text-local constraint ownership needs a "
            "characterized native route.",
        )
    keyed_targets = {item.target for item in (*assignments, *constraint_state.assignments)}
    keyed_text_ids = frozenset(item.id.value for item in texts if item.id.value in keyed_targets)
    lines.extend(properties.definitions_plan(definitions))
    technology = Technology.read(footprint.section("technology"))
    lines.extend(native_technology.plan(technology))
    lines.extend(materials.plan(MaterialLibrary.read(footprint.section("materials"))))
    electrical_state = Electrical.read(footprint.section("electrical"))
    lines.extend(native_electrical.plan(electrical_state))
    constraint_layers, eligible_constraint_layers = constraint_layer_context(technology)
    lines.extend(
        constraints.plan(
            constraint_state,
            units=units,
            layers=constraint_layers,
            eligible_layers=eligible_constraint_layers,
        )
    )
    available_blocks = {block.index + 1 for block in blocks} | set(range(1, 17))
    for pin in pins:
        if (
            pin.kind == "NUMBERED" or pin.empty_text
        ) and pin.presentation.block not in available_blocks:
            raise unsupported(
                "Number text needs its text-block definition in parameters.toml.", pin.id.value
            )
    lines.extend(textblocks.plan(blocks, units))
    lines.extend(fontstyles.plan(styles, units))
    lines.extend(text.plan(texts, blocks, units, keyed_text_ids, styles=styles))
    pad_context = PadContext(
        tuple(layer.name for layer in technology.stackup if layer.kind in {"CONDUCTOR", "PLANE"})
        or ("TOP", "BOTTOM"),
        tuple(layer.name.split("/")[1] for layer in technology.layers if layer.kind == "PAD_MASK"),
    )
    lines.extend(
        contacts.plan(
            padstack_recipes,
            pins,
            units,
            pad_context,
            footprint.masters,
        )
    )
    lines.extend(native_electrical.assignments_plan(electrical_state))
    lines.extend(
        vias.plan(
            placed_vias,
            padstack_recipes,
            units,
            constraint_state.assignments,
        )
    )
    lines.extend(
        artwork_plan.plan(
            footprint.artworks,
            units,
            curve_tolerance,
        )
    )
    lines.extend(constraints.assignments_plan(constraint_state))
    for master in footprint.masters:
        lines.append(
            f"(setq pedaMaster (car (setof item (axlDBGetDesign)->symdefs "
            f"and(equal(upperCase(item->name) upperCase({string(master.name)})) "
            f"equal(upperCase(item->type) {string(master.kind)})))))"
        )
        lines.append('(unless pedaMaster (error "MASTER_OWNER_MISSING"))')
        lines.append(f"(setarray pedaEntities {string(master.id.value)} pedaMaster)")
    master_entities = {
        artwork_handle(entity) for master in footprint.masters for entity in master.artwork.entities
    }
    lines.extend(
        properties.assignments_plan(
            tuple(item for item in assignments if item.target not in master_entities), definitions
        )
    )
    lines.extend(
        settings.plan(
            Settings.read(footprint.section("parameters")),
            units,
            tuple(Padstack.read(item.document) for item in footprint.padstacks),
            pad_context,
        )
    )
    lines.extend(
        shape_parameters.plan(
            Settings.read(footprint.section("parameters")).shapes,
            units,
            Technology.read(footprint.section("technology")),
        )
    )
    lines.extend(step.plan(step_state, units))
    lines.append(
        '(unless (axlSaveDesign ?design "result.dra" ?noMru t ?noConfirm t) (error "SAVE_FAILED"))'
    )
    return "\n".join(lines) + "\n"


def text_number(value: Value) -> str:
    if isinstance(value, bool) or not isinstance(value, int | Decimal):
        raise PlainEDAError("INVALID_NUMBER", "An exact numeric coordinate is required.")
    return str(value)


def verify(
    footprint: Footprint,
    observation: Observation,
    curve_tolerance: Decimal | None = None,
    *,
    recovered_step: step.Recovered | None = None,
) -> tuple[Normalization, ...]:
    families.verify(footprint.section("design"), observation.design_type)
    step_state = Step.read(footprint.section("step"))
    step.verify_mapping(step_state, observation, footprint.units)
    if step_state.models and recovered_step is None:
        raise PlainEDAError(
            "NATIVE_STEP_ASSET_MISSING", "STEP verification requires an independent neutral export."
        )
    step_notes = (
        step.verify_assets(
            step_state, footprint.assets, recovered_step.state, recovered_step.assets
        ).normalizations
        if recovered_step is not None
        else ()
    )
    parameters = dict(observation.parameters)
    root = observation.object(observation.root).attributes
    for relation in (
        "groups",
        "components",
    ):
        if root.get(relation) is not None:
            raise PlainEDAError(
                "NATIVE_UNEXPECTED_STATE", "Output contains an unplanned native relation.", relation
            )
    native_nets = tuple(
        item for item in observation.objects if item.attributes.get("objType") == "net"
    )
    electrical_state = Electrical.read(footprint.section("electrical"))
    named = {net.name for net in electrical_state.nets}
    if any(
        item.attributes.get("name") not in named | {""}
        or item.attributes.get("name") == ""
        and item.properties is not None
        for item in native_nets
    ):
        raise PlainEDAError(
            "NATIVE_UNEXPECTED_STATE", "Unexpected authored electrical state.", "nets"
        )
    unnamed = {item.locator for item in native_nets}
    for item in observation.objects:
        attributes = dict(item.attributes.entries)
        net = attributes.get("net")
        if isinstance(net, Foreign) and net.representation not in unnamed:
            raise PlainEDAError(
                "NATIVE_UNEXPECTED_STATE", "Unplanned native net association.", item.locator
            )
    design: Fields = parameters["paramDesign"]
    units = footprint.units
    observed_masters = master_reader.read(observation, units, footprint.id)
    master_normalizations = source_comparator.masters(
        footprint.masters, observed_masters.values, observed_masters.frames
    )
    if (
        design.get("units") != NATIVE_UNITS[units.name]
        or design.get("accuracy") != units.accuracy
        or design.get("DBUperUU") != 10**units.accuracy
    ):
        raise PlainEDAError(
            "NATIVE_UNIT_MISMATCH", "Reopened output changed the unit/grid contract."
        )
    extents = table(footprint.section("design").get("extents"))
    bounds = design.get("bBox")
    expected = (
        (
            Decimal(text_number(extents.require("min_x"))),
            Decimal(text_number(extents.require("min_y"))),
        ),
        (
            Decimal(text_number(extents.require("max_x"))),
            Decimal(text_number(extents.require("max_y"))),
        ),
    )
    if not isinstance(bounds, tuple) or tuple(
        native_point(point, units) for point in bounds
    ) != tuple(Point(*point) for point in expected):
        raise PlainEDAError("NATIVE_EXTENTS_MISMATCH", "Reopened output changed design extents.")
    inventory = dict(observation.inventory)
    if (
        inventory.get("plaineda_state") is not None
        or inventory.get("plaineda_state_parts") is not None
    ):
        raise PlainEDAError(
            "NATIVE_PRIVATE_STATE_UNEXPECTED",
            "A new native build contains the retired PLAINEDA_STATE_V1 attachment.",
        )
    observed_curves = curves.read(observation, units)
    if observed_curves is not None and sequence(observed_curves.require("records")):
        raise PlainEDAError("NATIVE_UNEXPECTED_CURVE_METADATA", "Unexpected exact curve metadata.")
    technology = Technology.read(footprint.section("technology"))
    identified: dict[str, NativeObject] = {}
    for item in observation.objects:
        if isinstance(item.properties, tuple) and any(
            isinstance(pair, tuple)
            and len(pair) == 2
            and isinstance(pair[0], str)
            and pair[0].upper() == "PLAINEDA_ENTITY_ID"
            for pair in item.properties
        ):
            raise PlainEDAError(
                "NATIVE_PRIVATE_STATE_UNEXPECTED",
                "A new native build contains the retired PLAINEDA_ENTITY_ID property.",
                item.locator,
            )
    native_technology.verify(technology, units, observation)
    for identity, item in native_technology.identity_owners(technology, observation):
        existing = identified.get(identity.value)
        if existing is not None and existing.locator != item.locator:
            raise PlainEDAError(
                "NATIVE_ID_COLLISION",
                "A layer reference selects multiple native owners.",
                identity.value,
            )
        identified[identity.value] = item
    pins = Pin.read_all(footprint.section("pins"))
    placed_vias = Via.read_all(footprint.section("pins"))
    texts = Text.read_all(footprint.section("text"))
    padstack_recipes = tuple(Padstack.read(section.document) for section in footprint.padstacks)

    def bind_contact_target(target: str) -> str:
        owners = contact_reference_matches(target, pins, placed_vias, padstack_recipes)
        if len(owners) > 1:
            raise PlainEDAError(
                "AMBIGUOUS_CONTACT_OWNER_REFERENCE",
                "A Pin/Via selector resolves to more than one native owner.",
                target,
            )
        return owners[0].value if owners else target

    master_target_ids = {master.source_key: master.id.value for master in footprint.masters}

    def bind_native_target(target: str) -> str:
        return master_target_ids.get(target, bind_contact_target(target))

    raw_constraint_state = _constraint_state(footprint)
    constraint_state = replace(
        raw_constraint_state,
        assignments=tuple(
            replace(item, target=bind_native_target(item.target))
            for item in raw_constraint_state.assignments
        ),
    )
    all_property_rows = tuple(
        replace(item, target=bind_native_target(item.target))
        for item in property_assignments(footprint)
    )
    artwork_handles = {
        artwork_handle(entity)
        for art in footprint.artworks
        for entity in art[1].entities
    } | {
        artwork_handle(entity)
        for master in footprint.masters
        for entity in master.artwork.entities
    }
    # Artwork-local property values are part of the typed occurrence itself.
    # The semantic artwork comparator verifies them without pairing identical
    # duplicates to arbitrary native objects.
    property_rows = tuple(item for item in all_property_rows if item.target not in artwork_handles)
    keyed_targets = {item.target for item in (*property_rows, *constraint_state.assignments)}
    keyed_text_ids = frozenset(item.id.value for item in texts if item.id.value in keyed_targets)
    artwork_key_ids = artwork_ids(
        footprint, property_rows, constraint_state.assignments, curve_tolerance
    )
    derived = automatic_keepouts.verify(observation, units)
    artwork_snapshot = artwork_reader.read(
        observation, units, footprint.id, derived_members=derived.members
    )
    source_artworks = tuple(
        artwork
        for artwork in by_layer(tuple(artwork for _, artwork in footprint.artworks))
        if artwork.entities
    )
    observed_artworks = by_layer(artwork_snapshot.documents)
    source_by_layer = {artwork.layer: artwork for artwork in source_artworks}
    observed_by_layer = {artwork.layer: artwork for artwork in observed_artworks}
    if set(source_by_layer) != set(observed_by_layer):
        raise PlainEDAError("NATIVE_SOURCE_MISMATCH", "Artwork layer membership differs.")
    observed_locators = dict(artwork_snapshot.locators)
    for layer, source_artwork in source_by_layer.items():
        artwork_matches: list[tuple[Entity, Entity]] = []
        source_comparator.artwork(
            curves.lower_artwork(source_artwork, units, curve_tolerance),
            observed_by_layer[layer],
            matched_owners=artwork_matches,
        )
        for source_entity, observed_entity in artwork_matches:
            identity = artwork_handle(source_entity)
            if identity not in artwork_key_ids:
                continue
            locator = observed_locators.get(EntityId(artwork_handle(observed_entity)))
            if locator is None:
                raise PlainEDAError(
                    "NATIVE_ARTWORK_OWNER_MISSING",
                    "A semantic artwork owner has no native locator.",
                    identity,
                )
            existing = identified.get(identity)
            if existing is not None and existing.locator != locator:
                raise PlainEDAError(
                    "NATIVE_ID_COLLISION",
                    "A legacy identity disagrees with the semantic artwork owner.",
                    identity,
                )
            identified[identity] = observation.object(locator)
    native_recipes = None
    if pins or texts or placed_vias or any(
        item.attributes.get("objType") == "via" for item in observation.objects
    ):
        native_recipes = contact_reader.read(
            observation, units, footprint.id, masters=observed_masters.values
        )
    definitions_by_id = {item.id: item for item in constraint_state.definitions}

    def target_signature(identity: str) -> str:
        property_facts = tuple(
            sorted(
                (item.property.casefold(), item.value)
                for item in property_rows
                if item.target == identity
            )
        )
        constraint_facts = tuple(
            sorted(
                (definition.family, definition.name)
                for assignment in constraint_state.assignments
                if assignment.target == identity
                and (definition := definitions_by_id.get(assignment.definition)) is not None
            )
        )
        return canonical_json((property_facts, constraint_facts))

    if pins or texts:
        if native_recipes is None:
            raise PlainEDAError(
                "NATIVE_PRESENTATION_RECIPE_MISSING", "Presentation owners need native recipes."
            )
        native_presentation = presentation_reader.read(
            observation, units, footprint.id, native_recipes
        )
        pin_target_signatures = {
            pin.id.value: target_signature(pin.id.value) for pin in pins
        }
        for identity, locator in presentation_reader.match_pin_owners(
            pins, native_presentation, pin_target_signatures
        ):
            existing = identified.get(identity.value)
            if existing is not None and existing.locator != locator:
                raise PlainEDAError(
                    "NATIVE_ID_COLLISION",
                    "A public pin selector resolves to multiple owners.",
                    identity.value,
                )
            identified[identity.value] = observation.object(locator)
        text_target_signatures = {
            value.id.value: target_signature(value.id.value) for value in texts
        }
        for identity, locator in presentation_reader.match_text_owners(
            texts,
            native_presentation,
            TextBlock.read_all(footprint.section("parameters")),
            text_target_signatures,
        ):
            if identity.value in keyed_text_ids:
                identified[identity.value] = observation.object(locator)
    if placed_vias:
        if native_recipes is None:
            raise PlainEDAError("NATIVE_VIA_UNCLASSIFIED", "Via recipes were not observed.")
        native_vias = vias.read(observation, units, footprint.id, native_recipes)
        via_target_signatures = {
            value.id.value: target_signature(value.id.value) for value in placed_vias
        }
        for identity, locator in vias.match_owners(
            placed_vias,
            native_vias,
            padstack_recipes,
            via_target_signatures,
        ):
            identified[identity.value] = observation.object(locator)
    for net in electrical_state.nets:
        if net.id.value not in keyed_targets:
            continue
        matches = tuple(
            item
            for item in observation.objects
            if item.attributes.get("objType") == "net"
            and item.attributes.get("name") == net.name
        )
        if len(matches) != 1:
            raise PlainEDAError(
                "NATIVE_ELECTRICAL_MISMATCH",
                "A property target net needs one native owner by name.",
                net.name,
            )
        identified[net.id.value] = matches[0]
    expected_master_owners = {
        master.id.value
        for master in footprint.masters
        if master.id.value in keyed_targets
    }
    master_key_ids: frozenset[str] = frozenset()
    observed_masters_by_key = {
        (master.kind, master.name.casefold()): master for master in observed_masters.values
    }
    # The master reader exposes typed EntityId keys, while this verification
    # table is indexed by serialized identity strings like ``identified``.
    # Normalize once here so matching observed owners does not depend on a
    # Python wrapper type or fall back to any source/native private ID.
    master_locators = {
        identity.value: locator for identity, locator in observed_masters.locators
    }
    for source_master in footprint.masters:
        key = (source_master.kind, source_master.name.casefold())
        observed_master = observed_masters_by_key[key]
        owner_matches: list[tuple[Entity, Entity]] = []
        source_comparator.artwork(
            source_master.artwork,
            observed_master.artwork,
            dict(observed_masters.frames).get(source_master.id),
            matched_owners=owner_matches,
            scope_keyed=True,
        )
        if source_master.id.value in expected_master_owners:
            locator = master_locators.get(observed_master.id.value)
            if locator is None:
                raise PlainEDAError(
                    "NATIVE_ARTWORK_OWNER_MISSING",
                    "A reopened Pad Master has no native owner locator.",
                    source_master.source_key,
                )
            identified[source_master.id.value] = observation.object(locator)
        for source_entity, observed_entity in owner_matches:
            identity = artwork_handle(source_entity)
            if identity not in master_key_ids:
                continue
            locator = master_locators.get(artwork_handle(observed_entity))
            if locator is None:
                raise PlainEDAError(
                    "NATIVE_ARTWORK_OWNER_MISSING",
                    "A reopened Pad Master member has no native owner locator.",
                    identity,
                )
            identified[identity] = observation.object(locator)
    if set(identified) != (
        set(artwork_key_ids)
        | set(master_key_ids)
        | expected_master_owners
        | {pin.id.value for pin in pins}
        | {via.id.value for via in placed_vias}
        | keyed_text_ids
        | {layer.id.value for layer in technology.stackup}
        | {
            net.id.value
            for net in electrical_state.nets
            if net.id.value in keyed_targets
        }
    ):
        raise PlainEDAError(
            "NATIVE_ENTITY_SET_MISMATCH", "Reopened output changed the entity identities."
        )
    verified_electrical = native_electrical.verify(
        electrical_state,
        observation,
        tuple(
            {
                **{EntityId(identity): item.locator for identity, item in identified.items()},
                **dict(artwork_snapshot.locators),
            }.items()
        ),
        tuple(
            (entity.net, EntityId(artwork_handle(entity)))
            for art in artwork_snapshot.documents
            for entity in art.entities
            if entity.net
        )
        + tuple((via.net, via.id) for via in placed_vias if via.net),
    )
    for identity, locator in constraints.verify(
        constraint_state,
        observation,
        units,
        tuple((EntityId(identity), item.locator) for identity, item in identified.items()),
        layers=constraint_layer_context(technology)[0],
        eligible_layers=constraint_layer_context(technology)[1],
    ):
        identified[identity.value] = observation.object(locator)
    contact_normalizations = contacts.verify(
        tuple(Padstack.read(section.document) for section in footprint.padstacks),
        pins,
        units,
        observation,
        identified,
        footprint.masters,
        frozenset(member for relation in electrical_state.relations for member in relation.members),
    )
    if placed_vias or any(item.attributes.get("objType") == "via" for item in observation.objects):
        if native_recipes is None:
            raise PlainEDAError("NATIVE_VIA_UNCLASSIFIED", "Via recipes were not observed.")
        vias.verify(
            placed_vias,
            observation,
            units,
            footprint.id,
            native_recipes,
        )
    materials.verify(MaterialLibrary.read(footprint.section("materials")), observation)
    textblocks.verify(TextBlock.read_all(footprint.section("parameters")), units, observation)
    styles = FontStyle.read_all(footprint.section("text"))
    fontstyles.verify(styles, units, observation)
    settings.verify(
        Settings.read(footprint.section("parameters")),
        observation,
        units,
        tuple(Padstack.read(item.document) for item in footprint.padstacks),
    )
    shape_parameters.verify(
        Settings.read(footprint.section("parameters")).shapes, observation, units
    )
    text.verify(
        texts,
        TextBlock.read_all(footprint.section("parameters")),
        units,
        observation,
        identified,
        styles=styles,
        keyed_text_ids=keyed_text_ids,
    )
    properties.verify(
        Definition.read_all(footprint.section("properties")),
        property_rows,
        units,
        observation,
        identified,
    )
    normalizations = verify_artwork(
        footprint,
        observation,
        identified,
        curve_tolerance,
        snapshot=artwork_snapshot,
        derived_members=derived.members,
    )

    # Every selected free artwork root must be accounted for. Segment children
    # may also be selected, so walk their parent chain to their semantic owner.
    standalone_text_locators = {
        item.locator for item in objects_related(root.get("text"), observation)
    }
    verified_owner_locators = frozenset(item.locator for item in identified.values())

    def account_selected(item: NativeObject, trail: frozenset[str] = frozenset()) -> None:
        if item.locator in derived.members:
            return
        if item.locator in standalone_text_locators:
            return
        if item.locator in artwork_snapshot.members:
            return
        if item.locator in {locator for _, locator in verified_electrical.locators}:
            return
        if item.locator in trail:
            raise PlainEDAError("NATIVE_PARENT_CYCLE", "Native selection contains a cycle.")
        kind = item.attributes.get("objType")
        if kind in {"net", "branch"}:
            children = objects_related(
                item.attributes.get("branches" if kind == "net" else "children"), observation
            )
            if item.properties is not None or not children:
                raise PlainEDAError("NATIVE_UNEXPECTED_STATE", "Unexpected aggregate state.")
            for child in children:
                account_selected(child, trail | {item.locator})
            return
        if item.attributes.get("objType") == "drc":
            if item not in objects_related(root.get("drcs"), observation):
                raise PlainEDAError("NATIVE_UNEXPECTED_ENTITY", "Unowned native DRC marker.")
            # DRC markers are regenerated diagnostics, not authored artwork.
            return
        # Some native owners (notably vias) have no direct PEDA_ID property.
        # Their exact locator is already bound to a semantic identity by the
        # owner-specific reader and one-to-one matcher above.
        if item.locator in verified_owner_locators:
            return
        visited: set[str] = set()
        while item.locator not in verified_owner_locators:
            if item.locator in visited:
                raise PlainEDAError(
                    "NATIVE_PARENT_CYCLE", "Native geometry contains a parent cycle."
                )
            visited.add(item.locator)
            parent = item.attributes.get("parent")
            if not isinstance(parent, Foreign):
                raise PlainEDAError(
                    "NATIVE_UNEXPECTED_ENTITY",
                    "Reopened output contains unaccounted artwork.",
                    item.locator,
                )
            item = observation.object(parent.representation)

    for selected in observation.selected:
        if not isinstance(selected, Foreign):
            raise PlainEDAError("INVALID_NATIVE_SELECTION", "Unexpected native selection record.")
        account_selected(observation.object(selected.representation))
    return (
        *step_notes,
        *normalizations,
        *master_normalizations,
        *contact_normalizations,
        *derived.normalizations,
    )


@dataclass(frozen=True)
class BuildResult:
    output: FilePath
    diagnostics: FilePath
    semantic_digest: str
    drc_count: int = 0
    library: FilePath | None = None
    geometry_normalizations: tuple[Normalization, ...] = ()
    compiled_geometry_normalizations: tuple[Normalization, ...] = ()


def verification_report(
    destination: FilePath,
    semantic_digest: str,
    drawing: tuple[Normalization, ...],
    compiled: tuple[Normalization, ...],
) -> None:
    records = tuple(
        item.document().with_field("stage", stage)
        for stage, items in (("drawing", drawing), ("compiled", compiled))
        for item in items
    )
    destination.write_text(
        dumps(
            Table(
                tuple(
                    sorted(
                        (
                            ("classification", "CANONICALIZED_EQUIVALENT" if records else "EXACT"),
                            ("geometry_normalizations", records),
                            ("semantic_digest", semantic_digest),
                        )
                    )
                )
            )
        ),
        encoding="utf-8",
    )


def build(
    footprint: Footprint,
    destination: FilePath,
    state: FilePath,
    runtime: Runtime,
    *,
    replace: bool = False,
    curve_tolerance: Decimal | None = None,
    library: bool = False,
    native_name: str | None = None,
    jobs: int = 1,
) -> BuildResult:
    if type(jobs) is not int or not 1 <= jobs <= 8:
        raise PlainEDAError(
            "INVALID_NATIVE_WORKERS", "Choose between one and eight native workers."
        )
    if not library and destination.suffix.lower() != ".dra":
        raise PlainEDAError("NATIVE_OUTPUT_EXTENSION", "Select a .dra output path.")
    family = families.selected(footprint.section("design"))
    if library and Step.read(footprint.section("step")).models:
        raise PlainEDAError(
            "NATIVE_CAPABILITY_UNAVAILABLE",
            "Compiled STEP libraries require an independent placed-library 3D gate.",
            "step",
        )
    if library and Via.read_all(footprint.section("pins")):
        raise PlainEDAError(
            "NATIVE_CAPABILITY_UNAVAILABLE",
            "Compiled via libraries require an independent placed-library gate.",
            "pins.vias",
        )
    if library and family != "PACKAGE":
        raise PlainEDAError(
            "NATIVE_CAPABILITY_UNAVAILABLE",
            "Compiled family libraries require their independent native load route.",
            family,
        )
    if library and not any(
        item.layer.upper().startswith("REF DES/")
        for item in Text.read_all(footprint.section("text"))
    ):
        raise PlainEDAError(
            "PACKAGE_REFDES_REQUIRED",
            "A compiled package symbol requires reference-designator text.",
            "text",
            "Add REF* on REF DES/ASSEMBLY_TOP with an explicit text-block reference.",
        )
    code = plan(footprint, curve_tolerance)
    name = NativeName(native_name) if native_name else NativeName.from_display(footprint.name)
    required = (
        *BASE_FUNCTIONS,
        "axlDBChangeDesignUnits",
        "axlSetSymbolType",
        "axlCNSEcsetCreate",
        "axlCNSEcsetValueSet",
        "axlCNSEcsetModeSet",
        "axlCNSCsetLock",
        "axlDBChangeDesignExtents",
        "axlLayerGet",
        "axlLayerSet",
        "axlVisibleUpdate",
        "axlColorGet",
        "axlColorSet",
        "axlLayerCreateNonConductor",
        "axlXSectionGet",
        "axlXSectionCreate",
        "axlXSectionDelete",
        "axlXSectionModify",
        "axlXSectionSet",
        "axlPadUserMaskLayers",
        "axlDBCreatePropDictEntry",
        "axlDBGetPropDictEntry",
        "axlDBDeleteProp",
        "axlCreateAttachment",
        "axlDBControl",
        "axlDeleteObject",
        "axlTransformObject",
        "axlDBAddProp",
        "make_axlPadStackPad",
        "make_axlPadStackDrill",
        "axlDBCreatePadStack",
        "axlPadstackEdit",
        "axlDBCreatePin",
        "make_axlPinText",
        "make_axlTextOrientation",
        "axlDBCreateText",
        "axlDBCreateTextStyle",
        "axlDBGetTextBlockCount",
        "axlDBTextBlockCreate",
        "axlDBTextBlockSetName",
        "axlSetParam",
        "axlDBGridGet",
        "axlDBGridSet",
        "axlPathStart",
        "axlPathStartCircle",
        "axlPathLine",
        "axlPathArcCenter",
        "axlDBCreateCircle",
        "axlDBCreatePath",
        "axlDBCreateShape",
        "axlDBCreateOpenShape",
        "axlDBCreateRectangle",
        "axlDBOpenShape",
        "axlDBCreateCloseShape",
        "axlDBCreateVoid",
        "axlDBCreateVoidCircle",
        "axlOK2Void",
    )
    with Publication(destination, state, replace=replace, inputs=footprint.inputs) as publication:
        recipes = tuple(Padstack.read(section.document) for section in footprint.padstacks)
        technology = Technology.read(footprint.section("technology"))
        context = PadContext(
            tuple(
                layer.name for layer in technology.stackup if layer.kind in {"CONDUCTOR", "PLANE"}
            )
            or ("TOP", "BOTTOM"),
            tuple(
                layer.name.split("/")[1] for layer in technology.layers if layer.kind == "PAD_MASK"
            ),
        )
        staged_recipes = padstack_xml.selected(recipes, footprint.units, context)
        master_resources = master_compiler.materialize(
            footprint, publication.directory / "master-staging", runtime, jobs
        )
        step_resources = step.resources(footprint)
        resources = (
            master_resources
            + padstack_xml.materialize(
                publication.directory / "padstack-staging",
                staged_recipes,
                footprint.units,
                context,
                runtime,
            )
            + step_resources
        )
        if step_resources:
            required += ("axlStepSet",)
        if staged_recipes:
            required += ("axlLoadPadstack",)
        material_state = MaterialLibrary.read(footprint.section("materials"))
        if material_state.materials or material_state.removed:
            required += ("axlGetAttachment", "axlSetAttachment")
        constraint_state = _constraint_state(footprint)
        if constraint_state.definitions or constraint_state.modes or constraint_state.csets:
            required += (
                "axlCNSCreate",
                "axlCNSEcsetCreate",
                "axlCNSEcsetValueSet",
                "axlCNSEcsetModeSet",
                "axlCNSSetPhysical",
                "axlCNSGetPhysical",
                "axlCnsGetViaList",
                "axlCnsDeleteVia",
                "axlCNSSetSpacing",
                "axlCNSSetSameNet",
                "axlCNSCsetLock",
                "axlCNSPhysicalModeSet",
                "axlCNSSpacingModeSet",
                "axlCNSSameNetModeSet",
            )
        if Electrical.read(footprint.section("electrical")).nets:
            required += ("axlDBCreateNet", "axlDBAssignNet")
        if Via.read_all(footprint.section("pins")):
            required += ("axlDBCreateVia",)
        native = publication.directory / "native"
        if library:
            for recipe in recipes:
                code += (
                    f"(unless (axlPadstackToDisk {string(recipe.name)}) "
                    '(error "PADSTACK_SAVE_FAILED"))\n'
                )
            code += (
                f'(unless (axlCompileSymbol ?symbol {string(name.value)} ?type "Package") '
                '(error "SYMBOL_COMPILE_FAILED"))\n'
            )
            required += ("axlPadstackToDisk", "axlCompileSymbol")
        runtime.run(native, code, new_name="plaineda_build", required=required, resources=resources)
        result = native / "result.dra"
        if not result.is_file():
            raise PlainEDAError(
                "NATIVE_OUTPUT_MISSING", "Allegro did not save the output.", str(native)
            )
        result = step.update(result, publication.directory / "step-update", runtime, step_resources)
        if step_resources:
            # The public 3D updater changes ETCH visibility. Restore authored
            # appearance through the public API before the independent read.
            restored = publication.directory / "step-appearance"
            runtime.run(
                restored,
                "\n".join(
                    (
                        *layer_state.plan(Settings.read(footprint.section("parameters")).display),
                        '(unless (axlSaveDesign ?design "result.dra" ?noMru t ?noConfirm t) '
                        '(error "STEP_APPEARANCE_SAVE_FAILED"))',
                    )
                ),
                source=result,
                required=(
                    *BASE_FUNCTIONS,
                    "axlClasses",
                    "axlSubclasses",
                    "axlColorGet",
                    "axlColorSet",
                    "axlLayerGet",
                    "axlLayerSet",
                    "axlVisibleUpdate",
                ),
            )
            result = restored / "result.dra"
            if not result.is_file():
                raise PlainEDAError("NATIVE_OUTPUT_MISSING", "STEP appearance save is absent.")
        # The observing runtime gets only this DRA. It cannot find the canonical
        # package, any original DRA, or the build session's generated files.
        reopened = observe(
            result,
            publication.directory / "reopen",
            runtime,
            supplement_string_property_ranges=True,
            required_string_property_ranges=tuple(
                item.name
                for item in Definition.read_all(footprint.section("properties"))
                if item.data_type == "STRING"
                and (item.minimum is not None or item.maximum is not None)
            ),
            property_names=tuple(
                item.name for item in Definition.read_all(footprint.section("properties"))
            ),
        )
        if step_resources:
            recovered = step.recover(
                result,
                publication.directory / "step-independent",
                runtime,
                reopened,
                footprint.units,
                tuple(
                    (model.mapping, model.id)
                    for model in Step.read(footprint.section("step")).models
                ),
            )
            normalizations = verify(footprint, reopened, curve_tolerance, recovered_step=recovered)
        else:
            normalizations = verify(footprint, reopened, curve_tolerance)
        compiled_normalizations: tuple[Normalization, ...] = ()
        if library:
            publication.staged.mkdir()
            shutil.copy2(result, publication.staged / (name.value + ".dra"))
            assets = (
                Resource.read(native / (name.value + ".psm")),
                *(Resource.read(native / (recipe.name + ".pad")) for recipe in recipes),
                *master_resources,
            )
            for resource in assets:
                shutil.copy2(resource.source, publication.staged / resource.name.value)
            observer, observer_functions = native_observation.program(
                tuple(item.name for item in Definition.read_all(footprint.section("properties")))
            )
            extents = table(footprint.section("design").require("extents"))
            low = Point(
                Decimal(text_number(extents.require("min_x"))),
                Decimal(text_number(extents.require("min_y"))),
            )
            high = Point(
                Decimal(text_number(extents.require("max_x"))),
                Decimal(text_number(extents.require("max_y"))),
            )
            load = (
                f"(axlDBChangeDesignUnits {string(NATIVE_UNITS[footprint.units.name])} "
                f"{footprint.units.accuracy} nil)\n"
                f"(unless (axlDBChangeDesignExtents (list {point(low, footprint.units)} "
                f'{point(high, footprint.units)})) (error "COMPILED_EXTENTS_FAILED"))\n'
            )
            technology = Technology.read(footprint.section("technology"))
            load += (
                '(setq pedaEntities (makeTable "plaineda_entities" nil))\n'
            )
            load += "\n".join(native_technology.plan(technology)) + "\n"
            load += (
                "\n".join(
                    textblocks.plan(
                        TextBlock.read_all(footprint.section("parameters")), footprint.units
                    )
                )
                + "\n"
            )
            load += (
                f'(unless (axlDBCreateSymbol (list {string(name.value)} "PACKAGE") (list 0 0)) '
                '(error "COMPILED_SYMBOL_LOAD_FAILED"))\n'
            )
            runtime.run(
                publication.directory / "compiled-load",
                load + observer,
                new_name="plaineda_library_check",
                new_kind="BOARD",
                resources=assets,
                required=(
                    *observer_functions,
                    "axlDBCreateSymbol",
                    "axlDBChangeDesignUnits",
                    "axlDBChangeDesignExtents",
                    "axlDBGetTextBlockCount",
                    "axlDBTextBlockCreate",
                    "axlDBTextBlockSetName",
                    "axlGetParam",
                    "axlSetParam",
                    "axlDBCreatePropDictEntry",
                    "axlDBAddProp",
                    "axlLayerCreateNonConductor",
                    "axlXSectionCreate",
                    "axlXSectionDelete",
                    "axlXSectionModify",
                    "axlXSectionSet",
                ),
            )
            compiled = native_observation.read(
                publication.directory / "compiled-load/observation.sexp"
            )
            compiled_root = compiled.object(compiled.root).attributes
            native_technology.verify(technology, footprint.units, compiled)
            if (
                compiled.design_type != ("LAYOUT", "BOARD")
                or sum(
                    item.attributes.get("type") == "PACKAGE"
                    for item in objects_related(compiled_root.get("symdefs"), compiled)
                )
                != 1
            ):
                raise PlainEDAError(
                    "NATIVE_COMPILED_LOAD_MISMATCH",
                    "Compiled library did not load into a fresh board.",
                )
            from plaineda.native.allegro.library import verify as verify_library

            compiled_normalizations = verify_library(footprint, compiled, reopened, curve_tolerance)
            runtime.check_active()
            verification_report(
                publication.directory / "verification.toml",
                footprint.semantic_digest,
                normalizations,
                compiled_normalizations,
            )
            with runtime.publication():
                publication.commit(lambda candidate: content_digest(candidate))
        else:
            runtime.check_active()
            shutil.copy2(result, publication.staged)
            verification_report(
                publication.directory / "verification.toml",
                footprint.semantic_digest,
                normalizations,
                (),
            )
            with runtime.publication():
                publication.commit(lambda candidate: content_digest(candidate))
        diagnostics = publication.directory
    drcs = objects_related(reopened.object(reopened.root).attributes.get("drcs"), reopened)
    return BuildResult(
        destination / (name.value + ".dra") if library else destination,
        diagnostics,
        footprint.semantic_digest,
        len(drcs),
        destination if library else None,
        normalizations,
        compiled_normalizations,
    )
