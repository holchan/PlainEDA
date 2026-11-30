"""Small installed-host canary for explicit text sessions, inheritance, and conflicts."""

import os
import shutil
import sys
import textwrap
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.document import freeze, table
from plaineda.core.source_graph import SourceGraph
from plaineda.core.values import EntityId, Units
from plaineda.footprint import artwork_io
from plaineda.footprint.artwork import Artwork, Circle, Entity, Kind, Point, artwork_from_data
from plaineda.native.max.installation import install
from tests.native.max_batch import Runtime


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Max session canary.")
class MaxGeometryEditSessionTests(unittest.TestCase):
    def test_analytic_circle_edit_acceptance_pending_native_gate(self):
        """Pending: installed Max readings and publication, never an offline conformance claim."""
        root = ROOT / ".plaineda/max-tests" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Pending analytic circle acceptance evidence: {root}", flush=True)
        cases = []

        def case(name, x, y, radius, edit, expected, holes=(), accepted=True):
            layer = "ETCH/TOP" if holes else "PACKAGE GEOMETRY/SILKSCREEN_TOP"
            owner = Entity(
                None,
                Kind.SHAPE if holes else Kind.CIRCLE,
                layer,
                Circle(Point(D(x), D(y)), D(radius)),
                filled=bool(holes),
            )
            children = tuple(
                Entity(None, Kind.VOID, layer, Circle(Point(D(hx), D(hy)), D(hr)), owner=owner)
                for hx, hy, hr in holes
            )
            source = root / f"{name}.toml"
            artwork_io.write(source, Artwork(layer, Units("mm", 4), (owner, *children), layer))
            cases.append(
                dict(source=str(source), edit=edit, accepted=accepted, expected=expected or [])
            )

        x, y, radius = "1.234567890123456789", "-0.765432109876543211", "1.000000000000000001"
        case("resize", x, y, radius, {"radius": D("2.25")}, [x, y, "2.25"])
        case("move-x", x, y, radius, {"x": 4}, ["4", y, radius])
        case(
            "move-y-radius",
            x,
            y,
            radius,
            {"y": D("-0.7653"), "radius": D("1.0001")},
            [x, "-0.7653", "1.0001"],
        )
        case("same-cell", "1.00005", "0", "1", {"x": 1}, ["1", "0", "1"])
        case("half-cell", "1.23445", "0", "1", {"radius": D("2.25")}, ["1.23445", "0", "2.25"])
        case(
            "projection-mismatch",
            "32768.1234",
            "0",
            "1",
            {"open_refusal": True},
            None,
            accepted=False,
        )
        for value in ("1.5003", "1.5002", "1.5001", "1.5000", "1.4999"):
            case(
                f"web-{value}",
                "0",
                "0",
                "2",
                {"radius": D(value)},
                ["0", "0", value],
                (("0.75", "1", "0.25"),),
                D(value) > D("1.5"),
            )
        case(
            "offgrid-crossing",
            "0",
            "0",
            "2",
            {"radius": D("1.5001")},
            None,
            (("0.750049", "1.000049", "0.250049"),),
            False,
        )
        for value in ("1", "0.9999"):
            case(
                f"offgrid-web-{value}",
                "0",
                "0",
                "2",
                {"radius": D(value)},
                ["0", "0", value],
                (("0.74995", "0", "0.24995"),),
                value == "1",
            )
        for value in (0.2499, 0.25, 0.2501):
            case(
                f"sibling-{value}",
                "0",
                "0",
                "2",
                {"hole_x": D(str(value))},
                ["0", "0", "2"],
                (("-1", "0", "0.25"), ("1", "0", "0.5")),
                value == 0.2499,
            )
        # Runtime.run copies this operation-owned worker into its isolated batch directory.
        worker = root / "acceptance.py"
        worker.write_text(
            textwrap.dedent("""\
            import json
            from pathlib import Path
            from pymxs import runtime as rt
            import plaineda_max as plugin

            here = Path(__file__).parent
            config = json.loads((here / "config.json").read_text(encoding="utf-8"))
            for case in config["cases"]:
                print("Analytic case: " + case["source"], flush=True)
                rt.resetMaxFile(rt.name("noPrompt"))
                source = Path(case["source"])
                before = source.read_bytes()
                if case["edit"].get("open_refusal"):
                    try:
                        plugin.import_artwork(source)
                    except RuntimeError as exc:
                        assert "MAX_PROJECTION_MISMATCH" in str(exc), str(exc)
                    else:
                        raise AssertionError("Inaccurate circle projection was accepted.")
                    assert source.read_bytes() == before
                    continue
                nodes = plugin.import_artwork(source)
                owner = nodes[0]
                node = next((n for n in nodes if abs(float(n.radius) /
                    plugin._scene_per_mm() - 0.25) < 0.00001), owner) if "hole_x" in case[
                    "edit"] else owner
                initial_radius, initial_position = float(node.radius), node.position
                scale = plugin._scene_per_mm()
                def edit():
                    values = case["edit"]
                    if "radius" in values:
                        node.radius = values["radius"] * scale
                    position = node.position
                    if "x" in values or "hole_x" in values:
                        position.x = values.get("x", values.get("hole_x")) * scale
                    if "y" in values:
                        position.y = values["y"] * scale
                    node.position = position
                edit()
                if not case["accepted"]:
                    session = Path(plugin._document_record()["session"])
                    session_before = session.read_bytes()
                    record_before = plugin._document_record()
                    edited_radius = float(node.radius)
                    edited_position = tuple(node.position)
                    for operation in (plugin.check_artwork, plugin.save_artwork):
                        try:
                            operation()
                        except RuntimeError as exc:
                            assert "MAX_TOPOLOGY_CHANGED" in str(exc), str(exc)
                        else:
                            raise AssertionError("Contact was accepted: " + str(source))
                    assert source.read_bytes() == before
                    assert session.read_bytes() == session_before
                    assert plugin._document_record() == record_before
                    assert float(node.radius) == edited_radius
                    assert tuple(node.position) == edited_position
                    node.radius, node.position = initial_radius, initial_position
                    plugin.save_artwork()
                    assert source.read_bytes() == before
                    continue
                plugin.check_artwork()
                plugin.check_artwork()
                node.radius, node.position = initial_radius, initial_position
                plugin.save_artwork()
                assert source.read_bytes() == before
                edit()
                plugin.check_artwork()
                plugin.export_artwork(source.with_suffix(".copy.toml"), bind_source=True)
                committed = source.with_suffix(".copy.toml").read_bytes()
                plugin.save_artwork()
                assert source.with_suffix(".copy.toml").read_bytes() == committed
                assert source.read_bytes() == before
                rt.resetMaxFile(rt.name("noPrompt"))
                plugin.import_artwork(source.with_suffix(".copy.toml"))
            (here / "result.json").write_text(json.dumps({"complete": True}), encoding="utf-8")
            (here / "operation.complete").write_text(
                "plaineda/max-operation-complete/1\\n", encoding="utf-8")
            """),
            encoding="utf-8",
        )
        # Max's listener can omit Python line numbers; retain the complete traceback.
        worker.write_text(
            "import traceback\ntry:\n"
            + textwrap.indent(worker.read_text(encoding="utf-8"), "    ")
            + "except Exception:\n"
            + "    (Path(__file__).parent / 'error.txt').write_text("
            + "traceback.format_exc(), encoding='utf-8')\n"
            + "    raise\n",
            encoding="utf-8",
        )
        installation = install(
            root / "extension", root / "state", ROOT, startup=root / "startup/PlainEDA.ms"
        )
        result = Runtime.discover(timeout=1200).run(
            root / "native",
            worker,
            table(freeze({"cases": cases})),
            startup=installation.startup.parent,
        )
        self.assertTrue(result.get("complete"))
        for item in cases:
            if item["accepted"]:
                observed = artwork_io.read(Path(item["source"]).with_suffix(".copy.toml"))
                circle = observed.entities[0].geometry
                self.assertEqual(
                    (circle.center.x, circle.center.y, circle.radius),
                    tuple(map(D, item["expected"])),
                )
                self.assertTrue(
                    all(child.owner is observed.entities[0] for child in observed.entities[1:])
                )
                original = artwork_io.read(Path(item["source"]))
                if "hole_x" not in item["edit"]:
                    self.assertEqual(
                        tuple(child.geometry for child in observed.entities[1:]),
                        tuple(child.geometry for child in original.entities[1:]),
                    )
        # Qualify the actual Max-published one-step web, with a separate Allegro reopen.
        from plaineda.footprint.sources import Sources
        from plaineda.native.allegro import source_reader
        from plaineda.native.allegro.build import build
        from plaineda.native.allegro.observation import observe
        from plaineda.native.allegro.runtime import Runtime as AllegroRuntime
        from plaineda.native.allegro.source_comparator import artwork as compare_artwork

        saved = artwork_io.read(root / "web-1.5001.copy.toml")
        sources = replace(
            Sources.empty(EntityId("max:web"), "Max web", Units("mm", 4)), artworks=(saved,)
        )
        package = sources.write(root / "package", root / "state")
        runtime = AllegroRuntime.discover(timeout=120)
        built = build(package, root / "web.dra", root / "state", runtime)
        reopened = source_reader.read(
            observe(built.output, root / "independent", runtime), package.id, package.name
        ).sources
        actual = next(art for art in reopened.artworks if art.layer == "ETCH/TOP")
        self.assertEqual(compare_artwork(saved, actual), ())
        self.assertEqual(len(actual.entities), 2)
        owner, hole = actual.entities
        self.assertIs(hole.owner, owner)
        self.assertEqual(owner.kind, Kind.SHAPE)
        self.assertEqual(hole.kind, Kind.VOID)
        self.assertIsInstance(owner.geometry, Circle)
        self.assertIsInstance(hole.geometry, Circle)
        self.assertEqual(owner.geometry.center, Point(D(0), D(0)))
        self.assertEqual(hole.geometry.center, Point(D("0.75"), D(1)))
        self.assertEqual(owner.geometry.radius.quantize(D("0.0001")), D("1.5001"))
        self.assertEqual(hole.geometry.radius.quantize(D("0.0001")), D("0.2500"))

    def test_text_commit_inherited_override_explicit_reload_and_source_change_guard(self):
        root = ROOT / ".plaineda/max-tests" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Native Max geometry session evidence: {root}", flush=True)
        original = ROOT / "tests/fixtures/max/artwork.toml"
        shutil.copy2(original, root / "shared.toml")
        (root / "variant.toml").write_text('ref = "shared.toml"\n', encoding="utf-8")
        from decimal import Decimal

        scoped = Artwork(
            "scoped",
            Units("mm", 4),
            (
                Entity(
                    EntityId("body"),
                    Kind.CIRCLE,
                    "PACKAGE GEOMETRY/ASSEMBLY_TOP",
                    Circle(Point(0, 0), Decimal(1)),
                ),
            ),
            "PACKAGE GEOMETRY/ASSEMBLY_TOP",
        )
        artwork_io.write(root / "layer.toml", scoped)
        installation = install(
            root / "extension", root / "state", ROOT, startup=root / "startup/PlainEDA.ms"
        )
        result = Runtime.discover(timeout=240).run(
            root / "native",
            ROOT / "tests/native/max_session_worker.py",
            table(freeze({"root": str(root)})),
            startup=installation.startup.parent,
        )
        self.assertTrue(result.get("complete"))
        self.assertEqual((root / "shared.toml").read_bytes(), original.read_bytes())
        changed = SourceGraph().resolve(root / "variant.toml", artwork_from_data).value
        self.assertEqual(changed, artwork_io.read(root / "committed.toml"))
        self.assertIn('source = "shared.toml"', (root / "variant.toml").read_text())
        self.assertIn("entities", (root / "variant.toml").read_text())
        self.assertNotIn("entities[art:circle].geometry", (root / "variant.toml").read_text())
        self.assertTrue((root / "toolbar.png").is_file())
        self.assertTrue(result.get("conflict_refused"))
        self.assertTrue(result.get("max_scene_optional"))
        self.assertTrue(result.get("layer_scope_retained"))
        self.assertTrue(result.get("same_layer_sources_independent"))
        saved = artwork_io.read(root / "layer.toml")
        self.assertEqual(saved.entities, ())
        self.assertEqual(saved.layer, scoped.layer)
