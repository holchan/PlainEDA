"""Cross-section Board validation before any native mutation or publication."""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal

from plaineda.board import model as m
from plaineda.board.placement import component_pin_position
from plaineda.board.routing import validate_arcs
from plaineda.core import boundaries
from plaineda.core.composition import identity_selector
from plaineda.core.constraints import CSet, NormalizedCSet, normalize_cset
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.geometry import Line, Path, Point, area_geometry_data
from plaineda.footprint.contacts import Pin, padstack_registry
from plaineda.footprint.package import Footprint
from plaineda.footprint.properties import Definition as FootprintPropertyDefinition
from plaineda.footprint.sources import Sources


def normalized_csets(board: m.Board) -> tuple[CSet, ...]:
    """Validate CSet profile values and order layer scopes by the Board stackup."""
    return tuple(item.source for item in cset_scopes(board))


def cset_scopes(board: m.Board) -> tuple[NormalizedCSet, ...]:
    """Resolve CSet values against the Board stackup and eligible conductors."""
    if not board.constraints.csets:
        return ()
    from plaineda.footprint.constraints import cset_catalog

    set_keys = {
        (value.family.value.replace("-", "_"), value.name.casefold())
        for value in board.constraints.sets
    }
    cset_keys = tuple((cset.family, cset.name.casefold()) for cset in board.constraints.csets)
    if len(set(cset_keys)) != len(cset_keys) or any(key in set_keys for key in cset_keys):
        raise PlainEDAError("CSET_KEY_CONFLICT", "CSet names must be unique within each family.")
    stackup_layers = tuple(
        dict.fromkeys(
            name for stackup in board.technology.effective_stackups for name in stackup.layers
        )
    )
    if not stackup_layers:
        stackup_layers = ("TOP", "BOTTOM")
    layers_by_name = {layer.name: layer for layer in board.technology.effective_layers}
    eligible_layers = {
        name
        for name in stackup_layers
        if layers_by_name[name].function in {m.LayerFunction.SIGNAL, m.LayerFunction.PLANE}
    }
    layer_order = {name: index for index, name in enumerate(stackup_layers)}
    catalog = cset_catalog()
    return tuple(
        normalize_cset(
            cset,
            catalog,
            layers=stackup_layers,
            eligible_layers=eligible_layers,
            layer_order=layer_order,
            cset_index=index,
        )
        for index, cset in enumerate(board.constraints.csets)
    )


def net_class_cset_family(board: m.Board, net_class: m.NetClass) -> str | None:
    """Resolve a class's CSet family from its native domain and declared names."""
    if not net_class.cset:
        return None
    family_options = {
        m.NetClassDomain.PHYSICAL: {"physical"},
        m.NetClassDomain.SPACING: {"spacing", "same_net"},
        m.NetClassDomain.ELECTRICAL: {"electrical"},
    }[net_class.domain]
    candidates = tuple(
        cset.family
        for cset in board.constraints.csets
        if cset.name == net_class.cset and cset.family in family_options
    )
    location = f"constraints.net_classes[{net_class.name}].cset"
    if not candidates:
        raise PlainEDAError(
            "BOARD_DANGLING_CONSTRAINT_REFERENCE",
            "NetClass CSet must name a declared CSet compatible with its native domain.",
            location,
        )
    if len(candidates) != 1:
        raise PlainEDAError(
            "BOARD_AMBIGUOUS_CONSTRAINT_REFERENCE",
            "NetClass CSet name selects more than one compatible family.",
            location,
        )
    return candidates[0]


