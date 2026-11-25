"""Symbol inspection counts every authored presentation owner."""

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout

from plaineda.cli import main
from plaineda.core.document import load
from plaineda.core.geometry import Circle, Point
from plaineda.symbol.engine import write_collection, write_source
from plaineda.symbol.model import Graphic, GraphicGroup, Label, Library, Symbol, Unit, View
from tests.support import temporary_directory


class SymbolInspectTests(unittest.TestCase):
    def test_inspect_counts_a_label_inside_a_drawing_group(self):
        label = Label("Grouped text", Point(0, 0))
        group = GraphicGroup("text", Point(0, 0), labels=(label,))
        model = Symbol(
            "grouped-text",
            "Grouped text",
            (Unit("main", (View("normal", groups=(group,)),)),),
        )
        with temporary_directory() as root:
            path = root / "symbol.toml"
            write_source(model, path)
            with redirect_stdout(io.StringIO()) as output, redirect_stderr(output):
                status = main(["inspect", str(path)])
            self.assertEqual(status, 0, output.getvalue())
            self.assertIn("  Labels: 1", output.getvalue().splitlines())

    def test_inspect_counts_repeated_text_once_per_owner_in_each_source_form(self):
        label = Label("Repeated text", Point(0, 0))
        graphic = Graphic(Circle(Point(0, 0), 1))
        normal = View(
            "normal",
            graphics=(graphic,),
            labels=(label,),
            groups=(
                GraphicGroup("first", Point(0, 0), (graphic,), (label, label)),
                GraphicGroup("second", Point(10, 20), labels=(label,)),
            ),
        )
        convert = View(
            "convert",
            graphics=(graphic,),
            labels=(label,),
            groups=(GraphicGroup("alternate", Point(0, 0), (graphic,), (label, label)),),
        )
        model = Symbol("text", "Text", (Unit("main", (normal, convert)),))
        other = Symbol("other", "Other", (Unit("main", (View("normal", labels=(label,)),)),))
        with temporary_directory() as root:
            path = root / "symbol.toml"
            write_source(model, path)
            relationship = load(path).require("units")[0]
            collection = root / "collection.toml"
            write_collection(Library((model, other)), collection)
            empty = root / "empty.toml"
            write_source(Symbol("empty", "Empty"), empty)
            cases = (
                (root / relationship.require("file"), 4, 2, 2, 1),
                (root / relationship.require("convert_file"), 3, 2, 1, 1),
                (path, 7, 4, 3, 2),
                (collection, 8, 4, 3, 3),
                (empty, 0, 0, 0, 1),
            )
            for source, labels, graphics, groups, views in cases:
                with self.subTest(source=source):
                    before = source.read_bytes()
                    with redirect_stdout(io.StringIO()) as output, redirect_stderr(output):
                        status = main(["inspect", str(source)])
                    self.assertEqual(status, 0, output.getvalue())
                    for field, count in (
                        ("Labels", labels),
                        ("Graphics", graphics),
                        ("Drawing groups", groups),
                        ("Views", views),
                        ("Pins", 0),
                        ("Images", 0),
                    ):
                        self.assertIn(f"  {field}: {count}", output.getvalue().splitlines())
                    self.assertEqual(source.read_bytes(), before)
