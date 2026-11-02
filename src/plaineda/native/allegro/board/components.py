"""Bounded local package occurrences acquired from the embedded native definition."""

import re
from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from plaineda.board import model as m
from plaineda.board.placement import component_pin_position
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Line, Point
from plaineda.core.geometry import Path as Contour
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Kind
from plaineda.footprint.contacts import PinText
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.assets import Resource
from plaineda.native.allegro.board import connections, library
from plaineda.native.allegro.build import plan as footprint_plan
from plaineda.native.allegro.contacts import native_point, related
from plaineda.native.allegro.observation import Foreign, NativeObject, NativeValue, Observation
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
    if (
        board.logical
        != m.BoardLogical(
            nets=board.logical.nets,
            diff_pairs=board.logical.diff_pairs,
            net_groups=board.logical.net_groups,
            pin_pairs=board.logical.pin_pairs,
            match_groups=board.logical.match_groups,
            schedules=board.logical.schedules,
            buses=board.logical.buses,
        )
        or board.technology != m.BoardTechnology()
    ):
        raise refuse(
            "Combining placement with nondefault Board technology or logical state outside named "
            "nets, inherited-gap DiffPairs, non-overlapping NetGroups, ordered Buses, direct-net "
            "PinPairs retained by membership-only MatchGroups and complete ordered physical-pin "
            "schedules needs a separate gate."
        )
    for definition in board.footprints:
        validate_definition(board, definition)
    library.validate(board)
    available_padstacks = {recipe.name for recipe in board.padstacks}
    available_padstacks.update(
        recipe.name
        for definition in board.footprints
        for recipe in Sources.resolved(definition.footprint).padstacks
    )
    property_definitions = {
        item.name.casefold(): item for item in board.properties.definitions
    }

    def validate_assignments(
        assignments: tuple[m.Property, ...], refdes: str, owner: str
    ) -> None:
        seen: set[str] = set()
        for prop in assignments:
            location = f"placement.components[{refdes}].{owner}[{prop.name}]"
            key = prop.name.casefold()
            if key in seen:
                raise refuse("Duplicate property name on one native owner.", location)
            seen.add(key)
            definition = property_definitions.get(key)
            expected_scope = ("symbols",) if owner == "properties" else ("pins",)
            if (
                definition is None
                or definition.data_type not in {"STRING", "INTEGER"}
            ):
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
                    f"dictionary declaration for {expected_scope[0]}.",
                    location,
                )
            valid_value = (
                isinstance(prop.value, str)
                if definition.data_type == "STRING"
                else isinstance(prop.value, int) and not isinstance(prop.value, bool)
            )
            if not valid_value:
                raise refuse("Occurrence property value differs from its declared type.", location)

    for component in board.placement.components:
        validate_assignments(component.properties, component.refdes, "properties")
        if len({item.pin for item in component.pin_overrides}) != len(component.pin_overrides):
            raise refuse("A physical pin cannot have multiple override records.", component.refdes)
        for override in component.pin_overrides:
            location = f"placement.components[{component.refdes}].pin_overrides[{override.pin}]"
            validate_assignments(
                override.properties,
                component.refdes,
                f"pin_overrides[{override.pin}].properties",
            )
            if override.no_connect is not None:
                raise refuse(
                    "Explicit NoConnect requires a characterized native electrical owner; "
                    "an unconnected pin is not proof of NoConnect.",
                    location,
                )
            if override.padstack is not None and override.padstack not in available_padstacks:
                raise refuse("Pin replacement recipe is not declared by this Board.", location)
            if not override.properties and override.padstack is None:
                raise refuse(
                    "Empty pin overrides have no characterized native materialization.", location
                )
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,31}", component.refdes):
            raise refuse("Use a canonical uppercase native component refdes.", component.refdes)
        if not Decimal(0) <= component.rotation < Decimal(360):
            raise refuse(
                "Component rotation must be canonical in the range [0, 360).", component.refdes
            )
        if component.rotation != component.rotation.quantize(Decimal("0.001")):
            raise refuse(
                "Allegro 25.1 preserves component rotations in 0.001-degree increments.",
                component.refdes,
            )


