"""Board-owned mechanical drawing paths, shapes, keepouts, and texts."""

from decimal import Decimal
from itertools import pairwise

from plaineda.board import model as m
from plaineda.board.constraints import characterized_region_rectangle
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Arc, Circle, Line, Path, Point
from plaineda.core.values import Units, decimal_text
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.artwork_plan import path_program
from plaineda.native.allegro.artwork_plan import point as skill_point
from plaineda.native.allegro.board import library, stackups
from plaineda.native.allegro.contacts import native_point, numeric, related
from plaineda.native.allegro.geometry_reader import read as read_geometry
from plaineda.native.allegro.observation import NativeObject, Observation
from plaineda.native.allegro.skill import string
from plaineda.native.allegro.voids import circle_path

LAYER = "BOARD GEOMETRY/OUTLINE"

_STANDARD_LAYERS = frozenset(
    {
        "BOARD GEOMETRY/OUTLINE",
        "BOARD GEOMETRY/DESIGN_OUTLINE",
        "BOARD GEOMETRY/SILKSCREEN_TOP",
        "BOARD GEOMETRY/SILKSCREEN_BOTTOM",
        "BOARD GEOMETRY/ASSEMBLY_TOP",
        "BOARD GEOMETRY/ASSEMBLY_BOTTOM",
        "PACKAGE GEOMETRY/SILKSCREEN_TOP",
        "PACKAGE GEOMETRY/SILKSCREEN_BOTTOM",
        "PACKAGE GEOMETRY/ASSEMBLY_TOP",
        "PACKAGE GEOMETRY/ASSEMBLY_BOTTOM",
    }
)

_KEEPOUT_PREFIXES = (
    "ROUTE KEEPOUT/",
    "ROUTE KEEPIN/",
    "PACKAGE KEEPOUT/",
    "PACKAGE KEEPIN/",
    "VIA KEEPOUT/",
    "COPPER KEEPOUT/",
    "ETCH KEEPOUT/",
)

_ROLE_DEFAULT_LAYERS = {
    m.MechanicalRole.DESIGN_OUTLINE: "BOARD GEOMETRY/DESIGN_OUTLINE",
    m.MechanicalRole.ROUTE_KEEPIN: "ROUTE KEEPIN/ALL",
    m.MechanicalRole.ROUTE_KEEPOUT: "ROUTE KEEPOUT/ALL",
    m.MechanicalRole.PACKAGE_KEEPIN: "PACKAGE KEEPIN/ALL",
    m.MechanicalRole.PACKAGE_KEEPOUT: "PACKAGE KEEPOUT/ALL",
    m.MechanicalRole.VIA_KEEPOUT: "VIA KEEPOUT/ALL",
    m.MechanicalRole.COPPER_KEEPOUT: "COPPER KEEPOUT/ALL",
    m.MechanicalRole.DRAWING: LAYER,
}


def unsupported(message: str, location: str = "drawing") -> PlainEDAError:
    return PlainEDAError(
        "BOARD_UNSUPPORTED_NATIVE_DRAWING",
        message,
        location,
        "Use supported Board mechanical/silkscreen/assembly/outline/keepout layers and geometry.",
    )


def unclassified(message: str, location: str = "drawing") -> PlainEDAError:
    return PlainEDAError(
        "BOARD_NATIVE_DRAWING_UNCLASSIFIED",
        message,
        location,
    )


def is_supported_layer(layer: str) -> bool:
    if layer in _STANDARD_LAYERS:
        return True
    if layer.startswith("ETCH/") and len(layer) > len("ETCH/"):
        return True
    return any(
        layer.startswith(prefix) and len(layer) > len(prefix) for prefix in _KEEPOUT_PREFIXES
    )


def resolve_layer(item: m.Drawing) -> str:
    return item.layer or _ROLE_DEFAULT_LAYERS[item.role]


def _role_from_layer(layer: str, obj_type: str) -> m.MechanicalRole:
    if layer.startswith("ROUTE KEEPIN/"):
        return m.MechanicalRole.ROUTE_KEEPIN
    if layer.startswith("ROUTE KEEPOUT/"):
        return m.MechanicalRole.ROUTE_KEEPOUT
    if layer.startswith("PACKAGE KEEPIN/"):
        return m.MechanicalRole.PACKAGE_KEEPIN
    if layer.startswith("PACKAGE KEEPOUT/"):
        return m.MechanicalRole.PACKAGE_KEEPOUT
    if layer.startswith("VIA KEEPOUT/"):
        return m.MechanicalRole.VIA_KEEPOUT
    if layer.startswith(("COPPER KEEPOUT/", "ETCH KEEPOUT/")):
        return m.MechanicalRole.COPPER_KEEPOUT
    if layer == "BOARD GEOMETRY/DESIGN_OUTLINE" or (
        layer == "BOARD GEOMETRY/OUTLINE" and obj_type == "shape"
    ):
        return m.MechanicalRole.DESIGN_OUTLINE
    return m.MechanicalRole.DRAWING


