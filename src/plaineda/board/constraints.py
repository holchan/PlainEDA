"""Bounded Board CSet transport through Allegro's design-owned CSet APIs."""

from __future__ import annotations

from collections import defaultdict

from plaineda.board import model as m
from plaineda.core.constraints import ConstraintRuleValue, CSet, CSetLayerGroup, RuleScope
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Scalar
from plaineda.core.geometry import Line, Path
from plaineda.core.values import Units
from plaineda.footprint.constraints import (
    CONSTRAINTS_SCHEMA,
    LEGACY_SCHEMA,
    Constraints,
    cset_catalog,
)
from plaineda.native.allegro import constraints as native
from plaineda.native.allegro.observation import Observation

_SOURCE_FAMILIES = {native_family: source for source, native_family in native.CSET_FAMILIES.items()}


def topology(board: m.Board) -> tuple[tuple[str, ...], tuple[str, ...]]:
    layers = tuple(
        dict.fromkeys(
            name for stackup in board.technology.effective_stackups for name in stackup.layers
        )
    ) or tuple(layer.name for layer in board.technology.effective_layers)
    if not layers:
        layers = ("TOP", "BOTTOM")
    eligible = tuple(
        layer.name
        for layer in board.technology.effective_layers
        if layer.name in layers
        and layer.function in {m.LayerFunction.SIGNAL, m.LayerFunction.PLANE}
    )
    return layers, eligible


def _state(board: m.Board) -> Constraints:
    unsupported = tuple(
        item.family
        for item in board.constraints.csets
        if item.family not in {"physical", "spacing", "same_net"}
    )
    if unsupported:
        raise PlainEDAError(
            "BOARD_CSET_FAMILY_UNSUPPORTED",
            "Board CSet transport currently supports Physical, Spacing, and SameNet only.",
            unsupported[0],
        )
    return Constraints(csets=board.constraints.csets, source_schema=CONSTRAINTS_SCHEMA)


def require_supported_relations(board: m.Board) -> None:
    """Permit only characterized global and Region-owned constraint relations."""
    if not board.constraints.class_pairs and not board.constraints.regions:
        return
    from plaineda.board.validation import normalized_csets

    classes = {value.name: value for value in board.constraints.net_classes}
    csets = normalized_csets(board)
    region_names = {value.name for value in board.constraints.regions}
    for index, pair in enumerate(board.constraints.class_pairs):
        location = f"constraints.class_pairs[{index}]"
        first, second = (classes.get(name) for name in pair.classes)
        if (
            first is None
            or second is None
            or first.domain != m.NetClassDomain.SPACING
            or second.domain != m.NetClassDomain.SPACING
        ):
            raise PlainEDAError(
                "BOARD_CLASS_PAIR_UNSUPPORTED",
                "This Board profile supports only global or Region-scoped Class-Class relations "
                "between two Spacing NetClasses.",
                location,
                "Physical, SameNet, Electrical, and mixed-domain relations remain fail-closed.",
            )
        if pair.region is not None:
            if pair.region not in region_names:
                raise PlainEDAError(
                    "BOARD_CLASS_PAIR_UNSUPPORTED",
                    "A regional Class-Class relation must name the declared Region owner.",
                    f"{location}.region={pair.region}",
                )
            if pair.classes[0] == pair.classes[1]:
                raise PlainEDAError(
                    "BOARD_CLASS_PAIR_UNSUPPORTED",
                    "Regional Class-Class self-pairs are outside the characterized native slice.",
                    f"{location}.classes={pair.classes[0]}",
                )
        if pair.classes[0] == pair.classes[1] and not any(
            net.classes.spacing == pair.classes[0] for net in board.logical.nets
        ):
            raise PlainEDAError(
                "BOARD_CLASS_PAIR_UNSUPPORTED",
                "A global Spacing self-pair requires a directly populated Spacing NetClass.",
                f"{location}.classes={pair.classes[0]}",
            )
        matching = tuple(
            value for value in csets if value.name == pair.cset and value.family == "spacing"
        )
        if len(matching) != 1:
            raise PlainEDAError(
                "BOARD_CLASS_PAIR_UNSUPPORTED",
                "A Class-Class relation must reference exactly one Spacing CSet.",
                f"{location}.cset={pair.cset}",
                "Physical, SameNet, or ambiguous CSet owners remain fail-closed.",
            )

    if not board.constraints.regions:
        return
    if len(board.constraints.regions) != 1:
        raise _region_unsupported("Only one Region is characterized.", "constraints.regions")
    region = board.constraints.regions[0]
    if region.name != region.name.upper():
        raise _region_unsupported(
            "Allegro persists Region names in uppercase; source must use that observed name.",
            f"constraints.regions[{region.name}].name",
        )
    if region.layers != ("CONSTRAINT REGION/OUTER_LAYERS",):
        raise _region_unsupported(
            "The characterized Region has one shape on CONSTRAINT REGION/OUTER_LAYERS.",
            f"constraints.regions[{region.name}].layers",
        )
    if not characterized_region_rectangle(region.boundary):
        raise _region_unsupported(
            "The characterized Region boundary is one closed axis-aligned rectangle.",
            f"constraints.regions[{region.name}].boundary",
        )
    if len(region.class_rules) > 1:
        raise _region_unsupported(
            "Only one Region-Class relation is characterized in this Board profile.",
            f"constraints.regions[{region.name}].class_rules",
        )
    for index, rule in enumerate(region.class_rules):
        location = f"constraints.regions[{region.name}].class_rules[{index}]"
        net_class = classes.get(rule.class_name)
        if rule.domain is not m.NetClassDomain.PHYSICAL or net_class is None:
            raise _region_unsupported(
                "Only a Region-Class relation to a declared Physical NetClass is characterized.",
                location,
            )
        if net_class.domain is not m.NetClassDomain.PHYSICAL:
            raise _region_unsupported(
                "The Region-Class domain must be Physical.", f"{location}.class={rule.class_name}"
            )
        if not any(net.classes.physical == rule.class_name for net in board.logical.nets):
            raise _region_unsupported(
                "Allegro retains a NetClass only when it has direct Net membership.",
                f"{location}.class={rule.class_name}",
            )
        matching = tuple(
            value for value in csets if value.name == rule.cset and value.family == "physical"
        )
        if len(matching) != 1:
            raise _region_unsupported(
                "A Region-Class relation must name exactly one Physical CSet.",
                f"{location}.cset={rule.cset}",
            )


