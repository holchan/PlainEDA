"""Judge the definition loaded from compiled PSM/PAD resources in a fresh board."""

from dataclasses import replace
from decimal import Decimal

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import canonical_json
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Entity, Point
from plaineda.footprint.artwork_io import by_layer
from plaineda.footprint.contacts import Padstack, Pin, padstack_registry
from plaineda.footprint.package import Footprint
from plaineda.footprint.parameters import TextBlock
from plaineda.footprint.properties import Definition
from plaineda.footprint.text import FontStyle, Text
from plaineda.native.allegro import (
    artwork_reader,
    automatic_keepouts,
    contact_reader,
    contacts,
    fontstyles,
    master_reader,
    pad_outline,
    presentation_reader,
    properties,
    source_comparator,
    text,
    textblocks,
)
from plaineda.native.allegro.artwork_runtime import handle as artwork_handle
from plaineda.native.allegro.artwork_verifier import verify as verify_artwork
from plaineda.native.allegro.contacts import native_point
from plaineda.native.allegro.contacts import related as objects_related
from plaineda.native.allegro.geometry_comparator import Normalization
from plaineda.native.allegro.geometry_reader import read as geometry
from plaineda.native.allegro.identity_requirements import (
    artwork_ids,
    constraint_state,
    occurrence_ids,
)
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from plaineda.native.allegro.property_owners import assignments as property_assignments
from plaineda.native.allegro.registered_geometry import verify as verify_registered


def verify_pin_boundaries(
    original: Observation, compiled: Observation, units: Units
) -> tuple[Normalization, ...]:
    """Compare DRA pin boundaries with the independently placed package at the origin."""
    symbols = tuple(item for item in compiled.objects if item.attributes.get("objType") == "symbol")
    if len(symbols) != 1:
        raise PlainEDAError("NATIVE_COMPILED_LOAD_MISMATCH", "Expected one placed Package.")
    symbol = symbols[0]
    if (
        symbol.attributes.get("xy") != (0, 0)
        or symbol.attributes.get("rotation") != 0
        or symbol.attributes.get("isMirrored") is True
    ):
        raise PlainEDAError("NATIVE_COMPILED_LOAD_MISMATCH", "Package placement frame differs.")

    def pins(
        observation: Observation, owner: NativeObject
    ) -> dict[tuple[str, Point, Decimal, bool, bool], NativeObject]:
        result: dict[tuple[str, Point, Decimal, bool, bool], NativeObject] = {}
        for pin in objects_related(owner.attributes.get("pins"), observation):
            key = (
                str(pin.attributes.get("number")),
                native_point(pin.attributes.get("xy"), units),
                contacts.numeric(pin.attributes.get("rotation"), Units("mm", 4)),
                pin.attributes.get("isMirrored") is True,
                pin.attributes.get("isMech") is True,
            )
            if key in result:
                raise PlainEDAError("NATIVE_COMPILED_LOAD_MISMATCH", "Ambiguous pin pose.")
            result[key] = pin
        return result

    expected = pins(original, original.object(original.root))
    actual = pins(compiled, symbol)
    if expected.keys() != actual.keys():
        raise PlainEDAError("NATIVE_COMPILED_LOAD_MISMATCH", "Placed pin poses differ.")

    def pads(observation: Observation, pin: NativeObject) -> dict[tuple[str, ...], NativeObject]:
        result: dict[tuple[str, ...], NativeObject] = {}
        for pad in objects_related(pin.attributes.get("pads"), observation):
            if pad.attributes.get("figureName") not in {"SHAPE", "FLASH"}:
                continue
            key = tuple(
                str(pad.attributes.get(field)).casefold()
                for field in ("layer", "type", "figureName", "name")
            )
            if key in result:
                raise PlainEDAError("NATIVE_COMPILED_LOAD_MISMATCH", "Ambiguous named pad slot.")
            result[key] = pad
        return result

    normalized: list[Normalization] = []
    for key, source_pin in expected.items():
        source_pads, placed_pads = pads(original, source_pin), pads(compiled, actual[key])
        if source_pads.keys() != placed_pads.keys():
            raise PlainEDAError("NATIVE_COMPILED_LOAD_MISMATCH", "Placed named pad slots differ.")
        for slot, source_pad in source_pads.items():
            placed_pad = placed_pads[slot]
            source_paths = dict(original.inventory).get("pad-outline:" + source_pad.locator)
            placed_paths = dict(compiled.inventory).get("pad-outline:" + placed_pad.locator)
            location = (
                f"compiled library occurrence.{source_pin.attributes.get('number')}."
                f"{'.'.join(slot)}"
            )
            if (
                not isinstance(source_paths, tuple)
                or not isinstance(placed_paths, tuple)
                or len(source_paths) != len(placed_paths)
            ):
                raise PlainEDAError(
                    "NATIVE_PAD_OUTLINE_MISSING", "Placed boundaries differ.", location
                )
            remaining = [pad_outline.read(path, units) for path in placed_paths]
            for path in source_paths:
                source_geometry = pad_outline.read(path, units)
                for index, placed_geometry in enumerate(remaining):
                    try:
                        records = verify_registered(
                            source_geometry,
                            placed_geometry,
                            units,
                            location,
                            (native_point(source_pin.attributes.get("xy"), units),),
                        )
                    except PlainEDAError as failure:
                        if failure.diagnostic.code != "NATIVE_GEOMETRY_MISMATCH":
                            raise
                    else:
                        normalized.extend(records)
                        remaining.pop(index)
                        break
                else:
                    raise PlainEDAError(
                        "NATIVE_PAD_OUTLINE_MISMATCH",
                        "Placed named pad boundary changed.",
                        location,
                    )
    return tuple(normalized)


