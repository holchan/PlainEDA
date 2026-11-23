"""Explicit component terminal membership, acquired independently of geometry."""

from dataclasses import replace
from decimal import Decimal
from typing import cast

from plaineda.board import constraints as board_constraints
from plaineda.board import model as m
from plaineda.board.validation import net_class_cset_family, pin_selector_map
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Circle, Path
from plaineda.core.values import Units, decimal_text
from plaineda.native.allegro.artwork_plan import path_program
from plaineda.native.allegro.board import property_dictionary
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.electrical import inventory
from plaineda.native.allegro.geometry_reader import read as read_geometry
from plaineda.native.allegro.observation import Foreign, NativeObject, NativeValue, Observation
from plaineda.native.allegro.property_values import decode as decode_property
from plaineda.native.allegro.skill import literal, string
from plaineda.native.allegro.source_reader import read_units
from plaineda.native.allegro.voids import circle_path

FUNCTIONS = ("axlDBAssignNet",)
CONSTRAINT_ASSIGNMENT_PROPERTIES = frozenset(
    {
        "PHYSICAL_CONSTRAINT_SET",
        "SPACING_CONSTRAINT_SET",
        "SAME_NET_SPACING_CONSTRAINT_SET",
        "ELECTRICAL_CONSTRAINT_SET",
        "MIN_LINE_WIDTH",
        "MAX_LINE_WIDTH",
    }
)
_NET_CSET_PROPERTIES = {
    "PHYSICAL_CONSTRAINT_SET": "physical",
    "SPACING_CONSTRAINT_SET": "spacing",
    "SAME_NET_SPACING_CONSTRAINT_SET": "same_net",
    "ELECTRICAL_CONSTRAINT_SET": "electrical",
}

LOOKUP = """
(defun pedaBoardPin (refdes number)
 (let ((found nil))
  (foreach component (axlDBGetDesign)->components
   (when (equal component->name refdes)
    (foreach pin component->pins
     (when (equal pin->number number)
      (when found (error "BOARD_PIN_AMBIGUOUS"))
      (setq found pin)))))
  (unless found (error "BOARD_PIN_MISSING"))
  found))
"""

NET_LOOKUP = (
    "(defun pedaBoardNet (name)",
    " (let ((found nil))",
    "  (foreach net (axlDBGetDesign)->nets",
    "   (when (equal net->name name)",
    '    (when found (error "BOARD_NET_AMBIGUOUS"))',
    "    (setq found net)))",
    '  (unless found (error "BOARD_NET_MISSING"))',
    "  found))",
)


def plan(board: m.Board) -> tuple[str, ...]:
    pin_overrides = any(
        override.properties or override.no_connect is not None
        for component in board.placement.components
        for override in component.pin_overrides
    )
    if not any(net.pins for net in board.logical.nets) and not pin_overrides:
        return ()
    lines: list[str] = [LOOKUP]
    pin_map = pin_selector_map(board)
    for net in sorted(board.logical.nets, key=lambda item: item.name):
        for selector in sorted(net.pins):
            refdes, number = pin_map.get(selector) or selector.rsplit(".", 1)
            lines.append(
                f"(unless (axlDBAssignNet (pedaBoardPin {string(refdes)} {string(number)}) "
                f'{string(net.name)}) (error "BOARD_PIN_NET_FAILED"))'
            )
    return tuple(lines)


def net_properties_plan(board: m.Board) -> tuple[str, ...]:
    """Assign declared properties to exact, uniquely named Board net owners."""
    selected = tuple(net for net in board.logical.nets if net.properties)
    if not selected:
        return ()
    lines: list[str] = list(NET_LOOKUP)
    for net in sorted(selected, key=lambda item: item.name.casefold()):
        assignments = " ".join(
            f"(list {string(prop.name)} {literal(prop.value)})" for prop in net.properties
        )
        lines.append(
            f"(unless (axlDBAddProp (list (pedaBoardNet {string(net.name)})) "
            f'(list {assignments})) (error "BOARD_NET_PROPERTIES_FAILED"))'
        )
    return tuple(lines)


def net_csets_plan(board: m.Board) -> tuple[str, ...]:
    """Write each generic CSet association on its owning named Net."""
    selected = tuple(
        net
        for net in board.logical.nets
        if any(
            getattr(net.csets, family)
            for family in ("physical", "spacing", "same_net", "electrical")
        )
    )
    if not selected:
        return ()
    lines: list[str] = list(NET_LOOKUP)
    for net in sorted(selected, key=lambda item: item.name.casefold()):
        properties = tuple(
            f"(list {string(native_name)} {string(cset_name)})"
            for native_name, family in _NET_CSET_PROPERTIES.items()
            if (cset_name := getattr(net.csets, family))
        )
        lines.append(
            f"(unless (axlDBAddProp (list (pedaBoardNet {string(net.name)})) "
            f'(list {" ".join(properties)})) (error "BOARD_NET_CSET_ASSIGNMENT_FAILED"))'
        )
    return tuple(lines)


def net_overrides_plan(board: m.Board) -> tuple[str, ...]:
    """Write local Physical width owners on distinct named Nets."""
    if any(not override.target.net for override in board.constraints.overrides):
        raise PlainEDAError(
            "BOARD_CONSTRAINT_OVERRIDE_UNSUPPORTED",
            "The native Net override writer cannot accept a different owner type.",
            "constraints.overrides",
        )
    selected = tuple(override for override in board.constraints.overrides)
    if not selected:
        return ()
    if len(selected) > 1 and any(
        override.values.maximum_width is not None for override in selected
    ):
        raise PlainEDAError(
            "BOARD_CONSTRAINT_OVERRIDE_UNSUPPORTED",
            "Multiple local Net overrides are characterized only for minimum_width on each Net.",
            "constraints.overrides",
        )
    named_nets = [net.name for net in board.logical.nets]
    folded_names = [name.casefold() for name in named_nets]
    if len(folded_names) != len(set(folded_names)):
        raise PlainEDAError(
            "BOARD_CONSTRAINT_OVERRIDE_UNSUPPORTED",
            "Local override owners have ambiguous native Net names.",
            "constraints.overrides",
        )
    declared_names = set(named_nets)
    owner_keys = [override.target.net.casefold() for override in selected]
    if len(owner_keys) != len(set(owner_keys)):
        raise PlainEDAError(
            "BOARD_CONSTRAINT_OVERRIDE_UNSUPPORTED",
            "A Net can have only one characterized local override.",
            "constraints.overrides",
        )
    for override in selected:
        if override.target.net not in declared_names:
            raise PlainEDAError(
                "BOARD_CONSTRAINT_OVERRIDE_UNSUPPORTED",
                "The local override target is not a declared named Net.",
                f"constraints.overrides[{override.target.net}]",
            )
    lines: list[str] = list(NET_LOOKUP)
    for override in sorted(selected, key=lambda item: item.target.net.casefold()):
        minimum = override.values.minimum_width
        maximum = override.values.maximum_width
        if (
            override.family is not m.ConstraintFamily.PHYSICAL
            or (minimum is None and maximum is None)
            or any(value is not None and value <= 0 for value in (minimum, maximum))
        ):
            raise PlainEDAError(
                "BOARD_CONSTRAINT_OVERRIDE_UNSUPPORTED",
                "A local Physical override requires one or both positive width values on a "
                "named Net.",
                f"constraints.overrides[{override.target.net}]",
            )
        properties: list[str] = []
        if minimum is not None:
            properties.append(f'(list "MIN_LINE_WIDTH" {decimal_text(minimum)})')
        if maximum is not None:
            properties.append(f'(list "MAX_LINE_WIDTH" {decimal_text(maximum)})')
        lines.append(
            f"(unless (axlDBAddProp (list (pedaBoardNet {string(override.target.net)})) "
            f"(list {' '.join(properties)})) "
            '(error "BOARD_NET_OVERRIDE_FAILED"))'
        )
    return tuple(lines)


def read_net_overrides(observed: Observation, units: Units) -> tuple[m.ConstraintOverride, ...]:
    """Read local min/max width owners without collapsing equal inherited values."""
    result: list[m.ConstraintOverride] = []
    owners: set[str] = set()
    for net in observed.objects:
        if net.attributes.get("objType") != "net":
            continue
        raw = net.properties
        if raw is None:
            continue
        if not isinstance(raw, tuple):
            raise PlainEDAError(
                "BOARD_NATIVE_CONSTRAINT_OVERRIDE_UNCLASSIFIED",
                "A Net's native property collection is malformed.",
            )
        matches = tuple(
            row
            for row in raw
            if isinstance(row, tuple)
            and len(row) == 2
            and isinstance(row[0], str)
            and row[0].casefold() in {"min_line_width", "max_line_width"}
        )
        if not matches:
            continue
        minimum_width: Decimal | None = None
        maximum_width: Decimal | None = None
        name = net.attributes.get("name")
        if not isinstance(name, str) or not name:
            raise PlainEDAError(
                "BOARD_NATIVE_CONSTRAINT_OVERRIDE_UNCLASSIFIED",
                "A local MIN_LINE_WIDTH owner must be a named Net.",
            )
        key = name.casefold()
        if key in owners:
            raise PlainEDAError(
                "BOARD_NATIVE_CONSTRAINT_OVERRIDE_UNCLASSIFIED",
                "Native local width override ownership is ambiguous.",
                name,
            )
        owners.add(key)
        for property_name in ("min_line_width", "max_line_width"):
            property_rows = tuple(
                row
                for row in matches
                if isinstance(row[0], str) and row[0].casefold() == property_name
            )
            if len(property_rows) > 1:
                raise PlainEDAError(
                    "BOARD_NATIVE_CONSTRAINT_OVERRIDE_UNCLASSIFIED",
                    f"A native Net has duplicate {property_name.upper()} properties.",
                    name,
                )
            if not property_rows:
                continue
            decoded = decode_property(property_rows[0][1], "DESIGN_UNITS", units)
            if not isinstance(decoded, Decimal) or decoded <= 0:
                raise PlainEDAError(
                    "BOARD_NATIVE_CONSTRAINT_OVERRIDE_UNCLASSIFIED",
                    f"A native Net {property_name.upper()} must be a positive design-unit value.",
                    name,
                )
            if property_name == "min_line_width":
                minimum_width = decoded
            else:
                maximum_width = decoded
        result.append(
            m.ConstraintOverride(
                m.Target(net=name),
                m.ConstraintValues(
                    minimum_width=minimum_width,
                    maximum_width=maximum_width,
                ),
                m.ConstraintFamily.PHYSICAL,
            )
        )
    return tuple(sorted(result, key=lambda item: item.target.net.casefold()))


