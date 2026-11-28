"""Route normalization must not repair unequal authored arc radii."""

import shutil
import unittest
from dataclasses import replace
from decimal import Decimal as D
from decimal import localcontext

from plaineda.board import model as m
from plaineda.board import source
from plaineda.board.comparison import compare
from plaineda.board.routing import normalize
from plaineda.board.validation import validate
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Arc, Point
from tests.support import temporary_directory


def point(x, y):
    return Point(D(x), D(y))


def route(joint="4"):
    center = point(0, 0)
    start, middle, end = point(5, 0), point(0, joint), point(-5, 0)
    return m.Route(
        "N",
        "TOP",
        D("0.2"),
        (m.RouteSegment(Arc(start, middle, center)), m.RouteSegment(Arc(middle, end, center))),
    )


def board(selected):
    return replace(
        source.from_data(source.blank()),
        logical=m.BoardLogical((m.Net("N"),)),
        routing=m.BoardRouting((selected,)),
    )


class BoardRouteArcRadiusTests(unittest.TestCase):
    def assert_invalid_arc(self, operation, location="routing.routes[0].segments[0]"):
        with self.assertRaises(PlainEDAError) as caught:
            operation()
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_INVALID_ROUTE_ARC")
        self.assertEqual(caught.exception.diagnostic.location, location)

    def test_unequal_radii_refuse_before_a_joint_can_disappear(self):
        for operation in (
            lambda: normalize((route(),)),
            lambda: board(route()),
        ):
            with self.subTest(operation=operation):
                self.assert_invalid_arc(operation)

    def test_protected_scopes_and_direction_do_not_bypass_radius_validation(self):
        original = route()
        reverse = replace(
            original,
            segments=tuple(
                replace(s, geometry=Arc(s.geometry.end, s.geometry.start, s.geometry.center, True))
                for s in reversed(original.segments)
            ),
        )
        for selected in (
            original,
            reverse,
            replace(original, fixed=True),
            replace(original, start_pin="U1.1"),
            replace(original, dynamic_fillet=m.DynamicFilletPolicy(enabled=False)),
            replace(
                original,
                segments=(replace(original.segments[0], fixed=True), original.segments[1]),
            ),
        ):
            with self.subTest(selected=selected):
                self.assert_invalid_arc(lambda selected=selected: normalize((selected,)))

    def test_radius_comparison_is_exact_and_reports_the_authored_position(self):
        invalid = route("5.0000000000000000000000000001")
        valid = route("5")
        second_invalid = replace(
            valid,
            segments=(
                valid.segments[0],
                m.RouteSegment(Arc(point(0, 5), point(-4, 0), point(0, 0))),
            ),
        )
        for precision in (6, 28, 80):
            with self.subTest(precision=precision), localcontext() as context:
                context.prec = precision
                self.assert_invalid_arc(
                    lambda: normalize((valid, invalid)), "routing.routes[1].segments[0]"
                )
                self.assert_invalid_arc(
                    lambda: normalize((valid, second_invalid)), "routing.routes[1].segments[1]"
                )

    def test_literal_owned_and_shared_source_refusals_leave_inputs_untouched(self):
        root_text = """schema="plaineda/board/1"
id="arc-radius"
name="Arc radius"
units="mm"
accuracy=4
[logical]
schema="plaineda/board-logical/1"
nets=[{name="N"}]
[routing]
"""
        routing = """schema="plaineda/board-routing/1"
[[routes]]
net="N"
layer="TOP"
width=0.2
start=[5,0]
segments=[
  {kind="arc",to=[0,4],center=[0,0],clockwise=false},
  {kind="arc",to=[-5,0],center=[0,0],clockwise=false},
]
"""
        with temporary_directory() as root:
            child = root / "routes.toml"
            child.write_text(routing, encoding="utf-8")
            for relationship in ("inline", "file", "ref"):
                manifest = root / f"{relationship}.toml"
                body = (
                    routing.replace("[[routes]]", "[[routing.routes]]")
                    if relationship == "inline"
                    else f'{relationship}="routes.toml"\n'
                )
                manifest.write_text(root_text + body, encoding="utf-8")
                before = {p: p.read_bytes() for p in (manifest, child)}
                with self.subTest(relationship=relationship):
                    self.assert_invalid_arc(lambda manifest=manifest: source.load(manifest))
                    self.assertEqual({p: p.read_bytes() for p in before}, before)

    def test_exact_arcs_still_merge_and_reconstruct_from_relocated_source(self):
        original = board(route("5"))
        expected = normalize(original.routing.routes)
        self.assertEqual(sum(len(r.segments) for r in expected), 1)
        validate(original)
        with temporary_directory() as root:
            first = source.write_source(original, root / "original" / "board.toml")
            loaded = source.load(first).value
            moved = source.write_source(loaded, root / "relocated" / "board.toml")
            shutil.rmtree(first.parent)
            self.assertEqual(source.load(moved).document, source.data(original))
            self.assertEqual(compare(original, loaded), ())


if __name__ == "__main__":
    unittest.main()
