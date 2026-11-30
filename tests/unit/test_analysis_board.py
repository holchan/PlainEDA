"""Board experiments resolve physical contacts and exact source closure offline."""

import io
import json
import re
import shutil
import unittest
from contextlib import redirect_stdout
from decimal import Decimal, getcontext
from pathlib import Path

import pytest

from plaineda.application import Context, registry
from plaineda.cli import main
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import canonical_json, digest, freeze, sequence, table
from plaineda.core.resolution import Resolver
from plaineda.core.source_reference import ReferenceRequest
from tests.analysis_projection_support import copy_projection, transpose_package
from tests.support import temporary_directory

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/analysis/board"
RETURN_FIXTURE = FIXTURE.parent / "board-return-projection"
THERMAL_FIXTURE = FIXTURE.parent / "thermal-power-map"


def load(path):
    return registry().load(path, Context(Resolver(())), portable=True)


class BoardStudyTests(unittest.TestCase):
    def setUp(self):
        getcontext().clear_flags()

    def thermal_package(self, root, name):
        footprint = root / "grouped-load"
        if not footprint.exists():
            shutil.copytree(FIXTURE.parent / "grouped-load", footprint)
        package = root / name
        shutil.copytree(THERMAL_FIXTURE, package)
        return package

    def replace_source(self, path, old, new):
        source = path.read_text()
        self.assertIn(old, source)
        path.write_text(source.replace(old, new))

    def test_dc_signed_contacts_units_and_complete_board_closure(self):
        value = load(FIXTURE / "studies/dc-drop.toml")
        view = value.display
        source, sink = table(view.require("source")), table(view.require("sink"))
        self.assertEqual(table(source.require("voltage")).get("value"), Decimal(1))
        self.assertEqual(
            dict(table(sink.require("current")).entries), {"value": Decimal(".100"), "unit": "A"}
        )
        self.assertEqual(table(source.require("positive")).get("contact"), "J1.1")
        self.assertEqual(table(sink.require("negative")).get("contact"), "R1.1")
        self.assertEqual(table(source.require("negative")).get("members"), ("J1.2", "R1.1"))
        inputs = {item.path for item in value.snapshot.inputs}
        self.assertIn((FIXTURE / "coupon/board.toml").resolve(), inputs)
        self.assertIn((FIXTURE / "coupon/board.sources/routing.toml").resolve(), inputs)
        self.assertEqual(view.get("board_source"), str((FIXTURE / "coupon/board.toml").resolve()))
        readiness = table(view.require("readiness"))
        self.assertEqual(readiness.get("status"), "blocked")
        issues = tuple(table(row) for row in sequence(readiness.require("issues")))
        self.assertIn("RETURN_PATH_UNVERIFIED", {row.get("code") for row in issues})
        self.assertTrue(all(row.get("location") and row.get("remedy") for row in issues))
        self.assertFalse(any(getcontext().flags.values()))

    def test_network_interpolation_model_identity_and_ordered_ports(self):
        value = load(FIXTURE / "studies/channel.toml")
        view = value.display
        ports = tuple(table(port) for port in sequence(view.require("ports")))
        self.assertEqual(tuple(port.get("name") for port in ports), ("input", "output"))
        binding = table(table(view.require("materials")).require("COUPON_LAM"))
        evaluations = tuple(table(row) for row in sequence(binding.require("evaluations")))
        midpoint = next(
            row
            for row in evaluations
            if table(row.require("frequency")).get("value") == Decimal("5.5e9")
        )
        self.assertEqual(midpoint.get("relative_permittivity"), Decimal("3.9"))
        self.assertEqual(midpoint.get("loss_tangent"), Decimal(".0225"))
        self.assertEqual(midpoint.get("evaluation"), "interpolated")
        self.assertTrue(midpoint.get("basis"))
        self.assertIn(
            (FIXTURE / "studies/laminate.toml").resolve(), {i.path for i in value.snapshot.inputs}
        )
        self.assertEqual(table(view.require("output")).get("status"), "unavailable")
        self.assertFalse(any(getcontext().flags.values()))

    def test_network_return_projection_is_derived_and_keeps_evidence_gates(self):
        value = load(RETURN_FIXTURE / "study.toml")
        report = value.display
        projection = table(report.require("return_projection"))
        self.assertEqual(projection.get("status"), "described")
        self.assertEqual(projection.get("route"), "routing.routes[index=0]")
        self.assertEqual(projection.get("signal_net"), "SIGNAL")
        self.assertEqual(projection.get("signal_layer"), "TOP")
        self.assertEqual(projection.get("return_net"), "GND")
        self.assertEqual(projection.get("return_layer"), "BOTTOM")
        self.assertEqual(
            dict(table(projection.require("lengths")).entries),
            {
                "covered": Decimal(14),
                "opening": Decimal(2),
                "layer-absent": Decimal(4),
                "uncovered": Decimal(0),
            },
        )
        intervals = tuple(table(row) for row in sequence(projection.require("intervals")))
        self.assertEqual(intervals[2].get("from"), (Decimal(7), Decimal(5)))
        self.assertEqual(intervals[2].get("to"), (Decimal(8), Decimal(5)))
        self.assertEqual(intervals[2].get("copper"), ("copper.shapes[index=1]",))
        self.assertEqual(
            intervals[2].get("openings"),
            ("copper.shapes[index=0].voids[index=0]",),
        )
        self.assertEqual(intervals[4].get("stackup"), "FLEX")
        self.assertEqual(intervals[4].get("zone"), "WINDOW")
        scopes = tuple(table(row) for row in sequence(projection.require("width_scopes")))
        self.assertEqual(len(scopes), 3)
        self.assertEqual(scopes[1].get("precedence"), "unresolved")
        overlap = tuple(table(row) for row in sequence(scopes[1].require("rules")))
        self.assertEqual(tuple(row.get("region") for row in overlap), ("JOIN", "NECK"))
        self.assertEqual(tuple(row.get("below_minimum") for row in overlap), (True, False))
        self.assertIsNone(value.semantic.get("return_projection"))
        self.assertEqual(table(report.require("continuity")).get("status"), "unverified")
        self.assertEqual(table(report.require("output")).get("status"), "unavailable")
        self.assertEqual(table(report.require("readiness")).get("status"), "blocked")
        from plaineda.analysis.application import summary

        summary_rows = summary(value)
        human = dict(summary_rows)
        self.assertIn("14 mm", human["Return coverage"])
        self.assertIn("2 mm", human["Return coverage"])
        self.assertIn("4 mm", human["Return coverage"])
        summary_text = " ".join(text for _, text in summary_rows)
        self.assertTrue(
            all(name in summary_text for name in ("BOTTOM", "WINDOW", "JOIN", "NECK")),
            summary_text,
        )
        self.assertFalse(any(getcontext().flags.values()))

    def test_network_return_projection_refuses_ambiguous_geometry(self):
        cases = (
            (
                "ambiguous-route",
                "routing.routes",
                "board.toml",
                '\n[[routing.routes]]\nnet = "SIGNAL"\nlayer = "TOP"\n'
                'start_pin = "J1.1"\nend_pin = "J2.1"\nstart = [2, 5]\n'
                'width = 0.20\nsegments = [{ kind = "line", to = [22, 5] }]\n',
            ),
            (
                "ambiguous-stackup",
                "technology.zones",
                "technology.toml",
                '\n[[zones]]\nname = "SECOND"\nstackup = "PRIMARY"\n'
                '[zones.boundary]\ntype = "path"\nclosed = true\nstart = [11, 3]\n'
                'segments = [{ kind = "line", to = [15, 3] }, { kind = "line", to = [15, 7] }, '
                '{ kind = "line", to = [11, 7] }, { kind = "line", to = [11, 3] }]\n',
            ),
            (
                "ambiguous-return-layer",
                "copper.shapes",
                "copper.toml",
                '\n[[shapes]]\nnet = "GND"\nlayer = "INNER"\n[shapes.boundary]\n'
                'type = "path"\nclosed = true\nstart = [2, 2]\nsegments = '
                '[{ kind = "line", to = [3, 2] }, { kind = "line", to = [3, 3] }, '
                '{ kind = "line", to = [2, 3] }, { kind = "line", to = [2, 2] }]\n',
            ),
            (
                "unsupported-geometry",
                "copper.shapes[index=0].voids[index=0]",
                "copper.toml",
                '[[shapes.voids]]\ntype = "path"\nclosed = true\nstart = [6, 4]\nsegments = [\n'
                '  { kind = "line", to = [10, 4] },\n  { kind = "line", to = [10, 6] },\n'
                '  { kind = "line", to = [6, 6] },\n  { kind = "line", to = [6, 4] },\n]\n',
                '[[shapes.voids]]\ntype = "circle"\ncenter = [8, 5]\nradius = 1\n',
            ),
        )
        for reason, field, filename, append in cases[:3]:
            with self.subTest(reason=reason), temporary_directory() as root:
                package = root / "package"
                shutil.copytree(RETURN_FIXTURE, package)
                if reason == "ambiguous-return-layer":
                    technology = package / "technology.toml"
                    technology.write_text(
                        technology.read_text().replace(
                            'layers = ["TOP", "CORE", "BOTTOM"]',
                            'layers = ["TOP", "CORE", "INNER", "BOTTOM"]',
                        )
                        + '\n[[layers]]\nname = "INNER"\nfunction = "plane"\n'
                    )
                target = package / filename
                target.write_text(target.read_text() + append)
                if reason == "ambiguous-stackup":
                    with self.assertRaises(PlainEDAError) as caught:
                        load(package / "study.toml")
                    diagnostic = caught.exception.diagnostic
                    self.assertEqual(diagnostic.code, "BOARD_ZONE_INTERIOR_OVERLAP")
                    for name in ("WINDOW", "SECOND"):
                        self.assertIn(f"{target}: zones[name={name}].boundary", diagnostic.location)
                    continue
                projection = table(
                    load(package / "study.toml").display.require("return_projection")
                )
                self.assertEqual(projection.require("status"), "unavailable")
                self.assertEqual(projection.require("reason"), reason)
                self.assertEqual(projection.require("field"), field)
                if reason == "ambiguous-route":
                    self.assertEqual(
                        dict(projection.entries),
                        {"status": "unavailable", "reason": reason, "field": field},
                    )
                else:
                    self.assertEqual(projection.require("width"), Decimal("0.20"))
                    self.assertEqual(len(sequence(projection.require("width_scopes"))), 3)
                    self.assertIsNone(projection.get("intervals"))
                    self.assertIsNone(projection.get("lengths"))
        reason, field, filename, old, new = cases[3]
        with self.subTest(reason=reason), temporary_directory() as root:
            package = root / "package"
            shutil.copytree(RETURN_FIXTURE, package)
            target = package / filename
            source = target.read_text()
            self.assertIn(old, source)
            target.write_text(source.replace(old, new))
            projection = table(load(package / "study.toml").display.require("return_projection"))
            self.assertEqual(projection.require("status"), "unavailable")
            self.assertEqual(projection.require("reason"), reason)
            self.assertEqual(projection.require("field"), field)
            self.assertEqual(projection.require("width"), Decimal("0.20"))
            self.assertEqual(len(sequence(projection.require("width_scopes"))), 3)
            self.assertIsNone(projection.get("lengths"))

    def test_thermal_power_map_projects_placed_blocks_without_logical_nets(self):
        value = load(THERMAL_FIXTURE / "study.toml")
        report = value.display
        power_map = table(report.require("power_map"))
        self.assertEqual(power_map.get("component"), "U1")
        self.assertEqual(power_map.get("footprint"), "six-contact")
        self.assertEqual(power_map.get("side"), "top")
        self.assertEqual(power_map.get("frame"), "board-xy")
        self.assertEqual(power_map.get("total_power"), Decimal("1.8"))
        self.assertEqual(power_map.get("peak_density"), Decimal("0.6"))
        self.assertEqual(power_map.get("peak_blocks"), ("core",))
        blocks = {
            table(raw).require("name"): table(raw) for raw in sequence(power_map.require("blocks"))
        }
        core = blocks["core"]
        self.assertEqual(core.get("area"), Decimal(1))
        self.assertEqual(core.get("power"), Decimal("0.6"))
        self.assertEqual(core.get("center"), (Decimal("9.5"), Decimal("5.5")))
        self.assertEqual(
            core.get("corners"),
            (
                (Decimal(10), Decimal(5)),
                (Decimal(10), Decimal(6)),
                (Decimal(9), Decimal(6)),
                (Decimal(9), Decimal(5)),
            ),
        )
        self.assertIsNone(table(value.semantic.require("board")).get("logical"))
        self.assertEqual(
            table(table(report.require("output")).require("temperature")).get("status"),
            "unavailable",
        )
        self.assertEqual(table(report.require("readiness")).get("status"), "blocked")
        self.assertIn(
            (THERMAL_FIXTURE / "map.toml").resolve(), {item.path for item in value.snapshot.inputs}
        )
        self.assertIn(
            (FIXTURE.parent / "grouped-load/footprint.toml").resolve(),
            {item.path for item in value.snapshot.inputs},
        )
        study_path = (THERMAL_FIXTURE / "study.toml").resolve()
        board_path = (THERMAL_FIXTURE / "board.toml").resolve()
        map_path = (THERMAL_FIXTURE / "map.toml").resolve()
        footprint_path = (FIXTURE.parent / "grouped-load/footprint.toml").resolve()
        edges = {
            (Path(edge.owner), Path(edge.target), edge.relationship)
            for edge in value.snapshot.edges
        }
        self.assertTrue(
            {
                (study_path, board_path, "ref"),
                (study_path, map_path, "ref"),
                (board_path, footprint_path, "ref"),
            }
            <= edges
        )
        origins = registry().explain(value, ("power_map", "blocks[name=core]", "center"))
        located = {(Path(item.source), ".".join(item.field)) for item in origins if item.source}
        self.assertTrue(
            {
                ((THERMAL_FIXTURE / "map.toml").resolve(), 'blocks[name="core"].origin'),
                ((THERMAL_FIXTURE / "map.toml").resolve(), 'blocks[name="core"].size'),
                ((THERMAL_FIXTURE / "map.toml").resolve(), "length_unit"),
                ((THERMAL_FIXTURE / "study.toml").resolve(), "power_map.component"),
                ((THERMAL_FIXTURE / "board.toml").resolve(), "units"),
                (
                    (THERMAL_FIXTURE / "board.toml").resolve(),
                    'placement.components[refdes="U1"].at',
                ),
                (
                    (THERMAL_FIXTURE / "board.toml").resolve(),
                    'placement.components[refdes="U1"].side',
                ),
                (
                    (THERMAL_FIXTURE / "board.toml").resolve(),
                    'placement.components[refdes="U1"].rotation',
                ),
            }
            <= located,
            located,
        )
        power_origins = registry().explain(value, ("power_map", "blocks[name=core]", "power"))
        power_fields = {
            (Path(item.source), ".".join(item.field)) for item in power_origins if item.source
        }
        self.assertTrue(
            {
                ((THERMAL_FIXTURE / "map.toml").resolve(), 'blocks[name="core"].power'),
                ((THERMAL_FIXTURE / "map.toml").resolve(), "power_unit"),
            }
            <= power_fields,
            power_fields,
        )
        self.assertIsNone(
            table(table(report.require("output")).require("temperature")).get("value")
        )

    def thermal_query(self, package, field):
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(["--json", "why", str(package / "study.toml"), field])
        self.assertEqual(code, 0, output.getvalue())
        return json.loads(output.getvalue(), parse_float=Decimal)

    def thermal_composed_package(self, root):
        package = self.thermal_package(root, "composed")
        (package / "map.toml").rename(package / "provider.toml")
        (package / "map.toml").write_text(
            'schema = "plaineda/composition/1"\ndomain = "power-map"\n'
            '[[compose]]\nsource = "provider.toml"\n'
            "[[compose]]\nset = { 'blocks[name=\"core\"].power' = 600 }\n"
        )
        return package

    def test_thermal_display_selectors_recover_authored_power_and_corner_fields(self):
        with temporary_directory() as root:
            package = self.thermal_composed_package(root)
            named = self.thermal_query(package, 'power_map.blocks[name="core"].power')
            self.assertEqual(named["value"], Decimal(".6"))
            row = self.thermal_query(package, "power_map.blocks[index=0]")["value"]
            self.assertEqual(row["name"], "core")
            for selector in ("index=000", "facts=" + canonical_json(freeze(row))):
                indexed = self.thermal_query(package, f"power_map.blocks[{selector}].power")
                self.assertEqual(indexed["value"], named["value"])
                self.assertEqual(indexed["origins"], named["origins"])
            edits = [o for o in named["origins"] if o["category"] == "compose-edit"]
            self.assertEqual(
                [(Path(o["source"]), o["operation"]) for o in edits],
                [(package / "map.toml", 1)],
            )
            corner = self.thermal_query(package, "power_map.blocks[index=0].corners[index=1]")
            self.assertEqual(corner["value"], [10, 6])
            owners = {(Path(o["source"]), o["field"]) for o in corner["origins"]}
            self.assertEqual(
                owners,
                {
                    (package / "provider.toml", 'blocks[name="core"].origin'),
                    (package / "provider.toml", 'blocks[name="core"].size'),
                    (package / "provider.toml", "length_unit"),
                    (package / "study.toml", "power_map.component"),
                    (package / "board.toml", "units"),
                    *(
                        (package / "board.toml", f'placement.components[refdes="U1"].{f}')
                        for f in ("at", "rotation", "side")
                    ),
                },
            )
            provider = package / "provider.toml"
            header, *blocks = provider.read_text().split("\n[[blocks]]\n")
            provider.write_text(header + "\n[[blocks]]\n" + "\n[[blocks]]\n".join(reversed(blocks)))
            reordered = self.thermal_query(package, "power_map.blocks[index=0].power")
            self.assertEqual(reordered["value"], named["value"])
            self.assertEqual(reordered["origins"], named["origins"])

    def test_thermal_equal_power_edit_retains_its_effective_writer(self):
        with temporary_directory() as root:
            package = self.thermal_composed_package(root)
            study = package / "study.toml"
            before = digest(load(study).semantic)
            self.replace_source(package / "provider.toml", "power = 600", "power = 150")
            self.assertEqual(digest(load(study).semantic), before)
            self.assertEqual(
                self.thermal_query(package, "power_map.blocks[index=0].power")["value"],
                Decimal(".6"),
            )
            self.replace_source(package / "map.toml", "= 600 }", "= 250 }")
            self.assertEqual(
                self.thermal_query(package, "power_map.blocks[index=0].power")["value"],
                Decimal(".25"),
            )
            self.assertEqual(
                self.thermal_query(package, "power_map.total_power")["value"], Decimal("1.45")
            )
            self.assertNotEqual(digest(load(study).semantic), before)

    def test_thermal_projected_coordinate_tracks_the_selected_component_pose(self):
        with temporary_directory() as root:
            package = self.thermal_composed_package(root)
            self.replace_source(package / "study.toml", 'component = "U1"', 'component = "U10"')
            center = self.thermal_query(package, "power_map.blocks[index=0].center")
            self.assertEqual(center["value"], [Decimal("19.5"), Decimal("8.5")])
            fields = {o["field"] for o in center["origins"]}
            self.assertTrue(any('refdes="U10"' in field for field in fields))
            self.assertFalse(any('refdes="U1"' in field for field in fields))

    def test_thermal_power_map_controls_follow_units_and_selected_placement(self):
        with temporary_directory() as root:
            cases = {}
            for name in (
                "bottom",
                "selected-u10",
                "move-neighbor",
                "board-um",
                "map-mm-w",
                "tilted",
                "transfer",
                "smaller",
                "tie",
                "off",
            ):
                cases[name] = self.thermal_package(root, name)

            bottom = cases["bottom"]
            self.replace_source(bottom / "board.toml", 'side = "top"', 'side = "bottom"')
            core = {
                table(raw).require("name"): table(raw)
                for raw in sequence(
                    table(load(bottom / "study.toml").display.require("power_map")).require(
                        "blocks"
                    )
                )
            }["core"]
            self.assertEqual(core.get("center"), (Decimal("9.5"), Decimal("4.5")))

            selected = cases["selected-u10"]
            self.replace_source(selected / "study.toml", 'component = "U1"', 'component = "U10"')
            selected_map = table(load(selected / "study.toml").display.require("power_map"))
            selected_core = next(
                table(raw)
                for raw in sequence(selected_map.require("blocks"))
                if table(raw).require("name") == "core"
            )
            self.assertEqual(selected_map.get("component"), "U10")
            self.assertEqual(selected_core.get("center"), (Decimal("19.5"), Decimal("8.5")))

            neighbor = cases["move-neighbor"]
            self.replace_source(neighbor / "board.toml", "at = [20, 8]", "at = [40, 2]")
            neighbor_value = load(neighbor / "study.toml")
            neighbor_map = table(neighbor_value.display.require("power_map"))
            original_map = table(load(THERMAL_FIXTURE / "study.toml").display.require("power_map"))
            self.assertEqual(neighbor_map.require("blocks"), original_map.require("blocks"))

            board_um = cases["board-um"]
            board_source = (board_um / "board.toml").read_text()
            board_source = (
                board_source.replace('units = "mm"', 'units = "um"')
                .replace("at = [20, 8]", "at = [20000, 8000]")
                .replace("at = [10, 5]", "at = [10000, 5000]")
            )
            (board_um / "board.toml").write_text(board_source)
            board_um_value = load(board_um / "study.toml")
            self.assertEqual(
                table(board_um_value.display.require("power_map")).require("blocks"),
                table(load(THERMAL_FIXTURE / "study.toml").display.require("power_map")).require(
                    "blocks"
                ),
            )

            map_mm = cases["map-mm-w"]
            map_source = (map_mm / "map.toml").read_text()
            for old, new in (
                ('length_unit = "um"', 'length_unit = "mm"'),
                ('power_unit = "mW"', 'power_unit = "W"'),
                ("origin = [-2000, -1000]", "origin = [-2, -1]"),
                ("size = [2000, 2000]", "size = [2, 2]"),
                ("power = 800", "power = 0.8"),
                ("origin = [0, 0]", "origin = [0, 0]"),
                ("size = [1000, 1000]", "size = [1, 1]"),
                ("power = 600", "power = 0.6"),
                ("origin = [1000, -2000]", "origin = [1, -2]"),
                ("size = [1000, 4000]", "size = [1, 4]"),
                ("power = 400", "power = 0.4"),
            ):
                map_source = map_source.replace(old, new)
            (map_mm / "map.toml").write_text(map_source)
            map_mm_value = load(map_mm / "study.toml")
            self.assertEqual(
                map_mm_value.semantic,
                load(THERMAL_FIXTURE / "study.toml").semantic,
            )

            tilted = cases["tilted"]
            self.replace_source(tilted / "board.toml", "rotation = 90", "rotation = 30")
            tilted_map = table(load(tilted / "study.toml").display.require("power_map"))
            tilted_core = next(
                table(raw)
                for raw in sequence(tilted_map.require("blocks"))
                if table(raw).require("name") == "core"
            )
            self.assertLessEqual(
                abs(tilted_core.require("center")[0] - Decimal("10.183012701892219")),
                Decimal("1e-10"),
            )
            self.assertLessEqual(
                abs(tilted_core.require("center")[1] - Decimal("5.683012701892219")),
                Decimal("1e-10"),
            )
            self.assertEqual(len(tilted_core.require("corners")), 4)

            transfer = cases["transfer"]
            self.replace_source(transfer / "map.toml", "power = 800", "power = 1200")
            self.replace_source(transfer / "map.toml", "power = 600", "power = 200")
            transfer_map = table(load(transfer / "study.toml").display.require("power_map"))
            self.assertEqual(transfer_map.get("total_power"), Decimal("1.8"))
            self.assertEqual(transfer_map.get("peak_density"), Decimal("0.3"))
            self.assertEqual(transfer_map.get("peak_blocks"), ("logic",))

            smaller = cases["smaller"]
            self.replace_source(smaller / "map.toml", "size = [1000, 1000]", "size = [500, 1000]")
            smaller_core = next(
                table(raw)
                for raw in sequence(
                    table(load(smaller / "study.toml").display.require("power_map")).require(
                        "blocks"
                    )
                )
                if table(raw).require("name") == "core"
            )
            self.assertEqual(smaller_core.get("area"), Decimal("0.5"))
            self.assertEqual(smaller_core.get("density"), Decimal("1.2"))
            self.assertEqual(smaller_core.get("center"), (Decimal("9.5"), Decimal("5.25")))

            tie = cases["tie"]
            self.replace_source(tie / "map.toml", "power = 600", "power = 200")
            tie_map = table(load(tie / "study.toml").display.require("power_map"))
            self.assertEqual(tie_map.get("peak_density"), Decimal("0.2"))
            self.assertEqual(tie_map.get("peak_blocks"), ("core", "logic"))

            off = cases["off"]
            for power in ("800", "600", "400"):
                self.replace_source(off / "map.toml", f"power = {power}", "power = 0")
            off_map = table(load(off / "study.toml").display.require("power_map"))
            self.assertEqual(off_map.get("total_power"), Decimal(0))
            self.assertEqual(off_map.get("peak_density"), Decimal(0))
            self.assertEqual(off_map.get("peak_blocks"), ())

    def test_thermal_power_map_explains_quoted_block_and_component_names(self):
        with temporary_directory() as root:
            package = self.thermal_package(root, "quoted-identities")
            self.replace_source(package / "map.toml", 'name = "core"', 'name = "core.part"')
            self.replace_source(package / "board.toml", 'refdes = "U1"', 'refdes = "U.1"')
            self.replace_source(package / "study.toml", 'component = "U1"', 'component = "U.1"')
            for leaf in ("power", "center"):
                with self.subTest(leaf=leaf):
                    output = io.StringIO()
                    with redirect_stdout(output):
                        code = main(
                            [
                                "--json",
                                "why",
                                str(package / "study.toml"),
                                f'power_map.blocks[name="core.part"].{leaf}',
                            ]
                        )
                    self.assertEqual(code, 0, output.getvalue())
                    result = json.loads(output.getvalue())
                    self.assertTrue(result["origins"])
                    self.assertIn('blocks[name="core.part"]', str(result["origins"]))
                    if leaf == "center":
                        self.assertIn('refdes="U.1"', str(result["origins"]))

    def test_thermal_power_map_preserves_decimal_unit_precision(self):
        with temporary_directory() as root:
            package = self.thermal_package(root, "decimal-precision")
            self.replace_source(package / "map.toml", 'length_unit = "um"', 'length_unit = "mil"')
            self.replace_source(
                package / "map.toml",
                "origin = [0, 0]",
                "origin = [123.45678901234567890123456789, 0]",
            )
            self.replace_source(package / "map.toml", "size = [1000, 1000]", "size = [40, 40]")
            self.replace_source(package / "study.toml", 'component = "U1"', 'component = "U10"')
            report = load(package / "study.toml").display
            blocks = {
                table(raw).require("name"): table(raw)
                for raw in sequence(table(report.require("power_map")).require("blocks"))
            }
            self.assertEqual(
                blocks["core"].get("center"),
                (
                    Decimal("16.356197559086419755908641975594"),
                    Decimal("8.508"),
                ),
            )

    def test_thermal_power_map_preserves_large_and_tiny_finite_arithmetic(self):
        with temporary_directory() as root:
            package = self.thermal_package(root, "extreme-finite-arithmetic")
            (package / "map.toml").write_text(
                """schema = "plaineda/power-map/1"
footprint = "six-contact"
frame = "footprint-xy"
length_unit = "mm"
power_unit = "W"

[[blocks]]
name = "large"
origin = [0, 0]
size = [1e100, 1e-99]
power = 1

[[blocks]]
name = "tiny"
origin = [0, 1e-25]
size = [1e-50, 1e-50]
power = 1e-100
"""
            )
            report = table(load(package / "study.toml").display.require("power_map"))
            blocks = {
                table(raw).require("name"): table(raw) for raw in sequence(report.require("blocks"))
            }
            self.assertEqual(blocks["large"].get("area"), Decimal(10))
            self.assertEqual(blocks["large"].get("density"), Decimal("0.1"))
            self.assertEqual(blocks["tiny"].get("area"), Decimal("1e-100"))
            self.assertEqual(blocks["tiny"].get("density"), Decimal(1))
            self.assertEqual(report.get("peak_blocks"), ("tiny",))
            self.assertEqual(report.get("total_power"), Decimal("1." + "0" * 99 + "1"))
            coordinates = [
                coordinate
                for block in blocks.values()
                for point in (block.require("center"), *block.require("corners"))
                for coordinate in point
            ]
            self.assertTrue(all(coordinate.is_finite() for coordinate in coordinates))

    def test_thermal_power_map_refusal_locations_and_repairs(self):
        cases = (
            (
                "component",
                "study.toml",
                'component = "U1"',
                'component = "U"',
                "COMPONENT_NOT_FOUND",
                "power_map.component",
            ),
            (
                "missing-map",
                "study.toml",
                'ref = "map.toml"',
                'ref = "absent.toml"',
                "SOURCE_NOT_FOUND",
                "power_map.ref",
            ),
            (
                "footprint",
                "map.toml",
                'footprint = "six-contact"',
                'footprint = "other-package"',
                "REFERENCE_ID_MISMATCH",
                "footprint",
            ),
            (
                "frame",
                "map.toml",
                'frame = "footprint-xy"',
                'frame = "board-xy"',
                "UNSUPPORTED_MAP_FRAME",
                "frame",
            ),
            (
                "unit",
                "map.toml",
                'power_unit = "mW"',
                'power_unit = "W/mm2"',
                "UNKNOWN_UNIT",
                "power_unit",
            ),
            (
                "pair",
                "map.toml",
                "origin = [-2000, -1000]",
                "origin = [-2000]",
                "EXPECTED_PAIR",
                "blocks[0].origin",
            ),
            (
                "overlap",
                "map.toml",
                "origin = [0, 0]",
                "origin = [-100, 0]",
                "POWER_BLOCK_OVERLAP",
                "blocks[1].origin",
            ),
            (
                "size",
                "map.toml",
                "size = [1000, 1000]",
                "size = [0, 1000]",
                "NONPOSITIVE_BLOCK_SIZE",
                "blocks[1].size",
            ),
            (
                "power",
                "map.toml",
                "power = 600",
                "power = -1",
                "NEGATIVE_BLOCK_POWER",
                "blocks[1].power",
            ),
            (
                "bool-power",
                "map.toml",
                "power = 600",
                "power = true",
                "INVALID_NUMBER",
                "blocks[1].power",
            ),
            (
                "duplicate",
                "map.toml",
                'name = "core"',
                'name = "logic"',
                "DUPLICATE_BLOCK_NAME",
                "blocks[1].name",
            ),
            (
                "unknown",
                "map.toml",
                'name = "core"',
                'name = "core"\ntypo = 0',
                "UNKNOWN_AUTHORED_FIELD",
                "blocks[1].typo",
            ),
            (
                "missing-power",
                "map.toml",
                "power = 600\n",
                "",
                "MISSING_FIELD",
                "blocks[1].power",
            ),
        )
        with temporary_directory() as root:
            for name, filename, old, new, code, field in cases:
                with self.subTest(case=name):
                    package = self.thermal_package(root, name)
                    self.replace_source(package / filename, old, new)
                    with self.assertRaises(PlainEDAError) as error:
                        load(package / "study.toml")
                    diagnostic = error.exception.diagnostic
                    self.assertEqual(diagnostic.code, code)
                    self.assertTrue(diagnostic.location.endswith(f"{filename}:{field}"))
                    self.assertTrue(diagnostic.remedy)

            package = self.thermal_package(root, "nonportable-map")
            absolute_map = (package / "map.toml").resolve().as_posix()
            self.replace_source(
                package / "study.toml",
                'ref = "map.toml"',
                f'ref = "{absolute_map}"',
            )
            with self.assertRaises(PlainEDAError) as error:
                load(package / "study.toml")
            diagnostic = error.exception.diagnostic
            self.assertEqual(diagnostic.code, "NONPORTABLE_REFERENCE")
            self.assertTrue(diagnostic.location.endswith("study.toml:power_map.ref"))
            self.assertTrue(diagnostic.remedy)

            package = self.thermal_package(root, "empty-map")
            map_path = package / "map.toml"
            header = map_path.read_text().split("\n[[blocks]]\n", 1)[0]
            map_path.write_text(header + "\nblocks = []\n")
            with self.assertRaises(PlainEDAError) as error:
                load(package / "study.toml")
            diagnostic = error.exception.diagnostic
            self.assertEqual(diagnostic.code, "EMPTY_POWER_MAP")
            self.assertTrue(diagnostic.location.endswith("map.toml:blocks"))
            self.assertTrue(diagnostic.remedy)

    def test_thermal_power_map_semantics_separate_from_bytes(self):
        with temporary_directory() as root:
            original = self.thermal_package(root, "original package")
            relocated = self.thermal_package(root, "relocated package")
            first = load(original / "study.toml")
            second = load(relocated / "study.toml")
            self.assertEqual(first.semantic, second.semantic)
            self.assertEqual(digest(first.semantic), digest(second.semantic))
            self.assertNotEqual(first.snapshot.digest, second.snapshot.digest)

            map_path = relocated / "map.toml"
            source = map_path.read_text()
            header, *blocks = source.split("\n[[blocks]]\n")
            map_path.write_text(header + "\n[[blocks]]\n" + "\n[[blocks]]\n".join(reversed(blocks)))
            reordered = load(relocated / "study.toml")
            self.assertEqual(first.semantic, reordered.semantic)
            self.assertNotEqual(second.snapshot.digest, reordered.snapshot.digest)

            self.replace_source(map_path, "power = 800", "power = 1200")
            self.replace_source(map_path, "power = 600", "power = 200")
            redistributed = load(relocated / "study.toml")
            self.assertEqual(
                table(first.display.require("power_map")).get("total_power"),
                table(redistributed.display.require("power_map")).get("total_power"),
            )
            self.assertNotEqual(digest(first.semantic), digest(redistributed.semantic))

    def test_public_reference_blanks_and_why(self):
        for kind in (
            "board-dc-drop",
            "board-network",
            "dielectric-characterization",
            "thermal-power-map",
            "power-map",
        ):
            with self.subTest(kind=kind):
                doc = registry().reference("analysis", ReferenceRequest(schema=kind))
                self.assertEqual(doc.get("format"), "plaineda/source-reference/1")
                types = table(doc.require("types"))
                self.assertTrue(types.entries)
                if kind in {"board-dc-drop", "board-network", "thermal-power-map"}:
                    fields = {row.get("name"): row for row in sequence(doc.require("fields"))}
                    self.assertEqual(table(fields["kind"].get("type")).get("const"), kind)
                if kind == "power-map":
                    self.assertEqual(doc.get("schema"), "plaineda/power-map/1")
                    self.assertIn("PowerBlock", dict(types.entries))
                if kind == "thermal-power-map":
                    self.assertIn("ThermalPowerMapBinding", dict(types.entries))
                self.assertTrue(registry().reference("analysis", ReferenceRequest(blank=kind)))
        thermal_blank = registry().reference(
            "analysis", ReferenceRequest(blank="thermal-power-map")
        )
        self.assertEqual(thermal_blank.get("kind"), "thermal-power-map")
        map_blank = registry().reference("analysis", ReferenceRequest(blank="power-map"))
        self.assertEqual(map_blank.get("schema"), "plaineda/power-map/1")
        with redirect_stdout(io.StringIO()) as output:
            code = main(["--json", "why", str(FIXTURE / "studies/dc-drop.toml"), "sink.current"])
        self.assertEqual(code, 0, output.getvalue())
        facts = json.loads(output.getvalue())
        self.assertEqual(facts["value"], {"value": 0.1, "unit": "A"})
        self.assertTrue(any(row["source"].endswith("dc-drop.toml") for row in facts["origins"]))
        from plaineda.analysis.application import summary

        rows = dict(summary(load(FIXTURE / "studies/dc-drop.toml")))
        self.assertEqual(rows["Physical continuity"], "unverified")
        self.assertEqual(rows["Readiness"], "blocked")

    def test_refusals_and_coverage_issues_are_located(self):
        cases = (
            (
                "dc-drop.toml",
                "dc-drop.toml",
                'positive = "R1.2"',
                'positive = "R1.99"',
                "CONTACT_NOT_FOUND",
            ),
            (
                "dc-drop.toml",
                "dc-drop.toml",
                'negative = "R1.1"',
                'negative = "R1.2"',
                "COINCIDENT_CONTACTS",
            ),
            (
                "dc-drop.toml",
                "dc-drop.toml",
                'current = "100 mA"',
                'current = "100 V"',
                "UNIT_DIMENSION_MISMATCH",
            ),
            (
                "dc-drop.toml",
                "dc-drop.toml",
                'current = "100 mA"',
                'current = "-1 mA"',
                "CURRENT_NOT_POSITIVE",
            ),
            (
                "dc-drop.toml",
                "dc-drop.toml",
                "[sink]",
                "[sink]\nunknown = true",
                "UNKNOWN_AUTHORED_FIELD",
            ),
            (
                "channel.toml",
                "laminate.toml",
                'frequency = "10 GHz"',
                'frequency = "1000 MHz"',
                "DUPLICATE_FREQUENCY",
            ),
            (
                "channel.toml",
                "laminate.toml",
                'material = "COUPON_LAM"',
                'material = "OTHER"',
                "MATERIAL_IDENTITY_MISMATCH",
            ),
            (
                "channel.toml",
                "channel.toml",
                'sampling = "adaptive"',
                'sampling = "fixed"',
                "SAMPLING_UNSUPPORTED",
            ),
        )
        for name, filename, old, new, expected in cases:
            with self.subTest(expected=expected), temporary_directory() as root:
                shutil.copytree(FIXTURE, root / "package")
                target = root / "package/studies" / filename
                text = target.read_text()
                self.assertIn(old, text)
                target.write_text(text.replace(old, new))
                with self.assertRaises(PlainEDAError) as error:
                    load(root / "package/studies" / name)
                self.assertEqual(error.exception.diagnostic.code, expected)
                self.assertTrue(error.exception.diagnostic.location)
        with self.subTest(expected="SAME_NET_CONTACTS"), temporary_directory() as root:
            shutil.copytree(FIXTURE, root / "package")
            study = root / "package/studies/dc-drop.toml"
            study.write_text(study.read_text().replace('negative = "J1.2"', 'negative = "R1.2"'))
            with self.assertRaises(PlainEDAError) as error:
                load(study)
            self.assertEqual(error.exception.diagnostic.code, "SAME_NET_CONTACTS")
            self.assertTrue(error.exception.diagnostic.location)
        for old, new, code in (
            ("10 GHz", "12 GHz", "MODEL_OUT_OF_RANGE"),
            ("20 degC", "30 degC", "MODEL_TEMPERATURE_UNCOVERED"),
        ):
            with self.subTest(code=code), temporary_directory() as root:
                shutil.copytree(FIXTURE, root / "package")
                path = root / "package/studies/channel.toml"
                path.write_text(path.read_text().replace(old, new))
                view = load(path).display
                issues = sequence(table(view.require("readiness")).require("issues"))
                self.assertIn(code, {table(row).get("code") for row in issues})

    def test_relocation_semantics_and_input_byte_identity_are_separate(self):
        with temporary_directory() as root:
            a, b = root / "original with spaces", root / "relocated package"
            shutil.copytree(FIXTURE, a)
            shutil.copytree(FIXTURE, b)
            before = load(a / "studies/channel.toml")
            relocated = load(b / "studies/channel.toml")
            self.assertEqual(before.semantic, relocated.semantic)
            self.assertNotEqual(before.snapshot.digest, relocated.snapshot.digest)
            material = b / "studies/laminate.toml"
            material.write_text(material.read_text() + "\n# comment only\n")
            commented = load(b / "studies/channel.toml")
            self.assertEqual(relocated.semantic, commented.semantic)
            self.assertNotEqual(relocated.snapshot.digest, commented.snapshot.digest)
            material.write_text(material.read_text().replace("4.2", "4.4"))
            edited = load(b / "studies/channel.toml")
            self.assertNotEqual(digest(commented.semantic), digest(edited.semantic))
            shutil.rmtree(a)
            self.assertEqual(edited.semantic, load(b / "studies/channel.toml").semantic)

    def test_net_member_order_is_not_electrical_semantic_identity(self):
        with temporary_directory() as root:
            package = root / "package"
            shutil.copytree(FIXTURE, package)
            study = package / "studies/dc-drop.toml"
            original = load(study)
            logical = package / "coupon/board.sources/logical.toml"
            source = logical.read_text()
            logical.write_text(source.replace('["J1.2", "R1.1"]', '["R1.1", "J1.2"]'))
            reordered = load(study)
            self.assertEqual(original.semantic, reordered.semantic)
            self.assertNotEqual(original.snapshot.digest, reordered.snapshot.digest)

    def test_standalone_characterization_uses_registered_source_operations(self):
        model = load(FIXTURE / "studies/laminate.toml")
        self.assertEqual(model.display.get("schema"), "plaineda/dielectric-characterization/1")
        self.assertEqual(model.display.get("material"), "COUPON_LAM")


