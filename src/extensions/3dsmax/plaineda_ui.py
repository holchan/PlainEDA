"""Compact authoring panel; geometry and semantic controls remain in Modify."""

from pathlib import Path

import plaineda_max as host
import qtmax
from pymxs import runtime as rt
from PySide6 import QtCore, QtWidgets

_PANEL = None


class DocumentPicker(QtWidgets.QComboBox):
    aboutToShow = QtCore.Signal()

    def showPopup(self):
        self.aboutToShow.emit()
        super().showPopup()


class PropertiesDialog(QtWidgets.QDialog):
    def __init__(self, node, parent=None):
        super().__init__(parent)
        self.node = node
        self.setWindowTitle("PlainEDA · Artwork properties")
        self.setMinimumWidth(380)
        context = host.metadata_choices(node)
        metadata = context["metadata"]
        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(QtWidgets.QLabel(str(node.name)))
        form = QtWidgets.QFormLayout()
        layout.addLayout(form)
        self.kind = QtWidgets.QComboBox()
        for kind in context["kinds"]:
            self.kind.addItem(kind.title(), kind)
        self.kind.setCurrentIndex(self.kind.findData(metadata["kind"]))
        form.addRow("Type", self.kind)
        self.layer = QtWidgets.QComboBox()
        self.layer.setEditable(context["role"] == "ARTWORK" and not context.get("scope_layer"))
        self.layer.addItems(context["layers"])
        self.layer.setCurrentText(metadata["layer"])
        self.layer.setEnabled(not context.get("scope_layer"))
        form.addRow("Layer", self.layer)
        self.width = QtWidgets.QLineEdit(metadata["width"])
        self.width_changed = False
        self.width.textEdited.connect(self.mark_width_changed)
        form.addRow(f"Common width ({context['unit']})", self.width)
        self.strokes = QtWidgets.QLineEdit(", ".join(metadata.get("segment_widths", [])))
        self.strokes.setPlaceholderText("Leave empty for one common width")
        self.strokes.setToolTip("One width per path segment, separated by commas.")
        self.strokes_changed = False
        self.strokes.textEdited.connect(self.mark_strokes_changed)
        if context["role"] == "ARTWORK":
            form.addRow(f"Segment widths ({context['unit']})", self.strokes)
        else:
            self.strokes.hide()
        self.filled = QtWidgets.QCheckBox("Filled")
        self.filled.setChecked(metadata["filled"])
        form.addRow("", self.filled)
        self.net = QtWidgets.QComboBox()
        self.net.setEditable(True)
        self.net.addItems(context["nets"])
        self.net.setCurrentText(metadata["net"])
        self.net.setEnabled(context["role"] == "ARTWORK")
        form.addRow("Net", self.net)
        self.parent_shape = QtWidgets.QComboBox()
        self.parent_shape.addItem("None", "")
        for candidate in context["parents"]:
            self.parent_shape.addItem(candidate["label"], candidate["id"])
        self.parent_shape.setCurrentIndex(self.parent_shape.findData(metadata["parent"]))
        form.addRow("Parent shape", self.parent_shape)
        self.kind.currentIndexChanged.connect(self.update_parent)
        self.update_parent()
        help_text = QtWidgets.QLabel("Max instances share their geometry and these properties.")
        help_text.setWordWrap(True)
        layout.addWidget(help_text)
        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
        )
        buttons.accepted.connect(self.apply)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        qtmax.DisableMaxAcceleratorsOnFocus(self, True)

    def mark_width_changed(self):
        self.width_changed = True
        self.strokes_changed = False
        self.strokes.clear()

    def mark_strokes_changed(self):
        self.strokes_changed = True
        self.width_changed = False

    def update_parent(self):
        self.parent_shape.setEnabled(self.kind.currentData() == "VOID")
        self.strokes.setEnabled(self.kind.currentData() in {"LINE", "CLINE"})

    def apply(self):
        try:
            host.set_metadata(
                self.node,
                kind=self.kind.currentData(),
                layer=self.layer.currentText(),
                width=self.width.text() if self.width_changed else None,
                segment_widths=self.strokes.text() if self.strokes_changed else None,
                filled=self.filled.isChecked(),
                net=self.net.currentText(),
                parent=self.parent_shape.currentData() if self.kind.currentData() == "VOID" else "",
            )
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "PlainEDA", str(exc))
            return
        self.accept()


