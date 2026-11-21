"""Through vias reuse the shared padstack recipe and live native acquisition."""

from decimal import Decimal

from plaineda.board import model as m
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId
from plaineda.footprint.contacts import Padstack
from plaineda.native.allegro import contact_reader, contacts, padstack_xml
from plaineda.native.allegro.contacts import native_point, related
from plaineda.native.allegro.observation import Foreign, NativeObject, Observation
from plaineda.native.allegro.skill import string

FUNCTIONS = ("axlDBCreateVia", "axlDBCreatePadStack")


def refuse(message: str, location: str = "routing.vias") -> PlainEDAError:
    return PlainEDAError("BOARD_UNSUPPORTED_NATIVE_VIA", message, location)


def plan(board: m.Board) -> tuple[str, ...]:
    """Reject unproved spans/controls before emitting any construction program."""
    if not board.padstacks and not board.routing.vias:
        return ()
    via_names = {via.padstack for via in board.routing.vias}
    declared_names = {recipe.name for recipe in board.padstacks}
    pin_names = {
        override.padstack
        for component in board.placement.components
        for override in component.pin_overrides
        if override.padstack in declared_names
    }
    used = via_names | pin_names
    if used != declared_names:
        raise refuse("Every Board padstack recipe must be used by a via or local pin replacement.")
    seen_via_nets: dict[object, str] = {}
    for via in board.routing.vias:
        previous_net = seen_via_nets.get(via.at)
        if previous_net is not None and previous_net != via.net:
            raise refuse("Coincident vias on different nets would create a short.", via.net)
        seen_via_nets[via.at] = via.net
    for recipe in board.padstacks:
        through = recipe.name in via_names
        local_pin = recipe.name in pin_names
        if through and local_pin:
            raise refuse(
                "One Board recipe cannot serve both a via and a local SMD pin.", recipe.name
            )
        if through and (
            recipe.usage not in {"THROUGH", "THROUGH_VIA", "THROUGH_PIN"}
            or recipe.plural_via
            or recipe.drill.kind != "CIRCLE_DRILL"
            or padstack_xml.required(recipe, contacts.DEFAULT_CONTEXT)
        ):
            raise refuse(
                "Only direct through-hole primitive via recipes are characterized.", recipe.name
            )
        if local_pin and (
            recipe.usage != "SMD"
            or recipe.drill.kind != "NONE"
            or recipe.fixed
            or recipe.span_locked
            or recipe.plural_via
            or not any(pad.selector == "TOP" and pad.category == "REGULAR" for pad in recipe.pads)
            or any(
                (pad.selector, pad.category)
                not in {
                    ("TOP", "REGULAR"),
                    ("PASTEMASK_TOP", "PASTEMASK"),
                    ("SOLDERMASK_TOP", "SOLDERMASK"),
                }
                or pad.shape not in {"CIRCLE", "RECTANGLE"}
                for pad in recipe.pads
            )
        ):
            raise refuse(
                "Local pin replacements require unfixed circular or rectangular TOP SMD recipes.",
                recipe.name,
            )
    for via in board.routing.vias:
        if (via.from_layer, via.to_layer) != ("TOP", "BOTTOM") or via.fixed or via.properties:
            raise refuse("Declare an unfixed TOP-to-BOTTOM via without property overrides.")
    lines = contacts.plan(board.padstacks, (), board.units)
    for via in board.routing.vias:
        lines.append(
            f"(unless (axlDBCreateVia (arrayref pedaPadstacks {string(via.padstack)}) "
            f"{contacts.point(via.at, board.units)} {string(via.net)} nil 0 nil) "
            '(error "BOARD_VIA_FAILED"))'
        )
    return tuple(lines)


def net_name(item: NativeObject, observed: Observation) -> str:
    reference = item.attributes.get("net")
    if not isinstance(reference, Foreign):
        raise refuse("A via needs an observed named-net relationship.", item.locator)
    net = observed.object(reference.representation)
    name = net.attributes.get("name")
    if net.attributes.get("objType") != "net" or not isinstance(name, str) or not name:
        raise refuse("Unclassified native net relationship.", item.locator)
    return name


def read(observed: Observation) -> tuple[tuple[Padstack, ...], tuple[m.Via, ...]]:
    """Read recipe fields, direct memberships, pose and spans from the reopened DB."""
    from plaineda.native.allegro.source_reader import read_units

    units = read_units(observed)
    native = tuple(item for item in observed.objects if item.attributes.get("objType") == "via")
    exploded_pins = tuple(
        item
        for item in observed.objects
        if (fields := dict(item.attributes.entries)).get("objType") == "pin"
        and fields.get("isExploded") is True
        and fields.get("component") is not None
    )
    if not native and not exploded_pins:
        return (), ()
    recipes = contact_reader.read(observed, units, EntityId("board:routing-recipes"), masters=())
    by_locator = {locator: identity for identity, locator in recipes.locators}
    by_id = {recipe.id: recipe for recipe in recipes.padstacks}
    result: list[m.Via] = []
    names: set[str] = set()
    for item in native:
        fields = item.attributes
        definition = fields.get("definition")
        if not isinstance(definition, Foreign) or definition.representation not in by_locator:
            raise refuse("The via recipe definition is missing.", item.locator)
        recipe = by_id[by_locator[definition.representation]]
        span = fields.get("startEnd")
        if (
            fields.get("rotation") != Decimal(0)
            or fields.get("mirrorType") != "NO"
            or fields.get("isMirrored") is not None
            or fields.get("isThrough") is not True
            or span != ("ETCH/TOP", "ETCH/BOTTOM")
            or fields.get("testPoint") is not None
            or fields.get("fixedByTestPoint") is not None
        ):
            raise refuse(
                "Native via pose, span or test controls are uncharacterized.", item.locator
            )
        names.add(recipe.name)
        result.append(
            m.Via(
                net_name(item, observed),
                native_point(fields.get("xy"), units),
                recipe.name,
                "TOP",
                "BOTTOM",
            )
        )
    package_recipe_names = {
        pin.attributes.get("name")
        for package in related(observed.object(observed.root).attributes.get("symdefs"), observed)
        if package.attributes.get("type") == "PACKAGE"
        for pin in related(package.attributes.get("pins"), observed)
        if isinstance(pin.attributes.get("name"), str)
    }
    for pin in exploded_pins:
        definition = pin.attributes.get("definition")
        if not isinstance(definition, Foreign) or definition.representation not in by_locator:
            raise refuse("An exploded pin has no observed padstack definition.", pin.locator)
        recipe = by_id[by_locator[definition.representation]]
        if recipe.name not in package_recipe_names:
            names.add(recipe.name)
    return tuple(recipe for recipe in recipes.padstacks if recipe.name in names), tuple(result)
