"""Bounded local package occurrences acquired from the embedded native definition."""

import re
from collections.abc import Callable
from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal, Inexact, Rounded, localcontext
from itertools import pairwise
from pathlib import Path

from plaineda.board import model as m
from plaineda.board.placement import component_pin_position
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Arc, Circle, Line, Point
from plaineda.core.geometry import Path as Contour
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Kind
from plaineda.footprint.contacts import NamedFigure, Pad
from plaineda.footprint.masters import PadMaster
from plaineda.footprint.parameters import TextBlock
from plaineda.footprint.properties import Assignment, Definition
from plaineda.footprint.sources import Sources
from plaineda.footprint.text import Text
from plaineda.footprint.unit_conversion import convert_sources_units
from plaineda.native.allegro import artwork_reader, contact_reader, master_reader, text, textblocks
from plaineda.native.allegro.assets import Resource
from plaineda.native.allegro.board import connections, flash, library, property_dictionary
from plaineda.native.allegro.build import plan as footprint_plan
from plaineda.native.allegro.contacts import native_point, related
from plaineda.native.allegro.observation import (
    Fields,
    Foreign,
    NativeObject,
    NativeValue,
    Observation,
)
from plaineda.native.allegro.observation import observe as observe_footprint
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.property_values import decode
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.skill import literal, string
from plaineda.native.allegro.source_reader import read as decode_footprint
from plaineda.native.allegro.source_reader import read_units

FUNCTIONS = (
    "axlDBCreateComponent",
    "axlDBCreateSymbol",
    "axlWritePackageFile",
    "axlDBAddProp",
    "axlReplacePadstack",
    "axlDBGetTextBlockCount",
    "axlDBTextBlockCreate",
    "axlDBTextBlockSetName",
    "axlSetParam",
)


def refuse(message: str, location: str = "placement.components") -> PlainEDAError:
    return PlainEDAError("BOARD_UNSUPPORTED_NATIVE_COMPONENT", message, location)


def validate(board: m.Board) -> None:
    if not board.footprints and board.placement == m.BoardPlacement():
        return
    if (
        not board.footprints
        or not board.placement.components
        or board.placement != m.BoardPlacement(components=board.placement.components)
    ):
        raise refuse("Declare used local package definitions and their component occurrences.")
    if {item.footprint for item in board.placement.components} != {
        item.id.value for item in board.footprints
    }:
        raise refuse(
            "Allegro removes unused package definitions on save; every embedded "
            "definition must be used by a placed component."
        )
    refdeses = tuple(item.refdes.casefold() for item in board.placement.components)
    definition_ids = tuple(item.id.value for item in board.footprints)
    if len(refdeses) != len(set(refdeses)):
        raise refuse("Placed component refdes values must be unique in the Board scope.")
    if len(definition_ids) != len(set(definition_ids)):
        raise refuse("Local package master names must be unique in the Board scope.")
    if board.logical != m.BoardLogical(
        nets=board.logical.nets,
        diff_pairs=board.logical.diff_pairs,
        net_groups=board.logical.net_groups,
        pin_pairs=board.logical.pin_pairs,
        match_groups=board.logical.match_groups,
        schedules=board.logical.schedules,
        buses=board.logical.buses,
        xnets=board.logical.xnets,
    ):
        raise refuse(
            "Combining placement with logical state outside named nets, inherited-gap DiffPairs, "
            "non-overlapping NetGroups, ordered Buses, direct-net PinPairs retained by "
            "membership-only MatchGroups, XNets and complete ordered physical-pin schedules "
            "needs a separate gate."
        )
    for definition in board.footprints:
        validate_definition(board, definition)
    _validate_package_dictionaries(board)
    library.validate(board)
    available_padstacks = {recipe.name for recipe in board.padstacks}
    available_padstacks.update(
        recipe.name
        for definition in board.footprints
        for recipe in Sources.resolved(definition.footprint).padstacks
    )
    property_definitions = {item.name.casefold(): item for item in board.properties.definitions}

    def validate_assignments(assignments: tuple[m.Property, ...], refdes: str, owner: str) -> None:
        seen: set[str] = set()
        for prop in assignments:
            location = f"placement.components[{refdes}].{owner}[{prop.name}]"
            key = prop.name.casefold()
            if key in seen:
                raise refuse("Duplicate property name on one native owner.", location)
            seen.add(key)
            definition = property_definitions.get(key)
            expected_scope = ("symbols",) if owner == "properties" else ("pins",)
            supported_types = {"STRING", "INTEGER"}
            if expected_scope == ("symbols",):
                supported_types.add("REAL")
            if definition is None or definition.data_type not in supported_types:
                raise refuse("Property owner or declaration is not characterized.", location)
            if (
                definition.objects != expected_scope
                or definition.hidden
                or definition.units
                or definition.minimum is not None
                or definition.maximum is not None
            ):
                raise refuse(
                    "Occurrence assignments require a visible Board-owned STRING/INTEGER "
                    f"dictionary declaration for {expected_scope[0]}; scalar REAL is supported "
                    "only on placed symbols.",
                    location,
                )
            if not property_dictionary.value_matches(definition.data_type, prop.value):
                raise refuse("Occurrence property value differs from its declared type.", location)

    net_pins = {selector for net in board.logical.nets for selector in net.pins}
    bridge_pins = {selector for xnet in board.logical.xnets for selector in xnet.bridge_pins}
    flash_definitions = {
        definition.id.value
        for definition in board.footprints
        if any(master.kind == "FLASH" for master in Sources.resolved(definition.footprint).masters)
    }
    shape_definitions = {
        definition.id.value
        for definition in board.footprints
        if Sources.resolved(definition.footprint).masters
        and definition.id.value not in flash_definitions
    }
    for component in board.placement.components:
        if component.footprint in flash_definitions and (
            component.side != m.Side.TOP
            or component.rotation != 0
            or component.fixed
            or component.pin_overrides
        ):
            raise refuse(
                "TOP thermal FLASH requires an unfixed, unrotated TOP occurrence without "
                "physical pin overrides.",
                component.refdes,
            )
        if component.footprint in shape_definitions and (
            component.fixed
            or component.pin_overrides
            or not (
                (
                    component.side == m.Side.TOP
                    and component.rotation in {Decimal(0), Decimal(90), Decimal(180), Decimal(270)}
                )
                or (component.side == m.Side.BOTTOM and component.rotation == Decimal(0))
            )
        ):
            raise refuse(
                "TOP REGULAR SHAPE package occurrences currently admit only unfixed "
                "TOP (0, 90, 180 or 270 degrees) or BOTTOM (0 degrees) poses without physical pin "
                "overrides.",
                component.refdes,
            )
        validate_assignments(component.properties, component.refdes, "properties")
        if len({item.pin for item in component.pin_overrides}) != len(component.pin_overrides):
            raise refuse("A physical pin cannot have multiple override records.", component.refdes)
        for override in component.pin_overrides:
            location = f"placement.components[{component.refdes}].pin_overrides[{override.pin}]"
            if override.no_connect is not None and type(override.no_connect) is not bool:
                raise refuse("Pin no-connect state must be a boolean.", location + ".no_connect")
            validate_assignments(
                override.properties,
                component.refdes,
                f"pin_overrides[{override.pin}].properties",
            )
            if override.no_connect is True:
                selector = f"{component.refdes}.{override.pin}"
                if selector in net_pins:
                    raise refuse("A no-connect pin cannot belong to an authored net.", location)
                if selector in bridge_pins:
                    raise refuse("A no-connect pin cannot be an XNet bridge pin.", location)
            if override.padstack is not None and override.padstack not in available_padstacks:
                raise refuse("Pin replacement recipe is not declared by this Board.", location)
            if (
                not override.properties
                and override.padstack is None
                and override.no_connect is None
            ):
                raise refuse(
                    "Empty pin overrides have no characterized native materialization.", location
                )
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,31}", component.refdes):
            raise refuse("Use a canonical uppercase native component refdes.", component.refdes)
        if not Decimal(0) <= component.rotation < Decimal(360):
            raise refuse(
                "Component rotation must be canonical in the range [0, 360).", component.refdes
            )
        from decimal import Inexact, Rounded, localcontext

        with localcontext(prec=100) as ctx:
            ctx.traps[Inexact] = False
            ctx.traps[Rounded] = False
            if component.rotation != component.rotation.quantize(Decimal("0.001")):
                raise refuse(
                    "Allegro 25.1 preserves component rotations in 0.001-degree increments.",
                    component.refdes,
                )
    _validate_pin_memberships(board)