def _validate_uniqueness(board: m.Board, definitions: dict[str, Footprint]) -> None:
    if any(definition.id != definition.footprint.id for definition in board.footprints):
        raise PlainEDAError(
            "REFERENCE_ID_MISMATCH",
            "A Footprint binding key must match its explicitly expected source identity.",
        )
    for values, label in (
        (tuple(definitions), "Footprint definition"),
        (tuple(item.id.value for item in board.footprints), "Footprint definition"),
        (tuple(item.id.value for item in board.padstacks), "padstack"),
        (tuple(item.refdes for item in board.placement.components), "component"),
        (tuple(item.name for item in board.logical.nets), "net"),
        (tuple(item.name for item in board.logical.diff_pairs), "DiffPair"),
        (tuple(item.name for item in board.logical.net_groups), "NetGroup"),
        (tuple(item.name for item in board.logical.pin_pairs), "PinPair"),
        (tuple(item.name for item in board.logical.match_groups), "MatchGroup"),
        (tuple(item.name for item in board.logical.buses), "bus"),
        (tuple(item.net for item in board.logical.schedules), "schedule net"),
        (tuple(item.name for item in board.logical.xnets), "XNet"),
        (tuple(item.name for item in board.constraints.net_classes), "NetClass"),
        (tuple(item.name for item in board.constraints.regions), "Region"),
        (tuple(item.name for item in board.constraints.class_tables), "class table"),
        (tuple(item.id.value for item in board.module_definitions), "Module definition"),
        (
            tuple(item.id.value for item in board.via_structure_definitions),
            "ViaStructure definition",
        ),
        (tuple(item.name for item in board.placement.modules), "Module occurrence"),
        (tuple(item.name for item in board.routing.via_arrays), "ViaArray"),
        (tuple(item.name for item in board.manufacturing.films), "film"),
        (tuple(item.name for item in board.properties.groups), "group"),
        (tuple(item.name for item in board.attachments), "attachment"),
        (tuple(zone.name for zone in board.technology.zones if zone.name is not None), "zone"),
    ):
        m.unique(values, label)

    for net_class in board.constraints.net_classes:
        if net_class.name != net_class.name.upper():
            raise PlainEDAError(
                "BOARD_NONCANONICAL_NET_CLASS_NAME",
                "Allegro stores NetClass names in uppercase; use that persisted name in source.",
                f"constraints.net_classes[{net_class.name}].name",
                "PlainEDA does not rename a semantic key or its references implicitly.",
            )


def _zone_rectangle(boundary: object) -> tuple[Decimal, Decimal, Decimal, Decimal] | None:
    if not isinstance(boundary, Path) or not boundary.closed or len(boundary.segments) != 4:
        return None
    if not all(isinstance(segment, Line) for segment in boundary.segments):
        return None
    if any(
        segment.start.x != segment.end.x and segment.start.y != segment.end.y
        for segment in boundary.segments
    ):
        return None
    points = {(segment.start.x, segment.start.y) for segment in boundary.segments}
    xs = {x for x, _ in points}
    ys = {y for _, y in points}
    if len(xs) != 2 or len(ys) != 2 or points != {(x, y) for x in xs for y in ys}:
        return None
    return min(xs), min(ys), max(xs), max(ys)


class _ZoneInteriorOverlap(PlainEDAError):
    """Retain the two resolved field paths without encoding them in a delimiter."""

    def __init__(self, locations: tuple[str, str]) -> None:
        self.locations = locations
        super().__init__(
            "BOARD_ZONE_INTERIOR_OVERLAP",
            "Rectangular stackup zone interiors must be disjoint.",
            "; ".join(locations),
            "Edit the zone boundaries to remove their positive-area intersection; "
            "shared edges and corners are allowed.",
        )


def _zone_selector(name: str | None, index: int) -> str:
    if name is None:
        return f"index={index}"
    return identity_selector(Table((("name", name),)), f"index={index}", key="name")


def _zone_location(zone: m.Zone, index: int) -> str:
    return f"technology.zones[{_zone_selector(zone.name, index)}].boundary"


def _validate_zone_interiors(technology: m.BoardTechnology) -> None:
    rectangles = tuple(_zone_rectangle(zone.boundary) for zone in technology.zones)
    for index, first in enumerate(rectangles):
        if first is None:
            continue
        for other_index in range(index + 1, len(rectangles)):
            second = rectangles[other_index]
            if second is None:
                continue
            # Strict comparisons admit shared edges/corners without context arithmetic.
            if max(first[0], second[0]) < min(first[2], second[2]) and max(
                first[1], second[1]
            ) < min(first[3], second[3]):
                locations: tuple[str, str] = (
                    _zone_location(technology.zones[index], index),
                    _zone_location(technology.zones[other_index], other_index),
                )
                raise _ZoneInteriorOverlap(locations)


