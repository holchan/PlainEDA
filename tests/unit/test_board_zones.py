"""Zone names are optional semantic labels, independent of native object locators."""

import io
import json
import shutil
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from decimal import Decimal as D
from decimal import Inexact, Rounded, localcontext
from pathlib import Path as FilePath

import pytest

from plaineda.application import Context, registry
from plaineda.board import model as m
from plaineda.board.source import blank, data, from_data
from plaineda.cli import main
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import sequence, table
from plaineda.core.geometry import Circle, Line, Path, Point
from plaineda.core.resolution import Resolver


def rectangle():
    a, b, c, d = (Point(D(x), D(y)) for x, y in ((10, 10), (40, 10), (40, 30), (10, 30)))
    return Path((Line(a, b), Line(b, c), Line(c, d), Line(d, a)), True)


class BoardZoneNameTests(unittest.TestCase):
    def test_name_is_optional_but_an_explicit_empty_name_is_invalid(self):
        self.assertIsNone(m.Zone("FLEX", rectangle()).name)
        for name in ("", "  ", "invalid\nname"):
            with self.subTest(name=name), self.assertRaises(PlainEDAError):
                m.Zone("FLEX", rectangle(), name=name)

    def test_explicit_name_survives_source_without_an_additional_identity(self):
        technology = m.BoardTechnology(
            layers=(m.Layer("TOP"), m.Layer("BOTTOM")),
            stackups=(m.Stackup("PRIMARY", ("TOP", "BOTTOM")), m.Stackup("FLEX", ("TOP",))),
            zones=(m.Zone("FLEX", rectangle(), name="FLEX_TAIL"),),
        )
        authored = replace(from_data(blank()), technology=technology)
        document = data(authored)
        restored = from_data(document)
        self.assertEqual(restored.technology.zones[0].name, "FLEX_TAIL")
        self.assertEqual(data(restored), document)

    def test_duplicate_explicit_names_are_rejected(self):
        technology = m.BoardTechnology(
            layers=(m.Layer("TOP"), m.Layer("BOTTOM")),
            stackups=(m.Stackup("PRIMARY", ("TOP", "BOTTOM")),),
            zones=(m.Zone("PRIMARY", rectangle(), name="REGION"),) * 2,
        )
        with self.assertRaises(PlainEDAError) as caught:
            replace(from_data(blank()), technology=technology)
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_DUPLICATE_KEY")


FIXTURE = FilePath(__file__).resolve().parents[1] / "fixtures/analysis/board-return-connectivity"


def zone(name, stackup, box):
    x0, y0, x1, y1 = box
    label = f"name = {json.dumps(name)}\n" if name is not None else ""
    return (
        f'\n[[zones]]\n{label}stackup = "{stackup}"\n'
        f'boundary = {{ type = "path", closed = true, start = [{x0}, {y0}], segments = ['
        f'{{ kind = "line", to = [{x1}, {y0}] }}, {{ kind = "line", to = [{x1}, {y1}] }}, '
        f'{{ kind = "line", to = [{x0}, {y1}] }}, {{ kind = "line", to = [{x0}, {y0}] }}] }}\n'
    )


def package(root, first, second, stackup="FLEX", layers='"TOP", "BOTTOM"', reverse=False):
    shutil.copytree(FIXTURE, root, dirs_exist_ok=True)
    technology = root / "coupon/board.sources/technology.toml"
    rows = (first, second)
    with technology.open("a", encoding="utf-8") as stream:
        if stackup != "PRIMARY":
            stream.write(f'\n[[stackups]]\nname = "{stackup}"\nlayers = [{layers}]\n')
        stream.write("".join(reversed(rows) if reverse else rows))
    return root / "board-return-connectivity/board.toml", technology


def composed_package(root, first, second, reverse=False):
    board, technology = package(root, first, second, reverse=reverse)
    source = board.read_text(encoding="utf-8")
    source = source.replace(
        '[technology]\nref = "../coupon/board.sources/technology.toml"',
        '[technology]\nschema = "plaineda/board-technology/1"\n'
        '[[technology.compose]]\nsource = "../coupon/board.sources/technology.toml"',
    )
    board.write_text(source, encoding="utf-8")
    return board, technology


