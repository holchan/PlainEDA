"""Real-file Board conversion certifies each land's connection to its barrel."""

import json
from dataclasses import replace
from decimal import Decimal as D
from decimal import localcontext
from fractions import Fraction as F
from pathlib import Path

import pytest

from plaineda.board import model as m
from plaineda.board.source import load, write_source
from plaineda.board.unit_conversion import convert_board_units
from plaineda.cli import main
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Circle, Line, Point
from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId, Units
from plaineda.core.workspace import initialize_workspace
from plaineda.footprint.contacts import Drill, Pad, Padstack
from plaineda.footprint.drilling import (
    ActualHole,
    Backdrill,
    Counterbore,
    DrillSymbol,
    Manufacturing,
    Multidrill,
    Tolerance,
)


def point(x: str | int, y: str | int = 0) -> Point:
    return Point(D(x), D(y))


def bridge_board(
    *,
    plating: tuple[str, str] = ("PLATED", "PLATED"),
    right_start: str = "2.26",
    bridge: bool = True,
    offset: str | None = None,
) -> m.Board:
    recipes = []
    for index, plate in enumerate(plating):
        narrow = index == 1 and offset is not None
        recipes.append(
            Padstack(
                EntityId(f"padstack:via-{index}"),
                f"VIA_{index}",
                "THROUGH_VIA",
                Drill(
                    "CIRCLE_DRILL",
                    D(".104" if narrow else ".2"),
                    D(".104" if narrow else ".2"),
                    plate,
                    point(0),
                ),
                tuple(
                    Pad(
                        layer,
                        "REGULAR",
                        "CIRCLE",
                        D(".24" if narrow and layer == "BOTTOM" else "1"),
                        D(".24" if narrow and layer == "BOTTOM" else "1"),
                        point(offset if narrow and layer == "BOTTOM" else 0),
                    )
                    for layer in ("TOP", "BOTTOM")
                ),
            )
        )

    def route(layer: str, width: str, start: str, end: str) -> m.Route:
        return m.Route("GND", layer, D(width), (m.RouteSegment(Line(point(start), point(end))),))

    routes = (route("TOP", ".24", ".3", "2.04"), route("TOP", ".24", right_start, "4.7"))
    if bridge:
        routes += (route("BOTTOM", ".2", ".3", "4.8" if offset is not None else "4.7"),)
    return m.Board(
        EntityId("board:barrel"),
        "Barrel connectivity",
        Units("mm", 4),
        logical=m.BoardLogical(nets=(m.Net("GND"),)),
        padstacks=tuple(recipes),
        routing=m.BoardRouting(
            routes,
            tuple(
                m.Via("GND", point(x), recipe.name, "TOP", "BOTTOM")
                for x, recipe in zip((0, 5), recipes, strict=True)
            ),
        ),
    )


