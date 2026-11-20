"""Standalone placed vias own their recipe, pose and direct net association."""

from collections import Counter
from dataclasses import dataclass, replace

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import canonical_json
from plaineda.core.values import EntityId, Units, decimal_text
from plaineda.footprint.artwork import Geometry, Point
from plaineda.footprint.constraints import Assignment as ConstraintAssignment
from plaineda.footprint.contacts import Padstack, PadstackRef, Via, padstack_registry
from plaineda.native.allegro import unassigned_connections
from plaineda.native.allegro.contact_reader import Recipes
from plaineda.native.allegro.contacts import angle, native_point, numeric, point, related
from plaineda.native.allegro.geometry_comparator import Normalization
from plaineda.native.allegro.geometry_comparator import verify as compare_geometry
from plaineda.native.allegro.observation import Foreign, NativeObject, NativeValue, Observation
from plaineda.native.allegro.pad_outline import read as read_outline
from plaineda.native.allegro.skill import string

MIRRORS = {"NONE": "NO", "BOTH": "YES", "GEOMETRY": "GEOMETRY"}
THROUGH_USAGES = frozenset({"THROUGH", "THROUGH_VIA", "THROUGH_PIN"})
FIELDS = frozenset(
    {
        "relations",
        "prop",
        "bBox",
        "readOnly",
        "xy",
        "net",
        "objType",
        "definition",
        "pads",
        "branch",
        "pluralViaConnect",
        "pluralVia",
        "fixedByTestPoint",
        "isThrough",
        "testPoint",
        "name",
        "startEnd",
        "rotation",
        "symbolEtch",
        "parent",
        "mirrorType",
        "isMirrored",
        "parentGroups",
    }
)
PAD_FIELDS = frozenset(
    {
        "bBox",
        "corners",
        "figure",
        "figureName",
        "flash",
        "inside",
        "layer",
        "name",
        "objType",
        "offset",
        "parent",
        "radius",
        "readOnly",
        "sides",
        "type",
    }
)


@dataclass(frozen=True)
class Decoded:
    values: tuple[Via, ...]
    locators: tuple[tuple[EntityId, str], ...]


def _semantic_signature(value: Via, recipes: tuple[Padstack, ...]) -> str:
    registry = padstack_registry(recipes)
    recipe = registry.get(value.padstack.value)
    if recipe is None:
        raise PlainEDAError("NATIVE_VIA_MISMATCH", "Via padstack is not declared.")
    named = replace(value, padstack=PadstackRef(recipe.name))
    return canonical_json(named.document().without("id", "index"))


def match_owners(
    expected: tuple[Via, ...],
    actual: Decoded,
    recipes: tuple[Padstack, ...],
    target_signatures: dict[str, str] | None = None,
) -> tuple[tuple[EntityId, str], ...]:
    """Bind via property owners from recipe name, pose and direct net facts."""
    expected_groups: dict[str, list[Via]] = {}
    actual_groups: dict[str, list[Via]] = {}
    for value in expected:
        expected_groups.setdefault(_semantic_signature(value, recipes), []).append(value)
    for value in actual.values:
        actual_groups.setdefault(_semantic_signature(value, recipes), []).append(value)
    if set(expected_groups) != set(actual_groups) or any(
        len(expected_groups[key]) != len(actual_groups[key]) for key in expected_groups
    ):
        raise PlainEDAError("NATIVE_VIA_MISMATCH", "Via semantic inventory differs.")

    facts = target_signatures or {}
    actual_locators = dict(actual.locators)
    result: list[tuple[EntityId, str]] = []
    for key, source_group in expected_groups.items():
        observed_group = actual_groups[key]
        if (
            len(source_group) > 1
            and len({facts.get(value.id.value, "") for value in source_group}) > 1
        ):
            raise PlainEDAError(
                "NATIVE_VIA_MATCH_AMBIGUOUS",
                "Equivalent vias have different external assignments.",
                key,
            )
        for source, observed in zip(
            sorted(source_group, key=lambda item: item.id.value),
            sorted(observed_group, key=lambda item: item.id.value),
            strict=True,
        ):
            locator = actual_locators.get(observed.id)
            if locator is None:
                raise PlainEDAError("NATIVE_VIA_MISMATCH", "A via locator is missing.")
            result.append((source.id, locator))
    if len({identity for identity, _ in result}) != len(expected) or len(
        {locator for _, locator in result}
    ) != len(actual.values):
        raise PlainEDAError("NATIVE_VIA_MISMATCH", "Via ownership is not one-to-one.")
    return tuple(result)


