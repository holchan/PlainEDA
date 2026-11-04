"""Identify native objects whose IDs still carry an independent relationship."""

from dataclasses import replace
from decimal import Decimal

from plaineda.core.values import Units
from plaineda.footprint.artwork import Entity, Kind
from plaineda.footprint.constraints import Constraints
from plaineda.footprint.contacts import Padstack, padstack_targets
from plaineda.footprint.package import Footprint, constraint_layer_context
from plaineda.footprint.parameters import TextBlock
from plaineda.footprint.properties import Assignment
from plaineda.footprint.technology import Technology
from plaineda.footprint.text import Text, resolve_text_target_ids
from plaineda.native.allegro import curves
from plaineda.native.allegro.constraints import Assignment as ConstraintAssignment


def constraint_state(footprint: Footprint) -> Constraints:
    """Resolve constraint targets to the same semantic owner set used by builds."""
    technology = Technology.read(footprint.section("technology"))
    layers, eligible = constraint_layer_context(technology)
    state = Constraints.read(
        padstack_targets(
            technology.targets(footprint.section("constraints"), bind=True),
            tuple(Padstack.read(section.document) for section in footprint.padstacks),
            bind=True,
        ),
        layers=layers,
        eligible_layers=eligible,
    )
    texts = Text.read_all(footprint.section("text"))
    block_numbers = {
        block.id: block.index + 1
        for block in TextBlock.read_all(footprint.section("parameters"))
    }
    assignments = tuple(
        replace(item, target=identity)
        for item in state.assignments
        for identity in resolve_text_target_ids(item.target, texts, block_numbers)
    )
    return replace(state, assignments=assignments)


def occurrence_ids(
    entities: tuple[Entity, ...],
    units: Units,
    *,
    targets: frozenset[str] = frozenset(),
    curve_tolerance: Decimal | None = None,
) -> frozenset[str]:
    """Return source keys whose native owners are needed by another verifier."""
    entity_ids = {entity.id.value for entity in entities}
    required = set(targets & entity_ids)

    # These IDs are source-side aliases. Reopen verification resolves their
    # owners from observed layer, geometry, and containment facts.
    required.update(entity.id.value for entity in entities if entity.net)

    # Keep intrinsic properties on their owner, even when it is geometrically
    # duplicated with another occurrence.
    for entity in entities:
        if entity.properties.entries:
            required.add(entity.id.value)

    required.update(curve_witness_ids(entities, units, curve_tolerance))
    # Native containment is enough for an otherwise unowned shape/void pair.
    # If another relationship needs either endpoint keyed, keep both so the
    # direct owner verifier can still check the exact native edge.
    for entity in entities:
        if entity.kind is Kind.VOID and (
            entity.id.value in required or entity.parent in required
        ):
            required.update((entity.id.value, entity.parent))
    return frozenset(required)


def curve_witness_ids(
    entities: tuple[Entity, ...], units: Units, curve_tolerance: Decimal | None = None
) -> frozenset[str]:
    """Return source aliases needed to match exact curve projections after reopen."""
    return frozenset(
        entity.id.value
        for entity in entities
        if curves.requires_carrier(entity, units, curve_tolerance)
    )


def artwork_ids(
    footprint: Footprint,
    property_rows: tuple[Assignment, ...],
    constraint_rows: tuple[ConstraintAssignment, ...],
    curve_tolerance: Decimal | None = None,
) -> frozenset[str]:
    """Return only Artwork keys needed for owner relations or exact recovery."""
    entities = tuple(entity for _, artwork in footprint.artworks for entity in artwork.entities)
    return occurrence_ids(
        entities,
        footprint.units,
        targets=frozenset(item.target for item in (*property_rows, *constraint_rows)),
        curve_tolerance=curve_tolerance,
    )