@pytest.mark.parametrize(
    ("plating", "bridge", "right_start", "offset", "publishes"),
    [
        (("NON_PLATED", "NON_PLATED"), True, "2.26", None, False),
        (("PLATED", "NON_PLATED"), True, "2.26", None, False),
        (("NON_PLATED", "PLATED"), True, "2.26", None, False),
        (("PLATED", "PLATED"), True, "2.26", None, True),
        (("PLATED", "PLATED"), False, "2.26", None, False),
        (("NON_PLATED", "NON_PLATED"), True, "2.24", None, True),
        (("PLATED", "PLATED"), True, "2.36", "-.16", False),
        (("PLATED", "PLATED"), True, "2.36", "-.14", True),
    ],
)
def test_convert_two_layer_barrel_path(
    tmp_path: Path, capsys, plating, bridge, right_start, offset, publishes
) -> None:
    board = bridge_board(plating=plating, bridge=bridge, right_start=right_start, offset=offset)
    source = write_source(board, tmp_path / "source" / "board.toml")
    original = load(source).value
    before = content_digest(source.parent)
    workspace, _ = initialize_workspace(tmp_path / "workspace")
    destination = tmp_path / "converted"
    reports = workspace.root / workspace.paths.analysis / "unit-conversions"
    code = main(
        [
            "convert",
            str(source),
            "--accuracy",
            "1",
            "--output",
            str(destination),
            "--workspace",
            str(workspace.root),
            "--json",
        ]
    )
    output = capsys.readouterr().out
    assert content_digest(source.parent) == before
    if not publishes:
        assert code == 1, output
        assert "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN" in output
        assert not destination.exists()
        assert not list(reports.glob("*.toml"))
        return
    assert code == 0, output
    result = json.loads(output)
    assert Path(result["report"]).is_file()
    converted = load(destination / "board.toml").value
    assert converted.units == Units("mm", 1)
    assert converted.logical == original.logical
    assert tuple(via.from_layer for via in converted.routing.vias) == ("TOP", "TOP")
    assert tuple(via.to_layer for via in converted.routing.vias) == ("BOTTOM", "BOTTOM")
    assert tuple(recipe.drill.plating for recipe in converted.padstacks) == plating
    routes = sorted(
        (route for route in converted.routing.routes if route.layer == "TOP"),
        key=lambda route: route.segments[0].geometry.start.x,
    )
    gap = F(routes[1].segments[0].geometry.start.x) - F(routes[0].segments[0].geometry.end.x)
    assert gap - F(routes[0].width) == (
        0 if right_start == "2.24" else F(".1") if offset is None else F(".2")
    )
    assert any(route.layer == "BOTTOM" for route in converted.routing.routes) == bridge
    if offset is not None:
        recipe = converted.padstacks[1]
        assert recipe.drill.width == D(".1")
        land = next(pad for pad in recipe.pads if pad.selector == "BOTTOM")
        assert land.width == D(".2")
        assert land.offset.x == D("-.1")


def test_offset_example_exact_wall_clearance() -> None:
    assert F(".16") < (F(".104") + F(".24")) / 2
    assert F(".2") > (F(".1") + F(".2")) / 2
    assert F(".1") < (F(".1") + F(".2")) / 2
    # The bottom trace cannot supply a direct bore contact at either grid.
    assert F(5) - F("4.8") > F(".104") / 2 + F(".2") / 2
    assert F(5) - F("4.8") > F(".1") / 2 + F(".2") / 2


def check_conversion(root: Path, board: m.Board, target: Units, succeeds: bool) -> None:
    source = write_source(board, root / "source" / "board.toml")
    original = load(source).value
    before = content_digest(source.parent)
    if succeeds:
        converted = convert_board_units(original, target, source_only=True)
        assert any(row.quantized for row in converted.report)
        reopened = load(write_source(converted.board, root / "target" / "board.toml")).value
        assert reopened.units == target
        assert reopened.logical == original.logical
        assert not convert_board_units(reopened, target, source_only=True).report
    else:
        with pytest.raises(PlainEDAError) as caught:
            convert_board_units(original, target, source_only=True)
        assert caught.value.diagnostic.code == "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN"
    assert content_digest(source.parent) == before


@pytest.mark.parametrize("shape", ["CIRCLE", "SQUARE", "RECTANGLE"])
@pytest.mark.parametrize("offset,succeeds", [("-.16", False), ("-.14", True)])
@pytest.mark.parametrize("axis", ["x", "y"])
def test_land_shape_and_independent_drill_offset(tmp_path, shape, offset, succeeds, axis):
    board = bridge_board(right_start="2.36", offset=offset)
    recipe = board.padstacks[1]
    # Move both offsets by the same nonzero amount; their relative distance
    # is unchanged. Each independently quantizes on its declaring grid.
    drill_offset = point(".3") if axis == "x" else point(0, ".3")
    land_offset = point(D(offset) + D(".3")) if axis == "x" else point(0, D(offset) + D(".3"))
    pads = tuple(
        replace(
            pad,
            shape=shape,
            height=D(".4") if shape == "RECTANGLE" and axis == "x" else pad.height,
            width=D(".4") if shape == "RECTANGLE" and axis == "y" else pad.width,
            offset=land_offset,
        )
        if pad.selector == "BOTTOM"
        else replace(pad, offset=drill_offset)
        for pad in recipe.pads
    )
    # A single via is sufficient to observe a partition between its two lands.
    # No route can bypass the attachment under test.
    board = replace(
        board,
        padstacks=(replace(recipe, drill=replace(recipe.drill, offset=drill_offset), pads=pads),),
        routing=m.BoardRouting(vias=(board.routing.vias[1],)),
    )
    check_conversion(tmp_path, board, Units("mm", 1), succeeds)