@dataclass(frozen=True)
class PadView:
    key: tuple[str, str]
    fields: tuple[tuple[str, NativeValue], ...]
    bounds: tuple[Point, Point]
    offset: Point
    paths: tuple[Geometry, ...]


@dataclass(frozen=True)
class Verified:
    source: Observation
    units: Units
    values: tuple[Via, ...]
    recipes: tuple[Padstack, ...]
    owners: tuple[tuple[EntityId, str], ...]
    normalizations: tuple[Normalization, ...]


def _bounds(item: NativeObject, units: Units, *, pad: bool = False) -> tuple[Point, Point]:
    raw = item.attributes.get("bBox")
    if not isinstance(raw, tuple) or len(raw) != 2:
        raise _refuse("Via geometry bounds are missing.", item)
    low, high = (native_point(value, units, extra_digits=1 if pad else 0) for value in raw)
    if low.x > high.x or low.y > high.y:
        raise _refuse("Via geometry bounds are inverted.", item)
    return low, high


def _views(item: NativeObject, observed: Observation, units: Units) -> tuple[PadView, ...]:
    inventory = dict(observed.inventory)
    if (
        type(inventory.get("via_geometry_version")) is not int
        or inventory.get("via_geometry_version") != 2
    ):
        raise _refuse("Complete versioned Via pad geometry acquisition is missing.", item)
    rows = inventory.get("via-pad-geometry:" + item.locator)
    if not isinstance(rows, tuple):
        raise _refuse("Complete Via pad figure acquisition is missing.", item)
    pads = related(item.attributes.get("pads"), observed)
    paths: dict[str, tuple[Geometry, ...]] = {}
    for row in rows:
        if (
            not isinstance(row, tuple)
            or len(row) != 2
            or not isinstance(row[0], Foreign)
            or row[0].representation in paths
            or row[1] is not None
            and not isinstance(row[1], tuple)
        ):
            raise _refuse("Malformed Via pad figure acquisition.", item)
        figure = observed.object(row[0].representation).attributes.get("figure")
        figure = () if figure is None else figure
        if not isinstance(figure, tuple) or any(not isinstance(value, Foreign) for value in figure):
            raise _refuse("Via pad figure references are malformed.", item)
        acquired: list[Foreign] = []
        acquired_geometry: list[Geometry] = []
        for path in row[1] or ():
            if not isinstance(path, tuple) or len(path) != 2 or not isinstance(path[0], Foreign):
                raise _refuse("Via pad path acquisition is malformed.", item)
            acquired.append(path[0])
            acquired_geometry.append(read_outline(path[1], units))
        if tuple(acquired) != figure or len(set(acquired)) != len(acquired):
            raise _refuse("Via pad path references differ from complete acquisition.", item)
        paths[row[0].representation] = tuple(acquired_geometry)
    if set(paths) != {pad.locator for pad in pads}:
        raise _refuse("Via pad figure membership is incomplete.", item)
    result: list[PadView] = []
    for pad in pads:
        fields = dict(pad.attributes.entries)
        geometry = paths[pad.locator]
        if (fields.get("figureName") == "NULL") != (not geometry):
            raise _refuse("Via pad figure presence disagrees with its primitive kind.", item)
        result.append(
            PadView(
                (str(fields.get("layer")), str(fields.get("type"))),
                tuple(
                    (key, value)
                    for key, value in pad.attributes.entries
                    if key not in {"bBox", "offset", "figure", "parent"}
                ),
                _bounds(pad, units, pad=True),
                native_point(fields.get("offset"), units),
                geometry,
            )
        )
    return tuple(sorted(result, key=lambda value: value.key))