if __name__ == "__main__":
    unittest.main()


@pytest.mark.parametrize("reverse", (False, True), ids=("forward", "reverse"))
def test_return_projection_matches_on_both_axes(reverse):
    with temporary_directory() as root:
        package = copy_projection(root / "coupon")
        study = package / "study.toml"
        if reverse:
            header, first, second = study.read_text().split("[[ports]]")
            second, sweep = second.split("[sweep]")
            study.write_text(
                header + "[[ports]]" + second + "[[ports]]" + first + "[sweep]" + sweep
            )
        horizontal = load(study)
        expected = table(horizontal.display.require("return_projection"))
        transpose_package(package)
        vertical = load(study)
        actual = table(vertical.display.require("return_projection"))
        assert actual.require("status") == "described"
        for key, value in expected.entries:
            if key in {"intervals", "width_scopes"}:
                rows = tuple(map(table, sequence(actual.require(key))))
                expected_rows = tuple(map(table, sequence(value)))
                assert len(rows) == len(expected_rows)
                for row, baseline in zip(rows, expected_rows, strict=True):
                    for field, fact in baseline.entries:
                        assert row.require(field) == (
                            tuple(reversed(fact)) if field in {"from", "to"} else fact
                        )
            else:
                assert actual.require(key) == value
        assert dict(table(actual.require("lengths")).entries) == {
            "covered": 14,
            "opening": 2,
            "layer-absent": 4,
            "uncovered": 0,
        }
        for key in ("readiness", "output"):
            assert vertical.display.require(key) == horizontal.display.require(key)
        assert table(vertical.display.require("output")).require("status") == "unavailable"
        ports = tuple(map(table, sequence(vertical.display.require("ports"))))
        assert [p.require("name") for p in ports] == (
            ["output", "input"] if reverse else ["input", "output"]
        )