def _validate_package_dictionaries(board: m.Board) -> None:
    """Reject conflicting global dictionaries across embedded package sources."""
    declarations: dict[str, tuple[object, ...]] = {}
    for definition in board.footprints:
        for item in Sources.resolved(definition.footprint).definitions:
            key = item.name.casefold()
            signature = (
                item.data_type,
                item.objects,
                item.hidden,
                item.units,
                item.minimum,
                item.maximum,
            )
            previous = declarations.get(key)
            if previous is not None and previous != signature:
                raise refuse(
                    "Embedded packages declare incompatible definitions for one native "
                    "Board-global property.",
                    f"footprints.properties.definitions[{item.name}]",
                )
            declarations[key] = signature
    for item in board.properties.definitions:
        key = item.name.casefold()
        signature = (
            item.data_type,
            item.objects,
            item.hidden,
            item.units,
            item.minimum,
            item.maximum,
        )
        previous = declarations.get(key)
        if previous is not None and previous != signature:
            raise refuse(
                "A Board and an embedded package declare incompatible definitions for one "
                "native property.",
                f"properties.definitions[{item.name}]",
            )
        declarations[key] = signature


def _validate_pin_memberships(board: m.Board) -> None:
    """Resolve each source selector to one physical pin and one named Net."""
    definitions = {item.id.value: item.footprint for item in board.footprints}
    available: set[str] = set()
    for component in board.placement.components:
        footprint = definitions.get(component.footprint)
        if footprint is None:
            raise refuse(
                "Placed occurrence references a missing local package master.",
                f"placement.components[{component.refdes}].footprint",
            )
        for pin in Sources.resolved(footprint).pins:
            if pin.kind == "NUMBERED":
                available.add(f"{component.refdes}.{pin.number}")
    assigned: set[str] = set()
    for net in board.logical.nets:
        local: set[str] = set()
        for selector in net.pins:
            if selector in local:
                raise refuse(
                    "A Net cannot repeat one physical pin membership.",
                    f"logical.nets[{net.name}].pins[{selector}]",
                )
            local.add(selector)
            if selector not in available:
                raise refuse(
                    "Net pin selector does not resolve to a numbered pin of a placed component.",
                    f"logical.nets[{net.name}].pins[{selector}]",
                )
            if selector in assigned:
                raise refuse(
                    "A physical pin cannot belong to more than one named Net.",
                    f"logical.nets[{net.name}].pins[{selector}]",
                )
            assigned.add(selector)


