"""Board queries share bounded land coverage and preserve source snapshots."""

import json
import unittest
from contextlib import redirect_stdout
from decimal import Decimal, Inexact, Rounded, localcontext
from io import StringIO
from pathlib import Path

from plaineda.application import Context, registry
from plaineda.cli import main
from plaineda.core.composition import field_path
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.resolution import EMPTY_RESOLVER
from tests.support import temporary_directory
from tests.via_span_support import CONTROLS, QUERY, hashes, prepare, read, rectangle, write


class ViaSpanCoverageTests(unittest.TestCase):
    def invoke(self, path, query=QUERY, *, machine=True):
        output = StringIO()
        with redirect_stdout(output):
            status = main(["board", "why", str(path), query] + (["--json"] if machine else []))
        self.assertEqual(status, 0, output.getvalue())
        return json.loads(output.getvalue()) if machine else output.getvalue()

    def test_all_seven_boundary_controls_and_source_provenance(self):
        with temporary_directory() as root:
            for name, edge, layers, expected in CONTROLS:
                with self.subTest(control=name):
                    package, _ = prepare(root / name, edge, layers)
                    before = hashes(root / name)
                    path = package / "board.toml"
                    reply = self.invoke(path)
                    value = reply["value"]
                    self.assertEqual(
                        value["declared_span"], {"from_layer": "TOP", "to_layer": "BOTTOM"}
                    )
                    self.assertEqual(value["status"], expected)
                    lands = {land["layer"]: land for land in value["required_lands"]}
                    self.assertEqual(lands["TOP"]["status"], "confirmed")
                    self.assertEqual(lands["BOTTOM"]["status"], expected)
                    self.assertEqual(lands["BOTTOM"]["extent"], [2.45, 6.6, 3.05, 7.2])
                    self.assertIn("PRIMARY", lands["BOTTOM"]["stackups"])
                    self.assertEqual("FLEX" in lands["BOTTOM"]["stackups"], name != "clear")
                    located = {
                        (Path(row.get("source", "")).name, row["field"]) for row in reply["origins"]
                    }
                    self.assertTrue(
                        {
                            ("board.toml", "routing.vias[index=0].at"),
                            ("board.toml", "routing.vias[index=0].from_layer"),
                            ("board.toml", "routing.vias[index=0].to_layer"),
                            ("through.toml", "drill"),
                            ("through.toml", "pads[index=1]"),
                            ("technology.toml", "stackups[index=0].layers"),
                        }.issubset(located),
                        located,
                    )
                    if name != "clear":
                        self.assertTrue(
                            {
                                ("technology.toml", "zones[index=0].boundary"),
                                ("technology.toml", "zones[index=0].stackup"),
                                ("technology.toml", "stackups[index=1].layers"),
                            }.issubset(located),
                            located,
                        )
                    terminal = self.invoke(path, machine=False)
                    for token in ("from_layer", "TOP", "to_layer", "BOTTOM", expected):
                        self.assertIn(token, terminal)
                    self.assertEqual(hashes(root / name), before)

    def test_omitted_span_is_unverified_at_via_record(self):
        with temporary_directory() as root:
            package, _ = prepare(root / "omitted", omitted=True)
            reply = self.invoke(package / "board.toml")
            self.assertEqual(reply["value"]["status"], "unverified")
            self.assertEqual(reply["value"]["reason"], "unresolved-span")
            self.assertEqual(reply["value"]["declared_span"], {})
            self.assertTrue(reply["value"]["repair"])
            self.assertEqual(reply["value"]["missing_span_fields"], ["from_layer", "to_layer"])
            self.assertIn("routing.vias[index=0]", [row["field"] for row in reply["origins"]])

    def test_unknown_land_and_offset_drill_never_confirm(self):
        with temporary_directory() as root:
            for key, change in (
                (
                    "land",
                    lambda v: (
                        v["pads"][1].pop("width"),
                        v["pads"][1].pop("height"),
                        v["pads"][1].update(shape="CIRCLE", diameter=Decimal("0.6")),
                    ),
                ),
                ("bore", lambda v: v["drill"].update(offset_x=Decimal("0.01"))),
            ):
                with self.subTest(geometry=key):
                    package, _ = prepare(root / key)
                    path = package / "through.toml"
                    value = read(path)
                    change(value)
                    write(path, value)
                    reply = self.invoke(package / "board.toml")
                    self.assertEqual(reply["value"]["status"], "unverified")
                    self.assertEqual(reply["value"]["reason"], "unsupported-contact")
                    self.assertTrue(reply["value"]["repair"])
                    self.assertIn(
                        "through.toml", {Path(o.get("source", "")).name for o in reply["origins"]}
                    )

    def test_nested_status_and_exact_decimal_context(self):
        with temporary_directory() as root:
            package, _ = prepare(root / "context")
            path = package / "board.toml"
            expected = self.invoke(path)
            for inexact, rounded in ((False, False), (False, True), (True, False), (True, True)):
                with self.subTest(inexact=inexact, rounded=rounded), localcontext() as context:
                    context.prec = 2
                    context.traps[Inexact] = context.traps[Rounded] = True
                    context.clear_flags()
                    context.flags[Inexact], context.flags[Rounded] = inexact, rounded
                    flags, traps = dict(context.flags), dict(context.traps)
                    self.assertEqual(self.invoke(path), expected)
                    self.assertEqual(context.prec, 2)
                    self.assertEqual(dict(context.flags), flags)
                    self.assertEqual(dict(context.traps), traps)
            self.assertEqual(self.invoke(path, QUERY + ".status")["value"], "unverified")

    def test_unknown_zone_and_clear_bore_use_same_bounded_geometry(self):
        with temporary_directory() as root:
            package, technology = prepare(root / "geometry")
            value = read(technology)
            value["zones"][0]["boundary"] = rectangle("2.72", "6.87", "2.78", "6.93")
            write(technology, value)
            self.assertEqual(self.invoke(package / "board.toml")["value"]["status"], "confirmed")
            value["zones"][0]["boundary"] = {"type": "circle", "center": [2, 7], "radius": 1}
            write(technology, value)
            reply = self.invoke(package / "board.toml")["value"]
            self.assertEqual(reply["status"], "unverified")
            self.assertEqual(reply["reason"], "stackup-coverage-unverified")

    def test_regular_lands_bind_to_authored_rows_after_reorder(self):
        with temporary_directory() as root:
            package, _ = prepare(root / "compact")
            path = package / "through.toml"
            value = read(path)
            value["pads"].reverse()
            write(path, value)
            reply = self.invoke(package / "board.toml")
            fields = {
                row["field"]
                for row in reply["origins"]
                if Path(row.get("source", "")).name == "through.toml"
            }
            self.assertTrue({"pads[index=0]", "pads[index=1]"} <= fields, fields)
            self.assertEqual(reply["value"]["status"], "unverified")

    def test_only_intersecting_zone_uses_its_authored_row_after_canonical_sort(self):
        with temporary_directory() as root:
            package, technology = prepare(root / "zone-origins")
            value = read(technology)
            value["zones"][0]["name"] = "ZZ_TOUCH"
            value["zones"].append(
                {
                    "name": "AA_REMOTE",
                    "stackup": "FLEX",
                    "boundary": rectangle("30", "20", "31", "21"),
                }
            )
            write(technology, value)
            reply = self.invoke(package / "board.toml")
            fields = {
                row["field"]
                for row in reply["origins"]
                if Path(row.get("source", "")).name == "technology.toml"
            }
            self.assertIn("zones[index=0].boundary", fields)
            self.assertIn("zones[index=0].stackup", fields)
            self.assertFalse(any(field.startswith("zones[index=1]") for field in fields), fields)
            self.assertEqual(reply["value"]["status"], "unverified")

    def test_captured_source_graph_rejects_changed_geometry(self):
        with temporary_directory() as root:
            package, technology = prepare(root / "snapshot")
            loaded = registry().load(package / "board.toml", Context(EMPTY_RESOLVER))
            technology.write_bytes(technology.read_bytes() + b"\n# intervening edit\n")
            with self.assertRaises(PlainEDAError):
                registry().read(loaded, field_path(QUERY))


if __name__ == "__main__":
    unittest.main()