@pytest.mark.parametrize("vertical", (False, True), ids=("horizontal", "vertical"))
@pytest.mark.parametrize("case", ("diagonal", "coincident", "taper"))
def test_axis_projection_keeps_refusals_and_width_limits(vertical, case):
    with temporary_directory() as root:
        package = copy_projection(root / "coupon")
        path = package / ("copper.toml" if case == "coincident" else "board.toml")
        source = path.read_text()
        if case == "diagonal":
            source = source.replace("at = [22, 5.95]", "at = [22, 6.95]").replace(
                "to = [22, 5]", "to = [22, 6]"
            )
        elif case == "coincident":
            source = source.replace("[1, 2]", "[1, 5]").replace("[24, 2]", "[24, 5]")
            before_void, void_section = source.split("[[shapes.voids]]", maxsplit=1)
            void, after_void = void_section.split("[[shapes]]", maxsplit=1)
            void = re.sub(
                r"(\[\d+,\s*)([46])(\])",
                lambda match: f"{match[1]}{'6' if match[2] == '4' else '7'}{match[3]}",
                void,
            )
            source = f"{before_void}[[shapes.voids]]{void}[[shapes]]{after_void}"
        else:
            source = source.replace("to = [22, 5]", "to = [22, 5], taper = { end_width = 0.30 }")
        path.write_text(source)
        if vertical:
            transpose_package(package)
        value = load(package / "study.toml")
        projection = table(value.display.require("return_projection"))
        if case != "taper":
            assert projection.require("status") == "unavailable"
            if case == "diagonal":
                assert dict(projection.entries) == {
                    "status": "unavailable",
                    "reason": "unsupported-route",
                    "field": "routing.routes[index=0]",
                }
            else:
                assert projection.require("reason") == "boundary-coincidence"
                assert projection.require("field") == f"copper.shapes[index={1 if vertical else 0}]"
                assert projection.require("width") == Decimal("0.20")
                assert len(sequence(projection.require("width_scopes"))) == 3
                assert projection.get("lengths") is None
                assert projection.get("intervals") is None
        else:
            assert projection.require("status") == "described"
            assert (
                table(projection.require("width_limitation")).require("reason") == "variable-width"
            )
            assert projection.get("width") is None
            for scope in map(table, sequence(projection.require("width_scopes"))):
                for rule in map(table, sequence(scope.require("rules"))):
                    assert rule.get("below_minimum") is None
            assert dict(table(projection.require("lengths")).entries) == {
                "covered": 14,
                "opening": 2,
                "layer-absent": 4,
                "uncovered": 0,
            }
        assert table(value.display.require("output")).require("status") == "unavailable"


