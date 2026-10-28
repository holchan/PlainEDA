"""Edit per-segment strokes through the installed Max host and reopen its scene."""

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
        node = plugin.import_artwork(root / "original.toml")[0]
        plugin.export_artwork(root / "noop.toml")
        choices = plugin.metadata_choices(node)
        assert choices["metadata"]["segment_widths"] == ["0.2", "0"]
        args = dict(
            kind="LINE", layer=choices["metadata"]["layer"], filled=False, net="", parent=""
        )
        try:
            plugin.set_metadata(node, segment_widths="0.4", **args)
        except RuntimeError:
            pass
        else:
            raise AssertionError("A path with a missing width was accepted.")
        assert plugin.metadata_choices(node)["metadata"] == choices["metadata"]
        dialog = plaineda_ui.PropertiesDialog(node)
        assert dialog.strokes.text() == "0.2, 0"
        dialog.strokes.setText("0.4, 0.6")
        dialog.mark_strokes_changed()
        dialog.apply()
        assert dialog.result() == plaineda_ui.QtWidgets.QDialog.DialogCode.Accepted.value
        plugin.export_artwork(root / "edited.toml")
        plugin.set_metadata(node, width="0.5", **args)
        plugin.export_artwork(root / "common-width.toml")
        plugin.set_metadata(node, segment_widths="0.4, 0.6", **args)
        plugin.export_artwork(root / "restored-strokes.toml")
        assert rt.saveMaxFile(str(root / "strokes.max"), quiet=True)
    else:
        assert rt.loadMaxFile(str(root / "strokes.max"), quiet=True)
        plugin.export_artwork(root / "reopened.toml")
    (HERE / "result.json").write_text(json.dumps({"complete": True}), encoding="utf-8")
    (HERE / "operation.complete").write_text(
        "plaineda/max-operation-complete/1\n", encoding="utf-8"
    )
except Exception:
    (HERE / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")
    raise
