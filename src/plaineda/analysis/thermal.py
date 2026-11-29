"""Resolve placed heat sources and explain their Board-space projection."""

from decimal import Decimal, DecimalException, localcontext
from fractions import Fraction
from pathlib import Path
from typing import cast

from plaineda.analysis.model import PowerBlock, PowerMap, ThermalPowerMapStudy
from plaineda.analysis.quantities import decimal_from_rational
from plaineda.analysis.source import SCHEMA, fail, fields, load_board, location, required, text
from plaineda.board import model as board_model
from plaineda.board import source as board_source
from plaineda.board.placement import component_point_position_mm
from plaineda.core.composition import field_part, field_path, lookup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, canonical_json, freeze, sequence, table
from plaineda.core.geometry import Point
from plaineda.core.provenance import Provenance, explain
from plaineda.core.source_graph import Ref, SourceGraph

_THERMAL_ROOT_FIELDS = frozenset({"schema", "kind", "board", "power_map"})
_THERMAL_BINDING_FIELDS = frozenset({"component", "ref"})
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


def _power_product(value: Decimal, scale: Decimal, path: Path, field: str) -> Decimal:
    try:
        with localcontext() as context:
            context.prec = max(
                context.prec, len(value.as_tuple().digits) + len(scale.as_tuple().digits)
            )
            result = value * scale
    except DecimalException:
        fail(
            "INVALID_NUMBER",
            "The value is outside the supported finite range after conversion or arithmetic.",
            path,
            field,
            "Use finite values whose converted and derived quantities remain representable.",
        )
    if not result.is_finite() or (value and scale and not result):
        fail(
            "INVALID_NUMBER",
            "The value is outside the supported finite range after conversion or arithmetic.",
            path,
            field,
            "Use finite values whose converted and derived quantities remain representable.",
        )
    return result


def _power_sum(left: Decimal, right: Decimal, path: Path, field: str) -> Decimal:
    if not left:
        return right
    if not right:
        return left
    left_exponent = cast(int, left.as_tuple().exponent)
    right_exponent = cast(int, right.as_tuple().exponent)
    precision = max(left.adjusted(), right.adjusted()) - min(left_exponent, right_exponent) + 1
    try:
        with localcontext() as context:
            context.prec = max(context.prec, precision)
            result = left + right
    except DecimalException:
        fail(
            "INVALID_NUMBER",
            "The sum is outside the supported finite range.",
            path,
            field,
            "Use finite values whose sum remains exactly representable.",
        )
    if not result.is_finite():
        fail(
            "INVALID_NUMBER",
            "The sum is outside the supported finite range.",
            path,
            field,
            "Use finite values whose sum remains exactly representable.",
        )
    return result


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