@pytest.mark.parametrize("off_route", (False, True))
def test_maximum_only_region_preserves_coverage_and_opening_origin(off_route):
    with temporary_directory() as root:
        package = copy_projection(root / "coupon")
        constraints = package / "constraints.toml"
        source = constraints.read_text().replace("width_min = 0.18", "width_max = 0.28")
        if off_route:
            source = source.replace("origin = [4, 3]", "origin = [4, 8]")
        constraints.write_text(source)
        study = package / "study.toml"
        for json_output in (False, True):
            output = io.StringIO()
            with redirect_stdout(output):
                assert main(["inspect", str(study), *(["--json"] if json_output else [])]) == 0
            if json_output:
                projection = json.loads(output.getvalue())["return_projection"]
                assert projection["lengths"] == {
                    "covered": 14,
                    "opening": 2,
                    "layer-absent": 4,
                    "uncovered": 0,
                }
                assert len(projection["width_scopes"]) == 1
                scope = projection["width_scopes"][0]
                assert scope["from"] == [8, 5]
                assert scope["to"] == [16, 5]
                assert scope["rules"][0]["region"] == "JOIN"
            else:
                assert "14 mm covered" in output.getvalue()
                assert "2 mm opening" in output.getvalue()
                assert "4 mm layer absent" in output.getvalue()
                assert "0 mm uncovered" in output.getvalue()
        loaded = load(study)
        reading = registry().read(loaded, ("return_projection", "intervals[index=1]", "from"))
        assert reading.value == (6, 5)
        assert any(
            Path(event.source).name == "copper.toml" and "voids" in ".".join(event.field)
            for event in reading.origins
        )


