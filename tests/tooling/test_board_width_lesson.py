"""Exercise the Examples guide's complete, installed-user Board input."""

import contextlib
import io
import json
import re
import unittest
from pathlib import Path

from plaineda.cli import main
from tests.support import temporary_directory

ROOT = Path(__file__).resolve().parents[2]


class BoardWidthLessonTests(unittest.TestCase):
    def test_documented_input_traces_override_and_edited_route_default(self):
        guide = (ROOT / "docs/modules/ROOT/pages/user/examples.adoc").read_text(encoding="utf-8")
        board = guide.split("\n== Boards\n", 1)[1].split("\n== ", 1)[0]
        lesson = board.split("=== Trace and edit a route width", 1)[1].split("\n=== ", 1)[0]
        blocks = re.findall(r"\[source,toml\]\n----\n(.*?)\n----", lesson, re.DOTALL)
        self.assertEqual(len(blocks), 1)
        source = blocks[0] + "\n"
        selector = "routing.routes[index=0].segments[index=0].width"
        self.assertIn("plaineda validate --portable board.toml", board)
        self.assertIn(f"plaineda board why board.toml '{selector}'", board)
        self.assertIn("two-component checkout example", board)

        def reply(*arguments):
            stream = io.StringIO()
            with contextlib.redirect_stdout(stream):
                status = main(["--json", *arguments])
            self.assertEqual(status, 0, stream.getvalue())
            return json.loads(stream.getvalue())

        inherited = source.replace("width = 0.25\n", "")
        edited = inherited.replace("width = 0.2\n", "width = 0.3\n")
        explicit = source.replace("width = 0.25\n", "width = 0.2\n")
        explicit = explicit.replace("width = 0.2\n", "width = 0.3\n", 1)
        route = "routing.routes[index=0].width"
        cases = (
            (source, 0.25, selector),
            (inherited, 0.2, route),
            (edited, 0.3, route),
            (explicit, 0.2, selector),
        )
        with temporary_directory() as directory:
            path = directory / "board.toml"
            for text, width, origin in cases:
                with self.subTest(width=width, origin=origin):
                    path.write_text(text, encoding="utf-8")
                    reply("validate", "--portable", str(path))
                    reading = reply("board", "why", str(path), selector)
                    self.assertEqual(reading["value"], width)
                    self.assertEqual(reading["unit"], "mm")
                    self.assertEqual(
                        reading["origins"],
                        [{"category": "inline", "field": origin, "source": str(path)}],
                    )
                    graph = reply("board", "graph", str(path))
                    self.assertEqual([entry["path"] for entry in graph["inputs"]], [str(path)])
            self.assertEqual(list(directory.iterdir()), [path])


if __name__ == "__main__":
    unittest.main()