@pytest.mark.parametrize("shape", ["CIRCLE", "SQUARE", "RECTANGLE"])
@pytest.mark.parametrize("offset,succeeds", [("-.14", True), ("-.15", False), ("-.16", True)])
def test_wall_overlap_tangent_and_positive_clearance(tmp_path, shape, offset, succeeds):
    board = bridge_board(right_start="2.36", offset=offset)
    recipe = board.padstacks[1]
    recipe = replace(
        recipe,
        pads=tuple(
            replace(
                pad, shape=shape, width=D(".2"), height=D(".4" if shape == "RECTANGLE" else ".2")
            )
            if pad.selector == "BOTTOM"
            else pad
            for pad in recipe.pads
        ),
    )
    board = replace(board, padstacks=(board.padstacks[0], recipe))
    # Source wall radius .052: .15 offset overlaps, .16 has positive clearance.
    # Target radius .05: .15 is tangent and cannot certify a wall arc.
    check_conversion(tmp_path, board, Units("mm", 2), succeeds)


@pytest.mark.parametrize("shape", ["CIRCLE", "SQUARE", "RECTANGLE"])
@pytest.mark.parametrize("diameter,succeeds", [(".104", True), (".451", False), (".804", True)])
def test_land_inside_bore_is_separated_even_when_disks_overlap(tmp_path, shape, diameter, succeeds):
    board = bridge_board(right_start="2.36", offset="0")
    recipe = board.padstacks[1]
    recipe = replace(
        recipe,
        drill=replace(recipe.drill, width=D(diameter), height=D(diameter)),
        pads=tuple(
            replace(
                pad,
                shape=shape,
                width=D(".349"),
                height=D(".35" if shape == "RECTANGLE" else ".349"),
            )
            if pad.selector == "BOTTOM"
            else pad
            for pad in recipe.pads
        ),
    )
    board = replace(
        board, padstacks=(recipe,), routing=m.BoardRouting(vias=(board.routing.vias[1],))
    )
    # A centered .349 circle is wholly inside a .451 bore; it is already
    # separated at source. Rectangular corners still meet that wall, but
    # rounding the bore to .5 and land to .3 puts those corners inside it.
    if shape == "CIRCLE" and diameter == ".451":
        succeeds = True
    check_conversion(tmp_path, board, Units("mm", 1), succeeds)


@pytest.mark.parametrize(
    "machining",
    [
        Manufacturing(tolerance=Tolerance(D(".11"))),
        Manufacturing(actual=ActualHole(D(".2"), D(".2"), Tolerance(), Tolerance())),
        Manufacturing(counter=Counterbore(D(".4"), D(".1"), Tolerance(), False)),
        Manufacturing(backdrill=Backdrill(D(".4"), DrillSymbol())),
        Manufacturing(multidrill=Multidrill(1, 2, D(".1"), D(0), False)),
        Manufacturing(nonstandard="OTHER_DRILL"),
    ],
)
@pytest.mark.parametrize("plating", ["PLATED", "NON_PLATED"])
def test_uncertain_machining_never_certifies_target_barrel(tmp_path, machining, plating):
    board = bridge_board(plating=(plating, plating), right_start="2.36")
    board = replace(
        board,
        padstacks=tuple(
            replace(recipe, drill=replace(recipe.drill, manufacturing=machining))
            for recipe in board.padstacks
        ),
    )
    check_conversion(tmp_path, board, Units("mm", 1), plating == "NON_PLATED")


def test_drill_display_and_tool_name_do_not_change_plain_barrel(tmp_path):
    board = bridge_board()
    board = replace(
        board,
        padstacks=tuple(
            replace(
                recipe,
                drill=replace(
                    recipe.drill,
                    manufacturing=Manufacturing(tool_size="T1", symbol=DrillSymbol(characters="A")),
                ),
            )
            for recipe in board.padstacks
        ),
    )
    check_conversion(tmp_path, board, Units("mm", 1), True)