def _rectangle_bounds(geometry: Path) -> tuple[Point, Point] | None:
    """Return (min_point, max_point) if geometry is an axis-aligned 4-segment rectangle."""
    if not characterized_region_rectangle(geometry):
        return None
    pts = [seg.start for seg in geometry.segments]
    xs = sorted({pt.x for pt in pts})
    ys = sorted({pt.y for pt in pts})
    return Point(xs[0], ys[0]), Point(xs[1], ys[1])


def _validate_item(
    item: m.Drawing, *, allow_multisegment: bool = False, index: int = 0
) -> tuple[m.Drawing, str]:
    location = f"drawing.geometry[{index}]"
    layer = resolve_layer(item)
    if not is_supported_layer(layer):
        raise unsupported(
            "The drawing role and exact native layer are not characterized.", location
        )
    if item.role is not _role_from_layer(
        layer, "line" if item.role is m.MechanicalRole.DRAWING else "shape"
    ):
        raise unsupported(
            "Drawing role must match its target native layer.",
            location,
        )
    if item.fixed:
        raise unsupported("Fixed state on Board drawing geometry is not characterized.", location)
    if item.role is m.MechanicalRole.DRAWING:
        if item.width <= 0:
            raise unsupported(
                "A positive drawing width is required by the characterized route.", location
            )
        if isinstance(item.geometry, Path):
            if not item.geometry.segments:
                raise unsupported("Drawing path must contain at least one segment.", location)
            if any(not isinstance(seg, Line | Arc) for seg in item.geometry.segments):
                raise unsupported("Drawing paths may contain only Line or Arc segments.", location)
            if any(left.end != right.start for left, right in pairwise(item.geometry.segments)):
                raise unsupported("Drawing segments must form one continuous chain.", location)
            if (
                not item.geometry.closed
                and len(item.geometry.segments) > 1
                and item.geometry.segments[0].start == item.geometry.segments[-1].end
            ):
                raise unsupported(
                    "A closed-loop Board drawing path must be marked closed.", location
                )
            if (
                len(item.geometry.segments) > 1
                and not item.geometry.closed
                and not allow_multisegment
                and layer == LAYER
                and all(isinstance(seg, Line) for seg in item.geometry.segments)
            ):
                raise unsupported(
                    "Multi-segment Board drawing paths require the unproved profile gate.", location
                )
        else:
            pass
    else:
        if item.width != 0:
            raise unsupported("Filled keepout/shape rectangles require width 0.", location)
        if isinstance(item.geometry, Path):
            if not item.geometry.closed or not item.geometry.segments:
                raise unsupported("Shape drawing geometry must be closed.", location)
            if any(not isinstance(seg, Line | Arc) for seg in item.geometry.segments):
                raise unsupported(
                    "Shape drawing paths may contain only Line or Arc segments.", location
                )
    return item, layer


def validate(
    board: m.Board, *, allow_multisegment: bool = False
) -> tuple[tuple[m.Drawing, str], ...]:
    drawing = board.drawing
    if drawing == m.BoardDrawing():
        return ()
    validated: list[tuple[m.Drawing, str]] = []
    for index, item in enumerate(drawing.geometry):
        validated.append(_validate_item(item, allow_multisegment=allow_multisegment, index=index))
    for index, text_item in enumerate(drawing.texts):
        location = f"drawing.texts[{index}]"
        if not is_supported_layer(text_item.layer):
            raise unsupported("The drawing text layer is not characterized.", location)
        if text_item.fixed:
            raise unsupported("Fixed state on Board drawing text is not characterized.", location)
        if not text_item.text:
            raise unsupported("Board drawing text must be non-empty.", location)
    return tuple(validated)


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


