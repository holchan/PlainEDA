"""Scoped evidence refuses changed membership, wrong geometry and source mutation."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import characterize_board_components as probe

from plaineda.native.allegro.observation import Fields
from tests.support import temporary_directory
from tests.unit.test_board_connections import edited, graph


def observations():
    base = edited(graph(), "s", xy=(D(20), D(20)))
    base = edited(base, "p", xy=(D("19.5"), D("20.2")))
    base = edited(base, "q", xy=(D("20.7"), D("19.9")))
    base = replace(
        base, parameters=(("paramDesign", Fields((("units", "millimeters"), ("accuracy", 4)))),)
    )
    result = {"original": base}
    for name in ("move", "rotate", "mirror"):
        value = base
        for key in ("p", "q"):
            x, y = value.object(key).attributes.get("xy")
            point = (
                (x + 3, y + 2)
                if name == "move"
                else (40 - y, x)
                if name == "rotate"
                else (40 - x, y)
            )
            value = edited(value, key, xy=point)
        if name == "move":
            value = edited(value, "s", xy=(D(23), D(22)))
        result[name] = value
    return result


class ComponentCharacterizationTests(unittest.TestCase):
    def test_analysis_checks_native_terminal_motion_and_preserves_actual_membership(self):
        values = observations()

        def read(path):
            return values[path.parts[0]]

        with patch.object(probe, "read", side_effect=read):
            report = probe.analyze(Path(), "original")
            self.assertEqual(
                [item["checked_terminals"] for item in report["transforms"].values()], [2, 2, 2]
            )
            for invalid in (
                edited(values["rotate"], "p", net=None),
                edited(values["rotate"], "p", xy=(D(20), D(20))),
            ):
                previous = values["rotate"]
                values["rotate"] = invalid
                with self.assertRaises(RuntimeError):
                    probe.analyze(Path(), "original")
                values["rotate"] = previous

    def test_ambiguous_semantic_ownership_is_not_silently_overwritten(self):
        with self.assertRaises(RuntimeError):
            probe.indexed(edited(graph(), "q", number="1"))

    def test_original_guard_runs_even_when_native_acquisition_fails(self):
        with temporary_directory() as root:
            source = root / "original.brd"
            source.write_bytes(b"owned test input")

            def fail(*args, **kwargs):
                source.write_bytes(b"changed during acquisition")
                raise RuntimeError("native failure")

            with patch.object(probe.Runtime, "discover") as discover:
                discover.return_value.run.side_effect = fail
                with self.assertRaisesRegex(RuntimeError, "Original Board changed"):
                    probe.run(source, ["R1"], root / "evidence")
            self.assertFalse((root / "evidence/report.json").exists())