def plan(
    vias: tuple[Via, ...],
    recipes: tuple[Padstack, ...],
    units: Units,
    assignments: tuple[ConstraintAssignment, ...] = (),
) -> list[str]:
    if any(item.target in {via.id.value for via in vias} for item in assignments):
        raise PlainEDAError(
            "NATIVE_CAPABILITY_UNAVAILABLE",
            "Direct via constraint-set assignments need a supported public setter.",
            "constraints.assignments",
        )
    by_id = padstack_registry(recipes)
    lines: list[str] = []
    for via in vias:
        recipe = by_id.get(via.padstack.value)
        if (
            recipe is None
            or recipe.usage not in THROUGH_USAGES
            or recipe.plural_via
            or via.mirror not in MIRRORS
        ):
            raise PlainEDAError(
                "NATIVE_CAPABILITY_UNAVAILABLE",
                "This via route needs a supported through-hole recipe and mirror.",
                via.id.value,
            )
        mirror = {"NONE": "nil", "BOTH": "t", "GEOMETRY": "'GEOMETRY"}[via.mirror]
        net = string(via.net) if via.net else "nil"
        lines.extend(
            (
                f"(setq pedaObject (car (axlDBCreateVia (arrayref pedaPadstacks "
                f"{string(via.padstack.value)}) {point(via.position, units)} {net} "
                f"{mirror} {decimal_text(angle(via.rotation))} nil)))",
                '(unless pedaObject (error "VIA_CREATION_FAILED"))',
                f"(setarray pedaEntities {string(via.id.value)} pedaObject)",
            )
        )
    return lines


def _refuse(message: str, item: NativeObject) -> PlainEDAError:
    return PlainEDAError("NATIVE_VIA_UNCLASSIFIED", message, item.locator)


def _pads(item: NativeObject, definition: NativeObject, observed: Observation) -> None:
    """Instance pads are read-only recipe views transformed by the explicit via pose."""
    actual = related(item.attributes.get("pads"), observed)
    defaults = related(definition.attributes.get("pads"), observed)

    def key(pad: NativeObject) -> tuple[str, str]:
        layer = str(pad.attributes.get("layer"))
        # The same public recipe mask selector is exposed under VIA CLASS
        # on an instance and PIN on its definition.
        if layer.startswith("VIA CLASS/"):
            layer = "PIN/" + layer.removeprefix("VIA CLASS/")
        return layer, str(pad.attributes.get("type"))

    if (
        len({pad.locator for pad in actual}) != len(actual)
        or len(actual) != len(defaults)
        or sorted(key(pad) for pad in actual) != sorted(key(pad) for pad in defaults)
    ):
        raise _refuse("Via effective pad membership differs from its recipe.", item)
    for pad in actual:
        fields = dict(pad.attributes.entries)
        if (
            frozenset(fields) != PAD_FIELDS
            or fields.get("objType") != "pad"
            or fields.get("readOnly") is not True
            or fields.get("parent") != Foreign(definition.locator)
            or pad.properties is not None
        ):
            raise _refuse("Via effective pads contain unmodeled persistent state.", item)


