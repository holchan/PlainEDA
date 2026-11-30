"""Build owned void boundaries and judge their final persisted parent relations."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from decimal import Decimal

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units
from plaineda.footprint.artwork import Artwork, Circle, Entity, Kind, Path
from plaineda.native.allegro.artwork_runtime import handle as artwork_handle
from plaineda.native.allegro.circle_points import anchor
from plaineda.native.allegro.contacts import coordinate, related
from plaineda.native.allegro.numbers import analytic_literal, analytic_point
from plaineda.native.allegro.observation import NativeObject, Observation
from plaineda.native.allegro.skill import string


def requires_shape_kind(owner: Entity, entities: tuple[Entity, ...]) -> bool:
    """Identify the characterized rectangle/void pair that loses rectangle identity."""
    return (
        owner.kind is Kind.RECTANGLE
        and owner.filled
        and owner.layer == "ETCH/TOP"
        and any(
            child.kind is Kind.VOID and child.owner is owner and isinstance(child.geometry, Circle)
            for child in entities
        )
    )


def circle_path(circle: Circle, width: Decimal, units: Units) -> list[str]:
    location = (
        f"(list {analytic_point(circle.center, units)} {analytic_literal(circle.radius, units)})"
    )
    edge = coordinate(width, units)
    if "." not in edge:
        edge += ".0"
    endpoint = anchor(circle, units)
    if endpoint is not None:
        position = f"(list {coordinate(endpoint.x, units)} {coordinate(endpoint.y, units)})"
        return [
            f"(setq pedaPath (axlPathStart (list {position}) {edge}))",
            '(unless pedaPath (error "CIRCLE_PATH_FAILED"))',
            f"(unless (axlPathArcCenter pedaPath nil {position} nil "
            f'{analytic_point(circle.center, units)}) (error "CIRCLE_PATH_FAILED"))',
        ]
    return [
        f"(setq pedaPath (axlPathStartCircle {location} {edge}))",
        '(unless pedaPath (error "CIRCLE_PATH_FAILED"))',
    ]


def plan(
    entities: tuple[Entity, ...],
    units: Units,
    path_plan: Callable[[Path, Decimal, Units], list[str]],
) -> list[str]:
    entities = Artwork("native", units, entities).entities
    groups: dict[str, list[Entity]] = defaultdict(list)
    owners: dict[str, Entity] = {}
    for entity in entities:
        if entity.kind is Kind.VOID:
            parent = entity.owner
            if (
                parent is None
                or not any(parent is candidate for candidate in entities)
                or parent.kind not in {Kind.SHAPE, Kind.RECTANGLE}
            ):
                raise PlainEDAError("INVALID_VOID_PARENT", "A native void needs a shape parent.")
            if entity.layer != parent.layer or entity.net != parent.net or entity.filled:
                raise PlainEDAError(
                    "INVALID_VOID_STATE", "A void shares its parent's layer and net, without fill."
                )
            key = artwork_handle(parent)
            owners[key] = parent
            groups[key].append(entity)
    lines: list[str] = []
    for identity, holes in groups.items():
        parent = owners[identity]
        lines.extend(
            (
                f"(setq pedaShape (arrayref pedaEntities {string(identity)}))",
                f'(unless (axlOK2Void {string(parent.layer)}) (error "VOID_LAYER_UNSUPPORTED"))',
                "(setq pedaShape (axlDBOpenShape pedaShape nil nil))",
                '(unless pedaShape (error "SHAPE_OPEN_FAILED"))',
                "(setq pedaCreatedVoids nil)",
            )
        )
        for hole in holes:
            geometry = hole.geometry
            if isinstance(geometry, Circle):
                if anchor(geometry, units) is not None:
                    lines.extend(circle_path(geometry, hole.width, units))
                    operation = "axlDBCreateVoid pedaShape pedaPath"
                else:
                    location = (
                        f"(list {analytic_point(geometry.center, units)} "
                        f"{analytic_literal(geometry.radius, units)})"
                    )
                    operation = (
                        f"axlDBCreateVoidCircle pedaShape {location} "
                        f"{coordinate(hole.width, units)}"
                    )
            else:
                lines.extend(path_plan(geometry, hole.width, units))
                operation = "axlDBCreateVoid pedaShape pedaPath"
            lines.extend(
                (
                    f"(setq pedaVoid ({operation}))",
                    '(unless pedaVoid (error "VOID_CREATION_FAILED"))',
                    f"(setq pedaCreatedVoids (cons (list {string(artwork_handle(hole))} pedaVoid) "
                    "pedaCreatedVoids))",
                )
            )
        lines.extend(
            (
                f"(setq pedaResult (axlDBCreateCloseShape pedaShape "
                f"{'t' if parent.kind is Kind.SHAPE else 'nil'}))",
                '(unless pedaResult (error "SHAPE_CLOSE_FAILED"))',
                "(setq pedaShape (car pedaResult))",
            )
        )
        lines.extend(
            (
                f"(setarray pedaEntities {string(identity)} pedaShape)",
                "(foreach record pedaCreatedVoids",
                " (unless (member (cadr record) pedaShape->voids) "
                '(error "VOID_IDENTITY_LOST_ON_CLOSE"))',
            )
        )
        lines.append(" (setarray pedaEntities (car record) (cadr record)))")
    return lines


def verify(
    entities: tuple[Entity, ...],
    observed: Observation,
    identified: dict[str, NativeObject],
) -> None:
    entities = Artwork("native", Units("mm", 0), entities).entities

    def native_owner(entity: Entity) -> NativeObject | None:
        value = identified.get(artwork_handle(entity))
        if value is None and entity.id is not None:
            value = identified.get(entity.id.value)
        return value

    expected: dict[str, set[str]] = defaultdict(set)
    for entity in entities:
        if entity.kind is Kind.VOID:
            native = native_owner(entity)
            if native is None:
                raise PlainEDAError(
                    "NATIVE_VOID_MISMATCH", "A void has no independently observed native owner."
                )
            parent = entity.owner
            if parent is None:
                raise PlainEDAError("NATIVE_VOID_MISMATCH", "A void has no semantic owner.")
            expected[artwork_handle(parent)].add(native.locator)
            if native.attributes.get("objType") != "polygon":
                raise PlainEDAError("NATIVE_VOID_MISMATCH", "Void primitive changed.", entity.layer)
    for entity in entities:
        if entity.kind not in {Kind.SHAPE, Kind.RECTANGLE}:
            continue
        key = artwork_handle(entity)
        native = native_owner(entity)
        if native is None:
            raise PlainEDAError(
                "NATIVE_VOID_MISMATCH", "A shape with voids has no observed native owner."
            )
        actual = related(dict(native.attributes.entries).get("voids"), observed)
        if len(actual) != len(expected[key]) or {item.locator for item in actual} != expected[key]:
            raise PlainEDAError(
                "NATIVE_VOID_MISMATCH", "Persisted shape void membership differs.", entity.layer
            )
