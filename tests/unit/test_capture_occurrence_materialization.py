"""Occurrence writes only run when the source owns occurrence-level values."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import ANY, Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.document import Table
from plaineda.native.capture import materialize
from plaineda.schematic.model import OccurrenceOverride, Schematic
from plaineda.symbol.model import Library
from tests.support import temporary_directory


class OccurrenceMaterializationTests(unittest.TestCase):
    def _finish(self, schematic: Schematic, directory: Path) -> None:
        runtime = Mock()
        materialize.finish_library(
            Library(()),
            Path("design.dsn"),
            runtime,
            directory,
            schematic=schematic,
        )

    def test_empty_occurrence_overrides_do_not_open_occurrence_tree(self) -> None:
        schematic = Schematic("design", "Design", ())

        with (
            temporary_directory() as directory,
            patch.object(materialize, "_occurrences") as write_occurrences,
        ):
            self._finish(schematic, directory)

        write_occurrences.assert_not_called()

    def test_authored_occurrence_overrides_still_use_occurrence_writer(self) -> None:
        override = OccurrenceOverride(("main", "U1"), Table())
        schematic = Schematic("design", "Design", (), occurrence_overrides=(override,))

        with (
            temporary_directory() as directory,
            patch.object(materialize, "_occurrences") as write_occurrences,
        ):
            self._finish(schematic, directory)

        write_occurrences.assert_called_once_with(
            schematic,
            Path("design.dsn"),
            ANY,
            directory / "occurrences",
        )


if __name__ == "__main__":
    unittest.main()