def plan(board: m.Board, *, allow_multisegment: bool = False) -> tuple[str, ...]:
    """Emit SKILL commands for all Board-owned drawings, shapes, keepouts, and texts."""
    items = validate(board, allow_multisegment=allow_multisegment)
    if not items and not board.drawing.texts:
        return ()
    lines: list[str] = []
    for item, layer in items:
        layer_arg = string(layer)
        if item.role is m.MechanicalRole.DRAWING:
            if isinstance(item.geometry, Circle):
                center = skill_point(item.geometry.center, board.units)
                radius = _coordinate(item.geometry.radius, board.units)
                width = _coordinate(item.width, board.units)
                lines.extend(
                    (
                        f"(setq pedaDrawingResult (axlDBCreateCircle (list {center} {radius}) "
                        f"{width} {layer_arg} nil))",
                        "(unless (and pedaDrawingResult (car pedaDrawingResult)) "
                        '(error "BOARD_DRAWING_CREATE_FAILED"))',
                    )
                )
            else:
                lines.extend(path_program(item.geometry, item.width, board.units))
                lines.extend(
                    (
                        f"(setq pedaDrawingResult (axlDBCreatePath pedaPath "
                        f"{layer_arg} 'line nil))",
                        "(unless (and pedaDrawingResult (car pedaDrawingResult) "
                        "(equal (length (car pedaDrawingResult)) 1)) "
                        '(error "BOARD_DRAWING_CREATE_FAILED"))',
                    )
                )
        else:
            if isinstance(item.geometry, Circle):
                lines.extend(circle_path(item.geometry, Decimal(0), board.units))
                lines.extend(
                    (
                        f"(setq pedaOpenShape (axlDBCreateOpenShape pedaPath t "
                        f"{layer_arg} nil nil))",
                        '(unless pedaOpenShape (error "BOARD_DRAWING_SHAPE_OPEN_FAILED"))',
                        "(setq pedaClosedShapeResult (axlDBCreateCloseShape pedaOpenShape t))",
                        "(unless (and pedaClosedShapeResult (car pedaClosedShapeResult)) "
                        '(error "BOARD_DRAWING_SHAPE_CLOSE_FAILED"))',
                    )
                )
            else:
                bounds = _rectangle_bounds(item.geometry)
                if bounds is not None:
                    min_pt, max_pt = bounds
                    lines.extend(
                        (
                            f"(setq pedaRectResult (axlDBCreateRectangle "
                            f"(list {skill_point(min_pt, board.units)} "
                            f"{skill_point(max_pt, board.units)}) t {layer_arg} nil nil))",
                            "(unless (and pedaRectResult (car pedaRectResult)) "
                            '(error "BOARD_DRAWING_RECT_FAILED"))',
                        )
                    )
                else:
                    lines.extend(path_program(item.geometry, Decimal(0), board.units))
                    lines.extend(
                        (
                            f"(setq pedaOpenShape (axlDBCreateOpenShape pedaPath t "
                            f"{layer_arg} nil nil))",
                            '(unless pedaOpenShape (error "BOARD_DRAWING_SHAPE_OPEN_FAILED"))',
                            "(setq pedaClosedShapeResult (axlDBCreateCloseShape pedaOpenShape t))",
                            "(unless (and pedaClosedShapeResult (car pedaClosedShapeResult)) "
                            '(error "BOARD_DRAWING_SHAPE_CLOSE_FAILED"))',
                        )
                    )
    text_blocks: dict[tuple[Decimal, Decimal], int] = {}
    reserved = {block.index + 1 for block in library.text_blocks(board)}
    reserved.update(
        pin.presentation.block
        for definition in board.footprints
        for pin in Sources.resolved(definition.footprint).pins
        if pin.kind == "NUMBERED" or pin.empty_text
    )
    for index, text_item in enumerate(board.drawing.texts):
        block_key = (text_item.height, text_item.width)
        slot = text_blocks.get(block_key)
        if slot is None:
            slot = next((number for number in range(1, 129) if number not in reserved), None)
            if slot is None:
                raise unsupported(
                    "No native TextBlock remains outside the package reservations.",
                    f"drawing.texts[{index}]",
                )
            text_blocks[block_key] = slot
            reserved.add(slot)
        rot = decimal_text(text_item.rotation % Decimal(360))
        if "." not in rot:
            rot += ".0"
        mirrored = "t" if text_item.mirrored else "nil"
        height_lit = _coordinate(text_item.height, board.units)
        lines.extend(
            (
                f"(while (lessp (axlDBGetTextBlockCount) {slot})",
                "  (unless (axlDBTextBlockCreate 0 ?width 1.0 ?height 1.0 ?lineSpace 1.0 "
                '?charSpace 0.0 ?photoWidth 0.0) (error "BOARD_TEXT_BLOCK_CREATE_FAILED")))',
                f'(setq pedaTextBlock (axlGetParam "paramTextBlock:{slot}"))',
                '(unless pedaTextBlock (error "BOARD_TEXT_BLOCK_MISSING"))',
                f"pedaTextBlock->height = {height_lit}",
                *(
                    (f"pedaTextBlock->width = {_coordinate(text_item.width, board.units)}",)
                    if text_item.width
                    else ()
                ),
                '(unless (axlSetParam pedaTextBlock) (error "BOARD_TEXT_BLOCK_WRITE_FAILED"))',
                f'(setq pedaTextOrient (make_axlTextOrientation ?textBlock "{slot}" '
                f'?rotation {rot} ?mirrored {mirrored} ?justify "left"))',
                f"(setq pedaTextResult (axlDBCreateText {string(text_item.text)} "
                f"{skill_point(text_item.at, board.units)} pedaTextOrient "
                f"{string(text_item.layer)} nil))",
                "(unless (and pedaTextResult (car pedaTextResult)) "
                '(error "BOARD_DRAWING_TEXT_FAILED"))',
            )
        )
    return tuple(lines)


