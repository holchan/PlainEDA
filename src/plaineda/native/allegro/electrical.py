"""Named Footprint logical nets and independently closed native branch membership."""

from dataclasses import dataclass

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId
from plaineda.footprint.electrical import Electrical, Net, Relation
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.observation import Foreign, NativeObject, Observation
from plaineda.native.allegro.skill import string

NET_FIELDS = frozenset(
    {
        "branches",
        "isBundled",
        "nBranches",
        "name",
        "objType",
        "parentGroups",
        "pinpair",
        "prop",
        "ratT",
        "ratsnest",
        "ratsnestOn",
        "readOnly",
        "rpd",
        "scheduleLocked",
        "unconnected",
        "unplaced",
        "xnet",
    }
)


@dataclass(frozen=True)
class Decoded:
    state: Electrical
    locators: tuple[tuple[EntityId, str], ...]
    members: tuple[tuple[EntityId, tuple[EntityId, ...]], ...]


def inventory(observed: Observation) -> tuple[NativeObject, ...]:
    """Bind the root named-net inventory to every acquired named-net object."""
    fields = dict(observed.object(observed.root).attributes.entries)
    members = related(fields.get("nets"), observed)
    if len({item.locator for item in members}) != len(members) or any(
        item.attributes.get("objType") != "net" for item in members
    ):
        raise PlainEDAError("NATIVE_NET_INVENTORY_MISMATCH", "Invalid root net inventory.")
    named = {
        item.locator
        for item in observed.objects
        if dict(item.attributes.entries).get("objType") == "net"
        and isinstance(dict(item.attributes.entries).get("name"), str)
        and dict(item.attributes.entries).get("name") != ""
    }
    indexed = {
        item.locator
        for item in members
        if isinstance(dict(item.attributes.entries).get("name"), str)
        and dict(item.attributes.entries).get("name") != ""
    }
    if named != indexed:
        raise PlainEDAError(
            "NATIVE_NET_INVENTORY_MISMATCH", "Root named-net acquisition is incomplete."
        )
    return members


def duplicate_xnet_index(observed: Observation) -> bool:
    """The characterized symbol profile exposes ordinary nets again as self xnets."""
    fields = dict(observed.object(observed.root).attributes.entries)
    try:
        inventory(observed)
    except PlainEDAError:
        return False
    root_nets, xnets = fields.get("nets"), fields.get("xnet")
    if not isinstance(root_nets, tuple) or root_nets != xnets:
        return False
    if any(not isinstance(value, Foreign) for value in root_nets) or len(set(root_nets)) != len(
        root_nets
    ):
        return False
    return all(
        observed.object(value.representation).attributes.get("objType") == "net"
        and observed.object(value.representation).attributes.get("xnet") == value
        for value in root_nets
        if isinstance(value, Foreign)
    )


def plan(state: Electrical) -> tuple[str, ...]:
    result: list[str] = []
    for net in state.nets:
        result.extend(
            (
                f"(setq pedaNet (axlDBCreateNet {string(net.name)}))",
                '(unless pedaNet (error "NET_CREATE_FAILED"))',
            )
        )
        # This construction table is session-local and still resolves build-time
        # references; it is not serialized into the native design.
        result.append(f"(setarray pedaEntities {string(net.id.value)} pedaNet)")
    return tuple(result)


def assignments_plan(state: Electrical) -> tuple[str, ...]:
    if state.relations:
        raise PlainEDAError(
            "NATIVE_CAPABILITY_UNAVAILABLE",
            "Allegro 25.1 S010 symbol pins do not retain a logical net assignment "
            "through axlDBAssignNet.",
            state.relations[0].id.value,
        )
    return ()