@pytest.mark.parametrize("reverse", (False, True))
def test_vertical_human_and_json_endpoints_follow_port_order(reverse):
    with temporary_directory() as root:
        package = copy_projection(root / "coupon", vertical=True)
        study = package / "study.toml"
        if reverse:
            header, first, second = study.read_text().split("[[ports]]")
            second, sweep = second.split("[sweep]")
            study.write_text(
                header + "[[ports]]" + second + "[[ports]]" + first + "[sweep]" + sweep
            )
        output = io.StringIO()
        with redirect_stdout(output):
            assert main(["inspect", str(study), "--json"]) == 0
        projection = json.loads(output.getvalue())["return_projection"]
        gap = next(
            row
            for row in projection["intervals"]
            if row["state"] == "opening" and [5, 6] in (row["from"], row["to"])
        )
        neck = next(
            row
            for row in projection["width_scopes"]
            if [r["region"] for r in row["rules"]] == ["NECK"]
        )
        assert (gap["from"], gap["to"]) == (([5, 7], [5, 6]) if reverse else ([5, 6], [5, 7]))
        assert (neck["from"], neck["to"]) == (([5, 8], [5, 4]) if reverse else ([5, 4], [5, 8]))
        assert projection["lengths"] == {
            "covered": 14,
            "opening": 2,
            "layer-absent": 4,
            "uncovered": 0,
        }
        output = io.StringIO()
        with redirect_stdout(output):
            assert main(["inspect", str(study)]) == 0
        human = output.getvalue()
        assert ("from [5,7] to [5,6] mm" if reverse else "from [5,6] to [5,7] mm") in human
        assert ("[5,8] to [5,4] mm" if reverse else "[5,4] to [5,8] mm") in human


