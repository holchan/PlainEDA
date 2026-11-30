"""Declared return topology is distinct from projected coverage and native readiness."""

import json
import shutil
import tomllib
import unittest
from contextlib import redirect_stdout
from decimal import Decimal as D
from decimal import Inexact, Rounded, localcontext
from io import StringIO
from pathlib import Path

from plaineda.analysis.application import summary
from plaineda.application import Context, registry
from plaineda.cli import main
from plaineda.core.document import canonical_json, dumps, freeze, table
from plaineda.core.resolution import Resolver
from tests.support import temporary_directory

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/analysis/board-return-connectivity"


def rectangle(left, bottom, right, top):
    return {
        "type": "path",
        "closed": True,
        "start": [D(left), D(bottom)],
        "segments": [
            {"kind": "line", "to": [D(x), D(y)]}
            for x, y in ((right, bottom), (right, top), (left, top), (left, bottom))
        ],
    }


def island_copper(signal_bounds, *, reverse=False):
    ground = {
        "net": "GND",
        "layer": "BOTTOM",
        "boundary": rectangle("0.5", "3", "24.5", "9"),
        "voids": [
            rectangle("9", "4", "10", "8"),
            rectangle("12", "4", "13", "8"),
            rectangle("9", "4", "13", "5"),
            rectangle("9", "7", "13", "8"),
        ],
    }
    signal = {
        "net": "SIGNAL",
        "layer": "BOTTOM",
        "boundary": rectangle(*signal_bounds),
    }
    shapes = [ground, signal]
    return list(reversed(shapes)) if reverse else shapes


class ReturnConnectivityTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(temporary_directory()) / "relocated"
        shutil.copytree(FIXTURE, self.root, ignore=shutil.ignore_patterns("*.py", "*.md"))
        self.package = self.root / "board-return-connectivity"

    def edit(self, name, change):
        path = self.package / name
        document = tomllib.loads(path.read_text(encoding="utf-8"), parse_float=D)
        change(document)
        path.write_text(dumps(table(freeze(document))), encoding="utf-8")

    def inspect(self):
        loaded = registry().load(self.package / "study.toml", Context(Resolver(())), portable=True)
        report = json.loads(canonical_json(loaded.display))
        self.assertEqual(report["readiness"]["status"], "blocked")
        self.assertIn(
            "NATIVE_EXECUTION_UNQUALIFIED",
            {issue["code"] for issue in report["readiness"]["issues"]},
        )
        self.assertEqual(report["output"]["status"], "unavailable")
        self.assertEqual(report["continuity"]["status"], "unverified")
        result = report["continuity"]["return_path"]
        self.assertEqual(result["basis"], "declared-copper")
        self.assertEqual(result["net"], "GND")
        if result["status"] != "connected":
            self.assertNotIn("path", result)
        return result, loaded

    def test_connected_terminals_path_and_reverse(self):
        result, loaded = self.inspect()
        expected = [
            "J1.2",
            "routing.vias[index=0]",
            "copper.shapes[index=0]",
            "copper.shapes[index=1]",
            "copper.shapes[index=2]",
            "routing.vias[index=1]",
            "J2.2",
        ]
        self.assertEqual(result["status"], "connected")
        self.assertEqual(result["path"], expected)
        self.assertEqual(result["contacts"], ["J1.2", "J2.2"])
        for i, shape in ((0, 0), (1, 2)):
            self.assertEqual(
                result["terminals"][i],
                {
                    "contact": f"J{i + 1}.2",
                    "layer": "TOP",
                    "vias": [f"routing.vias[index={i}]"],
                    "top_vias": [f"routing.vias[index={i}]"],
                    "landings": [
                        {
                            "via": f"routing.vias[index={i}]",
                            "layer": "BOTTOM",
                            "shape": f"copper.shapes[index={shape}]",
                        }
                    ],
                },
            )
        human = dict(summary(loaded))["Return path"]
        self.assertTrue(all(word in human for word in ("J1.2", "J2.2", "GND", "BOTTOM")))
        self.edit("study.toml", lambda doc: doc["ports"].reverse())
        reverse, _ = self.inspect()
        self.assertEqual(reverse["path"], expected[::-1])
        self.assertEqual(reverse["terminals"], result["terminals"][::-1])

    def test_inspect_is_independent_of_decimal_context(self):
        study = FIXTURE / "board-return-connectivity" / "study.toml"

        def inspect():
            output = StringIO()
            with redirect_stdout(output):
                self.assertEqual(main(["inspect", str(study), "--json"]), 0)
            document = json.loads(output.getvalue())
            self.assertEqual(document["readiness"]["status"], "blocked")
            return document["continuity"]["return_path"]

        expected = inspect()
        for preset_flag in (False, True):
            for traps_enabled in (False, True):
                with self.subTest(preset_flag=preset_flag, traps_enabled=traps_enabled):
                    with localcontext() as context:
                        context.prec = 2
                        context.traps[Inexact] = traps_enabled
                        context.traps[Rounded] = traps_enabled
                        context.clear_flags()
                        if preset_flag:
                            context.flags[Inexact] = True
                        before = (
                            context.prec,
                            context.Emin,
                            context.Emax,
                            dict(context.traps),
                            dict(context.flags),
                        )
                        actual = inspect()
                        after = (
                            context.prec,
                            context.Emin,
                            context.Emax,
                            dict(context.traps),
                            dict(context.flags),
                        )
                    self.assertEqual(after, before)
                    self.assertEqual(actual, expected)
        self.assertEqual(expected["status"], "connected")
        self.assertEqual(
            expected["path"],
            [
                "J1.2",
                "routing.vias[index=0]",
                "copper.shapes[index=0]",
                "copper.shapes[index=1]",
                "copper.shapes[index=2]",
                "routing.vias[index=1]",
                "J2.2",
            ],
        )

    def test_via_row_reversal_preserves_inspected_path_and_landings(self):
        original, _ = self.inspect()
        self.edit("board.toml", lambda document: document["routing"]["vias"].reverse())
        reordered, _ = self.inspect()
        self.assertEqual(reordered, original)
        loaded = registry().load(self.package / "board.toml", Context(Resolver(())), portable=True)
        board = json.loads(canonical_json(loaded.display))
        self.assertEqual(board["routing"]["vias"][0]["at"], [2.75, 6.9])
        self.assertEqual(board["routing"]["vias"][1]["at"], [22, 6.9])
        self.edit("study.toml", lambda document: document["ports"].reverse())
        reverse, _ = self.inspect()
        self.assertEqual(reverse["path"], original["path"][::-1])
        self.assertEqual(reverse["terminals"], original["terminals"][::-1])

    def test_bottom_terminals_report_direct_vias_and_opposite_landings(self):
        expected_path = [
            "J1.2",
            "routing.vias[index=0]",
            "copper.shapes[index=0]",
            "copper.shapes[index=1]",
            "copper.shapes[index=2]",
            "routing.vias[index=1]",
            "J2.2",
        ]

        def mirror_board(document):
            for component in document["placement"]["components"]:
                component["side"] = "bottom"
                component["rotation"] = D("270")
            document["routing"]["routes"][0]["layer"] = "BOTTOM"

        self.edit("board.toml", mirror_board)
        self.edit(
            "copper.toml",
            lambda document: [
                shape.update(layer="TOP") for shape in document["shapes"] if shape["net"] == "GND"
            ],
        )
        mirrored, loaded = self.inspect()
        self.assertEqual((mirrored["status"], mirrored["path"]), ("connected", expected_path))
        self.assertEqual(
            mirrored["terminals"],
            [
                {
                    "contact": "J1.2",
                    "layer": "BOTTOM",
                    "vias": ["routing.vias[index=0]"],
                    "top_vias": [],
                    "landings": [
                        {
                            "via": "routing.vias[index=0]",
                            "layer": "TOP",
                            "shape": "copper.shapes[index=0]",
                        }
                    ],
                },
                {
                    "contact": "J2.2",
                    "layer": "BOTTOM",
                    "vias": ["routing.vias[index=1]"],
                    "top_vias": [],
                    "landings": [
                        {
                            "via": "routing.vias[index=1]",
                            "layer": "TOP",
                            "shape": "copper.shapes[index=2]",
                        }
                    ],
                },
            ],
        )
        human = dict(summary(loaded))["Return path"]
        self.assertIn("J1.2 BOTTOM via routing.vias[index=0]", human)
        self.assertIn("J1.2 TOP copper.shapes[index=0]", human)
        self.assertIn("J2.2 BOTTOM via routing.vias[index=1]", human)
        self.assertIn("J2.2 TOP copper.shapes[index=2]", human)

        self.edit("study.toml", lambda document: document["ports"].reverse())
        reversed_ports, _ = self.inspect()
        self.assertEqual(reversed_ports["path"], expected_path[::-1])
        self.assertEqual(reversed_ports["terminals"], mirrored["terminals"][::-1])
        self.edit("study.toml", lambda document: document["ports"].reverse())

        def use_bottom_recipe(document):
            for component in document["placement"]["components"]:
                component.pop("side", None)
                component["rotation"] = D("90")

        self.edit("board.toml", use_bottom_recipe)
        recipe_path = (
            self.root
            / "coupon"
            / "board.sources"
            / "footprints"
            / "connector-2"
            / "footprint.sources"
            / "padstacks"
            / "SMD_1_0x1_2.toml"
        )
        recipe = tomllib.loads(recipe_path.read_text(encoding="utf-8"), parse_float=D)
        for pad in recipe["pads"]:
            if pad["category"] == "REGULAR":
                pad["selector"] = "BOTTOM"
        recipe_path.write_text(dumps(table(freeze(recipe))), encoding="utf-8")
        bottom_recipe, _ = self.inspect()
        self.assertEqual(
            (bottom_recipe["status"], bottom_recipe["path"]), ("connected", expected_path)
        )
        self.assertTrue(all(item["layer"] == "BOTTOM" for item in bottom_recipe["terminals"]))

    def test_bottom_terminal_foreign_contact_matches_top_control_pairs(self):
        self.edit("copper.toml", lambda document: document["shapes"][2].update(net="SIGNAL"))
        top_conflict, _ = self.inspect()
        self.assertEqual(
            (top_conflict["status"], top_conflict["reason"]),
            ("conflict", "distinct-net-contact"),
        )

        def mirror_board(document):
            for component in document["placement"]["components"]:
                component["side"] = "bottom"
                component["rotation"] = D("270")
            document["routing"]["routes"][0]["layer"] = "BOTTOM"

        def mirror_copper(document):
            for shape in document["shapes"]:
                if shape["net"] == "GND":
                    shape["layer"] = "TOP"
            document["shapes"][2]["layer"] = "TOP"

        self.edit("board.toml", mirror_board)
        self.edit("copper.toml", mirror_copper)
        self.edit("copper.toml", lambda document: document["shapes"][2].update(net="SIGNAL"))
        mirrored, _ = self.inspect()
        self.assertEqual(
            (mirrored["status"], mirrored["reason"]),
            ("conflict", "distinct-net-contact"),
        )
        self.assertEqual(mirrored["pairs"], top_conflict["pairs"])

    def test_bottom_possible_foreign_contact_uses_possible_terminal_pieces(self):
        def mirror_board(document):
            for component in document["placement"]["components"]:
                component["side"] = "bottom"
                component["rotation"] = D("270")
            document["routing"]["routes"][0]["layer"] = "BOTTOM"

        self.edit("board.toml", mirror_board)
        self.edit(
            "copper.toml",
            lambda document: document.update(shapes=island_copper(("9", "5.5", "9.5", "6.5"))),
        )
        self.edit(
            "copper.toml",
            lambda document: [shape.update(layer="TOP") for shape in document["shapes"]],
        )
        result, _ = self.inspect()
        self.assertEqual(
            (result["status"], result["reason"]),
            ("unverified", "possible-distinct-net-contact"),
        )
        self.assertEqual(
            result["pairs"],
            [["copper.shapes[index=0]", "copper.shapes[index=1]"]],
        )

    def test_bridge_gap_boundary_and_positive_sliver(self):
        for end, status, reason in (
            ("21.3999", "separated", "separate-islands"),
            ("21.4", "unverified", "contact-unresolved"),
            ("21.4001", "connected", None),
        ):
            with self.subTest(end=end):
                self.edit(
                    "copper.toml",
                    lambda doc, end=end: doc["shapes"][2].update(
                        boundary=rectangle("19.5", "6.65", end, "7.15")
                    ),
                )
                with localcontext() as context:
                    context.prec = 2
                    context.traps[Inexact] = True
                    context.traps[Rounded] = True
                    result, _ = self.inspect()
                self.assertEqual(result["status"], status)
                self.assertEqual(result.get("reason"), reason)
                self.assertEqual(
                    [item["contact"] for item in result["terminals"]], ["J1.2", "J2.2"]
                )
                self.assertTrue(all(t["landings"] for t in result["terminals"]))
                if status == "unverified":
                    self.assertEqual(
                        result["fields"], ["copper.shapes[index=1]", "copper.shapes[index=2]"]
                    )

    def test_pad_gap_retains_both_terminal_reports(self):
        self.edit(
            "board.toml", lambda doc: doc["routing"]["vias"][0].update(at=[D("2.9001"), D("6.9")])
        )
        result, _ = self.inspect()
        self.assertEqual((result["status"], result["reason"]), ("separated", "no-pad-via-contact"))
        self.assertEqual(
            result["terminals"][0],
            {"contact": "J1.2", "layer": "TOP", "vias": [], "top_vias": [], "landings": []},
        )
        self.assertEqual(len(result["terminals"][1]["landings"]), 1)

    def test_plating_and_removed_bore_do_not_create_vertical_edges(self):
        self.edit("through.toml", lambda doc: doc["drill"].update(plating="NON_PLATED"))
        result, _ = self.inspect()
        self.assertEqual(result["reason"], "no-conducting-barrel")
        self.assertTrue(all(t["top_vias"] and not t["landings"] for t in result["terminals"]))
        self.edit("through.toml", lambda doc: doc["drill"].update(plating="PLATED"))
        self.edit(
            "copper.toml",
            lambda doc: doc["shapes"][1].update(
                boundary=rectangle("21.97", "6.87", "22.03", "6.93")
            ),
        )
        result, _ = self.inspect()
        self.assertEqual(result["reason"], "no-via-shape-contact")
        self.assertEqual(result["terminals"][1]["landings"], [])

    def test_foreign_net_contacts_are_located_conflicts(self):
        self.edit("copper.toml", lambda doc: doc["shapes"][2].update(net="SIGNAL"))
        result, _ = self.inspect()
        self.assertEqual((result["status"], result["reason"]), ("conflict", "distinct-net-contact"))
        self.assertEqual(
            result["pairs"],
            [
                ["copper.shapes[index=0]", "copper.shapes[index=1]"],
                ["copper.shapes[index=1]", "copper.shapes[index=2]"],
            ],
        )

    def test_foreign_contacts_are_reported_only_on_terminal_reachable_pieces(self):
        cases = (
            (("10.5", "5.5", "11.5", "6.5"), "connected", None),
            (("9.5", "5.5", "10", "6.5"), "connected", None),
            (("8.5", "5.5", "9.5", "6.5"), "conflict", "distinct-net-contact"),
            (
                ("9", "5.5", "9.5", "6.5"),
                "unverified",
                "possible-distinct-net-contact",
            ),
            # This reaches the return rail definitely and the isolated island only
            # at its edge; the definite terminal-pair conflict takes precedence.
            (("8.5", "5.5", "10", "6.5"), "conflict", "distinct-net-contact"),
        )
        connected_path = None
        expected_connected_path = [
            "J1.2",
            "routing.vias[index=0]",
            "copper.shapes[index=0]",
            "routing.vias[index=1]",
            "J2.2",
        ]
        conflict_pairs = None
        for bounds, status, reason in cases:
            with self.subTest(bounds=bounds):
                self.edit(
                    "copper.toml",
                    lambda doc, bounds=bounds: doc.update(shapes=island_copper(bounds)),
                )
                result, _ = self.inspect()
                self.assertEqual((result["status"], result.get("reason")), (status, reason))
                if status == "connected":
                    self.assertEqual(result["path"], expected_connected_path)
                    if connected_path is None:
                        connected_path = result["path"]
                elif status == "conflict":
                    self.assertEqual(
                        result["pairs"],
                        [["copper.shapes[index=0]", "copper.shapes[index=1]"]],
                    )
                    conflict_pairs = result["pairs"]
                else:
                    self.assertEqual(
                        result["pairs"],
                        [["copper.shapes[index=0]", "copper.shapes[index=1]"]],
                    )

        self.edit(
            "copper.toml",
            lambda doc: doc.update(
                shapes=island_copper(("8.5", "5.5", "9.5", "6.5"), reverse=True)
            ),
        )
        reordered, _ = self.inspect()
        self.assertEqual(
            (reordered["status"], reordered["reason"]), ("conflict", "distinct-net-contact")
        )
        self.assertEqual(reordered["pairs"], conflict_pairs)

        self.edit(
            "copper.toml",
            lambda doc: doc.update(
                shapes=island_copper(("10.5", "5.5", "11.5", "6.5"), reverse=True)
            ),
        )
        connected, _ = self.inspect()
        self.assertEqual(connected["path"], connected_path)
        self.edit("study.toml", lambda doc: doc["ports"].reverse())
        reversed_terminals, _ = self.inspect()
        self.assertEqual(reversed_terminals["path"], connected_path[::-1])

    def test_unresolved_fill_span_and_offset_refuse_with_fields(self):
        self.edit("copper.toml", lambda doc: doc["shapes"][2].update(kind="dynamic"))
        result, _ = self.inspect()
        self.assertEqual(
            (result["status"], result["reason"], result["fields"]),
            ("unverified", "unresolved-fill", ["copper.shapes[index=1]"]),
        )
        self.edit("copper.toml", lambda doc: doc["shapes"][2].pop("kind"))
        self.edit(
            "board.toml",
            lambda doc: (
                doc["routing"]["vias"][0].pop("from_layer"),
                doc["routing"]["vias"][0].pop("to_layer"),
            ),
        )
        result, _ = self.inspect()
        self.assertEqual(
            (result["reason"], result["fields"]), ("unresolved-span", ["routing.vias[index=0]"])
        )
        self.edit(
            "board.toml",
            lambda doc: doc["routing"]["vias"][0].update(from_layer="TOP", to_layer="BOTTOM"),
        )
        self.edit("through.toml", lambda doc: doc["drill"].update(offset_x=D(".01")))
        result, _ = self.inspect()
        self.assertEqual(
            (result["reason"], result["fields"]), ("unsupported-contact", ["routing.vias[index=0]"])
        )

    def test_opening_removal_alternate_top_path_and_reorder(self):
        self.edit("copper.toml", lambda doc: doc["shapes"].pop())
        separated, _ = self.inspect()
        self.assertEqual(separated["reason"], "separate-islands")
        self.edit(
            "copper.toml",
            lambda doc: doc["shapes"].append(
                {"net": "GND", "layer": "TOP", "boundary": rectangle("1.8", "6.5", "22.8", "7.3")}
            ),
        )
        connected, _ = self.inspect()
        self.assertEqual(connected["path"], ["J1.2", "copper.shapes[index=1]", "J2.2"])
        self.edit("copper.toml", lambda doc: doc["shapes"].reverse())
        reordered, _ = self.inspect()
        self.assertEqual(connected, reordered)
        self.edit("copper.toml", lambda doc: doc["shapes"].pop(0))
        self.edit("copper.toml", lambda doc: doc["shapes"][1].pop("voids"))
        direct, _ = self.inspect()
        self.assertEqual(direct["status"], "connected")

    def test_route_cap_ambiguity_does_not_supply_definite_contact(self):
        self.edit("copper.toml", lambda doc: doc["shapes"].pop())
        self.edit(
            "board.toml",
            lambda doc: doc["routing"]["routes"].append(
                {
                    "net": "GND",
                    "layer": "TOP",
                    "width": D(".2"),
                    "start": [D("2.8"), D("6.9")],
                    "segments": [{"kind": "line", "to": [D("21.31"), D("6.9")]}],
                }
            ),
        )
        result, _ = self.inspect()
        self.assertEqual((result["status"], result["reason"]), ("unverified", "contact-unresolved"))
        self.assertIn("routing.routes[index=1]", result["fields"])

    def test_different_bore_bounds_do_not_share_graph_node_indexes(self):
        self.edit(
            "board.toml", lambda doc: doc["routing"]["vias"][0].update(at=[D("2.69"), D("6.9")])
        )
        for end, status in (("21.3999", "separated"), ("21.4", "unverified")):
            with self.subTest(end=end):
                self.edit(
                    "copper.toml",
                    lambda doc, end=end: doc["shapes"][2].update(
                        boundary=rectangle("19.5", "6.65", end, "7.15")
                    ),
                )
                result, _ = self.inspect()
                self.assertEqual(result["status"], status)
                self.assertEqual(result["terminals"][0]["top_vias"], ["routing.vias[index=0]"])

    def test_one_unplated_terminal_is_not_hidden_by_another_plated_via(self):
        recipe = tomllib.loads(
            (self.package / "through.toml").read_text(encoding="utf-8"), parse_float=D
        )
        recipe["name"] = "UNPLATED_RETURN"
        recipe["drill"]["plating"] = "NON_PLATED"
        (self.package / "unplated.toml").write_text(dumps(table(freeze(recipe))), encoding="utf-8")
        self.edit(
            "board.toml",
            lambda doc: (
                doc["padstacks"].append({"file": "unplated.toml"}),
                doc["routing"]["vias"][0].update(padstack="UNPLATED_RETURN"),
            ),
        )
        result, _ = self.inspect()
        self.assertEqual(
            (result["status"], result["reason"]), ("separated", "no-conducting-barrel")
        )
        self.assertEqual(result["terminals"][0]["landings"], [])
        self.assertTrue(result["terminals"][1]["landings"])

    def test_overlapping_drills_refuse_unmodeled_barrel_geometry(self):
        self.edit(
            "board.toml", lambda doc: doc["routing"]["vias"][1].update(at=[D("2.85"), D("6.9")])
        )
        result, _ = self.inspect()
        self.assertEqual(
            (result["status"], result["reason"], result["fields"]),
            (
                "unverified",
                "unsupported-drill-overlap",
                ["routing.vias[index=0]", "routing.vias[index=1]"],
            ),
        )
