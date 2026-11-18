"""Bounded Board-owned mechanical drawing paths."""

from itertools import pairwise

from plaineda.board import model as m
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Line, Path
from plaineda.core.values import Units
from plaineda.native.allegro.artwork_plan import path_program
from plaineda.native.allegro.contacts import numeric, related
from plaineda.native.allegro.geometry_reader import read as read_geometry
from plaineda.native.allegro.observation import NativeObject, Observation
from plaineda.native.allegro.skill import string

LAYER = "BOARD GEOMETRY/OUTLINE"


def unsupported(message: str, location: str = "drawing") -> PlainEDAError:
    return PlainEDAError(
        "BOARD_UNSUPPORTED_NATIVE_DRAWING",
        message,
        location,
        "Use one unfixed ordinary Drawing path with an open straight Line chain on "
        "BOARD GEOMETRY/OUTLINE; other Drawing owners remain gated.",
    )


def validate(board: m.Board, *, allow_multisegment: bool = False) -> m.Drawing | None:
    drawing = board.drawing
    if drawing == m.BoardDrawing():
        return None
    if len(drawing.geometry) != 1 or drawing.texts:
        raise unsupported("Only one Board-owned drawing path is characterized.")
    item = drawing.geometry[0]
    if item.role is not m.MechanicalRole.DRAWING or item.layer != LAYER:
        raise unsupported("The drawing role and exact native layer are not characterized.")
    if item.fixed:
        raise unsupported("Fixed state on Board drawing geometry is not characterized.")
    if not isinstance(item.geometry, Path) or item.geometry.closed or not item.geometry.segments:
        raise unsupported("Only an open straight Line drawing path is characterized.")
    segments = item.geometry.segments
    if any(not isinstance(segment, Line) for segment in segments):
        raise unsupported("Drawing paths may contain only straight Line segments.")
    if any(left.end != right.start for left, right in pairwise(segments)):
        raise unsupported("Drawing Line segments must form one continuous chain.")
    if segments[0].start == segments[-1].end:
        raise unsupported("Drawing Line chains must remain open.")
    if len(segments) > 1 and not allow_multisegment:
        raise unsupported("Multi-segment Board drawing paths require the unproved profile gate.")
    if item.width <= 0:
        raise unsupported("A positive drawing width is required by the characterized route.")
    return item


def plan(board: m.Board, *, allow_multisegment: bool = False) -> tuple[str, ...]:
    """Create one open straight path after its required profile gate is satisfied."""
    item = validate(board, allow_multisegment=allow_multisegment)
    if item is None:
        return ()
    if not isinstance(item.geometry, Path):
        raise unsupported("Only a straight path is characterized.")
    lines = path_program(item.geometry, item.width, board.units)
    lines.extend(
        (
            f"(setq pedaDrawingResult (axlDBCreatePath pedaPath {string(item.layer)} 'line nil))",
            '(unless (and pedaDrawingResult (car pedaDrawingResult) '
            '(equal (length (car pedaDrawingResult)) 1)) '
            '(error "BOARD_DRAWING_CREATE_FAILED"))',
        )
    )
    return tuple(lines)


def read(
    observed: Observation, units: Units, *, allow_multisegment: bool = False
) -> m.BoardDrawing:
    """Read only direct design-owned paths; child geometry is never a Drawing owner."""
    selected = related(observed.selected, observed)
    selected_paths = {
        item.locator for item in selected if item.attributes.get("objType") == "path"
    }
    direct_paths: list[NativeObject] = []
    for item in observed.objects:
        fields = dict(item.attributes.entries)
        if fields.get("objType") != "path" or fields.get("parent") is not None:
            continue
        layer = fields.get("layer")
        if isinstance(layer, str) and layer.startswith("ETCH/"):
            continue
        if item.locator not in selected_paths:
            raise unsupported("A design-owned path is absent from the native artwork selection.")
        if (
            layer != LAYER
            or fields.get("isEtch") is True
            or fields.get("net") is not None
            or item.properties is not None and item.properties != ()
        ):
            raise unsupported("An uncharacterized direct design-owned path was observed.")
        direct_paths.append(item)
    if not direct_paths:
        return m.BoardDrawing()
    if len(direct_paths) != 1:
        raise unsupported("Multiple direct design-owned drawing paths are not characterized.")
    item = direct_paths[0]
    geometry = read_geometry(item, observed, units)
    if not isinstance(geometry, Path) or geometry.closed or not geometry.segments:
        raise unsupported("The reopened native drawing is not an open straight path.")
    if any(not isinstance(segment, Line) for segment in geometry.segments):
        raise unsupported("The reopened native drawing contains a non-Line segment.")
    if any(left.end != right.start for left, right in pairwise(geometry.segments)):
        raise unsupported("The reopened native drawing is not one continuous Line chain.")
    if geometry.segments[0].start == geometry.segments[-1].end:
        raise unsupported("The reopened native drawing Line chain is closed.")
    if len(geometry.segments) > 1 and not allow_multisegment:
        raise unsupported("Multi-segment Board drawing paths require the unproved profile gate.")
    segments = related(item.attributes.get("segments"), observed)
    if len(segments) != len(geometry.segments) or any(
        segment.attributes.get("objType") != "line" for segment in segments
    ):
        raise unsupported("Native drawing path segment acquisition is incomplete.")
    widths = tuple(numeric(segment.attributes.get("width"), units) for segment in segments)
    if not widths or widths[0] <= 0 or any(width != widths[0] for width in widths[1:]):
        raise unsupported("Native drawing path widths are not one positive shared value.")
    return m.BoardDrawing(
        geometry=(m.Drawing(m.MechanicalRole.DRAWING, geometry, LAYER, widths[0]),)
    )