@pytest.mark.parametrize("vertical", (False, True), ids=("horizontal", "vertical"))
def test_coplanar_return_copper_preserves_signal_readings(vertical):
    with temporary_directory() as root:
        package = copy_projection(root / "coupon", vertical=vertical)
        copper = package / "copper.toml"
        copper.write_text(copper.read_text().replace('layer = "BOTTOM"', 'layer = "TOP"'))
        study = package / "study.toml"
        for json_output in (False, True):
            output = io.StringIO()
            with redirect_stdout(output):
                assert main(["inspect", str(study), *(["--json"] if json_output else [])]) == 0
            if json_output:
                projection = json.loads(output.getvalue())["return_projection"]
                assert projection["status"] == "unavailable"
                assert projection["reason"] == "coplanar-return-only"
                assert projection["field"] == "copper.shapes"
                assert projection["width"] == 0.20
                assert len(projection["width_scopes"]) == 3
                assert "lengths" not in projection
                assert "intervals" not in projection
            else:
                assert "coplanar-return-only at copper.shapes" in output.getvalue()
                assert "drawn width 0.20 mm" in output.getvalue()
                assert "JOIN/CHANNEL/JOIN_WIDTH min 0.24 mm (below)" in output.getvalue()
        with pytest.raises(PlainEDAError) as caught:
            registry().read(load(study), ("return_projection", "lengths"))
        assert caught.value.diagnostic.code == "FIELD_NOT_FOUND"
        copper.write_text('schema = "plaineda/board-copper/1"\n')
        projection = table(load(study).display.require("return_projection"))
        assert projection.require("reason") == "return-copper-missing"