def net_classes_plan(board: m.Board) -> tuple[str, ...]:
    """Construct single-domain NetClasses with direct Net membership and optional CSet."""
    if not board.constraints.net_classes:
        return ()
    memberships: dict[str, list[str]] = {value.name: [] for value in board.constraints.net_classes}
    for net in board.logical.nets:
        for domain in ("physical", "spacing", "electrical"):
            name = getattr(net.classes, domain)
            if name in memberships:
                memberships[name].append(net.name)
    lines: list[str] = list(NET_LOOKUP)
    native_properties = {family: prop for prop, family in _NET_CSET_PROPERTIES.items()}
    for index, net_class in enumerate(
        sorted(board.constraints.net_classes, key=lambda item: (item.name.casefold(), item.name))
    ):
        members = sorted(memberships[net_class.name], key=lambda item: (item.casefold(), item))
        if not members:
            raise PlainEDAError(
                "BOARD_NET_CLASS_EMPTY_UNSUPPORTED",
                "Allegro may delete empty NetClasses on save; native construction requires "
                "a direct Net member.",
                f"constraints.net_classes[{net_class.name}]",
            )
        domain = net_class.domain.value
        lines.append(
            f"(setq pedaNetClass{index} (axlNetClassCreate {string(net_class.name)} '{domain}))"
        )
        lines.append(f'(unless pedaNetClass{index} (error "BOARD_NET_CLASS_CREATE_FAILED"))')
        for name in members:
            lines.append(
                f"(unless (axlNetClassAdd pedaNetClass{index} (pedaBoardNet {string(name)})) "
                '(error "BOARD_NET_CLASS_ADD_NET_FAILED"))'
            )
        family = net_class_cset_family(board, net_class)
        if family is not None:
            native_name = native_properties.get(family)
            if native_name is None:
                raise PlainEDAError(
                    "BOARD_NET_CLASS_CSET_UNSUPPORTED",
                    "NetClass CSet family has no characterized native property.",
                    f"constraints.net_classes[{net_class.name}].cset",
                )
            lines.append(
                f"(unless (axlDBAddProp (list pedaNetClass{index}) "
                f"(list (list {string(native_name)} {string(net_class.cset)}))) "
                '(error "BOARD_NET_CLASS_CSET_FAILED"))'
            )
    return tuple(lines)


def class_pairs_plan(board: m.Board) -> tuple[str, ...]:
    """Create characterized global or Region-scoped Spacing/SameNet Class-Class owners."""
    if not board.constraints.class_pairs:
        return ()
    csets_by_name = {
        cset.name: cset.family
        for cset in board.constraints.csets
        if cset.family in {"spacing", "same_net"}
    }
    lines: list[str] = []
    for pair in board.constraints.class_pairs:
        first, second = pair.classes
        region = "nil" if pair.region is None else string(pair.region)
        family = csets_by_name.get(pair.cset, "spacing")
        native_family = "samenet" if family == "same_net" else "spacing"
        lines.extend(
            (
                f"(when (axlCnsClassTableSeek {string(first)} {string(second)} {region}) "
                '(error "BOARD_CLASS_PAIR_PREEXISTS"))',
                f"(unless (axlCnsClassTableCreate {string(first)} {string(second)} {region} "
                f"'{native_family} {string(pair.cset)}) "
                '(error "BOARD_CLASS_PAIR_CREATE_FAILED"))',
            )
        )
    return tuple(lines)


def read_class_pairs(observed: Observation, board: m.Board) -> tuple[m.ClassPair, ...]:
    """Decode characterized global and Region-scoped Spacing pairs by natural names."""
    inventories = dict(observed.inventory)
    for name in (
        "board_class_pairs",
        "board_class_class_region_pairs",
        "board_other_class_table_scopes",
        "board_regions",
    ):
        if name not in inventories:
            raise PlainEDAError(
                "BOARD_NATIVE_CLASS_PAIR_UNCLASSIFIED",
                "Native Class-Class scope inventory is missing.",
                name,
            )
    rows = inventories["board_class_pairs"]
    regional_rows = inventories["board_class_class_region_pairs"]
    scopes = inventories["board_other_class_table_scopes"]
    regions = inventories["board_regions"]
    if rows is None:
        rows = ()
    if regional_rows is None:
        regional_rows = ()
    if regions is None:
        regions = ()
    if (
        not isinstance(rows, tuple)
        or not isinstance(regional_rows, tuple)
        or not isinstance(scopes, tuple)
        or len(scopes) != 2
        or not isinstance(regions, tuple)
        or any(not isinstance(name, str) or not name for name in regions)
    ):
        raise PlainEDAError(
            "BOARD_NATIVE_CLASS_PAIR_UNCLASSIFIED", "Native Class-Class inventory is invalid."
        )
    region_rows = inventories.get("board_region_class_rules")
    if region_rows is None:
        region_count = 0
    elif isinstance(region_rows, tuple):
        region_count = len(region_rows)
    else:
        raise PlainEDAError(
            "BOARD_NATIVE_CLASS_PAIR_UNCLASSIFIED",
            "Native Region-Class inventory is invalid.",
        )
    if scopes[0] not in (region_count, None) or scopes[1] != len(regional_rows):
        raise PlainEDAError(
            "BOARD_NATIVE_CLASS_PAIR_SCOPE_UNSUPPORTED",
            "Native Region-Class or Class-Class-Region inventory is inconsistent.",
        )

    net_classes = {value.name: value for value in board.constraints.net_classes}
    spacing_csets = {value.name for value in board.constraints.csets if value.family == "spacing"}
    same_net_csets = {value.name for value in board.constraints.csets if value.family == "same_net"}
    result: list[m.ClassPair] = []
    seen: set[tuple[str | None, str, str]] = set()
    for selected_rows, is_regional in ((rows, False), (regional_rows, True)):
        for row in selected_rows:
            if not isinstance(row, tuple) or len(row) != 6:
                raise PlainEDAError(
                    "BOARD_NATIVE_CLASS_PAIR_UNCLASSIFIED", "Invalid native Class-Class row."
                )
            first, second, region, physical, spacing, same_net = row
            if is_regional:
                if not isinstance(region, str) or region not in regions:
                    raise PlainEDAError(
                        "BOARD_NATIVE_CLASS_PAIR_UNCLASSIFIED",
                        "A regional Class-Class row must resolve to a declared Region owner.",
                        f"{region!r}",
                    )
                scope: str | None = region
            else:
                if region is not None:
                    raise PlainEDAError(
                        "BOARD_NATIVE_CLASS_PAIR_UNCLASSIFIED",
                        "A global Class-Class row cannot carry a Region owner.",
                        f"{region!r}",
                    )
                scope = None
            has_spacing = isinstance(spacing, str) and bool(spacing)
            has_same_net = isinstance(same_net, str) and bool(same_net)
            if (
                not isinstance(first, str)
                or not first
                or not isinstance(second, str)
                or not second
                or physical is not None
                or (has_spacing == has_same_net)
                or (spacing is not None and not has_spacing)
                or (same_net is not None and not has_same_net)
            ):
                raise PlainEDAError(
                    "BOARD_NATIVE_CLASS_PAIR_UNCLASSIFIED",
                    "Only global or named Region-scoped Class-Class Spacing/SameNet rows are "
                    "supported.",
                    f"{first!r}/{second!r}",
                )
            classes = (first, second)
            sorted_first, sorted_second = sorted(classes)
            key = (scope, sorted_first, sorted_second)
            if key in seen:
                raise PlainEDAError(
                    "BOARD_NATIVE_CLASS_PAIR_UNCLASSIFIED",
                    "Native Class-Class inventory contains a duplicate unordered pair.",
                    f"{key[0]}/{key[1]}",
                )
            seen.add(key)
            if any(
                name not in net_classes or net_classes[name].domain != m.NetClassDomain.SPACING
                for name in classes
            ):
                raise PlainEDAError(
                    "BOARD_NATIVE_CLASS_PAIR_UNCLASSIFIED",
                    "Native Class-Class endpoints do not resolve to declared Spacing NetClasses.",
                    f"{key[0]}/{key[1]}",
                )
            if has_spacing:
                assert isinstance(spacing, str)
                if spacing not in spacing_csets:
                    raise PlainEDAError(
                        "BOARD_NATIVE_CLASS_PAIR_UNCLASSIFIED",
                        "Native Class-Class Spacing CSet does not resolve to one declared "
                        "source CSet.",
                        f"{key[0]}/{key[1]} -> {spacing}",
                    )
                cset_name = spacing
            else:
                assert isinstance(same_net, str)
                if same_net not in same_net_csets:
                    raise PlainEDAError(
                        "BOARD_NATIVE_CLASS_PAIR_UNCLASSIFIED",
                        "Native Class-Class SameNet CSet does not resolve to one declared "
                        "source CSet.",
                        f"{key[0]}/{key[1]} -> {same_net}",
                    )
                cset_name = same_net
            result.append(m.ClassPair(classes, cset_name, scope))
    return tuple(sorted(result, key=lambda item: (item.region or "", item.classes, item.cset)))