def cli(*args):
    out = io.StringIO()
    with redirect_stdout(out):
        code = main([*(str(arg) for arg in args), "--json"])
    return code, json.loads(out.getvalue())


def load_study(board):
    return registry().load(board.with_name("study.toml"), Context(Resolver(())), portable=True)


@pytest.mark.parametrize("reverse", (False, True))
@pytest.mark.parametrize(
    ("stackup", "layers"),
    (
        ("PRIMARY", '"TOP", "BOTTOM"'),
        ("FLEX", '"TOP", "CORE", "BOTTOM"'),
        ("FLEX", '"BOTTOM"'),
        ("FLEX", '"TOP"'),
    ),
)
def test_public_overlap_is_independent_of_stackup_and_order(tmp_path, reverse, stackup, layers):
    board, technology = package(
        tmp_path,
        zone("A", "PRIMARY", (8, 4, 14, 6)),
        zone("B", stackup, (12, "4.5", 17, "5.5")),
        stackup,
        layers,
        reverse,
    )
    before = technology.read_bytes()
    code, reply = cli("validate", board)
    assert code != 0
    assert reply["error"] == "BOARD_ZONE_INTERIOR_OVERLAP"
    with pytest.raises(PlainEDAError) as caught:
        load_study(board)
    assert caught.value.diagnostic.code == reply["error"]
    assert caught.value.diagnostic.location == reply["location"]
    for name in ("A", "B"):
        assert f"{technology}: zones[name={name}].boundary" in reply["location"]
    assert technology.read_bytes() == before


@pytest.mark.parametrize("reverse", (False, True))
@pytest.mark.parametrize("name", ("A; B", "A]x", 'A"\\x'))
def test_punctuated_zone_names_keep_both_source_boundaries(tmp_path, reverse, name):
    board, technology = package(
        tmp_path,
        zone(name, "FLEX", (8, 4, 14, 6)),
        zone("B", "FLEX", (12, "4.5", 17, "5.5")),
        reverse=reverse,
    )
    code, reply = cli("validate", board)
    assert code != 0 and reply["error"] == "BOARD_ZONE_INTERIOR_OVERLAP"
    expected = f'{technology}: zones[name={json.dumps(name)}].boundary'
    assert expected in reply["location"]
    assert f"{technology}: zones[name=B].boundary" in reply["location"]
    with pytest.raises(PlainEDAError) as caught:
        load_study(board)
    assert caught.value.diagnostic.location == reply["location"]
    assert expected in caught.value.diagnostic.location


@pytest.mark.parametrize("reverse", (False, True))
def test_unnamed_referenced_zone_reports_indices_in_source_order(tmp_path, reverse):
    board, technology = package(
        tmp_path,
        zone(None, "FLEX", (8, 4, 14, 6)),
        zone("A; B", "FLEX", (12, "4.5", 17, "5.5")),
        reverse=reverse,
    )
    code, reply = cli("validate", board)
    assert code != 0 and reply["error"] == "BOARD_ZONE_INTERIOR_OVERLAP"
    unnamed_index = 1 if reverse else 0
    assert f"{technology}: zones[index={unnamed_index}].boundary" in reply["location"]
    assert f'{technology}: zones[name="A; B"].boundary' in reply["location"]
    with pytest.raises(PlainEDAError) as caught:
        load_study(board)
    assert caught.value.diagnostic.location == reply["location"]


@pytest.mark.parametrize("reverse", (False, True))
def test_composed_technology_keeps_punctuated_leaf_origins(tmp_path, reverse):
    board, technology = composed_package(
        tmp_path,
        zone("A; B", "FLEX", (8, 4, 14, 6)),
        zone("A]x", "FLEX", (12, "4.5", 17, "5.5")),
        reverse=reverse,
    )
    code, reply = cli("validate", board)
    assert code != 0 and reply["error"] == "BOARD_ZONE_INTERIOR_OVERLAP"
    for name in ("A; B", "A]x"):
        assert f'{technology}: zones[name={json.dumps(name)}].boundary' in reply["location"]
    assert reply["location"].count(f"{technology}:") == 2
    with pytest.raises(PlainEDAError) as caught:
        load_study(board)
    assert caught.value.diagnostic.location == reply["location"]