@pytest.mark.parametrize("through", [False, True])
def test_barrel_connections_respect_span_and_effective_internal_lands(tmp_path, through):
    board = bridge_board()
    board = replace(
        board,
        technology=m.BoardTechnology(
            layers=(m.Layer("TOP"), m.Layer("INNER1"), m.Layer("BOTTOM")),
            stackups=(m.Stackup("PRIMARY", ("TOP", "INNER1", "BOTTOM")),),
        ),
        padstacks=tuple(
            replace(
                recipe,
                usage="THROUGH_VIA" if through else "BBVIA",
                pads=recipe.pads + (replace(recipe.pads[0], selector="DEFAULT_INTERNAL"),),
            )
            for recipe in board.padstacks
        ),
        routing=replace(
            board.routing,
            vias=tuple(
                replace(via, to_layer="BOTTOM" if through else "INNER1")
                for via in board.routing.vias
            ),
        ),
    )
    check_conversion(tmp_path, board, Units("mm", 1), through)


@pytest.mark.parametrize("kind", ["SQUARE_DRILL", "OVAL_SLOT"])
@pytest.mark.parametrize("plating", ["PLATED", "NON_PLATED"])
def test_non_circular_bore_is_possible_only_at_source(tmp_path, kind, plating):
    board = bridge_board(plating=(plating, plating), right_start="2.36")
    board = replace(
        board,
        padstacks=tuple(
            replace(recipe, drill=replace(recipe.drill, kind=kind)) for recipe in board.padstacks
        ),
    )
    check_conversion(tmp_path, board, Units("mm", 1), plating == "NON_PLATED")


def test_unsupported_land_diagnostic_retains_via_occurrence_index(tmp_path):
    board = bridge_board()
    recipe = board.padstacks[1]
    board = replace(
        board,
        padstacks=(
            board.padstacks[0],
            replace(recipe, pads=tuple(replace(pad, shape="OBLONG_X") for pad in recipe.pads)),
        ),
    )
    source = write_source(board, tmp_path / "board.toml")
    with pytest.raises(PlainEDAError) as caught:
        convert_board_units(load(source).value, Units("mm", 1), source_only=True)
    assert caught.value.diagnostic.code == "BOARD_UNIT_CONVERSION_CONNECTIVITY_UNPROVEN"
    assert "routing.vias[index=1,net=GND].layers[" in caught.value.diagnostic.location


@pytest.mark.parametrize("zone", ["absent", "away", "right-via"])
def test_barrel_land_keys_follow_each_occurrences_local_stackup(tmp_path, zone):
    board = bridge_board()
    bridge = replace(board.routing.routes[-1], layer="INNER1")
    board = replace(
        board,
        technology=m.BoardTechnology(
            layers=(m.Layer("TOP"), m.Layer("INNER1"), m.Layer("BOTTOM")),
            stackups=(
                m.Stackup("PRIMARY", ("TOP", "INNER1", "BOTTOM")),
                m.Stackup("TWO_LAYER", ("TOP", "BOTTOM")),
            ),
            zones=()
            if zone == "absent"
            else (m.Zone("TWO_LAYER", Circle(point(5 if zone == "right-via" else 20), D(1))),),
        ),
        padstacks=tuple(
            replace(
                recipe,
                pads=recipe.pads + (replace(recipe.pads[0], selector="DEFAULT_INTERNAL"),),
            )
            for recipe in board.padstacks
        ),
        routing=replace(board.routing, routes=(*board.routing.routes[:2], bridge)),
    )
    check_conversion(tmp_path, board, Units("mm", 1), zone != "right-via")


@pytest.mark.parametrize("axis", ["x", "y"])
@pytest.mark.parametrize("offset,succeeds", [("-.16", False), ("-.14", True)])
def test_barrel_proof_retains_exact_large_placement_under_small_decimal_context(
    tmp_path, axis, offset, succeeds
):
    board = bridge_board(right_start="2.36", offset=offset)
    recipe = board.padstacks[1]
    if axis == "y":
        recipe = replace(
            recipe,
            pads=tuple(
                replace(pad, offset=point(pad.offset.y, pad.offset.x)) for pad in recipe.pads
            ),
        )
    base = "1" + "0" * 60
    via = replace(board.routing.vias[1], at=point(base) if axis == "x" else point(0, base))
    board = replace(board, padstacks=(recipe,), routing=m.BoardRouting(vias=(via,)))
    with localcontext() as context:
        context.prec = 7
        context.clear_flags()
        check_conversion(tmp_path, board, Units("mm", 1), succeeds)
        assert not any(context.flags.values())