def _net_csets(properties: NativeValue, name: str) -> m.NetCSetAssignments:
    if properties is None:
        return m.NetCSetAssignments()
    if not isinstance(properties, tuple):
        raise PlainEDAError(
            "BOARD_NATIVE_CONSTRAINT_ASSIGNMENT_UNCLASSIFIED",
            "Native net constraint associations are not a readable property list.",
            f"logical.nets[{name}].csets",
        )
    values: dict[str, str] = {}
    for row in properties:
        if not isinstance(row, tuple) or len(row) != 2 or not isinstance(row[0], str):
            continue
        family = _NET_CSET_PROPERTIES.get(row[0].upper())
        if family is None:
            continue
        if family in values:
            raise PlainEDAError(
                "BOARD_NATIVE_CONSTRAINT_ASSIGNMENT_UNCLASSIFIED",
                "A Net has duplicate native CSet properties in one family.",
                f"logical.nets[{name}].csets.{family}",
            )
        if not isinstance(row[1], str) or not row[1]:
            raise PlainEDAError(
                "BOARD_NATIVE_CONSTRAINT_ASSIGNMENT_UNCLASSIFIED",
                "A native Net CSet association must name a CSet.",
                f"logical.nets[{name}].csets.{family}",
            )
        # The native DEFAULT association has no independent authored intent;
        # absence is its canonical source spelling.
        if row[1] != "DEFAULT":
            values[family] = row[1]
    return m.NetCSetAssignments(**values)


def _region_general_shape_program(boundary: object, units: Units, location: str) -> list[str]:
    if isinstance(boundary, Circle):
        return circle_path(boundary, Decimal(0), units)
    if isinstance(boundary, Path):
        return path_program(boundary, Decimal(0), units)
    raise PlainEDAError(
        "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED",
        "Region construction requires a supported circle or closed path.",
        location,
    )


def regions_plan(board: m.Board) -> tuple[str, ...]:
    """Create Region members and their owned class rule for characterized geometries."""
    if not board.constraints.regions:
        return ()
    board_constraints.require_supported_relations(board)
    lines: list[str] = []
    for index, region in enumerate(board.constraints.regions):
        region_var = f"pedaRegion{index}"
        lines.extend(
            (
                f"(setq {region_var} (axlRegionCreate {string(region.name)}))",
                f'(unless {region_var} (error "BOARD_REGION_CREATE_FAILED"))',
            )
        )
        for shape_index, shape in enumerate(region.shapes):
            boundary = shape.geometry
            shape_var = f"pedaRegionShape{index}_{shape_index}"
            if isinstance(boundary, Path) and board_constraints.characterized_region_rectangle(
                boundary
            ):
                xs = tuple(segment.start.x for segment in boundary.segments)
                ys = tuple(segment.start.y for segment in boundary.segments)
                minimum_x, maximum_x = min(xs), max(xs)
                minimum_y, maximum_y = min(ys), max(ys)
                for value in (minimum_x, minimum_y, maximum_x, maximum_y):
                    if value != value.quantize(board.units.quantum):
                        raise PlainEDAError(
                            "OFF_NATIVE_GRID",
                            "A Region coordinate is outside the selected Board grid.",
                            decimal_text(value),
                        )
                rectangle_var = f"pedaRegionRectangle{index}_{shape_index}"
                coordinate = (
                    f"(list {decimal_text(minimum_x)}:{decimal_text(minimum_y)} "
                    f"{decimal_text(maximum_x)}:{decimal_text(maximum_y)})"
                )
                lines.extend(
                    (
                        f"(setq {rectangle_var} (axlDBCreateRectangle {coordinate} nil "
                        f"{string(shape.layer)}))",
                        f"(unless (and {rectangle_var} (car {rectangle_var})) "
                        '(error "BOARD_REGION_SHAPE_CREATE_FAILED"))',
                        f"(setq {shape_var} (car {rectangle_var}))",
                    )
                )
            elif board_constraints.characterized_region_general_geometry(boundary):
                lines.extend(
                    _region_general_shape_program(
                        boundary,
                        board.units,
                        f"constraints.regions[{region.name}].shapes[{shape_index}].geometry",
                    )
                )
                open_var = f"pedaRegionOpen{index}_{shape_index}"
                close_var = f"pedaRegionClosed{index}_{shape_index}"
                lines.extend(
                    (
                        f"(setq {open_var} (axlDBCreateOpenShape pedaPath nil "
                        f"{string(shape.layer)} nil))",
                        f'(unless {open_var} (error "BOARD_REGION_SHAPE_OPEN_FAILED"))',
                        f"(setq {close_var} (axlDBCreateCloseShape {open_var} t))",
                        f"(unless (and {close_var} (car {close_var})) "
                        '(error "BOARD_REGION_SHAPE_CLOSE_FAILED"))',
                        f"(setq {shape_var} (car {close_var}))",
                    )
                )
            else:
                raise PlainEDAError(
                    "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED",
                    "Region construction requires a supported closed boundary.",
                    f"constraints.regions[{region.name}].shapes[{shape_index}].geometry",
                )
            lines.extend(
                (
                    f"(unless (axlRegionAdd {region_var} {shape_var}) "
                    '(error "BOARD_REGION_MEMBER_ADD_FAILED"))',
                )
            )
        for rule in region.class_rules:
            family = board_constraints.region_class_native_family(board, rule)
            native_family = {
                "physical": "physical",
                "spacing": "spacing",
                "same_net": "sameNet",
            }[family]
            lines.append(
                f"(unless (axlCnsClassTableCreate {string(rule.class_name)} nil "
                f"{region_var} '{native_family} {string(rule.cset)}) "
                '(error "BOARD_REGION_CLASS_CREATE_FAILED"))'
            )
    return tuple(lines)


def region_class_rule_fields(
    physical: NativeValue, spacing: NativeValue, same_net: NativeValue
) -> tuple[m.NetClassDomain, str]:
    """Decode exactly one observed CSet field on a native Region-Class owner."""
    raw = (
        ("physical", physical),
        ("spacing", spacing),
        ("same_net", same_net),
    )
    if any(value is not None and (not isinstance(value, str) or not value) for _, value in raw):
        raise PlainEDAError(
            "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED",
            "A Region-Class CSet field is not an observed nonempty name.",
        )
    populated = tuple((family, value) for family, value in raw if value is not None)
    if len(populated) != 1:
        raise PlainEDAError(
            "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED",
            "A Region-Class row must expose exactly one supported CSet field.",
        )
    family, value = populated[0]
    if not isinstance(value, str) or not value:
        raise PlainEDAError(
            "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED",
            "A Region-Class CSet must be an observed nonempty name.",
        )
    domain = m.NetClassDomain.PHYSICAL if family == "physical" else m.NetClassDomain.SPACING
    return domain, value


def read_regions(observed: Observation, units: Units, board: m.Board) -> tuple[m.Region, ...]:
    """Read Region owners and classRegion facts by natural name and explicit ownership."""
    inventories = dict(observed.inventory)
    if "board_regions" not in inventories or "board_region_class_rules" not in inventories:
        raise PlainEDAError(
            "BOARD_NATIVE_REGION_UNCLASSIFIED",
            "Native Region and Region-Class inventories are missing.",
        )
    region_names = inventories["board_regions"]
    relation_rows = inventories["board_region_class_rules"]
    region_names = () if region_names is None else region_names
    relation_rows = () if relation_rows is None else relation_rows
    if not isinstance(region_names, tuple) or not isinstance(relation_rows, tuple):
        raise PlainEDAError(
            "BOARD_NATIVE_REGION_UNCLASSIFIED",
            "Native Region and Region-Class inventories are invalid.",
        )
    names: list[str] = []
    for raw_name in region_names:
        if not isinstance(raw_name, str) or not raw_name:
            raise PlainEDAError(
                "BOARD_NATIVE_REGION_UNCLASSIFIED", "Native Region names are invalid."
            )
        if raw_name != raw_name.upper() or raw_name.casefold() in {
            name.casefold() for name in names
        }:
            raise PlainEDAError(
                "BOARD_NATIVE_REGION_UNCLASSIFIED",
                "Native Region names are not unique canonical names.",
                raw_name,
            )
        names.append(raw_name)
    object_groups: dict[str, NativeObject] = {}
    for item in (
        item
        for item in observed.objects
        if dict(item.attributes.entries).get("objType") == "group"
        and dict(item.attributes.entries).get("type") == "REGION"
        and isinstance(dict(item.attributes.entries).get("name"), str)
    ):
        name = item.attributes.get("name")
        if not isinstance(name, str) or name in object_groups:
            raise PlainEDAError(
                "BOARD_NATIVE_REGION_UNCLASSIFIED",
                "Observed Region groups contain an ambiguous natural name.",
                str(name),
            )
        object_groups[name] = item
    if set(object_groups) != set(names):
        raise PlainEDAError(
            "BOARD_NATIVE_REGION_UNCLASSIFIED",
            "Observed Region groups and the design Region inventory do not agree.",
        )
    regions: list[m.Region] = []
    child_owners: set[str] = set()
    for name in names:
        group = object_groups.get(name)
        if group is None:
            raise PlainEDAError(
                "BOARD_NATIVE_REGION_UNCLASSIFIED",
                "A Region listed by the native design was not independently observed.",
                name,
            )
        children = related(group.attributes.get("groupMembers"), observed)
        if not children:
            raise PlainEDAError(
                "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED",
                "Each characterized Region must have at least one geometric member.",
                name,
            )
        shapes: list[m.RegionShape] = []
        for child_index, child in enumerate(children):
            if child.locator in child_owners:
                raise PlainEDAError(
                    "BOARD_NATIVE_REGION_OWNERSHIP_UNCLASSIFIED",
                    "One geometric member is shared by multiple Region owners.",
                    name,
                )
            child_owners.add(child.locator)
            fields = dict(child.attributes.entries)
            layer = fields.get("layer")
            if fields.get("objType") != "polygon" or not isinstance(layer, str):
                raise PlainEDAError(
                    "BOARD_NATIVE_REGION_UNCLASSIFIED",
                    "The Region member is not an observed polygon with a named layer.",
                    f"{name}.shapes[{child_index}]",
                )
            parent_names = tuple(
                parent.attributes.get("name")
                for parent in related(fields.get("parentGroups"), observed)
            )
            if parent_names.count(name) != 1:
                raise PlainEDAError(
                    "BOARD_NATIVE_REGION_OWNERSHIP_UNCLASSIFIED",
                    "The geometric child does not report the Region in parentGroups.",
                    f"{name}.shapes[{child_index}]",
                )
            observed_region_parents = {
                parent_name for parent_name in parent_names if parent_name in names
            }
            if observed_region_parents != {name}:
                raise PlainEDAError(
                    "BOARD_NATIVE_REGION_OWNERSHIP_UNCLASSIFIED",
                    "The geometric child is linked to a different or multiple Region owners.",
                    f"{name}.shapes[{child_index}]",
                )
            boundary = read_geometry(child, observed, units)
            is_rectangle = board_constraints.characterized_region_rectangle(boundary)
            is_general = (
                not is_rectangle
                and board_constraints.characterized_region_general_geometry(boundary)
            )
            if not (is_rectangle or is_general):
                raise PlainEDAError(
                    "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED",
                    "The reopened Region member is not a supported closed boundary.",
                    f"{name}.shapes[{child_index}]",
                )
            if is_general and (len(names) != 1 or len(children) != 1):
                raise PlainEDAError(
                    "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED",
                    "Unqualified nonrectangular geometry is only accepted in one Region with "
                    "one geometric member.",
                    f"{name}.shapes[{child_index}]",
                )
            shapes.append(m.RegionShape(layer, boundary))
        if len({shape.layer for shape in shapes}) != 1:
            raise PlainEDAError(
                "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED",
                "All characterized members of a Region use the same layer.",
                name,
            )
        regions.append(m.Region(name, shapes=tuple(shapes)))

    region_index = {region.name: index for index, region in enumerate(regions)}
    relation_owners: set[str] = set()
    for row in relation_rows:
        if not isinstance(row, tuple) or len(row) != 6:
            raise PlainEDAError(
                "BOARD_NATIVE_REGION_CLASS_UNCLASSIFIED",
                "Invalid native Region-Class inventory row.",
            )
        net_class, other_class, region_name, physical, spacing, same_net = row
        if not isinstance(net_class, str) or not net_class:
            raise PlainEDAError(
                "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED",
                "The Region-Class row has no observed named NetClass.",
            )
        if other_class is not None:
            raise PlainEDAError(
                "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED",
                "The characterized Region-Class row has one NetClass endpoint.",
            )
        if not isinstance(region_name, str) or not region_name:
            raise PlainEDAError(
                "BOARD_REGION_NATIVE_SLICE_UNSUPPORTED",
                "The Region-Class row has no observed named Region.",
            )
        domain, cset = region_class_rule_fields(physical, spacing, same_net)
        if region_name not in region_index or region_name in relation_owners:
            raise PlainEDAError(
                "BOARD_NATIVE_REGION_CLASS_UNCLASSIFIED",
                "The Region-Class row has a dangling or duplicate Region owner.",
                region_name,
            )
        relation_owners.add(region_name)
        index = region_index[region_name]
        regions[index] = replace(
            regions[index],
            class_rules=(m.RegionClassRule(domain, net_class, cset),),
        )

    result = tuple(regions)
    board_constraints.require_supported_relations(
        replace(board, constraints=replace(board.constraints, regions=result))
    )
    return result


