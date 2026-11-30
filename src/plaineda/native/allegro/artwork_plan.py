"""Compile shared artwork for packages and named pad masters."""

from decimal import Decimal
from pathlib import Path as FilePath

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units, decimal_text
from plaineda.footprint.artwork import Arc, Artwork, Circle, Cubic, Entity, Kind, Line, Path, Point
from plaineda.native.allegro import arc_construction, curves, voids
from plaineda.native.allegro.artwork_runtime import handle as artwork_handle
from plaineda.native.allegro.numbers import analytic_literal, analytic_point
from plaineda.native.allegro.skill import string


def unsupported(message: str, location: str = "") -> PlainEDAError:
    return PlainEDAError(
        "NATIVE_CAPABILITY_UNAVAILABLE",
        message,
        location,
        "Keep the canonical source; this capability needs its native implementation.",
    )


def occurrence_description(entity: Entity) -> str:
    """Use observable context for diagnostics without inventing occurrence identity."""
    return f"{entity.kind.value} on {entity.layer}"


def _coordinate(value: Decimal, units: Units) -> str:
    from decimal import localcontext

    with localcontext() as ctx:
        ctx.prec = max(ctx.prec, 200)
        off_grid = value != value.quantize(units.quantum)
    if off_grid:
        raise PlainEDAError(
            "OFF_NATIVE_GRID",
            "A coordinate or width is outside the selected grid.",
            decimal_text(value),
            "Change the value or select sufficient accuracy.",
        )
    return decimal_text(value)


def point(point: Point, units: Units) -> str:
    return f"(list {_coordinate(point.x, units)} {_coordinate(point.y, units)})"


def path_program(
    geometry: Path,
    width: Decimal,
    units: Units,
    segment_widths: tuple[Decimal, ...] = (),
    origin: str | None = None,
    arc_inputs: str | None = None,
) -> list[str]:
    def location(value: Point, *, analytic: bool = False) -> str:
        if origin is None:
            return analytic_point(value, units) if analytic else point(value, units)
        encoded = analytic_literal if analytic else _coordinate
        return (
            f"(list (difference {encoded(value.x, units)} (car {origin})) "
            f"(difference {encoded(value.y, units)} (cadr {origin})))"
        )

    start = location(geometry.segments[0].start)
    lines = [
        f"(setq pedaPath (axlPathStart (list {start}) {_coordinate(width, units)}))",
        '(unless pedaPath (error "PATH_START_FAILED"))',
    ]
    for index, segment in enumerate(geometry.segments):
        end = location(segment.end)
        if isinstance(segment, Cubic):
            raise unsupported(
                "Freeform native compilation needs an explicit verified error budget."
            )
        edge = "nil"
        if segment_widths:
            edge = _coordinate(segment_widths[index], units)
            if "." not in edge:
                edge += ".0"
        if isinstance(segment, Arc):
            start_r2 = (segment.start.x - segment.center.x) ** 2 + (
                segment.start.y - segment.center.y
            ) ** 2
            end_r2 = (segment.end.x - segment.center.x) ** 2 + (
                segment.end.y - segment.center.y
            ) ** 2
            if start_r2 != end_r2:
                raise unsupported(
                    "Native circular arcs require equal start and end radii around center."
                )
            center = (
                f"(arrayref {arc_inputs} {index})"
                if arc_inputs is not None
                else location(segment.center, analytic=True)
            )
            clockwise = "t" if segment.clockwise else "nil"
            operation = f"axlPathArcCenter pedaPath {edge} {end} {clockwise} {center}"
        else:
            operation = f"axlPathLine pedaPath {edge} {end}"
        lines.append(f'(unless ({operation}) (error "PATH_SEGMENT_FAILED"))')
    return lines


