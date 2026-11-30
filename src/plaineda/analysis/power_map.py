"""Decode and explain Footprint-local rectangular power maps independently of a Board."""

from decimal import Decimal
from fractions import Fraction
from pathlib import Path

from plaineda.analysis.model import PowerBlock, PowerMap
from plaineda.analysis.quantities import decimal_from_rational
from plaineda.analysis.source import fail, fields, location, required, text
from plaineda.core.composition import field_part, field_path, lookup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, canonical_json, freeze, sequence, table
from plaineda.core.geometry import Point
from plaineda.core.provenance import Provenance, explain
from plaineda.core.source_graph import SourceGraph
from plaineda.core.values import decimal_from_fraction, number

SCHEMA = "plaineda/power-map/1"
_POWER_MAP_FIELDS = frozenset(
    {"schema", "footprint", "frame", "length_unit", "power_unit", "blocks"}
)
_POWER_BLOCK_FIELDS = frozenset({"name", "origin", "size", "power"})
_POWER_LENGTH_SCALE = {
    "um": Decimal("0.001"),
    "mm": Decimal(1),
    "cm": Decimal(10),
    "mil": Decimal("0.0254"),
    "in": Decimal("25.4"),
}
_POWER_SCALE = {"uW": Decimal("0.000001"), "mW": Decimal("0.001"), "W": Decimal(1)}


def _power_number(value: Value, path: Path, field: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (Decimal, int)):
        fail(
            "INVALID_NUMBER",
            "Expected a finite decimal number.",
            path,
            field,
            "Use a finite decimal number without quotes or boolean values.",
        )
    number = Decimal(value)
    if not number.is_finite():
        fail(
            "INVALID_NUMBER",
            "Expected a finite decimal number.",
            path,
            field,
            "Use a finite decimal number without quotes or boolean values.",
        )
    return number


def _power_decimal(value: Fraction, path: Path, field: str, quantity: str = "value") -> Decimal:
    try:
        return number(decimal_from_fraction(value))
    except PlainEDAError:
        fail(
            "INVALID_NUMBER",
            f"The {quantity} is outside the supported finite range after conversion or arithmetic.",
            path,
            field,
            "Use finite values whose converted and derived quantities remain representable.",
        )


def _power_product(value: Decimal, scale: Decimal, path: Path, field: str) -> Decimal:
    return _power_decimal(Fraction(value) * Fraction(scale), path, field)


def _power_sum(left: Decimal, right: Decimal, path: Path, field: str) -> Decimal:
    return _power_decimal(Fraction(left) + Fraction(right), path, field)


def _power_pair(value: Value, path: Path, field: str) -> tuple[Decimal, Decimal]:
    values = sequence(value, location(path, field))
    if len(values) != 2:
        fail(
            "EXPECTED_PAIR",
            "Expected exactly two finite coordinates.",
            path,
            field,
            "Provide exactly two finite coordinates in the declared unit.",
        )
    return tuple(_power_number(item, path, field) for item in values)  # type: ignore[return-value]