def read_net_classes(
    observed: Observation,
) -> tuple[tuple[m.NetClass, ...], dict[str, m.NetClassMemberships]]:
    """Read direct NetClass membership, rejecting hierarchy and non-Net members."""
    inventories = dict(observed.inventory)
    rows = inventories.get("board_net_classes")
    if "board_net_classes" not in inventories or rows is None:
        has_inventory = "board_net_classes" in inventories
        net_names: set[str] = set()
        for item in observed.objects:
            attrs = dict(item.attributes.entries)
            name = attrs.get("name")
            if attrs.get("objType") == "net" and isinstance(name, str):
                net_names.add(name)
        root = observed.object(observed.root)
        if dict(root.attributes.entries).get("netclass") not in {None, ()} or any(
            dict(item.attributes.entries).get("type") == "NETCLASS" for item in observed.objects
        ):
            raise PlainEDAError(
                "BOARD_NATIVE_NET_CLASS_UNCLASSIFIED",
                (
                    "Native NetClass inventory is empty while class definitions are present."
                    if has_inventory
                    else "Native direct NetClass membership inventory is missing."
                ),
            )
        return (), {name: m.NetClassMemberships() for name in net_names}
    if not isinstance(rows, tuple):
        raise PlainEDAError(
            "BOARD_NATIVE_NET_CLASS_UNCLASSIFIED", "Native NetClass inventory is invalid."
        )
    net_objects: dict[str, NativeObject] = {}
    for item in observed.objects:
        attrs = dict(item.attributes.entries)
        name = attrs.get("name")
        if attrs.get("objType") == "net" and isinstance(name, str):
            net_objects[name] = item
    objects_by_name: dict[str, list[NativeObject]] = {}
    for item in observed.objects:
        attrs = dict(item.attributes.entries)
        name = attrs.get("name")
        if isinstance(name, str) and name:
            objects_by_name.setdefault(name, []).append(item)
    classes: list[m.NetClass] = []
    memberships: dict[str, dict[str, str]] = {name: {} for name in net_objects}
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, tuple) or len(row) != 2:
            raise PlainEDAError(
                "BOARD_NATIVE_NET_CLASS_UNCLASSIFIED", "Invalid native NetClass row."
            )
        name, direct_by_domain = row
        if (
            not isinstance(name, str)
            or not name
            or name in seen
            or not isinstance(direct_by_domain, tuple)
        ):
            raise PlainEDAError(
                "BOARD_NATIVE_NET_CLASS_UNCLASSIFIED", "Invalid or duplicate NetClass name."
            )
        seen.add(name)
        domains: dict[str, tuple[str, ...]] = {}
        for domain_row in direct_by_domain:
            if not isinstance(domain_row, tuple) or len(domain_row) != 2:
                raise PlainEDAError(
                    "BOARD_NATIVE_NET_CLASS_UNCLASSIFIED", "Invalid NetClass domain inventory."
                )
            domain, names = domain_row
            if (
                not isinstance(domain, str)
                or domain not in {"physical", "spacing", "electrical"}
                or domain in domains
            ):
                raise PlainEDAError(
                    "BOARD_NATIVE_NET_CLASS_UNCLASSIFIED", "Unknown or duplicate NetClass domain."
                )
            if names is None:
                names = ()
            if not isinstance(names, tuple):
                raise PlainEDAError(
                    "BOARD_NATIVE_NET_CLASS_UNCLASSIFIED", "Invalid direct NetClass members."
                )
            queried_net_names = tuple(
                member for member in names if isinstance(member, str) and member
            )
            if len(queried_net_names) != len(names):
                raise PlainEDAError(
                    "BOARD_NATIVE_NET_CLASS_UNCLASSIFIED", "Invalid direct NetClass members."
                )
            if len(queried_net_names) != len(set(queried_net_names)):
                raise PlainEDAError(
                    "BOARD_NATIVE_NET_CLASS_UNCLASSIFIED", "Duplicate direct NetClass member."
                )
            if queried_net_names:
                domains[domain] = queried_net_names
        if len(domains) != 1:
            raise PlainEDAError(
                "BOARD_NATIVE_NET_CLASS_UNCLASSIFIED",
                "Only a single-domain NetClass with direct Net members is classified.",
                f"constraints.net_classes[{name}]",
            )
        domain, names = next(iter(domains.items()))
        class_objects = [
            item
            for item in objects_by_name.get(name, [])
            if dict(item.attributes.entries).get("objType") in {"group", "netclass"}
            and "groupMembers" in dict(item.attributes.entries)
        ]
        if len(class_objects) != 1:
            raise PlainEDAError(
                "BOARD_NATIVE_NET_CLASS_UNCLASSIFIED",
                "NetClass properties and direct members do not resolve to one observed owner.",
                f"constraints.net_classes[{name}]",
            )
        native_class = class_objects[0]
        try:
            group_members = related(native_class.attributes.get("groupMembers"), observed)
        except PlainEDAError as exc:
            raise PlainEDAError(
                "BOARD_NATIVE_NET_CLASS_UNCLASSIFIED",
                "The native NetClass direct member inventory is unavailable.",
                f"constraints.net_classes[{name}]",
            ) from exc
        member_names: list[str] = []
        for member in group_members:
            member_attrs = dict(member.attributes.entries)
            member_name = member_attrs.get("name")
            if (
                member_attrs.get("objType") != "net"
                or not isinstance(member_name, str)
                or not member_name
            ):
                raise PlainEDAError(
                    "BOARD_NATIVE_NET_CLASS_MEMBER_UNSUPPORTED",
                    "Only direct Net members are represented by Net.classes.",
                    f"constraints.net_classes[{name}]",
                )
            member_names.append(member_name)
        if set(member_names) != set(names):
            raise PlainEDAError(
                "BOARD_NATIVE_NET_CLASS_UNCLASSIFIED",
                "Direct group members disagree with the NetClass API query.",
                f"constraints.net_classes[{name}]",
            )
        csets = _net_csets(native_class.properties, name)
        family_values = {
            "physical": csets.physical,
            "spacing": csets.spacing,
            "same_net": csets.same_net,
            "electrical": csets.electrical,
        }
        selected_csets = tuple(value for value in family_values.values() if value)
        allowed_families = {
            "physical": {"physical"},
            "spacing": {"spacing", "same_net"},
            "electrical": {"electrical"},
        }[domain]
        if len(selected_csets) > 1 or any(
            value and family not in allowed_families for family, value in family_values.items()
        ):
            raise PlainEDAError(
                "BOARD_NATIVE_NET_CLASS_UNCLASSIFIED",
                "NetClass CSet properties are ambiguous or outside its native domain.",
                f"constraints.net_classes[{name}].cset",
            )
        cset = selected_csets[0] if selected_csets else ""
        classes.append(m.NetClass(name, m.NetClassDomain(domain), cset))
        for member_name in names:
            if member_name not in net_objects:
                raise PlainEDAError(
                    "BOARD_NATIVE_NET_CLASS_UNCLASSIFIED",
                    "NetClass references a Net absent from the native Net inventory.",
                    f"constraints.net_classes[{name}]",
                )
            if domain in memberships[member_name]:
                raise PlainEDAError(
                    "BOARD_NATIVE_NET_CLASS_UNCLASSIFIED",
                    "A Net belongs directly to more than one class in one domain.",
                    f"logical.nets[{member_name}].classes.{domain}",
                )
            memberships[member_name][domain] = name
    return (
        tuple(sorted(classes, key=lambda item: (item.name.casefold(), item.name))),
        {name: m.NetClassMemberships(**values) for name, values in memberships.items()},
    )


