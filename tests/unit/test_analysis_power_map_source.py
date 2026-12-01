"""Standalone and placed readings share exact power-map semantics and provenance."""

import io
import json
import shutil
import unittest
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal, Inexact, Rounded, localcontext
from pathlib import Path

from plaineda.application import Context, registry
from plaineda.cli import main
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import table
from plaineda.core.resolution import Resolver
from tests.support import temporary_directory

EXAMPLE = Path(__file__).resolve().parents[2] / "docs/examples/analysis/thermal-power-map"


class PowerMapSourceTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(temporary_directory())
        self.package = self.root / "thermal"
        shutil.copytree(EXAMPLE, self.package)
        self.map = self.package / "power-map.toml"
        self.study = self.package / "study.toml"
        self.original = self.map.read_text(encoding="utf-8")

    def cli(self, *args, status=0):
        with redirect_stdout(io.StringIO()) as output:
            actual = main(["--json", *map(str, args)])
        self.assertEqual(actual, status, output.getvalue())
        return json.loads(output.getvalue(), parse_float=Decimal)

    def load(self, path):
        return registry().load(path, Context(Resolver(())), portable=True)

    @staticmethod
    def blocks(view):
        return {block["name"]: block for block in view["blocks"]}

    def test_reference_blank_is_the_only_input_and_needs_no_board_or_footprint(self):
        with redirect_stdout(io.StringIO()) as output:
            status = main(["reference", "analysis", "--blank", "power-map"])
        self.assertEqual(status, 0, output.getvalue())
        blank_dir = self.root / "standalone"
        blank_dir.mkdir()
        blank = blank_dir / "power-map.toml"
        blank.write_text(output.getvalue(), encoding="utf-8")
        self.assertEqual(list(blank_dir.iterdir()), [blank])
        self.assertTrue(self.cli("validate", "--portable", blank)["valid"])
        graph = self.cli("graph", blank)
        self.assertEqual({Path(row["path"]) for row in graph["inputs"]}, {blank})
        self.assertEqual({Path(row["target"]) for row in graph["edges"]}, {blank})
        view = self.cli("inspect", blank)
        self.assertEqual(view["footprint"], "package-id")
        self.assertEqual(view["frame"], "footprint-xy")
        self.assertEqual((view["length_unit"], view["power_unit"]), ("mm", "W"))
        self.assertEqual((view["total_power"], view["peak_density"]), (1, 1))
        self.assertEqual(view["peak_blocks"], ["core"])
        core = self.blocks(view)["core"]
        self.assertEqual((core["origin"], core["size"]), ([0, 0], [1, 1]))
        self.assertEqual(core["center"], [Decimal(".5"), Decimal(".5")])
        self.assertEqual((core["power"], core["area"], core["density"]), (1, 1, 1))
        # A nearby power edit is visible without introducing a dependency.
        blank.write_text(blank.read_text().replace("power = 1", "power = 2"), encoding="utf-8")
        self.assertEqual(self.cli("inspect", blank)["total_power"], 2)

    def test_example_local_and_two_selected_placements_share_loads(self):
        local = self.cli("inspect", self.map)
        core = self.blocks(local)["core"]
        self.assertEqual(local["total_power"], Decimal("1.8"))
        self.assertEqual((local["peak_blocks"], local["peak_density"]), (["core"], Decimal(".6")))
        self.assertEqual(core["center"], [Decimal(".5"), Decimal(".5")])
        self.assertEqual(core["corners"], [[0, 0], [1, 0], [1, 1], [0, 1]])
        for component, center in (("U1", ("9.5", "5.5")), ("U10", ("19.5", "8.5"))):
            with self.subTest(component=component):
                self.study.write_text(
                    (EXAMPLE / "study.toml")
                    .read_text()
                    .replace('component = "U1"', f'component = "{component}"'),
                    encoding="utf-8",
                )
                placed = self.cli("inspect", self.study)["power_map"]
                block = self.blocks(placed)["core"]
                self.assertEqual(placed["frame"], "board-xy")
                self.assertEqual(block["center"], list(map(Decimal, center)))
                for field in ("power", "area", "density", "density_rounded"):
                    self.assertEqual(block[field], core[field])
                for field in ("total_power", "peak_blocks", "peak_density"):
                    self.assertEqual(placed[field], local[field])
        self.assertEqual(self.cli("inspect", self.map), local)
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["inspect", str(self.map)]), 0)
        for reading in (
            "Footprint: six-contact",
            "Frame: footprint-xy",
            "Total power: 1.8 W",
            "Peak density: 0.6 W/mm2",
            "Power block: core:",
            "origin=",
            "size=",
            "center=",
            " mm2",
        ):
            self.assertIn(reading, output.getvalue())

    def terminal(self, *args, status=0):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            actual = main(list(map(str, args)))
        self.assertEqual(actual, status, output.getvalue())
        return output.getvalue()

    def test_why_thermal_readings_render_resolved_coordinates_units_and_origins(self):
        study_bytes = self.study.read_bytes()
        intrinsic = {
            'blocks[name="core"].power',
            'blocks[name="core"].size',
            "power_unit",
            "length_unit",
        }
        density_origins = None
        cases = (
            (None, "footprint-xy", "[0.5,0.5]", [[0, 0], [1, 0], [1, 1], [0, 1]]),
            ("U1", "board-xy", "[9.5,5.5]", [[10, 5], [10, 6], [9, 6], [9, 5]]),
            ("U10", "board-xy", "[19.5,8.5]", [[20, 8], [19, 8], [19, 9], [20, 9]]),
        )
        for component, frame, center_text, corners in cases:
            with self.subTest(component=component):
                if component:
                    self.study.write_bytes(
                        study_bytes.replace(
                            b'component = "U1"', f'component = "{component}"'.encode()
                        )
                    )
                source = self.study if component else self.map
                prefix = "power_map." if component else ""
                before = {
                    path: path.read_bytes() for path in self.package.rglob("*") if path.is_file()
                }
                inspection = self.cli("inspect", source)
                view = inspection["power_map"] if component else inspection
                index = next(i for i, row in enumerate(view["blocks"]) if row["name"] == "core")
                for leaf, expected, display, unit in (
                    ("center", json.loads(center_text, parse_float=Decimal), center_text, "mm"),
                    ("corners", corners, json.dumps(corners, separators=(",", ":")), "mm"),
                    ("density", Decimal(".6"), "0.6", "W/mm2"),
                ):
                    named = f"{prefix}blocks[name=core].{leaf}"
                    indexed = f"{prefix}blocks[index={index}].{leaf}"
                    reading = self.cli("why", source, named)
                    by_index = self.cli("why", source, indexed)
                    self.assertEqual(reading["value"], expected)
                    self.assertEqual(reading["unit"], unit)
                    self.assertEqual(
                        {k: v for k, v in reading.items() if k != "field"},
                        {k: v for k, v in by_index.items() if k != "field"},
                    )
                    suffix = f" ({frame})" if leaf != "density" else ""
                    for selector in (named, indexed):
                        self.assertIn(
                            f"{selector} = {display} {unit}{suffix}",
                            self.terminal("why", source, selector),
                        )
                    fields = {o["field"] for o in reading["origins"]}
                    if leaf == "density":
                        self.assertNotIn("frame", reading)
                        self.assertEqual(fields, intrinsic)
                        self.assertEqual(
                            {Path(o["source"]) for o in reading["origins"]}, {self.map}
                        )
                        inputs = [
                            (o["source"], o["field"], o.get("line")) for o in reading["origins"]
                        ]
                        if density_origins is None:
                            density_origins = inputs
                        self.assertEqual(inputs, density_origins)
                    else:
                        self.assertEqual(reading["frame"], frame)
                        geometry = {
                            'blocks[name="core"].origin',
                            'blocks[name="core"].size',
                            "length_unit",
                        }
                        if component:
                            self.assertEqual(
                                fields,
                                geometry
                                | {
                                    "power_map.component",
                                    "units",
                                    *(
                                        f'components[refdes="{component}"].{f}'
                                        for f in ("at", "side", "rotation")
                                    ),
                                },
                            )
                        else:
                            self.assertEqual(fields, geometry)
                        # Indexing a coordinate or a corner retains the view's metadata.
                        member = self.cli("why", source, named + "[index=0]")
                        self.assertEqual(member["value"], expected[0])
                        self.assertEqual((member["unit"], member["frame"]), ("mm", frame))
                        self.assertEqual(member["origins"], reading["origins"])
                missing = f"{prefix}blocks[name=missing].center"
                failure = self.cli("why", source, missing, status=1)
                self.assertEqual(
                    (failure["error"], failure["location"]), ("FIELD_NOT_FOUND", missing)
                )
                self.assertIn(missing, self.terminal("why", source, missing, status=1))
                self.assertEqual(before, {path: path.read_bytes() for path in before})

    def test_why_unrelated_collections_keep_compact_terminal_output(self):
        for source, selector, compact in (
            (self.map, "blocks", "3 items"),
            (self.map, "blocks[name=core].origin", "2 items"),
            (self.map, "peak_blocks", "1 items"),
            (self.study, "power_map.blocks", "3 items"),
        ):
            with self.subTest(selector=selector):
                reading = self.cli("why", source, selector)
                self.assertNotIn("frame", reading)
                self.assertNotIn("unit", reading)
                self.assertIn(f"{selector} = {compact}", self.terminal("why", source, selector))

    def test_diff_normalizes_units_and_order_but_compares_identity_and_named_geometry(self):
        metric = self.root / "metric.toml"
        metric.write_text(
            self.original.split("[[blocks]]")[0]
            .replace('length_unit = "um"', 'length_unit = "mm"')
            .replace('power_unit = "mW"', 'power_unit = "W"')
            + '\n[[blocks]]\nname = "io"\norigin = [1, -2]\nsize = [1, 4]\npower = 0.4\n'
            + '\n[[blocks]]\nname = "core"\norigin = [0, 0]\nsize = [1, 1]\npower = 0.6\n'
            + '\n[[blocks]]\nname = "logic"\norigin = [-2, -1]\nsize = [2, 2]\npower = 0.8\n',
            encoding="utf-8",
        )
        equivalent = metric.read_text()
        self.assertTrue(self.cli("diff", self.map, metric)["equivalent"])
        for old, new in (
            ("power = 0.6", "power = 0.3"),
            ('footprint = "six-contact"', 'footprint = "other-package"'),
            ('name = "core"', 'name = "renamed"'),
            ("origin = [0, 0]", "origin = [0, 0.5]"),
            ("size = [1, 1]", "size = [1, 0.5]"),
        ):
            with self.subTest(edit=new):
                metric.write_text(equivalent.replace(old, new), encoding="utf-8")
                self.assertFalse(self.cli("diff", self.map, metric, status=2)["equivalent"])
                if new == "power = 0.3":
                    view = self.cli("inspect", metric)
                    self.assertEqual(view["total_power"], Decimal("1.5"))
                    self.assertEqual(self.blocks(view)["core"]["density"], Decimal(".3"))

    def test_forwarding_ref_and_composition_explain_density_operands_and_effective_edit(self):
        links = self.root / "links"
        links.mkdir()
        forward = links / "forward.toml"
        forward.write_text('ref = "../thermal/power-map.toml"\n', encoding="utf-8")
        entry = self.root / "entry.toml"
        entry.write_text('ref = "links/forward.toml"\n', encoding="utf-8")
        graph = self.cli("graph", entry)
        self.assertEqual({Path(row["path"]) for row in graph["inputs"]}, {entry, forward, self.map})
        density = self.cli("why", entry, "blocks[name=core].density")
        self.assertEqual(density["value"], Decimal(".6"))
        expected = {
            (self.map, 'blocks[name="core"].power'),
            (self.map, 'blocks[name="core"].size'),
            (self.map, "power_unit"),
            (self.map, "length_unit"),
        }
        self.assertEqual({(Path(o["source"]), o["field"]) for o in density["origins"]}, expected)
        indexed = self.cli("why", entry, "blocks[index=0].density")
        self.assertEqual(indexed["value"], density["value"])
        self.assertEqual(indexed["origins"], density["origins"])
        composed = self.root / "composed.toml"
        composed.write_text(
            'schema = "plaineda/composition/1"\ndomain = "power-map"\n'
            '[[compose]]\nsource = "entry.toml"\n'
            "[[compose]]\nset = { 'blocks[name=\"core\"].power' = 300 }\n",
            encoding="utf-8",
        )
        result = self.cli("why", composed, "blocks[name=core].density")
        self.assertEqual(result["value"], Decimal(".3"))
        edits = [o for o in result["origins"] if o["category"] == "compose-edit"]
        self.assertEqual([(Path(o["source"]), o["operation"]) for o in edits], [(composed, 1)])
        self.assertTrue(
            expected - {(self.map, 'blocks[name="core"].power')}
            <= {(Path(o["source"]), o["field"]) for o in result["origins"]}
        )
        self.assertEqual(self.cli("inspect", composed)["total_power"], Decimal("1.5"))
        self.assertEqual(
            {Path(row["path"]) for row in self.cli("graph", composed)["inputs"]},
            {entry, forward, self.map, composed},
        )
        self.map.write_text(self.original.replace("power = 600", "power = 100"), encoding="utf-8")
        self.assertEqual(self.cli("why", composed, "blocks[name=core].density"), result)
        composed.write_text(composed.read_text().replace("= 300 }", "= 200 }"), encoding="utf-8")
        self.assertEqual(
            self.cli("why", composed, "blocks[name=core].density")["value"], Decimal(".2")
        )

    def test_local_why_names_geometry_units_and_aggregate_contributors(self):
        for selector, fields in (
            ("blocks[name=core].origin", {'blocks[name="core"].origin', "length_unit"}),
            ("blocks[name=core].size", {'blocks[name="core"].size', "length_unit"}),
            ("blocks[name=core].area", {'blocks[name="core"].size', "length_unit"}),
            (
                "blocks[name=core].center[index=0]",
                {'blocks[name="core"].origin', 'blocks[name="core"].size', "length_unit"},
            ),
            (
                "blocks[name=core].corners[index=1]",
                {'blocks[name="core"].origin', 'blocks[name="core"].size', "length_unit"},
            ),
            ("density_unit", {"length_unit", "power_unit"}),
            ("area_unit", {"length_unit"}),
            (
                "total_power",
                {f'blocks[name="{name}"].power' for name in ("core", "logic", "io")}
                | {"power_unit"},
            ),
            (
                "peak_blocks",
                {
                    f'blocks[name="{name}"].{field}'
                    for name in ("core", "logic", "io")
                    for field in ("power", "size", "name")
                }
                | {"length_unit", "power_unit"},
            ),
        ):
            with self.subTest(selector=selector):
                reading = self.cli("why", self.map, selector)
                self.assertEqual({o["field"] for o in reading["origins"]}, fields)
                self.assertEqual({Path(o["source"]) for o in reading["origins"]}, {self.map})
        self.map.write_text(
            self.original.replace('name = "core"', 'name = "core.part"'), encoding="utf-8"
        )
        self.assertEqual(
            self.cli("why", self.map, 'blocks[name="core.part"].density')["value"], Decimal(".6")
        )
        self.assertEqual(
            self.cli("why", self.map, "blocks[name=core].density", status=1)["error"],
            "FIELD_NOT_FOUND",
        )

    def test_overlap_and_shared_edge_have_matching_direct_and_study_diagnostics(self):
        self.map.write_text(
            self.original.replace("origin = [0, 0]", "origin = [-500, 0]"), encoding="utf-8"
        )
        for path in (self.map, self.study):
            with self.subTest(path=path):
                diagnostic = self.cli("validate", "--portable", path, status=1)
                self.assertEqual(diagnostic["error"], "POWER_BLOCK_OVERLAP")
                self.assertEqual(diagnostic["location"], f"{self.map}:blocks[1].origin")
                self.assertTrue(diagnostic["remedy"])
        self.map.write_text(self.original, encoding="utf-8")
        for path in (self.map, self.study):
            self.assertTrue(self.cli("validate", "--portable", path)["valid"])

    def test_standalone_identity_is_not_a_footprint_dependency_but_study_checks_it(self):
        self.map.write_text(
            self.original.replace('footprint = "six-contact"', 'footprint = "other-package"'),
            encoding="utf-8",
        )
        self.assertTrue(self.cli("validate", "--portable", self.map)["valid"])
        diagnostic = self.cli("validate", "--portable", self.study, status=1)
        self.assertEqual(diagnostic["error"], "REFERENCE_ID_MISMATCH")
        self.assertEqual(diagnostic["location"], f"{self.map}:footprint")

    def test_decoder_refuses_the_same_invalid_fields_in_both_views(self):
        for old, new, code, field in (
            ('frame = "footprint-xy"', 'frame = "board-xy"', "UNSUPPORTED_MAP_FRAME", "frame"),
            ('length_unit = "um"', 'length_unit = "m"', "UNKNOWN_UNIT", "length_unit"),
            ('power_unit = "mW"', 'power_unit = "kW"', "UNKNOWN_UNIT", "power_unit"),
            ("size = [1000, 1000]", "size = [0, 1000]", "NONPOSITIVE_BLOCK_SIZE", "blocks[1].size"),
            ("power = 600", "power = -1", "NEGATIVE_BLOCK_POWER", "blocks[1].power"),
            ("power = 600", "power = true", "INVALID_NUMBER", "blocks[1].power"),
            ('name = "core"', 'name = "logic"', "DUPLICATE_BLOCK_NAME", "blocks[1].name"),
            ("origin = [0, 0]", "origin = [0]", "EXPECTED_PAIR", "blocks[1].origin"),
        ):
            with self.subTest(edit=new):
                self.map.write_text(self.original.replace(old, new), encoding="utf-8")
                for path in (self.map, self.study):
                    with self.assertRaises(PlainEDAError) as caught:
                        self.load(path)
                    self.assertEqual(caught.exception.diagnostic.code, code)
                    self.assertEqual(caught.exception.diagnostic.location, f"{self.map}:{field}")
                self.map.write_text(self.original, encoding="utf-8")
                self.load(self.map)
                self.load(self.study)

    def test_density_rounding_peak_selection_and_totals_match_under_decimal_traps(self):
        header = (
            self.original.split("[[blocks]]")[0]
            .replace('length_unit = "um"', 'length_unit = "mm"')
            .replace('power_unit = "mW"', 'power_unit = "W"')
        )
        higher = "1." + "0" * 59 + "1"
        for power, peaks in ((higher, ["zeta"]), ("1", ["alpha", "zeta"]), ("0", [])):
            other = "0" if power == "0" else "1"
            self.map.write_text(
                header
                + f'[[blocks]]\nname = "zeta"\norigin = [3, 0]\nsize = [3, 1]\npower = {power}\n'
                + f'[[blocks]]\nname = "alpha"\norigin = [0, 0]\nsize = [3, 1]\npower = {other}\n',
                encoding="utf-8",
            )
            with self.subTest(power=power), localcontext() as context:
                context.prec = 3
                context.traps[Inexact] = True
                context.traps[Rounded] = True
                flags = context.flags.copy()
                local = self.load(self.map).display
                placed = table(self.load(self.study).display.require("power_map"))
                self.assertEqual(local.require("peak_blocks"), tuple(peaks))
                for field in ("total_power", "peak_density", "peak_blocks"):
                    self.assertEqual(local.require(field), placed.require(field))
                if power == higher:
                    self.assertEqual(local.require("total_power"), Decimal("2." + "0" * 59 + "1"))
                    blocks = self.cli("inspect", self.map)["blocks"]
                    self.assertEqual(blocks[0]["density"], blocks[1]["density"])
                    self.assertTrue(all(row["density_rounded"] for row in blocks))
                self.assertEqual(context.flags, flags)
