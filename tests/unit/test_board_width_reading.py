"""Effective widths preserve sparse semantics and only identify exact authored owners."""

import unittest
from decimal import Decimal
from pathlib import Path

from plaineda.application import Context, registry
from plaineda.board.comparison import compare
from plaineda.board.source import load as load_board
from plaineda.core.composition import field_path
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import digest
from plaineda.core.resolution import EMPTY_RESOLVER
from tests.board_width_support import QUERY, invoke, route, width_ownership_route, write
from tests.support import temporary_directory


class BoardWidthReadingTests(unittest.TestCase):
    def test_equal_and_inherited_collinear_widths_follow_their_owners_after_edit(self):
        for fixed in (False, True):
            for relationship in ("inline", "file", "ref"):
                with (
                    self.subTest(fixed=fixed, relationship=relationship),
                    temporary_directory() as root,
                ):
                    path = write(root, width_ownership_route(fixed=fixed), relationship)
                    source = path if relationship == "inline" else root / "routes.toml"
                    source.write_text(source.read_text().replace("width=0.20\n", "width=0.30\n"))
                    for index, expected in ((0, 0.2), (1, 0.3)):
                        status, result = invoke(path, QUERY.replace("index=0", f"index={index}"))
                        self.assertEqual(status, 0, result)
                        self.assertEqual(result["value"], expected)
                        prefix = "routing." if relationship == "inline" else ""
                        field = prefix + "routes[index=0]."
                        field += "segments[index=0].width" if index == 0 else "width"
                        self.assertEqual(result["origins"][0]["field"], field)

    def test_arc_uses_board_unit_and_its_explicit_equal_override(self):
        body = """[[routes]]
net="N"
layer="TOP"
fixed=true
start=[100,0]
width=8
segments=[
  {kind="arc",to=[200,100],center=[100,100],clockwise=false,width=8},
  {kind="line",to=[200,200],width=10},
]
"""
        with temporary_directory() as root:
            path = write(root, body)
            path.write_text(path.read_text().replace('units = "mm"', 'units = "mil"'))
            for index, expected in ((0, 8), (1, 10)):
                with self.subTest(index=index):
                    query = QUERY.replace("index=0", f"index={index}")
                    status, result = invoke(path, query)
                    self.assertEqual(status, 0, result)
                    self.assertEqual(result["value"], expected)
                    self.assertEqual(result["unit"], "mil")
                    self.assertEqual(
                        result["origins"][0]["field"],
                        f"routing.routes[index=0].segments[index={index}].width",
                    )

    def test_repeated_segment_rows_use_selected_ordinal_not_equal_row_value(self):
        body = """[[routes]]
net="N"
layer="TOP"
fixed=true
start=[0,0]
width=0.2
segments=[
  {kind="line",to=[2,0]},
  {kind="line",to=[0,0]},
  {kind="line",to=[2,0],width=0.2},
]
"""
        with temporary_directory() as root:
            path = write(root, body)
            status, result = invoke(path, QUERY.replace("index=0", "index=2"))
            self.assertEqual(status, 0, result)
            self.assertEqual(
                result["origins"][0]["field"],
                "routing.routes[index=0].segments[index=2].width",
            )

    def test_equal_override_changes_owner_and_input_only_then_controls_next_edit(self):
        with temporary_directory() as root:
            path = write(root, route())
            before_board = load_board(path).value
            before = registry().load(path, Context(EMPTY_RESOLVER))
            self.assertEqual(
                invoke(path)[1]["origins"][0]["field"], "routing.routes[index=0].width"
            )
            write(root, route(width=",width=0.2"))
            after = registry().load(path, Context(EMPTY_RESOLVER))
            self.assertEqual(compare(before_board, load_board(path).value), ())
            self.assertEqual(after.document, before.document)
            self.assertEqual(digest(after.semantic), digest(before.semantic))
            self.assertNotEqual(after.snapshot.digest, before.snapshot.digest)
            status, result = invoke(path)
            self.assertEqual(status, 0, result)
            owner = "routing.routes[index=0].segments[index=0].width"
            self.assertEqual(result["origins"][0]["field"], owner)
            self.assertEqual(result["unit"], "mm")
            path.write_text(path.read_text().replace("width=0.2\n", "width=0.3\n"))
            self.assertEqual(invoke(path)[1]["value"], 0.2)
            self.assertEqual(after.document, before.document)

    def test_reordered_same_width_rows_bind_by_decoded_geometry_for_each_relationship(self):
        with temporary_directory() as root:
            for relation, category, prefix in (
                ("inline", "inline", "routing."),
                ("file", "owned-file", ""),
                ("ref", "shared-ref", ""),
            ):
                with self.subTest(relation=relation):
                    path = write(
                        root, route("M") + route("N", start="[0,2]", end="[2,2]"), relation
                    )
                    status, result = invoke(path)
                    self.assertEqual(status, 0, result)
                    origin = result["origins"][0]
                    self.assertEqual(origin["category"], category)
                    self.assertEqual(origin["field"], prefix + "routes[index=1].width")
                    self.assertEqual(
                        Path(origin["source"]), path if prefix else root / "routes.toml"
                    )

    def test_normalized_reverse_merge_and_split_do_not_borrow_an_owner(self):
        controls = (
            route(start="[2,0]", end="[0,0]", extra=""),
            route(end="[1,0]", extra="") + route(start="[1,0]", extra=""),
            route(extra="") + route(start="[1,0]", end="[1,1]", extra=""),
        )
        with temporary_directory() as root:
            for body in controls:
                with self.subTest(body=body):
                    path = write(root, body)
                    loaded = registry().load(path, Context(EMPTY_RESOLVER))
                    query = "routing.routes[index=0].segments[index=0].width"
                    reading = registry().read(loaded, field_path(query))
                    self.assertEqual(reading.value, Decimal("0.2"))
                    self.assertTrue(reading.origins)
                    self.assertTrue(
                        all(row.category == "default/derived" for row in reading.origins)
                    )
                    self.assertTrue(all(not row.source for row in reading.origins))

    def test_physically_equal_rows_with_different_width_owners_remain_ambiguous(self):
        with temporary_directory() as root:
            path = write(root, route() + route(width=",width=0.2"))
            status, result = invoke(path, "routing.routes[index=0].segments[index=0].width")
            self.assertEqual(status, 0, result)
            self.assertEqual(result["value"], 0.2)
            self.assertEqual(result["origins"][0]["category"], "default/derived")
            self.assertNotIn("source", result["origins"][0])

    def test_duplicate_exact_rows_remain_derived_and_natural_selector_remains_ambiguous(self):
        with temporary_directory() as root:
            path = write(root, route() + route())
            status, result = invoke(path)
            self.assertEqual(status, 1)
            self.assertEqual(result["error"], "DUPLICATE_ID")
            status, result = invoke(path, "routing.routes[index=0].segments[index=0].width")
            self.assertEqual(status, 0, result)
            self.assertEqual(result["origins"][0]["category"], "default/derived")
            self.assertNotIn("source", result["origins"][0])

    def test_quoted_paths_and_missing_selectors_keep_their_diagnostics(self):
        with temporary_directory() as root:
            path = write(root, route())
            query = '"routing"."routes"[net="N"]."segments"[index=0]."width"'
            status, result = invoke(path, query)
            self.assertEqual(status, 0, result)
            self.assertEqual(result["field"], query)
            for query in (
                QUERY.replace("net=N", "net=missing"),
                QUERY.replace("index=0", "index=10"),
                QUERY.replace(".width", ".widht"),
            ):
                with self.subTest(query=query):
                    status, result = invoke(path, query)
                    self.assertEqual(status, 1)
                    self.assertEqual(result["error"], "FIELD_NOT_FOUND")
                    self.assertEqual(result["location"], query)

    def test_snapshot_guard_rejects_changed_consumed_source(self):
        with temporary_directory() as root:
            path = write(root, route(), "ref")
            loaded = registry().load(path, Context(EMPTY_RESOLVER))
            declared = root / "routes.toml"
            declared.write_text(declared.read_text().replace("width=0.2", "width=0.3"))
            with self.assertRaises(PlainEDAError) as caught:
                registry().read(loaded, field_path(QUERY))
            self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")

    def test_human_output_shows_value_unit_and_different_controlling_field(self):
        with temporary_directory() as root:
            path = write(root, route(), "ref")
            status, result = invoke(path, machine=False)
            self.assertEqual(status, 0, result)
            for expected in ("0.2 mm", "routes.toml", "(routes[index=0].width)"):
                self.assertIn(expected, result)


if __name__ == "__main__":
    unittest.main()