def plan(
    artworks: tuple[tuple[FilePath, Artwork], ...],
    units: Units,
    curve_tolerance: Decimal | None = None,
) -> list[str]:
    for path, artwork in artworks:
        # Nested voids occupy model rows but do not consume authored owner rows;
        # legacy flat voids retain their parent string and do consume a row.
        # Check before lowering so the diagnostic addresses the supplied kind.
        row = 0
        for entity in artwork.entities:
            if voids.requires_shape_kind(entity, artwork.entities):
                raise PlainEDAError(
                    "NATIVE_CAPABILITY_UNAVAILABLE",
                    "Allegro persists this filled ETCH/TOP RECTANGLE with a circular "
                    "void as SHAPE, losing the authored rectangle kind.",
                    f"{path}:entities[{row}].kind",
                    'Author kind = "SHAPE" for this four-edge filled region to retain its void.',
                )
            if entity.owner is None or entity.parent:
                row += 1
    native_artworks = tuple(
        (path, curves.lower_artwork(artwork, units, curve_tolerance)) for path, artwork in artworks
    )
    entities = tuple(entity for _, art in native_artworks for entity in art.entities)
    for (_, artwork), (_, native_artwork) in zip(artworks, native_artworks, strict=True):
        for source, entity in zip(artwork.entities, native_artwork.entities, strict=True):
            has_cubic = isinstance(source.geometry, Path) and any(
                isinstance(segment, Cubic) for segment in source.geometry.segments
            )
            if not has_cubic and curves.lower(source, units, curve_tolerance) is not source:
                raise unsupported(
                    "Exact path semantics have no lossless writer in this Allegro profile.",
                    occurrence_description(source),
                )
            if (
                has_cubic
                and isinstance(entity.geometry, Path)
                and any(isinstance(segment, Cubic) for segment in entity.geometry.segments)
            ):
                raise unsupported(
                    "A freeform curve did not compile to native primitives.",
                    occurrence_description(source),
                )
        for entity in native_artwork.entities:
            if (
                entity.kind is Kind.LINE
                and isinstance(entity.geometry, Path)
                and len(entity.geometry.segments) == 1
                and isinstance(entity.geometry.segments[0], Arc)
            ):
                raise unsupported(
                    "A single-arc path must use ARC semantics to match its native owner.",
                    occurrence_description(entity),
                )
    lines: list[str] = []
    if any(arc_construction.arcs(entity) for entity in entities):
        lines.append(arc_construction.definitions())
    for _, artwork in native_artworks:
        for entity in artwork.entities:
            if entity.kind is Kind.VOID:
                continue
            if entity.net and not (
                entity.kind is Kind.CLINE
                or entity.kind in {Kind.SHAPE, Kind.RECTANGLE}
                and entity.filled
                and entity.layer.startswith("ETCH/")
            ):
                raise unsupported(
                    "Only electrical paths and filled ETCH shapes can have "
                    "authored net membership.",
                    occurrence_description(entity),
                )
            if entity.filled and entity.kind not in {Kind.SHAPE, Kind.RECTANGLE}:
                raise unsupported(
                    "A filled primitive needs shape semantics.", occurrence_description(entity)
                )
            layer = string(entity.layer)
            net = string(entity.net) if entity.net else "nil"
            lines.append(f'(unless (axlLayerGet {layer}) (error "LAYER_NOT_AVAILABLE"))')
            geometry = entity.geometry
            fill = "t" if entity.filled else "nil"
            if isinstance(geometry, Circle):
                if entity.kind is Kind.SHAPE:
                    lines.extend(voids.circle_path(geometry, entity.width, units))
                    lines.extend(
                        [
                            f"(setq pedaOpenShape (axlDBCreateOpenShape pedaPath "
                            f"{fill} {layer} {net} nil))",
                            '(unless pedaOpenShape (error "SHAPE_OPEN_FAILED"))',
                            "(setq pedaResult (axlDBCreateCloseShape pedaOpenShape t))",
                            "(setq pedaObject (car pedaResult))",
                        ]
                    )
                elif entity.kind is not Kind.CIRCLE:
                    raise unsupported(
                        "Circular filled shapes require the shape lifecycle.",
                        occurrence_description(entity),
                    )
                else:
                    lines.extend(voids.circle_path(geometry, entity.width, units))
                    lines.extend(
                        [
                            f"(setq pedaResult (axlDBCreatePath pedaPath {layer} 'line nil))",
                            "(setq pedaObject (car (car pedaResult)))",
                        ]
                    )
            else:
                lines.extend(path_program(geometry, entity.width, units, entity.segment_widths))
                if entity.kind is Kind.RECTANGLE:
                    points = tuple(segment.start for segment in geometry.segments)
                    if len(points) != 4 or not all(
                        isinstance(segment, Line) for segment in geometry.segments
                    ):
                        raise unsupported(
                            "RECTANGLE requires four axis-aligned straight sides.",
                            occurrence_description(entity),
                        )
                    xs, ys = (
                        sorted({point.x for point in points}),
                        sorted({point.y for point in points}),
                    )
                    if (
                        len(xs) != 2
                        or len(ys) != 2
                        or len(set(points)) != 4
                        or any(
                            segment.start.x != segment.end.x and segment.start.y != segment.end.y
                            for segment in geometry.segments
                        )
                    ):
                        raise unsupported(
                            "RECTANGLE requires four axis-aligned straight sides.",
                            occurrence_description(entity),
                        )
                    if entity.width:
                        raise unsupported(
                            "Native rectangle edge width is not writable through this constructor.",
                            occurrence_description(entity),
                        )
                    bounds = (
                        f"(list {point(Point(xs[0], ys[0]), units)} "
                        f"{point(Point(xs[1], ys[1]), units)})"
                    )
                    lines.extend(
                        [
                            f"(setq pedaResult (axlDBCreateRectangle {bounds} "
                            f"{fill} {layer} {net} nil))",
                            "(setq pedaObject (car pedaResult))",
                        ]
                    )
                elif entity.kind is Kind.SHAPE:
                    lines.extend(
                        [
                            f"(setq pedaOpenShape (axlDBCreateOpenShape pedaPath "
                            f"{fill} {layer} {net} nil))",
                            '(unless pedaOpenShape (error "SHAPE_OPEN_FAILED"))',
                            "(setq pedaResult (axlDBCreateCloseShape pedaOpenShape t))",
                            "(setq pedaObject (car pedaResult))",
                        ]
                    )
                else:
                    # Preserve the electrical kind independently of net assignment.
                    # The independent membership gate rejects merged roots.
                    electrical = entity.kind is Kind.CLINE
                    association = net if electrical else "'line"
                    lines.extend(
                        [
                            f"(setq pedaResult (axlDBCreatePath pedaPath {layer} "
                            f"{association} nil))",
                            "(setq pedaObject (car (car pedaResult)))",
                        ]
                    )
            lines.extend(
                arc_construction.recover(
                    entity,
                    units,
                    lambda origin, authored=entity: _arc_create(authored, units, origin),
                    conditioned=lambda centers, authored=entity: _arc_create(
                        authored, units, None, centers
                    ),
                )
            )
            lines.append('(unless pedaObject (error "ENTITY_CREATION_FAILED"))')
            # The handle exists only while this build plan executes. Source
            # ownership is represented by direct model references and nested
            # TOML; this table key is not persisted in the native design.
            lines.append(f"(setarray pedaEntities {string(artwork_handle(entity))} pedaObject)")
    lines.extend(
        voids.plan(
            entities,
            units,
            path_program,
        )
    )
    return lines


def _arc_create(
    entity: Entity, units: Units, origin: str | None, arc_inputs: str | None = None
) -> list[str]:
    assert isinstance(entity.geometry, Path)
    lines = path_program(
        entity.geometry, entity.width, units, entity.segment_widths, origin, arc_inputs
    )
    layer = string(entity.layer)
    if entity.kind is Kind.SHAPE:
        lines.extend(
            (
                f"(setq pedaOpenShape (axlDBCreateOpenShape pedaPath "
                f"{'t' if entity.filled else 'nil'} {layer} nil nil))",
                '(unless pedaOpenShape (error "SHAPE_OPEN_FAILED"))',
                "(setq pedaResult (axlDBCreateCloseShape pedaOpenShape t))",
                "(setq pedaObject (car pedaResult))",
            )
        )
    else:
        lines.extend(
            (
                f"(setq pedaResult (axlDBCreatePath pedaPath {layer} 'line nil))",
                "(setq pedaObject (car (car pedaResult)))",
            )
        )
    return lines