def diff_pairs_plan(board: m.Board) -> tuple[str, ...]:
    """Construct directed user-defined pairs only when their gap is inherited."""
    require_unique_native_group_names(board)
    lines: list[str] = []
    native_group_names = {
        *(group.name.casefold() for group in board.logical.net_groups),
        *(bus.name.casefold() for bus in board.logical.buses),
        *(group.name.casefold() for group in board.logical.match_groups),
    }
    for pair in board.logical.diff_pairs:
        if pair.name.casefold() in native_group_names:
            raise PlainEDAError(
                "BOARD_NATIVE_GROUP_NAME_CONFLICT",
                "Cross-family native group-name collisions remain outside this gate.",
                f"logical.diff_pairs[{pair.name}].name",
            )
        if pair.gap is not None:
            raise PlainEDAError(
                "BOARD_DIFF_PAIR_GAP_UNSUPPORTED",
                "An authored DiffPair gap has no characterized independent native owner; omit it "
                "to inherit the native constraint.",
                f"logical.diff_pairs[{pair.name}].gap",
            )
        lines.append(
            f"(unless (axlDiffPair {string(pair.name)} {string(pair.positive)} "
            f'{string(pair.negative)}) (error "BOARD_DIFF_PAIR_CREATE_FAILED"))'
        )
    return tuple(lines)


def net_groups_plan(board: m.Board) -> tuple[str, ...]:
    """Construct named, non-overlapping groups of directly named nets."""
    require_unique_native_group_names(board)
    if not board.logical.net_groups:
        return ()
    native_group_names = {
        *(pair.name.casefold() for pair in board.logical.diff_pairs),
        *(bus.name.casefold() for bus in board.logical.buses),
        *(group.name.casefold() for group in board.logical.match_groups),
    }
    owners: dict[str, str] = {}
    for group in board.logical.net_groups:
        if group.name.casefold() in native_group_names:
            raise PlainEDAError(
                "BOARD_NATIVE_GROUP_NAME_CONFLICT",
                "PlainEDA refuses cross-family group-name collisions until their native behavior "
                "is characterized.",
                f"logical.net_groups[{group.name}].name",
            )
        if not group.nets:
            raise PlainEDAError(
                "BOARD_NET_GROUP_EMPTY_UNSUPPORTED",
                "The native API cannot materialize an empty NetGroup.",
                f"logical.net_groups[{group.name}].nets",
            )
        for name in group.nets:
            if name in owners:
                raise PlainEDAError(
                    "BOARD_NET_GROUP_OVERLAP_UNSUPPORTED",
                    "Allegro permits a net in only one user-defined NetGroup.",
                    f"logical.net_groups[{group.name}].nets[{name}]",
                )
            owners[name] = group.name
    lines: list[str] = list(NET_LOOKUP)
    for group in sorted(board.logical.net_groups, key=lambda item: item.name.casefold()):
        members = " ".join(
            f"(pedaBoardNet {string(name)})" for name in sorted(group.nets, key=str.casefold)
        )
        lines.append(
            f'(unless (axlDBCreateGroup {string(group.name)} "net_group" (list {members})) '
            '(error "BOARD_NET_GROUP_CREATE_FAILED"))'
        )
    return tuple(lines)


def buses_plan(board: m.Board) -> tuple[str, ...]:
    """Construct ordered Bus groups over directly named nets."""
    require_unique_native_group_names(board)
    if not board.logical.buses:
        return ()
    native_group_names = {
        *(pair.name.casefold() for pair in board.logical.diff_pairs),
        *(group.name.casefold() for group in board.logical.net_groups),
        *(group.name.casefold() for group in board.logical.match_groups),
    }
    owners: dict[str, str] = {}
    for bus in board.logical.buses:
        if bus.name.casefold() in native_group_names:
            raise PlainEDAError(
                "BOARD_NATIVE_GROUP_NAME_CONFLICT",
                "PlainEDA refuses cross-family group-name collisions until their native behavior "
                "is characterized.",
                f"logical.buses[{bus.name}].name",
            )
        if not bus.nets:
            raise PlainEDAError(
                "BOARD_BUS_EMPTY_UNSUPPORTED",
                "The native API cannot materialize an empty Bus.",
                f"logical.buses[{bus.name}].nets",
            )
        for name in bus.nets:
            if name.casefold() in owners:
                raise PlainEDAError(
                    "BOARD_BUS_OVERLAP_UNSUPPORTED",
                    "Membership in more than one native Bus has not been characterized.",
                    f"logical.buses[{bus.name}].nets[{name}]",
                )
            owners[name.casefold()] = bus.name
    lines: list[str] = list(NET_LOOKUP)
    for bus in sorted(board.logical.buses, key=lambda item: item.name.casefold()):
        members = " ".join(f"(pedaBoardNet {string(name)})" for name in bus.nets)
        lines.append(
            f'(unless (axlDBCreateGroup {string(bus.name)} "bus" (list {members})) '
            '(error "BOARD_BUS_CREATE_FAILED"))'
        )
    return tuple(lines)


def require_unique_native_group_names(board: m.Board) -> None:
    """Refuse case-insensitive collisions among native DiffPair, NetGroup and Bus names."""
    declarations = (
        ("diff_pairs", board.logical.diff_pairs),
        ("net_groups", board.logical.net_groups),
        ("buses", board.logical.buses),
    )
    seen: dict[str, str] = {}
    for collection, groups in declarations:
        for group in groups:
            folded = group.name.casefold()
            previous = seen.get(folded)
            if previous is not None:
                raise PlainEDAError(
                    "BOARD_NATIVE_GROUP_NAME_CONFLICT",
                    "PlainEDA refuses case-insensitive name collisions among NetGroup, Bus and "
                    "DiffPair declarations before native work.",
                    f"logical.{collection}[{group.name}].name",
                )
            seen[folded] = f"logical.{collection}[{group.name}].name"


def pin_pairs_plan(board: m.Board) -> tuple[str, ...]:
    """Create unordered direct-net PinPairs that a MatchGroup will preserve."""
    if not board.logical.pin_pairs:
        return ()
    pair_keys = {pair.name for pair in board.logical.pin_pairs}
    retained = {name for group in board.logical.match_groups for name in group.pin_pairs}
    if pair_keys - retained:
        raise PlainEDAError(
            "BOARD_UNOWNED_PIN_PAIR_UNSUPPORTED",
            "A native PinPair must belong to a MatchGroup or carry a separately modeled legal "
            "electrical constraint.",
            ", ".join(sorted(pair_keys - retained)),
        )
    net_owners = {selector: net.name for net in board.logical.nets for selector in net.pins}
    lines: list[str] = []
    for index, pair in enumerate(sorted(board.logical.pin_pairs, key=lambda item: item.name)):
        if len(pair.pins) != 2 or pair.pins[0] == pair.pins[1]:
            raise PlainEDAError(
                "BOARD_INVALID_PIN_PAIR",
                "PinPair requires two distinct physical terminals.",
                pair.name,
            )
        if (
            any(selector not in net_owners for selector in pair.pins)
            or len({net_owners.get(selector) for selector in pair.pins}) != 1
        ):
            raise PlainEDAError(
                "BOARD_PIN_PAIR_OWNER_UNSUPPORTED",
                "The native PinPair route supports two directly assigned pins on the same named "
                "net; XNet ownership remains gated.",
                pair.name,
            )
        first, second = pair.pins
        pin_map = pin_selector_map(board)
        first_refdes, first_number = pin_map.get(first) or first.rsplit(".", 1)
        second_refdes, second_number = pin_map.get(second) or second.rsplit(".", 1)
        lines.append(
            f"(setq pedaPinPair{index} (axlPinPair "
            f"{string(first_refdes + '.' + first_number)} "
            f"{string(second_refdes + '.' + second_number)}))"
        )
        lines.append(f'(unless pedaPinPair{index} (error "BOARD_PIN_PAIR_CREATE_FAILED"))')
    return tuple(lines)


