"""Branch anchors canonicalize physical paths without changing authored owners."""

import shutil
import unittest
from dataclasses import replace
from decimal import Decimal as D
from decimal import localcontext
from unittest.mock import patch

from plaineda.board import model as m
from plaineda.board import routing, source
from plaineda.board._codec import encode
from plaineda.board.comparison import compare
from plaineda.board.routing import normalize
from plaineda.board.validation import validate
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import canonical_json, dumps, freeze, table
from plaineda.core.geometry import Arc, Circle, Line, Point
from tests.support import temporary_directory


def point(x, y):
    return Point(D(x), D(y))


def route(*segments, net="N", layer="TOP", width="0.2"):
    return m.Route(net, layer, D(width), tuple(m.RouteSegment(g) for g in segments))


def board(routes):
    return replace(
        source.from_data(source.blank()),
        logical=m.BoardLogical((m.Net("N"), m.Net("OTHER"))),
        routing=m.BoardRouting(tuple(routes)),
    )


class BoardCurvedRouteSemanticsTests(unittest.TestCase):
    def setUp(self):
        self.center = point(11, 13)
        self.start = point(16, 13)
        self.joint = point(14, 17)
        self.end = point(11, 18)
        self.arc = Arc(self.start, self.end, self.center)
        self.branch = route(Line(self.joint, point(20, 19)), width="0.35")

    def test_mixed_arc_line_branch_partitions_have_one_normal_form(self):
        trunk = route(Line(point(19, 11), self.start), self.arc)
        split = route(
            Line(point(19, 11), self.start),
            Arc(self.start, self.joint, self.center),
            Arc(self.joint, self.end, self.center),
        )
        expected = normalize((split, self.branch))
        self.assertEqual(normalize((trunk, self.branch)), expected)
        self.assertEqual(len(expected), 3)
        self.assertEqual(normalize(tuple(reversed(expected))), expected)
        self.assertEqual(compare(board((trunk, self.branch)), board(expected)), ())

    def test_oblique_line_branch_partitions_have_one_normal_form(self):
        a, b, c = point(11, 13), point(14, 17), point(17, 21)
        whole = route(Line(a, c))
        split = route(Line(a, b), Line(b, c))
        self.assertEqual(normalize((whole, self.branch)), normalize((split, self.branch)))
        self.assertEqual(len(normalize((whole, self.branch))), 3)

    def test_minor_major_wrapped_and_reversed_arcs_find_only_exact_branch_anchors(self):
        ring = tuple(
            point(x, y)
            for x, y in ((16, 13), (14, 17), (11, 18), (8, 17), (6, 13), (8, 9), (11, 8), (14, 9))
        )
        for start in range(8):
            for sweep in (2, 3, 5, 7):
                for clockwise in (False, True):
                    step = -1 if clockwise else 1
                    a, b, c = (ring[(start + step * i) % 8] for i in (0, 1, sweep))
                    with self.subTest(start=start, sweep=sweep, clockwise=clockwise):
                        whole = route(Arc(a, c, self.center, clockwise))
                        split = route(
                            Arc(a, b, self.center, clockwise), Arc(b, c, self.center, clockwise)
                        )
                        branch = route(Line(b, self.center), width="0.35")
                        expected = normalize((split, branch))
                        self.assertEqual(normalize((whole, branch)), expected)
                        self.assertEqual(len(expected), 3)
                        self.assertEqual(normalize(expected), expected)

    def test_near_circle_and_outside_sweep_endpoints_do_not_bend_or_split_arc(self):
        whole = route(self.arc)
        for near in (point(14, "17.0000000000000000000000000001"), point(14, 9)):
            branch = route(Line(near, point(20, 19)))
            for precision in (6, 28, 80):
                with self.subTest(near=near, precision=precision), localcontext() as context:
                    context.prec = precision
                    result = normalize((whole, branch))
                    self.assertEqual(len(result), 2)
                    arcs = [
                        s.geometry
                        for r in result
                        for s in r.segments
                        if isinstance(s.geometry, Arc)
                    ]
                    self.assertEqual(arcs, [normalize((whole,))[0].segments[0].geometry])

    def test_independent_net_layer_and_interior_crossing_do_not_create_branch_nodes(self):
        whole = route(self.arc)
        crossing = route(Line(point(13, 16), point(15, 18)))
        for other in (
            replace(self.branch, net="OTHER"),
            replace(self.branch, layer="BOTTOM"),
            crossing,
        ):
            with self.subTest(other=other):
                expected = normalize((whole,)) + normalize((other,))
                self.assertCountEqual(normalize((whole, other)), expected)

    def test_width_overrides_survive_branch_splitting_and_changes_remain_distinct(self):
        trunk = replace(
            route(self.arc, Line(self.end, point(8, 20))),
            segments=(
                m.RouteSegment(self.arc, width=D("0.4")),
                m.RouteSegment(Line(self.end, point(8, 20))),
            ),
        )
        normalized = normalize((trunk, self.branch))
        widths = [(s.geometry, s.width or r.width) for r in normalized for s in r.segments]
        self.assertEqual(sum(isinstance(g, Arc) and w == D("0.4") for g, w in widths), 2)
        self.assertEqual(sum(isinstance(g, Line) and w == D("0.2") for g, w in widths), 1)
        changed = replace(
            trunk, segments=(replace(trunk.segments[0], width=D("0.45")), trunk.segments[1])
        )
        self.assertTrue(compare(board((trunk, self.branch)), board((changed, self.branch))))

    def test_closed_loop_selects_the_exact_rotation_and_preserves_width_changes(self):
        a, b, c, d, e = (
            point(0, 0),
            point(4, 0),
            point(8, 4),
            point(6, 10),
            point(0, 7),
        )
        center = point(4, 4)
        segments = (
            m.RouteSegment(Line(a, b)),
            m.RouteSegment(Arc(b, c, center)),
            m.RouteSegment(Line(c, d), width=D("0.35")),
            m.RouteSegment(Line(d, e)),
            m.RouteSegment(Line(e, a)),
        )
        authored = route(*[segment.geometry for segment in segments])
        authored = replace(authored, segments=segments)

        reverse = tuple(
            replace(
                segment,
                geometry=(
                    Line(segment.geometry.end, segment.geometry.start)
                    if isinstance(segment.geometry, Line)
                    else Arc(
                        segment.geometry.end,
                        segment.geometry.start,
                        segment.geometry.center,
                        not segment.geometry.clockwise,
                    )
                ),
            )
            for segment in reversed(segments)
        )
        candidates = [
            segments[index:] + segments[:index] for index in range(len(segments))
        ] + [reverse[index:] + reverse[:index] for index in range(len(reverse))]
        expected = min(
            candidates,
            key=lambda candidate: tuple(canonical_json(encode(item)) for item in candidate),
        )

        normalized = normalize((authored,))
        actual = normalized[0]
        self.assertEqual(actual.width, D("0.2"))
        self.assertEqual(
            tuple(canonical_json(encode(item)) for item in actual.segments),
            tuple(canonical_json(encode(item)) for item in expected),
        )

        repartitioned = tuple(
            m.Route("N", "TOP", D("0.2"), (segment,)) for segment in segments
        )
        self.assertEqual(normalize(repartitioned), normalized)

        moved = replace(
            authored,
            segments=(
                replace(segments[0], width=D("0.35")),
                segments[1],
                replace(segments[2], width=None),
                *segments[3:],
            ),
        )
        self.assertNotEqual(normalize((moved,)), normalized)

    def test_long_closed_traces_have_stable_data_and_linear_rotation_key_counts(self):
        rotation_key_counts = []
        for count in (16, 32):
            with self.subTest(vertices=count):
                vertices = tuple(point(i, 10 + i % 2) for i in range(count - 2)) + (
                    point(count - 3, 0),
                    point(0, 0),
                )
                segments = tuple(
                    Line(start, end)
                    for start, end in zip(vertices, vertices[1:] + vertices[:1], strict=True)
                )
                with (
                    patch.object(routing, "encode", wraps=encode) as encoded,
                    patch.object(
                        routing, "minimum_rotation_index", wraps=routing.minimum_rotation_index
                    ) as rotated,
                ):
                    normalized = normalize((route(*segments),))

                self.assertEqual(len(normalized), 1)
                surviving = len(normalized[0].segments)
                self.assertEqual(surviving, count)
                self.assertEqual(rotated.call_count, 2)
                key_sequences = tuple(call.args[0] for call in rotated.call_args_list)
                self.assertEqual(tuple(map(len, key_sequences)), (surviving, surviving))
                segment_calls = tuple(
                    call
                    for call in encoded.call_args_list
                    if isinstance(call.args[0], m.RouteSegment)
                )
                # Edge sorting encodes k segments before the two rotation traversals.
                self.assertEqual(len(segment_calls), 3 * surviving)
                rotation_calls = segment_calls[surviving:]
                self.assertEqual(
                    tuple(canonical_json(encode(call.args[0])) for call in rotation_calls),
                    key_sequences[0] + key_sequences[1],
                )
                rotation_key_counts.append(len(rotation_calls))

                expected = tuple(encode(item) for item in normalized)
                shift = count // 3
                backward = tuple(Line(segment.end, segment.start) for segment in reversed(segments))
                variants = (
                    normalize((route(*(segments[shift:] + segments[:shift])),)),
                    normalize((route(*backward),)),
                    normalize(normalized),
                )
                for actual in variants:
                    self.assertEqual(tuple(encode(item) for item in actual), expected)

        self.assertEqual(rotation_key_counts, [32, 64])
        self.assertEqual(rotation_key_counts[1], 2 * rotation_key_counts[0])

    def test_explicit_endpoint_and_managed_transition_scopes_remain_distinct(self):
        whole = route(self.arc)
        split = route(
            Arc(self.start, self.joint, self.center), Arc(self.joint, self.end, self.center)
        )
        variants = (
            {"fixed": True},
            {"dynamic_fillet": m.DynamicFilletPolicy(enabled=False)},
            {"start_pin": "U1.1"},
            {"end_via": m.ViaLocator(self.end, "V")},
        )
        for fields in variants:
            protected = replace(whole, **fields)
            with self.subTest(fields=fields):
                self.assertIn(protected, normalize((protected, self.branch)))
                self.assertNotEqual(
                    normalize((protected, self.branch)),
                    normalize((replace(split, **fields), self.branch)),
                )
        for segment in (
            replace(whole.segments[0], taper=m.Taper(D("0.4"), D("0.7"))),
            replace(whole.segments[0], static_fillet=m.StaticFillet(D("0.5"))),
            replace(whole.segments[0], route_tab=m.RouteTab("GRAFT", "CLIP_DRAWING")),
            replace(whole.segments[0], fixed=True),
        ):
            protected = replace(whole, segments=(segment,))
            with self.subTest(segment=segment):
                self.assertIn(protected, normalize((protected, self.branch)))

    def test_void_ownership_partition_equivalence_and_relocated_source_fixed_point(self):
        whole = board((route(self.arc), self.branch))
        copper = m.CopperShape(
            "N", "TOP", Circle(point(20, 19), D(3)), voids=(Circle(point(20, 19), D("0.5")),)
        )
        other = m.CopperShape(
            "OTHER", "TOP", Circle(point(40, 19), D(3)), voids=(Circle(point(40, 19), D("0.7")),)
        )
        whole = replace(whole, copper=m.BoardCopper((copper, other)))
        validate(whole)
        expected = source.data(whole)
        with temporary_directory() as root:
            first = source.write_source(whole, root / "original" / "board.toml")
            loaded = source.load(first).value
            self.assertEqual(source.data(loaded), expected)
            moved = root / "relocated"
            shutil.copytree(first.parent, moved)
            shutil.rmtree(first.parent)
            relocated = source.load(moved / "board.toml").value
            self.assertEqual(source.data(relocated), expected)
            second = source.write_source(relocated, root / "second" / "board.toml")
            self.assertEqual(source.load(second).document, expected)
            self.assertEqual(
                (moved / "board.sources" / "routing.toml").read_bytes(),
                (second.parent / "board.sources" / "routing.toml").read_bytes(),
            )
        reassigned = replace(whole, copper=m.BoardCopper((replace(copper, net="OTHER"), other)))
        self.assertTrue(compare(whole, reassigned))
        filled = replace(whole, copper=m.BoardCopper((replace(copper, voids=()), other)))
        self.assertTrue(compare(whole, filled))

    def test_inline_file_and_shared_routing_keep_partition_equivalence_and_conflict_guard(self):
        authored = board((route(self.arc), self.branch))
        expected = source.data(authored)
        routing = source.section_data("routing", authored.routing)
        with temporary_directory() as root:
            child = root / "paths.toml"
            child.write_text(dumps(routing), encoding="utf-8")
            for relationship in ("inline", "file", "ref", "compose"):
                selected = table(
                    freeze(
                        {"inline": routing}
                        if relationship == "inline"
                        else {relationship: "paths.toml", "schema": "plaineda/board-routing/1"}
                    )
                )
                if relationship == "compose":
                    selected = table(
                        freeze(
                            {
                                "compose": [{"source": "paths.toml"}],
                                "schema": "plaineda/board-routing/1",
                            }
                        )
                    )
                manifest = root / f"{relationship}.toml"
                manifest.write_text(
                    dumps(expected.with_field("routing", selected)), encoding="utf-8"
                )
                loaded = source.load(manifest).value
                self.assertEqual(source.data(loaded), expected)
                if relationship == "ref":
                    equivalent = replace(loaded, routing=authored.routing)
                    written = source.write_source(equivalent, root / "equivalent" / "board.toml")
                    reloaded = source.load(written).value
                    self.assertEqual(source.data(reloaded), expected)
                    self.assertEqual(len(reloaded.source_bindings), 1)
                    changed = replace(loaded, routing=m.BoardRouting((route(self.arc),)))
                    with self.assertRaises(PlainEDAError) as caught:
                        source.write_source(changed, root / "changed" / "board.toml")
                    self.assertEqual(
                        caught.exception.diagnostic.code, "BOARD_SHARED_SOURCE_CHANGED"
                    )

    def test_equal_width_spelling_and_reversed_partitions_are_aliases(self):
        whole = route(self.arc)
        split = replace(
            whole,
            segments=(
                m.RouteSegment(Arc(self.end, self.joint, self.center, True), width=D("0.20")),
                m.RouteSegment(Arc(self.joint, self.start, self.center, True), width=D("0.200")),
            ),
        )
        self.assertEqual(
            source.data(board((whole, self.branch))), source.data(board((split, self.branch)))
        )

    def test_taper_and_disabled_policy_survive_source_relocation(self):
        managed = replace(
            route(self.arc, Line(self.end, point(8, 20))),
            dynamic_fillet=m.DynamicFilletPolicy(enabled=False),
        )
        managed = replace(
            managed,
            segments=(
                replace(managed.segments[0], taper=m.Taper(D("0.4"), D("0.7"))),
                replace(managed.segments[1], width=D("0.4")),
            ),
        )
        authored = board((managed, self.branch))
        with temporary_directory() as root:
            path = source.write_source(authored, root / "original" / "board.toml")
            loaded = source.load(path).value
            self.assertIn(managed, loaded.routing.routes)
            moved = source.write_source(loaded, root / "moved" / "board.toml")
            shutil.rmtree(path.parent)
            self.assertEqual(source.load(moved).document, source.data(authored))
        changed = replace(
            managed,
            segments=(
                replace(managed.segments[0], taper=m.Taper(D("0.45"), D("0.7"))),
                managed.segments[1],
            ),
        )
        self.assertTrue(compare(authored, board((changed, self.branch))))

    def test_branch_duplication_and_net_reassignment_are_not_partition_aliases(self):
        original = board((route(self.arc), self.branch))
        duplicated = board((route(self.arc), self.branch, self.branch))
        reassigned = board((route(self.arc), replace(self.branch, net="OTHER")))
        self.assertTrue(compare(original, duplicated))
        self.assertTrue(compare(original, reassigned))


if __name__ == "__main__":
    unittest.main()
