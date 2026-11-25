"""Acquire referenced TOP thermal FLASH definitions before excluding their artwork."""

from dataclasses import replace
from itertools import pairwise

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.geometry import Circle
from plaineda.core.values import EntityId
from plaineda.footprint.properties import Assignment, Definition
from plaineda.footprint.sources import Sources
from plaineda.native.allegro import (
    artwork_reader,
    contact_reader,
    master_reader,
    property_reader,
    source_comparator,
)
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.observation import (
    Fields,
    Foreign,
    NativeObject,
    NativeValue,
    Observation,
)
from plaineda.native.allegro.source_reader import read_units


def refuse(message: str, location: str) -> PlainEDAError:
    return PlainEDAError("BOARD_FLASH_UNCLASSIFIED", message, location)


def _unique(owner: NativeObject, field: str, observed: Observation) -> tuple[NativeObject, ...]:
    members = related(dict(owner.attributes.entries).get(field), observed)
    if len({item.locator for item in members}) != len(members):
        raise refuse("Duplicate native ownership membership.", owner.locator + "." + field)
    return members


def _closure(owners: tuple[NativeObject, ...], observed: Observation) -> frozenset[str]:
    claimed: dict[str, tuple[str, str]] = {}

    def visit(item: NativeObject, parent: str, relation: str, owner_kind: str) -> None:
        if item.locator in claimed:
            raise refuse("FLASH geometry has repeated ownership or a cycle.", item.locator)
        claimed[item.locator] = (parent, relation)
        fields = dict(item.attributes.entries)
        if fields.get("parent") != Foreign(parent):
            raise refuse("FLASH descendant ownership is not reciprocal.", item.locator)
        kind = fields.get("objType")
        allowed: set[str] = (
            {"children"}
            if relation == "symdefs"
            else {"segments", "voids"}
            if relation == "children"
            else {"segments"}
            if relation == "voids"
            else set()
        )
        if relation == "symdefs":
            symdef_kind = fields.get("type")
            if kind != "symdef" or symdef_kind not in {"FLASH", "SHAPE"}:
                raise refuse("A pad master must be a typed FLASH or SHAPE symdef.", item.locator)
            owner_kind = str(symdef_kind)
        elif (
            fields.get("layer") != "ETCH/TOP"
            or fields.get("net") is not None
            or (relation == "children" and (kind != "shape" or fields.get("fill") is not True))
            or (relation == "voids" and (kind != "polygon" or owner_kind != "FLASH"))
            or (relation == "segments" and kind not in {"line", "arc"})
        ):
            raise refuse("FLASH geometry is outside the filled TOP thermal profile.", item.locator)
        if relation == "segments" and (
            fields.get("width") != 0 or fields.get("isEtch") not in {None, False}
        ):
            raise refuse(
                "Thermal FLASH boundaries require plain zero-width segments.", item.locator
            )
        for field in ("children", "segments", "voids"):
            children = _unique(item, field, observed)
            if children and field not in allowed:
                raise refuse("FLASH geometry has an unsupported nested owner.", item.locator)
            if field in allowed:
                if field == "voids" and owner_kind == "SHAPE" and children:
                    raise refuse("SHAPE masters cannot own voids.", item.locator)
                if field != "voids" and not children:
                    raise refuse("FLASH geometry acquisition is empty.", item.locator)
                if relation == "symdefs" and owner_kind == "SHAPE" and len(children) != 1:
                    raise refuse(
                        "A SHAPE master must own exactly one filled boundary.", item.locator
                    )
                if field == "segments" and (
                    type(fields.get("nSegs")) is not int or fields["nSegs"] != len(children)
                ):
                    raise refuse("FLASH segment acquisition is incomplete.", item.locator)
                for child in children:
                    visit(child, item.locator, field, owner_kind)

    for owner in owners:
        visit(owner, observed.root, "symdefs", str(owner.attributes.get("type")))
    for item in observed.objects:
        fields = dict(item.attributes.entries)
        parent = fields.get("parent")
        if (
            isinstance(parent, Foreign)
            and parent.representation in claimed
            and item.locator not in claimed
        ):
            raise refuse("An orphan FLASH descendant was not acquired.", item.locator)
        for field in ("children", "segments", "voids"):
            for child in _unique(item, field, observed):
                if child.locator in claimed and claimed[child.locator] != (item.locator, field):
                    raise refuse("FLASH geometry has multiple native owners.", child.locator)
    return frozenset(claimed)


