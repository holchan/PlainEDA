"""Characterized default and generated foreign payloads, with complete framing."""

import json
import re
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime
from decimal import Decimal, localcontext
from typing import Literal, cast

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, canonical_json, freeze, read_json, table
from plaineda.footprint.artwork import Circle, Kind, Line, Path, Point
from plaineda.footprint.contacts import Padstack, PlainFigure
from plaineda.footprint.display import Palette
from plaineda.native.allegro import layer_state, state_transport
from plaineda.native.allegro.observation import Fields, Observation
from plaineda.native.allegro.source_reader import Decoded

EMPTY_TABLES = frozenset(
    {
        "NEW_DB_FEATURES",
        "DFACSET_DBAttachFile",
        "QBR_DBAttachFile",
        "THREEDCSET_DBAttachFile",
    }
)
_ORIGIN = Point(Decimal(0), Decimal(0))
PreviewPinOutline = Literal["PACKAGE GEOMETRY/PLACE_BOUND_TOP", "PIN/TOP"]
_JSON_NULL = object()
_MAX_QUICKVIEW_JSON_BYTES = state_transport.MAX_BYTES
_MAX_QUICKVIEW_JSON_DEPTH = 64
SELECTION_TYPES = frozenset(
    {
        "Clines",
        "Lines",
        "Text",
        "Pins",
        "Vias",
        "Shapes",
        "Rectangles",
        "Symbols",
        "Masks",
        "Dielectrics",
    }
)


def last_save_provenance(payload: bytes) -> bool:
    """Recognize complete vendor writer/release/date provenance, without a payload tail."""
    if len(payload) > 120:
        return False
    # Captured Cadence DBDoctor provenance omits the subrelease digits.
    match = re.fullmatch(
        rb"(?:(?:allegro|dump_libraries|sym_3d_update) [0-9]+\.[0-9]+ [SP][0-9]+"
        rb"|dbdoctor [0-9]+\.[0-9]+ S) - "
        rb"([0-9]{1,2}/[0-9]{1,2}/[0-9]{4})[\r\n]*",
        payload,
    )
    if match is None:
        return False
    try:
        datetime.strptime(match[1].decode("ascii"), "%m/%d/%Y")
    except ValueError:
        return False
    return True


def _json(payload: bytes) -> Value | None:
    try:
        return read_json(payload.decode("utf-8"))
    except (PlainEDAError, ValueError, UnicodeError):
        return None


def _quickview_json(payload: bytes) -> Value | None:
    """Parse the generated preview's explicit JSON nulls without broadening its grammar."""
    if len(payload) > _MAX_QUICKVIEW_JSON_BYTES:
        return None
    try:
        text = payload.decode("utf-8")
        if not _quickview_json_depth_within(text):
            return None

        def unique_fields(items: list[tuple[str, object]]) -> dict[str, object]:
            result: dict[str, object] = {}
            for key, value in items:
                if key in result:
                    raise ValueError("duplicate JSON field")
                result[key] = value
            return result

        raw = cast(
            object,
            json.loads(
                text,
                parse_float=Decimal,
                object_pairs_hook=unique_fields,
            ),
        )

        def admit(value: object) -> Value:
            if value is None:
                return cast(Value, _JSON_NULL)
            if isinstance(value, dict):
                fields = cast(dict[object, object], value)
                if any(not isinstance(key, str) for key in fields):
                    raise ValueError("JSON object keys must be text")
                text_fields = cast(dict[str, object], fields)
                return Table(
                    tuple(
                        (key, admit(item))
                        for key, item in sorted(text_fields.items())
                    )
                )
            if isinstance(value, list):
                return tuple(admit(item) for item in cast(list[object], value))
            return freeze(value)

        return admit(raw)
    except (PlainEDAError, RecursionError, ValueError, TypeError, UnicodeError):
        return None


