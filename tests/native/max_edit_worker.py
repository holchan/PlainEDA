"""Exercise actual Max undo, ownership and evaluated stacks in owned scenes."""

import json
import traceback
from pathlib import Path

import pymxs
from pymxs import runtime as rt

HERE = Path(__file__).resolve().parent


def fail():
    raise RuntimeError("Injected failure after scene mutation.")


try:
    config = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
    root = Path(config["root"])
    entity_ids = config.get("entity_ids", {})
    import plaineda_max as plugin

    if config["phase"] == "reopen":
        assert rt.loadMaxFile(str(root / "ownership.max"), quiet=True)
        plugin.export_artwork(root / "ownership-reopened.toml")
    else:
        rt.resetMaxFile(rt.name("noPrompt"))
        unrelated = rt.Box()
        rt.select(unrelated)
        original_check = plugin.check_artwork
        original_header = plugin._scene_header

        def failed_check(*args, **kwargs):
            original_check(*args, **kwargs)
            fail()

        def failed_header(*args, **kwargs):
            result = original_header(*args, **kwargs)
            if args or kwargs:
                fail()
            return result

        plugin._scene_header = failed_header
        try:
            plugin.import_artwork(root / "input.toml")
        except RuntimeError as exc:
            assert "Injected failure" in str(exc)
        else:
            raise AssertionError("Import hid its failure.")
        finally:
            plugin._scene_header = original_header
        assert list(rt.objects) == [unrelated], (
            [str(node.name) for node in rt.objects],
            list(rt.theHold.getUndoNames()),
        )
        assert plugin.documents() == []
        assert list(rt.selection) == [unrelated]

        # The batch interpreter wraps the entire worker in a caller-owned hold.
        # Finish that setup action to exercise the panel's independent Undo too.
        while rt.theHold.Holding():
            rt.theHold.Accept("Prepare owned test scene")
        imported = plugin.import_artwork(root / "input.toml")
        plugin.export_artwork(root / "imported.toml")
        pymxs.run_undo()
        assert list(rt.objects) == [unrelated]
        assert plugin.documents() == []
        pymxs.run_redo()
        plugin.export_artwork(root / "redone.toml")
        before = len(rt.objects)
        try:
            plugin.import_artwork(root / "input.toml")
        except RuntimeError as exc:
            assert "already open" in str(exc)
        else:
            raise AssertionError("A second opening duplicated the document.")
        assert len(rt.objects) == before

        ordinary = rt.Circle(radius=2 * plugin._scene_per_mm())
        rt.select(rt.Array(ordinary, unrelated))
        try:
            plugin.adopt_selection()
        except RuntimeError:
            pass
        else:
            raise AssertionError("A non-shape was adopted.")
        assert plugin._record(ordinary) is None
        assert plugin._record(unrelated) is None
        rt.select(ordinary)
        plugin.check_artwork = failed_check
        # Test a failure within a caller-owned hold before testing panel Undo.
        rt.theHold.Begin()
        try:
            try:
                plugin.adopt_selection()
            except RuntimeError as exc:
                assert "Injected failure" in str(exc)
            else:
                raise AssertionError("Nested adoption hid its failure.")
            assert rt.isValidNode(unrelated) and rt.isValidNode(ordinary)
            assert plugin._record(ordinary) is None
            assert not rt.isProperty(ordinary.baseObject, rt.name("PlainEDAArtwork"))
        finally:
            rt.theHold.Accept("Caller artwork operation")
        try:
            plugin.adopt_selection()
        except RuntimeError as exc:
            assert "Injected failure" in str(exc)
        else:
            raise AssertionError("Adoption hid its failure.")
        finally:
            plugin.check_artwork = original_check
        assert rt.isValidNode(ordinary)
        assert plugin._record(ordinary) is None
        assert not rt.isProperty(ordinary.baseObject, rt.name("PlainEDAArtwork"))
        assert len(plugin.adopt_selection()) == 1
        plugin.export_artwork(root / "adopted.toml")
        pymxs.run_undo()
        assert rt.isValidNode(ordinary)
        assert plugin._record(ordinary) is None
        plugin.export_artwork(root / "adoption-undone.toml")
        pymxs.run_redo()
        plugin.export_artwork(root / "adoption-redone.toml")

        by_id = {str(node.name): node for node in imported}
        parents = rt.Array(
            by_id[entity_ids.get("art:circle", "art:circle")],
            by_id[entity_ids.get("art:void", "art:void")],
        )
        for index, kind in enumerate(("copy", "instance", "reference"), 1):
            with pymxs.undo(True, "Clone artwork"):
                success, clones = rt.maxOps.CloneNodes(
                    parents,
                    cloneType=rt.name(kind),
                    offset=rt.Point3(index * 10 * plugin._scene_per_mm(), 0, 0),
                    newNodes=pymxs.byref(None),
                )
            assert success and len(clones) == 2
        plugin.export_artwork(root / "ownership.toml")
        plugin.export_artwork(root / "ownership-repeated.toml")
        assert rt.saveMaxFile(str(root / "ownership.max"), quiet=True)

        # An unchanged stack preserves the accepted projection. An XForm
        # edit must use evaluated geometry without collapsing the user's stack.
        cubic = by_id[entity_ids.get("art:cubic", "art:cubic")]
        rt.addModifier(cubic, rt.Edit_Spline())
        plugin.export_artwork(root / "stack-unchanged.toml")
        modifier = rt.XForm()
        rt.addModifier(cubic, modifier)
        modifier.gizmo.position = rt.Point3(3 * plugin._scene_per_mm(), 0, 0)
        plugin.export_artwork(root / "stack-edited.toml")
        assert int(cubic.modifiers.count) == 2
        assert rt.isValidNode(unrelated)
        assert len(rt.objects) == before + 1 + 6

        protected = root / "protected-edit.toml"
        protected.write_bytes(b"previous authored artwork")
        circle = by_id[entity_ids.get("art:circle", "art:circle")]
        previous_scale = circle.scale
        circle.scale = rt.Point3(2, 1, 1)
        try:
            plugin.export_artwork(protected, replace=True)
        except RuntimeError as exc:
            assert "uniform scale" in str(exc)
        else:
            raise AssertionError("A distorted circle was silently exported as circular.")
        assert protected.read_bytes() == b"previous authored artwork"
        circle.scale = previous_scale

        previous_metadata = plugin.metadata_choices(cubic)["metadata"]
        try:
            plugin.set_metadata(
                cubic,
                kind="VOID",
                layer="PACKAGE GEOMETRY/ASSEMBLY_TOP",
                width="0.23",
                filled=False,
                net="",
                parent="art:missing",
            )
        except RuntimeError:
            pass
        else:
            raise AssertionError("Invalid properties were accepted.")
        assert plugin.metadata_choices(cubic)["metadata"] == previous_metadata
        plugin.set_metadata(
            cubic,
            kind="LINE",
            layer="PACKAGE GEOMETRY/ASSEMBLY_TOP",
            width="0.23",
            filled=False,
            net="",
            parent="",
        )
        plugin.export_artwork(root / "properties-edited.toml")

        import plaineda_ui
        from PySide6.QtWidgets import QApplication

        circle_id = entity_ids.get("art:circle", "art:circle")
        void_id = entity_ids.get("art:void", "art:void")
        dialog = plaineda_ui.PropertiesDialog(by_id[void_id])
        assert dialog.parent_shape.currentData() == str(int(by_id[circle_id].handle))
        assert dialog.parent_shape.currentText() == circle_id
        assert dialog.layer.currentText() == str(by_id[void_id].PlainEDAArtwork.layerName)
        assert dialog.parent_shape.isEnabled()
        dialog.show()
        QApplication.processEvents()
        assert dialog.grab().save(str(root / "properties-panel.png"))
        dialog.close()

    (HERE / "result.json").write_text(json.dumps({"complete": True}), encoding="utf-8")
    (HERE / "operation.complete").write_text(
        "plaineda/max-operation-complete/1\n", encoding="utf-8"
    )
except Exception:
    (HERE / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")
    raise