def resources(observed: Observation) -> tuple[master_reader.Masters, contact_reader.Recipes]:
    """Require reciprocal geometry, a used recipe reference and measured pad outlines."""
    root = observed.object(observed.root)
    native = related(dict(root.attributes.entries).get("symdefs"), observed)
    owners = tuple(
        item for item in native if dict(item.attributes.entries).get("type") in {"FLASH", "SHAPE"}
    )
    owner_locators = {owner.locator for owner in owners}
    for item in observed.objects:
        fields = dict(item.attributes.entries)
        if (
            fields.get("objType") == "symdef"
            and fields.get("type") in {"FLASH", "SHAPE"}
            and fields.get("parent") == Foreign(observed.root)
            and item.locator not in owner_locators
        ):
            raise refuse(
                "An orphan pad master symdef is missing from design symdefs.", item.locator
            )
    if not owners:
        return master_reader.Masters((), (), frozenset(), ()), contact_reader.Recipes((), ())
    _unique(root, "symdefs", observed)
    members = _closure(owners, observed)
    units = read_units(observed)
    for owner in owners:
        geometry = artwork_reader.read(observed, units, EntityId("board:thermal"), owner=owner)
        expected = artwork_reader.descendants(owner, observed) - {owner.locator}
        if geometry.members != expected:
            raise refuse("FLASH geometry was not completely decoded.", owner.locator)
        for document in geometry.documents:
            for entity in document.entities:
                contour = entity.geometry
                if not isinstance(contour, Circle) and (
                    not contour.closed
                    or not contour.segments
                    or any(left.end != right.start for left, right in pairwise(contour.segments))
                ):
                    raise refuse(
                        "Thermal FLASH boundaries must be complete closed contours.", owner.locator
                    )

    stacks = _unique(root, "padstacks", observed)
    by_name: dict[str, NativeObject] = {}
    for stack in stacks:
        fields = dict(stack.attributes.entries)
        name = fields.get("name")
        if (
            fields.get("objType") != "padstack"
            or fields.get("parent") != Foreign(observed.root)
            or not isinstance(name, str)
            or name.casefold() in by_name
        ):
            raise refuse("Board padstack ownership or name is ambiguous.", stack.locator)
        by_name[name.casefold()] = stack
    used: set[str] = set()
    for package in native:
        if dict(package.attributes.entries).get("type") != "PACKAGE":
            continue
        for pin in _unique(package, "pins", observed):
            fields = dict(pin.attributes.entries)
            name = fields.get("name")
            stack = by_name.get(name.casefold()) if isinstance(name, str) else None
            if (
                fields.get("objType") != "pin"
                or fields.get("parent") != Foreign(package.locator)
                or stack is None
                or fields.get("definition") != Foreign(stack.locator)
                or name != stack.attributes.get("name")
            ):
                raise refuse("Package pin recipe binding is not reciprocal.", pin.locator)
            used.add(stack.locator)

    inventory = dict(observed.inventory)
    if len(inventory) != len(observed.inventory):
        raise refuse("Duplicate native acquisition inventory.", observed.root)
    queries = inventory.get("pad_queries")
    if not isinstance(queries, tuple):
        raise refuse("Complete thermal recipe queries are required.", "pad_queries")
    query_pads: dict[str, tuple[NativeObject, ...]] = {}
    for row in queries:
        if (
            not isinstance(row, tuple)
            or len(row) != 2
            or not isinstance(row[0], Foreign)
            or not isinstance(row[1], tuple)
            or row[0].representation in query_pads
        ):
            raise refuse("Thermal recipe query ownership is ambiguous.", "pad_queries")
        queried_pads: list[NativeObject] = []
        for query in row[1]:
            if not isinstance(query, tuple) or len(query) != 3:
                raise refuse("A thermal recipe query is incomplete.", "pad_queries")
            if query[2] is not None:
                if not isinstance(query[2], Foreign):
                    raise refuse("A thermal recipe query has no pad owner.", "pad_queries")
                queried_pads.append(observed.object(query[2].representation))
        query_pads[row[0].representation] = tuple(queried_pads)

    selected: list[NativeObject] = []
    referenced: set[tuple[str, str]] = set()
    owner_keys = {
        (str(owner.attributes.get("type")), str(owner.attributes.get("name"))) for owner in owners
    }
    for stack in stacks:
        pads = (*_unique(stack, "pads", observed), *query_pads.get(stack.locator, ()))
        named_pads = tuple(
            pad
            for pad in pads
            if dict(pad.attributes.entries).get("figureName") in {"FLASH", "SHAPE"}
            or dict(pad.attributes.entries).get("flash") not in {None, ""}
        )
        if not named_pads or stack.locator not in used:
            continue
        for pad in pads:
            if pad.attributes.get("parent") != Foreign(stack.locator):
                raise refuse("A used thermal pad has the wrong recipe owner.", pad.locator)
        for pad in named_pads:
            fields = dict(pad.attributes.entries)
            name = fields.get("name")
            if fields.get("figureName") == "SHAPE" and fields.get("flash") in {None, ""}:
                if (
                    fields.get("objType") != "pad"
                    or fields.get("layer") != "ETCH/TOP"
                    or fields.get("type") != "REGULAR"
                    or not isinstance(name, str)
                    or ("SHAPE", name) not in owner_keys
                ):
                    raise refuse(
                        "A used TOP shape pad must resolve to its SHAPE master.", pad.locator
                    )
                referenced.add(("SHAPE", name))
            else:
                if (
                    fields.get("objType") != "pad"
                    or fields.get("figureName") != "FLASH"
                    or fields.get("layer") != "ETCH/TOP"
                    or fields.get("type") != "THERMAL"
                    or not isinstance(name, str)
                    or ("FLASH", name) not in owner_keys
                    or fields.get("flash") != name
                ):
                    raise refuse(
                        "A used TOP thermal pad must resolve to its FLASH master.", pad.locator
                    )
                referenced.add(("FLASH", name))
        selected.append(stack)
    if referenced != owner_keys:
        raise refuse("Every FLASH or SHAPE master requires a resolved used TOP recipe.", "symdefs")

    fields = dict(root.attributes.entries)
    fields.update(
        symdefs=tuple(Foreign(owner.locator) for owner in owners),
        padstacks=tuple(Foreign(stack.locator) for stack in selected),
    )
    scoped_root = replace(root, attributes=Fields(tuple(sorted(fields.items()))))
    selected_locators = {stack.locator for stack in selected}
    scoped = replace(
        observed,
        objects=tuple(
            scoped_root if item.locator == observed.root else item for item in observed.objects
        ),
        inventory=tuple(
            (
                name,
                tuple(
                    row
                    for row in queries
                    if isinstance(row, tuple)
                    and isinstance(row[0], Foreign)
                    and row[0].representation in selected_locators
                ),
            )
            if name == "pad_queries"
            else (name, value)
            for name, value in observed.inventory
        ),
    )
    masters = master_reader.read(scoped, units, EntityId("board:thermal"))
    if masters.members != members:
        raise refuse("Typed FLASH acquisition changed the validated closure.", "symdefs")
    recipes = contact_reader.read(scoped, units, EntityId("board:thermal"), masters=masters.values)
    if any(recipe.usage != "SMD" or recipe.drill.kind != "NONE" for recipe in recipes.padstacks):
        raise refuse("Thermal FLASH is characterized only on TOP SMD recipes.", "padstacks")
    return masters, recipes


