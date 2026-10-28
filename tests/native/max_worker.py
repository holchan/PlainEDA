"""Owned Max 2026 test worker; executed only by its isolated batch interpreter."""

import json
import traceback
from pathlib import Path

from pymxs import runtime as rt

HERE = Path(__file__).resolve().parent
try:
    config = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
    root = Path(config["root"])
    # The task-owned startup directory must load the installed extension.
    import plaineda_max as plugin
    import plaineda_ui

    if config["phase"] in {"multi", "multi_reopen"}:
        if config["phase"] == "multi":
            rt.resetMaxFile(rt.name("noPrompt"))
            first_nodes = plugin.import_artwork(root / "first.toml")
            second_nodes = plugin.import_artwork(root / "second.toml")
            plugin.import_artwork(root / "empty.toml")
        else:
            assert rt.loadMaxFile(str(root / "documents.max"), quiet=True)
        documents = plugin.documents()
        assert len(documents) == 3
        assert {item["label"] for item in documents} == {"first", "second", "empty"}
        identities = {item["label"]: item["id"] for item in documents}
        suffix = "exported" if config["phase"] == "multi" else "reopened"
        for label in ("first", "second", "empty"):
            plugin.activate_document(identities[label])
            plugin.export_artwork(root / f"{label}-{suffix}.toml")
        if config["phase"] == "multi":
            protected = root / "protected.toml"
            protected.write_bytes(b"previous drawing")
            for selected in ([], [first_nodes[0], second_nodes[0]]):
                try:
                    plugin.export_artwork(
                        protected, nodes=selected, replace=True, document=identities["first"]
                    )
                except RuntimeError:
                    pass
                else:
                    raise AssertionError("An empty or mixed selection was accepted.")
                assert protected.read_bytes() == b"previous drawing"
            panel = plaineda_ui.show()
            from PySide6.QtWidgets import QApplication

            QApplication.processEvents()
            assert panel.document.count() == 3
            assert panel.grab().save(str(root / "documents-panel.png"))
            panel.close()
            assert rt.saveMaxFile(str(root / "documents.max"), quiet=True)
    elif config["phase"] == "layer_adopt":
        rt.resetMaxFile(rt.name("noPrompt"))
        layer = config["layer"]
        created = rt.Circle(radius=2 * plugin._scene_per_mm())
        created.position = rt.Point3(1, 2, 0)
        rt.select(created)
        assert len(plugin.adopt_selection(layer=layer)) == 1
        assert plugin.documents()[0]["id"] == layer
        plugin.export_artwork(root / "layer-adopted.toml", document=layer)
    elif config["phase"] == "reopen":
        assert rt.loadMaxFile(str(root / "edited.max"), quiet=True)
        plugin.export_artwork(root / "reopened-edit.toml")
        assert rt.loadMaxFile(str(root / "blank.max"), quiet=True)
        plugin.export_artwork(root / "reopened-blank.toml")
    elif config["phase"] in {"metadata_roundtrip", "metadata_reopen"}:
        if config["phase"] == "metadata_roundtrip":
            rt.resetMaxFile(rt.name("noPrompt"))
            plugin.import_artwork(root / "input.toml")
            plugin.export_artwork(root / "metadata-untouched.toml")
            circle = next(
                node for node in rt.objects if str(node.name) == config["circle_id"]
            )
            plugin.set_metadata(
                circle,
                kind="CIRCLE",
                layer="PACKAGE GEOMETRY/ASSEMBLY_TOP",
                width="0.2700000000123456789",
                filled=False,
                net="SIG_CHANGED",
                parent="",
            )
            plugin.export_artwork(root / "metadata-edited.toml")
            assert rt.saveMaxFile(str(root / "metadata.max"), quiet=True)
        else:
            assert rt.loadMaxFile(str(root / "metadata.max"), quiet=True)
            plugin.export_artwork(root / "metadata-reopened.toml")
    else:
        rt.resetMaxFile(rt.name("noPrompt"))
        plugin.import_artwork(root / "input.toml")
        assert rt.saveMaxFile(str(root / "owned.max"), quiet=True)
        assert rt.loadMaxFile(str(root / "owned.max"), quiet=True)
        plugin.export_artwork(root / "untouched.toml")
        circle = next(n for n in rt.objects if str(rt.classOf(n.baseObject)) == "Circle")
        circle.radius = 2 * plugin._scene_per_mm()
        circle.PlainEDAArtwork.semanticWidth = 0.25
        clone = rt.copy(circle)
        clone.position = rt.Point3(10, 10, 0)
        plugin.export_artwork(root / "edited.toml")
        plugin.export_artwork(root / "repeated.toml")
        created = rt.Circle(radius=3 * plugin._scene_per_mm())
        created.position = rt.Point3(-5, -5, 0)
        rt.select(created)
        assert len(plugin.adopt_selection()) == 1
        plugin.export_artwork(root / "authored.toml")
        assert rt.macros.run("PlainEDA", "PlainEDAArtwork")
        panel = plaineda_ui.show()
        from PySide6.QtWidgets import QApplication

        QApplication.processEvents()
        assert panel.grab().save(str(root / "panel.png"))
        panel.close()
        assert rt.saveMaxFile(str(root / "edited.max"), quiet=True)
        rt.resetMaxFile(rt.name("noPrompt"))
        plugin.import_artwork(root / "blank.toml")
        assert rt.saveMaxFile(str(root / "blank.max"), quiet=True)
    (HERE / "result.json").write_text(
        json.dumps({"version": list(rt.maxVersion()), "complete": True}), encoding="utf-8"
    )
    (HERE / "operation.complete").write_text(
        "plaineda/max-operation-complete/1\n", encoding="utf-8"
    )
except Exception:
    (HERE / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")
    raise