@pytest.mark.parametrize("coplanar", (True, False))
def test_return_coverage_layer_filter_keeps_complete_board_contact_proof(coplanar):
    with temporary_directory() as root:
        package = copy_projection(root / "coupon")
        technology = package / "technology.toml"
        technology.write_text(technology.read_text().split('[[stackups]]\nname = "FLEX"')[0])
        if coplanar:
            copper = package / "copper.toml"
            copper.write_text(copper.read_text().replace('layer = "BOTTOM"', 'layer = "TOP"'))
        report = load(package / "study.toml").display
        projection = table(report.require("return_projection"))
        path = table(table(report.require("continuity")).require("return_path"))
        if coplanar:
            assert projection.require("reason") == "coplanar-return-only"
            assert path.require("status") == "conflict"
            assert path.require("reason") == "distinct-net-contact"
            pairs = sequence(path.require("pairs"))
            assert any(
                "copper.shapes[index=0]" in canonical_json(pair)
                and "routing.routes[index=0]" in canonical_json(pair)
                for pair in pairs
            )
        else:
            assert dict(table(projection.require("lengths")).entries) == {
                "covered": 17, "opening": 3, "layer-absent": 0, "uncovered": 0,
            }
            assert path.require("status") == "separated"
            assert path.require("reason") == "no-pad-via-contact"