def read(observed: Observation) -> master_reader.Masters:
    """Return only the FLASH closure whose complete used recipes have been verified."""
    return resources(observed)[0]


def recipe_observation(observed: Observation, names: tuple[str, ...]) -> Observation:
    """Select complete Board recipes without changing their units or native pad views."""
    root = observed.object(observed.root)
    stacks = _unique(root, "padstacks", observed)
    selected: list[NativeObject] = []
    seen: set[str] = set()
    for stack in stacks:
        fields = dict(stack.attributes.entries)
        name = fields.get("name")
        if (
            fields.get("objType") != "padstack"
            or fields.get("parent") != Foreign(observed.root)
            or not isinstance(name, str)
            or name.casefold() in seen
        ):
            raise refuse("Board recipe membership or name is ambiguous.", stack.locator)
        seen.add(name.casefold())
        if name in names:
            selected.append(stack)
    if len(set(names)) != len(names) or {stack.attributes.get("name") for stack in selected} != set(
        names
    ):
        raise refuse("A used package recipe is missing or has different spelling.", "padstacks")
    selected_locators = {stack.locator for stack in selected}
    inventory = dict(observed.inventory)
    queries = inventory.get("pad_queries")
    if len(inventory) != len(observed.inventory) or not isinstance(queries, tuple):
        raise refuse("Complete unique recipe queries are required.", "pad_queries")
    selected_rows: list[tuple[Foreign, tuple[NativeValue, ...]]] = []
    queried: set[str] = set()
    for row in queries:
        if (
            not isinstance(row, tuple)
            or len(row) != 2
            or not isinstance(row[0], Foreign)
            or not isinstance(row[1], tuple)
            or row[0].representation in queried
        ):
            raise refuse("Recipe query membership is ambiguous.", "pad_queries")
        queried.add(row[0].representation)
        if row[0].representation in selected_locators:
            selected_rows.append((row[0], row[1]))
    if not selected_locators <= queried:
        raise refuse("A used recipe has no complete query acquisition.", "pad_queries")
    fields = dict(root.attributes.entries)
    fields["padstacks"] = tuple(Foreign(stack.locator) for stack in selected)
    scoped_root = replace(root, attributes=Fields(tuple(sorted(fields.items()))))
    return replace(
        observed,
        objects=tuple(
            scoped_root if item.locator == observed.root else item for item in observed.objects
        ),
        inventory=tuple(
            (name, tuple(selected_rows)) if name == "pad_queries" else (name, value)
            for name, value in observed.inventory
        ),
    )