def _region_unsupported(message: str, location: str) -> PlainEDAError:
    return PlainEDAError(
        "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED",
        message,
        location,
        "Keep the source; this Allegro profile is limited to the independently "
        "characterized Region slice.",
    )


def characterized_region_rectangle(boundary: object) -> bool:
    if not isinstance(boundary, Path) or not boundary.closed or len(boundary.segments) != 4:
        return False
    if not all(isinstance(segment, Line) for segment in boundary.segments):
        return False
    points = tuple(segment.start for segment in boundary.segments)
    if len(set(points)) != 4:
        return False
    if any(
        (segment.start.x != segment.end.x and segment.start.y != segment.end.y)
        for segment in boundary.segments
    ):
        return False
    xs = {point.x for point in points}
    ys = {point.y for point in points}
    if len(xs) != 2 or len(ys) != 2:
        return False
    corners = {(x, y) for x in xs for y in ys}
    return {(point.x, point.y) for point in points} == corners


def plan(board: m.Board) -> tuple[str, ...]:
    require_supported_relations(board)
    result: list[str] = []
    if board.constraints.csets:
        layers, eligible = topology(board)
        result.extend(
            native.plan(_state(board), units=board.units, layers=layers, eligible_layers=eligible)
        )
    if board.constraints.modes:
        modes = _profiled_modes(board.constraints.modes)
        result.extend(native.plan(Constraints(modes=modes, source_schema=LEGACY_SCHEMA)))
    return tuple(result)


def _profiled_modes(modes: tuple[m.ConstraintMode, ...]) -> tuple[m.ConstraintMode, ...]:
    known = native.generic_modes()
    for mode in modes:
        if mode.family == "Electrical":
            # Keep Board Electrical modes restricted to the two named checks
            # characterized by the SPEC/API references and native profile.
            if (
                mode.name not in {"Impedance", "Maximum_Via_Count"}
                or mode.name not in native.DEFAULT_MODES
            ):
                raise PlainEDAError(
                    "BOARD_CONSTRAINT_MODE_UNSUPPORTED",
                    "Only documented Electrical Impedance and Maximum_Via_Count checks "
                    "are supported.",
                    mode.name,
                )
            if mode.value not in {"on", "off", "batch"}:
                raise PlainEDAError(
                    "BOARD_CONSTRAINT_MODE_UNSUPPORTED",
                    "Electrical Impedance and Maximum_Via_Count accept only on, off or batch.",
                    f"{mode.name}={mode.value}",
                )
            continue
        if mode.family not in native.GENERIC_FAMILIES:
            raise PlainEDAError(
                "BOARD_CONSTRAINT_MODE_UNSUPPORTED",
                "Only Physical, Spacing, SameNet, and documented Electrical Impedance and "
                "Maximum_Via_Count modes are supported.",
                mode.family,
            )
        if (mode.family, mode.name) not in known:
            raise PlainEDAError(
                "BOARD_CONSTRAINT_MODE_UNSUPPORTED",
                "The check name is not in the characterized Allegro mode profile.",
                f"{mode.family}.{mode.name}",
            )
        if mode.value not in {"on", "off"}:
            raise PlainEDAError(
                "BOARD_CONSTRAINT_MODE_UNSUPPORTED",
                "Physical, Spacing and SameNet check modes accept only on or off here.",
                f"{mode.family}.{mode.name}={mode.value}",
            )
    return modes


