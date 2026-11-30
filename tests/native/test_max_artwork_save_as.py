"""Installed toolbar Save As and source-isolated Allegro artwork readback controls."""

import json
import os
import sys
import traceback
from pathlib import Path


def run_worker():
    """Run inside the installed Max extension; retain all evidence beside config."""
    from unittest.mock import patch

    import plaineda_max as plugin
    import plaineda_ui
    from pymxs import runtime as rt

    here = Path(__file__).resolve().parent
    config = json.loads((here / "config.json").read_text())
    root = Path(config["root"])

    def reset():
        rt.resetMaxFile(rt.name("noPrompt"))

    def reload():
        while rt.theHold.Holding():
            rt.theHold.Accept("Prepare explicit PlainEDA reload")
        return plugin.reload_artwork()

    def toolbar_save_as(path):
        panel = plaineda_ui.show()
        plaineda_ui.QtWidgets.QApplication.processEvents()
        with (
            patch.object(
                plaineda_ui.QtWidgets.QFileDialog,
                "getSaveFileName",
                return_value=(str(path), "PlainEDA artwork (*.toml)"),
            ),
            patch.object(plaineda_ui.QtWidgets.QMessageBox, "warning") as warning,
        ):
            panel.save_as()
        assert not warning.called, warning.call_args
        assert plugin.source_path() == str(path), panel.status.text()
        assert "Saved" in panel.status.text(), panel.status.text()
        panel.close()

    try:
        for replacement in (False, True):
            reset()
            source = root / "original" / "footprint.toml"
            nodes = plugin.import_artwork(source, artwork="PACKAGE GEOMETRY/SILKSCREEN_TOP")
            # Work with a second Footprint's owned layer at the explicit copy destination.
            case = "replacement" if replacement else "fresh"
            destination = Path(config["destinations"][case])
            plugin.check_artwork()
            toolbar_save_as(destination)
            (root / case / "unedited.toml").write_bytes(destination.read_bytes())
            separate = next(
                node for node in nodes if len(plugin._geometry(node, "mm")["segments"]) == 1
            )
            separate.PlainEDAArtwork.semanticWidth = 0.25
            assert plugin.save_artwork() == destination
            before = destination.read_bytes()
            plugin.save_artwork()
            assert destination.read_bytes() == before
            reloaded = reload()
            assert any(
                abs(float(node.PlainEDAArtwork.semanticWidth) - 0.25) < 1e-7 for node in reloaded
            )
            destination.write_bytes(before + b"\n# external edit\n")
            try:
                plugin.save_artwork()
            except RuntimeError as exc:
                assert "SOURCE_CHANGED_DURING_EDIT" in str(exc), str(exc)
            else:
                raise AssertionError("An external edit to the bound copy was overwritten.")
            destination.write_bytes(before)
            reset()
            reopened = plugin.import_artwork(destination)
            assert any(
                abs(float(node.PlainEDAArtwork.semanticWidth) - 0.25) < 1e-7 for node in reopened
            )
            reset()
            original = plugin.import_artwork(source, artwork="PACKAGE GEOMETRY/SILKSCREEN_TOP")
            assert any(
                abs(float(node.PlainEDAArtwork.semanticWidth) - 0.15) < 1e-7 for node in original
            )
        reset()
        nested = root / "nested.toml"
        nodes = plugin.import_artwork(nested)
        owner = next(node for node in nodes if not node.PlainEDAArtwork.parentIdentity)
        owner.PlainEDAArtwork.semanticWidth = 0.25
        # Reverse witness enumeration, without moving or recreating any live node.
        original_witness = plugin._witness

        def reversed_witness(*args, **kwargs):
            result = original_witness(*args, **kwargs)
            result["nodes"].reverse()
            return result

        with patch.object(plugin, "_witness", reversed_witness):
            plugin.check_artwork()
            plugin.save_artwork()
            toolbar_save_as(root / "nested-copy.toml")
            plugin.save_artwork()
        reopened = reload()
        assert len(reopened) == 3
        reset()
        assert len(plugin.import_artwork(root / "nested-copy.toml")) == 3
        reset()
        ref = root / "ref.toml"
        nodes = plugin.import_artwork(ref)
        toolbar_save_as(root / "ref-copy.toml")
        (root / "ref-unedited.toml").write_bytes((root / "ref-copy.toml").read_bytes())
        circle = next(node for node in nodes if str(rt.classOf(node.baseObject)) == "Circle")
        circle.PlainEDAArtwork.semanticWidth = 0.25
        plugin.save_artwork()
        plugin.save_artwork()
        reload()
        (here / "result.json").write_text(
            json.dumps(
                {
                    "complete": True,
                    "fresh_and_replacement": True,
                    "repeat_save_reload": True,
                    "source_conflict_refused": True,
                    "nested_voids": True,
                    "ref_copy_independent": True,
                    "max_version": str(rt.maxVersion()),
                }
            ),
            encoding="utf-8",
        )
        (here / "operation.complete").write_text("plaineda/max-operation-complete/1\n")
    except Exception:
        (here / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")
        raise


def test_installed_save_as_and_independent_native_readback():
    import pytest

    if os.environ.get("PLAINEDA_NATIVE_TESTS") != "1":
        pytest.skip("Opt-in Max and Allegro installed Save As acceptance.")
    from dataclasses import replace
    from decimal import Decimal as D

    from plaineda.cli import main
    from plaineda.core.document import freeze, table
    from plaineda.core.source_graph import SourceGraph
    from plaineda.core.values import EntityId, Units
    from plaineda.footprint import artwork_io
    from plaineda.footprint.artwork import (
        Arc,
        Artwork,
        Circle,
        Entity,
        Kind,
        Line,
        Point,
        artwork_from_data,
        semantic_data,
    )
    from plaineda.footprint.artwork import Path as GeometryPath
    from plaineda.footprint.sources import Sources
    from plaineda.native.allegro.build import build
    from plaineda.native.allegro.observation import observe
    from plaineda.native.allegro.runtime import Runtime as AllegroRuntime
    from plaineda.native.allegro.source_comparator import artwork as compare_artwork
    from plaineda.native.allegro.source_reader import read as read_native_sources
    from plaineda.native.max.installation import install
    from tests.native.max_batch import Runtime

    checkout = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(checkout / "src"))
    root = Path(os.environ["PLAINEDA_NATIVE_RUN_DIR"]) / "save-as"
    root.mkdir()
    print(f"Installed Save As evidence: {root}", flush=True)
    layer = "PACKAGE GEOMETRY/SILKSCREEN_TOP"
    a, b, c, d = (Point(D(x), D(y)) for x, y in ((-3, -5), (-2, -5), (-1, -4), (0, -4)))
    mixed = Entity(
        None,
        Kind.LINE,
        layer,
        GeometryPath((Line(a, b), Arc(b, c, Point(D(-2), D(-4))), Line(c, d))),
        D("0.1"),
        segment_widths=(D("0.1"), D("0.2"), D("0.3")),
    )
    separate = Entity(
        None,
        Kind.LINE,
        layer,
        GeometryPath((Line(Point(D(0), D(0)), Point(D(1), D(0))),)),
        D("0.15"),
    )
    artwork = Artwork(layer, Units("mm", 4), (mixed, separate), layer)
    sources = replace(
        Sources.empty(EntityId("save-as"), "Save As", artwork.units), artworks=(artwork,)
    )
    original = sources.write(root / "original", root / "state")
    original_bytes = tuple((path, path.read_bytes()) for path, _ in original.inputs)
    destinations = {}
    for name in ("fresh", "replacement"):
        previous = replace(artwork, entities=(mixed, replace(separate, width=D("0.9"))))
        package = replace(sources, artworks=(previous,)).write(
            root / name / "owner", root / "state"
        )
        destination = package.artworks[0][0]
        destinations[name] = str(destination)
        if name == "fresh":
            destination.unlink()
    owner = Entity(None, Kind.SHAPE, "ETCH/TOP", Circle(Point(D(0), D(0)), D(4)), filled=True)
    holes = tuple(
        Entity(None, Kind.VOID, owner.layer, Circle(Point(D(0), D(0)), D(radius)), owner=owner)
        for radius in (1, 2)
    )
    artwork_io.write(
        root / "nested.toml", Artwork(owner.layer, artwork.units, (owner, *holes), owner.layer)
    )
    supplier = root / "supplier.toml"
    supplier.write_bytes((checkout / "tests/fixtures/max/artwork.toml").read_bytes())
    supplier_bytes = supplier.read_bytes()
    (root / "ref.toml").write_text('ref = "supplier.toml"\n', encoding="utf-8")
    installation = install(
        root / "extension", root / "state", checkout, startup=root / "startup/PlainEDA.ms"
    )
    result = Runtime.discover(timeout=300).run(
        root / "max",
        Path(__file__),
        table(freeze({"root": str(root), "destinations": destinations})),
        startup=installation.startup.parent,
    )
    assert result.get("complete")
    assert supplier.read_bytes() == supplier_bytes
    assert (root / "ref.toml").read_text() == 'ref = "supplier.toml"\n'
    expected = SourceGraph().resolve(supplier, artwork_from_data).value
    assert semantic_data(artwork_io.read(root / "ref-unedited.toml")) == semantic_data(expected)
    assert all(path.read_bytes() == before for path, before in original_bytes)
    nested = artwork_io.read(root / "nested-copy.toml")
    assert nested.entities[0].width == D("0.25")
    assert len(nested.entities) == 3
    assert all(child.owner is nested.entities[0] for child in nested.entities[1:])
    assert {child.geometry.radius for child in nested.entities[1:]} == {D(1), D(2)}
    native = AllegroRuntime.discover(timeout=180)
    evidence = []
    for name in ("fresh", "replacement"):
        unedited = artwork_io.read(root / name / "unedited.toml")
        assert semantic_data(unedited) == semantic_data(artwork)
        authored = replace(sources, artworks=(unedited,)).write(
            root / name / "footprint", root / "state"
        )
        assert main(["diff", str(original.root), str(authored.root), "--json"]) == 0
        built = build(authored, root / name / "copy.dra", root / "state", native)
        observed = observe(built.output, root / name / "independent-reopen", native)
        reopened = read_native_sources(observed, authored.id, authored.name).sources
        assert len(reopened.artworks) == 1
        assert compare_artwork(unedited, reopened.artworks[0]) == ()
        curve = next(
            entity
            for entity in reopened.artworks[0].entities
            if isinstance(entity.geometry, GeometryPath) and len(entity.geometry.segments) == 3
        )
        assert tuple(type(segment) for segment in curve.geometry.segments) == (Line, Arc, Line)
        assert curve.segment_widths == (D("0.1"), D("0.2"), D("0.3"))
        evidence.append(
            {
                "case": name,
                "output": str(built.output),
                "reopened_primitives": ["line", "arc", "line"],
                "widths": ["0.1", "0.2", "0.3"],
            }
        )
    (root / "acceptance.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")


if __name__ == "__main__" or Path(__file__).name == "worker.py":
    run_worker()
