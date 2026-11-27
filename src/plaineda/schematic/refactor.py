"""Bind Page, definition, instance and hierarchy references in one selected design."""

from dataclasses import dataclass
from pathlib import Path

from plaineda.core.document import Table, sequence, text
from plaineda.core.refactor import Index, rows
from plaineda.core.source_graph import source
from plaineda.symbol.refactor import SymbolKeys, symbol, unit


@dataclass(frozen=True)
class InstanceKeys:
    key: int
    device: str
    pins: dict[str, int]


def _canonical_instance_key(reference: str, device: str = "") -> str:
    if "." in reference or "." in device or reference.startswith("#"):
        return f"#{len(reference)}:{reference}.{device}"
    return reference + ("." + device if device else "")


def collect(index: Index, path: Path) -> None:
    root = index.graph.resolve_table(path)
    standalone = root.get("schema") == "plaineda/schematic-page/1"
    scope = text(root.require("id"))
    if not standalone:
        index.key(root, "id", "schematic", "schematic")
    definitions: dict[str, SymbolKeys] = {}
    page_definitions: dict[str, dict[str, SymbolKeys]] = {}
    explicit_definitions: dict[int, SymbolKeys] = {}
    definition_documents: list[tuple[Table, Path]] = []
    scenes: dict[str, int] = {}
    pages: dict[str, int] = {}
    instances: dict[tuple[str, str], InstanceKeys] = {}

    def define(
        relationship: Table,
        owner: Path,
        target: dict[str, SymbolKeys] = definitions,
        def_scope: str = scope,
    ) -> SymbolKeys:
        context = index.graph.owner(relationship, owner)
        document = index.graph.resolve_table(source(relationship), owner=context)
        identity = text(document.require("id"))
        bound = symbol(index, document, context, def_scope)
        index.links(bound.key, relationship, context)
        target[identity] = bound
        definition_documents.append((document, context))
        return bound

    for relationship in rows(root, "symbols"):
        define(relationship, path)
    selected_pages: list[tuple[Table, Path]] = []
    for relationship in (root,) if standalone else rows(root, "pages"):
        owner = index.graph.owner(relationship, path)
        page = index.graph.resolve_table(source(relationship), owner=owner)
        key = index.key(page, "id", "page", scope)
        index.links(key, relationship, owner)
        page_id = text(page.require("id"))
        pages[page_id] = key
        selected_pages.append((page, owner))
        local_defs = page_definitions.setdefault(page_id, {})
        for definition in rows(page, "symbols"):
            define(definition, owner, local_defs, f"{scope}/{page_id}")
        for collection in ("instances", "connections"):
            for row in rows(page, collection):
                selected = row.require("definition")
                if isinstance(selected, Table):
                    context = index.graph.owner(selected, owner)
                    document = index.graph.resolve_table(source(selected), owner=context)
                    if document.get("schema") != "plaineda/symbol-unit/1":
                        explicit_definitions[id(selected)] = define(
                            selected, owner, local_defs, f"{scope}/{page_id}"
                        )
    for scene in rows(root, "scenes"):
        name = text(scene.require("name"))
        scenes[name] = index.key(scene, "name", "scene", scope)
        for ordinal, page_key in enumerate(sequence(scene.require("pages"))):
            index.use(pages[text(page_key)], scene, "pages", offset=ordinal)
    if not standalone and not scenes:
        name = text(root.get("root", "main"))
        scenes[name] = index.default_key(root, "root", "scene", name, scope)
    if root.get("root") is not None and text(root.require("root")) in scenes:
        index.use(scenes[text(root.require("root"))], root, "root")
    elif "main" in scenes:
        index.implicit(scenes["main"], root, "root")

    for page, owner in selected_pages:
        page_key = text(page.require("id"))
        references: dict[str, int] = {}
        for instance in rows(page, "instances"):
            selected = instance.require("definition")
            if isinstance(selected, Table):
                context = index.graph.owner(selected, owner)
                document = index.graph.resolve_table(source(selected), owner=context)
                if document.get("schema") == "plaineda/symbol-unit/1":
                    local = unit(
                        index,
                        document,
                        scope + "/" + page_key + "/" + text(instance.require("reference")),
                    )
                    index.links(local.key, selected, context)
                    bound_unit = local
                else:
                    bound_symbol = explicit_definitions[id(selected)]
                    bound_unit = bound_symbol.units[text(instance.require("unit"))]
            else:
                local_defs = page_definitions.get(page_key, {})
                bound_symbol = definitions.get(text(selected)) or local_defs[text(selected)]
                index.use(bound_symbol.key, instance, "definition")
                bound_unit = bound_symbol.units[text(instance.require("unit"))]
            index.use(bound_unit.key, instance, "unit")
            pins = bound_unit.pins[text(instance.get("view", "normal"))]
            for override in rows(instance, "pins"):
                index.use(pins[text(override.require("pin"))], override, "pin")
            reference = text(instance.require("reference"))
            if reference in references:
                instance_key = references[reference]
                index.use(instance_key, instance, "reference")
            else:
                instance_key = index.key(instance, "reference", "instance", scope + "/" + page_key)
                references[reference] = instance_key
            device = text(instance.get("device", ""))
            can_key = _canonical_instance_key(reference, device)
            instances[page_key, can_key] = InstanceKeys(instance_key, device, pins)
            contents = text(instance.get("contents", ""))
            if contents in scenes:
                index.use(scenes[contents], instance, "contents")
        for connection in rows(page, "connections"):
            selected = connection.require("definition")
            if not isinstance(selected, Table):
                local_defs = page_definitions.get(page_key, {})
                bound_symbol = definitions.get(text(selected)) or local_defs[text(selected)]
                index.use(bound_symbol.key, connection, "definition")
    # View contents can supply a hierarchy target when the instance omits one.
    for page, owner in selected_pages:
        for instance in rows(page, "instances"):
            selected = instance.require("definition")
            if isinstance(selected, Table):
                document = index.graph.resolve_table(
                    source(selected), owner=index.graph.owner(selected, owner)
                )
            else:
                continue  # Shared definition views are bound below through their sources.
            _view_contents(index, document, scenes, owner)
    for document, owner in definition_documents:
        _view_contents(index, document, scenes, owner)
    for override in rows(root, "occurrence_overrides"):
        occurrence = tuple(text(part) for part in sequence(override.require("path")))
        for ordinal in range(0, len(occurrence), 2):
            page_key, instance_key = occurrence[ordinal : ordinal + 2]
            index.use(pages[page_key], override, "path", offset=ordinal)
            bound_instance = instances[page_key, instance_key]
            dev = bound_instance.device
            index.use(
                bound_instance.key,
                override,
                "path",
                offset=ordinal + 1,
                renderer=lambda new, d=dev: _canonical_instance_key(new, d),
            )
        if occurrence:
            bound_instance = instances[occurrence[-2], occurrence[-1]]
            for terminal in rows(override, "pins"):
                index.use(bound_instance.pins[text(terminal.require("pin"))], terminal, "pin")
        for tb in rows(override, "titleblocks"):
            index.use(pages[text(tb.require("page"))], tb, "page")


def _view_contents(index: Index, document: Table, scenes: dict[str, int], owner: Path) -> None:
    if document.get("schema") == "plaineda/symbol/1":
        for relationship in rows(document, "units"):
            from plaineda.symbol.engine import unit_documents

            for unit_document in unit_documents(relationship, index.graph, owner):
                _view_contents(index, unit_document, scenes, owner)
    else:
        from plaineda.symbol.source import source_views

        for view in source_views(document):
            contents = text(view.get("contents", ""))
            if contents in scenes:
                index.use(scenes[contents], view, "contents")