def match_groups_plan(board: m.Board) -> tuple[str, ...]:
    """Create named unordered MatchGroups with direct net/PinPair members only."""
    if not board.logical.match_groups:
        return ()
    native_group_names = {
        *(pair.name.casefold() for pair in board.logical.diff_pairs),
        *(group.name.casefold() for group in board.logical.net_groups),
        *(bus.name.casefold() for bus in board.logical.buses),
    }
    match_names: set[str] = set()
    for group in board.logical.match_groups:
        folded = group.name.casefold()
        if folded in match_names:
            raise PlainEDAError(
                "BOARD_DUPLICATE_KEY",
                "MatchGroup names must be unique under native case normalization.",
                group.name,
            )
        match_names.add(folded)
    pair_indexes = {
        pair.name: index
        for index, pair in enumerate(sorted(board.logical.pin_pairs, key=lambda item: item.name))
    }
    lines = [*NET_LOOKUP]
    for index, group in enumerate(
        sorted(board.logical.match_groups, key=lambda item: item.name.casefold())
    ):
        location = f"logical.match_groups[{group.name}]"
        if group.name != group.name.upper():
            raise PlainEDAError(
                "BOARD_MATCH_GROUP_NAME_UNSUPPORTED",
                "Allegro canonicalizes MatchGroup names to uppercase; author the native spelling "
                "to keep extraction stable.",
                location + ".name",
            )
        if group.name.casefold() in native_group_names:
            raise PlainEDAError(
                "BOARD_NATIVE_GROUP_NAME_CONFLICT",
                "Cross-family native group-name collisions remain outside this gate.",
                location + ".name",
            )
        if not group.pin_pairs and not group.nets:
            raise PlainEDAError(
                "BOARD_EMPTY_MATCH_GROUP", "Native MatchGroups must have members.", location
            )
        if group.tolerance is not None or group.target_delay is not None:
            raise PlainEDAError(
                "BOARD_MATCH_GROUP_RPD_UNSUPPORTED",
                "Relative propagation delay and tolerance have no exact authored-owner route in "
                "this profile.",
                location,
            )
        if any(name not in pair_indexes for name in group.pin_pairs):
            raise PlainEDAError(
                "BOARD_DANGLING_PINPAIR_REFERENCE",
                "MatchGroup references an undeclared PinPair.",
                location + ".pin_pairs",
            )
        lines.append(f"(setq pedaMatchGroup{index} (axlMatchGroupCreate {string(group.name)}))")
        lines.append(f'(unless pedaMatchGroup{index} (error "BOARD_MATCH_GROUP_CREATE_FAILED"))')
        for name in sorted(group.nets, key=lambda item: (item.casefold(), item)):
            lines.append(
                f"(unless (axlMatchGroupAdd pedaMatchGroup{index} "
                f"(pedaBoardNet {string(name)})) "
                '(error "BOARD_MATCH_GROUP_ADD_NET_FAILED"))'
            )
        for name in sorted(group.pin_pairs, key=lambda item: (item.casefold(), item)):
            pair_index = pair_indexes[name]
            lines.append(
                f"(unless (axlMatchGroupAdd pedaMatchGroup{index} pedaPinPair{pair_index}) "
                '(error "BOARD_MATCH_GROUP_ADD_PIN_PAIR_FAILED"))'
            )
    return tuple(lines)


def schedules_plan(board: m.Board) -> tuple[str, ...]:
    """Write only complete ordered pin schedules on directly named physical nets."""
    if not board.logical.schedules:
        return ()
    nets = {net.name: net for net in board.logical.nets}
    lines: list[str] = list(NET_LOOKUP)
    for schedule in sorted(board.logical.schedules, key=lambda item: item.net.casefold()):
        net = nets[schedule.net]
        if (
            len(schedule.pins) < 2
            or len(schedule.pins) != len(net.pins)
            or set(schedule.pins) != set(net.pins)
        ):
            raise PlainEDAError(
                "BOARD_SCHEDULE_PARTIAL_UNSUPPORTED",
                "Only a complete schedule of the net's directly assigned physical pins is "
                "characterized.",
                f"logical.schedules[{schedule.net}].pins",
            )
        native_order = " ".join(reversed(schedule.pins))
        lines.append(
            f"(unless (axlScheduleNet (pedaBoardNet {string(schedule.net)}) "
            f'{string(native_order)}) (error "BOARD_SCHEDULE_FAILED"))'
        )
    return tuple(lines)


def pins(observed: Observation) -> dict[str, NativeObject]:
    """Only actual occurrence pins own Board terminal selectors."""
    result: dict[str, NativeObject] = {}
    components = related(observed.object(observed.root).attributes.get("components"), observed)
    names: set[str] = set()
    for component in components:
        name, symbol = component.attributes.get("name"), component.attributes.get("symbol")
        if (
            component.attributes.get("objType") != "component"
            or not isinstance(name, str)
            or not name
            or name in names
            or not isinstance(symbol, Foreign)
        ):
            raise PlainEDAError("BOARD_NATIVE_PIN_UNCLASSIFIED", "Invalid component pin owner.")
        names.add(name)
        placed = observed.object(symbol.representation)
        if (
            placed.attributes.get("objType") != "symbol"
            or placed.attributes.get("component") != Foreign(component.locator)
            or placed.attributes.get("refdes") != name
        ):
            raise PlainEDAError("BOARD_NATIVE_PIN_UNCLASSIFIED", "Invalid placed component owner.")
        occurrences = related(component.attributes.get("pins"), observed)
        symbolic = related(placed.attributes.get("pins"), observed)
        if sorted(pin.locator for pin in occurrences) != sorted(pin.locator for pin in symbolic):
            raise PlainEDAError(
                "BOARD_NATIVE_PIN_UNCLASSIFIED", "Occurrence pin inventories differ."
            )
        for pin in occurrences:
            number = pin.attributes.get("number")
            if (
                pin.attributes.get("objType") != "pin"
                or pin.attributes.get("parent") != symbol
                or not isinstance(number, str)
                or not number
                or name + "." + number in result
            ):
                raise PlainEDAError("BOARD_NATIVE_PIN_UNCLASSIFIED", "Invalid physical terminal.")
            result[name + "." + number] = pin
    return result


def read(
    observed: Observation,
    property_definitions: tuple[m.PropertyDefinition, ...] = (),
    class_memberships: dict[str, m.NetClassMemberships] | None = None,
) -> tuple[m.Net, ...]:
    nets = inventory(observed)
    if class_memberships is None:
        _, class_memberships = read_net_classes(observed)
    names: dict[str, str] = {}
    for net in nets:
        name = net.attributes.get("name")
        if not isinstance(name, str):
            raise PlainEDAError("BOARD_NATIVE_PIN_UNCLASSIFIED", "Invalid native net name.")
        if name:
            names[net.locator] = name
    nets = tuple(net for net in nets if net.locator in names)
    members: dict[str, list[str]] = {net.locator: [] for net in nets}
    for selector, pin in pins(observed).items():
        relation = pin.attributes.get("net")
        if relation is None:
            continue
        if not isinstance(relation, Foreign):
            raise PlainEDAError(
                "BOARD_NATIVE_PIN_UNCLASSIFIED", "Invalid pin net relation.", selector
            )
        net = observed.object(relation.representation)
        if net.attributes.get("objType") != "net":
            raise PlainEDAError(
                "BOARD_NATIVE_PIN_UNCLASSIFIED", "Pin relation is not a net.", selector
            )
        if net.attributes.get("name") == "":
            continue
        if net.locator not in members:
            raise PlainEDAError(
                "BOARD_NATIVE_PIN_UNCLASSIFIED", "Pin net is absent from the index.", selector
            )
        members[net.locator].append(selector)
    units = read_units(observed)

    def authored_properties(net: NativeObject) -> NativeValue:
        raw = net.properties
        if not isinstance(raw, tuple):
            return raw
        return tuple(
            row
            for row in raw
            if not (
                isinstance(row, tuple)
                and len(row) == 2
                and isinstance(row[0], str)
                and row[0].upper() in CONSTRAINT_ASSIGNMENT_PROPERTIES
            )
        )

    return tuple(
        m.Net(
            names[net.locator],
            tuple(sorted(members[net.locator])),
            property_dictionary.read_assignments(
                authored_properties(net),
                property_definitions,
                units,
                "nets",
                f"logical.nets[{names[net.locator]}]",
            ),
            _net_csets(net.properties, names[net.locator]),
            class_memberships.get(names[net.locator], m.NetClassMemberships()),
        )
        for net in sorted(nets, key=lambda item: names[item.locator])
    )


def read_schedules(observed: Observation, nets: tuple[m.Net, ...]) -> tuple[m.Schedule, ...]:
    """Read only complete, directly named physical-pin schedules with exact token order."""
    inventory_values = dict(observed.inventory)
    if "board_schedules" not in inventory_values:
        raise PlainEDAError("BOARD_SCHEDULE_UNCLASSIFIED", "Native Schedule inventory is missing.")
    rows = inventory_values["board_schedules"]
    if rows is None:
        return ()
    if not isinstance(rows, tuple):
        raise PlainEDAError("BOARD_SCHEDULE_UNCLASSIFIED", "Native Schedule inventory is invalid.")
    logical_nets = {net.name: net for net in nets}
    native_nets = {
        item.attributes.get("name"): item
        for item in inventory(observed)
        if isinstance(item.attributes.get("name"), str)
    }
    result: list[m.Schedule] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, tuple) or len(row) != 2:
            raise PlainEDAError("BOARD_SCHEDULE_UNCLASSIFIED", "Invalid native Schedule row.")
        name, value = row
        if not isinstance(name, str) or not name or not isinstance(value, str) or not value:
            raise PlainEDAError("BOARD_SCHEDULE_UNCLASSIFIED", "Invalid native Schedule value.")
        if name in seen or name not in logical_nets or name not in native_nets:
            raise PlainEDAError(
                "BOARD_SCHEDULE_UNCLASSIFIED",
                "A native Schedule must belong to one exact named Board net.",
                f"logical.schedules[{name}]",
            )
        seen.add(name)
        native = native_nets[name]
        xnet = native.attributes.get("xnet")
        if not isinstance(xnet, Foreign) or xnet.representation != native.locator:
            raise PlainEDAError(
                "BOARD_SCHEDULE_UNCLASSIFIED",
                "Schedules owned by XNets require a separate logical relationship gate.",
                f"logical.schedules[{name}]",
            )
        tokens = value.split()
        members = logical_nets[name].pins
        # Allegro reports the sole member of a one-pin net as a schedule even
        # when no ordered schedule was authored. A single token carries no
        # ordering information, so do not publish it as canonical Schedule.
        if len(tokens) == 1 and len(members) == 1 and tokens[0] == members[0]:
            continue
        if (
            len(tokens) < 2
            or len(tokens) != len(set(tokens))
            or len(tokens) != len(members)
            or set(tokens) != set(members)
        ):
            raise PlainEDAError(
                "BOARD_SCHEDULE_UNCLASSIFIED",
                "Only a complete ordered list of direct physical-pin selectors is classified.",
                f"logical.schedules[{name}].pins",
            )
        # axlSchedule returns the source-facing pin order even though
        # axlScheduleNet accepts the inverse order. Only the write boundary is
        # reversed; readback preserves the returned sequence verbatim.
        result.append(m.Schedule(name, tuple(tokens)))
    return tuple(sorted(result, key=lambda item: item.net.casefold()))


