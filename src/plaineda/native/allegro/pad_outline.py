"""Judge live pad paths independently of the embedded master's identity and name."""

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units
from plaineda.footprint.artwork import Arc, Circle, Geometry, Line, Path, Point
from plaineda.footprint.masters import PadMaster, translate
from plaineda.native.allegro.contacts import native_point, related
from plaineda.native.allegro.geometry_comparator import Normalization
from plaineda.native.allegro.geometry_reader import center
from plaineda.native.allegro.master_reader import registration
from plaineda.native.allegro.numbers import analytic
from plaineda.native.allegro.observation import Foreign, NativeValue, Observation
from plaineda.native.allegro.registered_geometry import verify as verify_registered


def invalid(message: str) -> PlainEDAError:
    return PlainEDAError("NATIVE_PAD_OUTLINE_INVALID", message)


def read(value: NativeValue, units: Units) -> Geometry:
    if not isinstance(value, tuple) or len(value) != 2 or value[0] != 0:
        raise invalid("A filled pad boundary requires a zero-width path.")
    rows = value[1]
    if not isinstance(rows, tuple) or len(rows) < 2:
        raise invalid("A pad boundary needs an initial point and segment records.")
    segments: list[Line | Arc] = []
    initial: Point | None = None
    previous: Point | None = None
    from decimal import localcontext

    with localcontext() as ctx:
        ctx.prec = max(ctx.prec, 200)
        for index, row in enumerate(rows):
            if (
                not isinstance(row, tuple)
                or len(row) != 4
                or row[3] != 0
                or (row[2] is not None and row[2] is not True)
            ):
                raise invalid("Invalid pad path segment data.")
            endpoint = native_point(row[0], units, extra_digits=1)
            if index == 0:
                if row[1] is not None or row[2] is not None:
                    raise invalid("A pad path's initial record cannot be an arc.")
                initial = previous = endpoint
                continue
            assert previous is not None
            if row[1] is not None:
                arc_center = center(row[1], units)
                if endpoint == previous:
                    if len(rows) != 2:
                        raise invalid("A full-circle path must have a dedicated boundary.")
                    radius = (
                        (endpoint.x - arc_center.x) ** 2 + (endpoint.y - arc_center.y) ** 2
                    ).sqrt()
                    return Circle(arc_center, analytic(radius, units))
                segments.append(Arc(previous, endpoint, arc_center, row[2] is True))
            else:
                if row[2] is not None:
                    raise invalid("A straight segment cannot have an arc orientation.")
                segments.append(Line(previous, endpoint))
            previous = endpoint
    if previous != initial:
        raise invalid("The effective pad boundary is open.")
    return Path(tuple(segments), True)


def verify(
    observed: Observation, units: Units, masters: tuple[PadMaster, ...]
) -> tuple[Normalization, ...]:
    root = observed.object(observed.root).attributes
    stacks = related(root.get("padstacks"), observed)
    locators = {
        item.locator for stack in stacks for item in related(stack.attributes.get("pads"), observed)
    }
    queries = dict(observed.inventory).get("pad_queries")
    for row in queries if isinstance(queries, tuple) else ():
        if (
            isinstance(row, tuple)
            and len(row) == 2
            and isinstance(row[0], Foreign)
            and row[0].representation in {stack.locator for stack in stacks}
            and isinstance(row[1], tuple)
        ):
            for query in row[1]:
                if isinstance(query, tuple) and len(query) == 3 and isinstance(query[2], Foreign):
                    locators.add(query[2].representation)
    pads = tuple(
        item
        for item in (observed.object(locator) for locator in sorted(locators))
        if dict(item.attributes.entries).get("figureName") in {"SHAPE", "FLASH"}
    )
    if not pads:
        return ()
    normalized: list[Normalization] = []
    by_name = {(master.kind, master.name.casefold()): master for master in masters}
    owners = {
        (str(item.attributes.get("type")), str(item.attributes.get("name")).casefold()): item
        for item in related(root.get("symdefs"), observed)
    }
    inventory = dict(observed.inventory)
    for item in pads:
        fields = dict(item.attributes.entries)
        key = (str(fields.get("figureName")), str(fields.get("name")).casefold())
        master, owner = by_name.get(key), owners.get(key)
        if master is None or owner is None:
            raise PlainEDAError("NATIVE_PAD_MASTER_MISSING", "Effective pad master is missing.")
        paths = inventory.get("pad-outline:" + item.locator)
        if not isinstance(paths, tuple) or len(paths) != len(master.artwork.entities):
            raise PlainEDAError(
                "NATIVE_PAD_OUTLINE_MISSING",
                "Effective pad boundaries are missing or differ.",
                item.locator,
            )
        origin = registration(owner, units)
        offset = native_point(fields.get("offset"), units)
        shift = Point(origin.x - offset.x, origin.y - offset.y)
        remaining = list(master.artwork.entities)
        for path in paths:
            actual = translate(read(path, units), shift)
            # Native path order and winding carry no authored entity identity.
            # Match a multiset of independently observed full boundaries.
            for index, expected in enumerate(remaining):
                try:
                    records = verify_registered(
                        expected.geometry, actual, units, item.locator, (origin, shift)
                    )
                except PlainEDAError as exc:
                    if exc.diagnostic.code != "NATIVE_GEOMETRY_MISMATCH":
                        raise
                else:
                    normalized.extend(records)
                    remaining.pop(index)
                    break
            else:
                raise PlainEDAError(
                    "NATIVE_PAD_OUTLINE_MISMATCH",
                    "Effective pad geometry differs from its master.",
                    item.locator,
                )
    return tuple(normalized)