def master_properties(
    observed: Observation, masters: master_reader.Masters
) -> property_reader.Properties:
    """Decode only acquired master owners and require shared dictionary classification."""
    if not masters.values:
        return property_reader.Properties((), (), ())
    root = replace(observed.object(observed.root), properties=None)
    scoped = replace(
        observed,
        objects=(root, *(item for item in observed.objects if item.locator in masters.members)),
    )
    locators = tuple(
        (identity, locator)
        for identity, locator in masters.locators
        if scoped.object(locator).properties is not None
    )
    return property_reader.read(
        scoped, read_units(observed), locators, master_owned=masters.registrations
    )


def master_sources(observed: Observation, masters: master_reader.Masters) -> Sources:
    """Keep master artwork and owner properties in the existing Footprint source model."""
    units = read_units(observed)
    properties = master_properties(observed, masters)
    values = masters.values
    if any(entity.properties.entries for master in values for entity in master.artwork.entities):
        routed = property_reader.route_artwork(
            properties, tuple(master.artwork for master in values)
        )
        properties = routed.properties
        values = tuple(
            replace(master, artwork=artwork)
            for master, artwork in zip(values, routed.artworks, strict=True)
        )
    targets = {master.id.value: master.source_key for master in values}
    assignments = tuple(
        replace(assignment, target=targets.get(assignment.target, assignment.target))
        for assignment in properties.assignments
    )
    names = {
        name.casefold()
        for master in values
        for entity in master.artwork.entities
        for name, _ in entity.properties.entries
    }
    names.update(assignment.property.casefold() for assignment in assignments)
    sources = Sources.empty(EntityId("board:thermal"), "Board thermal masters", units)
    return replace(
        sources,
        design=sources.design.with_field(
            "extents", Table(tuple((field, 0) for field in ("max_x", "max_y", "min_x", "min_y")))
        ),
        masters=values,
        definitions=tuple(item for item in properties.definitions if item.name.casefold() in names),
        assignments=assignments,
    )


def incidental_library_paths(observed: Observation) -> frozenset[str]:
    """Classify FLASH load origins only after the shared read-only dictionary proof."""
    masters = read(observed)
    properties = master_properties(observed, masters)
    targets = {
        item.target
        for item in properties.classified
        if item.property == "LIBRARY_PATH" and item.reason == "native-library-origin"
    }
    identities = {master.id for master in masters.values}
    return frozenset(
        locator
        for identity, locator in masters.locators
        if identity in identities and identity.value in targets
    )