@pytest.mark.parametrize("reverse", (False, True))
@pytest.mark.parametrize("box", ((9, "4.5", 13, "5.5"), (8, 4, 14, 6), (12, 7, 17, 9)))
def test_nested_coincident_off_route_and_unnamed_ref(tmp_path, reverse, box):
    first = (8, 6, 14, 8) if box[1] == 7 else (8, 4, 14, 6)
    board, technology = package(
        tmp_path,
        zone(None, "PRIMARY", first),
        zone(None, "PRIMARY", box),
        stackup="PRIMARY",
        reverse=reverse,
    )
    code, reply = cli("validate", board)
    assert code != 0 and reply["error"] == "BOARD_ZONE_INTERIOR_OVERLAP"
    with pytest.raises(PlainEDAError) as caught:
        load_study(board)
    assert caught.value.diagnostic.location == reply["location"]
    for index in (0, 1):
        assert f"{technology}: zones[index={index}].boundary" in reply["location"]


@pytest.mark.parametrize("reverse", (False, True))
def test_shared_edge_preserves_projection_and_joint_why(tmp_path, reverse):
    board, technology = package(
        tmp_path,
        zone("A", "PRIMARY", (8, 4, 14, 6)),
        zone("B", "FLEX", (14, "4.5", 17, "5.5")),
        layers='"TOP"',
        reverse=reverse,
    )
    assert cli("validate", board)[0] == 0
    study = load_study(board)
    projection = table(study.display.require("return_projection"))
    lengths = table(projection.require("lengths"))
    assert lengths.require("covered") == 17
    assert lengths.require("layer-absent") == 3
    rows = tuple(table(row) for row in sequence(projection.require("intervals")))
    index = next(i for i, row in enumerate(rows) if row.require("to") == (D(14), D(5)))
    code, reply = cli(
        "why", board.with_name("study.toml"), f"return_projection.intervals[index={index}].to"
    )
    assert code == 0
    fields = {
        origin["field"] for origin in reply["origins"] if origin.get("source") == str(technology)
    }
    for row in (0, 1):
        assert any(field.startswith(f"zones[index={row}].boundary.") for field in fields)


@pytest.mark.parametrize(
    "box,refuses", (((14, 6, 17, 8), False), (("13.9999", "4.5", 17, "5.5"), True))
)
def test_corner_and_one_grid_step_with_decimal_traps(tmp_path, box, refuses):
    board, _ = package(
        tmp_path, zone("A", "PRIMARY", (8, 4, 14, 6)), zone("B", "PRIMARY", box), stackup="PRIMARY"
    )
    with localcontext() as context:
        context.prec = 2
        context.traps[Inexact] = context.traps[Rounded] = True
        context.clear_flags()
        code, reply = cli("validate", board)
        if refuses:
            assert code != 0 and reply["error"] == "BOARD_ZONE_INTERIOR_OVERLAP"
            with pytest.raises(PlainEDAError, match="interiors must be disjoint"):
                load_study(board)
        else:
            assert code == 0
            load_study(board)
        assert not any(context.flags.values())


def test_nonrectangular_overlapping_bounds_keep_existing_support():
    triangle = Path(
        (
            Line(Point(D(10), D(10)), Point(D(40), D(10))),
            Line(Point(D(40), D(10)), Point(D(10), D(30))),
            Line(Point(D(10), D(30)), Point(D(10), D(10))),
        ),
        True,
    )
    for boundary in (triangle, Circle(Point(D(20), D(20)), D(20))):
        technology = m.BoardTechnology(
            zones=(m.Zone("PRIMARY", rectangle()), m.Zone("PRIMARY", boundary))
        )
        authored = replace(from_data(blank()), technology=technology)
        document = data(authored)
        assert data(from_data(document)) == document
