"""Bind Footprint declaration keys and explicit cross-domain relationships."""

from collections.abc import Callable
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, canonical_json, sequence, table, text
from plaineda.core.refactor import Index, rows
from plaineda.core.resolution import Resolver
from plaineda.core.source_graph import source
from plaineda.footprint.contacts import (
    Padstack,
    Pin,
    Via,
    padstack_registry,
    pin_padstack,
    pin_source_reference,
    via_source_reference,
)
from plaineda.footprint.package import Footprint, read


def collect(index: Index, path: Path, resolver: Resolver) -> None:
    value = read(path, resolver, graph=index.graph)
    scope = value.id.value
    for section in (*value.sections, *value.padstacks):
        if section.path is not None:
            index.project(section.document, section.path)
    index.key(value.manifest, "id", "footprint", "footprint")
    ids: dict[str, int] = {}
    reference_prefixes: dict[str, str] = {}

    def claim(document: Table, kind: str, field: str = "id") -> int:
        key = index.key(document, field, kind, scope)
        if field == "id":
            ids[text(document.require(field))] = key
        return key

    padstacks: dict[str, int] = {}
    padstack_names: dict[str, int] = {}
    for section in value.padstacks:
        name = text(section.document.require("name"))
        key = claim(section.document, "padstack", "name")
        padstacks[name] = key
        padstack_names[name] = key
        if section.document.get("id") is not None:
            identity = text(section.document.require("id"))
            padstacks.setdefault(identity, claim(section.document, "padstack-id"))
        for domain in ("properties", "constraints"):
            for assignment in rows(value.section(domain), "assignments"):
                if assignment.get("target") == f"padstacks[name={name}]":
                    index.use(key, assignment, "target", prefix="padstacks[name=", suffix="]")
    # Identity assertions belong to the root source, not to a directory convention.
    manifest = index.graph.resolve_table(path)
    for relationship in sequence(table(manifest.require("domains")).get("padstacks", ())):
        relationship = (
            relationship
            if isinstance(relationship, Table)
            else Table((("file", text(relationship)),))
        )
        context = index.graph.owner(relationship, path)
        selected = index.graph.resolve_table(source(relationship), owner=context)
        selector = text(selected.get("id", selected.require("name")))
        key = ids[selector] if selected.get("id") is not None else padstack_names[selector]
        index.links(key, relationship, context)
    pins = value.section("pins")
    recipes = tuple(Padstack.read(section.document) for section in value.padstacks)
    registry = padstack_registry(
        recipes, documents=tuple(section.document for section in value.padstacks)
    )

    def pin_key(reference: str) -> int:
        if reference in padstacks:
            return padstacks[reference]
        recipe = pin_padstack(reference, registry)
        if recipe is None:
            raise PlainEDAError("PIN_PADSTACK_NOT_FOUND", "Pin uses a missing padstack.")
        aliases = [
            key for name, key in padstacks.items() if name.casefold() == reference.casefold()
        ]
        return aliases[0]

    for row, pin in zip(rows(pins, "pins"), Pin.read_all(pins), strict=True):
        if row.get("id") is not None:
            claim(row, "pin")
        if pin.kind == "NUMBERED":
            key = index.key(row, "number", "pin-number", scope)
            selector = f"pin:number:{pin.number}"
            ids[selector] = key
            reference_prefixes[selector] = "pin:number:"
        index.use(pin_key(text(row.require("padstack"))), row, "padstack", casefold=True)
    for row in rows(pins, "vias"):
        if row.get("id") is not None:
            claim(row, "via")
        index.use(padstacks[text(row.require("padstack"))], row, "padstack")
    for row in rows(value.section("parameters"), "text_blocks"):
        if row.get("id") is not None:
            claim(row, "text-block")
    for row in rows(value.section("text"), "texts"):
        if row.get("id") is not None:
            claim(row, "text")
        reference = row.get("text_block")
        if isinstance(reference, str):
            index.use(ids[text(reference)], row, "text_block")
    for collection in ("layers", "stackup"):
        for row in rows(value.section("technology"), collection):
            if row.get("id") is not None:
                claim(row, "layer-id")
    materials = {
        text(row.require("name")).casefold(): claim(row, "material", "name")
        for row in rows(value.section("materials"), "materials")
    }
    for row in rows(value.section("technology"), "stackup"):
        for field in ("material", "fill_material"):
            name = text(row.get(field, ""))
            if name.casefold() in materials:
                index.use(materials[name.casefold()], row, field, casefold=True)
    properties = value.section("properties")
    property_keys = {
        text(row.require("name")).casefold(): claim(row, "property", "name")
        for row in rows(properties, "definitions")
    }
    constraints = value.section("constraints")
    for row in rows(constraints, "sets"):
        claim(row, "constraint")
    electrical = value.section("electrical")
    net_names: dict[str, int] = {}
    for row in rows(electrical, "nets"):
        claim(row, "net")
        net_names[text(row.require("name"))] = claim(row, "net-name", "name")
    _contact_targets(index, value, padstack_names, net_names, pin_key)
    for row in rows(value.section("step"), "models"):
        claim(row, "model")
    for row in rows(electrical, "relations"):
        claim(row, "relation")
        index.use(ids[text(row.require("net"))], row, "net")
        for ordinal, member in enumerate(sequence(row.require("members"))):
            reference = text(member)
            key = ids.get(reference)
            if key is not None:
                index.use(
                    key,
                    row,
                    "members",
                    offset=ordinal,
                    prefix=reference_prefixes.get(reference, ""),
                )
    artwork_documents = rows(value.section("artwork"), "documents")
    for master in value.masters:
        relationship = next(
            (
                row
                for row in artwork_documents
                if row.get("role") == master.kind and row.get("name") == master.name
            ),
            None,
        )
        if relationship is None:
            raise PlainEDAError(
                "PAD_MASTER_SOURCE_MISSING", "A master has no natural source declaration."
            )
        key = index.key(relationship, "name", "pad-master", scope)
        for domain in ("properties", "constraints"):
            for assignment in rows(value.section(domain), "assignments"):
                if assignment.get("target") == master.source_key:
                    index.use(
                        key,
                        assignment,
                        "target",
                        prefix="padmasters[name=",
                        suffix=f",role={master.kind}]",
                    )
        for section in value.padstacks:
            for pad in rows(section.document, "pads"):
                if pad.get("shape") == master.kind and pad.get("master") == master.name:
                    index.use(key, pad, "master")
                flash = pad.get("flash")
                if (
                    master.kind == "FLASH"
                    and isinstance(flash, str)
                    and flash.casefold() == master.name.casefold()
                ):
                    index.use(key, pad, "flash", casefold=True)
    for art_path, _ in value.artworks:
        document = index.graph.resolve_table(art_path)
        field = "layer" if document.get("id") is None else "id"
        art_key = claim(document, "artwork", field)
        if field == "id":
            index.links(art_key, index.graph.document(art_path), art_path)
        for relationship in artwork_documents:
            if relationship.get(field) == document.get(field):
                index.use(art_key, relationship, field)
        for row in rows(document, "entities"):
            if row.get("net"):
                index.use(net_names[text(row.require("net"))], row, "net")
    artwork_section = next(section for section in value.sections if section.name == "artwork")
    for art_path in dict.fromkeys(path for _, path in artwork_section.resources):
        pending = list(rows(index.graph.resolve_table(art_path), "entities"))
        while pending:
            entity = pending.pop()
            assignments = table(entity.get("properties", Table()))
            for name, _ in assignments.entries:
                key = property_keys.get(name.casefold())
                if key is not None:
                    index.map_name(key, assignments, name)
            pending.extend(rows(entity, "voids"))
    for row in rows(pins, "vias"):
        if row.get("net"):
            index.use(net_names[text(row.require("net"))], row, "net")
    for row in rows(properties, "assignments"):
        target = text(row.require("target"))
        key = ids.get(target)
        if target != "design" and key is not None:
            index.use(key, row, "target", prefix=reference_prefixes.get(target, ""))
        index.use(
            property_keys[text(row.require("property")).casefold()], row, "property", casefold=True
        )
    for row in rows(constraints, "assignments"):
        target = text(row.require("target"))
        key = ids.get(target)
        if target != "design" and key is not None:
            index.use(key, row, "target", prefix=reference_prefixes.get(target, ""))
        index.use(ids[text(row.require("set"))], row, "set")
    # Named pad geometry references its native master name directly.
    preparation = table(value.section("parameters").get("test_preparation", Table()))
    probes = table(preparation.get("probes", Table()))
    for field in ("padstack", "via"):
        if probes.get(field):
            index.use(padstacks[text(probes.require(field))], probes, field)
    _layers(index, value, scope)