def read(observed: Observation, units: Units, artifact: EntityId, recipes: Recipes) -> Decoded:
    by_id = {recipe.id: recipe for recipe in recipes.padstacks}
    recipe_ids = {locator: identity for identity, locator in recipes.locators}
    values: list[Via] = []
    locators: list[tuple[EntityId, str]] = []
    for item in observed.objects:
        fields = dict(item.attributes.entries)
        if fields.get("objType") != "via":
            continue
        if (
            frozenset(fields) != FIELDS
            or fields.get("readOnly") is not True
            or fields.get("isThrough") is not True
            or any(
                fields.get(name) is not None
                for name in (
                    "relations",
                    "parentGroups",
                    "pluralViaConnect",
                    "pluralVia",
                    "fixedByTestPoint",
                    "testPoint",
                    "symbolEtch",
                )
            )
        ):
            raise _refuse("A via contains an unsupported field, relation or flag.", item)
        definition_ref = fields.get("definition")
        if (
            not isinstance(definition_ref, Foreign)
            or definition_ref.representation not in recipe_ids
        ):
            raise _refuse("The via recipe has no canonical owner.", item)
        identity = recipe_ids[definition_ref.representation]
        recipe = by_id[identity]
        definition = observed.object(definition_ref.representation)
        if (
            recipe.usage not in THROUGH_USAGES
            or recipe.plural_via
            or fields.get("name") != definition.attributes.get("name")
        ):
            raise _refuse("This placed via recipe is not characterized.", item)
        mirror = next(
            (key for key, value in MIRRORS.items() if value == fields.get("mirrorType")), ""
        )
        span = definition.attributes.get("startEnd")
        if (
            not mirror
            or fields.get("isMirrored") is not (True if mirror != "NONE" else None)
            or not isinstance(span, tuple)
            or len(span) != 2
            or fields.get("startEnd") != (span[::-1] if mirror == "BOTH" else span)
        ):
            raise _refuse("Via span and mirror state disagree with the recipe.", item)
        branch_ref = fields.get("branch")
        if not isinstance(branch_ref, Foreign) or fields.get("parent") != branch_ref:
            raise _refuse("A standalone via requires reciprocal branch ownership.", item)
        branch = observed.object(branch_ref.representation)
        reference = fields.get("net")
        if reference is not None and not isinstance(reference, Foreign):
            raise _refuse("The via net reference is malformed.", item)
        if reference is not None:
            assert isinstance(reference, Foreign)
            net_fields = observed.object(reference.representation).attributes
            net_name = net_fields.get("name")
            if net_fields.get("objType") != "net" or not isinstance(net_name, str):
                raise _refuse("The via net has no canonical owner.", item)
            branches = related(net_fields.get("branches"), observed)
            if (
                type(net_fields.get("nBranches")) is not int
                or net_fields.get("nBranches") != len(branches)
                or len({value.locator for value in branches}) != len(branches)
                or sum(value.locator == branch.locator for value in branches) != 1
            ):
                raise _refuse("The via net does not reciprocally own its branch.", item)
        else:
            net_name = ""
        try:
            if not net_name:
                unassigned_connections.verify_pin(item, observed)
            else:
                unassigned_connections.verify_branches(item, observed, reference, (branch,))
        except PlainEDAError as error:
            raise _refuse(error.diagnostic.message, item) from error
        _pads(item, definition, observed)
        _bounds(item, units)
        _views(item, observed, units)
        provisional = Via(
            EntityId(f"via:runtime:{item.locator}"),
            None,
            identity,
            native_point(fields.get("xy"), units),
            angle(numeric(fields.get("rotation"), Units("mm", 4))),
            mirror,
            net_name,
        )
        values.append(provisional)
        locators.append((provisional.id, item.locator))
    return Decoded(
        tuple(values),
        tuple(locators),
    )


def verify(
    expected: tuple[Via, ...],
    observed: Observation,
    units: Units,
    artifact: EntityId,
    recipes: Recipes,
) -> Decoded:
    actual = read(observed, units, artifact, recipes)
    expected_signatures = Counter(
        _semantic_signature(value, recipes.padstacks) for value in expected
    )
    actual_signatures = Counter(
        _semantic_signature(value, recipes.padstacks) for value in actual.values
    )
    if actual_signatures != expected_signatures:
        raise PlainEDAError("NATIVE_VIA_MISMATCH", "Reopened placed via state differs.")
    return actual


