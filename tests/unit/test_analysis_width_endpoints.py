"""Width-scope endpoints trace active Region edges independently of copper."""

import shutil
import unittest
from decimal import Decimal
from pathlib import Path

from plaineda.application import Context, registry
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import canonical_json, sequence, table
from plaineda.core.resolution import Resolver
from tests.analysis_projection_support import transpose_package
from tests.support import temporary_directory

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/analysis/board-return-projection"
ROUTE = "routing.routes[index=0]"
GEOMETRY = "shapes[index=0].geometry"


class WidthEndpointTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(temporary_directory()) / "relocated"
        shutil.copytree(FIXTURE, self.root)
        self.study = self.root / "study.toml"
        self.api = registry()

    def replace(self, filename, old, new):
        path = self.root / filename
        content = path.read_text(encoding="utf-8")
        self.assertIn(old, content)
        path.write_text(content.replace(old, new), encoding="utf-8")

    def load(self):
        return self.api.load(self.study, Context(Resolver(())), portable=True)

    def projection(self, loaded):
        return table(loaded.display.require("return_projection"))

    def scopes(self, loaded):
        return tuple(map(table, sequence(self.projection(loaded).require("width_scopes"))))

    def read(self, loaded, index, end="from"):
        reading = self.api.read(loaded, ("return_projection", f"width_scopes[index={index}]", end))
        facts = canonical_json(self.scopes(loaded)[index])
        self.assertEqual(
            reading,
            self.api.read(loaded, ("return_projection", f"width_scopes[facts={facts}]", end)),
        )
        return reading

    def owners(self, reading):
        return {(Path(event.source).name, ".".join(event.field)) for event in reading.origins}

    def region(self, name, *suffixes, geometry=GEOMETRY, filename="constraints.toml"):
        return {(filename, f'regions[name="{name}"].{geometry}.{s}') for s in suffixes}

    def centerline(self):
        return {
            ("study.toml", "board"),
            ("board.toml", f"{ROUTE}.start"),
            ("board.toml", f"{ROUTE}.segments[index=0].to"),
        }

    def endpoint_at(self, loaded, x, vertical=False):
        readings = [
            self.read(loaded, i, end)
            for i, row in enumerate(self.scopes(loaded))
            for end in ("from", "to")
            if row.require(end) == ((5, x) if vertical else (x, 5))
        ]
        self.assertTrue(readings)
        for reading in readings[1:]:
            self.assertEqual(reading.origins, readings[0].origins)
        return readings[0]

    def assert_copper_unchanged(self, before, after):
        for key in ("intervals", "lengths", "width"):
            self.assertEqual(
                self.projection(before).require(key), self.projection(after).require(key)
            )
        self.assertEqual(
            dict(table(self.projection(after).require("lengths")).entries),
            {"covered": 14, "opening": 2, "layer-absent": 4, "uncovered": 0},
        )

    def test_overlap_exact_owners_and_extent_edit(self):
        loaded = self.load()
        self.assertEqual(self.endpoint_at(loaded, 8).value, (8, 5))
        self.assertEqual(
            self.owners(self.endpoint_at(loaded, 8)),
            self.centerline() | self.region("JOIN", "origin"),
        )
        self.assertEqual(
            self.owners(self.endpoint_at(loaded, 12)),
            self.centerline() | self.region("NECK", "origin", "size"),
        )
        self.replace("constraints.toml", "size = [8, 4]", "size = [9, 4]")
        extended = self.load()
        self.assert_copper_unchanged(loaded, extended)
        self.assertEqual(
            self.owners(self.endpoint_at(extended, 13)),
            self.centerline() | self.region("NECK", "origin", "size"),
        )
        overlap = next(row for row in self.scopes(extended) if row.require("from") == (8, 5))
        self.assertEqual(overlap.require("to"), (13, 5))
        self.assertEqual(overlap.require("precedence"), "unresolved")
        rules = tuple(map(table, sequence(overlap.require("rules"))))
        self.assertEqual(
            [
                (r.require("region"), r.require("width_min"), r.require("below_minimum"))
                for r in rules
            ],
            [("JOIN", Decimal("0.24"), True), ("NECK", Decimal("0.18"), False)],
        )

    def meeting(self, compact=False):
        self.replace("constraints.toml", "origin = [8, 4]", "origin = [12, 4]")
        rectangle = (
            'shapes = [{ layer = "CONSTRAINT REGION/OUTER_LAYERS", '
            'geometry = { type = "rectangle", origin = [12, 4], size = [8, 3] } }]'
        )
        boundary = (
            'layers = ["CONSTRAINT REGION/OUTER_LAYERS"]\n'
            'boundary = { type = "path", closed = true, '
        )
        if compact:
            boundary += (
                "start = [20, 4], segments = ["
                '{ kind = "line", to = [12, 4] }, { kind = "line", to = [12, 7] }, '
                '{ kind = "line", to = [20, 7] }, { kind = "line", to = [20, 4] }] }'
            )
        else:
            boundary += (
                "segments = ["
                '{ type = "line", start = [20, 4], end = [12, 4] }, '
                '{ type = "line", start = [12, 4], end = [12, 7] }, '
                '{ type = "line", start = [12, 7], end = [20, 7] }, '
                '{ type = "line", start = [20, 7], end = [20, 4] }] }'
            )
        self.replace("constraints.toml", rectangle, boundary)
        path = self.root / "constraints.toml"
        path.write_text(
            path.read_text(encoding="utf-8")
            + '\n[[net_classes]]\nname = "AUX"\ndomain = "physical"\n'
            + '\n[[regions]]\nname = "AUX_ONLY"\n'
            + 'shapes = [{ layer = "CONSTRAINT REGION/OUTER_LAYERS", '
            'geometry = { type = "rectangle", origin = [12, 3], size = [8, 4] } }]\n'
            + 'class_rules = [{ domain = "physical", class = "AUX", cset = "NECK_WIDTH" }]\n'
            + '\n[[regions]]\nname = "ABOVE_ROUTE"\n'
            + 'shapes = [{ layer = "CONSTRAINT REGION/OUTER_LAYERS", '
            'geometry = { type = "rectangle", origin = [12, 6], size = [8, 1] } }]\n'
            + 'class_rules = [{ domain = "physical", class = "CHANNEL", cset = "NECK_WIDTH" }]\n',
            encoding="utf-8",
        )

    def test_coincident_active_exchange_expanded_path_and_exclusions(self):
        self.meeting()
        loaded = self.load()
        expected = (
            self.centerline()
            | self.region("NECK", "origin", "size")
            | self.region(
                "JOIN",
                "segments[index=0].end",
                "segments[index=1].start",
                "segments[index=1].end",
                "segments[index=2].start",
                geometry="boundary",
            )
        )
        self.assertEqual(self.owners(self.endpoint_at(loaded, 12)), expected)
        self.replace("constraints.toml", "width_min = 0.24", "width_min = 0.20")
        equal = self.load()
        self.assertEqual(self.owners(self.endpoint_at(equal, 12)), expected)
        self.assert_copper_unchanged(loaded, equal)
        for scope in self.scopes(equal):
            for rule in map(table, sequence(scope.require("rules"))):
                self.assertIs(rule.require("below_minimum"), False)
        self.replace("constraints.toml", "[12, 4]", "[13, 4]")
        self.replace("constraints.toml", "[12, 7]", "[13, 7]")
        gap = self.load()
        self.assertEqual(
            self.owners(self.endpoint_at(gap, 12)),
            self.centerline() | self.region("NECK", "origin", "size"),
        )
        self.assertEqual(
            self.owners(self.endpoint_at(gap, 13)),
            expected - self.region("NECK", "origin", "size"),
        )
        self.assert_copper_unchanged(loaded, gap)

    def test_compact_path_shared_ref_and_reversed_ports(self):
        self.meeting(compact=True)
        (self.root / "shared.toml").write_bytes((self.root / "constraints.toml").read_bytes())
        self.replace("board.toml", 'file = "constraints.toml"', 'ref = "shared.toml"')
        loaded = self.load()
        expected = (
            self.centerline()
            | self.region(
                "NECK",
                "origin",
                "size",
                filename="shared.toml",
            )
            | self.region(
                "JOIN",
                "segments[index=0].to",
                "segments[index=1].to",
                geometry="boundary",
                filename="shared.toml",
            )
        )
        self.assertEqual(self.owners(self.endpoint_at(loaded, 12)), expected)
        header, first, second = self.study.read_text(encoding="utf-8").split("[[ports]]")
        second, sweep = second.split("[sweep]")
        self.study.write_text(
            header + "[[ports]]" + second + "[[ports]]" + first + "[sweep]" + sweep,
            encoding="utf-8",
        )
        self.replace("shared.toml", "size = [8, 4]", "size = [9, 4]")
        reversed_study = self.load()
        overlap = next(row for row in self.scopes(reversed_study) if row.require("from") == (13, 5))
        self.assertEqual(overlap.require("to"), (12, 5))
        self.assertEqual(
            self.owners(self.endpoint_at(reversed_study, 13)),
            self.centerline() | self.region("NECK", "origin", "size", filename="shared.toml"),
        )
        self.assertEqual(
            self.owners(self.endpoint_at(reversed_study, 12)),
            expected - self.region("NECK", "origin", "size", filename="shared.toml"),
        )
        self.assertTrue(
            all(
                e.category == "shared-ref"
                for e in self.endpoint_at(reversed_study, 13).origins
                if Path(e.source).name == "shared.toml"
            )
        )

    def test_clipped_and_coincident_port_edges(self):
        for vertical in (False, True):
            self.vertical_clipped_port_edges(vertical)

    def vertical_clipped_port_edges(self, vertical):
        for origin, size, edge_fields in ((1, 22, ()), (2, 20, ("origin",)), (1, 21, ())):
            with (
                self.subTest(vertical=vertical, origin=origin, size=size),
                temporary_directory() as root,
            ):
                self.root = root / "coupon"
                shutil.copytree(FIXTURE, self.root)
                self.study = self.root / "study.toml"
                path = self.root / "constraints.toml"
                content = (FIXTURE / "constraints.toml").read_text(encoding="utf-8")
                path.write_text(
                    content.replace(
                        "origin = [4, 3], size = [8, 4]",
                        f"origin = [{origin}, 3], size = [{size}, 4]",
                    ),
                    encoding="utf-8",
                )
                if vertical:
                    transpose_package(self.root)
                loaded = self.load()
                for x, port, anchor, coordinate in (
                    (2, 0, "start_pin", "start"),
                    (22, 1, "end_pin", "segments[index=0].to"),
                ):
                    suffixes = (
                        edge_fields
                        if x == 2
                        else (("origin", "size") if origin + size == 22 else ())
                    )
                    self.assertEqual(
                        self.owners(self.endpoint_at(loaded, x, vertical=vertical)),
                        {
                            ("study.toml", "board"),
                            ("study.toml", f"ports[index={port}].positive"),
                            ("board.toml", f"{ROUTE}.{anchor}"),
                            ("board.toml", f"{ROUTE}.{coordinate}"),
                        }
                        | self.region("NECK", *suffixes),
                    )

    def test_vertical_region_grid_edit_shared_edges_and_port_order(self):
        for compact in (None, False, True):
            with self.subTest(compact=compact), temporary_directory() as root:
                shutil.copytree(FIXTURE, root / "coupon")
                self.root = root / "coupon"
                self.study = self.root / "study.toml"
                if compact is not None:
                    self.meeting(compact=compact)
                (self.root / "shared.toml").write_bytes(
                    (self.root / "constraints.toml").read_bytes()
                )
                self.replace("board.toml", 'file = "constraints.toml"', 'ref = "shared.toml"')
                horizontal = self.load()
                expected = [
                    self.read(horizontal, i, end)
                    for i, _ in enumerate(self.scopes(horizontal))
                    for end in ("from", "to")
                ]
                transpose_package(self.root)
                vertical = self.load()
                actual = [
                    self.read(vertical, i, end)
                    for i, _ in enumerate(self.scopes(vertical))
                    for end in ("from", "to")
                ]
                for reading, baseline in zip(actual, expected, strict=True):
                    self.assertEqual(reading.value, tuple(reversed(baseline.value)))
                    self.assertEqual(self.owners(reading), self.owners(baseline))
                self.replace("shared.toml", "size = [4, 8]", "size = [4, 8.0001]")
                moved = self.load()
                self.assert_copper_unchanged(vertical, moved)
                readings = [
                    self.read(moved, i, end)
                    for i, row in enumerate(self.scopes(moved))
                    for end in ("from", "to")
                    if row.require(end) == (5, Decimal("12.0001"))
                ]
                self.assertTrue(readings)
                for reading in readings:
                    self.assertTrue(
                        self.region("NECK", "origin", "size", filename="shared.toml")
                        <= self.owners(reading)
                    )
                    self.assertTrue(
                        all(
                            e.category == "shared-ref"
                            for e in reading.origins
                            if Path(e.source).name == "shared.toml"
                        )
                    )
                header, first, second = self.study.read_text().split("[[ports]]")
                second, sweep = second.split("[sweep]")
                self.study.write_text(
                    header + "[[ports]]" + second + "[[ports]]" + first + "[sweep]" + sweep
                )
                reversed_study = self.load()
                forward = self.scopes(moved)
                backward = self.scopes(reversed_study)
                for a, b in zip(forward, reversed(backward), strict=True):
                    self.assertEqual(a.require("from"), b.require("to"))
                    self.assertEqual(a.require("to"), b.require("from"))
                    self.assertEqual(a.require("rules"), b.require("rules"))

    def test_snapshot_guards_and_missing_scope(self):
        loaded = self.load()
        for item in loaded.snapshot.inputs:
            original = item.path.read_bytes()
            with self.subTest(source=item.path.relative_to(self.root)):
                try:
                    item.path.write_bytes(original + b"\n# changed\n")
                    with self.assertRaises(PlainEDAError) as caught:
                        self.endpoint_at(loaded, 8)
                    self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
                    self.assertEqual(caught.exception.diagnostic.location, str(item.path))
                finally:
                    item.path.write_bytes(original)
        with self.assertRaises(PlainEDAError) as caught:
            self.read(loaded, len(self.scopes(loaded)))
        self.assertEqual(caught.exception.diagnostic.code, "FIELD_NOT_FOUND")
