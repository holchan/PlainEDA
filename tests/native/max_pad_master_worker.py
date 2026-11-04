"""Exercise contextual pad artwork in a real installed Max extension."""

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

    if config["phase"] == "edit":
        rt.resetMaxFile(rt.name("noPrompt"))
        scopes = plugin.scopes(root / "sources")
        shape_source = next(scope["source"] for scope in scopes if scope["role"] == "SHAPE")
        flash_source = next(scope["source"] for scope in scopes if scope["role"] == "FLASH")
        shape = plugin.import_artwork(shape_source, owner=root / "sources")[0]
        flash = plugin.import_artwork(flash_source, owner=root / "sources")
        assert {item["label"] for item in plugin.documents()} == {"PDM_SHAPE", "PDM_FLASH"}
        helpers = [node for node in rt.objects if rt.getUserProp(node, "PlainEDAContext")]
        assert len(helpers) >= 8
        assert all(node.isFrozen for node in helpers)
        via_context = [node for node in helpers if node.name == "Via 8"]
        assert len(via_context) == 2  # One anchor in each independently owned artwork session.
        assert all(
            abs(node.position.x / plugin._scene_per_mm() + 5) < 1e-5
            and abs(node.position.y / plugin._scene_per_mm() + 6) < 1e-5
            for node in via_context
        )
        rt.select(via_context[0])
        try:
            plugin.adopt_selection(document="padmasters[name=PDM_SHAPE,role=SHAPE]")
        except RuntimeError:
            pass
        else:
            raise AssertionError("Read-only pad context became authored geometry.")
        for node in (shape, flash[0]):
            choices = plugin.metadata_choices(node)
            assert choices["layers"] == ["ETCH/TOP"]
            assert "LINE" not in choices["kinds"]
            before = choices["metadata"]
            try:
                plugin.set_metadata(
                    node, kind="LINE", layer="ETCH/TOP", filled=False, net="", parent=""
                )
            except RuntimeError:
                pass
            else:
                raise AssertionError("A free-artwork kind was accepted for a pad master.")
            assert plugin.metadata_choices(node)["metadata"] == before
        # Replacing the outline starts from an ordinary Max primitive. The
        # manifest's master identity and pad recipe remain unchanged.
        position = shape.position
        rt.delete(shape)
        created = rt.Circle(radius=2.5 * plugin._scene_per_mm())
        created.position = position
        rt.select(created)
        adopted = plugin.adopt_selection(document="padmasters[name=PDM_SHAPE,role=SHAPE]")
        assert len(adopted) == 1
        choices = plugin.metadata_choices(adopted[0])
        assert choices["metadata"]["kind"] == "SHAPE"
        assert choices["metadata"]["filled"]
        plugin.save_artwork(document="padmasters[name=PDM_SHAPE,role=SHAPE]")
        while rt.theHold.Holding():
            rt.theHold.Accept("Prepare owned reload")
        plugin.reload_artwork(document="padmasters[name=PDM_FLASH,role=FLASH]")
        plugin.export_artwork(
            root / "flash-unchanged.toml", document="padmasters[name=PDM_FLASH,role=FLASH]"
        )
        dialog = plaineda_ui.PropertiesDialog(adopted[0])
        assert dialog.kind.count() == 2
        assert dialog.layer.count() == 1
        assert not dialog.layer.isEditable()
        assert not dialog.net.isEnabled()
        from PySide6.QtWidgets import QApplication

        dialog.show()
        QApplication.processEvents()
        assert dialog.grab().save(str(root / "master-properties.png"))
        dialog.close()
        assert rt.saveMaxFile(str(root / "pad-artwork.max"), quiet=True)
    else:
        assert rt.loadMaxFile(str(root / "pad-artwork.max"), quiet=True)
        assert {item["label"] for item in plugin.documents()} == {"PDM_SHAPE", "PDM_FLASH"}
        assert sum(node.name == "Via 8" and node.isFrozen for node in rt.objects) == 2
        plugin.export_artwork(
            root / "reopened-shape.toml", document="padmasters[name=PDM_SHAPE,role=SHAPE]"
        )
        plugin.export_artwork(
            root / "reopened-flash.toml", document="padmasters[name=PDM_FLASH,role=FLASH]"
        )
    (HERE / "result.json").write_text(json.dumps({"complete": True}), encoding="utf-8")
    (HERE / "operation.complete").write_text(
        "plaineda/max-operation-complete/1\n", encoding="utf-8"
    )
except Exception:
    (HERE / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")
    raise