def master_path(value: Footprint, identity: str) -> Path:
    section = next(section for section in value.sections if section.name == "artwork")
    return dict(section.resources)[identity]


def _contact_targets(
    index: Index,
    value: Footprint,
    padstack_names: dict[str, int],
    net_names: dict[str, int],
    pin_key: Callable[[str], int],
) -> None:
    assignments = tuple(
        row
        for domain in ("properties", "constraints")
        for row in rows(value.section(domain), "assignments")
    )
    relations = rows(value.section("electrical"), "relations")

    def bind(key: int, selector: str, prefix: str, facts: Table, field: str) -> None:
        def render(new: str) -> str:
            return prefix + canonical_json(facts.with_field(field, new))

        for row in assignments:
            if row.get("target") == selector:
                index.use(key, row, "target", renderer=render, casefold=True)
        for row in relations:
            for ordinal, member in enumerate(sequence(row.require("members"))):
                if member == selector:
                    index.use(key, row, "members", offset=ordinal, renderer=render, casefold=True)

    pins = value.section("pins")
    recipes = tuple(Padstack.read(section.document) for section in value.padstacks)
    registry = padstack_registry(
        recipes, documents=tuple(section.document for section in value.padstacks)
    )
    for pin in Pin.read_all(pins):
        if pin.kind == "MECHANICAL":
            bind(
                pin_key(pin.padstack.value),
                pin_source_reference(pin),
                "pin:facts:",
                pin.document(),
                "padstack",
            )
            recipe = pin_padstack(pin.padstack.value, registry)
            if recipe is not None and pin_source_reference(pin, recipes) != pin_source_reference(
                pin
            ):
                bind(
                    padstack_names[recipe.name],
                    pin_source_reference(pin, recipes),
                    "pin:facts:",
                    pin.document().with_field("padstack", recipe.name),
                    "padstack",
                )
    for via in Via.read_all(pins):
        name = registry[via.padstack.value].name
        selector = via_source_reference(via, recipes)
        facts = via.document().with_field("padstack", name)
        bind(padstack_names[name], selector, "via:facts:", facts, "padstack")
        if via.net:
            bind(net_names[via.net], selector, "via:facts:", facts, "net")


