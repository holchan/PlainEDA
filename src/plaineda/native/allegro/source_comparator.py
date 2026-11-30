"""Compare modeled sources without hiding native radius normalization or other edits."""

from collections import Counter, deque
from collections.abc import Callable, Sequence
from dataclasses import replace
from decimal import Decimal
from typing import TypeVar

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import canonical_json
from plaineda.core.values import EntityId
from plaineda.footprint.artwork import (
    Artwork,
    Circle,
    Entity,
    Kind,
    Path,
    Point,
    entity_witness_data,
)
from plaineda.footprint.artwork_io import by_layer
from plaineda.footprint.constraints import Constraints
from plaineda.footprint.contacts import (
    PadstackRef,
    padstack_registry,
    pin_source_reference,
    via_source_reference,
)
from plaineda.footprint.masters import PadMaster
from plaineda.footprint.parameters import Settings
from plaineda.footprint.recipe_comparison import comparison_recipes
from plaineda.footprint.sources import Sources
from plaineda.footprint.technology import Technology
from plaineda.native.allegro import step
from plaineda.native.allegro.artwork_relationships import mismatch as relationship_mismatch
from plaineda.native.allegro.geometry_comparator import Normalization
from plaineda.native.allegro.geometry_comparator import verify as verify_geometry
from plaineda.native.allegro.registered_geometry import verify as verify_registered

# Bound both construction and traversal of ambiguous normalized match graphs.
# Exact occurrence multisets take the fast path and do not consume this budget.
ARTWORK_MATCH_CANDIDATE_LIMIT = 250_000
ARTWORK_MATCH_EDGE_VISIT_LIMIT = 1_000_000