def incidental_save_versions(observed: Observation) -> frozenset[str]:
    """Prove save counters on reciprocal typed owners without reclassifying package geometry."""
    candidates = tuple(
        item
        for item in observed.objects
        if dict(item.attributes.entries).get("objType") == "symdef"
        and dict(item.attributes.entries).get("type") in {"PACKAGE", "FLASH", "SHAPE"}
        and isinstance(item.properties, tuple)
        and any(
            isinstance(row, tuple) and len(row) == 2 and row[0] == "VERSION_ID"
            for row in item.properties
        )
    )
    if not candidates:
        return frozenset()
    root = observed.object(observed.root)
    if root.attributes.get("objType") != "design":
        raise refuse("Save metadata requires a native Board design owner.", observed.root)
    native = _unique(root, "symdefs", observed)
    registered = {item.locator for item in native}
    candidates = tuple(item for item in candidates if item.locator in registered)
    if not candidates:
        return frozenset()
    masters = (
        read(observed)
        if any(item.attributes.get("type") in {"FLASH", "SHAPE"} for item in candidates)
        else None
    )
    identities: set[EntityId] = (
        {item.id for item in masters.values} if masters is not None else set()
    )
    master_locators: set[str] = (
        {locator for identity, locator in masters.locators if identity in identities}
        if masters is not None
        else set()
    )
    names: set[tuple[str, str]] = set()
    for item in native:
        fields = dict(item.attributes.entries)
        if fields.get("type") not in {"PACKAGE", "FLASH", "SHAPE"}:
            continue
        name, kind = fields.get("name"), fields.get("type")
        if (
            fields.get("objType") != "symdef"
            or not isinstance(name, str)
            or not name
            or (str(kind), name.casefold()) in names
        ):
            raise refuse("Native metadata owner names are ambiguous.", item.locator)
        names.add((str(kind), name.casefold()))
    for item in candidates:
        if item.attributes.get("parent") != Foreign(observed.root):
            raise refuse("Save metadata symdef ownership is not reciprocal.", item.locator)
        if (
            item.attributes.get("type") in {"FLASH", "SHAPE"}
            and item.locator not in master_locators
        ):
            raise refuse("Save metadata has no acquired FLASH owner.", item.locator)
    scoped = replace(
        observed,
        objects=(
            replace(root, properties=None),
            *(
                replace(
                    item,
                    properties=tuple(
                        row
                        for row in item.properties
                        if isinstance(row, tuple) and len(row) == 2 and row[0] == "VERSION_ID"
                    ),
                )
                for item in candidates
                if isinstance(item.properties, tuple)
            ),
        ),
    )
    locators = tuple(
        (
            EntityId(
                f"master:{str(item.attributes.get('type')).casefold()}:"
                f"{str(item.attributes.get('name')).casefold()}"
            ),
            item.locator,
        )
        for item in candidates
    )
    properties = property_reader.read(scoped, read_units(observed), locators)
    targets = {
        item.target
        for item in properties.classified
        if item.property == "VERSION_ID" and item.reason == "native-save-version"
    }
    return frozenset(locator for identity, locator in locators if identity.value in targets)


def recipe_documents(recipes: contact_reader.Recipes) -> tuple[Table, ...]:
    """Compare complete named recipes as a multiset without dropping duplicate entries."""
    return tuple(
        recipe.document(compact=False)
        for recipe in sorted(recipes.padstacks, key=lambda item: (item.name.casefold(), item.name))
    )


def compare(expected: Observation, actual: Observation) -> None:
    """Independently compare registered master artwork, owner properties and thermal recipes."""
    expected_masters, expected_recipes = resources(expected)
    actual_masters, actual_recipes = resources(actual)
    if read_units(expected) != read_units(actual) or sorted(
        expected_masters.frames, key=lambda item: item[0].value
    ) != sorted(actual_masters.frames, key=lambda item: item[0].value):
        raise refuse("FLASH registration or native units changed.", "symdefs")
    source, observed = (
        master_sources(expected, expected_masters),
        master_sources(actual, actual_masters),
    )
    source_comparator.masters(source.masters, observed.masters, actual_masters.frames)

    def property_memberships(
        value: Sources,
    ) -> tuple[tuple[Definition, ...], tuple[Assignment, ...]]:
        return (
            tuple(sorted(value.definitions, key=lambda item: (item.name.casefold(), item.name))),
            tuple(
                sorted(
                    value.assignments,
                    key=lambda item: (item.target, item.property.casefold(), item.property),
                )
            ),
        )

    if property_memberships(source) != property_memberships(observed):
        raise refuse("FLASH owned property semantics changed.", "symdefs.properties")
    if recipe_documents(expected_recipes) != recipe_documents(actual_recipes):
        raise refuse(
            "Complete used thermal recipes changed, including independent offsets.", "padstacks"
        )