def _validate_components_and_pins(
    board: m.Board,
    definitions: dict[str, Footprint],
    pads: set[str],
    point: object,
) -> tuple[set[str], dict[str, Point]]:
    from collections.abc import Callable
    from typing import cast

    check_point = cast(Callable[[Point], None], point)
    terminal_positions: dict[str, Point] = {}
    terminals: set[str] = set()
    owned_pins: set[tuple[str, str]] = set()
    for component in board.placement.components:
        if component.footprint not in definitions:
            raise PlainEDAError(
                "BOARD_DANGLING_FOOTPRINT_REFERENCE",
                "Component Footprint definition is not declared.",
                component.footprint,
            )
        check_point(component.at)
    for component, footprint, terminal in _placed_numbered_pins(board, definitions):
        selector = component.refdes + "." + terminal.number
        if selector in terminals:
            raise PlainEDAError(
                "BOARD_AMBIGUOUS_PIN_REFERENCE",
                "A component pin number is not unique.",
                selector,
            )
        terminals.add(selector)
        owned_pins.add((component.refdes, terminal.number))
        position = component_pin_position(board, component, footprint, terminal)
        if position is not None:
            terminal_positions[selector] = position
    for component in board.placement.components:
        for override in component.pin_overrides:
            if (component.refdes, override.pin) not in owned_pins:
                raise PlainEDAError(
                    "BOARD_DANGLING_PIN_REFERENCE",
                    f"Pin override on component {component.refdes!r} selects undeclared pin "
                    f"{override.pin!r}.",
                    f"placement.components[{component.refdes}].pin_overrides[{override.pin}].pin",
                )
            if override.padstack is not None and override.padstack not in pads:
                raise PlainEDAError(
                    "BOARD_DANGLING_PADSTACK_REFERENCE",
                    "Pin replacement recipe is not declared by the Board or a Footprint.",
                    f"placement.components[{component.refdes}].pin_overrides[{override.pin}].padstack",
                )
    return terminals, terminal_positions


def _placed_numbered_pins(
    board: m.Board, definitions: dict[str, Footprint]
) -> Iterator[tuple[m.Component, Footprint, Pin]]:
    """Yield each numbered pin on every placed Footprint occurrence."""
    for component in board.placement.components:
        footprint = definitions.get(component.footprint)
        if footprint is None:
            continue
        for pin in Pin.read_all(footprint.section("pins")):
            if pin.kind == "NUMBERED":
                yield component, footprint, pin


def _validate_logical_relations(
    board: m.Board,
    check_net: object,
    check_pin: object,
) -> dict[str, str]:
    from collections.abc import Callable
    from typing import cast

    net = cast(Callable[[str], None], check_net)
    pin = cast(Callable[[str], None], check_pin)
    membership: dict[str, str] = {}
    for value in board.logical.nets:
        m.unique(value.pins, "net pin member")
        for selector in value.pins:
            pin(selector)
            if selector in membership:
                raise PlainEDAError(
                    "BOARD_CONTRADICTORY_PIN_NET",
                    "A terminal belongs to more than one authored net.",
                    selector,
                )
            membership[selector] = value.name
    for pair in board.logical.diff_pairs:
        net(pair.positive)
        net(pair.negative)
        if pair.positive == pair.negative:
            raise PlainEDAError(
                "BOARD_INVALID_DIFF_PAIR", "DiffPair members must be distinct.", pair.name
            )
    for collection in (board.logical.net_groups, board.logical.buses, board.logical.xnets):
        for group in collection:
            m.unique(group.nets, "net member")
            for name in group.nets:
                net(name)
    for xnet in board.logical.xnets:
        for selector in xnet.bridge_pins:
            pin(selector)
            if selector in membership and membership[selector] not in set(xnet.nets):
                raise PlainEDAError(
                    "BOARD_INVALID_XNET_BRIDGE_PIN",
                    "XNet bridge pin net membership must belong to the XNet.",
                    selector,
                )
    xnet_net_owners: set[str] = set()
    for xnet in board.logical.xnets:
        for name in xnet.nets:
            if name in xnet_net_owners:
                raise PlainEDAError(
                    "BOARD_OVERLAPPING_XNET",
                    "A net may belong to at most one XNet.",
                    name,
                )
            xnet_net_owners.add(name)
    bridge_pins = {selector for xnet in board.logical.xnets for selector in xnet.bridge_pins}
    for component in board.placement.components:
        for override in component.pin_overrides:
            if override.no_connect is True:
                selector = f"{component.refdes}.{override.pin}"
                if selector in membership:
                    raise PlainEDAError(
                        "BOARD_CONTRADICTORY_NO_CONNECT",
                        "A no-connect pin cannot belong to an authored net.",
                        selector,
                    )
                if selector in bridge_pins:
                    raise PlainEDAError(
                        "BOARD_CONTRADICTORY_NO_CONNECT",
                        "A no-connect pin cannot be an XNet bridge pin.",
                        selector,
                    )
    for pair in board.logical.pin_pairs:
        if len(pair.pins) != 2 or pair.pins[0] == pair.pins[1]:
            raise PlainEDAError(
                "BOARD_INVALID_PIN_PAIR",
                "PinPair requires two distinct physical terminals.",
                pair.name,
            )
        for selector in pair.pins:
            pin(selector)
        pair_net_owners = tuple(membership.get(selector) for selector in pair.pins)
        if not all(pair_net_owners):
            raise PlainEDAError(
                "BOARD_INVALID_PIN_PAIR",
                "PinPair terminals must each belong to an assigned net.",
                pair.name,
            )
        shared_xnet = any(
            set(pair_net_owners).issubset(set(xnet.nets)) for xnet in board.logical.xnets
        )
        if len(set(pair_net_owners)) != 1 and not shared_xnet:
            raise PlainEDAError(
                "BOARD_INVALID_PIN_PAIR",
                "PinPair terminals must belong to the same native net or authored XNet.",
                pair.name,
            )
    pinpair_keys = {pair.name for pair in board.logical.pin_pairs}
    for group in board.logical.match_groups:
        if not group.pin_pairs and not group.nets:
            raise PlainEDAError(
                "BOARD_EMPTY_MATCH_GROUP",
                "MatchGroup must contain at least one member.",
                group.name,
            )
        m.unique(group.pin_pairs, "MatchGroup PinPair member")
        m.unique(group.nets, "MatchGroup net member")
        for name in group.nets:
            net(name)
        for name in group.pin_pairs:
            if name not in pinpair_keys:
                raise PlainEDAError(
                    "BOARD_DANGLING_PINPAIR_REFERENCE", "MatchGroup PinPair is not declared.", name
                )
    for schedule in board.logical.schedules:
        net(schedule.net)
        m.unique(schedule.pins, "schedule pin")
        for selector in schedule.pins:
            pin(selector)
            if membership.get(selector) != schedule.net:
                raise PlainEDAError(
                    "BOARD_INVALID_SCHEDULE",
                    "A scheduled pin must belong to the scheduled net.",
                    selector,
                )
    return membership