def _quickview_json_depth_within(text: str) -> bool:
    """Bound JSON containers before the recursive decoder allocates nested objects."""
    depth = 0
    in_string = False
    escaped = False
    for character in text:
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
        elif character == '"':
            in_string = True
        elif character in "[{":
            depth += 1
            if depth > _MAX_QUICKVIEW_JSON_DEPTH:
                return False
        elif character in "]}" and depth:
            depth -= 1
    return True


def _has_json_null(value: object) -> bool:
    if value is _JSON_NULL:
        return True
    if isinstance(value, Table):
        entries = cast(tuple[tuple[str, object], ...], value.entries)
        return any(_has_json_null(item) for _, item in entries)
    if isinstance(value, tuple):
        return any(_has_json_null(item) for item in cast(tuple[object, ...], value))
    return False


def _layer_rgb(
    palette: Palette, styles: dict[str, Fields], layer: str
) -> tuple[int, int, int] | None:
    colors = palette.colors
    fields = styles.get(layer)
    color = fields.get("color") if fields is not None else None
    if (
        type(color) is not int
        or not 1 <= color <= len(colors)
    ):
        return None
    rgb = colors[color - 1]
    if (
        len(rgb) != 3
        or any(type(channel) is not int or not 0 <= channel <= 255 for channel in rgb)
    ):
        return None
    return rgb


def _pin_preview_rows(
    observed: Observation,
    decoded: Decoded,
    *,
    outline_layer: PreviewPinOutline = "PACKAGE GEOMETRY/PLACE_BOUND_TOP",
) -> list[Table] | None:
    """Derive characterized top-pin glyphs from typed pad geometry and drill facts."""
    sources = decoded.sources
    if not sources.pins:
        return []
    if sources.vias:
        return None
    numbers = [pin.number for pin in sources.pins]
    if any(not number for number in numbers) or len(numbers) != len(set(numbers)):
        return None
    recipes: dict[str, list[Padstack]] = {}
    for recipe in sources.padstacks:
        recipes.setdefault(recipe.name.casefold(), []).append(recipe)
    if any(len(items) != 1 for items in recipes.values()):
        return None
    palette = layer_state.palette(observed)
    if palette is None:
        return None
    styles = dict(layer_state.records(observed))
    outline = _layer_rgb(palette, styles, outline_layer)
    fill = _layer_rgb(palette, styles, "PIN/TOP")
    if outline is None or fill is None:
        return None
    expected: list[Table] = []
    quantum = sources.units.quantum
    for pin in sources.pins:
        rotation = pin.rotation % Decimal(360)
        if (
            pin.kind != "NUMBERED"
            or rotation not in {Decimal(0), Decimal(90), Decimal(180), Decimal(270)}
            or pin.mirrored
        ):
            return None
        matches = recipes.get(pin.padstack.value.casefold(), [])
        if len(matches) != 1:
            return None
        recipe = matches[0]
        top = [
            pad
            for pad in recipe.pads
            if pad.selector.casefold() == "top" and pad.category == "REGULAR"
        ]
        if (
            len(top) != 1
            or not isinstance(top[0].detail, PlainFigure)
            or top[0].flash is not None
        ):
            return None
        pad = top[0]
        if recipe.usage == "THROUGH":
            drill = recipe.drill
            if (
                drill.kind != "CIRCLE_DRILL"
                or drill.width <= 0
                or drill.width != drill.height
                or drill.offset != _ORIGIN
                or pad.offset != _ORIGIN
                or pad.shape not in {"SQUARE", "CIRCLE"}
            ):
                return None
            width = height = drill.width
        elif recipe.usage == "SMD":
            if any(
                item.category == "REGULAR" and item is not pad for item in recipe.pads
            ):
                return None
            if pad.shape not in {"RECTANGLE", "SQUARE", "CIRCLE"}:
                return None
            if pad.shape in {"SQUARE", "CIRCLE"} and pad.width != pad.height:
                return None
            if rotation and pad.offset != _ORIGIN:
                return None
            width, height = (
                (pad.height, pad.width)
                if rotation in {Decimal(90), Decimal(270)}
                else (pad.width, pad.height)
            )
        else:
            return None
        center_x = pin.position.x + pad.offset.x
        center_y = pin.position.y + pad.offset.y
        with localcontext() as context:
            context.prec = 160
            circular_glyph = (
                recipe.usage in {"THROUGH", "SMD"} and pad.shape == "CIRCLE"
            )
            if circular_glyph:
                radius = width / 2
                coordinates = tuple(
                    value / quantum
                    for value in (
                        center_x - radius,
                        center_y - radius,
                        center_x + radius,
                        center_y + radius,
                        radius,
                    )
                )
                type_value = 3
            else:
                coordinates = tuple(
                    value / quantum
                    for value in (
                        center_x + width / 2,
                        center_y - height / 2,
                        center_x - width / 2,
                        center_y + height / 2,
                    )
                )
                radius = Decimal(0)
                type_value = 1
        if any(value != value.to_integral_value() for value in coordinates):
            return None
        x1, y1, x2, y2 = (int(value) for value in coordinates[:4])
        expected.append(
            table(
                freeze(
                    {
                        "points": [{"x": x1, "y": y1}, {"x": x2, "y": y2}],
                        "type": type_value,
                        "text": pin.number,
                        "orientation": 3,
                        "radius": int(radius / quantum) if type_value == 3 else 0,
                        "width": 0,
                        "color": [{"r": outline[0], "g": outline[1], "b": outline[2], "a": 255}],
                        "bgcolor": [{"r": fill[0], "g": fill[1], "b": fill[2], "a": 127}],
                        "class": "PIN",
                        "subclass": "TOP",
                    }
                )
            )
        )
    return expected