def _read_path_drawing(
    item: NativeObject,
    observed: Observation,
    units: Units,
    layer: str,
    *,
    allow_multisegment: bool,
) -> m.Drawing:
    geometry = read_geometry(item, observed, units)
    if not isinstance(geometry, Path) or not geometry.segments:
        raise unsupported("The reopened native drawing is not a valid path.")
    if any(not isinstance(segment, Line | Arc) for segment in geometry.segments):
        raise unsupported("The reopened native drawing contains an unsupported segment.")
    if any(left.end != right.start for left, right in pairwise(geometry.segments)):
        raise unsupported("The reopened native drawing is not one continuous chain.")
    if (
        len(geometry.segments) > 1
        and not geometry.closed
        and not allow_multisegment
        and layer == LAYER
        and all(isinstance(seg, Line) for seg in geometry.segments)
        and geometry.segments[0].start != geometry.segments[-1].end
    ):
        raise unsupported("Multi-segment Board drawing paths require the unproved profile gate.")
    segments = related(item.attributes.get("segments"), observed)
    if len(segments) != len(geometry.segments):
        raise unsupported("Native drawing path segment acquisition is incomplete.")
    widths = tuple(numeric(segment.attributes.get("width"), units) for segment in segments)
    if not widths or widths[0] <= 0 or any(width != widths[0] for width in widths[1:]):
        raise unsupported("Native drawing path widths are not one positive shared value.")
    return m.Drawing(m.MechanicalRole.DRAWING, geometry, layer, widths[0])


def _zone_keepout(item: NativeObject, observed: Observation, units: Units) -> bool:
    fields = item.attributes
    raw_properties = item.properties
    if not isinstance(raw_properties, tuple) or len(raw_properties) != 2:
        return False
    properties: dict[str, object] = {}
    for pair in raw_properties:
        if (
            not isinstance(pair, tuple)
            or len(pair) != 2
            or not isinstance(pair[0], str)
            or pair[0] in properties
        ):
            return False
        properties[pair[0]] = pair[1]
    if (
        fields.get("layer") != "ROUTE KEEPOUT/BOTTOM"
        or fields.get("net") is not None
        or properties.get("FIXED_PRIVATE") is not True
        or not isinstance(properties.get("ZONE_OUTLINE_ID"), str)
    ):
        return False
    parents = related(fields.get("parentGroups"), observed)
    if len(parents) != 1:
        return False
    owner = parents[0]
    if (
        owner.attributes.get("objType") != "group"
        or owner.attributes.get("type") != "ZONE_GROUP"
        or owner not in related(dict(observed.inventory).get("board_zone_index"), observed)
        or item not in related(owner.attributes.get("groupMembers"), observed)
    ):
        return False
    keepouts = tuple(
        member
        for member in related(owner.attributes.get("groupMembers"), observed)
        if member.attributes.get("objType") == "shape"
        and member.attributes.get("layer") == "ROUTE KEEPOUT/BOTTOM"
    )
    if keepouts != (item,):
        return False
    stackups.read(observed, units)
    boundary = related(owner.attributes.get("shapeBoundary"), observed)[0]
    return boundary.properties in (
        raw_properties,
        (raw_properties[1], raw_properties[0]),
    ) and read_geometry(item, observed, units) == read_geometry(boundary, observed, units)


