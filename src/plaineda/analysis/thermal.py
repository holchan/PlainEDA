"""Resolve placed heat sources and explain their Board-space projection."""

from dataclasses import replace
from pathlib import Path

from plaineda.analysis import power_map as power_maps
from plaineda.analysis.model import PowerMap, ThermalPowerMapStudy
from plaineda.analysis.source import SCHEMA, fail, fields, load_board, location, required, text
from plaineda.board import model as board_model
from plaineda.board import source as board_source
from plaineda.board.placement import component_point_position_mm
from plaineda.core.composition import field_part, field_path, lookup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, canonical_json, freeze, sequence, table
from plaineda.core.geometry import Point
from plaineda.core.provenance import Provenance, explain
from plaineda.core.source_graph import Ref, SourceGraph

_THERMAL_ROOT_FIELDS = frozenset({"schema", "kind", "board", "power_map"})
_THERMAL_BINDING_FIELDS = frozenset({"component", "ref"})


def _power_position(
    board: board_model.Board,
    component: board_model.Component,
    point: Point,
    path: Path,
    field: str,
) -> Point:
    try:
        return component_point_position_mm(board, component, point)
    except PlainEDAError as error:
        if error.diagnostic.code != "INVALID_NUMBER":
            raise
        fail(
            "INVALID_NUMBER",
            "A projected Board coordinate is outside the supported finite range.",
            path,
            field,
            "Use block coordinates and placement whose Board coordinates remain representable.",
        )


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
    local = power_maps.resolve(target, graph)
    owner = graph.owner(document, target)
    if local.footprint != component.footprint:
        fail(
            "REFERENCE_ID_MISMATCH",
            f"Power map Footprint {local.footprint!r} does not match "
            f"component {component.refdes!r}.",
            owner,
            "footprint",
            "Use the exact Footprint identity placed on the selected Board component.",
        )
    blocks = tuple(
        replace(
            block,
            center=_power_position(
                board, component, block.center, owner, f"blocks[{index}].origin"
            ),
            corners=tuple(
                _power_position(board, component, point, owner, f"blocks[{index}].origin")
                for point in block.corners
            ),
        )
        for index, block in enumerate(local.blocks)
    )
    return replace(local, locator=locator, blocks=blocks)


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


def _power_map_document(study: ThermalPowerMapStudy, *, source: bool) -> Table:
    local = power_maps.document(study.power_map)
    values = {key: value for key, value in local.entries if key != "schema"}
    values["blocks"] = tuple(
        Table(
            tuple(
                (key, value) for key, value in table(row).entries if key not in {"origin", "size"}
            )
        )
        for row in sequence(local.require("blocks"))
    )
    values["component"] = study.component
    values["side"] = next(
        item.side.value
        for item in study.board.placement.components
        if item.refdes == study.component
    )
    values["frame"] = "board-xy"
    if source:
        values["source"] = str(study.power_map.path)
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