def _power_map(
    locator: str,
    path: Path,
    field: str,
    board: board_model.Board,
    component: board_model.Component,
    graph: SourceGraph,
) -> PowerMap:
    try:
        target = graph.locator(locator, path)
        graph.record(str(path), str(target), "ref")
        document = graph.resolve_table(
            Ref(locator), owner=path, expected_schema="plaineda/power-map/1"
        )
    except PlainEDAError as error:
        diagnostic = error.diagnostic
        raise PlainEDAError(
            diagnostic.code,
            diagnostic.message,
            location(path, field),
            diagnostic.remedy or "Restore the declared portable power-map source.",
        ) from error
    owner = graph.owner(document, target)
    fields(document, _POWER_MAP_FIELDS, owner)
    footprint = text(required(document, "footprint", owner), owner, "footprint")
    if footprint != component.footprint:
        fail(
            "REFERENCE_ID_MISMATCH",
            f"Power map Footprint {footprint!r} does not match component {component.refdes!r}.",
            owner,
            "footprint",
            "Use the exact Footprint identity placed on the selected Board component.",
        )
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
    total_power = Decimal(0)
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
        total_power = _power_sum(total_power, power, owner, f"{prefix}.power")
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
            component_point_position_mm(board, component, Point(x, y))
            for x, y in ((left, bottom), (right, bottom), (right, top), (left, top))
        )
        center_local = Point(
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
        center = component_point_position_mm(board, component, center_local)
        blocks.append(PowerBlock(name, origin, size, power, area, density, center, corners))
    return PowerMap(
        target.resolve(),
        locator,
        document,
        footprint,
        frame,
        length_unit,
        power_unit,
        total_power,
        tuple(blocks),
    )


def resolve(path: Path, graph: SourceGraph) -> ThermalPowerMapStudy:
    source = graph.resolve_table(path, expected_schema=SCHEMA, allow_compose=False)
    path = graph.owner(source, path)
    fields(source, _THERMAL_ROOT_FIELDS, path)
    kind = text(required(source, "kind", path), path, "kind")
    if kind != "thermal-power-map":
        fail("UNSUPPORTED_ANALYSIS_KIND", f"Analysis kind {kind!r} is not supported.", path, "kind")
    locator = text(required(source, "board", path), path, "board")
    board_path, board = load_board(locator, path, graph)
    binding = table(required(source, "power_map", path), location(path, "power_map"))
    fields(binding, _THERMAL_BINDING_FIELDS, path, "power_map")
    component = text(required(binding, "component", path, "power_map"), path, "power_map.component")
    matches = tuple(item for item in board.placement.components if item.refdes == component)
    if len(matches) != 1:
        fail(
            "COMPONENT_NOT_FOUND",
            f"Placed Board component {component!r} is not uniquely declared.",
            path,
            "power_map.component",
            "Select one exact placed Board refdes.",
        )
    ref = text(required(binding, "ref", path, "power_map"), path, "power_map.ref")
    power_map = _power_map(ref, path, "power_map.ref", board, matches[0], graph)
    return ThermalPowerMapStudy(
        path.resolve(), board_path.resolve(), locator, source, board, component, power_map
    )


def _point_document(point: Point) -> tuple[Decimal, Decimal]:
    return point.x, point.y


def _power_map_document(study: ThermalPowerMapStudy, *, source: bool) -> Table:
    power_map = study.power_map
    by_name = sorted(power_map.blocks, key=lambda item: item.name)
    ratios = {
        block.name: Fraction(block.power) / Fraction(block.area) for block in by_name
    }
    peak_ratio = max(ratios.values(), default=Fraction(0))
    peak, _ = decimal_from_rational(
        peak_ratio, round_terminating_over_limit=True
    )
    blocks_list: list[dict[str, object]] = []
    for block in by_name:
        density, density_rounded = decimal_from_rational(
            ratios[block.name], round_terminating_over_limit=True
        )
        blocks_list.append(
            {
                "name": block.name,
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
    peaks = tuple(
        name for name in sorted(ratios) if peak_ratio > 0 and ratios[name] == peak_ratio
    )
    values: dict[str, object] = {
        "component": study.component,
        "footprint": power_map.footprint,
        "side": next(
            item.side.value
            for item in study.board.placement.components
            if item.refdes == study.component
        ),
        "frame": "board-xy",
        "length_unit": "mm",
        "area_unit": "mm2",
        "power_unit": "W",
        "density_unit": "W/mm2",
        "total_power": total,
        "peak_density": peak,
        "peak_blocks": peaks,
        "blocks": blocks,
    }
    if source:
        values["source"] = str(power_map.path)
    return table(freeze(values))


def semantic(study: ThermalPowerMapStudy) -> Table:
    board = board_source.data(study.board)
    raw_logical = board.get("logical")
    if raw_logical is not None:
        logical = table(raw_logical)
        pins_by_net = {
            net.name: tuple(sorted(net.pins, key=lambda value: (value.casefold(), value)))
            for net in study.board.logical.nets
        }
        nets = tuple(
            table(net).with_field("pins", pins_by_net[str(table(net).require("name"))])
            for net in sequence(logical.get("nets"), "Nets")
        )
        board = board.with_field("logical", logical.with_field("nets", nets))
    return table(
        freeze(
            {
                "schema": SCHEMA,
                "kind": "thermal-power-map",
                "board": board,
                "power_map": _power_map_document(study, source=False),
            }
        )
    )


def inspection(study: ThermalPowerMapStudy) -> Table:
    thermal_issue = table(
        freeze(
            {
                "code": "NATIVE_EXECUTION_UNQUALIFIED",
                "location": location(study.path, "kind"),
                "message": "No thermal solver profile is qualified.",
                "remedy": "Inspect the power map offline; qualify a thermal backend "
                "before execution.",
            }
        )
    )
    return table(
        freeze(
            {
                "schema": SCHEMA,
                "kind": "thermal-power-map",
                "board": study.board_locator,
                "board_source": str(study.board_path),
                "power_map": _power_map_document(study, source=True),
                "output": {"temperature": {"status": "unavailable"}},
                "readiness": {"status": "blocked", "issues": (thermal_issue,)},
            }
        )
    )


def provenance(
    study: ThermalPowerMapStudy,
    owner: Path,
    graph: SourceGraph,
    display: Table,
    path: tuple[str, ...],
) -> tuple[Provenance, ...]:
    if len(path) < 2 or field_part(path[0]) != ("power_map", ""):
        return explain(graph, graph.document(owner), path, owner)
    map_path = study.power_map.path

    def map_field(field: str) -> tuple[Provenance, ...]:
        return explain(
            graph, graph.document(map_path), field_path(field), map_path, category="shared-ref"
        )

    def study_field(field: str) -> tuple[Provenance, ...]:
        return explain(graph, graph.document(owner), field_path(field), owner)

    def board_field(field: str) -> tuple[Provenance, ...]:
        return explain(
            graph,
            graph.document(study.board_path),
            field_path(field),
            study.board_path,
        )

    def block_fields(name: str, *fields: str) -> list[Provenance]:
        selector = f"blocks[name={canonical_json(name)}]"
        return [event for field in fields for event in map_field(f"{selector}.{field}")]

    def all_block_fields(*fields: str) -> list[Provenance]:
        return [
            event for block in study.power_map.blocks for event in block_fields(block.name, *fields)
        ]

    def selected_placement(field: str) -> tuple[Provenance, ...]:
        return board_field(
            f"placement.components[refdes={canonical_json(study.component)}].{field}"
        )

    def unique(origins: list[Provenance]) -> tuple[Provenance, ...]:
        return tuple(dict.fromkeys(origins))

    field, selector = field_part(path[1])
    if field == "blocks":
        if selector:
            row = lookup(display, path[:2])
            if not isinstance(row, Table):
                raise PlainEDAError(
                    "FIELD_NOT_FOUND", "Resolved field does not exist.", ".".join(path)
                )
            names = (str(row.require("name")),)
        else:
            names = tuple(block.name for block in study.power_map.blocks)
        leaf = field_part(path[2])[0] if len(path) > 2 else None
        origins: list[Provenance] = []
        for name in names:
            if leaf in (None, "name"):
                origins.extend(block_fields(name, "name"))
            if leaf in (None, "power", "density", "density_rounded"):
                origins.extend(block_fields(name, "power"))
            if leaf in (None, "center", "corners"):
                origins.extend(block_fields(name, "origin"))
            if leaf in (None, "area", "density", "density_rounded", "center", "corners"):
                origins.extend(block_fields(name, "size"))
        if leaf in (None, "power", "density", "density_rounded"):
            origins.extend(map_field("power_unit"))
        if leaf in (None, "area", "density", "density_rounded", "center", "corners"):
            origins.extend(map_field("length_unit"))
        if leaf in (None, "center", "corners"):
            origins.extend(study_field("power_map.component"))
            origins.extend(board_field("units"))
            for placement_field in ("at", "side", "rotation"):
                origins.extend(selected_placement(placement_field))
        return unique(origins)

    if field == "component":
        return study_field("power_map.component")
    if field == "footprint":
        return unique([*map_field("footprint"), *selected_placement("footprint")])
    if field == "side":
        return selected_placement("side")
    if field in {"length_unit", "area_unit"}:
        return map_field("length_unit")
    if field in {"power_unit", "density_unit"}:
        return map_field("power_unit")
    if field == "frame":
        return map_field("frame")
    if field == "source":
        return study_field("power_map.ref")
    if field == "total_power":
        return unique([*all_block_fields("power"), *map_field("power_unit")])
    if field in {"peak_density", "peak_blocks"}:
        return unique(
            [
                *all_block_fields("power", "size"),
                *(all_block_fields("name") if field == "peak_blocks" else ()),
                *map_field("power_unit"),
                *map_field("length_unit"),
            ]
        )
    return explain(graph, graph.document(owner), path, owner)


def summary_rows(document: Table) -> tuple[tuple[str, str], ...]:
    power_map = table(document.require("power_map"))
    rows = [
        ("Board source", str(document.require("board_source"))),
        ("Component", str(power_map.require("component"))),
        ("Total power", f"{power_map.require('total_power')} W"),
        (
            "Peak density",
            f"{power_map.require('peak_density')} W/mm2",
        ),
        (
            "Peak blocks",
            ", ".join(str(item) for item in sequence(power_map.require("peak_blocks"))),
        ),
    ]
    for raw in sequence(power_map.require("blocks")):
        block = table(raw)
        rows.append(
            (
                "Power block",
                f"{block.require('name')}: {block.require('power')} W, "
                f"{block.require('density')} W/mm2 at {block.require('center')} "
                f"(density_rounded={block.require('density_rounded')})",
            )
        )
    return tuple(rows)