def _thermal_masters(sources: Sources) -> dict[tuple[str, str], PadMaster]:
    masters: dict[tuple[str, str], PadMaster] = {}
    for master in sources.masters:
        key = (master.kind, master.name)
        if (
            master.kind not in {"FLASH", "SHAPE"}
            or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", master.name)
            or key in masters
            or master.artwork.units != sources.units
            or not any(entity.kind is Kind.SHAPE for entity in master.artwork.entities)
            or (
                master.kind == "SHAPE"
                and (
                    len(master.artwork.entities) != 1
                    or any(entity.kind is Kind.VOID for entity in master.artwork.entities)
                )
            )
            or len({id(entity) for entity in master.artwork.entities})
            != len(master.artwork.entities)
            or any(
                entity.layer != "ETCH/TOP"
                or entity.kind not in {Kind.SHAPE, Kind.VOID}
                or entity.net
                or entity.width != 0
                or any(width != 0 for width in entity.segment_widths)
                or entity.kind is Kind.SHAPE
                and (not entity.filled or entity.owner is not None)
                or entity.kind is Kind.VOID
                and (
                    entity.owner is None
                    or entity.owner.kind is not Kind.SHAPE
                    or sum(entity.owner is candidate for candidate in master.artwork.entities) != 1
                )
                or (
                    not isinstance(entity.geometry, Circle)
                    and (
                        not entity.geometry.closed
                        or not entity.geometry.segments
                        or any(
                            not isinstance(segment, Line | Arc)
                            for segment in entity.geometry.segments
                        )
                        or any(
                            left.end != right.start
                            for left, right in pairwise(entity.geometry.segments)
                        )
                        or entity.geometry.segments[-1].end != entity.geometry.segments[0].start
                    )
                )
                for entity in master.artwork.entities
            )
        ):
            raise refuse(
                "Only complete filled TOP FLASH or non-void SHAPE masters with owned zero-width "
                "boundaries are characterized.",
                "footprints.masters",
            )
        masters[key] = master
    referenced_flash = {
        pad.detail.master
        for recipe in sources.padstacks
        for pad in recipe.pads
        if pad.selector == "TOP"
        and pad.category == "THERMAL"
        and pad.shape == "FLASH"
        and isinstance(pad.detail, NamedFigure)
    }
    referenced_shape = {
        pad.detail.master
        for recipe in sources.padstacks
        for pad in recipe.pads
        if pad.selector == "TOP"
        and pad.category == "REGULAR"
        and pad.shape == "SHAPE"
        and isinstance(pad.detail, NamedFigure)
    }
    if referenced_flash != {
        name for kind, name in masters if kind == "FLASH"
    } or referenced_shape != {name for kind, name in masters if kind == "SHAPE"}:
        raise refuse(
            "Every FLASH or SHAPE master must resolve from a used TOP pad.", "footprints.masters"
        )
    return masters


def _supported_package_pad(pad: Pad, masters: dict[tuple[str, str], PadMaster]) -> bool:
    if (pad.selector, pad.category) == ("TOP", "REGULAR") and pad.shape == "SHAPE":
        return (
            isinstance(pad.detail, NamedFigure)
            and ("SHAPE", pad.detail.master) in masters
            and pad.flash is None
            and pad.width == 0
            and pad.height == 0
        )
    if (pad.selector, pad.category) in {
        ("TOP", "REGULAR"),
        ("TOP", "ANTIPAD"),
        ("PASTEMASK_TOP", "PASTEMASK"),
        ("SOLDERMASK_TOP", "SOLDERMASK"),
    }:
        return pad.shape in {"RECTANGLE", "SQUARE"} and pad.flash is None
    return (
        (pad.selector, pad.category) == ("TOP", "THERMAL")
        and pad.shape == "FLASH"
        and isinstance(pad.detail, NamedFigure)
        and ("FLASH", pad.detail.master) in masters
        and pad.flash in {None, pad.detail.master}
        and pad.width > 0
        and pad.height > 0
    )


def validate_definition(board: m.Board, definition: m.FootprintDefinition) -> None:
    footprint = definition.footprint
    if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,31}", definition.id.value):
        raise refuse("Use an uppercase native package name as the definition key.")
    sources = Sources.resolved(footprint)
    blank = Sources.empty(footprint.id, footprint.name, footprint.units)
    if sources.design.get("design_type") != blank.design.get("design_type") or any(
        getattr(sources, field) != getattr(blank, field)
        for field in (
            "technology",
            "settings",
            "constraints",
            "materials",
            "electrical",
            "step",
            "assets",
            "vias",
        )
    ):
        raise refuse(
            "Package globals and additional definition surfaces require further routes.",
            "footprints",
        )
    masters = _thermal_masters(sources)
    master_targets = {master.source_key for master in masters.values()}
    master_targets.update(master.id.value for master in masters.values())
    if any(assignment.target not in master_targets for assignment in sources.assignments):
        raise refuse(
            "Additional package property owners require further routes.", "footprints.properties"
        )
    package_property_names = {
        name.casefold()
        for artwork in (*sources.artworks, *(master.artwork for master in sources.masters))
        for entity in artwork.entities
        for name, _ in entity.properties.entries
    }
    master_property_names = {assignment.property.casefold() for assignment in sources.assignments}
    for dictionary in sources.definitions:
        key = dictionary.name.casefold()
        if (
            key not in package_property_names | master_property_names
            or not set(dictionary.objects) <= {"compdefs", "shapes", "symdefs", "symbols"}
            or key in package_property_names
            and "shapes" not in dictionary.objects
            or key in master_property_names
            and not set(dictionary.objects) & {"symdefs", "symbols"}
        ):
            raise refuse(
                "A package dictionary must describe its acquired shape or FLASH master owner.",
                f"footprints.properties.definitions[{dictionary.name}]",
            )
    pin_numbers = tuple(pin.number for pin in sources.pins)
    if (
        not pin_numbers
        or len(pin_numbers) != len(set(pin_numbers))
        or any(
            pin.kind != "NUMBERED"
            or not pin.number.isascii()
            or not pin.number.isdecimal()
            or str(int(pin.number)) != pin.number
            for pin in sources.pins
        )
    ):
        raise refuse(
            "Embedded packages require uniquely numbered, canonical decimal physical pins.",
            "footprints.pins",
        )
    used = {pin.padstack.value for pin in sources.pins}
    if {name.casefold() for name in used} & {recipe.name.casefold() for recipe in board.padstacks}:
        raise refuse("Footprint and routing recipes need distinct native padstack names.")
    if used != {recipe.name for recipe in sources.padstacks}:
        raise refuse("Every package padstack must be explicitly used.", "footprints.padstacks")
    for recipe in sources.padstacks:
        if (
            not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", recipe.name)
            or recipe.usage != "SMD"
            or recipe.drill.kind != "NONE"
            or recipe.plural_via
            or not any(pad.selector == "TOP" and pad.category == "REGULAR" for pad in recipe.pads)
            or any(not _supported_package_pad(pad, masters) for pad in recipe.pads)
        ):
            raise refuse(
                "Only rectangular TOP SMD recipes with optional declared TOP thermal FLASH "
                "figures are characterized.",
                "footprints.padstacks",
            )
    declared_blocks = {block.id for block in sources.text_blocks}
    if not sources.texts or any(text.block not in declared_blocks for text in sources.texts):
        raise refuse(
            "Every embedded package text must resolve to its declared native TextBlock.",
            "footprints.text",
        )
    declared_numbers = {block.index + 1 for block in sources.text_blocks}
    for pin in sources.pins:
        if pin.presentation.block != 1 and pin.presentation.block not in declared_numbers:
            raise refuse(
                "A nondefault pin label block requires its complete TextBlock declaration.",
                f"footprints[{definition.id.value}].pins[{pin.number}].presentation.text_block",
            )
    place_bounds = tuple(
        entity
        for artwork in sources.artworks
        for entity in artwork.entities
        if entity.layer == "PACKAGE GEOMETRY/PLACE_BOUND_TOP"
    )
    if not place_bounds or any(
        entity.kind != Kind.SHAPE
        or not isinstance(entity.geometry, Contour)
        or not entity.geometry.closed
        or any(not isinstance(segment, Line) for segment in entity.geometry.segments)
        or not entity.filled
        or entity.net
        for entity in place_bounds
    ):
        raise refuse(
            "Embedded packages require filled line-polygon placement boundaries.",
            "footprints.artwork",
        )
    footprint_plan(footprint)