def resolve(path: Path, graph: SourceGraph) -> PowerMap:
    """Resolve one standalone or referenced map in its declared local frame."""
    document = graph.resolve_table(path, expected_schema=SCHEMA)
    owner = graph.owner(document, path)
    fields(document, _POWER_MAP_FIELDS, owner)
    footprint = text(required(document, "footprint", owner), owner, "footprint")
    frame = text(required(document, "frame", owner), owner, "frame")
    if frame != "footprint-xy":
        fail(
            "UNSUPPORTED_MAP_FRAME",
            "Only the footprint-xy power-map frame is supported.",
            owner,
            "frame",
            'Use frame = "footprint-xy".',
        )
    length_unit = text(required(document, "length_unit", owner), owner, "length_unit")
    if length_unit not in _POWER_LENGTH_SCALE:
        fail(
            "UNKNOWN_UNIT",
            f"Unknown unit token {length_unit!r}.",
            owner,
            "length_unit",
            "Choose um, mm, cm, mil, or in.",
        )
    power_unit = text(required(document, "power_unit", owner), owner, "power_unit")
    if power_unit not in _POWER_SCALE:
        fail(
            "UNKNOWN_UNIT",
            f"Unknown unit token {power_unit!r}.",
            owner,
            "power_unit",
            "Choose uW, mW, or W.",
        )
    rows = sequence(required(document, "blocks", owner), location(owner, "blocks"))
    if not rows:
        fail(
            "EMPTY_POWER_MAP",
            "A power map needs at least one block.",
            owner,
            "blocks",
            "Add at least one named rectangular power block.",
        )
    length_scale = _POWER_LENGTH_SCALE[length_unit]
    power_scale = _POWER_SCALE[power_unit]
    blocks: list[PowerBlock] = []
    bounds: list[tuple[Decimal, Decimal, Decimal, Decimal]] = []
    names: set[str] = set()
    total_power = Fraction(0)
    for index, raw in enumerate(rows):
        row = table(raw, location(owner, f"blocks[{index}]"))
        prefix = f"blocks[{index}]"
        fields(row, _POWER_BLOCK_FIELDS, owner, prefix)
        name = text(required(row, "name", owner, prefix), owner, f"{prefix}.name")
        if not name.strip():
            fail(
                "INVALID_BLOCK_NAME",
                "A block name must be nonempty.",
                owner,
                f"{prefix}.name",
                "Give each block a nonempty name.",
            )
        if name in names:
            fail(
                "DUPLICATE_BLOCK_NAME",
                "Block names must be unique.",
                owner,
                f"{prefix}.name",
                "Give each power block a distinct name.",
            )
        names.add(name)
        raw_origin = _power_pair(required(row, "origin", owner, prefix), owner, f"{prefix}.origin")
        origin = (
            _power_product(raw_origin[0], length_scale, owner, f"{prefix}.origin"),
            _power_product(raw_origin[1], length_scale, owner, f"{prefix}.origin"),
        )
        raw_size = _power_pair(required(row, "size", owner, prefix), owner, f"{prefix}.size")
        size = (
            _power_product(raw_size[0], length_scale, owner, f"{prefix}.size"),
            _power_product(raw_size[1], length_scale, owner, f"{prefix}.size"),
        )
        if size[0] <= 0 or size[1] <= 0:
            fail(
                "NONPOSITIVE_BLOCK_SIZE",
                "Block dimensions must be positive.",
                owner,
                f"{prefix}.size",
                "Set both block dimensions to positive finite lengths.",
            )
        power = _power_product(
            _power_number(required(row, "power", owner, prefix), owner, f"{prefix}.power"),
            power_scale,
            owner,
            f"{prefix}.power",
        )
        if power < 0:
            fail(
                "NEGATIVE_BLOCK_POWER",
                "Block power must be nonnegative.",
                owner,
                f"{prefix}.power",
                "Use a nonnegative dissipated-power value.",
            )
        total_power += Fraction(power)
        left, bottom = origin
        right = _power_sum(left, size[0], owner, f"{prefix}.origin")
        top = _power_sum(bottom, size[1], owner, f"{prefix}.origin")
        if not right.is_finite() or not top.is_finite() or right <= left or top <= bottom:
            fail(
                "INVALID_NUMBER",
                "Block bounds must remain finite and have positive extent.",
                owner,
                f"{prefix}.origin",
                "Use finite coordinates whose block bounds remain distinct and representable.",
            )
        if any(
            max(left, old_left) < min(right, old_right)
            and max(bottom, old_bottom) < min(top, old_top)
            for old_left, old_bottom, old_right, old_top in bounds
        ):
            fail(
                "POWER_BLOCK_OVERLAP",
                "Power blocks cannot overlap over a positive area.",
                owner,
                f"{prefix}.origin",
                "Move the later block so its positive-area rectangle does not overlap "
                "an earlier block.",
            )
        bounds.append((left, bottom, right, top))
        area = _power_product(size[0], size[1], owner, f"{prefix}.size")
        if area <= 0:
            fail(
                "INVALID_NUMBER",
                "Block area must remain positive after unit conversion.",
                owner,
                f"{prefix}.size",
                "Use positive dimensions whose converted area remains representable.",
            )
        try:
            density, _ = decimal_from_rational(
                Fraction(power) / Fraction(area), round_terminating_over_limit=True
            )
        except PlainEDAError as error:
            if error.diagnostic.code != "INVALID_NUMBER":
                raise
            fail(
                "INVALID_NUMBER",
                "Block power density is outside the supported finite range.",
                owner,
                f"{prefix}.power",
                "Choose finite power and size values whose density remains representable.",
            )
        corners = tuple(
            Point(x, y) for x, y in ((left, bottom), (right, bottom), (right, top), (left, top))
        )
        center = Point(
            _power_sum(
                left,
                _power_product(size[0], Decimal("0.5"), owner, f"{prefix}.size"),
                owner,
                f"{prefix}.origin",
            ),
            _power_sum(
                bottom,
                _power_product(size[1], Decimal("0.5"), owner, f"{prefix}.size"),
                owner,
                f"{prefix}.origin",
            ),
        )
        blocks.append(PowerBlock(name, origin, size, power, area, density, center, corners))
    return PowerMap(
        path.resolve(),
        str(path),
        document,
        footprint,
        frame,
        length_unit,
        power_unit,
        _power_decimal(total_power, owner, "blocks", "total power"),
        tuple(blocks),
    )


def _point_document(point: Point) -> tuple[Decimal, Decimal]:
    return point.x, point.y