def read_diff_pairs(observed: Observation) -> tuple[m.DiffPair, ...]:
    """Read polarity from the ordered native membership of a user-defined pair."""
    root = observed.object(observed.root)
    if "groups" not in dict(root.attributes.entries):
        raise PlainEDAError(
            "BOARD_DIFF_PAIR_UNCLASSIFIED", "Native differential-pair inventory is missing."
        )
    result: list[m.DiffPair] = []
    groups = related(dict(root.attributes.entries).get("groups"), observed)
    for pair in (
        item for item in groups if dict(item.attributes.entries).get("type") == "DIFF_PAIR"
    ):
        name = pair.attributes.get("name")
        members = related(pair.attributes.get("groupMembers"), observed)
        if (
            not isinstance(name, str)
            or pair.attributes.get("objType") != "group"
            or pair.attributes.get("type") != "DIFF_PAIR"
            or pair.attributes.get("userDefined") is not True
            or len(members) != 2
            or any(member.attributes.get("objType") != "net" for member in members)
            or any(not isinstance(member.attributes.get("name"), str) for member in members)
        ):
            raise PlainEDAError(
                "BOARD_DIFF_PAIR_UNCLASSIFIED",
                "Only user-defined pairs with two directly named net members are classified.",
                str(name) if name is not None else "logical.diff_pairs",
            )
        if pair.properties:
            raise PlainEDAError(
                "BOARD_DIFF_PAIR_UNCLASSIFIED",
                "DiffPair-owned native properties have no source representation.",
                f"logical.diff_pairs[{name}].properties",
            )
        result.append(
            m.DiffPair(
                name,
                str(members[0].attributes.get("name")),
                str(members[1].attributes.get("name")),
            )
        )
    return tuple(sorted(result, key=lambda item: item.name.casefold()))


def read_net_groups(observed: Observation) -> tuple[m.NetGroup, ...]:
    """Read top-level named NetGroups whose native members are exact nets."""
    root = observed.object(observed.root)
    if "groups" not in dict(root.attributes.entries):
        raise PlainEDAError("BOARD_NET_GROUP_UNCLASSIFIED", "Native group inventory is missing.")
    result: list[m.NetGroup] = []
    for group in (
        item
        for item in related(root.attributes.get("groups"), observed)
        if dict(item.attributes.entries).get("type") == "NET_GROUP"
    ):
        name = group.attributes.get("name")
        parents = group.attributes.get("parentGroups")
        members = related(group.attributes.get("groupMembers"), observed)
        if (
            not isinstance(name, str)
            or group.attributes.get("objType") != "group"
            or group.attributes.get("readOnly") is not True
            or group.attributes.get("isInterfaceTop") is not None
            or parents is not None
            and parents != ()
            or not members
        ):
            raise PlainEDAError(
                "BOARD_NET_GROUP_UNCLASSIFIED",
                "Only a named top-level NetGroup of directly named nets is classified.",
                str(name) if name is not None else "logical.net_groups",
            )
        if group.properties:
            raise PlainEDAError(
                "BOARD_NET_GROUP_UNCLASSIFIED",
                "NetGroup-owned properties have no source representation.",
                f"logical.net_groups[{name}].properties",
            )
        member_names: list[str] = []
        for member in members:
            member_name = dict(member.attributes.entries).get("name")
            if (
                member.attributes.get("objType") != "net"
                or not isinstance(member_name, str)
                or not member_name
            ):
                raise PlainEDAError(
                    "BOARD_NET_GROUP_UNCLASSIFIED",
                    "NetGroup members must be directly named native nets.",
                    f"logical.net_groups[{name}].nets",
                )
            member_names.append(member_name)
        if len(member_names) != len(set(member_names)):
            raise PlainEDAError(
                "BOARD_NET_GROUP_UNCLASSIFIED",
                "Native NetGroup contains duplicate net membership.",
                f"logical.net_groups[{name}].nets",
            )
        result.append(m.NetGroup(name, tuple(sorted(member_names, key=str.casefold))))
    return tuple(sorted(result, key=lambda item: item.name.casefold()))


def read_pin_pairs(observed: Observation) -> tuple[m.PinPair, ...]:
    """Read only directly net-owned, unordered physical PinPairs retained by MatchGroups."""

    def has_authored_rpd(value: object) -> bool:
        if value is None or value == ():
            return False
        if not isinstance(value, tuple):
            return True
        rows = cast(tuple[NativeValue, ...], value)
        return any(
            not isinstance(row, tuple) or len(row) != 2 or row[1] is not None for row in rows
        )

    selectors = pins(observed)
    pairs: list[m.PinPair] = []
    for pair in (
        item
        for item in observed.objects
        if item.attributes.get("objType") == "group" and item.attributes.get("type") == "PIN_PAIR"
    ):
        name = pair.attributes.get("name")
        members = related(pair.attributes.get("groupMembers"), observed)
        parent_value = pair.attributes.get("parent")
        parent_groups_value = pair.attributes.get("parentGroups")
        rpd = dict(pair.attributes.entries).get("rpd")
        if (
            not isinstance(name, str)
            or pair.attributes.get("readOnly") is not True
            or pair.attributes.get("ecsetDerived") is True
            or not isinstance(parent_value, Foreign)
            or not isinstance(parent_groups_value, tuple)
            or not parent_groups_value
            or has_authored_rpd(rpd)
            or pair.properties not in {None, ()}
            or len(members) != 2
        ):
            raise PlainEDAError(
                "BOARD_PIN_PAIR_UNCLASSIFIED",
                "Only unoverridden two-pin PinPairs retained by MatchGroups are classified.",
                str(name) if name is not None else "logical.pin_pairs",
            )
        parent = observed.object(parent_value.representation)
        if (
            parent.attributes.get("objType") != "net"
            or not isinstance(parent.attributes.get("name"), str)
            or not parent.attributes.get("name")
            or parent.attributes.get("xnet") != Foreign(parent.locator)
        ):
            raise PlainEDAError(
                "BOARD_PIN_PAIR_UNCLASSIFIED",
                "XNet-owned PinPairs remain outside the direct-net gate.",
                name,
            )
        if any(member.attributes.get("objType") != "pin" for member in members):
            raise PlainEDAError(
                "BOARD_PIN_PAIR_UNCLASSIFIED",
                "Rat-T members and nonphysical terminals remain outside the PinPair gate.",
                name,
            )
        try:
            selectors_for_pair = tuple(
                selector
                for selector, pin in selectors.items()
                if any(pin.locator == member.locator for member in members)
            )
        except PlainEDAError as exc:
            raise PlainEDAError(
                "BOARD_PIN_PAIR_UNCLASSIFIED", exc.diagnostic.message, name
            ) from exc
        if len(selectors_for_pair) != 2:
            raise PlainEDAError(
                "BOARD_PIN_PAIR_UNCLASSIFIED",
                "PinPair members must map to two exact placed physical-pin selectors.",
                name,
            )
        selected = m.PinPair(selectors_for_pair)
        if selected.name != name:
            raise PlainEDAError(
                "BOARD_PIN_PAIR_UNCLASSIFIED",
                "The native PinPair natural key does not match its unordered physical selectors.",
                name,
            )
        owner_groups = related(parent_groups_value, observed)
        if not owner_groups or any(
            group.attributes.get("objType") != "group"
            or group.attributes.get("type") != "MATCH_GROUP"
            for group in owner_groups
        ):
            raise PlainEDAError(
                "BOARD_PIN_PAIR_UNCLASSIFIED",
                "Only PinPairs persisted by directly observed MatchGroups are classified.",
                name,
            )
        pairs.append(selected)
    return tuple(sorted(pairs, key=lambda item: item.name.casefold()))


def read_match_groups(
    observed: Observation, pin_pairs: tuple[m.PinPair, ...]
) -> tuple[m.MatchGroup, ...]:
    """Read top-level MatchGroups containing direct named nets and classified PinPairs."""
    root = observed.object(observed.root)
    if "groups" not in dict(root.attributes.entries):
        raise PlainEDAError("BOARD_MATCH_GROUP_UNCLASSIFIED", "Native group inventory is missing.")
    pairs_by_name = {pair.name: pair for pair in pin_pairs}
    result: list[m.MatchGroup] = []
    for group in (
        item
        for item in related(root.attributes.get("groups"), observed)
        if item.attributes.get("type") == "MATCH_GROUP"
    ):
        name = group.attributes.get("name")
        parents = group.attributes.get("parentGroups")
        members = related(group.attributes.get("groupMembers"), observed)
        fields = dict(group.attributes.entries)
        if (
            not isinstance(name, str)
            or group.attributes.get("objType") != "group"
            or group.attributes.get("readOnly") is not True
            or name != name.upper()
            or parents not in {None, ()}
            or not members
            or fields.get("rpd") not in {None, ()}
            or group.properties not in {None, ()}
        ):
            raise PlainEDAError(
                "BOARD_MATCH_GROUP_UNCLASSIFIED",
                "Only top-level MatchGroups without relative-delay overrides are classified.",
                str(name) if name is not None else "logical.match_groups",
            )
        net_names: list[str] = []
        pair_names: list[str] = []
        for member in members:
            kind = member.attributes.get("objType")
            if kind == "net":
                member_name = member.attributes.get("name")
                if (
                    not isinstance(member_name, str)
                    or not member_name
                    or member.attributes.get("xnet") != Foreign(member.locator)
                ):
                    raise PlainEDAError(
                        "BOARD_MATCH_GROUP_UNCLASSIFIED",
                        "Only directly named net members are supported; XNet membership is gated.",
                        f"logical.match_groups[{name}].nets",
                    )
                net_names.append(member_name)
            elif kind == "group" and member.attributes.get("type") == "PIN_PAIR":
                member_name = member.attributes.get("name")
                if not isinstance(member_name, str) or member_name not in pairs_by_name:
                    raise PlainEDAError(
                        "BOARD_MATCH_GROUP_UNCLASSIFIED",
                        "A MatchGroup references an unclassified PinPair.",
                        f"logical.match_groups[{name}].pin_pairs",
                    )
                pair_names.append(member_name)
            else:
                raise PlainEDAError(
                    "BOARD_MATCH_GROUP_UNCLASSIFIED",
                    "Only directly named nets and physical PinPairs are supported members.",
                    f"logical.match_groups[{name}].members",
                )
        if len(net_names) != len(set(net_names)) or len(pair_names) != len(set(pair_names)):
            raise PlainEDAError(
                "BOARD_MATCH_GROUP_UNCLASSIFIED",
                "Native MatchGroup has duplicate member relations.",
                f"logical.match_groups[{name}]",
            )
        result.append(
            m.MatchGroup(
                name,
                tuple(sorted(pair_names, key=lambda item: (item.casefold(), item))),
                tuple(sorted(net_names, key=lambda item: (item.casefold(), item))),
            )
        )
    return tuple(sorted(result, key=lambda item: item.name.casefold()))


