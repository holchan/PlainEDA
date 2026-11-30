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

from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.allegro import profile
from plaineda.native.allegro.observation import Fields, record_writer
from plaineda.native.allegro.skill import string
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
    def test_scoped_program_uses_writer_and_keeps_selected_component_filters(self):
        code = probe.scoped_program(["U3", 'R"9'])
        self.assertTrue(code.startswith(record_writer()))
        self.assertIn('(setq pedaSelected (list "U3" "R\\"9"))', code)
        self.assertIn("(member component->name pedaSelected)", code)
        self.assertIn("(member object->name pedaSelected)", code)
        self.assertIn("(member object->refdes pedaSelected)", code)
        self.assertNotIn("(defun pedaObject", code)
        self.assertNotIn("axlMaterialGet", code)
        self.assertEqual(code.count('(pedaRecord "complete" (list t))'), 1)
        self.assertLess(
            code.index("(scopedObject component)"), code.index('(pedaRecord "complete"')
        )

    def test_scoped_capture_and_reopen_require_callable_property_read(self):
        required = probe.scoped_requirements()
        self.assertIn("axlDBGetProperties", required)
        with temporary_directory() as root:
            path = root / "runtime.sexp"
            for missing in (None, "axlDBGetProperties"):
                rows = " ".join(
                    f"({string(name)} {'nil' if name == missing else 't'})" for name in required
                )
                path.write_text(
                    f'("plaineda/allegro-runtime/1" {string(profile.release())} ({rows}))',
                    encoding="utf-8",
                )
                if missing:
                    with self.assertRaises(PlainEDAError) as caught:
                        profile.verify(path, required)
                    self.assertEqual(
                        caught.exception.diagnostic.code, "CAPABILITY_PROFILE_MISMATCH"
                    )
                else:
                    self.assertEqual(profile.verify(path, required), profile.release())

    def test_capture_and_every_transform_reopen_enforce_property_capability(self):
        values = observations()
        values["original"] = replace(values["original"], inventory=(("fixed:R1", None),))
        for failure_stage in (None, "original", "rotate/reopen"):
            with self.subTest(failure_stage=failure_stage), temporary_directory() as root:
                source = root / "input.brd"
                source.write_bytes(b"native input remains unchanged")
                evidence = root / "evidence"
                acquisitions = []

                def run(
                    directory,
                    code,
                    *,
                    source,
                    required,
                    evidence=evidence,
                    acquisitions=acquisitions,
                    failure_stage=failure_stage,
                ):
                    if "observation.sexp" not in code:
                        return
                    stage = directory.relative_to(evidence).as_posix()
                    acquisitions.append(stage)
                    directory.mkdir(parents=True)
                    missing = "axlDBGetProperties" if stage == failure_stage else None
                    rows = " ".join(
                        f"({string(name)} {'nil' if name == missing else 't'})" for name in required
                    )
                    attestation = directory / "runtime.sexp"
                    attestation.write_text(
                        f'("plaineda/allegro-runtime/1" {string(profile.release())} ({rows}))',
                        encoding="utf-8",
                    )
                    profile.verify(attestation, required)

                def read(path, evidence=evidence):
                    return values[path.relative_to(evidence).parts[0]]

                with (
                    patch.object(probe.Runtime, "discover") as discover,
                    patch.object(probe, "read", side_effect=read),
                ):
                    discover.return_value.run.side_effect = run
                    if failure_stage:
                        with self.assertRaises(PlainEDAError) as caught:
                            probe.run(source, ["R1"], evidence)
                        self.assertEqual(
                            caught.exception.diagnostic.code, "CAPABILITY_PROFILE_MISMATCH"
                        )
                        self.assertFalse((evidence / "report.json").exists())
                    else:
                        report = probe.run(source, ["R1"], evidence)
                        self.assertEqual(report["transforms"]["mirror"]["checked_terminals"], 2)
                        self.assertEqual(
                            acquisitions,
                            ["original", "move/reopen", "rotate/reopen", "mirror/reopen"],
                        )
                        self.assertTrue((evidence / "report.json").is_file())
                self.assertEqual(source.read_bytes(), b"native input remains unchanged")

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
