"""Exact axis-aligned port neighborhood values and validated source boundary."""

from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import NoReturn

from plaineda.core.comparison import Change
from plaineda.core.comparison import compare as compare_documents
from plaineda.core.composition import field_part, field_path, selector_parts
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, canonical_json, format_key, freeze, table
from plaineda.core.values import decimal_from_fraction

SCHEMA = "plaineda/port-geometry/1"
LENGTH = {
    "um": Fraction(1, 1000),
    "mm": Fraction(1),
    "mil": Fraction(127, 5000),
    "in": Fraction(127, 5),
}
type XYZ = tuple[Fraction, ...]


def fail(code: str, location: str, *related: str) -> NoReturn:
    """Refuse an unsupported or invalid authored port definition."""
    raise PlainEDAError(
        code,
        "Invalid lumped-port geometry or selection. " + "; ".join(related),
        location,
        "Edit the located source: use a unique interior pick and two opposite whole-edge "
        "contacts, with no other metal or assigned surface touching. " + "; ".join(related),
    )


def record(value: Value | None, keys: tuple[str, ...], location: str) -> Table:
    """Validate a closed record before decoding it."""
    if not isinstance(value, Table):
        fail("EXPECTED_TABLE", location)
    for key in keys:
        if value.get(key) is None:
            fail("MISSING_FIELD", location + ("" if location.endswith(":") else ".") + key)
    for key, _ in value.entries:
        if key not in keys:
            fail(
                "UNKNOWN_AUTHORED_FIELD",
                location + ("" if location.endswith(":") else ".") + format_key(key),
            )
    return value


def array(value: Value | None, location: str) -> tuple[Value, ...]:
    """Validate an authored array."""
    if not isinstance(value, tuple):
        fail("EXPECTED_ARRAY", location)
    return value


def triple(value: Value | None, location: str) -> tuple[Value, ...]:
    """Validate an XYZ triple."""
    result = array(value, location)
    if len(result) != 3:
        fail("EXPECTED_XYZ", location)
    return result


@dataclass(frozen=True)
class Box:
    """Closed exact bounds in millimeters, with two or three positive spans."""

    low: XYZ
    high: XYZ

    @property
    def axes(self) -> tuple[int, ...]:
        return tuple(i for i in range(3) if self.low[i] < self.high[i])

    def intersection(self, other: "Box") -> "Box | None":
        """Retain boundary-only contacts as nonempty intersections."""
        low = tuple(map(max, self.low, other.low))
        high = tuple(map(min, self.high, other.high))
        return Box(low, high) if all(a <= b for a, b in zip(low, high, strict=True)) else None

    def contains(self, point: XYZ) -> bool:
        """Test closed containment before relative-interior selection."""
        return all(a <= p <= b for a, p, b in zip(self.low, point, self.high, strict=True))


def bounds(value: Value, scale: Fraction, dimensions: int, location: str) -> Box:
    """Decode one solid or sheet rectangle with exact length scaling."""
    row = record(value, ("min", "max"), location)
    corners: list[XYZ] = []
    for key in ("min", "max"):
        values = triple(row.get(key), location + "." + key)
        corner: list[Fraction] = []
        for v in values:
            if isinstance(v, bool) or not isinstance(v, int | Decimal):
                fail("INVALID_NUMBER", location + "." + key)
            number = Decimal(v)
            if not number.is_finite():
                fail("INVALID_NUMBER", location + "." + key)
            if len(number.as_tuple().digits) > 128 or abs(number.adjusted()) > 100:
                fail("QUANTITY_OUT_OF_RANGE", location + "." + key)
            corner.append(Fraction(number) * scale)
        corners.append(tuple(corner))
    box = Box(corners[0], corners[1])
    if len(box.axes) != dimensions or any(a > b for a, b in zip(box.low, box.high, strict=True)):
        fail("INVALID_GEOMETRY_BOUNDS", location)
    return box


@dataclass(frozen=True)
class PortGeometry:
    """Complete declared neighborhood, retaining authored face-row order."""

    path: Path
    document: Table
    conductors: tuple[tuple[str, Box], ...]
    sheets: tuple[tuple[str, tuple[Box, ...]], ...]