class ArtworkPanel(QtWidgets.QDialog):
    def __init__(self):
        super().__init__(qtmax.GetQMaxMainWindow())
        self.setWindowTitle("PlainEDA · Artwork")
        self.setWindowFlags(self.windowFlags() | QtCore.Qt.Tool)
        self.setMinimumWidth(440)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        picker_row = QtWidgets.QHBoxLayout()
        self.document = DocumentPicker()
        self.document.setAccessibleName("Artwork document")
        self.document.setToolTip("Choose the artwork to edit and save.")
        self.document.aboutToShow.connect(self.refresh_documents)
        self.document.activated.connect(self.select_document)
        picker_row.addWidget(self.document, 1)
        self.pin = QtWidgets.QCheckBox("Pin")
        self.pin.setToolTip("Keep the geometry toolbar above other Max windows.")
        self.pin.toggled.connect(self.set_pinned)
        picker_row.addWidget(self.pin)
        layout.addLayout(picker_row)
        actions = QtWidgets.QHBoxLayout()
        for label, operation in (
            ("Open…", self.open_artwork),
            ("Save", self.save_artwork),
            ("Reload", self.reload_artwork),
            ("Validate", self.validate_artwork),
        ):
            button = QtWidgets.QPushButton(label)
            button.clicked.connect(operation)
            actions.addWidget(button)
        layout.addLayout(actions)
        tools = QtWidgets.QHBoxLayout()
        for label, operation in (
            ("Add selected", self.add_shapes),
            ("Properties…", self.edit_properties),
            ("Save as…", self.save_as),
        ):
            button = QtWidgets.QPushButton(label)
            button.clicked.connect(operation)
            tools.addWidget(button)
        layout.addLayout(tools)
        target = QtWidgets.QHBoxLayout()
        target.addWidget(QtWidgets.QLabel("Target layer"))
        self.target_layer = QtWidgets.QComboBox()
        self.target_layer.setEditable(True)
        self.target_layer.setToolTip("Native class/subclass for newly adopted shapes.")
        target.addWidget(self.target_layer, 1)
        layout.addLayout(target)
        self.status = QtWidgets.QLabel("Open artwork TOML or a Footprint to edit its geometry.")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        qtmax.DisableMaxAcceleratorsOnFocus(self, True)
        self.refresh_documents()

    def set_pinned(self, pinned):
        self.setWindowFlag(QtCore.Qt.WindowStaysOnTopHint, pinned)
        self.show()

    def refresh_layers(self):
        current = self.target_layer.currentText()
        identity = self.document.currentData()
        context = host._document_context(identity) if identity else None
        self.target_layer.clear()
        self.target_layer.setEditable(
            context is None or context["role"] == "ARTWORK" and not context.get("scope_layer")
        )
        self.target_layer.addItems(
            context["layers"] if context else ["PACKAGE GEOMETRY/SILKSCREEN_TOP"]
        )
        if current:
            self.target_layer.setCurrentText(current)
        else:
            self.target_layer.setCurrentText(
                context.get("target_layer", "PACKAGE GEOMETRY/SILKSCREEN_TOP")
                if context
                else "PACKAGE GEOMETRY/SILKSCREEN_TOP"
            )

    def refresh_documents(self):
        def operation():
            items = host.documents()
            blocked = self.document.blockSignals(True)
            try:
                self.document.clear()
                labels = {}
                for item in items:
                    labels[item["label"]] = labels.get(item["label"], 0) + 1
                seen = {}
                for item in items:
                    label = item["label"]
                    seen[label] = seen.get(label, 0) + 1
                    if labels[label] > 1:
                        label += f" ({seen[item['label']]})"
                    self.document.addItem(f"{label} · {item['unit']}", item["id"])
                    if item["active"]:
                        self.document.setCurrentIndex(self.document.count() - 1)
                self.document.setEnabled(bool(items))
                active = next((item for item in items if item["active"]), None)
                if active is not None:
                    source = Path(active["source"]).name if active["source"] else "Unsaved artwork"
                    self.status.setText(
                        f"{source} · {active['objects']} objects · {active['unit']}"
                    )
                self.refresh_layers()
            finally:
                self.document.blockSignals(blocked)

        self.report(operation)

    def select_document(self, index):
        def operation():
            identity = self.document.itemData(index)
            host.activate_document(identity)
            self.refresh_layers()
            self.status.setText(self.document.itemText(index))

        self.report(operation)

    def showEvent(self, event):
        self.refresh_documents()
        super().showEvent(event)

    def report(self, operation):
        try:
            operation()
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "PlainEDA", str(exc))

    def open_artwork(self):
        def operation():
            path, _ = QtWidgets.QFileDialog.getOpenFileName(
                self, "Open artwork or Footprint", "", "PlainEDA source (*.toml)"
            )
            if path:
                choices = host.scopes(path)
                if not choices:
                    raise RuntimeError("This Footprint contains no declared artwork to edit.")
                selected = choices[0]
                if len(choices) > 1:
                    labels = [f"{item['label']} · {item['role'].title()}" for item in choices]
                    label, accepted = QtWidgets.QInputDialog.getItem(
                        self,
                        "Choose geometry",
                        "Artwork or pad master",
                        labels,
                        0,
                        False,
                    )
                    if not accepted:
                        return
                    selected = choices[labels.index(label)]
                nodes = host.import_artwork(selected["source"], owner=selected["owner"] or None)
                self.refresh_documents()
                self.status.setText(f"{Path(path).name} · {len(nodes)} objects")

        self.report(operation)

    def add_shapes(self):
        def operation():
            added = host.adopt_selection(
                document=self.document.currentData(), layer=self.target_layer.currentText()
            )
            self.refresh_documents()
            self.status.setText(f"Added {len(added)} shapes. Edit their PlainEDA fields in Modify.")

        self.report(operation)

    def save_artwork(self):
        if not self.document.currentData() or not host.source_path(self.document.currentData()):
            return self.save_as()

        def operation():
            saved = host.save_artwork(document=self.document.currentData())
            self.status.setText(f"Saved {saved.name}")

        self.report(operation)

    def reload_artwork(self):
        if (
            QtWidgets.QMessageBox.question(
                self,
                "Reload canonical source",
                "Discard this document's uncommitted Max edits?",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
                QtWidgets.QMessageBox.No,
            )
            != QtWidgets.QMessageBox.Yes
        ):
            return

        def operation():
            host.reload_artwork(document=self.document.currentData())
            self.refresh_documents()
            self.status.setText("Reloaded committed source")

        self.report(operation)

    def validate_artwork(self):
        def operation():
            host.check_artwork(document=self.document.currentData())
            self.status.setText("Valid geometry · ready to save")

        self.report(operation)

    def save_as(self):
        def operation():
            source = (
                host.source_path(self.document.currentData()) if self.document.currentData() else ""
            )
            path, _ = QtWidgets.QFileDialog.getSaveFileName(
                self,
                "Save PlainEDA artwork",
                source or "artwork.toml",
                "PlainEDA artwork (*.toml)",
            )
            if path:
                identity = self.document.currentData()
                saved = host.export_artwork(
                    path, replace=Path(path).exists(), document=identity, bind_source=True
                )
                self.status.setText(f"Saved {saved.name}")

        self.report(operation)

    def edit_properties(self):
        def operation():
            nodes = list(rt.selection)
            if len(nodes) != 1:
                raise RuntimeError("Select one artwork object to edit its properties.")
            PropertiesDialog(nodes[0], self).exec()

        self.report(operation)


def show():
    global _PANEL
    if _PANEL is None:
        _PANEL = ArtworkPanel()
    _PANEL.show()
    _PANEL.raise_()
    _PANEL.activateWindow()
    return _PANEL


def register():
    rt.execute("""macroScript PlainEDAArtwork category:"PlainEDA" toolTip:"PlainEDA artwork"
        buttonText:"PlainEDA"
        (on execute do python.execute "import plaineda_ui; plaineda_ui.show()")""")