def _validate_constraints(board: m.Board, check_target: object) -> None:
    from collections.abc import Callable
    from typing import cast

    target = cast(Callable[[m.Target], None], check_target)
    set_keys = {(value.family, value.name) for value in board.constraints.sets}
    if len(set_keys) != len(board.constraints.sets):
        raise PlainEDAError("BOARD_DUPLICATE_KEY", "Duplicate constraint set within a family.")
    normalized = normalized_csets(board)
    cset_keys = {
        (m.ConstraintFamily(cset.family.replace("_", "-")), cset.name) for cset in normalized
    }
    all_set_keys = set_keys | cset_keys
    cset_names = {
        family: {cset.name for cset in normalized if cset.family == family}
        for family in {cset.family for cset in normalized}
    }
    net_classes = {value.name: value for value in board.constraints.net_classes}
    pair_family_options = {
        m.NetClassDomain.PHYSICAL: {"physical"},
        m.NetClassDomain.SPACING: {"spacing", "same_net"},
        m.NetClassDomain.ELECTRICAL: {"electrical"},
    }
    region_names = {region.name for region in board.constraints.regions}
    class_pair_keys: set[tuple[m.NetClassDomain, str | None, tuple[str, str]]] = set()
    for index, pair in enumerate(board.constraints.class_pairs):
        location = f"constraints.class_pairs[{index}]"
        if pair.region is not None and pair.region not in region_names:
            raise PlainEDAError(
                "BOARD_DANGLING_CLASS_PAIR_REGION_REFERENCE",
                "A regional Class-Class relation must reference a declared Region.",
                f"{location}.region={pair.region}",
            )
        pair_classes: list[m.NetClass] = []
        for name in pair.classes:
            selected = net_classes.get(name)
            if selected is None:
                raise PlainEDAError(
                    "BOARD_DANGLING_CLASS_PAIR_REFERENCE",
                    "A Class-Class relation must reference declared NetClasses.",
                    f"{location}.classes[{name}]",
                )
            pair_classes.append(selected)
        first, second = pair_classes
        if first.domain != second.domain:
            raise PlainEDAError(
                "BOARD_CLASS_PAIR_DOMAIN_MISMATCH",
                "Both classes in a Class-Class relation must have the same domain.",
                f"{location}.classes",
            )
        compatible_families = pair_family_options[first.domain]
        matching_csets = tuple(
            cset
            for cset in normalized
            if cset.name == pair.cset and cset.family in compatible_families
        )
        if not matching_csets:
            raise PlainEDAError(
                "BOARD_DANGLING_CONSTRAINT_REFERENCE",
                "A Class-Class relation must reference a declared CSet compatible with "
                "its class domain.",
                f"{location}.cset={pair.cset}",
            )
        if len(matching_csets) != 1:
            raise PlainEDAError(
                "BOARD_AMBIGUOUS_CONSTRAINT_REFERENCE",
                "A Class-Class CSet name must select one compatible family.",
                f"{location}.cset={pair.cset}",
            )
        key = (first.domain, pair.region, pair.classes)
        if key in class_pair_keys:
            raise PlainEDAError(
                "BOARD_DUPLICATE_CLASS_PAIR",
                "A Class-Class pair can be declared only once per domain and scope, "
                "including reversed order.",
                f"{location}.classes={pair.classes}",
            )
        class_pair_keys.add(key)

    for net_class in board.constraints.net_classes:
        net_class_cset_family(board, net_class)
    for region in board.constraints.regions:
        for index, rule in enumerate(region.class_rules):
            location = f"constraints.regions[{region.name}].class_rules[{index}]"
            net_class = net_classes.get(rule.class_name)
            if net_class is None:
                raise PlainEDAError(
                    "BOARD_DANGLING_REGION_CLASS_REFERENCE",
                    "A Region-Class relation must reference a declared NetClass.",
                    f"{location}.class={rule.class_name}",
                )
            if net_class.domain != rule.domain:
                raise PlainEDAError(
                    "BOARD_REGION_CLASS_DOMAIN_MISMATCH",
                    "The Region-Class domain must match its NetClass domain.",
                    f"{location}.domain={rule.domain.value}",
                )
            matching_csets = tuple(
                cset
                for cset in normalized
                if cset.name == rule.cset and cset.family in pair_family_options[rule.domain]
            )
            if not matching_csets:
                raise PlainEDAError(
                    "BOARD_DANGLING_REGION_CSET_REFERENCE",
                    "A Region-Class relation must reference a declared CSet compatible "
                    "with its domain.",
                    f"{location}.cset={rule.cset}",
                )
            if len(matching_csets) != 1:
                raise PlainEDAError(
                    "BOARD_AMBIGUOUS_REGION_CSET_REFERENCE",
                    "A Region-Class CSet name must select one compatible family.",
                    f"{location}.cset={rule.cset}",
                )
    class_fields = {
        m.NetClassDomain.PHYSICAL: "physical",
        m.NetClassDomain.SPACING: "spacing",
        m.NetClassDomain.ELECTRICAL: "electrical",
    }
    for logical_net in board.logical.nets:
        for domain, field_name in class_fields.items():
            name = getattr(logical_net.classes, field_name)
            if not name:
                continue
            net_class = net_classes.get(name)
            location = f"logical.nets[{logical_net.name}].classes.{field_name}"
            if net_class is None:
                raise PlainEDAError(
                    "BOARD_DANGLING_NET_CLASS_REFERENCE",
                    "Net class membership must name a declared NetClass.",
                    location,
                )
            if net_class.domain != domain:
                raise PlainEDAError(
                    "BOARD_NET_CLASS_DOMAIN_MISMATCH",
                    "Net class membership must use the field matching the class domain.",
                    location,
                )
        for family in ("physical", "spacing", "same_net", "electrical"):
            name = getattr(logical_net.csets, family)
            if name and name not in cset_names.get(family, set()):
                raise PlainEDAError(
                    "BOARD_DANGLING_CONSTRAINT_REFERENCE",
                    "Net CSet assignment must reference a declared CSet in the same family.",
                    f"logical.nets[{logical_net.name}].csets.{family}={name}",
                )
    all_assignments = (
        *board.constraints.assignments,
        *(
            assignment
            for table in board.constraints.class_tables
            for assignment in table.assignments
        ),
    )
    for assignment in all_assignments:
        target(assignment.target)
        matches = tuple(
            key
            for key in all_set_keys
            if key[1] == assignment.set
            and (assignment.family is None or key[0] == assignment.family)
        )
        if not matches:
            raise PlainEDAError(
                "BOARD_DANGLING_CONSTRAINT_REFERENCE",
                "Constraint set is not declared.",
                assignment.set,
            )
        if len(matches) != 1:
            raise PlainEDAError(
                "BOARD_AMBIGUOUS_CONSTRAINT_REFERENCE",
                "A set name must select one family.",
                assignment.set,
            )
        if assignment.target.net and matches[0] in cset_keys:
            raise PlainEDAError(
                "BOARD_CSET_NET_OWNER_REQUIRED",
                "A generic CSet association belongs on the owning logical Net.",
                f"logical.nets[{assignment.target.net}].csets",
                "Use Net.csets with the matching family field.",
            )
    for override in board.constraints.overrides:
        target(override.target)
    for region in board.constraints.regions:
        for name in region.layers:
            if name != "CONSTRAINT REGION/OUTER_LAYERS":
                raise PlainEDAError(
                    "BOARD_UNSUPPORTED_REGION_LAYER",
                    "This Board profile supports only CONSTRAINT REGION/OUTER_LAYERS.",
                    f"constraints.regions[{region.name}].layers={name}",
                )


