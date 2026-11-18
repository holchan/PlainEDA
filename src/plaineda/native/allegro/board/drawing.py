"""One characterized Board-owned mechanical drawing path."""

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
        "Use one unfixed straight drawing path on BOARD GEOMETRY/OUTLINE; other Drawing owners "
        "remain gated.",
    )


def validate(board: m.Board) -> m.Drawing | None:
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
    if (
        not isinstance(item.geometry, Path)
        or item.geometry.closed
        or len(item.geometry.segments) != 1
        or not isinstance(item.geometry.segments[0], Line)
    ):
        raise unsupported("Only one straight, open drawing path is characterized.")
    if item.width <= 0:
        raise unsupported("A positive drawing width is required by the characterized route.")
    return item


def plan(board: m.Board) -> tuple[str, ...]:
    """Create the exact path independently demonstrated by the Board discriminator."""
    item = validate(board)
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


def read(observed: Observation, units: Units) -> m.BoardDrawing:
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
    if (
        not isinstance(geometry, Path)
        or geometry.closed
        or len(geometry.segments) != 1
        or not isinstance(geometry.segments[0], Line)
    ):
        raise unsupported("The reopened native drawing is not one straight open path.")
    segments = related(item.attributes.get("segments"), observed)
    if len(segments) != 1:
        raise unsupported("Native drawing path segment acquisition is incomplete.")
    width = numeric(segments[0].attributes.get("width"), units)
    if width <= 0:
        raise unsupported("Native drawing path width is not positive.")
    return m.BoardDrawing(
        geometry=(m.Drawing(m.MechanicalRole.DRAWING, geometry, LAYER, width),)
    )
