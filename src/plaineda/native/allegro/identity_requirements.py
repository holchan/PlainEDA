"""Identify native objects whose IDs still carry an independent relationship."""

from dataclasses import replace
from decimal import Decimal

from plaineda.core.values import Units
from plaineda.footprint.artwork import Entity
from plaineda.footprint.constraints import Constraints
from plaineda.footprint.contacts import Padstack, padstack_targets
from plaineda.footprint.package import Footprint, constraint_layer_context
from plaineda.footprint.parameters import TextBlock
from plaineda.footprint.properties import Assignment
from plaineda.footprint.technology import Technology
from plaineda.footprint.text import Text, resolve_text_target_ids
from plaineda.native.allegro.artwork_runtime import handle as artwork_handle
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
    # Artwork fields, nets and void ownership are verified as a semantic
    # multiset by source_comparator. A source-only per-occurrence key is not
    # needed, and would make indistinguishable duplicates depend on pairing.
    return frozenset(targets & {artwork_handle(entity) for entity in entities})


def curve_witness_ids(
    entities: tuple[Entity, ...], units: Units, curve_tolerance: Decimal | None = None
) -> frozenset[str]:
    """Return source aliases needed to match exact curve projections after reopen."""
    return frozenset()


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