def read_buses(observed: Observation) -> tuple[m.Bus, ...]:
    """Read top-level named BUS groups and retain their observed member order."""
    root = observed.object(observed.root)
    fields = dict(root.attributes.entries)
    if "groups" not in fields or "bus" not in fields:
        raise PlainEDAError("BOARD_BUS_UNCLASSIFIED", "Native Bus inventories are missing.")
    groups = related(dict(root.attributes.entries).get("groups"), observed)
    bus_groups = tuple(
        item for item in groups if dict(item.attributes.entries).get("type") == "BUS"
    )
    design_buses = related(root.attributes.get("bus"), observed)
    if sorted(item.locator for item in design_buses) != sorted(item.locator for item in bus_groups):
        raise PlainEDAError(
            "BOARD_BUS_UNCLASSIFIED",
            "The design Bus index and group inventory do not identify the same objects.",
        )
    result: list[m.Bus] = []
    owners: dict[str, str] = {}
    for bus in bus_groups:
        name = bus.attributes.get("name")
        parents = bus.attributes.get("parentGroups")
        members = related(bus.attributes.get("groupMembers"), observed)
        if (
            not isinstance(name, str)
            or bus.attributes.get("objType") != "group"
            or bus.attributes.get("readOnly") is not True
            or bus.attributes.get("locked") is not None
            or parents is not None
            and parents != ()
            or not members
        ):
            raise PlainEDAError(
                "BOARD_BUS_UNCLASSIFIED",
                "Only a named top-level native Bus with direct members is classified.",
                str(name) if name is not None else "logical.buses",
            )
        if bus.properties:
            raise PlainEDAError(
                "BOARD_BUS_UNCLASSIFIED",
                "Bus-owned properties have no source representation.",
                f"logical.buses[{name}].properties",
            )
        member_names: list[str] = []
        for member in members:
            member_name = dict(member.attributes.entries).get("name")
            if (
                member.attributes.get("objType") != "net"
                or not isinstance(member_name, str)
                or not member_name
            ):
                raise PlainEDAError(
                    "BOARD_BUS_UNCLASSIFIED",
                    "Bus members must be directly named native nets.",
                    f"logical.buses[{name}].nets",
                )
            member_names.append(member_name)
        if len(member_names) != len(set(member_names)):
            raise PlainEDAError(
                "BOARD_BUS_UNCLASSIFIED",
                "Native Bus contains duplicate member names.",
                f"logical.buses[{name}].nets",
            )
        for member in members:
            if member.locator in owners:
                raise PlainEDAError(
                    "BOARD_BUS_UNCLASSIFIED",
                    "Membership of one net in multiple native Buses is outside this gate.",
                    f"logical.buses[{name}].nets",
                )
            owners[member.locator] = str(name)
        result.append(m.Bus(name, tuple(member_names)))
    return tuple(sorted(result, key=lambda item: item.name.casefold()))


def xnets_plan(board: m.Board) -> tuple[str, ...]:
    """Construct named XNets over directly named nets and optional discrete bridge pins."""
    if not board.logical.xnets:
        return ()
    native_group_names = {
        *(pair.name.casefold() for pair in board.logical.diff_pairs),
        *(group.name.casefold() for group in board.logical.net_groups),
        *(bus.name.casefold() for bus in board.logical.buses),
        *(group.name.casefold() for group in board.logical.match_groups),
    }
    owners: dict[str, str] = {}
    has_bridges = False
    for xnet in board.logical.xnets:
        if xnet.name.casefold() in native_group_names:
            raise PlainEDAError(
                "BOARD_NATIVE_GROUP_NAME_CONFLICT",
                "XNet name collides with another native logical group.",
                f"logical.xnets[{xnet.name}].name",
            )
        if not xnet.nets:
            raise PlainEDAError(
                "BOARD_XNET_EMPTY_UNSUPPORTED",
                "An XNet must reference at least one net.",
                f"logical.xnets[{xnet.name}].nets",
            )
        for name in xnet.nets:
            if name.casefold() in owners:
                raise PlainEDAError(
                    "BOARD_XNET_OVERLAP_UNSUPPORTED",
                    "A net may belong to at most one XNet.",
                    f"logical.xnets[{xnet.name}].nets[{name}]",
                )
            owners[name.casefold()] = xnet.name
        if xnet.bridge_pins:
            has_bridges = True
    lines: list[str] = list(NET_LOOKUP)
    if has_bridges:
        lines.append(LOOKUP)
    for xnet in sorted(board.logical.xnets, key=lambda item: item.name.casefold()):
        members = " ".join(
            f"(pedaBoardNet {string(name)})" for name in sorted(xnet.nets, key=str.casefold)
        )
        lines.append(
            f'(unless (axlDBCreateGroup {string(xnet.name)} "xnet" (list {members})) '
            '(error "BOARD_XNET_CREATE_FAILED"))'
        )
        pin_map = pin_selector_map(board)
        for selector in sorted(xnet.bridge_pins):
            refdes, number = pin_map.get(selector) or selector.rsplit(".", 1)
            lines.append(
                f"(unless (axlDBAddProp (list (pedaBoardPin {string(refdes)} {string(number)})) "
                f'(list (list "SIGNAL_MODEL" {string(xnet.name)}))) '
                '(error "BOARD_XNET_BRIDGE_FAILED"))'
            )
    return tuple(lines)


def read_xnets(observed: Observation) -> tuple[m.XNet, ...]:
    """Read XNets from native xnet objects or xnet-typed groups."""
    root = observed.object(observed.root)
    groups = related(dict(root.attributes.entries).get("groups"), observed)
    result_by_name: dict[str, m.XNet] = {}
    for group in groups:
        fields = dict(group.attributes.entries)
        if str(fields.get("type", "")).upper() != "XNET":
            continue
        name = fields.get("name")
        if not isinstance(name, str) or not name.strip():
            raise PlainEDAError("NATIVE_INVALID_XNET", "XNet group must have a non-empty name.")
        norm_name = name.casefold()
        if norm_name in result_by_name:
            raise PlainEDAError("NATIVE_DUPLICATE_XNET", f"Duplicate XNet name '{name}'.")
        raw_members = fields.get("groupMembers")
        if not raw_members:
            raise PlainEDAError("NATIVE_EMPTY_XNET", f"XNet group '{name}' has no members.")
        members = related(raw_members, observed)
        if not members:
            raise PlainEDAError("NATIVE_EMPTY_XNET", f"XNet group '{name}' has no members.")
        member_locators = [m.locator for m in members]
        if len(member_locators) != len(set(member_locators)):
            raise PlainEDAError(
                "NATIVE_DUPLICATE_XNET_MEMBER", f"Duplicate member in XNet group '{name}'."
            )
        for member in members:
            obj_type = member.attributes.get("objType")
            if obj_type not in ("net", "pin"):
                raise PlainEDAError(
                    "NATIVE_INVALID_XNET_MEMBER",
                    f"Invalid object type '{obj_type}' in XNet member.",
                )
        net_names = tuple(
            sorted(
                str(member.attributes.get("name"))
                for member in members
                if member.attributes.get("objType") == "net" and member.attributes.get("name")
            )
        )
        bridge_pins = tuple(
            sorted(
                str(member.attributes.get("selector"))
                for member in members
                if member.attributes.get("objType") == "pin" and member.attributes.get("selector")
            )
        )
        result_by_name[norm_name] = m.XNet(name, net_names, bridge_pins)

    seen_native_objects: set[str] = set()
    for item in observed.objects:
        fields = dict(item.attributes.entries)
        if fields.get("objType") != "xnet":
            continue
        name = fields.get("name")
        if not isinstance(name, str) or not name.strip():
            raise PlainEDAError("NATIVE_INVALID_XNET", "Native XNet must have a non-empty name.")
        norm_name = name.casefold()
        if norm_name in seen_native_objects:
            raise PlainEDAError(
                "NATIVE_DUPLICATE_XNET", f"Duplicate native XNet object '{name}'."
            )
        seen_native_objects.add(norm_name)
        raw_members = fields.get("nets")
        members = related(raw_members, observed) if raw_members else ()
        net_names = tuple(
            sorted(
                str(member.attributes.get("name"))
                for member in members
                if member.attributes.get("objType") == "net" and member.attributes.get("name")
            )
        )
        raw_bridges = fields.get("bridgePins")
        bridge_pins = (
            tuple(sorted(str(p) for p in raw_bridges if isinstance(p, str)))
            if isinstance(raw_bridges, tuple)
            else ()
        )
        existing = result_by_name.get(norm_name)
        if existing is not None:
            if existing.nets != net_names or existing.bridge_pins != bridge_pins:
                raise PlainEDAError(
                    "NATIVE_CONFLICTING_XNET",
                    f"Conflicting definitions for XNet '{name}' between native views.",
                )
        else:
            result_by_name[norm_name] = m.XNet(name, net_names, bridge_pins)
    return tuple(sorted(result_by_name.values(), key=lambda item: item.name.casefold()))