def _text_preview_rows(observed: Observation, decoded: Decoded) -> list[Table] | None:
    """Match visible preview text owners without mistaking every design label for a glyph."""
    preview_texts = tuple(
        item
        for item in decoded.sources.texts
        if item.layer == "REF DES/ASSEMBLY_TOP"
        or item.layer.startswith("PACKAGE GEOMETRY/")
    )
    if not preview_texts:
        return []
    palette = layer_state.palette(observed)
    if palette is None:
        return None
    styles = dict(layer_state.records(observed))
    blocks = decoded.sources.text_blocks
    font_styles = {style.name.casefold() for style in decoded.sources.font_styles}
    expected: list[Table] = []
    for item in preview_texts:
        parts = item.layer.split("/")
        if (
            len(parts) != 2
            or not all(parts)
            or not item.value
            or any(character in item.value for character in "\r\n\0")
            or item.encoding.casefold() != "utf-8"
            or item.rotation != Decimal(0)
            or item.mirrored
            or (
                item.justify != "LEFT"
                and not (
                    item.justify == "CENTER" and item.layer == "REF DES/ASSEMBLY_TOP"
                )
            )
        ):
            return None
        if item.font_style is not None:
            if item.font_style.casefold() not in font_styles or item.block is not None:
                return None
        else:
            if item.block is None:
                # A selector-free source uses the native default presentation.
                # Allegro 25.1 S010 reopens that route as Text Block 1.
                pass
            else:
                matches = [block for block in blocks if block.id == item.block]
                if len(matches) != 1 or (
                    item.block_number is not None
                    and item.block_number != matches[0].index + 1
                ):
                    return None
        color = _layer_rgb(palette, styles, item.layer)
        if color is None:
            return None
        expected.append(
            table(
                freeze(
                    {
                        # QuickView stores regenerated glyph bounds here. Their exact
                        # coordinates are deliberately not source semantics.
                        "points": [{"x": 0, "y": 0}, {"x": 0, "y": 0}],
                        "type": "text",
                        "text": item.value,
                        "color": [{"r": color[0], "g": color[1], "b": color[2], "a": 255}],
                        "class": parts[0],
                        "subclass": parts[1],
                    }
                )
            )
        )
    return expected