def connects(point: Point, net: str, layer: str, board: m.Board) -> bool:
    """Require an exact transformed pin origin, conductor side and explicit net."""
    membership = {pin for item in board.logical.nets if item.name == net for pin in item.pins}
    definitions = {definition.id.value: definition.footprint for definition in board.footprints}
    for component in board.placement.components:
        if layer != component.side.value.upper():
            continue
        footprint = definitions[component.footprint]
        for pin in Sources.resolved(footprint).pins:
            if (
                component.refdes + "." + pin.number in membership
                and point == component_pin_position(board, component, footprint, pin)
            ):
                return True
    return False


def resources(board: m.Board, staging: Path, runtime: Runtime) -> tuple[Resource, ...]:
    validate(board)
    return library.resources(board, staging, runtime)


def plan(board: m.Board) -> tuple[str, ...]:
    validate(board)
    # Allegro resolves PSM selectors against the receiving design's table.
    # Loading a package first can allocate an equal value at another number.
    lines = textblocks.plan(library.text_blocks(board), board.units)
    for definition in sorted(board.footprints, key=lambda item: item.id.value):
        name = definition.id.value
        device = name + "_DEVICE"
        pin_numbers = tuple(
            pin.number
            for pin in sorted(
                Sources.resolved(definition.footprint).pins,
                key=lambda pin: int(pin.number),
            )
        )
        pin_count = len(pin_numbers)
        pin_order = " ".join(pin_numbers)
        pin_uses = " ".join("BI" for _ in pin_numbers)
        payload = (
            f"PACKAGE {name}\nCLASS IC\nPINCOUNT {pin_count}\n"
            f"PINORDER 'MODEL' {pin_order}\nPINUSE 'MODEL' {pin_uses}\n"
            f"FUNCTION G1 'MODEL' {pin_order}\nEND\n"
        )
        lines.extend(
            (
                f"(setq pedaDevice (outfile {string(device + '.txt')}))",
                f'(fprintf pedaDevice "%s" {string(payload)})',
                "(close pedaDevice)",
            )
        )
    for component in sorted(board.placement.components, key=lambda item: item.refdes):
        name = component.footprint
        lines.extend(
            (
                f"(unless (axlDBCreateComponent {string(component.refdes)} "
                f"{string(name + '_DEVICE')} {string(name)}) "
                '(error "BOARD_COMPONENT_CREATE_FAILED"))',
                f'(setq pedaPlaced (car (axlDBCreateSymbol (list {string(name)} "PACKAGE" '
                f"{string(component.refdes)}) (list {component.at.x} {component.at.y}) "
                f"{'t' if component.side == m.Side.BOTTOM else 'nil'} {component.rotation})))",
                '(unless pedaPlaced (error "BOARD_COMPONENT_PLACE_FAILED"))',
            )
        )
        if component.fixed:
            lines.append(
                '(unless (axlDBAddProp (list pedaPlaced) (list (list "FIXED" t))) '
                '(error "BOARD_COMPONENT_FIXED_FAILED"))'
            )
        if component.properties:
            assignments = " ".join(
                f"(list {string(prop.name)} {literal(prop.value)})" for prop in component.properties
            )
            lines.append(
                f"(unless (axlDBAddProp (list pedaPlaced) (list {assignments})) "
                '(error "BOARD_COMPONENT_PROPERTIES_FAILED"))'
            )
    return tuple(lines)


def verify_text(board: m.Board, observed: Observation) -> None:
    """Verify saved package and attached-pin text on each independently reopened owner."""
    packages = {
        item.attributes.get("name"): item
        for item in related(observed.object(observed.root).attributes.get("symdefs"), observed)
        if item.attributes.get("type") == "PACKAGE"
    }
    attached: dict[str, tuple[NativeObject, ...]] = {}
    inventory = dict(observed.inventory).get("pin_text")
    if not isinstance(inventory, tuple):
        raise refuse("The independent pin text inventory is missing.", "footprints")
    for row in inventory:
        if not isinstance(row, tuple) or len(row) != 2 or not isinstance(row[0], Foreign):
            raise refuse("The independent pin text inventory is unclassified.", "footprints")
        if row[0].representation in attached:
            raise refuse("The independent pin text inventory repeats an owner.", "footprints")
        attached[row[0].representation] = related(row[1], observed)
    instances = {
        item.attributes.get("name"): item
        for item in related(observed.object(observed.root).attributes.get("components"), observed)
    }
    for definition in board.footprints:
        _verify_definition_text(board, observed, definition, packages, attached, instances)