def verify_geometry(
    source: Observation,
    values: tuple[Via, ...],
    recipes: tuple[Padstack, ...],
    locators: tuple[tuple[EntityId, str], ...],
    persisted: Observation,
    persisted_locators: tuple[tuple[EntityId, str], ...],
    persisted_values: tuple[Via, ...],
    units: Units,
) -> Verified:
    """Compare independent Via geometry multisets without joining on runtime handles."""
    old, new = dict(locators), dict(persisted_locators)
    source_locators = {
        item.locator for item in source.objects if item.attributes.get("objType") == "via"
    }
    persisted_source_locators = {
        item.locator for item in persisted.objects if item.attributes.get("objType") == "via"
    }
    if (
        len(old) != len(locators)
        or len(new) != len(persisted_locators)
        or len(values) != len(source_locators)
        or len(persisted_values) != len(persisted_source_locators)
        or {old.get(value.id) for value in values} != source_locators
        or {new.get(value.id) for value in persisted_values} != persisted_source_locators
    ):
        raise PlainEDAError(
            "NATIVE_VIA_GEOMETRY_MISMATCH", "Complete Via geometry membership differs."
        )
    expected_groups: dict[str, list[Via]] = {}
    persisted_groups: dict[str, list[Via]] = {}
    for value in values:
        expected_groups.setdefault(_geometry_signature(value, recipes), []).append(value)
    for value in persisted_values:
        persisted_groups.setdefault(_geometry_signature(value, recipes), []).append(value)
    if {key: len(group) for key, group in expected_groups.items()} != {
        key: len(group) for key, group in persisted_groups.items()
    }:
        raise PlainEDAError(
            "NATIVE_VIA_GEOMETRY_MISMATCH", "Via source facts or occurrence counts differ."
        )
    notes: list[Normalization] = []
    owners = tuple((value.id, old[value.id]) for value in values)
    candidate_budget = [0]
    for signature, expected in expected_groups.items():
        actual = persisted_groups[signature]
        owner = _source_reference(expected[0], recipes)
        left = [source.object(old[value.id]) for value in expected]
        right = [persisted.object(new[value.id]) for value in actual]
        matched = _match_instances(
            left, source, right, persisted, units, owner, notes, candidate_budget
        )
        if not matched:
            raise PlainEDAError(
                "NATIVE_VIA_GEOMETRY_MISMATCH",
                "Via bounds, effective pads, ownership or geometry differ.",
                owner,
            )
    return Verified(source, units, values, recipes, owners, tuple(notes))


def _geometry_signature(value: Via, recipes: tuple[Padstack, ...]) -> str:
    registry = padstack_registry(recipes)
    recipe = registry.get(value.padstack.value)
    if recipe is None:
        raise PlainEDAError("NATIVE_VIA_MISMATCH", "Via padstack is not declared.")
    return canonical_json(value.document().with_field("padstack", recipe.name))


def _source_reference(value: Via, recipes: tuple[Padstack, ...]) -> str:
    registry = padstack_registry(recipes)
    recipe = registry.get(value.padstack.value)
    if recipe is None:
        raise PlainEDAError("NATIVE_VIA_MISMATCH", "Via padstack is not declared.")
    return "via:facts:" + _geometry_signature(value, recipes)