def _rectangle_preview_points(
    geometry: object, quantum: Decimal
) -> tuple[int, int, int, int] | None:
    """Return grid-aligned bounds only for a closed, four-edge axis-aligned rectangle."""
    if not isinstance(geometry, Path) or not geometry.closed or len(geometry.segments) != 4:
        return None
    segments = geometry.segments
    if any(not isinstance(segment, Line) for segment in segments):
        return None
    lines = tuple(segments)
    if any(
        line.start == line.end
        or line.end != lines[(index + 1) % len(lines)].start
        or (line.start.x != line.end.x and line.start.y != line.end.y)
        for index, line in enumerate(lines)
    ):
        return None
    vertices = tuple(line.start for line in lines)
    xs = {point.x for point in vertices}
    ys = {point.y for point in vertices}
    if len(xs) != 2 or len(ys) != 2 or len(set(vertices)) != 4:
        return None
    if {(point.x, point.y) for point in vertices} != {
        (x, y) for x in xs for y in ys
    }:
        return None
    with localcontext() as context:
        context.prec = 160
        coordinates = tuple(value / quantum for value in (min(xs), min(ys), max(xs), max(ys)))
    if any(value != value.to_integral_value() for value in coordinates):
        return None
    left, bottom, right, top = (int(value) for value in coordinates)
    return left, bottom, right, top


def default_state(name: str, payload: bytes) -> object | None:
    """Return a typed default only for a fully understood payload vocabulary."""
    if name in EMPTY_TABLES:
        return ("empty-native-table", name) if payload in {b"", b"\0"} else None
    if name == "afcFontCacheAttachmentName":
        return ("empty-font-cache", "1.1") if payload == b"1.1" + bytes(18) else None
    if name == "3DSelectState":
        declaration = b"<!DOCTYPE Allegro3DSelectState_version_1_0>"
        if not payload.startswith(declaration) or b"<!" in payload[len(declaration) :]:
            return None
        try:
            root = ET.fromstring(payload[len(declaration) :])
        except ET.ParseError:
            return None
        if (
            root.tag != "Allegro3DSelectState_version_1_0"
            or root.attrib
            or (root.text or "").strip()
        ):
            return None
        if (
            len(root) != len(SELECTION_TYPES)
            or frozenset(child.tag for child in root) != SELECTION_TYPES
        ):
            return None
        if any(
            child.attrib != {"selected": "true"}
            or len(child)
            or (child.text or "").strip()
            or (child.tail or "").strip()
            for child in root
        ):
            return None
        return ("3d-selection-default", tuple(sorted(SELECTION_TYPES)))
    if name not in {"DESIGN_WORKFLOW_SETTINGS", "MARKUP_DB_JSON"}:
        return None
    value = _json(payload)
    if name == "DESIGN_WORKFLOW_SETTINGS":
        expected = table(freeze({"PCB Editor": {"Expanded Sections": [], "items": []}}))
        return ("empty-workflow-presentation",) if value == expected else None
    expected = table(
        freeze(
            {
                "comments": [],
                "settings": {
                    "last_display_id": "0",
                    "restore_layer_visibility": "1",
                    "show_markup": "1",
                },
                "version": 1,
            }
        )
    )
    return ("empty-markup-presentation",) if value == expected else None