def _layers(index: Index, value: Footprint, scope: str) -> None:
    full: dict[str, tuple[int, str]] = {}
    bare: dict[str, int] = {}
    masks: dict[str, int] = {}
    for collection in ("layers", "stackup"):
        for row in rows(value.section("technology"), collection):
            name = text(row.get("name", ""))
            if not name:
                continue
            key = index.key(row, "name", "layer", scope)
            selector = f"technology.{collection}[name={name}]"
            for section in ("properties", "constraints"):
                for assignment in rows(value.section(section), "assignments"):
                    if assignment.get("target") == selector:
                        index.use(
                            key,
                            assignment,
                            "target",
                            prefix=f"technology.{collection}[name=",
                            suffix="]",
                        )
            bare[name.upper()] = key
            if row.get("kind") == "PAD_MASK":
                masks[name.split("/", 1)[1].upper()] = key
            if "/" in name:
                full[name.upper()] = (key, "")
            elif row.get("kind") in {"CONDUCTOR", "PLANE"}:
                full["ETCH/" + name.upper()] = (key, "ETCH/")

    def use(document: Table, field: str) -> None:
        name = text(document.get(field, ""))
        target = full.get(name.upper())
        if target is not None:
            key, prefix = target
            index.use(key, document, field, prefix=prefix, casefold=True)

    for art_path in [path for path, _ in value.artworks]:
        document = index.graph.resolve_table(art_path)
        use(document, "layer")
        for relationship in rows(value.section("artwork"), "documents"):
            if relationship.get("layer") == document.get("layer"):
                use(relationship, "layer")
        pending = list(rows(document, "entities"))
        while pending:
            entity = pending.pop()
            use(entity, "layer")
            pending.extend(rows(entity, "voids"))
    for row in rows(value.section("text"), "texts"):
        use(row, "layer")
    for section in value.padstacks:
        for pad in rows(section.document, "pads"):
            selector = text(pad.require("selector"))
            if selector.upper() in bare:
                index.use(bare[selector.upper()], pad, "selector", casefold=True)
            elif selector.upper() in masks:
                index.use(
                    masks[selector.upper()],
                    pad,
                    "selector",
                    casefold=True,
                    renderer=lambda name: name.split("/", 1)[1],
                )
    for definition in rows(value.section("constraints"), "sets"):
        for parameter in rows(definition, "values"):
            name = text(parameter.get("layer", ""))
            if name.upper() in bare:
                index.use(bare[name.upper()], parameter, "layer", casefold=True)
            else:
                use(parameter, "layer")
    parameters = value.section("parameters")
    display = table(parameters.get("display", Table()))
    for field in ("active_layer", "alternate_layer"):
        use(display, field)
    styles = table(display.get("layers", Table()))
    for name, _ in styles.entries:
        if name.upper() in full:
            key, prefix = full[name.upper()]
            index.map_name(key, styles, name, prefix=prefix)
    grids = table(parameters.get("grids", Table()))
    for row in rows(grids, "layers"):
        use(row, "layer")
    shapes = table(parameters.get("shapes", Table()))
    overrides = table(shapes.get("overrides", Table()))
    for name, _ in overrides.entries:
        if name.upper() in full:
            key, prefix = full[name.upper()]
            index.map_name(key, overrides, name, prefix=prefix)