def _verify_definition_text(
    board: m.Board,
    observed: Observation,
    definition: m.FootprintDefinition,
    packages: dict[NativeValue, NativeObject],
    attached: dict[str, tuple[NativeObject, ...]],
    instances: dict[NativeValue, NativeObject],
) -> None:
    source = Sources.resolved(definition.footprint)
    converted = convert_sources_units(source, board.units).sources
    location = f"footprints[{definition.id.value}]"
    package = packages.get(definition.id.value)
    if package is None:
        raise refuse("A required package text owner is missing.", location)

    def check(
        owner: NativeObject,
        expected: tuple[Text, ...],
        actual: tuple[NativeObject, ...],
        path: str,
        component: m.Component | None,
    ) -> None:
        if component is not None:
            transformed: list[Text] = []
            bottom = component.side == m.Side.BOTTOM
            for item in expected:
                # Use the shared physical point transform, including native-grid
                # projection and its half-grid conflict guard.
                position = component_pin_position(
                    board,
                    component,
                    definition.footprint,
                    replace(
                        source.pins[0],
                        position=Point(
                            board.units.convert(item.position.x, source.units),
                            board.units.convert(item.position.y, source.units),
                        ),
                    ),
                )
                if position is None:
                    raise refuse("Package text anchor has no exact native-grid pose.", path)
                transformed.append(
                    replace(
                        item,
                        value=component.refdes if item.value == "REF*" else item.value,
                        position=position,
                        rotation=(
                            component.rotation + (-item.rotation if bottom else item.rotation)
                        )
                        % Decimal(360),
                        mirrored=item.mirrored != bottom,
                        layer=item.layer.removesuffix("_TOP") + "_BOTTOM"
                        if bottom and item.layer.endswith("_TOP")
                        else item.layer,
                    )
                )
            expected = tuple(transformed)
        fields = dict(owner.attributes.entries)
        fields["text"] = tuple(Foreign(item.locator) for item in actual) or None
        view = replace(
            observed,
            root=owner.locator,
            objects=tuple(
                replace(item, attributes=Fields(tuple(fields.items())))
                if item.locator == owner.locator
                else item
                for item in observed.objects
            ),
        )
        try:
            if any(item.attributes.get("parent") != Foreign(owner.locator) for item in actual):
                raise refuse("Package text changed its native owner.", path)
            text.verify(expected, converted.text_blocks, board.units, view)
        except PlainEDAError as error:
            requested = sorted(
                {
                    block.index + 1
                    for block in converted.text_blocks
                    if block.id in {item.block for item in expected}
                }
                | (
                    {1}
                    if any(item.block is None and item.font_style is None for item in expected)
                    else set()
                )
            )
            received = sorted({str(item.attributes.get("textBlock")) for item in actual})
            raise PlainEDAError(
                "BOARD_NATIVE_PACKAGE_TEXT_MISMATCH",
                f"Package text owner or presentation differs: requested native TextBlock "
                f"numbers {requested}; independently reopened owner uses {received}.",
                path,
                "Keep the source and destination; select a receiving table that preserves "
                "both the declared binding and complete block value.",
            ) from error

    def check_owner(owner: NativeObject, component: m.Component | None) -> None:
        path = location if component is None else location + f".occurrences[{component.refdes}]"
        actual = tuple(
            item
            for item in related(owner.attributes.get("children"), observed)
            if item.attributes.get("objType") == "text"
        )
        check(owner, converted.texts, actual, path + ".text", component)
        pins = {
            item.attributes.get("number"): item
            for item in related(owner.attributes.get("pins"), observed)
        }
        for pin in converted.pins:
            native_pin = pins.get(pin.number)
            pin_path = path + f".pins[{pin.number}].presentation"
            if native_pin is None or native_pin.locator not in attached:
                raise refuse("A required attached pin text owner is missing.", pin_path)
            block = next(
                (
                    block
                    for block in converted.text_blocks
                    if block.index + 1 == pin.presentation.block
                ),
                None,
            )
            label = Text(
                pin.id,
                0,
                pin.number,
                Point(
                    pin.position.x + pin.presentation.offset.x,
                    pin.position.y + pin.presentation.offset.y,
                ),
                pin.presentation.rotation,
                pin.presentation.mirrored,
                "PACKAGE GEOMETRY/PIN_NUMBER",
                block.id if block is not None else None,
                pin.presentation.justify,
            )
            check(native_pin, (label,), attached[native_pin.locator], pin_path, component)

    check_owner(package, None)
    for component in board.placement.components:
        if component.footprint != definition.id.value:
            continue
        instance = instances.get(component.refdes)
        symbol = instance.attributes.get("symbol") if instance is not None else None
        if not isinstance(symbol, Foreign):
            raise refuse("A required placed package text owner is missing.", location)
        check_owner(observed.object(symbol.representation), component)
    try:
        textblocks.verify(converted.text_blocks, board.units, observed)
    except PlainEDAError as error:
        raise PlainEDAError(
            "BOARD_NATIVE_PACKAGE_TEXT_MISMATCH",
            error.diagnostic.message,
            location + ".parameters.text_blocks",
        ) from error


def pin_assignments_plan(board: m.Board) -> tuple[str, ...]:
    """Assign each generic property and no-connect state to its physical pin."""
    validate(board)
    lines: list[str] = []
    for component in sorted(board.placement.components, key=lambda item: item.refdes):
        for override in sorted(component.pin_overrides, key=lambda item: item.pin):
            pin_expr = f"(pedaBoardPin {string(component.refdes)} {string(override.pin)})"
            if override.properties:
                assignments = " ".join(
                    f"(list {string(prop.name)} {literal(prop.value)})"
                    for prop in override.properties
                )
                lines.append(
                    f"(unless (axlDBAddProp (list {pin_expr}) (list {assignments})) "
                    '(error "BOARD_PIN_PROPERTIES_FAILED"))'
                )
            if override.no_connect is True:
                lines.append(
                    f'(unless (axlDBAddProp (list {pin_expr}) (list (list "NO_DRC" t))) '
                    '(error "BOARD_PIN_NO_CONNECT_FAILED"))'
                )
                lines.append(f"(axlDBAssignNet {pin_expr} nil)")
            elif override.no_connect is False:
                lines.append(f'(axlDBDeleteProp (list {pin_expr}) (list "NO_DRC"))')
    return tuple(lines)


