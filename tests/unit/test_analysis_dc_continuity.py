"""Scalar DC rails use captured Board copper without asserting a native solve."""

import json
import shutil
import tomllib
import unittest
from decimal import Decimal as D
from decimal import Inexact, Rounded, localcontext
from pathlib import Path
from unittest.mock import patch

from plaineda.analysis.application import summary
from plaineda.application import Context, registry
from plaineda.board.source import load as load_board
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import canonical_json, dumps, freeze, table
from plaineda.core.resolution import Resolver
from plaineda.core.source_graph import SourceGraph
from tests.support import temporary_directory
from tests.unit.test_analysis_return_connectivity import island_copper, rectangle

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/analysis/board-return-connectivity"


class DcContinuityTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(temporary_directory()) / "relocated"
        shutil.copytree(FIXTURE, self.root)
        self.package = self.root / "board-return-connectivity"
        self.write(
            "study.toml",
            {
                "schema": "plaineda/analysis/1",
                "kind": "board-dc-drop",
                "board": "board.toml",
                "temperature": "20 degC",
                "source": {"positive": "J1.1", "negative": "J1.2", "voltage": "1 V"},
                "sink": {"positive": "J2.1", "negative": "J2.2", "current": "100 mA"},
            },
        )
        self.edit("board.toml", lambda doc: doc.pop("routing"))
        self.write(
            "copper.toml",
            {
                "schema": "plaineda/board-copper/1",
                "shapes": [
                    {"net": net, "layer": "TOP", "boundary": rectangle(left, low, right, high)}
                    for net, low, high in (("SIGNAL", "4.5", "5.5"), ("GND", "6.4", "7.4"))
                    for left, right in (("1.4", "12.1"), ("11.9", "22.6"))
                ],
            },
        )

    def write(self, name, document):
        (self.package / name).write_text(dumps(table(freeze(document))), encoding="utf-8")

    def edit(self, name, change):
        doc = tomllib.loads((self.package / name).read_text(encoding="utf-8"), parse_float=D)
        change(doc)
        self.write(name, doc)

    def inspect(self):
        loaded = registry().load(self.package / "study.toml", Context(Resolver(())), portable=True)
        doc = json.loads(canonical_json(loaded.display))
        self.assertEqual(doc["readiness"]["status"], "blocked")
        self.assertEqual(doc["continuity"]["status"], "unverified")
        self.assertIn(
            "NATIVE_EXECUTION_UNQUALIFIED", {i["code"] for i in doc["readiness"]["issues"]}
        )
        self.assertNotIn("output", doc)
        for key in ("supply_path", "return_path"):
            rail = doc["continuity"][key]
            self.assertEqual(rail["basis"], "declared-copper")
            if rail["status"] != "connected":
                self.assertNotIn("path", rail)
        return doc, loaded

    def test_signed_order_and_canonical_selectors(self):
        doc, loaded = self.inspect()
        for key, net, contacts in (
            ("supply_path", "SIGNAL", ["J1.1", "J2.1"]),
            ("return_path", "GND", ["J1.2", "J2.2"]),
        ):
            rail = doc["continuity"][key]
            self.assertEqual(
                (rail["net"], rail["contacts"], rail["status"]), (net, contacts, "connected")
            )
            self.assertEqual((rail["path"][0], rail["path"][-1]), tuple(contacts))
            self.assertEqual(len(rail["path"]), 4)
            human = dict(summary(loaded))[key.replace("_", " ").capitalize()]
            self.assertTrue(all(word in human for word in (*contacts, net, "connected")))
        self.edit("copper.toml", lambda d: d["shapes"].reverse())
        reordered, _ = self.inspect()
        self.assertEqual(doc["continuity"], reordered["continuity"])

        def reverse_direction(doc):
            source, sink = doc["source"], doc["sink"]
            doc["source"] = {
                "positive": sink["positive"],
                "negative": sink["negative"],
                "voltage": "1 V",
            }
            doc["sink"] = {
                "positive": source["positive"],
                "negative": source["negative"],
                "current": "100 mA",
            }

        self.edit("study.toml", reverse_direction)
        reverse, _ = self.inspect()
        for key in ("supply_path", "return_path"):
            self.assertEqual(
                reverse["continuity"][key]["path"], doc["continuity"][key]["path"][::-1]
            )

    def test_polarities_exchange_the_rails(self):
        original, _ = self.inspect()

        def exchange(doc):
            for side in ("source", "sink"):
                doc[side]["positive"], doc[side]["negative"] = (
                    doc[side]["negative"],
                    doc[side]["positive"],
                )

        self.edit("study.toml", exchange)
        exchanged, _ = self.inspect()
        self.assertEqual(
            exchanged["continuity"]["supply_path"], original["continuity"]["return_path"]
        )
        self.assertEqual(
            exchanged["continuity"]["return_path"], original["continuity"]["supply_path"]
        )

    def test_continuity_is_independent_of_caller_decimal_precision(self):
        expected, _ = self.inspect()
        with localcontext() as context:
            context.prec = 2
            context.traps[Inexact] = True
            context.traps[Rounded] = True
            context.clear_flags()
            actual, _ = self.inspect()
            self.assertFalse(any(context.flags.values()))
        self.assertEqual(actual["continuity"], expected["continuity"])

    def test_shared_via_and_route_extraction(self):
        for name in ("board.toml", "copper.toml"):
            shutil.copyfile(FIXTURE / "board-return-connectivity" / name, self.package / name)
        doc, _ = self.inspect()
        for key in ("supply_path", "return_path"):
            self.assertEqual(doc["continuity"][key]["status"], "connected")
        self.assertIn("routing.vias[index=0]", doc["continuity"]["return_path"]["path"])
        self.assertIn("routing.routes[index=0]", doc["continuity"]["supply_path"]["path"])
        expected_rails = {
            key: doc["continuity"][key] for key in ("supply_path", "return_path")
        }
        with localcontext() as context:
            context.prec = 2
            context.traps[Inexact] = True
            context.traps[Rounded] = True
            context.clear_flags()
            before = (
                context.prec,
                context.Emin,
                context.Emax,
                dict(context.traps),
                dict(context.flags),
            )
            low_precision, _ = self.inspect()
            after = (
                context.prec,
                context.Emin,
                context.Emax,
                dict(context.traps),
                dict(context.flags),
            )
        self.assertEqual(after, before)
        for key, expected in expected_rails.items():
            self.assertEqual(low_precision["continuity"][key], expected)

    def test_supply_route_partition_uses_inspected_owner(self):
        variants = (
            [
                {
                    "net": "SIGNAL",
                    "layer": "TOP",
                    "width": D(".2"),
                    "start": [D("2"), D("5")],
                    "segments": [{"kind": "line", "to": [D("22"), D("5")]}],
                }
            ],
            [
                {
                    "net": "SIGNAL",
                    "layer": "TOP",
                    "width": D(".2"),
                    "start": [D("2"), D("5")],
                    "segments": [
                        {"kind": "line", "to": [D("12"), D("5")]},
                        {"kind": "line", "to": [D("22"), D("5")]},
                    ],
                }
            ],
            [
                {
                    "net": "SIGNAL",
                    "layer": "TOP",
                    "width": D(".2"),
                    "start": [D("12"), D("5")],
                    "segments": [{"kind": "line", "to": [D("22"), D("5")]}],
                },
                {
                    "net": "SIGNAL",
                    "layer": "TOP",
                    "width": D(".2"),
                    "start": [D("2"), D("5")],
                    "segments": [{"kind": "line", "to": [D("12"), D("5")]}],
                },
            ],
        )
        expected = ["J1.1", "routing.routes[index=0]", "J2.1"]
        for routes in (*variants, variants[-1][::-1]):
            with self.subTest(routes=len(routes)):
                source = FIXTURE / "board-return-connectivity" / "board.toml"
                shutil.copyfile(source, self.package / "board.toml")

                def replace_routes(document, routes=routes):
                    document["routing"]["routes"] = routes

                self.edit("board.toml", replace_routes)
                self.edit(
                    "copper.toml",
                    lambda document: document.update(
                        shapes=[shape for shape in document["shapes"] if shape["net"] != "SIGNAL"]
                    ),
                )
                doc, _ = self.inspect()
                inspected = load_board(self.package / "board.toml")
                self.assertEqual(
                    len(inspected.document.require("routing").require("routes")), 1
                )
                self.assertEqual(doc["continuity"]["supply_path"]["status"], "connected")
                self.assertEqual(doc["continuity"]["supply_path"]["path"], expected)

        self.edit(
            "board.toml",
            lambda document: document["routing"].update(
                routes=[
                    {
                        "net": "SIGNAL",
                        "layer": "TOP",
                        "width": D(".2"),
                        "start": [D("2"), D("5")],
                        "segments": [{"kind": "line", "to": [D("11.75"), D("5")]}],
                    },
                    {
                        "net": "SIGNAL",
                        "layer": "TOP",
                        "width": D(".2"),
                        "start": [D("12.25"), D("5")],
                        "segments": [{"kind": "line", "to": [D("22"), D("5")]}],
                    },
                ]
            ),
        )
        doc, _ = self.inspect()
        inspected = load_board(self.package / "board.toml")
        self.assertEqual(len(inspected.document.require("routing").require("routes")), 2)
        self.assertEqual(doc["continuity"]["supply_path"]["status"], "separated")
        self.assertNotIn("path", doc["continuity"]["supply_path"])

    def test_each_open_rail_and_boundary_contact(self):
        for index, key, code, low, high in (
            (1, "supply_path", "SUPPLY_PATH_OPEN", "4.5", "5.5"),
            (3, "return_path", "RETURN_PATH_OPEN", "6.4", "7.4"),
        ):
            original = (self.package / "copper.toml").read_bytes()
            for left, status, reason in (
                ("12.1001", "separated", "coplanar-gap"),
                ("12.1", "unverified", "contact-unresolved"),
                ("12.0999", "connected", None),
            ):
                with self.subTest(key=key, left=left):
                    self.edit(
                        "copper.toml",
                        lambda d, index=index, left=left, low=low, high=high: d["shapes"][
                            index
                        ].update(boundary=rectangle(left, low, "22.6", high)),
                    )
                    doc, _ = self.inspect()
                    rail = doc["continuity"][key]
                    self.assertEqual((rail["status"], rail.get("reason")), (status, reason))
                    issues = [i for i in doc["readiness"]["issues"] if i["code"] == code]
                    self.assertEqual(bool(issues), status == "separated")
                    if status != "connected":
                        self.assertEqual(len(rail["fields"]), 2)
                    if issues:
                        self.assertTrue(issues[0]["location"] and issues[0]["remedy"])
            (self.package / "copper.toml").write_bytes(original)

    def test_layer_dynamic_and_foreign_net_guards(self):
        copper = self.package / "copper.toml"
        original = copper.read_bytes()
        for change, status, reason in (
            ({"layer": "BOTTOM"}, "separated", "layer-discontinuity"),
            ({"kind": "dynamic"}, "unverified", "unresolved-fill"),
        ):
            self.edit("copper.toml", lambda d, change=change: d["shapes"][3].update(change))
            doc, _ = self.inspect()
            rail = doc["continuity"]["return_path"]
            self.assertEqual((rail["status"], rail["reason"]), (status, reason))
            self.assertEqual(len(rail["fields"]), 1)
            copper.write_bytes(original)
        self.edit(
            "copper.toml",
            lambda d: d["shapes"].append(
                {"net": "GND", "layer": "TOP", "boundary": rectangle("8", "5.4", "9", "6.5")}
            ),
        )
        doc, _ = self.inspect()
        for key in ("supply_path", "return_path"):
            rail = doc["continuity"][key]
            self.assertEqual((rail["status"], rail["reason"]), ("conflict", "distinct-net-contact"))
            self.assertEqual(len(rail["pairs"]), 1)

    def test_foreign_contacts_are_reported_only_on_terminal_reachable_pieces(self):
        shutil.copyfile(
            FIXTURE / "board-return-connectivity" / "board.toml", self.package / "board.toml"
        )
        cases = (
            (("10.5", "5.5", "11.5", "6.5"), "connected", None),
            (("9.5", "5.5", "10", "6.5"), "connected", None),
            (("8.5", "5.5", "9.5", "6.5"), "conflict", "distinct-net-contact"),
            (
                ("9", "5.5", "9.5", "6.5"),
                "unverified",
                "possible-distinct-net-contact",
            ),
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
                doc, _ = self.inspect()
                result = doc["continuity"]["return_path"]
                self.assertEqual((result["status"], result.get("reason")), (status, reason))
                if status == "connected":
                    self.assertEqual(result["path"], expected_connected_path)
                    if connected_path is None:
                        connected_path = result["path"]
                else:
                    self.assertEqual(
                        result["pairs"],
                        [["copper.shapes[index=0]", "copper.shapes[index=1]"]],
                    )
                    if status == "conflict":
                        conflict_pairs = result["pairs"]

        self.edit(
            "copper.toml",
            lambda doc: doc.update(
                shapes=island_copper(("8.5", "5.5", "9.5", "6.5"), reverse=True)
            ),
        )
        reordered, _ = self.inspect()
        reordered_return = reordered["continuity"]["return_path"]
        self.assertEqual(
            (reordered_return["status"], reordered_return["reason"]),
            ("conflict", "distinct-net-contact"),
        )
        self.assertEqual(reordered_return["pairs"], conflict_pairs)

        self.edit(
            "copper.toml",
            lambda doc: doc.update(
                shapes=island_copper(("10.5", "5.5", "11.5", "6.5"), reverse=True)
            ),
        )
        connected, _ = self.inspect()
        connected_return = connected["continuity"]["return_path"]
        self.assertEqual(connected_return["path"], connected_path)

        def reverse_terminals(document):
            source, sink = document["source"], document["sink"]
            document["source"] = {
                "positive": sink["positive"],
                "negative": sink["negative"],
                "voltage": source["voltage"],
            }
            document["sink"] = {
                "positive": source["positive"],
                "negative": source["negative"],
                "current": sink["current"],
            }

        self.edit("study.toml", reverse_terminals)
        reversed_terminals, _ = self.inspect()
        self.assertEqual(
            reversed_terminals["continuity"]["return_path"]["path"], connected_path[::-1]
        )

    def test_both_displaced_rail_shapes_keep_canonical_diagnostics(self):
        def displace(doc):
            for shape in doc["shapes"]:
                if shape["net"] == "GND":
                    shape["layer"] = "BOTTOM"

        self.edit("copper.toml", displace)
        original, _ = self.inspect()
        rail = original["continuity"]["return_path"]
        self.assertEqual((rail["status"], rail["reason"]), ("separated", "layer-discontinuity"))
        self.assertEqual(len(rail["fields"]), 2)
        self.assertEqual(rail["fields"], sorted(rail["fields"]))
        self.assertEqual(original["continuity"]["supply_path"]["status"], "connected")
        self.edit("copper.toml", lambda doc: doc["shapes"].reverse())
        reordered, _ = self.inspect()
        self.assertEqual(reordered["continuity"], original["continuity"])

    def test_bottom_mounted_terminals_connect_and_keep_foreign_contact_guards(self):
        original_board = FIXTURE / "board-return-connectivity" / "board.toml"
        original_copper = FIXTURE / "board-return-connectivity" / "copper.toml"
        shutil.copyfile(original_board, self.package / "board.toml")
        shutil.copyfile(original_copper, self.package / "copper.toml")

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
        doc, _ = self.inspect()
        expected_return = [
            "J1.2",
            "routing.vias[index=0]",
            "copper.shapes[index=0]",
            "copper.shapes[index=1]",
            "copper.shapes[index=2]",
            "routing.vias[index=1]",
            "J2.2",
        ]
        for key in ("supply_path", "return_path"):
            self.assertEqual(doc["continuity"][key]["status"], "connected")
        self.assertEqual(doc["continuity"]["return_path"]["path"], expected_return)
        self.assertEqual(
            [item["layer"] for item in doc["continuity"]["return_path"]["terminals"]],
            ["BOTTOM", "BOTTOM"],
        )
        self.assertEqual(
            [item["vias"] for item in doc["continuity"]["return_path"]["terminals"]],
            [["routing.vias[index=0]"], ["routing.vias[index=1]"]],
        )
        self.assertTrue(
            all(
                not item["top_vias"] and item["landings"][0]["layer"] == "TOP"
                for item in doc["continuity"]["return_path"]["terminals"]
            )
        )

        def reverse_contacts(document):
            source, sink = document["source"], document["sink"]
            document["source"] = {
                "positive": sink["positive"],
                "negative": sink["negative"],
                "voltage": source["voltage"],
            }
            document["sink"] = {
                "positive": source["positive"],
                "negative": source["negative"],
                "current": sink["current"],
            }

        self.edit("study.toml", reverse_contacts)
        reversed_doc, _ = self.inspect()
        self.assertEqual(reversed_doc["continuity"]["return_path"]["path"], expected_return[::-1])

        shutil.copyfile(original_board, self.package / "board.toml")
        shutil.copyfile(original_copper, self.package / "copper.toml")
        self.edit("copper.toml", lambda document: document["shapes"][2].update(net="SIGNAL"))
        top_control, _ = self.inspect()
        top_conflict = top_control["continuity"]["return_path"]
        self.assertEqual(
            (top_conflict["status"], top_conflict["reason"]),
            ("conflict", "distinct-net-contact"),
        )

        def mirror_copper(document):
            for shape in document["shapes"]:
                if shape["net"] == "GND":
                    shape["layer"] = "TOP"
            document["shapes"][2]["layer"] = "TOP"

        self.edit("board.toml", mirror_board)
        self.edit("copper.toml", mirror_copper)
        self.edit("copper.toml", lambda document: document["shapes"][2].update(net="SIGNAL"))
        mirrored_conflict, _ = self.inspect()
        bottom_conflict = mirrored_conflict["continuity"]["return_path"]
        self.assertEqual(
            (bottom_conflict["status"], bottom_conflict["reason"]),
            ("conflict", "distinct-net-contact"),
        )
        self.assertEqual(bottom_conflict["pairs"], top_conflict["pairs"])

    def test_plated_barrel_is_required_between_top_and_bottom_pads(self):
        shutil.copyfile(
            FIXTURE / "board-return-connectivity" / "board.toml", self.package / "board.toml"
        )
        shutil.copyfile(
            FIXTURE / "board-return-connectivity" / "copper.toml", self.package / "copper.toml"
        )

        def place_second_on_bottom(document):
            second = document["placement"]["components"][1]
            second["at"] = list(document["placement"]["components"][0]["at"])
            second["side"] = "bottom"
            second["rotation"] = D("270")
            document["routing"]["routes"] = []
            document["routing"]["vias"] = [document["routing"]["vias"][0]]
            document["routing"]["vias"][0]["at"] = [D("2"), D("6.9")]

        self.edit("board.toml", place_second_on_bottom)
        self.edit("copper.toml", lambda document: document.update(shapes=[]))
        connected, _ = self.inspect()
        rail = connected["continuity"]["return_path"]
        self.assertEqual(
            (rail["status"], rail["path"]),
            (
                "connected",
                ["J1.2", "routing.vias[index=0]", "J2.2"],
            ),
        )
        self.assertEqual([item["layer"] for item in rail["terminals"]], ["TOP", "BOTTOM"])
        self.assertEqual(
            [item["vias"] for item in rail["terminals"]],
            [["routing.vias[index=0]"], ["routing.vias[index=0]"]],
        )
        self.assertEqual(
            [item["top_vias"] for item in rail["terminals"]], [["routing.vias[index=0]"], []]
        )

        self.edit("through.toml", lambda document: document["drill"].update(plating="NON_PLATED"))
        separated, _ = self.inspect()
        rail = separated["continuity"]["return_path"]
        self.assertEqual((rail["status"], rail["reason"]), ("separated", "no-conducting-barrel"))
        self.assertEqual(
            [item["vias"] for item in rail["terminals"]],
            [["routing.vias[index=0]"], ["routing.vias[index=0]"]],
        )
        self.assertTrue(
            any(issue["code"] == "RETURN_PATH_OPEN" for issue in separated["readiness"]["issues"])
        )

    def test_bottom_coplanar_gap_and_layer_discontinuity_diagnostics(self):
        def bottom_mount(document):
            for component in document["placement"]["components"]:
                component["side"] = "bottom"
                component["rotation"] = D("270")

        self.edit("board.toml", bottom_mount)

        def separated_rectangles(document, second_left):
            document["shapes"] = [
                {
                    "net": "GND",
                    "layer": "BOTTOM",
                    "boundary": rectangle("1.4", "6.4", "12.1", "7.4"),
                },
                {
                    "net": "GND",
                    "layer": "BOTTOM",
                    "boundary": rectangle(second_left, "6.4", "22.6", "7.4"),
                },
            ]

        for left, status, reason in (
            ("12.1001", "separated", "coplanar-gap"),
            ("12.1", "unverified", "contact-unresolved"),
            ("12.0999", "connected", None),
        ):
            with self.subTest(left=left):
                self.edit(
                    "copper.toml",
                    lambda document, left=left: separated_rectangles(document, left),
                )
                doc, _ = self.inspect()
                rail = doc["continuity"]["return_path"]
                self.assertEqual((rail["status"], rail.get("reason")), (status, reason))

        self.edit("copper.toml", lambda document: separated_rectangles(document, "11.9"))
        self.edit("copper.toml", lambda document: document["shapes"][1].update(layer="TOP"))
        one_layer_break, _ = self.inspect()
        rail = one_layer_break["continuity"]["return_path"]
        self.assertEqual((rail["status"], rail["reason"]), ("separated", "layer-discontinuity"))
        self.assertEqual(len(rail["fields"]), 1)
        self.assertIn("copper.shapes[index=1]", rail["fields"])

        def move_second_connector_to_top(document):
            second = document["placement"]["components"][1]
            second.pop("side", None)
            second["rotation"] = D("90")

        self.edit("board.toml", move_second_connector_to_top)
        two_layer_breaks, _ = self.inspect()
        rail = two_layer_breaks["continuity"]["return_path"]
        self.assertEqual((rail["status"], rail["reason"]), ("separated", "layer-discontinuity"))
        self.assertEqual(len(rail["fields"]), 2)
        self.assertEqual(rail["fields"], ["copper.shapes[index=0]", "copper.shapes[index=1]"])

    def test_single_capture_and_stale_input_guard(self):
        consumed = []
        original = SourceGraph.read_bytes

        def read(graph, path):
            consumed.append(path)
            return original(graph, path)

        with patch.object(SourceGraph, "read_bytes", read):
            _, loaded = self.inspect()
        self.assertEqual(len(consumed), len(set(consumed)))
        for source in loaded.snapshot.inputs:
            original_bytes = source.path.read_bytes()
            source.path.write_bytes(original_bytes + b"\n# edited after capture\n")
            with self.assertRaises(PlainEDAError) as caught:
                loaded.snapshot.verify()
            self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
            source.path.write_bytes(original_bytes)
        loaded.snapshot.verify()
