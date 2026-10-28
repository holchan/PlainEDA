"""Installed Max worker; no canonical data is stored in the saved editor scene."""

import json
import traceback
from pathlib import Path

from pymxs import runtime as rt

HERE = Path(__file__).resolve().parent
try:
    config = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
    root = Path(config["root"])
    import plaineda_max as plugin
    import plaineda_ui

    rt.resetMaxFile(rt.name("noPrompt"))
    source = root / "variant.toml"
    nodes = plugin.import_artwork(source)
    plugin.check_artwork()
    assert plugin.save_artwork() == source
    # Saving accepts the visible Max projection as the selected geometry scope.
    assert rt.saveMaxFile(str(root / "stale.max"), quiet=True)
    circle = next(node for node in nodes if str(rt.classOf(node.baseObject)) == "Circle")
    circle.radius = 2.25 * plugin._scene_per_mm()
    plugin.check_artwork()
    plugin.save_artwork()
    committed = source.read_bytes()
    plugin.save_artwork()
    assert source.read_bytes() == committed, "Repeated Save changed canonical text."
    plugin.export_artwork(root / "committed.toml")
    assert rt.loadMaxFile(str(root / "stale.max"), quiet=True)
    try:
        plugin.save_artwork()
    except RuntimeError as exc:
        assert "SOURCE_CHANGED_DURING_EDIT" in str(exc) or "older projection" in str(exc)
    else:
        raise AssertionError("A stale .max projection replaced newer committed source.")
    assert source.read_bytes() == committed
    while rt.theHold.Holding():
        rt.theHold.Accept("Prepare explicit reload")
    plugin.reload_artwork()
    plugin.check_artwork()
    source.write_bytes(source.read_bytes() + b"\n# External AI/editor edit\n")
    externally_edited = source.read_bytes()
    try:
        plugin.save_artwork()
    except RuntimeError as exc:
        assert "SOURCE_CHANGED_DURING_EDIT" in str(exc) or "input changed" in str(exc)
    else:
        raise AssertionError("A concurrent source edit was overwritten.")
    assert source.read_bytes() == externally_edited
    while rt.theHold.Holding():
        rt.theHold.Accept("Prepare external-edit reload")
    plugin.reload_artwork()
    panel = plaineda_ui.show()
    from PySide6.QtWidgets import QApplication

    QApplication.processEvents()
    assert panel.document.count() == 1
    assert panel.target_layer.count() > 0
    assert panel.grab().save(str(root / "toolbar.png"))
    panel.close()
    # Throw away the complete editor projection and reopen committed TOML.
    rt.resetMaxFile(rt.name("noPrompt"))
    plugin.import_artwork(source)
    plugin.check_artwork()
    plugin.export_artwork(root / "reopened-without-max.toml")
    rt.resetMaxFile(rt.name("noPrompt"))
    layer_source = root / "layer.toml"
    scoped_nodes = plugin.import_artwork(layer_source)
    panel = plaineda_ui.show()
    QApplication.processEvents()
    assert not panel.target_layer.isEditable()
    properties = plaineda_ui.PropertiesDialog(scoped_nodes[0], panel)
    assert not properties.layer.isEnabled()
    properties.close()
    assert panel.grab().save(str(root / "scope-toolbar.png"))
    panel.close()
    before_scope_edit = layer_source.read_bytes()
    scoped_nodes[0].PlainEDAArtwork.layerName = "ETCH/TOP"
    try:
        plugin.save_artwork()
    except RuntimeError as exc:
        assert "MAX_SCOPE_CHANGED" in str(exc)
    else:
        raise AssertionError("A layer session allowed geometry on another layer.")
    assert layer_source.read_bytes() == before_scope_edit
    scoped_nodes[0].PlainEDAArtwork.layerName = "PACKAGE GEOMETRY/ASSEMBLY_TOP"
    rt.delete(scoped_nodes)
    plugin.save_artwork()
    plugin.reload_artwork()
    plugin.check_artwork()
    # Independent sources may own the same natural layer key in one scene.
    second_source = root / "same-layer.toml"
    second_source.write_bytes(before_scope_edit)
    second_nodes = plugin.import_artwork(second_source)
    choices = plugin.documents()
    assert len(choices) == 2
    assert len({item["id"] for item in choices}) == 2
    second_nodes[0].radius = 1.75 * plugin._scene_per_mm()
    assert plugin.save_artwork() == second_source
    assert layer_source.read_bytes() != second_source.read_bytes()
    plugin.check_artwork()
    (HERE / "result.json").write_text(
        json.dumps(
            {
                "complete": True,
                "conflict_refused": True,
                "max_scene_optional": True,
                "layer_scope_retained": True,
                "same_layer_sources_independent": True,
            }
        ),
        encoding="utf-8",
    )
    (HERE / "operation.complete").write_text(
        "plaineda/max-operation-complete/1\n", encoding="utf-8"
    )
except Exception:
    (HERE / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")
    raise