def validate_definition(board: m.Board, definition: m.FootprintDefinition) -> None:
    footprint = definition.footprint
    if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,31}", definition.id.value):
        raise refuse("Use an uppercase native package name as the definition key.")
    sources = Sources.resolved(footprint)
    blank = Sources.empty(footprint.id, footprint.name, footprint.units)
    if (
        footprint.units != board.units
        or sources.design.without("source") != blank.design.without("source")
        or any(
            getattr(sources, field) != getattr(blank, field)
            for field in (
                "technology",
                "settings",
                "definitions",
                "assignments",
                "masters",
                "constraints",
                "materials",
                "electrical",
                "step",
                "assets",
                "vias",
            )
        )
    ):
        raise refuse(
            "Package globals and additional definition surfaces require further routes.",
            "footprints",
        )
    if (
        len(sources.pins) != 2
        or tuple(pin.number for pin in sources.pins) != ("1", "2")
        or any(
            pin.kind != "NUMBERED"
            or pin.index != index
            or pin.name
            or pin.rotation
            or pin.mirrored
            or pin.empty_text
            or pin.presentation
            != PinText(1, Point(Decimal(0), Decimal(0)), Decimal(0), False, "LEFT")
            for index, pin in enumerate(sources.pins)
        )
    ):
        raise refuse(
            "The characterized package has numbered pins 1/2 with default local presentation.",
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
            or any(
                (pad.selector, pad.category)
                not in {
                    ("TOP", "REGULAR"),
                    ("PASTEMASK_TOP", "PASTEMASK"),
                    ("SOLDERMASK_TOP", "SOLDERMASK"),
                }
                or pad.shape != "RECTANGLE"
                for pad in recipe.pads
            )
        ):
            raise refuse(
                "Only directly declared uppercase rectangular TOP SMD recipes are characterized.",
                "footprints.padstacks",
            )
    if (
        len(sources.texts) != 1
        or sources.texts[0].value != "REF*"
        or sources.texts[0].layer != "REF DES/ASSEMBLY_TOP"
        or sources.texts[0].rotation
        or sources.texts[0].mirrored
        or len(sources.text_blocks) != 1
        or sources.text_blocks[0].index != 16
        or sources.texts[0].block != sources.text_blocks[0].id
    ):
        raise refuse(
            "Declare REF* on REF DES/ASSEMBLY_TOP using one block at index 16.", "footprints.text"
        )
    entities = tuple(entity for artwork in sources.artworks for entity in artwork.entities)
    if (
        len(entities) != 1
        or entities[0].kind != Kind.SHAPE
        or entities[0].layer != "PACKAGE GEOMETRY/PLACE_BOUND_TOP"
        or not isinstance(entities[0].geometry, Contour)
        or not entities[0].geometry.closed
        or any(not isinstance(segment, Line) for segment in entities[0].geometry.segments)
        or not entities[0].filled
        or entities[0].net
        or entities[0].properties.entries
    ):
        raise refuse("Declare one filled line-polygon place boundary.", "footprints.artwork")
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
    lines: list[str] = []
    for definition in sorted(board.footprints, key=lambda item: item.id.value):
        name = definition.id.value
        device = name + "_DEVICE"
        payload = (
            f"PACKAGE {name}\nCLASS IC\nPINCOUNT 2\nPINORDER 'MODEL' 1 2\n"
            "PINUSE 'MODEL' BI BI\nFUNCTION G1 'MODEL' 1 2\nEND\n"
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
                f"(list {string(prop.name)} {literal(prop.value)})"
                for prop in component.properties
            )
            lines.append(
                f"(unless (axlDBAddProp (list pedaPlaced) (list {assignments})) "
                '(error "BOARD_COMPONENT_PROPERTIES_FAILED"))'
            )
    return tuple(lines)


def pin_assignments_plan(board: m.Board) -> tuple[str, ...]:
    """Assign each generic property to its numbered occurrence-owned physical pin."""
    validate(board)
    lines: list[str] = []
    for component in sorted(board.placement.components, key=lambda item: item.refdes):
        for override in sorted(component.pin_overrides, key=lambda item: item.pin):
            if not override.properties:
                continue
            assignments = " ".join(
                f"(list {string(prop.name)} {literal(prop.value)})"
                for prop in override.properties
            )
            lines.append(
                f"(unless (axlDBAddProp (list (pedaBoardPin {string(component.refdes)} "
                f"{string(override.pin)})) (list {assignments})) "
                '(error "BOARD_PIN_PROPERTIES_FAILED"))'
            )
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
                f'(unless (axlReplacePadstack pedaLocalPin {recipe}) '
                '(error "BOARD_PIN_PADSTACK_FAILED"))',
                f"(unless (and (equal pedaLocalPin->name {recipe}) pedaLocalPin->isExploded) "
                '(error "BOARD_PIN_PADSTACK_NOT_LOCAL"))',
            )
        )
    return tuple(lines)


def definition_sources(value: Sources) -> Sources:
    """Embedded definition content uses a fresh standalone editing environment.

    The exported DRA also carries Board-global technology, preferences and
    dictionaries. Those remain in the complete Board audit, not in a second
    purported historical Footprint environment. Only independently acquired
    package members and their used text blocks belong to this definition.
    """
    used = {text.block for text in value.texts}
    return replace(
        Sources.empty(value.id, value.name, value.units),
        padstacks=value.padstacks,
        pins=value.pins,
        texts=value.texts,
        font_styles=value.font_styles,
        artworks=value.artworks,
        text_blocks=tuple(block for block in value.text_blocks if block.id in used),
    )


def read(
    observed: Observation, native: Path, staging: Path, runtime: Runtime
) -> tuple[tuple[m.FootprintDefinition, ...], m.BoardPlacement]:
    root = observed.object(observed.root)
    instances = related(root.attributes.get("components"), observed)
    packages = tuple(
        item
        for item in related(root.attributes.get("symdefs"), observed)
        if item.attributes.get("type") == "PACKAGE"
    )
    if not instances and not packages:
        return (), m.BoardPlacement()
    names = tuple(item.attributes.get("name") for item in packages)
    if (
        not packages
        or not all(isinstance(name, str) for name in names)
        or len(set(names)) != len(names)
    ):
        raise refuse("Embedded package definition membership is unclassified.")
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
        paths = tuple(export.glob("*.dra"))
        if len(paths) != 1:
            raise refuse("Expected one independently exported embedded package.")
        decoded = decode_footprint(
            observe_footprint(paths[0], staging / name / "independent", runtime),
            EntityId(name),
            name,
        )
        sources = definition_sources(decoded.sources)
        footprint = sources.write(staging / name / "source", staging / "state")
        definitions.append(m.FootprintDefinition(EntityId(name), footprint))
    return tuple(definitions), read_placement(observed)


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
            if properties or local_recipe is not None:
                overrides.append(
                    m.PinOverride(number, properties=properties, padstack=local_recipe)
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
                    observed.object(symbol.representation).properties, definitions, units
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
        if name.casefold() == "fixed":
            continue
        definition = definitions.get(name.casefold())
        if definition is None:
            continue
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
        else:
            raise refuse("Uncharacterized placed-symbol dictionary type.", name)
        result.append(m.Property(name, decoded))
    return tuple(result)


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