def definition_view(observed: Observation) -> tuple[Observation, dict[str, NativeObject]]:

    root = observed.object(observed.root)
    definitions = objects_related(root.attributes.get("symdefs"), observed)
    packages = tuple(item for item in definitions if item.attributes.get("type") == "PACKAGE")
    if observed.design_type != ("LAYOUT", "BOARD") or len(packages) != 1:
        raise PlainEDAError("NATIVE_COMPILED_LOAD_MISMATCH", "Expected one Package definition.")
    definition = packages[0]
    if definition.attributes.get("type") != "PACKAGE":
        raise PlainEDAError("NATIVE_COMPILED_TYPE_MISMATCH", "Loaded definition is not a Package.")
    objects: dict[str, NativeObject] = {}

    def visit(item: NativeObject) -> None:
        if item.locator in objects:
            return
        objects[item.locator] = item
        attributes = dict(item.attributes.entries)
        for field in ("children", "segments", "voids", "pins"):
            for child in objects_related(attributes.get(field), observed):
                visit(child)

    visit(definition)
    masters = tuple(item for item in definitions if item != definition)
    for item in masters:
        visit(item)
    fields = dict(root.attributes.entries)
    fields["symdefs"] = tuple(Foreign(item.locator) for item in masters) or None
    fields["pins"] = definition.attributes.get("pins")
    fields["text"] = (
        tuple(
            Foreign(item.locator)
            for item in objects_related(definition.attributes.get("children"), observed)
            if item.attributes.get("objType") == "text"
        )
        or None
    )
    pin_ids = {item.locator for item in objects_related(fields["pins"], observed)}
    inventory = dict(observed.inventory)
    pin_text = inventory.get("pin_text")
    if not isinstance(pin_text, tuple):
        raise PlainEDAError(
            "NATIVE_COMPILED_PIN_TEXT_MISSING", "Missing compiled pin text inventory."
        )
    inventory["pin_text"] = tuple(
        row
        for row in pin_text
        if isinstance(row, tuple)
        and isinstance(row[0], Foreign)
        and row[0].representation in pin_ids
    )
    view = replace(
        observed,
        objects=tuple(
            replace(item, attributes=Fields(tuple(fields.items()))) if item == root else item
            for item in observed.objects
        ),
        inventory=tuple(inventory.items()),
    )
    return view, {}