def pin_padstack_plan(board: m.Board) -> tuple[str, ...]:
    """Apply explicit local recipe bindings after package occurrences are placed."""
    selected = tuple(
        (component, override)
        for component in board.placement.components
        for override in component.pin_overrides
        if override.padstack is not None
    )
    if not selected:
        return ()
    lines: list[str] = [connections.LOOKUP]
    for component, override in selected:
        recipe = string(override.padstack or "")
        lines.extend(
            (
                f"(setq pedaLocalPin (pedaBoardPin {string(component.refdes)} "
                f"{string(override.pin)}))",
                f"(unless (axlReplacePadstack pedaLocalPin {recipe}) "
                '(error "BOARD_PIN_PADSTACK_FAILED"))',
                f"(unless (and (equal pedaLocalPin->name {recipe}) pedaLocalPin->isExploded) "
                '(error "BOARD_PIN_PADSTACK_NOT_LOCAL"))',
            )
        )
    return tuple(lines)


def definition_sources(value: Sources, defaults: Observation | None = None) -> Sources:
    """Embedded definition content uses a fresh standalone editing environment.

    The exported DRA also carries Board-global technology, preferences and
    dictionaries. Preserve only typed dictionary entries used by package
    artwork; those declarations define the meaning and units of the package's
    observable property assignments. Other global dictionary entries remain in
    the complete Board audit. Only independently acquired package members and
    their used text blocks belong to this definition.
    """
    used = {text.block for text in value.texts}
    pin_blocks = {
        pin.presentation.block for pin in value.pins if pin.kind == "NUMBERED" or pin.empty_text
    }
    blocks: list[TextBlock] = []
    for block in value.text_blocks:
        if block.id not in used and block.index + 1 not in pin_blocks:
            continue
        if block.id not in used and block.index == 0 and defaults is not None:
            # An implicit numbered-pin block 1 already belongs to the fresh
            # native environment. Keep nondefault values and named blocks, but
            # do not expand every sparse package with an unchanged default.
            try:
                textblocks.verify((block,), value.units, defaults)
            except PlainEDAError:
                pass
            else:
                continue
        blocks.append(block)
    package_artworks = (*value.artworks, *(master.artwork for master in value.masters))
    artwork_ids = {
        entity.id.value
        for artwork in package_artworks
        for entity in artwork.entities
        if entity.id is not None
    }
    master_targets = {master.source_key for master in value.masters}
    master_targets.update(master.id.value for master in value.masters)
    package_properties = {
        name.casefold()
        for artwork in package_artworks
        for entity in artwork.entities
        for name, _ in entity.properties.entries
    }
    package_assignments = tuple(
        assignment
        for assignment in value.assignments
        if assignment.target in artwork_ids | master_targets
    )
    package_properties.update(item.property.casefold() for item in package_assignments)
    definitions = tuple(
        definition
        for definition in value.definitions
        if definition.name.casefold() in package_properties
    )
    empty = Sources.empty(value.id, value.name, value.units)
    # Units, accuracy, and extents describe this package's native local design
    # space. Reset private source provenance, but keep those source-owned facts
    # so text, pad, and boundary geometry outside generic blank extents can build.
    return replace(
        empty,
        design=value.design.without("source"),
        padstacks=value.padstacks,
        pins=value.pins,
        texts=value.texts,
        font_styles=value.font_styles,
        artworks=value.artworks,
        masters=value.masters,
        text_blocks=tuple(blocks),
        definitions=definitions,
        assignments=package_assignments,
    )


def recover_definition(
    observed: Observation,
    package: NativeObject,
    exported: Sources,
    masters: master_reader.Masters,
) -> Sources:
    """Restore live Board recipes and master facts while retaining independent package export."""
    name = package.attributes.get("name")
    if not isinstance(name, str):
        raise refuse("Unclassified embedded package name.")
    inherited = package_pin_recipes(observed).get(name)
    bindings = {pin.number: pin.padstack.value for pin in exported.pins}
    if (
        inherited is None
        or len(bindings) != len(exported.pins)
        or inherited != bindings
        or len({recipe.name.casefold() for recipe in exported.padstacks}) != len(exported.padstacks)
        or set(bindings.values()) != {recipe.name for recipe in exported.padstacks}
    ):
        raise refuse("Exported package pin recipe bindings differ from the Board.", name)
    units = read_units(observed)
    view = flash.recipe_observation(observed, tuple(sorted(set(bindings.values()))))
    recipes = contact_reader.read(view, units, exported.id, masters=masters.values)
    if {recipe.name for recipe in recipes.padstacks} != set(bindings.values()):
        raise refuse("Used Board recipe inventory differs from the exported package.", name)
    needed = {
        (pad.shape, pad.detail.master)
        for recipe in recipes.padstacks
        for pad in recipe.pads
        if isinstance(pad.detail, NamedFigure)
    }
    values = tuple(master for master in masters.values if (master.kind, master.name) in needed)
    if needed != {(master.kind, master.name) for master in values} or any(
        master.kind not in {"FLASH", "SHAPE"} for master in values
    ):
        raise refuse("A used package pad reference has no acquired master.", name)
    identities = {master.id for master in values}
    owner_locators = {locator for identity, locator in masters.locators if identity in identities}
    members = frozenset[str]().union(
        *(
            artwork_reader.descendants(observed.object(locator), observed)
            for locator in owner_locators
        )
    )
    selected = master_reader.Masters(
        values,
        tuple((identity, locator) for identity, locator in masters.locators if locator in members),
        members,
        tuple(row for row in masters.registrations if row[0] in identities),
        tuple(row for row in masters.frames if row[0] in identities),
    )
    recovered = replace(flash.master_sources(observed, selected), padstacks=recipes.padstacks)
    recovered = convert_sources_units(recovered, exported.units).sources
    dictionaries: dict[str, Definition] = {}
    for definitions in (exported.definitions, recovered.definitions):
        seen: set[str] = set()
        for dictionary in definitions:
            key = dictionary.name.casefold()
            if key in seen:
                raise refuse("Duplicate package property dictionary name.", dictionary.name)
            seen.add(key)
            previous = dictionaries.get(key)
            if previous is not None and previous != dictionary:
                raise refuse(
                    "Board and exported package property dictionaries conflict.", dictionary.name
                )
            dictionaries[key] = dictionary
    targets: dict[str, str] = {}
    for source_masters in (exported.masters, recovered.masters):
        seen_masters: set[tuple[str, str]] = set()
        for master in source_masters:
            master_key = (master.kind, master.name.casefold())
            if master_key in seen_masters:
                raise refuse("Duplicate package master name.", master.name)
            seen_masters.add(master_key)
            for target in (master.id.value, master.source_key):
                previous_target = targets.get(target)
                if previous_target is not None and previous_target != master.source_key:
                    raise refuse("Package master owner references collide.", target)
                targets[target] = master.source_key
    assignments: dict[tuple[str, str], Assignment] = {}
    for assignment in recovered.assignments:
        normalized = replace(assignment, target=targets.get(assignment.target, assignment.target))
        key = (normalized.target, normalized.property.casefold())
        if key in assignments:
            raise refuse("Duplicate Board FLASH owner assignment.", normalized.property)
        assignments[key] = normalized
    retained: list[Assignment] = []
    seen_assignments: set[tuple[str, str]] = set()
    recovered_targets = {master.source_key for master in recovered.masters}
    for assignment in exported.assignments:
        target = targets.get(assignment.target)
        normalized = replace(assignment, target=target or assignment.target)
        key = (normalized.target, normalized.property.casefold())
        if key in seen_assignments:
            raise refuse("Duplicate exported package owner assignment.", assignment.property)
        seen_assignments.add(key)
        if target is None:
            retained.append(assignment)
            continue
        if target not in recovered_targets:
            continue
        if assignments.get(key) != normalized:
            raise refuse(
                "Board and exported FLASH owner assignments conflict.", assignment.property
            )
    return replace(
        exported,
        masters=recovered.masters,
        padstacks=recovered.padstacks,
        definitions=tuple(dictionaries.values()),
        assignments=(*retained, *assignments.values()),
    )