def _geometry_preview(
    value: Value | None,
    observed: Observation,
    decoded: Decoded,
    *,
    pin_outline_layers: tuple[PreviewPinOutline, ...] = (
        "PACKAGE GEOMETRY/PLACE_BOUND_TOP",
    ),
) -> bool:
    """Match supported artwork, pin and text owners to the generated preview."""
    if not isinstance(value, tuple) or not value or value[-1] != Table():
        return False
    if any(not isinstance(row, Table) or not row.entries for row in value[:-1]):
        return False
    palette = layer_state.palette(observed)
    if palette is None:
        return False
    styles = dict(layer_state.records(observed))
    expected: list[Table] = []
    quantum = decoded.sources.units.quantum
    for artwork in decoded.sources.artworks:
        for entity in artwork.entities:
            is_etch = entity.layer.startswith("ETCH/")
            if not is_etch and not entity.layer.startswith("PACKAGE GEOMETRY/"):
                continue
            geometry = entity.geometry
            fields = styles.get(entity.layer)
            color = fields.get("color") if fields is not None else None
            if type(color) is not int or not 1 <= color <= len(palette.colors):
                return False
            red, green, blue = palette.colors[color - 1]
            class_name, subclass = entity.layer.split("/")
            if is_etch:
                if (
                    entity.kind not in {Kind.SHAPE, Kind.VOID}
                    or (entity.kind is Kind.SHAPE and not entity.filled)
                    or (entity.kind is Kind.VOID and entity.owner is None)
                ):
                    return False
                if isinstance(geometry, Circle):
                    with localcontext() as context:
                        context.prec = 160
                        coordinates = tuple(
                            value / quantum
                            for value in (
                                geometry.center.x - geometry.radius,
                                geometry.center.y - geometry.radius,
                                geometry.center.x + geometry.radius,
                                geometry.center.y + geometry.radius,
                                geometry.radius,
                            )
                        )
                    if any(value != value.to_integral_value() for value in coordinates):
                        return False
                    left, bottom, right, top, size = (int(value) for value in coordinates)
                    fields = {
                        "points": [{"x": left, "y": bottom}, {"x": right, "y": top}],
                        "type": 3,
                        "text": "",
                        "orientation": 3,
                        "radius": size,
                        "width": 0,
                        "color": [{"r": red, "g": green, "b": blue, "a": 255}],
                        "class": class_name,
                        "subclass": subclass,
                    }
                    if entity.kind is Kind.SHAPE:
                        fields["bgcolor"] = [{"r": red, "g": green, "b": blue, "a": 127}]
                    expected.append(table(freeze(fields)))
                    continue
                if (
                    entity.kind is not Kind.SHAPE
                    or not geometry.closed
                    or not geometry.segments
                    or any(not isinstance(segment, Line) for segment in geometry.segments)
                ):
                    return False
                for segment in geometry.segments:
                    with localcontext() as context:
                        context.prec = 160
                        coordinates = tuple(
                            value / quantum
                            for value in (
                                segment.start.x,
                                segment.start.y,
                                segment.end.x,
                                segment.end.y,
                            )
                        )
                    if any(value != value.to_integral_value() for value in coordinates):
                        return False
                    x1, y1, x2, y2 = (int(value) for value in coordinates)
                    orientation = 2 if y1 == y2 else 1 if x1 == x2 else 3
                    expected.append(
                        table(
                            freeze(
                                {
                                    "points": [{"x": x1, "y": y1}, {"x": x2, "y": y2}],
                                    "type": 2,
                                    "text": "",
                                    "orientation": orientation,
                                    "radius": 0,
                                    "width": 0,
                                    "color": [
                                        {"r": red, "g": green, "b": blue, "a": 255}
                                    ],
                                    "class": class_name,
                                    "subclass": subclass,
                                }
                            )
                        )
                    )
                continue
            if isinstance(geometry, Circle):
                x, y, radius = geometry.center.x, geometry.center.y, geometry.radius
                with localcontext() as context:
                    context.prec = 160
                    coordinates = tuple(
                        v / quantum
                        for v in (x - radius, y - radius, x + radius, y + radius, radius)
                    )
                if any(v != v.to_integral_value() for v in coordinates):
                    return False
                left, bottom, right, top, size = (int(v) for v in coordinates)
                fields = {
                    "points": [{"x": left, "y": bottom}, {"x": right, "y": top}],
                    "type": 3,
                    "text": "",
                    "orientation": 3,
                    "radius": size,
                    # The characterized preview pen is zero; native stroke width is
                    # independently checked by the artwork observation/comparator.
                    "width": 0,
                    "color": [{"r": red, "g": green, "b": blue, "a": 255}],
                    "class": class_name,
                    "subclass": subclass,
                }
                expected.append(table(freeze(fields)))
                continue
            if entity.kind is Kind.RECTANGLE:
                if not entity.layer.startswith("PACKAGE GEOMETRY/"):
                    return False
                bounds = _rectangle_preview_points(geometry, quantum)
                if bounds is None:
                    return False
                left, bottom, right, top = bounds
                expected.append(
                    table(
                        freeze(
                            {
                                "points": [
                                    {"x": right, "y": bottom},
                                    {"x": left, "y": top},
                                ],
                                "type": 1,
                                "text": "",
                                "orientation": 3,
                                "radius": 1,
                                "width": 0,
                                "color": [{"r": red, "g": green, "b": blue, "a": 255}],
                                "class": class_name,
                                "subclass": subclass,
                            }
                        )
                    )
                )
                continue
            if entity.kind not in {Kind.LINE, Kind.SHAPE}:
                return False
            for segment in geometry.segments:
                if not isinstance(segment, Line):
                    return False
                with localcontext() as context:
                    context.prec = 160
                    coordinates = tuple(
                        value / quantum
                        for value in (
                            segment.start.x,
                            segment.start.y,
                            segment.end.x,
                            segment.end.y,
                        )
                    )
                if any(value != value.to_integral_value() for value in coordinates):
                    return False
                x1, y1, x2, y2 = (int(value) for value in coordinates)
                orientation = 2 if y1 == y2 else 1 if x1 == x2 else 3
                expected.append(
                    table(
                        freeze(
                            {
                                "points": [{"x": x1, "y": y1}, {"x": x2, "y": y2}],
                                "type": 2,
                                "text": "",
                                "orientation": orientation,
                                "radius": 0,
                                # Preview width is characterized as zero; native stroke width
                                # is independently checked by the artwork observation.
                                "width": 0,
                                "color": [
                                    {"r": red, "g": green, "b": blue, "a": 255}
                                ],
                                "class": class_name,
                                "subclass": subclass,
                            }
                        )
                    )
                )
    texts = _text_preview_rows(observed, decoded)
    if texts is None or not pin_outline_layers or any(
        layer not in {"PACKAGE GEOMETRY/PLACE_BOUND_TOP", "PIN/TOP"}
        for layer in pin_outline_layers
    ):
        return False
    expected.extend(texts)

    # Typed canonical values distinguish JSON false from numeric zero while
    # normalizing equivalent decimal spelling and retaining multiplicity.
    def key(row: Value) -> str:
        if isinstance(row, Table):
            if any(
                _has_json_null(item) and not (name == "bgcolor" and item is _JSON_NULL)
                for name, item in row.entries
            ):
                return "!unsupported-json-null!"
            if row.get("bgcolor") is _JSON_NULL:
                row = Table(
                    tuple((name, item) for name, item in row.entries if name != "bgcolor")
                )
        if isinstance(row, Table) and row.get("type") == "text":
            if {name for name, _ in row.entries} != {
                "points",
                "type",
                "text",
                "color",
                "class",
                "subclass",
            }:
                return "!unsupported-text-preview-row!"
            points = row.get("points")
            if (
                not isinstance(points, tuple)
                or len(points) != 2
                or any(
                    not isinstance(point, Table)
                    or {name for name, _ in point.entries} != {"x", "y"}
                    or type(point.get("x")) is not int
                    or type(point.get("y")) is not int
                    for point in points
                )
            ):
                return "!invalid-text-preview-points!"
            row = Table(tuple((name, item) for name, item in row.entries if name != "points"))
        elif isinstance(row, Table) and row.get("type") == 2:
            points = row.get("points")
            if isinstance(points, tuple) and len(points) == 2:
                first, second = points
                if isinstance(first, Table) and isinstance(second, Table):
                    x1, y1 = first.get("x"), first.get("y")
                    x2, y2 = second.get("x"), second.get("y")
                    if (
                        type(x1) is int
                        and type(y1) is int
                        and type(x2) is int
                        and type(y2) is int
                        and (x1, y1) > (x2, y2)
                    ):
                        fields = dict(row.entries)
                        fields["points"] = (second, first)
                        row = table(freeze(fields))
        return canonical_json(row)

    actual = Counter(key(row) for row in value[:-1])
    base = Counter(key(row) for row in expected)
    for outline_layer in pin_outline_layers:
        pins = _pin_preview_rows(observed, decoded, outline_layer=outline_layer)
        if pins is not None and actual == base + Counter(key(row) for row in pins):
            return True
    return False