def _vias(value: Scalar, name: str) -> Scalar | tuple[str, ...]:
    if name != "vias":
        return value
    if not isinstance(value, str):
        raise PlainEDAError("BOARD_NATIVE_CSET_UNCLASSIFIED", "Native via lists must be strings.")
    if value == "":
        return ()
    if not value.startswith("VIA:") or not value.endswith(":"):
        raise PlainEDAError("BOARD_NATIVE_CSET_UNCLASSIFIED", "Native via list syntax is unknown.")
    names = tuple(value[4:-1].split(":"))
    if any(not item for item in names):
        raise PlainEDAError(
            "BOARD_NATIVE_CSET_UNCLASSIFIED", "Native via list has an empty member."
        )
    return names


def read_state(observed: Observation, units: Units, board: m.Board) -> m.BoardConstraints:
    """Decode Board CSet values and per-check modes as separate native owners."""
    definitions, modes = native.read_generic(observed, units)
    modes = (*modes, *native.read_electrical_modes(observed))
    layers, eligible = topology(board)
    allowed_layers = set(layers)
    catalog = cset_catalog()
    result: list[CSet] = []
    for definition in definitions:
        family = _SOURCE_FAMILIES.get(definition.family)
        if family is None:
            raise PlainEDAError(
                "BOARD_NATIVE_CSET_UNCLASSIFIED", "Unknown native CSet family.", definition.family
            )
        common: dict[str, ConstraintRuleValue] = {}
        per_layer: dict[str, dict[str, ConstraintRuleValue]] = defaultdict(dict)
        global_values: dict[str, set[Scalar | tuple[str, ...]]] = defaultdict(set)
        for value in definition.values:
            spec = catalog.find(family, value.name)
            selected = value.value
            if value.name == "vias":
                selected = _vias(selected, value.name)
            rule = ConstraintRuleValue(value.name, selected)
            if spec.scope is RuleScope.GLOBAL_CSET:
                global_values[value.name].add(selected)
                continue
            layer = value.layer.rsplit("/", 1)[-1]
            if layer not in allowed_layers:
                raise PlainEDAError(
                    "BOARD_NATIVE_CSET_LAYER_UNSUPPORTED",
                    "Native CSet values refer to a layer outside the Board stackups.",
                    value.layer,
                )
            if value.name in per_layer[layer]:
                raise PlainEDAError(
                    "BOARD_NATIVE_CSET_UNCLASSIFIED",
                    "Native layer aliases produce a repeated CSet owner.",
                    f"{definition.name}.{layer}.{value.name}",
                )
            per_layer[layer][value.name] = rule

        for name, values in global_values.items():
            if len(values) != 1:
                raise PlainEDAError(
                    "BOARD_NATIVE_CSET_UNCLASSIFIED",
                    "A global CSet value differs between native layer queries.",
                    f"{definition.name}.{name}",
                )
            common[name] = ConstraintRuleValue(name, next(iter(values)))

        if eligible:
            candidates = set(per_layer[eligible[0]])
            for layer in eligible[1:]:
                candidates.intersection_update(per_layer[layer])
            for name in sorted(candidates):
                values = {per_layer[layer][name].value for layer in eligible}
                if len(values) == 1:
                    value = next(iter(values))
                    common[name] = ConstraintRuleValue(name, value)
                    for layer in eligible:
                        del per_layer[layer][name]

        grouped: dict[tuple[ConstraintRuleValue, ...], list[str]] = defaultdict(list)
        layer_order = {name: index for index, name in enumerate(layers)}
        for layer, rules in per_layer.items():
            if rules:
                grouped[tuple(rules[name] for name in sorted(rules))].append(layer)
        groups = tuple(
            CSetLayerGroup(tuple(sorted(names, key=layer_order.__getitem__)), rules)
            for rules, names in sorted(
                grouped.items(),
                key=lambda item: (
                    tuple(layer_order[name] for name in sorted(item[1])),
                    tuple((rule.name, repr(rule.value)) for rule in item[0]),
                ),
            )
        )
        result.append(
            CSet(
                definition.name,
                family,
                tuple(common[name] for name in sorted(common)),
                groups,
                definition.locked,
            )
        )
    return m.BoardConstraints(
        csets=tuple(sorted(result, key=lambda value: (value.family, value.name))),
        modes=modes,
    )


def read(observed: Observation, units: Units, board: m.Board) -> tuple[CSet, ...]:
    """Read the existing CSet-only view for callers that do not need mode state."""
    return read_state(observed, units, board).csets


def signature(
    board: m.Board, csets: tuple[CSet, ...] | None = None
) -> tuple[tuple[object, ...], ...]:
    """Compare sparse source CSets after native-profile default canonicalization."""
    layers, eligible = topology(board)
    selected = board.constraints.csets if csets is None else csets
    state = Constraints(csets=selected, source_schema=CONSTRAINTS_SCHEMA)
    return native.cset_signature(state, board.units, layers=layers, eligible_layers=eligible)
