"""Bind natural Board keys and exact typed uses, preserving unrelated literal text."""

from pathlib import Path

from plaineda.board import model as m
from plaineda.board.source import load, section_schema
from plaineda.core.document import Table, sequence, table, text
from plaineda.core.refactor import Index, Use, rows
from plaineda.core.source_graph import source


def collect(index: Index, path: Path) -> None:
    load(path, index.graph)
    root = index.graph.resolve_table(path)
    scope = text(root.require("id"))
    index.key(root, "id", "board", "board")

    def section(name: str) -> Table:
        raw = root.get(name)
        if raw is None:
            return Table()
        selected = table(raw)
        return index.graph.resolve_table(
            source(selected),
            owner=index.graph.owner(selected, path),
            expected_schema=section_schema(name),
        )

    technology, logical = section("technology"), section("logical")
    placement, routing = section("placement"), section("routing")
    copper, constraints = section("copper"), section("constraints")

    def keys(document: Table, collection: str, field: str, kind: str) -> dict[str, int]:
        return {
            text(row.require(field)): index.key(row, field, kind, scope)
            for row in rows(document, collection)
        }

    nets = keys(logical, "nets", "name", "board-net")
    layers = keys(technology, "layers", "name", "board-layer")
    components = keys(placement, "components", "refdes", "board-component")
    csets: dict[str, dict[str, int]] = {}
    for row in rows(constraints, "csets"):
        family, name = text(row.require("family")), text(row.require("name"))
        key = index.key(row, "name", f"board-cset-{family}", scope)
        csets.setdefault(family, {})[name] = key
    net_classes = keys(constraints, "net_classes", "name", "board-net-class")
    regions = keys(constraints, "regions", "name", "board-region")
    definitions: dict[str, int] = {}
    footprint_pins: dict[str, dict[str, int]] = {}
    padstacks: dict[str, int] = {}
    for relationship in rows(root, "padstacks"):
        owner = index.graph.owner(relationship, path)
        recipe = index.graph.resolve_table(source(relationship), owner=owner)
        key = index.key(recipe, "name", "padstack", scope)
        padstacks[text(recipe.require("name"))] = key
        if recipe.get("id") is not None:
            key = index.key(recipe, "id", "padstack-id", scope)
            padstacks[text(recipe.require("id"))] = key
        index.links(key, relationship, owner)
    for relation in rows(root, "footprints"):
        owner = index.graph.owner(relation, path)
        definition = index.graph.resolve_table(source(relation), owner=owner)
        fp_id = text(definition.require("id"))
        key = index.key(definition, "id", "board-footprint", scope)
        index.links(key, relation, owner)
        definitions[fp_id] = key
        fp_loc = index.keys[key].location
        fp_path = fp_loc.file if fp_loc is not None else owner
        fp_pins_map: dict[str, int] = {}
        domains = table(definition.require("domains"))
        if domains.get("pins") is not None:
            raw_pins = domains.require("pins")
            pins_rel = (
                raw_pins
                if isinstance(raw_pins, Table)
                else Table((("file", text(raw_pins)),))
            )
            pins_owner = index.graph.owner(pins_rel, fp_path)
            pins_doc = index.graph.resolve_table(source(pins_rel), owner=pins_owner)
            for pin_row in rows(pins_doc, "pins"):
                if (
                    pin_row.get("number") is not None
                    and pin_row.get("kind", "NUMBERED") == "NUMBERED"
                ):
                    num = text(pin_row.require("number"))
                    fp_pins_map[num] = index.key(pin_row, "number", "pin-number", fp_id)
        footprint_pins[fp_id] = fp_pins_map

    def scalar(document: Table, field: str, catalog: dict[str, int]) -> None:
        selected = document.get(field)
        if isinstance(selected, str) and selected in catalog:
            index.use(catalog[selected], document, field)

    def layer_ref(document: Table, field: str) -> None:
        selected = document.get(field)
        if not isinstance(selected, str):
            return
        if selected in layers:
            index.use(layers[selected], document, field)
        elif "/" in selected:
            class_prefix, layer_name = selected.split("/", 1)
            if layer_name in layers:
                index.use(layers[layer_name], document, field, prefix=class_prefix + "/")

    def members(document: Table, field: str, catalog: dict[str, int]) -> None:
        for ordinal, selected in enumerate(sequence(document.get(field, ()))):
            if isinstance(selected, str) and selected in catalog:
                index.use(catalog[selected], document, field, offset=ordinal)

    component_fp = {
        text(component.require("refdes")): text(component.require("footprint"))
        for component in rows(placement, "components")
    }

    def pin(document: Table, field: str, ordinal: int | None = None) -> None:
        raw = document.get(field)
        selected = sequence(raw)[ordinal] if ordinal is not None else raw
        if not isinstance(selected, str):
            return
        matches = [
            name
            for name in components
            if selected.startswith(name + ".")
            and selected[len(name) + 1 :] in footprint_pins.get(component_fp.get(name, ""), {})
        ]
        if len(matches) == 1:
            name = matches[0]
            pin_num = selected[len(name) + 1 :]
            index.use(
                components[name], document, field, offset=ordinal, suffix=selected[len(name) :]
            )
            pin_key = footprint_pins.get(component_fp.get(name, ""), {}).get(pin_num)
            if pin_key is not None:
                index.use(pin_key, document, field, offset=ordinal, prefix=name + ".")

    for component in rows(placement, "components"):
        scalar(component, "footprint", definitions)
        fp_pins_map = footprint_pins.get(text(component.require("footprint")), {})
        for override in rows(component, "pin_overrides"):
            scalar(override, "padstack", padstacks)
            scalar(override, "pin", fp_pins_map)
    for stackup in rows(technology, "stackups"):
        members(stackup, "layers", layers)
    for net in rows(logical, "nets"):
        for ordinal, _ in enumerate(sequence(net.get("pins", ()))):
            pin(net, "pins", ordinal)
        memberships = net.get("classes")
        if isinstance(memberships, Table):
            for domain in ("physical", "spacing", "electrical"):
                scalar(memberships, domain, net_classes)
        associations = net.get("csets")
        if isinstance(associations, Table):
            for family in ("physical", "spacing", "same_net", "electrical"):
                scalar(associations, family, csets.get(family, {}))
    for net_class in rows(constraints, "net_classes"):
        name, domain = text(net_class.require("name")), text(net_class.require("domain"))
        selected = net_class.get("cset")
        if not isinstance(selected, str) or not selected:
            continue
        family_options = {
            "physical": ("physical",),
            "spacing": ("spacing", "same_net"),
            "electrical": ("electrical",),
        }.get(domain, ())
        candidates = tuple(family for family in family_options if selected in csets.get(family, {}))
        if len(candidates) == 1:
            index.use(csets[candidates[0]][selected], net_class, "cset")
    class_domains = {
        text(net_class.require("name")): text(net_class.require("domain"))
        for net_class in rows(constraints, "net_classes")
    }
    pair_family_options = {
        "physical": ("physical",),
        "spacing": ("spacing", "same_net"),
        "electrical": ("electrical",),
    }
    for pair in rows(constraints, "class_pairs"):
        class_names = sequence(pair.require("classes"))
        members(pair, "classes", net_classes)
        domains = {class_domains.get(text(name), "") for name in class_names}
        if len(domains) != 1:
            continue
        (domain,) = domains
        selected = pair.get("cset")
        if not isinstance(selected, str) or not selected:
            continue
        family_options = pair_family_options.get(domain, ())
        candidates = tuple(family for family in family_options if selected in csets.get(family, {}))
        if len(candidates) == 1:
            index.use(csets[candidates[0]][selected], pair, "cset")
        scalar(pair, "region", regions)
    for pair in rows(logical, "diff_pairs"):
        scalar(pair, "positive", nets)
        scalar(pair, "negative", nets)
    for collection in ("net_groups", "match_groups", "buses", "xnets"):
        for group in rows(logical, collection):
            members(group, "nets", nets)
    for schedule in rows(logical, "schedules"):
        scalar(schedule, "net", nets)
        for ordinal, _ in enumerate(sequence(schedule.get("pins", ()))):
            pin(schedule, "pins", ordinal)
    pin_pair_defs: dict[str, tuple[str, str]] = {}
    for pair in rows(logical, "pin_pairs"):
        raw_pins = tuple(text(item) for item in sequence(pair.get("pins", ())))
        if len(raw_pins) == 2:
            pin_pair_defs[m.PinPair((raw_pins[0], raw_pins[1])).name] = (raw_pins[0], raw_pins[1])
        for ordinal, _ in enumerate(raw_pins):
            pin(pair, "pins", ordinal)
    for group in rows(logical, "match_groups"):
        for ordinal, raw_name in enumerate(sequence(group.get("pin_pairs", ()))):
            if not isinstance(raw_name, str) or raw_name not in pin_pair_defs:
                continue
            left, right = pin_pair_defs[raw_name]
            left_matches = [c for c in components if left.startswith(c + ".")]
            right_matches = [c for c in components if right.startswith(c + ".")]
            left_comp = left_matches[0] if len(left_matches) == 1 else None
            right_comp = right_matches[0] if len(right_matches) == 1 else None
            loc = index.location(group, "pin_pairs", ordinal)
            if left_comp and left_comp == right_comp:
                l_suf, r_suf = left[len(left_comp) :], right[len(left_comp) :]
                use = Use(
                    components[left_comp],
                    loc,
                    raw_name,
                    renderer=lambda new, ls=l_suf, rs=r_suf: m.PinPair(
                        (f"{new}{ls}", f"{new}{rs}")
                    ).name,
                )
                if use not in index.uses:
                    index.uses.append(use)
            else:
                if left_comp:
                    l_suf = left[len(left_comp) :]
                    use = Use(
                        components[left_comp],
                        loc,
                        raw_name,
                        renderer=lambda new, ls=l_suf, other=right: m.PinPair(
                            (f"{new}{ls}", other)
                        ).name,
                    )
                    if use not in index.uses:
                        index.uses.append(use)
                if right_comp:
                    r_suf = right[len(right_comp) :]
                    use = Use(
                        components[right_comp],
                        loc,
                        raw_name,
                        renderer=lambda new, rs=r_suf, other=left: m.PinPair(
                            (other, f"{new}{rs}")
                        ).name,
                    )
                    if use not in index.uses:
                        index.uses.append(use)
    for xnet in rows(logical, "xnets"):
        for ordinal, _ in enumerate(sequence(xnet.get("bridge_pins", ()))):
            pin(xnet, "bridge_pins", ordinal)
    for collection in ("routes", "vias"):
        for row in rows(routing, collection):
            scalar(row, "net", nets)
            for field in ("layer", "from_layer", "to_layer"):
                scalar(row, field, layers)
            scalar(row, "padstack", padstacks)
            for field in ("start_pin", "end_pin"):
                pin(row, field)
            for field in ("start_via", "end_via"):
                locator = row.get(field)
                if isinstance(locator, Table):
                    scalar(locator, "net", nets)
                    scalar(locator, "from_layer", layers)
                    scalar(locator, "to_layer", layers)
                    scalar(locator, "padstack", padstacks)
    for shape in rows(copper, "shapes"):
        scalar(shape, "net", nets)
        layer_ref(shape, "layer")
    for row in rows(constraints, "regions"):
        for rule in rows(row, "class_rules"):
            scalar(rule, "class", net_classes)
            domain = text(rule.require("domain"))
            selected = rule.get("cset")
            if not isinstance(selected, str) or not selected:
                continue
            family_options = {
                "physical": ("physical",),
                "spacing": ("spacing", "same_net"),
                "electrical": ("electrical",),
            }.get(domain, ())
            candidates = tuple(
                family for family in family_options if selected in csets.get(family, {})
            )
            if len(candidates) == 1:
                index.use(csets[candidates[0]][selected], rule, "cset")
    for cset in rows(constraints, "csets"):
        for layer_group in rows(cset, "layers"):
            members(layer_group, "names", layers)
    def bind_assignment_cset(assignment: Table) -> None:
        selected = assignment.get("set")
        if not isinstance(selected, str) or not selected:
            return
        if assignment.get("family") is not None:
            family = text(assignment.require("family")).replace("-", "_")
            if selected in csets.get(family, {}):
                index.use(csets[family][selected], assignment, "set")
        else:
            candidates = tuple(
                family for family, mapping in csets.items() if selected in mapping
            )
            if len(candidates) == 1:
                index.use(csets[candidates[0]][selected], assignment, "set")

    for collection in ("assignments", "overrides"):
        for assignment in rows(constraints, collection):
            target = table(assignment.require("target"))
            scalar(target, "net", nets)
            layer_ref(target, "layer")
            scalar(target, "component", components)
            scalar(target, "net_class", net_classes)
            scalar(target, "region", regions)
            pin(target, "pin")
            bind_assignment_cset(assignment)

    def target_uses(target: Table) -> None:
        scalar(target, "net", nets)
        layer_ref(target, "layer")
        scalar(target, "component", components)
        scalar(target, "net_class", net_classes)
        scalar(target, "region", regions)
        pin(target, "pin")

    def via_layers(locator: Table) -> None:
        scalar(locator, "from_layer", layers)
        scalar(locator, "to_layer", layers)
        scalar(locator, "padstack", padstacks)

    def drawing_layers(document: Table) -> None:
        for collection in ("geometry", "texts"):
            for row in rows(document, collection):
                layer_ref(row, "layer")

    drawing_layers(section("drawing"))
    for array in rows(routing, "via_arrays"):
        scalar(array, "net", nets)
        for locator in rows(array, "members"):
            via_layers(locator)
    for collection in ("modules", "via_structures"):
        for occurrence in rows(placement, collection):
            scalar(occurrence, "net", nets)
            for binding in rows(occurrence, "net_bindings"):
                members(binding, "nets", nets)
    for class_table in rows(constraints, "class_tables"):
        for assignment in rows(class_table, "assignments"):
            target_uses(table(assignment.require("target")))
            bind_assignment_cset(assignment)
    manufacturing = section("manufacturing")
    test_preparation = table(manufacturing.get("test_preparation", Table()))
    probes = table(test_preparation.get("probes", Table()))
    for field in ("padstack", "via"):
        scalar(probes, field, padstacks)
    for film in rows(manufacturing, "films"):
        for row in rows(film, "layers"):
            if row.get("class_name") == "ETCH":
                scalar(row, "subclass", layers)
    backdrill = table(manufacturing.get("backdrill", Table()))
    for pair in rows(backdrill, "layer_pairs"):
        for field in ("start", "to", "must_not_cut"):
            scalar(pair, field, layers)
    for override in rows(backdrill, "overrides"):
        pin(override, "pin")
        if isinstance(locator := override.get("via"), Table):
            via_layers(locator)
    for waiver in rows(manufacturing, "waivers"):
        for target in rows(waiver, "participants"):
            target_uses(target)
    properties = section("properties")
    for assignment in rows(properties, "assignments"):
        target_uses(table(assignment.require("target")))
    for group in rows(properties, "groups"):
        for target in rows(group, "members"):
            target_uses(target)
        for locator in rows(group, "vias"):
            via_layers(locator)
        for locator in rows(group, "shapes"):
            scalar(locator, "net", nets)
            scalar(locator, "layer", layers)

    # Module nets and component refdes are local namespaces. Global layer and
    # Footprint definitions remain explicitly shared with their containing Board.
    for collection in ("module_definitions", "via_structure_definitions"):
        for relationship in rows(root, collection):
            definition = index.graph.resolve_table(
                source(relationship), owner=index.graph.owner(relationship, path)
            )
            for component in rows(definition, "components"):
                scalar(component, "footprint", definitions)
            nested_routing = table(definition.get("routing", Table()))
            for route in rows(nested_routing, "routes"):
                scalar(route, "layer", layers)
                for field in ("start_via", "end_via"):
                    if isinstance(locator := route.get(field), Table):
                        via_layers(locator)
            for via in rows(nested_routing, "vias"):
                via_layers(via)
            for array in rows(nested_routing, "via_arrays"):
                for locator in rows(array, "members"):
                    via_layers(locator)
            for shape in rows(table(definition.get("copper", Table())), "shapes"):
                scalar(shape, "layer", layers)
            drawing_layers(table(definition.get("drawing", Table())))
