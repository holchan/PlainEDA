"""Displayed return endpoints trace the visible authored boundary vertices."""

import shutil
import unittest
from decimal import Decimal
from pathlib import Path

from plaineda.application import Context, registry
from plaineda.core.composition import field_path
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import canonical_json, sequence, table, text
from plaineda.core.resolution import Resolver
from tests.analysis_projection_support import transpose_package
from tests.support import temporary_directory

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/analysis/board-return-projection"


class ProjectionProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(temporary_directory()) / "relocated"
        shutil.copytree(FIXTURE, self.root)
        self.study = self.root / "study.toml"
        self.api = registry()

    def load(self):
        return self.api.load(self.study, Context(Resolver(())), portable=True)

    def load_board(self):
        return self.api.load(self.root / "board.toml", Context(Resolver(())), portable=True)

    def replace(self, filename, old, new):
        path = self.root / filename
        source = path.read_text(encoding="utf-8")
        self.assertIn(old, source)
        path.write_text(source.replace(old, new), encoding="utf-8")

    def rows(self, loaded):
        return tuple(
            map(
                table,
                sequence(table(loaded.display.require("return_projection")).require("intervals")),
            )
        )

    def read(self, loaded, index, end="from"):
        reading = self.api.read(loaded, ("return_projection", f"intervals[index={index}]", end))
        facts = canonical_json(self.rows(loaded)[index])
        self.assertEqual(
            reading,
            self.api.read(loaded, ("return_projection", f"intervals[facts={facts}]", end)),
        )
        return reading

    def owners(self, reading):
        origins = getattr(reading, "origins", reading)
        return {(Path(event.source).name, ".".join(event.field)) for event in origins}

    def edge(self, filename, prefix, suffixes):
        return {(filename, f"{prefix}.{suffix}") for suffix in suffixes}

    def test_actual_opening_and_zone_edges_and_exact_intervals(self):
        loaded = self.load()
        rows = self.rows(loaded)
        self.assertEqual(
            [(row.require("from"), row.require("to"), row.require("state")) for row in rows],
            [
                ((a, 5), (b, 5), state)
                for a, b, state in (
                    (2, 6, "covered"),
                    (6, 7, "opening"),
                    (7, 8, "covered"),
                    (8, 9, "opening"),
                    (9, 13, "layer-absent"),
                    (13, 22, "covered"),
                )
            ],
        )
        expected = self.edge(
            "copper.toml",
            "shapes[index=0].voids[index=0]",
            (
                "start",
                "segments[index=2].to",
                "segments[index=3].to",
            ),
        )
        owners = self.owners(self.read(loaded, 1))
        self.assertTrue(expected <= owners, owners)
        self.assertEqual(owners, self.owners(self.read(loaded, 0, "to")))
        self.assertTrue(
            self.edge(
                "technology.toml",
                "zones[index=0].boundary",
                (
                    "start",
                    "segments[index=2].to",
                    "segments[index=3].to",
                ),
            )
            <= self.owners(self.read(loaded, 4))
        )
        self.assertEqual(rows[1].require("openings"), ("copper.shapes[index=0].voids[index=0]",))
        self.assertEqual(rows[2].require("copper"), ("copper.shapes[index=1]",))

    def test_coplanar_shapes_do_not_hide_reference_openings_or_change_selectors(self):
        copper = self.root / "copper.toml"
        original = copper.read_text(encoding="utf-8")
        baseline = {"covered": 14, "opening": 2, "layer-absent": 4, "uncovered": 0}
        for x, y in ((2, 2), (6, 4.5)):
            for reverse in (False, True):
                with self.subTest(origin=(x, y), reverse=reverse):
                    extra = (
                        '\n[[shapes]]\nnet = "GND"\nlayer = "TOP"\n'
                        '[shapes.boundary]\ntype = "path"\nclosed = true\n'
                        f'start = [{x}, {y}]\nsegments = [\n'
                        f'{{ kind = "line", to = [{x + 1}, {y}] }},\n'
                        f'{{ kind = "line", to = [{x + 1}, {y + 1}] }},\n'
                        f'{{ kind = "line", to = [{x}, {y + 1}] }},\n'
                        f'{{ kind = "line", to = [{x}, {y}] }}]\n'
                    )
                    source = original + extra
                    if reverse:
                        header, *shapes = source.split("[[shapes]]")
                        source = header + "".join("[[shapes]]" + row for row in reversed(shapes))
                    copper.write_text(source, encoding="utf-8")
                    study = (FIXTURE / "study.toml").read_text(encoding="utf-8")
                    if reverse:
                        header, first, second = study.split("[[ports]]")
                        second, sweep = second.split("[sweep]")
                        study = (
                            header + "[[ports]]" + second + "[[ports]]" + first + "[sweep]" + sweep
                        )
                    self.study.write_text(study, encoding="utf-8")
                    loaded = self.load()
                    projection = table(loaded.display.require("return_projection"))
                    self.assertEqual(dict(table(projection.require("lengths")).entries), baseline)
                    rows = self.rows(loaded)
                    opening = next(
                        row for row in rows
                        if {row.require("from"), row.require("to")} == {(6, 5), (7, 5)}
                    )
                    self.assertEqual(opening.require("state"), "opening")
                    self.assertEqual(opening.require("from"), (7, 5) if reverse else (6, 5))
                    selector, = sequence(opening.require("openings"))
                    board = self.load_board()
                    self.assertEqual(self.void_extent(board, text(selector)), (6, 10))
                    shape_path = field_path(text(selector))[:-1]
                    self.assertEqual(self.api.read(board, (*shape_path, "layer")).value, "BOTTOM")
                    end = "to" if reverse else "from"
                    owners = self.owners(self.read(loaded, rows.index(opening), end))
                    source_index = 2 if reverse else 0
                    self.assertIn(
                        ("copper.toml", f"shapes[index={source_index}].voids[index=0].start"),
                        owners,
                    )

    def test_signal_layer_must_exist_on_positive_length_stackup_spans(self):
        self.replace("technology.toml", 'layers = ["TOP", "CORE"]', 'layers = ["CORE", "BOTTOM"]')
        loaded = self.load()
        projection = table(loaded.display.require("return_projection"))
        self.assertEqual(projection.require("status"), "unavailable")
        self.assertEqual(projection.require("reason"), "signal-layer-absent")
        self.assertEqual(projection.require("width"), Decimal("0.20"))
        self.assertEqual(len(sequence(projection.require("width_scopes"))), 3)
        self.assertIsNone(projection.get("lengths"))
        field = text(projection.require("field"))
        board = self.load_board()
        self.assertEqual(self.api.read(board, field_path(field)).value, ("CORE", "BOTTOM"))
        self.assertIn(
            ("technology.toml", "stackups[index=1].layers"),
            self.owners(self.api.explain(board, field_path(field))),
        )
        self.replace("technology.toml", "[9,", "[22,")
        self.replace("technology.toml", "[13,", "[24,")
        projection = table(self.load().display.require("return_projection"))
        self.assertEqual(dict(table(projection.require("lengths")).entries), {
            "covered": 17, "opening": 3, "layer-absent": 0, "uncovered": 0,
        })

    def test_primary_signal_layer_absence_applies_outside_zones(self):
        self.replace(
            "technology.toml", 'layers = ["TOP", "CORE", "BOTTOM"]',
            'layers = ["CORE", "BOTTOM"]',
        )
        projection = table(self.load().display.require("return_projection"))
        self.assertEqual(projection.require("reason"), "signal-layer-absent")
        board = self.load_board()
        field = field_path(text(projection.require("field")))
        self.assertEqual(self.api.read(board, field).value, ("CORE", "BOTTOM"))
        self.assertIn(
            ("technology.toml", "stackups[index=0].layers"),
            self.owners(self.api.explain(board, field)),
        )
        self.replace("technology.toml", 'layers = ["TOP", "CORE"]',
                     'layers = ["TOP", "CORE", "BOTTOM"]')
        self.replace("technology.toml", "[9,", "[1,")
        self.replace("technology.toml", "[13,", "[24,")
        projection = table(self.load().display.require("return_projection"))
        self.assertEqual(dict(table(projection.require("lengths")).entries), {
            "covered": 17, "opening": 3, "layer-absent": 0, "uncovered": 0,
        })

    def test_reversed_route_and_ports_keep_physical_endpoint_owners(self):
        self.replace(
            "board.toml",
            'start_pin = "J1.1"\nend_pin = "J2.1"\nstart = [2, 5]',
            'start_pin = "J2.1"\nend_pin = "J1.1"\nstart = [22, 5]',
        )
        self.replace("board.toml", "to = [22, 5]", "to = [2, 5]")
        loaded = self.load()
        reading = self.read(loaded, 0)
        self.assertEqual(reading.value, (2, 5))
        self.assertTrue(
            {
                ("study.toml", "ports[index=0].positive"),
                ("board.toml", "routing.routes[index=0].end_pin"),
                ("board.toml", "routing.routes[index=0].segments[index=0].to"),
            }
            <= self.owners(reading)
        )
        source = self.study.read_text(encoding="utf-8")
        header, ports = source.split("[[ports]]", 1)
        first, rest = ports.split("[[ports]]", 1)
        second, sweep = rest.split("[sweep]", 1)
        self.study.write_text(
            header + "[[ports]]" + second + "[[ports]]" + first + "[sweep]" + sweep,
            encoding="utf-8",
        )
        loaded = self.load()
        self.assertEqual(self.read(loaded, 0).value, (22, 5))
        self.assertEqual(self.read(loaded, 5, "to").value, (2, 5))
        self.assertIn(
            ("study.toml", "ports[index=1].positive"), self.owners(self.read(loaded, 5, "to"))
        )

    def add_fixed_return_route(self):
        marker = "[[routing.routes]]"
        route = (
            '[[routing.routes]]\nnet = "GND"\nlayer = "TOP"\nstart = [2, 8]\n'
            "width = 0.30\nfixed = true\nsegments = [{ kind = \"line\", to = [4, 8] }]\n\n"
        )
        self.replace("board.toml", marker, route + marker)

    def swap_route_rows(self):
        path = self.root / "board.toml"
        source = path.read_text(encoding="utf-8")
        marker = "[[routing.routes]]"
        first_start = source.index(marker)
        second_start = source.index(marker, first_start + len(marker))
        copper_start = source.index("\n[copper]", second_start)
        first = source[first_start + len(marker) : second_start]
        second = source[second_start + len(marker) : copper_start]
        path.write_text(
            source[:first_start]
            + marker
            + second
            + marker
            + first
            + source[copper_start:],
            encoding="utf-8",
        )

    def test_public_route_selector_survives_authored_row_reordering(self):
        self.add_fixed_return_route()
        loaded = self.load()
        route = text(table(loaded.display.require("return_projection")).require("route"))
        board = self.load_board()
        route_path = field_path(route)
        self.assertEqual(self.api.read(board, (*route_path, "net")).value, "SIGNAL")
        self.assertEqual(self.api.read(board, (*route_path, "start_pin")).value, "J1.1")
        self.assertEqual(self.api.read(board, (*route_path, "end_pin")).value, "J2.1")
        self.assertEqual(self.api.read(board, (*route_path, "width")).value, Decimal("0.20"))
        self.assertIn(
            ("board.toml", "routing.routes[index=1].width"),
            self.owners(self.api.explain(loaded, ("return_projection", "width"))),
        )

        self.swap_route_rows()
        reordered = self.load()
        reordered_route = text(
            table(reordered.display.require("return_projection")).require("route")
        )
        self.assertEqual(reordered_route, route)
        reordered_board = self.load_board()
        reordered_path = field_path(reordered_route)
        self.assertEqual(self.api.read(reordered_board, (*reordered_path, "net")).value, "SIGNAL")
        self.assertEqual(
            self.api.read(reordered_board, (*reordered_path, "start_pin")).value, "J1.1"
        )
        self.assertEqual(
            self.api.read(reordered_board, (*reordered_path, "end_pin")).value, "J2.1"
        )
        self.assertEqual(
            self.api.read(reordered_board, (*reordered_path, "width")).value, Decimal("0.20")
        )
        self.assertIn(
            ("board.toml", "routing.routes[index=0].width"),
            self.owners(self.api.explain(reordered, ("return_projection", "width"))),
        )

    def add_shifted_void_before_original(self):
        path = self.root / "copper.toml"
        source = path.read_text(encoding="utf-8")
        first = source.index("[[shapes.voids]]")
        next_shape = source.index("\n[[shapes]]", first)
        original = source[first:next_shape]
        shifted = original.replace("[6,", "[18,").replace("[10,", "[22,")
        path.write_text(
            source[:first] + shifted + "\n" + original + source[next_shape:],
            encoding="utf-8",
        )

    def reverse_void_rows(self):
        path = self.root / "copper.toml"
        source = path.read_text(encoding="utf-8")
        marker = "[[shapes.voids]]"
        first_start = source.index(marker)
        second_start = source.index(marker, first_start + len(marker))
        next_shape = source.index("\n[[shapes]]", second_start)
        first = source[first_start + len(marker) : second_start]
        second = source[second_start + len(marker) : next_shape]
        path.write_text(
            source[:first_start] + marker + second + marker + first + source[next_shape:],
            encoding="utf-8",
        )

    def void_extent(self, board, selector):
        path = field_path(selector)
        start = self.api.read(board, (*path, "start")).value
        segment_rows = sequence(self.api.read(board, (*path, "segments")).value)
        points = [start]
        for index, _ in enumerate(segment_rows):
            points.append(
                self.api.read(board, (*path, f"segments[index={index}]", "to")).value
            )
        return (
            min(point[0] for point in points),
            max(point[0] for point in points),
        )

    def test_opening_selectors_follow_inspected_voids_and_authored_edges(self):
        self.add_shifted_void_before_original()
        loaded = self.load()
        board = self.load_board()
        rows = self.rows(loaded)
        selected = {
            row.require("from")[0]: row
            for row in rows
            if row.require("from")[0] in (6, 18) and row.require("from")[1] == 5
        }
        self.assertEqual(set(selected), {6, 18})
        for x in (6, 18):
            opening, = sequence(selected[x].require("openings"))
            self.assertEqual(self.void_extent(board, text(opening)), (x, x + 4))

        first_intervals = tuple(selected[x] for x in (6, 18))
        first_owners = self.owners(
            self.api.explain(
                loaded,
                ("return_projection", f"intervals[index={rows.index(selected[6])}]", "from"),
            )
        )
        self.assertIn(
            ("copper.toml", "shapes[index=0].voids[index=1].start"), first_owners
        )
        self.assertEqual(
            dict(
                table(table(loaded.display.require("return_projection")).require("lengths")).entries
            ),
            {"covered": 10, "opening": 6, "layer-absent": 4, "uncovered": 0},
        )

        self.reverse_void_rows()
        reordered = self.load()
        reordered_board = self.load_board()
        reordered_rows = self.rows(reordered)
        reordered_selected = {
            row.require("from")[0]: row
            for row in reordered_rows
            if row.require("from")[0] in (6, 18) and row.require("from")[1] == 5
        }
        self.assertEqual(tuple(reordered_selected[x] for x in (6, 18)), first_intervals)
        for x in (6, 18):
            opening, = sequence(reordered_selected[x].require("openings"))
            self.assertEqual(self.void_extent(reordered_board, text(opening)), (x, x + 4))
        reordered_owners = self.owners(
            self.api.explain(
                reordered,
                (
                    "return_projection",
                    f"intervals[index={reordered_rows.index(reordered_selected[6])}]",
                    "from",
                ),
            )
        )
        self.assertIn(
            ("copper.toml", "shapes[index=0].voids[index=0].start"), reordered_owners
        )
        self.assertEqual(
            dict(
                table(
                    table(reordered.display.require("return_projection")).require("lengths")
                ).entries
            ),
            {"covered": 10, "opening": 6, "layer-absent": 4, "uncovered": 0},
        )

    def test_coincident_visible_and_hidden_opening_edges(self):
        for right, index, visible in ((9, 4, True), (13, 5, False)):
            with self.subTest(right=right):
                copper = (FIXTURE / "copper.toml").read_text(encoding="utf-8")
                (self.root / "copper.toml").write_text(
                    copper.replace("[10,", f"[{right},"), encoding="utf-8"
                )
                owners = self.owners(self.read(self.load(), index))
                opening = self.edge(
                    "copper.toml",
                    "shapes[index=0].voids[index=0]",
                    (
                        "segments[index=0].to",
                        "segments[index=1].to",
                    ),
                )
                self.assertEqual(opening <= owners, visible, owners)
                self.assertTrue(any(name == "technology.toml" for name, _ in owners))

    def test_moving_zone_exposes_opening_far_edge(self):
        self.replace("technology.toml", "[9,", "[11,")
        loaded = self.load()
        self.assertEqual(self.read(loaded, 4).value, (10, 5))
        self.assertTrue(
            self.edge(
                "copper.toml",
                "shapes[index=0].voids[index=0]",
                (
                    "segments[index=0].to",
                    "segments[index=1].to",
                ),
            )
            <= self.owners(self.read(loaded, 4))
        )
        self.assertEqual(
            dict(
                table(table(loaded.display.require("return_projection")).require("lengths")).entries
            ),
            {"covered": 15, "opening": 3, "layer-absent": 2, "uncovered": 0},
        )

    def test_each_captured_input_refuses_mutation(self):
        loaded = self.load()
        for item in loaded.snapshot.inputs:
            with self.subTest(source=item.path.relative_to(self.root)):
                original = item.path.read_bytes()
                try:
                    item.path.write_bytes(original + b"\n# mutation\n")
                    with self.assertRaises(PlainEDAError) as caught:
                        self.read(loaded, 1)
                    self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
                    self.assertEqual(caught.exception.diagnostic.location, str(item.path))
                finally:
                    item.path.write_bytes(original)
                self.assertEqual(self.read(loaded, 1).value, (6, 5))

    def shared_reversed_explicit_ring(self):
        source = (self.root / "copper.toml").read_text(encoding="utf-8")
        first, island = source.split("[[shapes]]", 2)[1:]
        explicit = """type = "path"
closed = true
segments = [
  { type = "line", start = [6, 4], end = [6, 6] },
  { type = "line", start = [6, 6], end = [10, 6] },
  { type = "line", start = [10, 6], end = [10, 4] },
  { type = "line", start = [10, 4], end = [6, 4] },
]
"""
        first = first[: first.index('type = "path"', first.index("[[shapes.voids]]"))] + explicit
        (self.root / "shared.toml").write_text(
            'schema = "plaineda/board-copper/1"\n[[shapes]]' + island + "\n[[shapes]]" + first,
            encoding="utf-8",
        )
        (self.root / "copper.toml").write_text('ref = "shared.toml"\n', encoding="utf-8")
        self.replace("board.toml", 'file = "copper.toml"', 'ref = "copper.toml"')

    def test_shared_reversed_explicit_ring_and_canonical_shape_order(self):
        before = self.load()
        self.shared_reversed_explicit_ring()
        loaded = self.load()
        self.assertEqual(self.rows(before), self.rows(loaded))
        owners = self.owners(self.read(loaded, 1))
        self.assertTrue(
            self.edge(
                "shared.toml",
                "shapes[index=1].voids[index=0]",
                (
                    "segments[index=0].start",
                    "segments[index=0].end",
                    "segments[index=1].start",
                    "segments[index=3].end",
                ),
            )
            <= owners,
            owners,
        )
        self.assertFalse(any(name == "copper.toml" and ".voids" in field for name, field in owners))

    def test_vertical_intervals_keep_each_authored_boundary_and_port_owner(self):
        for expanded in (False, True):
            with self.subTest(expanded=expanded), temporary_directory() as root:
                shutil.copytree(FIXTURE, root / "coupon")
                self.root = root / "coupon"
                self.study = self.root / "study.toml"
                if expanded:
                    self.shared_reversed_explicit_ring()
                horizontal = self.load()
                expected = [
                    self.read(horizontal, i, end)
                    for i, _ in enumerate(self.rows(horizontal))
                    for end in ("from", "to")
                ]
                transpose_package(self.root)
                vertical = self.load()
                actual = [
                    self.read(vertical, i, end)
                    for i, _ in enumerate(self.rows(vertical))
                    for end in ("from", "to")
                ]
                for reading, baseline in zip(actual, expected, strict=True):
                    self.assertEqual(reading.value, tuple(reversed(baseline.value)))
                    self.assertEqual(self.owners(reading), self.owners(baseline))

    def test_displaced_anchor_and_out_of_range_row_refuse(self):
        with self.assertRaises(PlainEDAError) as caught:
            self.api.read(self.load(), ("return_projection", "intervals[index=6]", "from"))
        self.assertEqual(caught.exception.diagnostic.code, "FIELD_NOT_FOUND")
        self.replace("board.toml", "start = [2, 5]", "start = [3, 5]")
        with self.assertRaises(PlainEDAError) as direct:
            self.load_board()
        with self.assertRaises(PlainEDAError) as caught:
            self.load()
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_INVALID_ROUTE_ENDPOINT")
        self.assertEqual(caught.exception.diagnostic, direct.exception.diagnostic)

    def test_unavailable_geometry_and_missing_row_refuse(self):
        self.replace(
            "copper.toml",
            '[[shapes.voids]]\ntype = "path"\nclosed = true\nstart = [6, 4]\nsegments = [\n'
            '  { kind = "line", to = [10, 4] },\n  { kind = "line", to = [10, 6] },\n'
            '  { kind = "line", to = [6, 6] },\n  { kind = "line", to = [6, 4] },\n]',
            '[[shapes.voids]]\ntype = "circle"\ncenter = [8, 5]\nradius = 1',
        )
        loaded = self.load()
        self.assertEqual(
            table(loaded.display.require("return_projection")).require("status"), "unavailable"
        )
        with self.assertRaises(PlainEDAError) as caught:
            self.api.read(loaded, ("return_projection", "intervals[index=0]", "from"))
        self.assertEqual(caught.exception.diagnostic.code, "FIELD_NOT_FOUND")