@pytest.mark.parametrize("reference", ("plane", "implicit-signal", "dielectric", "mixed"))
def test_reference_shapes_use_effective_conducting_layer_functions(reference):
    with temporary_directory() as root:
        package = copy_projection(root / "coupon")
        copper = package / "copper.toml"
        technology = package / "technology.toml"
        if reference == "plane":
            technology.write_text(technology.read_text().replace(
                'name = "BOTTOM"\nfunction = "signal"',
                'name = "BOTTOM"\nfunction = "plane"',
            ))
        elif reference == "implicit-signal":
            technology.write_text(technology.read_text().replace(
                '[[layers]]\nname = "BOTTOM"\nfunction = "signal"\n'
                'material = "COUPON_CU"\nthickness = 0.035\n\n', "",
            ))
        elif reference == "dielectric":
            copper.write_text(copper.read_text().replace('layer = "BOTTOM"', 'layer = "CORE"'))
        else:
            source = copper.read_text()
            _, shapes = source.split("[[shapes]]", 1)
            copper.write_text(source + "[[shapes]]" + shapes.replace(
                'layer = "BOTTOM"', 'layer = "CORE"',
            ))
        if reference in {"dielectric", "mixed"}:
            with pytest.raises(PlainEDAError) as caught:
                load(package / "study.toml")
            assert caught.value.diagnostic.code == "BOARD_NONCONDUCTOR_LAYER"
            assert "copper.shapes[index=" in caught.value.diagnostic.location
            return
        projection = table(load(package / "study.toml").display.require("return_projection"))
        assert projection.require("return_layer") == "BOTTOM"
        assert dict(table(projection.require("lengths")).entries) == {
            "covered": 14, "opening": 2, "layer-absent": 4, "uncovered": 0,
        }


@pytest.mark.parametrize("vertical", (False, True), ids=("horizontal", "vertical"))
def test_missing_return_copper_public_inspection_and_why(vertical):
    with temporary_directory() as root:
        package = copy_projection(root / "coupon", vertical=vertical)
        (package / "copper.toml").write_text('schema = "plaineda/board-copper/1"\n')
        study = package / "study.toml"
        for json_output in (False, True):
            output = io.StringIO()
            with redirect_stdout(output):
                assert main(["inspect", str(study), *(["--json"] if json_output else [])]) == 0
            if json_output:
                projection = json.loads(output.getvalue())["return_projection"]
                assert projection["status"] == "unavailable"
                assert projection["reason"] == "return-copper-missing"
                assert projection["field"] == "copper.shapes"
                assert projection["width"] == 0.20
                assert "lengths" not in projection
                assert "intervals" not in projection
                scopes = projection["width_scopes"]
                assert len(scopes) == 3
                assert scopes[2]["from"] == ([5, 12] if vertical else [12, 5])
                assert scopes[2]["to"] == ([5, 16] if vertical else [16, 5])
                assert scopes[2]["rules"][0]["below_minimum"] is True
                assert scopes[0]["rules"][0]["below_minimum"] is False
            else:
                assert "return-copper-missing at copper.shapes" in output.getvalue()
                assert "drawn width 0.20 mm" in output.getvalue()
                assert "JOIN/CHANNEL/JOIN_WIDTH min 0.24 mm (below)" in output.getvalue()
                assert "precedence unresolved" in output.getvalue()
        output = io.StringIO()
        with redirect_stdout(output):
            assert main([
                "why", str(study),
                "return_projection.width_scopes[index=2].rules[index=0].below_minimum",
            ]) == 0
        assert "routing.routes[index=0].width" in output.getvalue()
        assert "routing.routes[index=0].layer" in output.getvalue()
        assert "rules.width_min" in output.getvalue()