def document(power_map: PowerMap) -> Table:
    """Publish normalized geometry, exact powers and consistently rounded densities."""
    by_name = sorted(power_map.blocks, key=lambda item: item.name)
    ratios = {block.name: Fraction(block.power) / Fraction(block.area) for block in by_name}
    peak_ratio = max(ratios.values(), default=Fraction(0))
    peak, _ = decimal_from_rational(peak_ratio, round_terminating_over_limit=True)
    blocks_list: list[dict[str, object]] = []
    for block in by_name:
        density, density_rounded = decimal_from_rational(
            ratios[block.name], round_terminating_over_limit=True
        )
        blocks_list.append(
            {
                "name": block.name,
                "origin": block.origin,
                "size": block.size,
                "area": block.area,
                "power": block.power,
                "density": density,
                "density_rounded": density_rounded,
                "center": _point_document(block.center),
                "corners": tuple(_point_document(point) for point in block.corners),
            }
        )
    blocks = tuple(blocks_list)
    total = power_map.total_power
    peaks = tuple(name for name in sorted(ratios) if peak_ratio > 0 and ratios[name] == peak_ratio)
    values: dict[str, object] = {
        "schema": SCHEMA,
        "footprint": power_map.footprint,
        "frame": "footprint-xy",
        "length_unit": "mm",
        "area_unit": "mm2",
        "power_unit": "W",
        "density_unit": "W/mm2",
        "total_power": total,
        "peak_density": peak,
        "peak_blocks": peaks,
        "blocks": blocks,
    }
    return table(freeze(values))


def provenance(
    graph: SourceGraph,
    owner: Path,
    display: Table,
    path: tuple[str, ...],
) -> tuple[Provenance, ...]:
    """Trace normalized and derived readings through the operation's source graph."""

    def source_field(field: str) -> tuple[Provenance, ...]:
        return explain(graph, graph.document(owner), field_path(field), owner)

    def block_fields(name: str, *fields: str) -> list[Provenance]:
        selector = f"blocks[name={canonical_json(name)}]"
        return [event for field in fields for event in source_field(f"{selector}.{field}")]

    def all_block_fields(*fields: str) -> list[Provenance]:
        return [
            event
            for raw in sequence(display.require("blocks"))
            for event in block_fields(str(table(raw).require("name")), *fields)
        ]

    def unique(origins: list[Provenance]) -> tuple[Provenance, ...]:
        return tuple(dict.fromkeys(origins))

    field, selector = field_part(path[0]) if path else ("", "")
    if field == "blocks":
        if selector:
            row = lookup(display, path[:1])
            if not isinstance(row, Table):
                raise PlainEDAError(
                    "FIELD_NOT_FOUND", "Resolved field does not exist.", ".".join(path)
                )
            names = (str(row.require("name")),)
        else:
            names = tuple(
                str(table(raw).require("name")) for raw in sequence(display.require("blocks"))
            )
        leaf = field_part(path[1])[0] if len(path) > 1 else None
        origins: list[Provenance] = []
        for name in names:
            if leaf in (None, "name"):
                origins.extend(block_fields(name, "name"))
            if leaf in (None, "power", "density", "density_rounded"):
                origins.extend(block_fields(name, "power"))
            if leaf in (None, "origin", "center", "corners"):
                origins.extend(block_fields(name, "origin"))
            if leaf in (None, "size", "area", "density", "density_rounded", "center", "corners"):
                origins.extend(block_fields(name, "size"))
        if leaf in (None, "power", "density", "density_rounded"):
            origins.extend(source_field("power_unit"))
        if leaf in (
            None,
            "origin",
            "size",
            "area",
            "density",
            "density_rounded",
            "center",
            "corners",
        ):
            origins.extend(source_field("length_unit"))
        return unique(origins)
    if field in {"length_unit", "area_unit"}:
        return source_field("length_unit")
    if field == "density_unit":
        return unique([*source_field("power_unit"), *source_field("length_unit")])
    if field == "total_power":
        return unique([*all_block_fields("power"), *source_field("power_unit")])
    if field in {"peak_density", "peak_blocks"}:
        return unique(
            [
                *all_block_fields("power", "size"),
                *(all_block_fields("name") if field == "peak_blocks" else ()),
                *source_field("power_unit"),
                *source_field("length_unit"),
            ]
        )
    return explain(graph, graph.document(owner), path, owner)


def summary_rows(document: Table) -> tuple[tuple[str, str], ...]:
    """Render local readings with their normalized dimensional units."""
    rows = [
        ("Footprint", str(document.require("footprint"))),
        ("Frame", str(document.require("frame"))),
        ("Total power", f"{document.require('total_power')} W"),
        ("Peak density", f"{document.require('peak_density')} W/mm2"),
        ("Peak blocks", ", ".join(map(str, sequence(document.require("peak_blocks"))))),
    ]
    for raw in sequence(document.require("blocks")):
        block = table(raw)
        rows.append(
            (
                "Power block",
                f"{block.require('name')}: origin={block.require('origin')} mm, "
                f"size={block.require('size')} mm, center={block.require('center')} mm; "
                f"{block.require('power')} W, {block.require('area')} mm2, "
                f"{block.require('density')} W/mm2 "
                f"(density_rounded={block.require('density_rounded')})",
            )
        )
    return tuple(rows)