def read_definitions(
    observed: Observation,
    native: Path,
    staging: Path,
    runtime: Runtime,
    *,
    defaults: Callable[[], Observation] | None = None,
) -> tuple[m.FootprintDefinition, ...]:
    root = observed.object(observed.root)
    instances = related(root.attributes.get("components"), observed)
    packages = tuple(
        item
        for item in related(root.attributes.get("symdefs"), observed)
        if item.attributes.get("type") == "PACKAGE"
    )
    if not instances and not packages:
        return ()
    names = tuple(item.attributes.get("name") for item in packages)
    if (
        not packages
        or not all(isinstance(name, str) for name in names)
        or len(set(names)) != len(names)
    ):
        raise refuse("Embedded package definition membership is unclassified.")
    masters, _ = flash.resources(observed)
    definitions: list[m.FootprintDefinition] = []
    for package in packages:
        name = package.attributes.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,31}", name):
            raise refuse("Unclassified embedded package name.")
        export = staging / name / "native"
        code = (
            "(setq pedaDefinition nil)\n"
            "(foreach item (axlDBGetDesign()->symdefs) "
            f'(when (and (equal item->name {string(name)}) (equal item->type "PACKAGE")) '
            "(setq pedaDefinition item)))\n"
            '(unless pedaDefinition (error "BOARD_DEFINITION_MISSING"))\n'
            '(unless (axlWritePackageFile pedaDefinition) (error "BOARD_DEFINITION_EXPORT_FAILED"))'
        )
        runtime.run(export, code, source=native, required=(*BASE_FUNCTIONS, "axlWritePackageFile"))
        paths = tuple(
            path for path in export.glob("*.dra") if path.stem.casefold() == name.casefold()
        )
        if len(paths) != 1:
            raise refuse("Expected one independently exported embedded package.")
        decoded = decode_footprint(
            observe_footprint(paths[0], staging / name / "independent", runtime),
            EntityId(name),
            name,
        )
        recovered = (
            recover_definition(observed, package, decoded.sources, masters)
            if masters.values
            else decoded.sources
        )
        sources = definition_sources(recovered, defaults() if defaults is not None else None)
        footprint = sources.write(staging / name / "source", staging / "state")
        definitions.append(m.FootprintDefinition(EntityId(name), footprint))
    return tuple(definitions)


def read_placement(
    observed: Observation,
    property_definitions: tuple[m.PropertyDefinition, ...] = (),
) -> m.BoardPlacement:
    placed: list[m.Component] = []
    definitions = {item.name.casefold(): item for item in property_definitions}
    units = read_units(observed)
    native_pins = connections.pins(observed)
    package_recipes = package_pin_recipes(observed)
    instances = related(observed.object(observed.root).attributes.get("components"), observed)
    for item in instances:
        fields = item.attributes
        symbol = fields.get("symbol")
        if not isinstance(symbol, Foreign):
            raise refuse("Unplaced logical components require an additional route.")
        symbol_fields = observed.object(symbol.representation).attributes
        refdes, name = fields.get("name"), symbol_fields.get("name")
        if not isinstance(refdes, str) or not isinstance(name, str):
            raise refuse("Unclassified component occurrence.")
        pose = (
            symbol_fields.get("layer"),
            symbol_fields.get("isMirrored"),
            symbol_fields.get("mirrorType"),
        )
        if pose == ("TOP", None, "NO"):
            side = m.Side.TOP
        elif pose[0] == "BOTTOM" and pose[1] is True and pose[2] == "YES":
            side = m.Side.BOTTOM
        else:
            raise refuse("Unclassified component mirror or layer state.")
        rotation = symbol_fields.get("rotation")
        if (
            not isinstance(rotation, Decimal)
            or not rotation.is_finite()
            or not Decimal(0) <= rotation < Decimal(360)
        ):
            raise refuse("Native component angle is not canonical in the range [0, 360).")
        with localcontext(prec=100) as ctx:
            ctx.traps[Inexact] = False
            ctx.traps[Rounded] = False
            native_angle = rotation.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
            if abs(rotation - native_angle) > Decimal("0.000001"):
                raise refuse(
                    "Native component angle exceeds the characterized 0.001-degree resolution."
                )
            rotation = native_angle % Decimal(360)
        overrides: list[m.PinOverride] = []
        prefix = refdes + "."
        component_pins = tuple(
            (selector, terminal)
            for selector, terminal in native_pins.items()
            if selector.startswith(prefix)
        )
        inherited = package_recipes.get(name)
        if inherited is None and component_pins:
            raise refuse("Component has no unambiguous package pin recipe inventory.", refdes)
        for selector, terminal in component_pins:
            number = selector.removeprefix(prefix)
            properties = read_symbol_properties(
                terminal.properties, definitions, units, target_scope="pins"
            )
            inherited_recipe = inherited.get(number) if inherited is not None else None
            terminal_fields = dict(terminal.attributes.entries)
            actual_recipe = terminal_fields.get("name")
            exploded = terminal_fields.get("isExploded")
            if not isinstance(inherited_recipe, str) or not isinstance(actual_recipe, str):
                raise refuse("Pin recipe name is not classified.", selector)
            if exploded is True:
                local_recipe: str | None = actual_recipe
            elif exploded in (None, False):
                if actual_recipe != inherited_recipe:
                    raise refuse("A changed pin recipe lacks the native exploded state.", selector)
                local_recipe = None
            else:
                raise refuse("Native pin exploded state is not boolean.", selector)
            no_connect = read_no_connect(terminal)
            if no_connect is True and terminal_fields.get("net") is not None:
                raise refuse("A no-connect pin cannot belong to a native net.", selector)
            if properties or local_recipe is not None or no_connect is not None:
                overrides.append(
                    m.PinOverride(
                        number,
                        properties=properties,
                        no_connect=no_connect,
                        padstack=local_recipe,
                    )
                )
        placed.append(
            m.Component(
                refdes,
                name,
                native_point(symbol_fields.get("xy"), units),
                rotation,
                side,
                fixed=read_fixed(observed.object(symbol.representation)),
                properties=read_symbol_properties(
                    observed.object(symbol.representation).properties,
                    definitions,
                    units,
                    local_padstack_override=any(
                        override.padstack is not None for override in overrides
                    ),
                ),
                pin_overrides=tuple(overrides),
            )
        )
    return m.BoardPlacement(components=tuple(placed))