def verify(
    footprint: Footprint,
    observed: Observation,
    original: Observation,
    curve_tolerance: Decimal | None = None,
) -> tuple[Normalization, ...]:
    view, identified = definition_view(observed)
    package = next(
        item
        for item in objects_related(
            observed.object(observed.root).attributes.get("symdefs"), observed
        )
        if item.attributes.get("type") == "PACKAGE"
    )
    pins = Pin.read_all(footprint.section("pins"))
    texts = Text.read_all(footprint.section("text"))
    artwork_handles = {
        artwork_handle(entity) for _, artwork in footprint.artworks for entity in artwork.entities
    } | {
        artwork_handle(entity) for master in footprint.masters for entity in master.artwork.entities
    }
    # Artwork-local values are checked on the semantic occurrence multiset.
    # The remaining property owners still use their established locator path.
    property_rows = tuple(
        item for item in property_assignments(footprint) if item.target not in artwork_handles
    )
    constraints_state = constraint_state(footprint)
    keyed_targets = {item.target for item in (*property_rows, *constraints_state.assignments)}
    keyed_text_ids = frozenset(item.id.value for item in texts if item.id.value in keyed_targets)
    definitions_by_id = {item.id: item for item in constraints_state.definitions}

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
                for assignment in constraints_state.assignments
                if assignment.target == identity
                and (definition := definitions_by_id.get(assignment.definition)) is not None
            )
        )
        return canonical_json((property_facts, constraint_facts))

    artwork_key_ids = artwork_ids(
        footprint, property_rows, constraints_state.assignments, curve_tolerance
    )
    master_entities = tuple(
        item for master in footprint.masters for item in master.artwork.entities
    )
    master_targets = {
        master.id.value
        for master in footprint.masters
        if master.source_key
        in {item.target for item in (*property_rows, *constraints_state.assignments)}
    }
    master_key_ids = occurrence_ids(
        master_entities,
        footprint.units,
        targets=frozenset(item.target for item in (*property_rows, *constraints_state.assignments)),
        curve_tolerance=curve_tolerance,
    )
    actual_masters = master_reader.read(
        view,
        footprint.units,
        footprint.id,
    )
    master_locator_by_id = dict(actual_masters.locators)
    actual_master_by_name = {
        (item.kind, item.name.casefold()): item for item in actual_masters.values
    }
    master_frames = dict(actual_masters.frames)
    for source_master in footprint.masters:
        actual_master = actual_master_by_name.get(
            (source_master.kind, source_master.name.casefold())
        )
        if actual_master is None:
            raise PlainEDAError(
                "NATIVE_MASTER_SET_MISMATCH",
                "A compiled master owner is missing.",
                source_master.name,
            )
        master_matches: list[tuple[Entity, Entity]] = []
        source_comparator.artwork(
            source_master.artwork,
            actual_master.artwork,
            master_frames.get(source_master.id),
            matched_owners=master_matches,
            scope_keyed=True,
        )
        for source_entity, actual_entity in master_matches:
            identity = artwork_handle(source_entity)
            if identity not in master_key_ids:
                continue
            locator = master_locator_by_id.get(EntityId(artwork_handle(actual_entity)))
            if locator is None:
                raise PlainEDAError(
                    "NATIVE_ARTWORK_OWNER_MISSING",
                    "A compiled master artwork owner has no native locator.",
                    identity,
                )
            existing = identified.get(identity)
            if existing is not None and existing.locator != locator:
                raise PlainEDAError(
                    "NATIVE_ID_COLLISION",
                    "A legacy identity disagrees with its semantic master owner.",
                    identity,
                )
            identified[identity] = view.object(locator)

    if pins or texts:
        native_recipes = contact_reader.read(
            view, footprint.units, footprint.id, masters=actual_masters.values
        )
        presentation_view = view
        if pins or texts:
            # A PACKAGE pin is contained by the library definition. The
            # standalone DRA reader correctly rejects that relationship, so
            # validate it against the selected PACKAGE owner before removing
            # the container-only fields from the presentation comparison.
            package_owner = Foreign(package.locator)
            package_pins = objects_related(view.object(view.root).attributes.get("pins"), view)
            if any(item.attributes.get("parent") != package_owner for item in package_pins):
                raise PlainEDAError(
                    "NATIVE_COMPILED_PIN_OWNER_MISMATCH",
                    "A loaded library pin is not owned by the selected PACKAGE.",
                )
            package_texts = objects_related(view.object(view.root).attributes.get("text"), view)
            if any(item.attributes.get("parent") != package_owner for item in package_texts):
                raise PlainEDAError(
                    "NATIVE_COMPILED_TEXT_OWNER_MISMATCH",
                    "A loaded library text is not owned by the selected PACKAGE.",
                )
            contextual_by_locator = {
                item.locator: {"parent", "fixedByTestPoint", "use"} for item in package_pins
            }
            contextual_by_locator.update({item.locator: {"parent"} for item in package_texts})
            normalized_objects: list[NativeObject] = []
            for item in view.objects:
                contextual_fields = contextual_by_locator.get(item.locator)
                if contextual_fields is None:
                    normalized_objects.append(item)
                    continue
                if item.locator in {pin.locator for pin in package_pins}:
                    legacy_fixed = item.attributes.get("fixedByTestPoint")
                    use = item.attributes.get("use")
                    if legacy_fixed is not None and not isinstance(legacy_fixed, bool):
                        raise PlainEDAError(
                            "NATIVE_COMPILED_PIN_STATE_UNSUPPORTED",
                            "The obsolete fixedByTestPoint field is not boolean.",
                            item.locator,
                        )
                    if use not in (None, ""):
                        raise PlainEDAError(
                            "NATIVE_COMPILED_PIN_STATE_UNSUPPORTED",
                            "A loaded library pin has an unmodeled use value.",
                            item.locator,
                        )
                normalized_objects.append(
                    replace(
                        item,
                        attributes=Fields(
                            tuple(
                                (name, None if name in contextual_fields else value)
                                for name, value in item.attributes.entries
                            )
                        ),
                    )
                )
            presentation_view = replace(view, objects=tuple(normalized_objects))
        native_presentation = presentation_reader.read(
            presentation_view, footprint.units, footprint.id, native_recipes
        )
        pin_target_signatures = {pin.id.value: target_signature(pin.id.value) for pin in pins}
        for identity, locator in presentation_reader.match_pin_owners(
            pins, native_presentation, pin_target_signatures
        ):
            existing = identified.get(identity.value)
            if existing is not None and existing.locator != locator:
                raise PlainEDAError(
                    "NATIVE_ID_COLLISION",
                    "A public pin selector resolves to multiple compiled owners.",
                    identity.value,
                )
            identified[identity.value] = view.object(locator)

        text_target_signatures = {item.id.value: target_signature(item.id.value) for item in texts}
        for identity, locator in presentation_reader.match_text_owners(
            texts,
            native_presentation,
            TextBlock.read_all(footprint.section("parameters")),
            text_target_signatures,
        ):
            if identity.value in keyed_text_ids:
                identified[identity.value] = view.object(locator)

    derived = automatic_keepouts.verify(observed, footprint.units)
    source_artworks = tuple(
        art for art in by_layer(tuple(art for _, art in footprint.artworks)) if art.entities
    )
    source_layers = {art.layer for art in source_artworks}
    generated_bound_candidates = frozenset(
        item.locator
        for item in objects_related(package.attributes.get("children"), observed)
        if "PACKAGE GEOMETRY/PLACE_BOUND_TOP" not in source_layers
        and item.attributes.get("layer") == "PACKAGE GEOMETRY/PLACE_BOUND_TOP"
        and item.locator not in derived.members
    )
    artwork_snapshot = artwork_reader.read(
        view,
        footprint.units,
        footprint.id,
        owner=view.object(package.locator),
        derived_members=derived.members | generated_bound_candidates,
    )
    artwork_locator_by_id = dict(artwork_snapshot.locators)
    observed_artworks = by_layer(artwork_snapshot.documents)
    source_by_layer = {art.layer: art for art in source_artworks}
    observed_by_layer = {art.layer: art for art in observed_artworks}
    if set(source_by_layer) != set(observed_by_layer):
        raise PlainEDAError("NATIVE_SOURCE_MISMATCH", "Artwork layer membership differs.")
    for layer, source_artwork in source_by_layer.items():
        artwork_matches: list[tuple[Entity, Entity]] = []
        source_comparator.artwork(
            source_artwork, observed_by_layer[layer], matched_owners=artwork_matches
        )
        for source_entity, actual_entity in artwork_matches:
            identity = artwork_handle(source_entity)
            if identity not in artwork_key_ids:
                continue
            locator = artwork_locator_by_id.get(EntityId(artwork_handle(actual_entity)))
            if locator is None:
                raise PlainEDAError(
                    "NATIVE_ARTWORK_OWNER_MISSING",
                    "A compiled artwork owner has no native locator.",
                    identity,
                )
            existing = identified.get(identity)
            if existing is not None and existing.locator != locator:
                raise PlainEDAError(
                    "NATIVE_ID_COLLISION",
                    "A legacy identity disagrees with its semantic artwork owner.",
                    identity,
                )
            identified[identity] = view.object(locator)
    if set(identified) != (
        {item.id.value for item in pins}
        | set(keyed_text_ids)
        | set(artwork_key_ids)
        | set(master_key_ids)
        | master_targets
    ):
        raise PlainEDAError("NATIVE_COMPILED_ENTITY_SET_MISMATCH", "Compiled identities differ.")
    declared = tuple(Padstack.read(section.document) for section in footprint.padstacks)
    registry = padstack_registry(declared)
    used = {registry[pin.padstack.value].name for pin in pins}
    recipes = tuple(recipe for recipe in declared if recipe.name in used)
    master_normalizations = source_comparator.masters(
        footprint.masters, actual_masters.values, actual_masters.frames
    )
    for identity, locator in actual_masters.locators:
        if identity.value in master_targets | master_key_ids:
            identified[identity.value] = view.object(locator)
    contact_normalizations = contacts.verify(
        recipes,
        pins,
        footprint.units,
        view,
        identified,
        footprint.masters,
        stage="compiled library reload",
    )
    occurrence_normalizations = verify_pin_boundaries(original, observed, footprint.units)
    blocks = TextBlock.read_all(footprint.section("parameters"))
    styles = FontStyle.read_all(footprint.section("text"))
    textblocks.verify(blocks, footprint.units, view)
    fontstyles.verify(styles, footprint.units, view)
    text.verify(
        texts,
        blocks,
        footprint.units,
        view,
        identified,
        styles=styles,
        keyed_text_ids=keyed_text_ids,
    )
    normalizations = (
        *verify_artwork(
            footprint,
            view,
            identified,
            curve_tolerance,
            snapshot=artwork_snapshot,
            derived_members=derived.members,
        ),
        *master_normalizations,
        *contact_normalizations,
        *occurrence_normalizations,
    )
    normalizations += derived.normalizations
    master_target_ids = {master.source_key: master.id.value for master in footprint.masters}
    assignments = tuple(
        replace(item, target=target)
        for item in property_assignments(footprint)
        if (target := master_target_ids.get(item.target, item.target)) in identified
    )
    names = {item.property.casefold() for item in assignments}
    definitions = tuple(
        item
        for item in Definition.read_all(footprint.section("properties"))
        if item.name.casefold() in names
    )
    properties.verify(definitions, assignments, footprint.units, view, identified)

    # Cadence generates a placement rectangle when the authored symbol lacks
    # one. Its geometry must equal the observed precompile pin/artwork bounds.
    definition = next(
        item
        for item in objects_related(
            observed.object(observed.root).attributes.get("symdefs"), observed
        )
        if item.attributes.get("type") == "PACKAGE"
    )
    children = objects_related(definition.attributes.get("children"), observed)
    artwork_members = artwork_snapshot.members
    text_members = {
        item.locator
        for item in objects_related(view.object(view.root).attributes.get("text"), view)
    }
    unowned = tuple(
        item
        for item in children
        if item.locator not in derived.members
        and item.locator not in artwork_members
        and item.locator not in text_members
    )
    if not unowned:
        return normalizations
    original_entities: list[NativeObject] = []
    if pins:
        original_masters = master_reader.read(original, footprint.units, footprint.id)
        original_recipes = contact_reader.read(
            original, footprint.units, footprint.id, masters=original_masters.values
        )
        original_presentation = presentation_reader.read(
            original, footprint.units, footprint.id, original_recipes
        )
        for _, locator in presentation_reader.match_pin_owners(
            pins,
            original_presentation,
            {pin.id.value: target_signature(pin.id.value) for pin in pins},
        ):
            original_entities.append(original.object(locator))
    if source_artworks:
        original_artwork = artwork_reader.read(original, footprint.units, footprint.id)
        original_by_layer = by_layer(original_artwork.documents)
        original_layers = {art.layer: art for art in original_by_layer}
        if set(original_layers) != source_layers:
            raise PlainEDAError(
                "NATIVE_COMPILED_DERIVED_BOUNDS",
                "Cannot match source artwork to the reopened Footprint for placement bounds.",
            )
        original_locators = dict(original_artwork.locators)
        for source_artwork in source_artworks:
            matches: list[tuple[Entity, Entity]] = []
            source_comparator.artwork(
                source_artwork,
                original_layers[source_artwork.layer],
                matched_owners=matches,
            )
            # The semantic comparator has already proved the complete multiset
            # and ownership graph. Bounds need the set of observed owners, not
            # an arbitrary pairing among indistinguishable occurrences.
            for locator in original_locators.values():
                original_entities.append(original.object(locator))
    bounds = tuple(item.attributes.get("bBox") for item in original_entities)
    if not bounds or any(not isinstance(value, tuple) or len(value) != 2 for value in bounds):
        raise PlainEDAError(
            "NATIVE_COMPILED_DERIVED_BOUNDS", "Cannot attest derived placement bounds."
        )
    precise = Units(footprint.units.name, footprint.units.accuracy + 1)
    lows = tuple(native_point(value[0], precise) for value in bounds if isinstance(value, tuple))
    highs = tuple(native_point(value[1], precise) for value in bounds if isinstance(value, tuple))
    expected = (
        (min(p.x for p in lows), min(p.y for p in lows)),
        (max(p.x for p in highs), max(p.y for p in highs)),
    )
    if len(unowned) != 1:
        raise PlainEDAError("NATIVE_COMPILED_UNEXPECTED_ENTITY", "Unexpected compiled artwork.")
    item = unowned[0]
    actual = geometry(item, observed, footprint.units)
    data = item.attributes
    if (
        data.get("objType") != "shape"
        or data.get("isRect") is not True
        or data.get("fill") is not True
        or data.get("layer") != "PACKAGE GEOMETRY/PLACE_BOUND_TOP"
        or data.get("voids") is not None
        or item.properties is not None
        or data.get("bBox") is None
    ):
        raise PlainEDAError("NATIVE_COMPILED_UNEXPECTED_ENTITY", "Unclassified compiled artwork.")
    from plaineda.footprint.artwork import Line, Path

    if not isinstance(actual, Path) or len(actual.segments) != 4:
        raise PlainEDAError("NATIVE_COMPILED_DERIVED_GEOMETRY", "Placement rectangle differs.")
    points = tuple(segment.start for segment in actual.segments)
    actual_bounds = (
        (min(p.x for p in points), min(p.y for p in points)),
        (max(p.x for p in points), max(p.y for p in points)),
    )
    if actual_bounds != expected or not all(
        isinstance(segment, Line) for segment in actual.segments
    ):
        raise PlainEDAError(
            "NATIVE_COMPILED_DERIVED_GEOMETRY", "Placement rectangle bounds differ."
        )
    return normalizations