def _validate_groups_properties_and_nested(
    board: m.Board, check_target: object, check_via: object
) -> None:
    from collections.abc import Callable
    from typing import cast

    target = cast(Callable[[m.Target], None], check_target)
    via = cast(Callable[[m.ViaLocator, str], None], check_via)
    shape_index: dict[tuple[str, str, Table], int] = {}
    for shape in board.copper.shapes:
        key = shape.net, shape.layer, area_geometry_data(shape.boundary)
        shape_index[key] = shape_index.get(key, 0) + 1
    for group in board.properties.groups:
        if len(group.members) != len(set(group.members)):
            raise PlainEDAError(
                "BOARD_DUPLICATE_GROUP_MEMBER", "Generic membership is set-like.", group.name
            )
        for member in group.members:
            target(member)
        for locator in group.vias:
            via(locator, "")
        for locator in group.shapes:
            key = locator.net, locator.layer, area_geometry_data(locator.boundary)
            if shape_index.get(key, 0) != 1:
                raise PlainEDAError(
                    "BOARD_INVALID_SHAPE_LOCATOR",
                    "A generic group must select exactly one physical authored shape.",
                )
    property_scopes = (
        board.properties.values,
        *(value.properties for value in board.logical.nets),
        *(value.properties for value in board.placement.components),
        *(
            override.properties
            for component in board.placement.components
            for override in component.pin_overrides
        ),
        *(value.properties for value in board.routing.vias),
        *(value.properties for value in board.copper.shapes),
        *(value.properties for value in board.properties.assignments),
    )
    for properties in property_scopes:
        # Dictionary lookup and native readback use case-folded names. Two
        # spellings on one owner would therefore compete for one native slot.
        m.unique(tuple(value.name.casefold() for value in properties), "user property")
    property_names = tuple(item.name.casefold() for item in board.properties.definitions)
    if len(property_names) != len(set(property_names)):
        raise PlainEDAError(
            "BOARD_DUPLICATE_PROPERTY_DEFINITION", "Duplicate property declaration name."
        )
    package_property_names = {
        definition.name.casefold()
        for footprint in board.footprints
        for definition in FootprintPropertyDefinition.read_all(
            footprint.footprint.section("properties")
        )
    }
    for definition in board.properties.definitions:
        if definition.name.casefold() in package_property_names:
            raise PlainEDAError(
                "BOARD_PROPERTY_OWNER_CONFLICT",
                "A dictionary already declared by an embedded Footprint cannot be re-owned "
                "by the Board.",
                definition.name,
            )
    for owner, definitions in (
        ("module_definitions", board.module_definitions),
        ("via_structure_definitions", board.via_structure_definitions),
    ):
        for definition in definitions:
            try:
                m.Board(
                    definition.id,
                    definition.id.value,
                    board.units,
                    technology=board.technology,
                    logical=definition.logical,
                    placement=m.BoardPlacement(definition.components)
                    if isinstance(definition, m.ModuleDefinition)
                    else m.BoardPlacement(),
                    routing=definition.routing,
                    copper=definition.copper,
                    drawing=definition.drawing,
                    footprints=board.footprints
                    if isinstance(definition, m.ModuleDefinition)
                    else (),
                    padstacks=board.padstacks,
                )
            except PlainEDAError as error:
                diagnostic = error.diagnostic
                if diagnostic.code != "BOARD_NONCONDUCTOR_LAYER":
                    raise
                raise PlainEDAError(
                    diagnostic.code,
                    diagnostic.message,
                    f"{owner}[id={definition.id.value}].{diagnostic.location}",
                    diagnostic.remedy,
                    diagnostic.report_path,
                ) from error


