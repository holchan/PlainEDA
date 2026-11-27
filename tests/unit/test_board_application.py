"""Board public workflows resolve owned files, explain sources and rename actual uses."""

import io
import json
import shutil
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from plaineda.board import model as m
from plaineda.board import source
from plaineda.cli import main
from plaineda.commands.refactor import prepare
from plaineda.core.document import dumps, freeze, load, table
from plaineda.core.geometry import Point
from plaineda.core.resolution import EMPTY_RESOLVER
from tests.support import temporary_directory

EXAMPLE = Path(__file__).resolve().parents[2] / "docs/examples/board/two-components-routed"


def invoke(arguments):
    output = io.StringIO()
    with redirect_stdout(output):
        code = main([*arguments, "--json"])
    return code, json.loads(output.getvalue())


class BoardApplicationTests(unittest.TestCase):
    def test_create_validate_graph_inspect_and_diff_without_workspace(self):
        with temporary_directory() as root:
            path = root / "controller.toml"
            status, _ = invoke(["board", "new", "Controller", "--output", str(path)])
            self.assertEqual(status, 0)
            for action in ("validate", "inspect", "graph", "refs"):
                with self.subTest(action=action):
                    status, result = invoke(["board", action, str(path)])
                    self.assertEqual(status, 0)
                    self.assertTrue(result)
            status, result = invoke(["board", "diff", str(path), str(path)])
            self.assertEqual(status, 0)
            self.assertTrue(result["equivalent"])

    def test_wrong_domain_alias_is_refused(self):
        example = EXAMPLE.parents[1] / "schematic/blank/schematic.toml"
        status, result = invoke(["board", "validate", str(example)])
        self.assertEqual(status, 1)
        self.assertIn("SOURCE_DOMAIN_MISMATCH", str(result))

    def test_why_follows_routing_file_with_structural_selector(self):
        status, result = invoke(
            ["board", "why", str(EXAMPLE / "board.toml"), "routing.routes[index=0].width"]
        )
        self.assertEqual(status, 0)
        self.assertEqual(result["value"], 0.2)
        self.assertEqual(result["origins"][0]["category"], "owned-file")
        self.assertTrue(result["origins"][0]["source"].replace("\\", "/").endswith("routing.toml"))

    def test_why_follows_footprint_definition_through_shared_domain(self):
        status, result = invoke(
            [
                "board",
                "why",
                str(EXAMPLE / "board.toml"),
                "footprints[r0402].state.design.accuracy",
            ]
        )
        self.assertEqual(status, 0)
        self.assertEqual(result["origins"][0]["category"], "owned-file")
        self.assertTrue(result["origins"][0]["source"].replace("\\", "/").endswith("design.toml"))

    def test_why_quoted_board_field_retains_owned_source(self):
        for query in ('"routing".routes[index=0].width', 'routing."routes"[index=0].width'):
            with self.subTest(query=query):
                status, result = invoke(["board", "why", str(EXAMPLE / "board.toml"), query])
                self.assertEqual(status, 0)
                self.assertEqual(result["value"], 0.2)
                self.assertEqual(result["origins"][0]["category"], "owned-file")
                self.assertTrue(
                    result["origins"][0]["source"].replace("\\", "/").endswith("routing.toml")
                )

    def test_native_preflight_unsupported_drawing_visible_in_source_inspect(self):
        with temporary_directory() as root:
            base = source.load(EXAMPLE / "board.toml").value
            unsupported = replace(
                base,
                drawing=m.BoardDrawing(
                    texts=(m.Text("NOTE", Point(Decimal(0), Decimal(0)), "TOP", Decimal(1)),)
                ),
            )
            path = source.write_source(unsupported, root / "unsupported-board.toml")
            status, result = invoke(["board", "inspect", str(path)])
            self.assertEqual(status, 0)
            preflight = result["native_capabilities"]["preflight"]
            self.assertEqual(preflight["status"], "unsupported")
            self.assertEqual(preflight["code"], "BOARD_UNSUPPORTED_NATIVE_DRAWING")

    def test_template_copies_owned_footprints_without_original_package(self):
        with temporary_directory() as root:
            path = root / "independent.toml"
            status, _ = invoke(
                [
                    "board",
                    "new",
                    "Independent",
                    "--template",
                    str(EXAMPLE / "board.toml"),
                    "--output",
                    str(path),
                ]
            )
            self.assertEqual(status, 0)
            resolved = source.load(path)
            owned = resolved.snapshot.owned_sources(path)
            self.assertTrue(all(item.is_relative_to(root) for item in owned))
            self.assertEqual(len(resolved.value.placement.components), 2)
            self.assertEqual(len(resolved.value.footprints), 2)

    def test_natural_key_rename_updates_declared_consumers(self):
        for kind, old, new in (
            ("board-net", "SIGNAL", "DATA"),
            ("board-layer", "INNER", "FRONT"),
            ("board-component", "R1", "R9"),
            ("board-footprint", "r0402", "resistor-0402"),
        ):
            with self.subTest(kind=kind), temporary_directory() as root:
                shutil.copytree(EXAMPLE, root / "package")
                path = root / "package/board.toml"
                if kind == "board-layer":
                    # This test renames an authored declaration. The sparse
                    # bootstrap itself has no source field to rename.
                    base_board = source.load(path).value
                    doc_board = replace(
                        base_board,
                        technology=m.BoardTechnology(
                            layers=(m.Layer("INNER", width=Decimal(".18")),),
                            stackups=(m.Stackup("PRIMARY", ("TOP", "INNER", "BOTTOM")),),
                        ),
                        routing=m.BoardRouting(
                            routes=(replace(base_board.routing.routes[0], layer="INNER"),)
                        ),
                    )
                    path = source.write_source(doc_board, root / "layer-board.toml")
                plan, validate = prepare(path, kind, old, new, EMPTY_RESOLVER)
                self.assertGreater(len(plan.changes), 1)
                plan.apply(root / "state", validate)
                resolved = source.load(path).value
                if kind == "board-net":
                    self.assertEqual(resolved.routing.routes[0].net, new)
                    self.assertIn(new, {item.name for item in resolved.logical.nets})
                elif kind == "board-layer":
                    self.assertEqual(resolved.routing.routes[0].layer, new)
                elif kind == "board-component":
                    self.assertEqual(resolved.routing.routes[0].start_pin, "R9.2")
                else:
                    self.assertIn(new, {item.id.value for item in resolved.footprints})

    def test_net_rename_keeps_literal_design_description(self):
        with temporary_directory() as root:
            shutil.copytree(EXAMPLE, root / "package")
            path = root / "package/board.toml"
            document = load(path).with_field(
                "design",
                table(
                    freeze(
                        {
                            "schema": "plaineda/board-design/1",
                            "description": "SIGNAL",
                        }
                    )
                ),
            )
            path.write_text(dumps(document), encoding="utf-8")
            plan, validate = prepare(path, "board-net", "SIGNAL", "DATA", EMPTY_RESOLVER)
            plan.apply(root / "state", validate)
            self.assertEqual(source.load(path).value.design.description, "SIGNAL")

    def test_why_uses_canonical_definition_index_after_authored_reordering(self):
        with temporary_directory() as root:
            shutil.copytree(EXAMPLE, root / "package")
            path = root / "package/board.toml"
            document = load(path)
            path.write_text(
                dumps(
                    document.with_field(
                        "footprints", tuple(reversed(document.require("footprints")))
                    )
                ),
                encoding="utf-8",
            )
            status, result = invoke(["board", "why", str(path), "footprints[index=0].id"])
            self.assertEqual(status, 0)
            self.assertEqual(result["value"], "connector-2")
            self.assertIn("connector-2", result["origins"][0]["source"])

    def test_primary_footprint_rename_updates_selected_board_consumer(self):
        with temporary_directory() as root:
            shutil.copytree(EXAMPLE, root / "package")
            board = root / "package/board.toml"
            footprint = root / "package/board.sources/footprints/r0402/footprint.toml"
            plan, validate = prepare(
                footprint, "footprint", "r0402", "resistor-0402", EMPTY_RESOLVER, within=(board,)
            )
            plan.apply(root / "state", validate)
            self.assertEqual(
                next(
                    item
                    for item in source.load(board).value.placement.components
                    if item.refdes == "R1"
                ).footprint,
                "resistor-0402",
            )

    def test_why_named_row_index_tracks_authored_order_in_split_source(self):
        with temporary_directory() as root:
            shutil.copytree(EXAMPLE, root / "package")
            path = root / "package/board.toml"
            logical = root / "package/board.sources/logical.toml"
            document = load(logical)
            rows = tuple(reversed(document.require("nets")))
            logical.write_text(dumps(document.with_field("nets", rows)), encoding="utf-8")
            status, result = invoke(["board", "why", str(path), "logical.nets[index=0].name"])
            self.assertEqual(status, 0)
            index = next(i for i, row in enumerate(rows) if row.require("name") == result["value"])
            self.assertEqual(result["origins"][0]["field"], f"nets[index={index}].name")

    def test_exact_native_preflight_accepts_the_characterized_logical_group_slice(self):
        with temporary_directory() as root:
            board = replace(
                source.from_data(source.blank()),
                logical=m.BoardLogical(
                    nets=(m.Net("P"), m.Net("N")),
                    net_groups=(m.NetGroup("G", ("P", "N")),),
                    buses=(m.Bus("DATA[1:0]", ("P", "N")),),
                ),
            )
            path = source.write_source(board, root / "board.toml")
            status, result = invoke(["board", "inspect", str(path)])
            self.assertEqual(status, 0)
            gate = result["native_capabilities"]["preflight"]
            self.assertEqual(gate["status"], "supported")
            logical = next(
                row
                for row in result["native_capabilities"]["required"]
                if row["feature"] == "board.logical"
            )
            self.assertEqual(logical["status"], "supported")

    def test_layer_rename_covers_drawings_manufacturing_and_property_targets(self):
        with temporary_directory() as root:
            base = source.load(EXAMPLE / "board.toml").value
            board = replace(
                base,
                technology=replace(
                    base.technology,
                    layers=(m.Layer("INNER", width=Decimal(".18")),),
                    stackups=(m.Stackup("PRIMARY", ("TOP", "INNER", "BOTTOM")),),
                ),
                drawing=m.BoardDrawing(texts=(m.Text("INNER", Point(0, 0), "INNER", Decimal(1)),)),
                manufacturing=m.BoardManufacturing(
                    films=(
                        m.Film(
                            "inner", (m.FilmLayer("ETCH", "INNER"), m.FilmLayer("OTHER", "INNER"))
                        ),
                    ),
                    backdrill=m.Backdrill(layer_pairs=(m.BackdrillLayerPair("INNER", "BOTTOM"),)),
                    waivers=(m.Waiver("rule", (m.Target(layer="INNER"),), "INNER"),),
                ),
                properties=m.BoardProperties(
                    assignments=(
                        m.PropertyAssignment(
                            m.Target(layer="INNER"), (m.Property("label", "INNER"),)
                        ),
                    )
                ),
            )
            path = source.write_source(board, root / "board.toml")
            plan, validate = prepare(path, "board-layer", "INNER", "FRONT", EMPTY_RESOLVER)
            plan.apply(root / "state", validate)
            result = source.load(path).value
            self.assertEqual(result.drawing.texts[0].layer, "FRONT")
            self.assertEqual(result.drawing.texts[0].text, "INNER")
            self.assertEqual(result.manufacturing.backdrill.layer_pairs[0].start, "FRONT")
            self.assertEqual(result.manufacturing.films[0].layers[0].subclass, "FRONT")
            self.assertEqual(result.manufacturing.films[0].layers[1].subclass, "INNER")
            self.assertEqual(result.properties.assignments[0].target.layer, "FRONT")

    def test_inspect_summary_and_provenance_report_counts_and_derived_fields(self):
        from plaineda.application import Context
        from plaineda.board import application as board_application
        from plaineda.core.diagnostics import PlainEDAError
        from plaineda.core.source_graph import SourceGraph

        graph = SourceGraph()
        loaded = board_application.load(EXAMPLE / "board.toml", Context(EXAMPLE), graph)
        rows = dict(board_application.inspect_summary(loaded))
        self.assertEqual(rows["Source key"], "two-components-routed")
        self.assertIn(rows["Layers"], {"2", "4"})
        self.assertEqual(rows["Stackups"], "1")
        self.assertEqual(rows["Native capability gates"], "1")

        with self.assertRaises(PlainEDAError) as missing:
            board_application.provenance(loaded, ("native_capabilities",))
        self.assertEqual(missing.exception.diagnostic.code, "MISSING_SOURCE_CONTEXT")

        with_context = replace(loaded, path=EXAMPLE / "board.toml", graph=graph)
        cap_prov = board_application.provenance(with_context, ("native_capabilities",))
        self.assertEqual(cap_prov[0].category, "default/derived")
        units_prov = board_application.provenance(with_context, ("units",))
        self.assertTrue(units_prov)