def package_pin_recipes(observed: Observation) -> dict[str, dict[str, str]]:
    """Read inherited recipe names from the shared package definitions."""
    root = observed.object(observed.root)
    if "symdefs" not in dict(root.attributes.entries):
        return {}
    packages = tuple(
        item
        for item in related(root.attributes.get("symdefs"), observed)
        if item.attributes.get("type") == "PACKAGE"
    )
    result: dict[str, dict[str, str]] = {}
    for package in packages:
        name = package.attributes.get("name")
        if not isinstance(name, str) or name in result:
            raise refuse("Package recipe owners are not uniquely named.")
        pins: dict[str, str] = {}
        for pin in related(package.attributes.get("pins"), observed):
            number, recipe = pin.attributes.get("number"), pin.attributes.get("name")
            if not isinstance(number, str) or not isinstance(recipe, str) or number in pins:
                raise refuse("Package pin recipe inventory is not classified.", name)
            pins[number] = recipe
        result[name] = pins
    return result


def read_symbol_properties(
    raw: NativeValue,
    definitions: dict[str, m.PropertyDefinition],
    units: Units,
    target_scope: str = "symbols",
    *,
    local_padstack_override: bool = False,
) -> tuple[m.Property, ...]:
    """Decode assignments only from their declared native owner class."""
    if raw is None:
        return ()
    if not isinstance(raw, tuple):
        raise refuse("Unclassified placed-symbol properties.")
    result: list[m.Property] = []
    for row in raw:
        if not isinstance(row, tuple) or len(row) != 2:
            raise refuse("Unclassified placed-symbol property assignment.")
        name, value = row
        if not isinstance(name, str):
            raise refuse("Unclassified placed-symbol property name.")
        if (target_scope == "symbols" and name.casefold() == "fixed") or (
            target_scope == "pins" and name.casefold() in {"no_drc", "no_net", "nc"}
        ):
            continue
        if (
            target_scope == "symbols"
            and name.casefold() == "symbol_edited"
            and name.casefold() not in definitions
        ):
            if value is not True or not local_padstack_override:
                raise refuse(
                    "Native SYMBOL_EDITED is not explained by an exploded pin recipe.", name
                )
            continue
        definition = definitions.get(name.casefold())
        if definition is None:
            raise refuse("Placed-symbol property has no declared native dictionary.", name)
        if definition.objects != (target_scope,):
            raise refuse("Property assignment was observed on the wrong native owner.", name)
        if definition.data_type == "STRING":
            if not isinstance(value, str):
                raise refuse("Native STRING assignment has a non-string value.", name)
            decoded = value
        elif definition.data_type == "INTEGER":
            decoded = decode(value, "INTEGER", units)
            if not isinstance(decoded, int) or isinstance(decoded, bool):
                raise refuse("Native INTEGER assignment is not integral.", name)
        elif definition.data_type == "REAL" and target_scope == "symbols":
            decoded = decode(value, "REAL", units)
            if not isinstance(decoded, Decimal):
                raise refuse("Native REAL assignment is not an exact decimal scalar.", name)
        else:
            raise refuse("Uncharacterized placed-symbol dictionary type.", name)
        result.append(m.Property(name, decoded))
    return tuple(result)


def read_no_connect(terminal: NativeObject) -> bool | None:
    """Read explicit NO_DRC / NO_NET / NC / isNoConnect state from a native pin."""
    if dict(terminal.attributes.entries).get("isNoConnect") is True:
        return True
    raw = terminal.properties
    if not isinstance(raw, tuple):
        return None
    for row in raw:
        if isinstance(row, tuple) and len(row) == 2 and isinstance(row[0], str):
            key = row[0].casefold()
            if key in {"no_drc", "no_net", "nc"} and row[1] in {True, "TRUE"}:
                return True
    return None


def read_fixed(symbol: NativeObject) -> bool:
    """Only an explicit FIXED property on the placed symbol is this source field.

    axlDBIsFixed also returns inherited, child and read-only causes. Those stay
    in the residual audit and cannot be flattened into occurrence-local intent.
    """
    raw = symbol.properties
    if raw is None:
        return False
    if not isinstance(raw, tuple):
        raise refuse("Unclassified placed-symbol properties.")
    values = [
        row[1] for row in raw if isinstance(row, tuple) and len(row) == 2 and row[0] == "FIXED"
    ]
    if not values:
        return False
    if len(values) != 1 or values[0] is not True:
        raise refuse("Unclassified placed-symbol FIXED property.")
    return True