def artwork(
    source: Artwork,
    observed: Artwork,
    frame: Point | None = None,
    *,
    matched_owners: list[tuple[Entity, Entity]] | None = None,
    scope_keyed: bool = False,
) -> tuple[Normalization, ...]:
    # A layer-scoped Artwork document is identified by its native layer. Its
    # former document key may have been a generated UUID and must not become a
    # comparison key again after the source has been normalized by layer.
    if scope_keyed:
        # The caller already joined these documents through an observed
        # semantic owner such as (Pad Master role, native name). The owner's
        # entity fields still compare each geometry layer below.
        same_scope = True
    elif source.layer or observed.layer:
        same_scope = source.layer == observed.layer
    else:
        same_scope = source.id == observed.id
    if (
        not same_scope
        or source.units != observed.units
        or len(source.entities) != len(observed.entities)
    ):
        raise PlainEDAError("NATIVE_SOURCE_MISMATCH", "Artwork document state differs.")

    def entity_signature(entity: Entity) -> str:
        return canonical_json(entity_witness_data(entity))

    def entity_owner_signature(entity: Entity) -> str:
        return canonical_json(entity_witness_data(entity).without("geometry"))

    def widths(entity: Entity) -> tuple[Decimal, ...]:
        if isinstance(entity.geometry, Path) and entity.kind in {Kind.LINE, Kind.CLINE}:
            return entity.segment_widths or (entity.width,) * len(entity.geometry.segments)
        return ()

    def geometry_normalizations(
        expected: Entity, actual: Entity
    ) -> tuple[Normalization, ...] | None:
        try:
            if frame is None:
                result = verify_geometry(
                    expected.geometry,
                    actual.geometry,
                    source.units,
                    f"{expected.kind.value} on {expected.layer}",
                    expected_widths=widths(expected),
                    actual_widths=widths(actual),
                )
                return (result,) if result is not None else ()
            return verify_registered(
                expected.geometry,
                actual.geometry,
                source.units,
                f"{expected.kind.value} on {expected.layer}",
                (frame,),
                expected_widths=widths(expected),
                actual_widths=widths(actual),
            )
        except PlainEDAError as failure:
            if failure.diagnostic.code == "NATIVE_GEOMETRY_MISMATCH":
                return None
            raise

    MatchItem = TypeVar("MatchItem")
    candidate_count = 0
    edge_visits = 0

    def visit_edge() -> None:
        nonlocal edge_visits
        edge_visits += 1
        if edge_visits > ARTWORK_MATCH_EDGE_VISIT_LIMIT:
            raise PlainEDAError(
                "NATIVE_MATCH_COMPLEXITY",
                "Artwork matching exceeded its traversal limit.",
                source.id,
                "Reduce the ambiguous normalized geometry and retry the comparison.",
            )

    def perfect_matching(
        expected: Sequence[MatchItem],
        actual: Sequence[MatchItem],
        compatible: Callable[[MatchItem, MatchItem], tuple[Normalization, ...] | None],
        pairwise: Callable[[MatchItem, MatchItem, MatchItem, MatchItem], bool] | None = None,
    ) -> tuple[tuple[int, int, tuple[Normalization, ...]], ...] | None:
        nonlocal candidate_count
        if len(expected) != len(actual):
            return None
        edges: dict[int, list[tuple[int, tuple[Normalization, ...]]]] = {}
        for left_index, left in enumerate(expected):
            candidates: list[tuple[int, tuple[Normalization, ...]]] = []
            for right_index, right in enumerate(actual):
                candidate_count += 1
                if candidate_count > ARTWORK_MATCH_CANDIDATE_LIMIT:
                    raise PlainEDAError(
                        "NATIVE_MATCH_COMPLEXITY",
                        "Artwork matching exceeded its candidate limit.",
                        source.id,
                        "Reduce the ambiguous normalized geometry and retry the comparison.",
                    )
                result = compatible(left, right)
                if result is not None:
                    candidates.append((right_index, result))
            if not candidates:
                return None
            edges[left_index] = candidates

        if pairwise is not None:
            # A void's eligibility can depend on its sibling's correspondence.
            # Search the same candidate graph with relationship constraints,
            # charging both traversal and pair checks to the existing budget.
            order = sorted(edges, key=lambda index: len(edges[index]))
            selected: list[tuple[int, int, tuple[Normalization, ...]]] = []
            positions = [0] * len(order)
            used: set[int] = set()
            depth = 0
            while depth < len(order):
                left_index = order[depth]
                candidates = edges[left_index]
                found = False
                while positions[depth] < len(candidates):
                    right_index, records = candidates[positions[depth]]
                    positions[depth] += 1
                    visit_edge()
                    if right_index in used:
                        continue
                    eligible = True
                    for previous_left, previous_right, _ in selected:
                        visit_edge()
                        if not pairwise(
                            expected[previous_left],
                            actual[previous_right],
                            expected[left_index],
                            actual[right_index],
                        ):
                            eligible = False
                            break
                    if eligible:
                        selected.append((left_index, right_index, records))
                        used.add(right_index)
                        depth += 1
                        found = True
                        break
                if found:
                    continue
                positions[depth] = 0
                if depth == 0:
                    return None
                depth -= 1
                _, previous_right, _ = selected.pop()
                used.remove(previous_right)
            return tuple(sorted(selected))

        matched_right: dict[int, int] = {}
        matched_left: dict[int, int] = {}
        for start in sorted(edges, key=lambda index: len(edges[index])):
            pending = deque([start])
            visited_left = {start}
            predecessor: dict[int, int] = {}
            free_right: int | None = None
            while pending and free_right is None:
                left_index = pending.popleft()
                for right_index, _ in edges[left_index]:
                    visit_edge()
                    if right_index in predecessor:
                        continue
                    predecessor[right_index] = left_index
                    previous = matched_right.get(right_index)
                    if previous is None:
                        free_right = right_index
                        break
                    if previous not in visited_left:
                        visited_left.add(previous)
                        pending.append(previous)
            if free_right is None:
                return None
            right_index = free_right
            while True:
                left_index = predecessor[right_index]
                previous_right = matched_left.get(left_index)
                matched_right[right_index] = left_index
                matched_left[left_index] = right_index
                if previous_right is None:
                    break
                right_index = previous_right
        pairs: list[tuple[int, int, tuple[Normalization, ...]]] = []
        for right_index, left_index in matched_right.items():
            normalizations = dict(edges[left_index])[right_index]
            pairs.append((left_index, right_index, normalizations))
        return tuple(sorted(pairs))

    def ownership_multiset(value: Artwork) -> Counter[tuple[str, tuple[str, ...]]]:
        return Counter(
            (
                entity_signature(entity),
                tuple(
                    sorted(
                        entity_signature(child) for child in value.entities if child.owner is entity
                    )
                ),
            )
            for entity in value.entities
            if entity.owner is None
        )

    def bundles(value: Artwork) -> tuple[tuple[Entity, tuple[Entity, ...]], ...]:
        return tuple(
            (
                entity,
                tuple(child for child in value.entities if child.owner is entity),
            )
            for entity in value.entities
            if entity.owner is None
        )

    if ownership_multiset(source) == ownership_multiset(observed):
        # This closed multiset compares semantic fields and normalized strokes while
        # retaining each void beneath its semantic owner. Native handles and
        # per-occurrence IDs do not participate in the proof.
        if matched_owners is not None:
            expected_bundles = bundles(source)
            actual_bundles = bundles(observed)

            def exact_bundle_signature(
                bundle: tuple[Entity, tuple[Entity, ...]],
            ) -> str:
                owner, children = bundle
                return canonical_json(
                    (
                        entity_signature(owner),
                        tuple(sorted(entity_signature(child) for child in children)),
                    )
                )

            expected_groups: dict[str, list[tuple[Entity, tuple[Entity, ...]]]] = {}
            actual_groups: dict[str, list[tuple[Entity, tuple[Entity, ...]]]] = {}
            for bundle in expected_bundles:
                expected_groups.setdefault(exact_bundle_signature(bundle), []).append(bundle)
            for bundle in actual_bundles:
                actual_groups.setdefault(exact_bundle_signature(bundle), []).append(bundle)
            for signature in sorted(expected_groups):
                expected_group = expected_groups[signature]
                actual_group = actual_groups.get(signature, [])
                if len(expected_group) != len(actual_group):
                    raise PlainEDAError("NATIVE_SOURCE_MISMATCH", "Artwork owner count differs.")
                if len(expected_group) != 1:
                    continue
                expected_owner, expected_children = expected_group[0]
                actual_owner, actual_children = actual_group[0]
                matched_owners.append((expected_owner, actual_owner))
                for child_signature in sorted(
                    {entity_signature(child) for child in expected_children}
                ):
                    expected_children_group = tuple(
                        child
                        for child in expected_children
                        if entity_signature(child) == child_signature
                    )
                    child_groups: dict[str, list[Entity]] = {}
                    for child in actual_children:
                        child_groups.setdefault(entity_signature(child), []).append(child)
                    actual_children_group = tuple(child_groups.get(child_signature, ()))
                    if len(expected_children_group) != len(actual_children_group):
                        raise PlainEDAError(
                            "NATIVE_SOURCE_MISMATCH", "Artwork void ownership differs."
                        )
                    if len(expected_children_group) == 1:
                        matched_owners.append(
                            (expected_children_group[0], actual_children_group[0])
                        )
        return ()

    expected_bundles = bundles(source)
    actual_bundles = bundles(observed)
    relationship_failures: list[PlainEDAError] = []
    source_indices = {id(entity): index for index, entity in enumerate(source.entities)}
    observed_indices = {id(entity): index for index, entity in enumerate(observed.entities)}

    def occurrence(pair: tuple[Entity, Entity]) -> str:
        expected, actual = pair
        return (
            f"{expected.kind.value} entities[{source_indices[id(expected)]}]"
            f" -> observed.entities[{observed_indices[id(actual)]}]"
        )

    def preserves_relationship(
        left: tuple[Entity, Entity], right: tuple[Entity, Entity], owner: tuple[Entity, Entity]
    ) -> bool:
        failure = relationship_mismatch(
            left,
            right,
            f"{source.id}: owner {occurrence(owner)}; left {occurrence(left)}; "
            f"right {occurrence(right)}",
        )
        if failure is not None:
            if not relationship_failures:
                relationship_failures.append(failure)
            return False
        return True

    def bundle_signature(bundle: tuple[Entity, tuple[Entity, ...]]) -> str:
        owner, children = bundle
        return canonical_json(
            (
                entity_owner_signature(owner),
                tuple(sorted(entity_owner_signature(child) for child in children)),
            )
        )

    def compare_bundle(
        expected: tuple[Entity, tuple[Entity, ...]],
        actual: tuple[Entity, tuple[Entity, ...]],
        owner_sink: list[tuple[Entity, Entity]] | None = None,
    ) -> tuple[Normalization, ...] | None:
        expected_owner, expected_children = expected
        actual_owner, actual_children = actual
        if bundle_signature(expected) != bundle_signature(actual):
            return None
        owner_result = geometry_normalizations(expected_owner, actual_owner)
        if owner_result is None:
            return None
        owner_pairs: list[tuple[Entity, Entity]] = [(expected_owner, actual_owner)]
        normalized = list(owner_result)

        def child_compatible(left: Entity, right: Entity) -> tuple[Normalization, ...] | None:
            if entity_owner_signature(left) != entity_owner_signature(right):
                return None
            result = geometry_normalizations(left, right)
            if result is None or not preserves_relationship(
                owner_pairs[0], (left, right), owner_pairs[0]
            ):
                return None
            return result

        def siblings_compatible(a: Entity, b: Entity, c: Entity, d: Entity) -> bool:
            if not isinstance(a.geometry, Circle) or not isinstance(c.geometry, Circle):
                return True
            return preserves_relationship((a, b), (c, d), owner_pairs[0])

        child_match = perfect_matching(
            expected_children,
            actual_children,
            child_compatible,
            siblings_compatible if len(expected_children) > 1 else None,
        )
        if child_match is None:
            return None
        for left, right, records in child_match:
            if (
                sum(
                    entity_owner_signature(child) == entity_owner_signature(expected_children[left])
                    for child in expected_children
                )
                == 1
            ):
                owner_pairs.append((expected_children[left], actual_children[right]))
            normalized.extend(records)
        if owner_sink is not None:
            # This function is called with a sink only for a unique bundle.
            # Equivalent duplicate child occurrences remain a multiset and
            # need no arbitrary pairing.
            owner_sink.extend(owner_pairs)
        return tuple(normalized)

    expected_groups: dict[str, list[tuple[Entity, tuple[Entity, ...]]]] = {}
    actual_groups: dict[str, list[tuple[Entity, tuple[Entity, ...]]]] = {}
    for bundle in expected_bundles:
        expected_groups.setdefault(bundle_signature(bundle), []).append(bundle)
    for bundle in actual_bundles:
        actual_groups.setdefault(bundle_signature(bundle), []).append(bundle)
    if set(expected_groups) != set(actual_groups):
        raise PlainEDAError("NATIVE_SOURCE_MISMATCH", "Artwork owner semantics differ.")

    normalized: list[Normalization] = []
    for signature in sorted(expected_groups):
        relationship_failures.clear()
        matched = perfect_matching(
            expected_groups[signature], actual_groups[signature], compare_bundle
        )
        if matched is None:
            if relationship_failures:
                raise relationship_failures[0]
            raise PlainEDAError("NATIVE_SOURCE_MISMATCH", "Artwork owner or geometry differs.")
        if matched_owners is not None and len(expected_groups[signature]) == 1:
            left, right, _ = matched[0]
            if (
                compare_bundle(
                    expected_groups[signature][left],
                    actual_groups[signature][right],
                    matched_owners,
                )
                is None
            ):
                raise PlainEDAError("NATIVE_SOURCE_MISMATCH", "Artwork owner mapping differs.")
        normalized.extend(record for _, _, records in matched for record in records)
    return tuple(normalized)