def _text_dimensions(
    item: NativeObject, observed: Observation, units: Units
) -> tuple[Decimal, Decimal]:
    """Resolve dimensions from the independently observed receiving text table."""
    location = f"drawing.texts/{item.locator}.textBlock"
    block = dict(item.attributes.entries).get("textBlock")
    if (
        not isinstance(block, str)
        or len(block) > 3
        or not block.isascii()
        or not block.isdecimal()
        or not 1 <= int(block) <= 128
    ):
        raise unclassified("Drawing text requires a measured native text block number.", location)
    name = f"paramTextBlock:{int(block)}"
    fields = dict(observed.parameters).get(name)
    if fields is None:
        raise unclassified(f"Drawing text block {name} was not independently observed.", location)
    if fields.get("objType") != "paramTextBlock" or fields.get("name") != str(int(block)):
        raise unclassified("Drawing text block measurement identity differs.", location)
    width = numeric(fields.get("width"), units)
    height = numeric(fields.get("height"), units)
    if width <= 0 or height <= 0:
        raise unclassified("Measured drawing text dimensions must be positive.", location)
    return width, height


def read(
    observed: Observation, units: Units, *, allow_multisegment: bool = False
) -> m.BoardDrawing:
    """Read direct design-owned drawing paths, shapes, circles, and texts."""
    selected = related(observed.selected, observed)
    selected_paths = {item.locator for item in selected if item.attributes.get("objType") == "path"}
    drawings: list[m.Drawing] = []
    texts: list[m.Text] = []
    for item in observed.objects:
        fields = dict(item.attributes.entries)
        obj_type = fields.get("objType")
        if fields.get("parent") is not None:
            continue
        layer = fields.get("layer")
        if not isinstance(layer, str):
            continue
        netless_etch = layer.startswith("ETCH/") and fields.get("net") is None
        if layer.startswith("ETCH/") and not netless_etch:
            continue
        if obj_type == "path":
            if not netless_etch and item.locator not in selected_paths:
                raise unsupported(
                    "A design-owned path is absent from the native artwork selection."
                )
            if (
                not is_supported_layer(layer)
                or (fields.get("isEtch") is True and not netless_etch)
                or fields.get("net") is not None
                or (item.properties is not None and item.properties != ())
            ):
                raise unsupported("An uncharacterized direct design-owned path was observed.")
            drawings.append(
                _read_path_drawing(
                    item, observed, units, layer, allow_multisegment=allow_multisegment
                )
            )
        elif obj_type == "shape":
            if (
                not is_supported_layer(layer)
                or (fields.get("isEtch") is True and not netless_etch)
                or fields.get("net") is not None
            ):
                continue
            fixed = fields.get("fixed")
            if fixed is not False and fixed is not None:
                raise unclassified("Drawing shape fixed state is not supported.")
            if _zone_keepout(item, observed, units):
                continue
            if item.properties is not None and item.properties != ():
                raise unclassified("Drawing shape properties are not supported.")
            geom = read_geometry(item, observed, units)
            drawings.append(m.Drawing(_role_from_layer(layer, "shape"), geom, layer))
        elif obj_type == "circle":
            if not is_supported_layer(layer) or (fields.get("isEtch") is True and not netless_etch):
                continue
            geom = read_geometry(item, observed, units)
            width_raw = fields.get("width")
            width = numeric(width_raw, units) if width_raw is not None else Decimal("0")
            drawings.append(m.Drawing(m.MechanicalRole.DRAWING, geom, layer, width))
        elif obj_type == "text":
            if not is_supported_layer(layer):
                continue
            fixed = fields.get("fixed")
            if fixed is not False and fixed is not None:
                raise unclassified("Drawing text fixed state is not supported.")
            if item.properties is not None and item.properties != ():
                raise unclassified("Drawing text properties are not supported.")
            text_val = fields.get("text")
            if not isinstance(text_val, str) or not text_val:
                raise unclassified("Drawing text value must be a non-empty string.")
            at = native_point(fields.get("xy"), units)
            rot_raw = fields.get("rotation")
            if rot_raw is not None:
                if not isinstance(rot_raw, Decimal | int | float) or isinstance(rot_raw, bool):
                    raise unclassified(f"Drawing text rotation must be numeric, got {rot_raw!r}.")
                rotation = Decimal(str(rot_raw)) % Decimal(360)
            else:
                rotation = Decimal(0)
            width, height = _text_dimensions(item, observed, units)
            mirrored_raw = fields.get("isMirrored")
            if mirrored_raw is not None:
                if not isinstance(mirrored_raw, bool):
                    raise unclassified(
                        f"Drawing text isMirrored must be a boolean, got {mirrored_raw!r}."
                    )
                mirrored = mirrored_raw
            else:
                mirrored = False
            texts.append(
                m.Text(
                    text_val,
                    at,
                    layer,
                    height,
                    rotation=rotation,
                    width=width,
                    mirrored=mirrored,
                )
            )
    if not drawings and not texts:
        return m.BoardDrawing()
    return m.BoardDrawing(geometry=tuple(drawings), texts=tuple(texts))
