"""Assemble the modeled native semantics. Full preservation audit remains separate.

This internal reader does not authorize publishing a lossless extraction: object,
parameter and attachment coverage must be established before exposing that route.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import freeze, table
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.constraints import Assignment as ConstraintAssignment
from plaineda.footprint.package import blank
from plaineda.footprint.properties import Definition as PropertyDefinition
from plaineda.footprint.sources import Sources
from plaineda.footprint.text import TextReference
from plaineda.native.allegro import (
    artwork_reader,
    automatic_keepouts,
    constraints,
    contact_reader,
    families,
    fillet_parameters,
    grids,
    master_reader,
    materials,
    metadata,
    presentation_reader,
    property_reader,
    settings,
    shape_overrides,
    shape_parameters,
    step,
    technology,
    test_preparation,
    vias,
)
from plaineda.native.allegro import electrical as native_electrical
from plaineda.native.allegro.contacts import native_point
from plaineda.native.allegro.observation import Foreign, Observation
from plaineda.native.allegro.primitive_aliases import Alias

NATIVE_UNITS = {"millimeters": "mm", "mils": "mil", "inches": "in", "microns": "um"}


@dataclass(frozen=True)
class Decoded:
    sources: Sources
    locators: tuple[tuple[EntityId, str], ...]
    classified_properties: tuple[property_reader.Classification, ...]
    master_frames: tuple[tuple[EntityId, Point], ...] = ()
    native_aliases: tuple[Alias, ...] = ()


def read_units(observed: Observation) -> Units:
    design = dict(observed.parameters).get("paramDesign")
    if design is None:
        raise PlainEDAError("NATIVE_PARAMETER_UNAVAILABLE", "Missing design settings.")
    unit, accuracy = design.get("units"), design.get("accuracy")
    if not isinstance(unit, str) or unit not in NATIVE_UNITS or type(accuracy) is not int:
        raise PlainEDAError("NATIVE_PARAMETER_UNAVAILABLE", "Unclassified native unit or accuracy.")
    return Units(NATIVE_UNITS[unit], accuracy)


def _reject_unmodeled_text_constraints(
    text_ids: frozenset[str], constraint_assignments: tuple[ConstraintAssignment, ...]
) -> None:
    """Keep Text CSet ownership fail-closed until its native route is characterized."""
    if not text_ids.intersection(item.target for item in constraint_assignments):
        return
    raise PlainEDAError(
        "NATIVE_TEXT_RELATION_UNAVAILABLE",
        "A standalone Text has a constraint assignment whose native owner route "
        "is uncharacterized.",
        "Keep the source unchanged; a stable Text relationship route must be characterized.",
    )


def read(
    observed: Observation,
    artifact: EntityId,
    name: str,
    *,
    recovered_step: step.Recovered | None = None,
) -> Decoded:
    """Read live fields once and join identities without a parallel native model."""
    if observed.design_type[0] != "SYMBOL" or observed.design_type[1] not in families.FAMILIES:
        raise PlainEDAError("NATIVE_TYPE_MISMATCH", "The reader requires a Footprint symbol.")
    units = read_units(observed)
    design = dict(observed.parameters)["paramDesign"]
    accuracy = units.accuracy
    if design.get("DBUperUU") != 10**accuracy:
        raise PlainEDAError(
            "NATIVE_UNIT_MISMATCH", "Native database scale disagrees with accuracy."
        )
    bounds = design.get("bBox")
    if not isinstance(bounds, tuple) or len(bounds) != 2:
        raise PlainEDAError("NATIVE_PARAMETER_UNAVAILABLE", "Unclassified design extents.")
    low, high = (native_point(value, units) for value in bounds)
    design_source = (
        blank("design")
        .without("source")
        .with_field("units", units.name)
        .with_field("accuracy", units.accuracy)
        .with_field("design_type", observed.design_type[1])
        .with_field(
            "extents",
            table(
                freeze(
                    {
                        "min_x": low.x,
                        "min_y": low.y,
                        "max_x": high.x,
                        "max_y": high.y,
                    }
                )
            ),
        )
    )
    frame = metadata.read(observed)
    if frame is not None and (frame.catalog.artifact != artifact or frame.catalog.name != name):
        raise PlainEDAError("NATIVE_ARTIFACT_ID_MISMATCH", "Managed artifact identity differs.")
    models = step.bind(observed, units, recovered_step, frame.catalog.step_models if frame else ())
    masters = master_reader.read(observed, units, artifact)
    layers = technology.read(observed, units, artifact)
    contacts = contact_reader.read(observed, units, artifact, masters=masters.values)
    placed_vias = vias.read(observed, units, artifact, contacts)
    presentation = presentation_reader.read(observed, units, artifact, contacts)
    derived = automatic_keepouts.verify(observed, units)
    artwork = artwork_reader.read(observed, units, artifact, derived_members=derived.members)
    native_layers = dict(observed.inventory).get("xsection_objects")
    if (
        not isinstance(native_layers, tuple)
        or len(native_layers) != len(layers.stackup)
        or any(not isinstance(item, Foreign) for item in native_layers)
    ):
        raise PlainEDAError("NATIVE_LAYER_OWNER_MISSING", "Physical layer ownership differs.")
    layer_locators = tuple(
        (layer.id, native.representation)
        for layer, native in zip(layers.stackup, native_layers, strict=True)
        if isinstance(native, Foreign)
    )
    locators = (
        *artwork.locators,
        *masters.locators,
        *contacts.locators,
        *presentation.locators,
        *placed_vias.locators,
        *layer_locators,
    )
    electrical_state = native_electrical.read(observed, locators)
    locators += electrical_state.locators
    constraint_state = constraints.read(observed, units, locators)
    locators += constraint_state.locators
    constraint_owned = tuple(
        (EntityId(assignment.target), constraints.ASSIGNMENT_PROPERTIES[definition.family])
        for assignment in constraint_state.state.assignments
        if (
            definition := next(
                item
                for item in constraint_state.state.definitions
                if item.id == assignment.definition
            )
        )
    )
    properties = property_reader.read(
        observed,
        units,
        locators,
        technology_owned=tuple((layer.id, "CONS_SUB_TYPE_ID") for layer in layers.stackup),
        master_owned=masters.registrations,
        derived_owned=derived.property_owners,
        constraint_owned=constraint_owned,
        generated_definitions=tuple(
            PropertyDefinition(
                "MIN_LINE_WIDTH",
                "DESIGN_UNITS",
                ("bus", "diffpair", "ecset", "netclass", "netgroup", "nets", "xnet"),
                False,
                "",
                None,
                None,
            )
            for definition in constraint_state.state.definitions
            if definition.family == "Electrical"
            and any(value.name == "Minimum_Line_Width" for value in definition.values)
        ),
        constraint_values=tuple(
            (definition.id, "MIN_LINE_WIDTH", value.value)
            for definition in constraint_state.state.definitions
            if definition.family == "Electrical"
            for value in definition.values
            if value.name == "Minimum_Line_Width"
        ),
    )
    _reject_unmodeled_text_constraints(
        frozenset(item.id.value for item in presentation.texts),
        constraint_state.state.assignments,
    )
    routed = property_reader.route_artwork(
        properties,
        (
            *artwork.documents,
            *(master.artwork for master in masters.values),
        ),
    )
    free_documents = routed.artworks[: len(artwork.documents)]
    routed_masters = tuple(
        replace(master, artwork=document)
        for master, document in zip(
            masters.values,
            routed.artworks[len(artwork.documents) :],
            strict=True,
        )
    )
    controls = replace(
        settings.read(
            observed,
            units,
            layer_presence=frame.catalog.layer_presence if frame else (),
            palette_present=frame.catalog.palette_present if frame else False,
        ),
        shapes=shape_parameters.read(observed, units),
        fillets=fillet_parameters.read(observed, units),
        grids=grids.read(observed, units),
        test_preparation=test_preparation.read(observed, units, contacts.padstacks),
    )
    if controls.shapes is None or controls.shapes.dynamic is None:
        raise PlainEDAError(
            "NATIVE_SHAPE_PARAMETERS_UNAVAILABLE",
            "The Footprint's effective shape parameters were not observed.",
        )
    shape_overrides.validate_effective(controls.shapes.dynamic, controls.shapes.overrides, layers)
    block_numbers = {block.id: block.index + 1 for block in presentation.blocks}
    text_targets = {
        item.id.value: TextReference.for_text(item, block_numbers).key
        for item in presentation.texts
    }
    assignments = tuple(
        replace(item, target=text_targets.get(item.target, item.target))
        for item in routed.properties.assignments
    )
    return Decoded(
        Sources(
            artifact,
            name,
            design_source,
            layers,
            contacts.padstacks,
            presentation.pins,
            presentation.texts,
            free_documents,
            controls,
            presentation.blocks,
            routed.properties.definitions,
            assignments,
            routed_masters,
            constraint_state.state,
            materials.observe(observed),
            electrical_state.state,
            models.state,
            models.assets,
            placed_vias.values,
            font_styles=presentation.font_styles,
        ),
        locators,
        properties.classified,
        masters.frames,
        contacts.aliases,
    )