def _match_instances(
    expected: list[NativeObject],
    expected_observation: Observation,
    actual: list[NativeObject],
    actual_observation: Observation,
    units: Units,
    identity: str,
    notes: list[Normalization],
    candidate_budget: list[int],
) -> bool:
    """Find a content-perfect matching; native object order never chooses owners."""
    if len(expected) != len(actual):
        return False
    edges: dict[int, list[tuple[int, tuple[Normalization, ...]]]] = {}
    for left_index, left in enumerate(expected):
        candidates: list[tuple[int, tuple[Normalization, ...]]] = []
        for right_index, right in enumerate(actual):
            candidate_budget[0] += 1
            if candidate_budget[0] > 250_000:
                raise PlainEDAError(
                    "NATIVE_MATCH_COMPLEXITY",
                    "Via geometry matching exceeded its candidate limit.",
                    identity,
                )
            matched = _match_instance(
                left, expected_observation, right, actual_observation, units, identity
            )
            if matched is not None:
                candidates.append((right_index, matched))
        if not candidates:
            return False
        edges[left_index] = candidates

    matched_right: dict[int, int] = {}

    def augment(left_index: int, visited: set[int]) -> bool:
        for right_index, _ in edges[left_index]:
            if right_index in visited:
                continue
            visited.add(right_index)
            previous = matched_right.get(right_index)
            if previous is None or augment(previous, visited):
                matched_right[right_index] = left_index
                return True
        return False

    for left_index in sorted(edges, key=lambda index: len(edges[index])):
        if not augment(left_index, set()):
            return False
    for right_index, left_index in matched_right.items():
        for candidate, records in edges[left_index]:
            if candidate == right_index:
                notes.extend(records)
                break
    return True


def _match_instance(
    expected: NativeObject,
    expected_observation: Observation,
    actual: NativeObject,
    actual_observation: Observation,
    units: Units,
    identity: str,
) -> tuple[Normalization, ...] | None:
    if _bounds(expected, units) != _bounds(actual, units):
        return None
    left = _views(expected, expected_observation, units)
    right = _views(actual, actual_observation, units)
    if len(left) != len(right):
        return None
    edges: dict[int, list[tuple[int, tuple[Normalization, ...]]]] = {}
    for left_index, wanted in enumerate(left):
        candidates: list[tuple[int, tuple[Normalization, ...]]] = []
        for right_index, candidate in enumerate(right):
            matched = _match_view(wanted, candidate, units, identity)
            if matched is not None:
                candidates.append((right_index, matched))
        if not candidates:
            return None
        edges[left_index] = candidates
    matched_right: dict[int, int] = {}

    def augment(left_index: int, visited: set[int]) -> bool:
        for right_index, _ in edges[left_index]:
            if right_index in visited:
                continue
            visited.add(right_index)
            previous = matched_right.get(right_index)
            if previous is None or augment(previous, visited):
                matched_right[right_index] = left_index
                return True
        return False

    for left_index in sorted(edges, key=lambda index: len(edges[index])):
        if not augment(left_index, set()):
            return None
    return tuple(
        note
        for right_index, left_index in matched_right.items()
        for candidate, records in edges[left_index]
        if candidate == right_index
        for note in records
    )


def _match_view(
    left: PadView, right: PadView, units: Units, identity: str
) -> tuple[Normalization, ...] | None:
    """Match one complete view, including repeated selectors, without dropping multiplicity."""
    if (left.key, left.fields, left.bounds, left.offset) != (
        right.key,
        right.fields,
        right.bounds,
        right.offset,
    ) or len(left.paths) != len(right.paths):
        return None
    edges: dict[int, list[tuple[int, Normalization | None]]] = {}
    for left_index, path in enumerate(left.paths):
        candidates: list[tuple[int, Normalization | None]] = []
        for right_index, candidate in enumerate(right.paths):
            try:
                normalization = compare_geometry(path, candidate, units, identity)
            except PlainEDAError as error:
                if error.diagnostic.code != "NATIVE_GEOMETRY_MISMATCH":
                    raise
            else:
                candidates.append((right_index, normalization))
        if not candidates:
            return None
        edges[left_index] = candidates
    matched_right: dict[int, int] = {}

    def augment(left_index: int, visited: set[int]) -> bool:
        for right_index, _ in edges[left_index]:
            if right_index in visited:
                continue
            visited.add(right_index)
            previous = matched_right.get(right_index)
            if previous is None or augment(previous, visited):
                matched_right[right_index] = left_index
                return True
        return False

    for left_index in sorted(edges, key=lambda index: len(edges[index])):
        if not augment(left_index, set()):
            return None
    return tuple(
        normalization
        for right_index, left_index in matched_right.items()
        for candidate, normalization in edges[left_index]
        if candidate == right_index and normalization is not None
    )