def masters(
    expected: tuple[PadMaster, ...],
    actual: tuple[PadMaster, ...],
    frames: tuple[tuple[EntityId, Point], ...] = (),
) -> tuple[Normalization, ...]:
    if len(expected) != len(actual):
        raise PlainEDAError("NATIVE_MASTER_SET_MISMATCH", "Pad master membership differs.")

    def key(master: PadMaster) -> tuple[str, str]:
        return master.kind, master.name.casefold()

    expected_by_key = {key(item): item for item in expected}
    actual_by_key = {key(item): item for item in actual}
    if len(expected_by_key) != len(expected) or len(actual_by_key) != len(actual):
        raise PlainEDAError("NATIVE_MASTER_AMBIGUOUS", "Pad master native names are ambiguous.")
    if set(expected_by_key) != set(actual_by_key):
        raise PlainEDAError(
            "NATIVE_MASTER_SET_MISMATCH", "Pad master names, roles or cardinality differ."
        )
    normalized: list[Normalization] = []
    frame_by_id = dict(frames)
    for owner in sorted(expected_by_key):
        source, observed = expected_by_key[owner], actual_by_key[owner]
        if source.name != observed.name:
            raise PlainEDAError(
                "NATIVE_MASTER_STATE_MISMATCH", "Pad master native spelling differs.", source.name
            )
        normalized.extend(
            artwork(
                source.artwork,
                observed.artwork,
                frame_by_id.get(source.id),
                scope_keyed=True,
            )
        )
    return tuple(normalized)


