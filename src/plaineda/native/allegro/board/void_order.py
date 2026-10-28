"""Void membership is unordered; retain each complete native subtree for the audit."""

from dataclasses import replace

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import canonical_json
from plaineda.core.geometry import area_geometry_data
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.geometry_reader import read as geometry
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from plaineda.native.allegro.source_reader import read_units


def normalize(observed: Observation) -> Observation:
    objects = list(observed.objects)
    positions = {item.locator: index for index, item in enumerate(objects)}
    claimed: set[str] = set()
    for owner in observed.objects:
        fields = dict(owner.attributes.entries)
        if fields.get("objType") != "shape" or fields.get("voids") is None:
            continue
        holes = related(fields["voids"], observed)
        if len({hole.locator for hole in holes}) != len(holes):
            raise PlainEDAError(
                "BOARD_VOID_MEMBERSHIP_UNCLASSIFIED", "Duplicate native void membership."
            )
        if any(hole.attributes.get("parent") != Foreign(owner.locator) for hole in holes):
            raise PlainEDAError("BOARD_VOID_MEMBERSHIP_UNCLASSIFIED", "Native void parent differs.")
        ordered = sorted(
            holes,
            key=lambda hole: canonical_json(
                area_geometry_data(geometry(hole, observed, read_units(observed)))
            ),
        )
        members: dict[str, tuple[NativeObject, ...]] = {}
        for hole in holes:
            # This bounded copper route uses polygon roots and independent
            # line/arc segments. Every raw record survives the reordering.
            children = related(hole.attributes.get("segments"), observed)
            selected = (hole, *children)
            if (
                hole.attributes.get("objType") != "polygon"
                or any(child.attributes.get("objType") not in {"line", "arc"} for child in children)
                or len({item.locator for item in selected}) != len(selected)
            ):
                raise PlainEDAError(
                    "BOARD_VOID_MEMBERSHIP_UNCLASSIFIED", "Void geometry ownership is unclassified."
                )
            if any(item.locator in claimed for item in selected):
                raise PlainEDAError(
                    "BOARD_VOID_MEMBERSHIP_UNCLASSIFIED", "Void geometry has multiple owners."
                )
            if any(child.attributes.get("parent") != Foreign(hole.locator) for child in children):
                raise PlainEDAError(
                    "BOARD_VOID_MEMBERSHIP_UNCLASSIFIED", "Void segment parent differs."
                )
            claimed.update(item.locator for item in selected)
            members[hole.locator] = tuple(
                sorted(selected, key=lambda item: positions[item.locator])
            )
        slots = sorted(positions[item.locator] for group in members.values() for item in group)
        replacements = tuple(item for hole in ordered for item in members[hole.locator])
        for slot, item in zip(slots, replacements, strict=True):
            objects[slot] = item
        fields["voids"] = tuple(Foreign(hole.locator) for hole in ordered)
        objects[positions[owner.locator]] = replace(
            owner, attributes=Fields(tuple(sorted(fields.items())))
        )
    return replace(observed, objects=tuple(objects))