def generated_preview(
    name: str,
    payload: bytes,
    observed: Observation,
    decoded: Decoded,
    *,
    design_name: str = "plaineda_build",
    pin_outline_layers: tuple[PreviewPinOutline, ...] = (
        "PACKAGE GEOMETRY/PLACE_BOUND_TOP",
    ),
) -> bool:
    """Verify the complete generated preview summary against independently read semantics."""
    design = dict(observed.parameters).get("paramDesign")
    if design is None:
        return False
    unit = {"mm": "Millimeters", "mil": "Mils", "in": "Inches", "um": "Microns"}[
        decoded.sources.units.name
    ]
    # Both characterized SYMBOL subtypes produce the Package QuickView label.
    # Keep the source subtype independent and refuse uncharacterized variants.
    if observed.design_type[0] == "SYMBOL":
        if observed.design_type[1].upper() not in {"PACKAGE", "SHAPE"}:
            return False
        family = "Package"
    else:
        family = observed.design_type[1].title()
    pins = len(decoded.sources.pins)
    if name == "_QuickViewJson":
        value = _quickview_json(payload)
        if not isinstance(value, Table) or {key for key, _ in value.entries} != {"design", "text"}:
            return False
        texts = value.get("text")
        if (
            not isinstance(value.get("design"), Table)
            or not isinstance(texts, Table)
            or {key for key, _ in texts.entries} != {"comps"}
        ):
            return False
        drawing = table(value.require("design"))
        if {key for key, _ in drawing.entries} != {"comps"}:
            return False
        if drawing.get("comps") != (Table(),) and not _geometry_preview(
            drawing.get("comps"), observed, decoded, pin_outline_layers=pin_outline_layers
        ):
            return False
        rows = texts.get("comps")
        if not isinstance(rows, tuple) or len(rows) != 1 or not isinstance(rows[0], Table):
            return False
        row = rows[0]
        return (
            {key for key, _ in row.entries} == {"name", "type", "units", "accuracy", "pins"}
            and row.get("name") == design_name
            and row.get("type") == family
            and row.get("units") == unit
            and type(row.get("accuracy")) is int
            and row.get("accuracy") == decoded.sources.units.accuracy
            and type(row.get("pins")) is int
            and row.get("pins") == pins
        )
    if name != "_QuickViewText":
        return False
    try:
        value = payload.decode("ascii")
    except UnicodeError:
        return False
    match = re.fullmatch(
        r"MINX=(-?\d+)\|MINY=(-?\d+)\|MAXX=(-?\d+)\|MAXY=(-?\d+)\|"
        r"BK_RED=(\d+)\|BK_GRN=(\d+)\|BK_BLU=(\d+)\|STRING=Name: ([^\r\n]+)\r?\n"
        r"Type: ([^\r\n]+)\r?\n\r?\nUnits: +([^\r\n]+)\r?\n"
        r"Accuracy: +(\d+)\r?\n\r?\nPins: (\d+)\r?\n",
        value,
    )
    return bool(
        match
        and match[8] in {"result", decoded.sources.name}
        and match[9] == family
        and match[10] == unit
        and int(match[11]) == decoded.sources.units.accuracy
        and int(match[12]) == pins
        and all(0 <= int(match[index]) <= 255 for index in (5, 6, 7))
    )
