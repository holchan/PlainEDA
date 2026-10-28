"""Verify that adopting a shape never adopts its unselected ordinary instances."""

import json
import traceback
from pathlib import Path

import pymxs
from pymxs import runtime as rt

HERE = Path(__file__).resolve().parent

try:
    config = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
    root = Path(config["root"])
    import plaineda_max as plugin

    if config["phase"] == "reopen":
        assert rt.loadMaxFile(str(root / "instances.max"), quiet=True)
        plugin.export_artwork(root / "instances-reopened.toml")
    else:
        rt.resetMaxFile(rt.name("noPrompt"))
        plugin.import_artwork(root / "blank.toml")
        original = rt.Circle(radius=2 * plugin._scene_per_mm())
        with pymxs.undo(True, "Create ordinary instance"):
            success, clones = rt.maxOps.CloneNodes(
                original,
                cloneType=rt.name("instance"),
                newNodes=pymxs.byref(None),
                offset=rt.Point3(10 * plugin._scene_per_mm(), 0, 0),
            )
        assert success and len(clones) == 1
        other = clones[0]
        rt.select(original)
        assert plugin.adopt_selection() == [original]
        assert plugin._record(other) is None
        assert plugin.documents()[0]["objects"] == 1
        plugin.export_artwork(root / "one-adopted.toml")
        rt.select(other)
        assert plugin.adopt_selection() == [other]
        assert plugin.documents()[0]["objects"] == 2
        plugin.export_artwork(root / "two-adopted.toml")
        original.radius = 3 * plugin._scene_per_mm()
        plugin.export_artwork(root / "instances.toml")
        plugin.export_artwork(root / "instances-repeated.toml")
        assert rt.saveMaxFile(str(root / "instances.max"), quiet=True)

    (HERE / "result.json").write_text(json.dumps({"complete": True}), encoding="utf-8")
    (HERE / "operation.complete").write_text(
        "plaineda/max-operation-complete/1\n", encoding="utf-8"
    )
except Exception:
    (HERE / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")
    raise