def read(observed: Observation, locators: tuple[tuple[EntityId, str], ...]) -> Decoded:
    inventory(observed)
    owners = {locator: identity for identity, locator in locators}
    nets: list[Net] = []
    relations: list[Relation] = []
    native_locators: list[tuple[EntityId, str]] = []
    memberships: list[tuple[EntityId, tuple[EntityId, ...]]] = []
    seen_members: set[str] = set()
    for item in observed.objects:
        data = dict(item.attributes.entries)
        if data.get("objType") != "net" or data.get("name") == "":
            continue
        name = data.get("name")
        if (
            not isinstance(name, str)
            or frozenset(data) != NET_FIELDS
            or data.get("readOnly") is not True
            or data.get("xnet") != Foreign(item.locator)
            or data.get("ratsnestOn") is not True
            or data.get("unconnected") != 0
            or data.get("unplaced") != 0
            or any(
                data.get(key) is not None
                for key in (
                    "isBundled",
                    "parentGroups",
                    "pinpair",
                    "ratT",
                    "ratsnest",
                    "rpd",
                    "scheduleLocked",
                )
            )
        ):
            raise PlainEDAError(
                "NATIVE_NET_UNCLASSIFIED",
                "A named Footprint net has unmodeled persistent state.",
                item.locator,
            )
        # Names are the native key for named nets. A legacy private identity
        # property is optional historical state and must not leak into a new
        # canonical source when the net name already identifies the owner.
        identity = EntityId("net:" + name)
        nets.append(Net(identity, name))
        native_locators.append((identity, item.locator))
        members: list[EntityId] = []
        pins: list[EntityId] = []
        branches = related(data.get("branches"), observed)
        if (
            type(data.get("nBranches")) is not int
            or data.get("nBranches") != len(branches)
            or len({branch.locator for branch in branches}) != len(branches)
        ):
            raise PlainEDAError(
                "NATIVE_NET_MEMBERSHIP_MISMATCH", "Named net branch membership differs."
            )
        for branch in branches:
            fields = dict(branch.attributes.entries)
            if (
                set(fields) != {"children", "net", "objType", "parent", "prop"}
                or fields.get("net") != Foreign(item.locator)
                or fields.get("objType") != "branch"
                or fields.get("parent") is not None
                or fields.get("prop") is not None
                or branch.properties is not None
            ):
                raise PlainEDAError(
                    "NATIVE_BRANCH_UNCLASSIFIED", "A Footprint branch has unmodeled authored state."
                )
            children = related(fields.get("children"), observed)
            if not children or len({child.locator for child in children}) != len(children):
                raise PlainEDAError(
                    "NATIVE_NET_MEMBERSHIP_MISMATCH", "A named net branch has invalid members."
                )
            for child in children:
                native = dict(child.attributes.entries)
                kind = native.get("objType")
                if (
                    child.locator not in owners
                    or child.locator in seen_members
                    or native.get("net") != Foreign(item.locator)
                    or native.get("branch") != Foreign(branch.locator)
                    or kind not in {"pin", "path", "shape", "via"}
                    or kind == "path"
                    and native.get("isEtch") is not True
                    or kind == "shape"
                    and (
                        native.get("fill") is not True
                        or not str(native.get("layer")).startswith("ETCH/")
                    )
                ):
                    raise PlainEDAError(
                        "NATIVE_NET_MEMBERSHIP_MISMATCH",
                        "Named membership lacks reciprocal typed object ownership.",
                        child.locator,
                    )
                seen_members.add(child.locator)
                members.append(owners[child.locator])
                if kind == "pin":
                    pins.append(owners[child.locator])
        memberships.append((identity, tuple(sorted(members))))
        if pins:
            relations.append(
                Relation(
                    EntityId(identity.value + ":pins"),
                    "NET_MEMBERS",
                    tuple(pins),
                    identity,
                )
            )
    named_locators = {locator for _, locator in native_locators}
    linked_owners = {
        locator
        for locator in owners
        if dict(observed.object(locator).attributes.entries).get("net")
        in {Foreign(value) for value in named_locators}
        and dict(observed.object(locator).attributes.entries).get("objType")
        in {"pin", "path", "shape", "via"}
    }
    if linked_owners != seen_members:
        raise PlainEDAError(
            "NATIVE_NET_MEMBERSHIP_MISMATCH", "Named net ownership is not reciprocal."
        )
    return Decoded(
        Electrical(tuple(nets), tuple(relations)), tuple(native_locators), tuple(memberships)
    )


def verify(
    state: Electrical,
    observed: Observation,
    locators: tuple[tuple[EntityId, str], ...],
    artwork_members: tuple[tuple[str, EntityId], ...],
) -> Decoded:
    actual = read(observed, locators)
    expected_nets = {net.name: net for net in state.nets}
    actual_nets = {net.name: net for net in actual.state.nets}
    expected_net_names = {net.id: net.name for net in state.nets}
    actual_net_names = {net.id: net.name for net in actual.state.nets}
    expected_relations = {
        (expected_net_names[relation.net], relation.kind, relation.members)
        for relation in state.relations
    }
    actual_relations = {
        (actual_net_names[relation.net], relation.kind, relation.members)
        for relation in actual.state.relations
    }
    if set(expected_nets) != set(actual_nets) or expected_relations != actual_relations:
        raise PlainEDAError("NATIVE_ELECTRICAL_MISMATCH", "Reopened logical net state differs.")
    declared: dict[str, set[EntityId]] = {net.name: set() for net in state.nets}
    for name, identity in artwork_members:
        if name not in declared:
            raise PlainEDAError("NATIVE_ELECTRICAL_MISMATCH", "An artwork net is undeclared.", name)
        declared[name].add(identity)
    for relation in state.relations:
        declared[expected_net_names[relation.net]].update(relation.members)
    actual_declared = {
        actual_net_names[net]: tuple(sorted(members)) for net, members in actual.members
    }
    if actual_declared != {name: tuple(sorted(members)) for name, members in declared.items()}:
        raise PlainEDAError(
            "NATIVE_ELECTRICAL_MISMATCH", "Reopened complete net object membership differs."
        )
    return actual