def verify(
    expected: Sources,
    actual: Sources,
    *,
    master_frames: tuple[tuple[EntityId, Point], ...] = (),
) -> tuple[Normalization, ...]:
    normalized: list[Normalization] = list(masters(expected.masters, actual.masters, master_frames))
    expected_artwork = tuple(art for art in by_layer(expected.artworks) if art.entities)
    actual_artwork = tuple(art for art in by_layer(actual.artworks) if art.entities)
    if len(expected_artwork) != len(actual_artwork):
        raise PlainEDAError("NATIVE_SOURCE_MISMATCH", "Artwork document membership differs.")
    for source, observed in zip(expected_artwork, actual_artwork, strict=True):
        normalized.extend(artwork(source, observed))
    normalized.extend(
        step.verify_assets(
            expected.step, expected.assets, actual.step, actual.assets
        ).normalizations
    )

    def structured(value: Sources) -> Sources:
        # Layer transport keys and geometry file grouping are not native facts.
        # All physical fields, assignment targets and entity semantics remain checked.
        selectors = value.technology.selectors() | {
            recipe.id.value: f"padstacks[name={recipe.name}]" for recipe in value.padstacks
        }
        registry = padstack_registry(value.padstacks)

        def name(reference: str) -> PadstackRef:
            return PadstackRef(registry[reference].name if reference in registry else reference)

        parameters = next(document for key, document in value.documents() if key == "parameters")
        # Package staging removes an empty design source locator, and native
        # observation has no source relationship to emit. Normalize only that
        # no-link sentinel; non-empty source relationships remain observable.
        design = value.design
        if design.get("source") == "":
            design = design.without("source")
        # Text IDs and indices are process-local reader handles. Treat Text as
        # a multiset of its complete authored/native facts: the shared
        # comparison handle erases only those transient fields, while sorting
        # by the canonical fact document removes incidental reader order and
        # retaining every tuple entry preserves occurrence cardinality.
        texts = tuple(
            sorted(
                (replace(item, id=EntityId("text:comparison"), index=0) for item in value.texts),
                key=lambda item: canonical_json(item.source_document()),
            )
        )
        contact_targets: dict[str, str] = {}
        contact_reference_counts: Counter[str] = Counter()
        for pin in value.pins:
            reference = pin_source_reference(pin)
            contact_targets[pin.id.value] = reference
            contact_reference_counts[reference] += 1
        for via in value.vias:
            reference = via_source_reference(via, value.padstacks)
            contact_targets[via.id.value] = reference
            contact_reference_counts[reference] += 1

        constraint_state = Constraints.read(
            next(document for key, document in value.documents() if key == "constraints")
        )
        stackup = Technology.read(value.technology.document())
        # Material-library names are returned in uppercase after Allegro save
        # and independent reopen. Compare the library key while preserving the
        # more readable authored spelling in the canonical source.
        stackup = replace(
            stackup,
            stackup=tuple(
                replace(layer, material=layer.material.casefold()) for layer in stackup.stackup
            ),
        )
        referenced_contacts = {item.target for item in value.assignments} | {
            item.target for item in constraint_state.assignments
        }
        for target in referenced_contacts:
            reference = contact_targets.get(target, target)
            if contact_reference_counts.get(reference, 0) > 1:
                raise PlainEDAError(
                    "AMBIGUOUS_CONTACT_OWNER_REFERENCE",
                    "A contact reference has more than one observable source owner.",
                    target,
                )

        def semantic_target(target: str) -> str:
            reference = contact_targets.get(target, target)
            return selectors.get(reference, reference)

        assignments = tuple(
            sorted(
                (replace(item, target=semantic_target(item.target)) for item in value.assignments),
                key=lambda item: canonical_json(item.document()),
            )
        )
        constraint_state = replace(
            constraint_state,
            assignments=tuple(
                replace(item, target=semantic_target(item.target))
                for item in constraint_state.assignments
            ),
        )
        vias = tuple(
            sorted(
                (
                    replace(
                        via,
                        id=EntityId("via:comparison"),
                        index=None,
                        padstack=name(via.padstack.value),
                    )
                    for via in value.vias
                ),
                key=lambda item: canonical_json(item.document()),
            )
        )
        pins = tuple(
            sorted(
                (
                    replace(
                        pin,
                        id=EntityId("pin:comparison"),
                        index=None,
                        padstack=name(pin.padstack.value),
                    )
                    for pin in value.pins
                ),
                key=lambda item: canonical_json(item.document()),
            )
        )
        return replace(
            value,
            design=design,
            texts=texts,
            vias=vias,
            pins=pins,
            padstacks=comparison_recipes(value.padstacks),
            assignments=assignments,
            settings=Settings.read(parameters),
            technology=stackup,
            constraints=constraint_state,
        )

    if structured(
        replace(actual, artworks=expected.artworks, masters=expected.masters, step=expected.step)
    ) != structured(expected):
        raise PlainEDAError("NATIVE_SOURCE_MISMATCH", "Modeled structured sources differ.")
    return tuple(normalized)
