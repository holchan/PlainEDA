"""Validate native pin connections that carry no named electrical assignment."""

from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.observation import Foreign, NativeObject, Observation


def verify_pin(pin: NativeObject, observed: Observation) -> None:
    fields = dict(pin.attributes.entries)
    reference = fields.get("net")

    def refuse(message: str) -> None:
        raise PlainEDAError("NATIVE_PIN_CONNECTIVITY_MISMATCH", message, pin.locator)

    if reference is None:
        branch = fields.get("branch")
        if branch is None:
            return
        if not isinstance(branch, Foreign):
            refuse("Invalid pin branch.")
        assert isinstance(branch, Foreign)
        verify_branches(pin, observed, None, (observed.object(branch.representation),))
        return
    if not isinstance(reference, Foreign):
        refuse("Invalid pin net reference.")
    assert isinstance(reference, Foreign)
    net = observed.object(reference.representation)
    data = dict(net.attributes.entries)
    if (
        set(data)
        != {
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
        or data.get("objType") != "net"
        or data.get("name") != ""
        or data.get("readOnly") is not True
        or net.properties is not None
        or data.get("xnet") != reference
        or data.get("ratsnestOn") is not True
        or data.get("unconnected") != 0
        or data.get("unplaced") != 0
        or any(
            data.get(name) is not None
            for name in (
                "isBundled",
                "parentGroups",
                "pinpair",
                "prop",
                "ratT",
                "ratsnest",
                "rpd",
                "scheduleLocked",
            )
        )
    ):
        refuse("The pin has an assigned or unclassified electrical net.")
    branches = related(data.get("branches"), observed)
    if (
        type(data.get("nBranches")) is not int
        or data.get("nBranches") != len(branches)
        or not branches
        or len({branch.locator for branch in branches}) != len(branches)
        or fields.get("branch") not in {Foreign(branch.locator) for branch in branches}
    ):
        refuse("Pin branch membership differs.")
    verify_branches(pin, observed, reference, branches)


def verify_branches(
    pin: NativeObject,
    observed: Observation,
    reference: Foreign | None,
    branches: tuple[NativeObject, ...],
) -> None:
    def refuse(message: str) -> None:
        raise PlainEDAError("NATIVE_PIN_CONNECTIVITY_MISMATCH", message, pin.locator)

    fields = dict(pin.attributes.entries)
    occurrences = 0
    for branch in branches:
        values = dict(branch.attributes.entries)
        if (
            set(values) != {"children", "net", "objType", "parent", "prop"}
            or values.get("objType") != "branch"
            or values.get("net") != reference
            or values.get("parent") is not None
            or values.get("prop") is not None
            or branch.properties is not None
        ):
            refuse("An unassigned pin branch has unclassified state.")
        children = related(values.get("children"), observed)
        if not children or len({item.locator for item in children}) != len(children):
            refuse("Pin branch children differ.")
        for child in children:
            child_fields = dict(child.attributes.entries)
            kind = child_fields.get("objType")
            if (
                kind not in {"pin", "path", "shape", "via"}
                or child_fields.get("net") != reference
                or child_fields.get("branch") != Foreign(branch.locator)
                or (kind == "path" and child_fields.get("isEtch") is not True)
                or (
                    kind == "shape"
                    and (
                        child_fields.get("fill") is not True
                        or not isinstance(child_fields.get("layer"), str)
                        or not str(child_fields.get("layer")).startswith("ETCH/")
                    )
                )
            ):
                refuse("An unassigned pin branch contains unsupported members.")
            if child.locator == pin.locator:
                if fields.get("branch") != Foreign(branch.locator):
                    refuse("A pin belongs to the wrong branch.")
                occurrences += 1
    if occurrences != 1:
        refuse("The pin is not uniquely owned by its branch.")