def validate(board: m.Board) -> None:
    validate_arcs(board.routing.routes)
    layers_by_name = {layer.name: layer for layer in board.technology.effective_layers}
    layers = set(layers_by_name)
    nets = {net.name for net in board.logical.nets}
    definitions = {definition.id.value: definition.footprint for definition in board.footprints}
    components = {component.refdes: component for component in board.placement.components}
    pads = set(padstack_registry(board.padstacks))
    pads.update(
        recipe.name
        for definition in board.footprints
        for recipe in Sources.resolved(definition.footprint).padstacks
    )
    _validate_uniqueness(board, definitions)
    _validate_zone_interiors(board.technology)

    def layer(name: str) -> None:
        if name not in layers:
            raise PlainEDAError("BOARD_DANGLING_LAYER_REFERENCE", "Layer is not declared.", name)

    def conductor_layer(name: str, field: str) -> None:
        layer(name)
        selected = layers_by_name[name]
        if selected.function not in {m.LayerFunction.SIGNAL, m.LayerFunction.PLANE}:
            raise PlainEDAError(
                "BOARD_NONCONDUCTOR_LAYER",
                f"Layer '{name}' has nonconducting function '{selected.function.value}'.",
                field,
                "Assign copper to a layer whose function is signal or plane.",
            )

    def net(name: str) -> None:
        if name not in nets:
            raise PlainEDAError("BOARD_DANGLING_NET_REFERENCE", "Net is not declared.", name)

    def grid(value: Decimal) -> None:
        from decimal import localcontext

        with localcontext() as ctx:
            ctx.prec = max(ctx.prec, 200)
            off_grid = bool(value % board.units.quantum)
        if off_grid:
            raise PlainEDAError(
                "BOARD_OFF_GRID",
                "A physical dimension is not representable at the declared accuracy.",
                str(value),
            )

    def point(at: Point) -> None:
        grid(at.x)
        grid(at.y)

    terminals, terminal_positions = _validate_components_and_pins(board, definitions, pads, point)

    def pin(selector: str) -> None:
        if selector not in terminals:
            raise PlainEDAError(
                "BOARD_DANGLING_PIN_REFERENCE",
                "Use an existing component refdes and Footprint pin number.",
                selector,
            )

    membership = _validate_logical_relations(board, net, pin)
    component_keys = set(components)
    diffpair_keys = {pair.name for pair in board.logical.diff_pairs}
    netclass_keys = {group.name for group in board.constraints.net_classes}
    region_keys = {region.name for region in board.constraints.regions}
    matchgroup_keys = {group.name for group in board.logical.match_groups}

    def target(value: m.Target) -> None:
        possibilities = (
            (value.net, nets),
            (value.component, component_keys),
            (value.pin, terminals),
            (value.layer, layers),
            (value.diff_pair, diffpair_keys),
            (value.net_class, netclass_keys),
            (value.region, region_keys),
            (value.match_group, matchgroup_keys),
        )
        for selected, keys in possibilities:
            if selected and selected not in keys:
                raise PlainEDAError(
                    "BOARD_DANGLING_TARGET_REFERENCE", "Semantic target is not declared.", selected
                )

    _validate_constraints(board, target)
    for index, value in enumerate(board.routing.vias):
        net(value.net)
        point(value.at)
        if value.padstack not in pads:
            raise PlainEDAError(
                "BOARD_DANGLING_PADSTACK_REFERENCE", "Via padstack is not declared.", value.padstack
            )
        for field, name in (("from_layer", value.from_layer), ("to_layer", value.to_layer)):
            if name:
                conductor_layer(name, f"routing.vias[index={index}].{field}")

    via_index: dict[m.ViaLocator, list[m.Via]] = {}
    for value in board.routing.vias:
        locator = m.ViaLocator(value.at, value.padstack, value.from_layer, value.to_layer)
        via_index.setdefault(locator, []).append(value)

    def via(locator: m.ViaLocator, expected_net: str = "", location: str = "") -> None:
        matches = [
            value
            for value in via_index.get(locator, ())
            if not expected_net or value.net == expected_net
        ]
        if len(matches) != 1:
            raise PlainEDAError(
                "BOARD_INVALID_VIA_LOCATOR",
                "A structural via assertion must select exactly one matching via.",
                location,
            )

    for index, route in enumerate(board.routing.routes):
        net(route.net)
        conductor_layer(route.layer, f"routing.routes[index={index}].layer")
        grid(route.width)
        for segment in route.segments:
            point(segment.geometry.start)
            point(segment.geometry.end)
            if segment.width is not None:
                grid(segment.width)
        for field, selector, position in (
            ("start_pin", route.start_pin, route.segments[0].geometry.start),
            ("end_pin", route.end_pin, route.segments[-1].geometry.end),
        ):
            location = f"routing.routes[index={index}].{field}"
            if selector:
                pin(selector)
                if membership.get(selector) != route.net:
                    raise PlainEDAError(
                        "BOARD_INVALID_ROUTE_ENDPOINT",
                        "Asserted endpoint pin belongs to another net or has no membership.",
                        location,
                    )
                expected = terminal_positions.get(selector)
                if expected is None:
                    raise PlainEDAError(
                        "BOARD_INVALID_ROUTE_ENDPOINT",
                        "The asserted pin position cannot be resolved exactly.",
                        location,
                    )
                if expected != position:
                    raise PlainEDAError(
                        "BOARD_INVALID_ROUTE_ENDPOINT",
                        "Route endpoint differs from its asserted pin location.",
                        location,
                    )
        for field, locator, position in (
            ("start_via", route.start_via, route.segments[0].geometry.start),
            ("end_via", route.end_via, route.segments[-1].geometry.end),
        ):
            location = f"routing.routes[index={index}].{field}"
            if locator is not None:
                via(locator, route.net, location)
                if locator.from_layer:
                    spans = (
                        stackup.layers[
                            min(
                                stackup.layers.index(locator.from_layer),
                                stackup.layers.index(locator.to_layer),
                            ) : max(
                                stackup.layers.index(locator.from_layer),
                                stackup.layers.index(locator.to_layer),
                            )
                            + 1
                        ]
                        for stackup in board.technology.effective_stackups
                        if locator.from_layer in stackup.layers
                        and locator.to_layer in stackup.layers
                    )
                    if not any(route.layer in span for span in spans):
                        raise PlainEDAError(
                            "BOARD_INVALID_ROUTE_ENDPOINT",
                            "The asserted via span does not reach the route layer "
                            "in a declared stackup.",
                            location,
                        )
                if position != locator.at:
                    raise PlainEDAError(
                        "BOARD_INVALID_ROUTE_ENDPOINT",
                        "Route endpoint differs from its asserted via.",
                        location,
                    )
    for array in board.routing.via_arrays:
        net(array.net)
        for locator in array.members:
            via(locator, array.net)
    for index, shape in enumerate(board.copper.shapes):
        net(shape.net)
        conductor_layer(shape.layer, f"copper.shapes[index={index}].layer")
        if boundaries.supported(shape.boundary):
            for void_index, hole in enumerate(shape.voids):
                if boundaries.supported(hole) and not boundaries.strictly_contains(
                    shape.boundary, hole
                ):
                    raise PlainEDAError(
                        "BOARD_INVALID_COPPER_VOID",
                        "A copper void must be strictly contained within its parent boundary.",
                        f"copper.shapes[index={index},net={shape.net}].voids[{void_index}]",
                    )
    for drawing in board.drawing.geometry:
        if drawing.layer and "/" not in drawing.layer:
            layer(drawing.layer)
    for text in board.drawing.texts:
        if text.layer and "/" not in text.layer:
            layer(text.layer)
        point(text.at)
    for module in board.placement.modules:
        if module.definition not in {
            definition.id.value for definition in board.module_definitions
        }:
            raise PlainEDAError(
                "BOARD_DANGLING_MODULE_REFERENCE",
                "Module definition is not declared.",
                module.definition,
            )
    for occurrence in board.placement.via_structures:
        if occurrence.definition not in {
            definition.id.value for definition in board.via_structure_definitions
        }:
            raise PlainEDAError(
                "BOARD_DANGLING_VIASTRUCTURE_REFERENCE",
                "ViaStructure definition is not declared.",
                occurrence.definition,
            )
        net(occurrence.net)
    backdrill = board.manufacturing.backdrill
    if backdrill is not None:
        for pair in backdrill.layer_pairs:
            layer(pair.start)
            layer(pair.to)
            if pair.must_not_cut:
                layer(pair.must_not_cut)
        for override in backdrill.overrides:
            if override.pin:
                pin(override.pin)
            elif override.via is not None:
                via(override.via)
    for waiver in board.manufacturing.waivers:
        for participant in waiver.participants:
            target(participant)
    for assignment in board.properties.assignments:
        target(assignment.target)
    _validate_groups_properties_and_nested(board, target, via)


def pin_selector_map(board: m.Board) -> dict[str, tuple[str, str]]:
    """Map every `refdes.pin` selector on `board` to its unambiguous `(refdes, pin_number)`."""
    definitions = {definition.id.value: definition.footprint for definition in board.footprints}
    mapping: dict[str, tuple[str, str]] = {}
    for component, _footprint, pin in _placed_numbered_pins(board, definitions):
        selector = f"{component.refdes}.{pin.number}"
        pair = (component.refdes, pin.number)
        if selector in mapping and mapping[selector] != pair:
            raise PlainEDAError(
                "BOARD_AMBIGUOUS_PIN_SELECTOR",
                "Multiple component/pin pairs share the same selector.",
                selector,
            )
        mapping[selector] = pair
    return mapping