def parse(document: Table, path: Path) -> PortGeometry:
    """Validate the complete bounded port-geometry source."""
    record(document, ("schema", "length_unit", "conductors", "sheets"), str(path) + ":")
    if document.get("schema") != SCHEMA:
        fail("SCHEMA_MISMATCH", f"{path}:schema")
    unit = document.get("length_unit")
    if not isinstance(unit, str) or unit not in LENGTH:
        fail("UNKNOWN_UNIT", f"{path}:length_unit")
    metals = document.get("conductors")
    sheets = document.get("sheets")
    if not isinstance(metals, Table):
        fail("EXPECTED_TABLE", f"{path}:conductors")
    if not isinstance(sheets, Table):
        fail("EXPECTED_TABLE", f"{path}:sheets")
    scale = LENGTH[unit]
    conductors = tuple(
        (name, bounds(row, scale, 3, f"{path}:conductors.{format_key(name)}"))
        for name, row in metals.entries
    )
    faces: list[tuple[str, tuple[Box, ...]]] = []
    for name, value in sheets.entries:
        location = f"{path}:sheets.{format_key(name)}"
        row = record(value, ("faces",), location)
        faces.append(
            (
                name,
                tuple(
                    bounds(face, scale, 2, f"{location}.faces[{i}]")
                    for i, face in enumerate(array(row.get("faces"), location + ".faces"))
                ),
            )
        )
    return PortGeometry(path, document, conductors, tuple(faces))


def _box_document(value: Box) -> Table:
    return table(
        freeze(
            {
                "min": tuple(map(decimal_from_fraction, value.low)),
                "max": tuple(map(decimal_from_fraction, value.high)),
            }
        )
    )


def _canonical_face_ordinals(faces: tuple[Box, ...]) -> tuple[int, ...]:
    return tuple(
        index
        for index, _ in sorted(
            enumerate(faces), key=lambda item: canonical_json(_box_document(item[1]))
        )
    )


def _face_documents(faces: tuple[Box, ...], *, sort_faces: bool) -> tuple[Table, ...]:
    order = _canonical_face_ordinals(faces) if sort_faces else tuple(range(len(faces)))
    return tuple(_box_document(faces[index]) for index in order)


def document(geometry: PortGeometry, *, sort_faces: bool = True) -> Table:
    """Normalize a standalone neighborhood independently of face order and units."""

    return table(
        freeze(
            {
                "schema": SCHEMA,
                "length_unit": "mm",
                "conductors": {name: _box_document(value) for name, value in geometry.conductors},
                "sheets": {
                    name: {"faces": _face_documents(faces, sort_faces=sort_faces)}
                    for name, faces in geometry.sheets
                },
            }
        )
    )


def compare(
    before: Table,
    after: Table,
    before_inspection: Table,
    after_inspection: Table,
    before_path: Path,
    after_path: Path,
) -> tuple[Change, ...]:
    """Compare normalized geometry and bind each changed side to its authored inspection row."""
    left = parse(before_inspection, before_path)
    right = parse(after_inspection, after_path)
    left_faces = {name: _canonical_face_ordinals(faces) for name, faces in left.sheets}
    right_faces = {name: _canonical_face_ordinals(faces) for name, faces in right.sheets}

    def selected_path(path: str, face_orders: dict[str, tuple[int, ...]]) -> str | None:
        parts = tuple(field_part(item) for item in field_path(path))
        fields = tuple(name for name, _ in parts)
        if len(parts) == 3 and fields[0] == "conductors" and fields[2] in {"min", "max"}:
            _, selector = parts[2]
            _, explicit, selected = selector_parts(selector) if selector else ("", False, "")
            if not selector or explicit or not selected.isdecimal():
                return None
            return f"conductors.{format_key(fields[1])}.{fields[2]}[index={selected}]"
        if len(parts) not in {3, 4} or fields[0] != "sheets" or fields[2] != "faces":
            return None
        _, face_selector = parts[2]
        _, explicit, selected = selector_parts(face_selector) if face_selector else ("", False, "")
        if not face_selector or explicit or not selected.isdecimal():
            return None
        canonical_index = int(selected)
        authored = face_orders.get(fields[1], ())
        if canonical_index >= len(authored):
            return None
        query = f"sheets.{format_key(fields[1])}.faces[index={authored[canonical_index]}]"
        if len(parts) == 3:
            return query
        if fields[3] not in {"min", "max"}:
            return None
        _, coordinate_selector = parts[3]
        _, coordinate_explicit, coordinate = (
            selector_parts(coordinate_selector) if coordinate_selector else ("", False, "")
        )
        if not coordinate_selector or coordinate_explicit or not coordinate.isdecimal():
            return None
        return f"{query}.{fields[3]}[index={coordinate}]"

    changes: list[Change] = []
    for change in compare_documents(before, after):
        before_field = selected_path(change.path, left_faces) if change.before is not None else None
        after_field = selected_path(change.path, right_faces) if change.after is not None else None
        changes.append(Change(change.path, change.before, change.after, before_field, after_field))
    return tuple(changes)
