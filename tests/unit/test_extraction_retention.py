"""Footprint evidence retention is independent from extraction proof stages."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, load, table
from plaineda.core.values import EntityId, Units
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.extraction import (
    extract,
    resolve_artifact_tier,
    retain_extraction_artifacts,
)
from plaineda.native.allegro.observation import Observation
from plaineda.native.allegro.source_reader import Decoded
from tests.support import temporary_directory

TIERS = ("minimal", "diagnostics", "full")


class ExtractionRetentionTests(unittest.TestCase):
    def _inventory_tree(self, root: Path) -> dict[str, bytes]:
        files = {
            "canonical/footprint.toml": b"authored manifest\n",
            "canonical/assets/model.step": b"canonical step bytes",
            "relocated/canonical/footprint.toml": b"relocated manifest\n",
            "relocated/canonical/assets/model.step": b"relocated step bytes",
            "proof-state/.plaineda/recovery.toml": b"active recovery journal",
            "original/observation.sexp": b"native observation",
            "original/operation.il": b"observer source",
            "factory/result.dra": b"factory database",
            "factory/generated.psm": b"compiled symbol",
            "factory/generated.pad": b"compiled padstack",
            "factory/generated.ssm": b"compiled shape symbol",
            "factory/generated.fsm": b"compiled flash symbol",
            "factory/stdout.log": b"runtime log",
            "factory/execution.json": b"execution record",
            "original-step/temporary.step": b"temporary step extraction",
            "preservation.toml": b"preservation audit",
            "first-source-comparison.toml": b"first comparison",
            "second-source-comparison.toml": b"second comparison",
            "extraction-status.toml": b"preflight status",
        }
        return files

    def _write_inventory(self, root: Path, files: dict[str, bytes]) -> None:
        for relative, content in files.items():
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)

    def _assert_inventory(self, root: Path, expected: dict[str, bytes]) -> None:
        actual = {
            path.relative_to(root).as_posix(): path.read_bytes()
            for path in root.rglob("*")
            if path.is_file()
        }
        self.assertEqual(actual, expected)
        self.assertEqual(sum(map(len, actual.values())), sum(map(len, expected.values())))

    def _operation_inventory(self, tier: str) -> dict[str, bytes]:
        artifacts = {
            "factory/operation.il": b"runtime script",
            "factory/payload.il": b"runtime payload",
            "factory/stdout.log": b"runtime output",
            "factory/execution.json": b"execution record",
            "factory/result.dra": b"runtime database",
            "factory/compiled.psm": b"compiled symbol",
            "factory/compiled.pad": b"compiled padstack",
            "factory/compiled.ssm": b"compiled shape symbol",
            "factory/compiled.fsm": b"compiled flash symbol",
            "original/observation.sexp": b"readable observation",
            "original/stderr.log": b"observer diagnostics",
            "default-observation/observation.sexp": b"readable observation",
            "default-observation/stderr.log": b"observer diagnostics",
            "preservation.toml": dumps(table(freeze({"preservation": "complete"})))
            .replace("\n", "\r\n")
            .encode("utf-8"),
        }
        if tier == "full":
            return artifacts
        if tier == "diagnostics":
            native = {
                ".dra",
                ".brd",
                ".olb",
                ".dsn",
                ".mcm",
                ".sip",
                ".psm",
                ".pad",
                ".ssm",
                ".fsm",
            }
            return {
                path: content
                for path, content in artifacts.items()
                if Path(path).suffix.casefold() not in native
            }
        return {"preservation.toml": artifacts["preservation.toml"]}

    def test_exact_inventory_content_and_bytes_for_all_tiers_on_success_and_failure(self):
        source_files = self._inventory_tree(Path("unused"))
        minimal = {
            path: content
            for path, content in source_files.items()
            if path.startswith("canonical/")
            or path.startswith("proof-state/")
            or Path(path).name
            in {
                    "extraction-status.toml",
                "preservation.toml",
                "first-source-comparison.toml",
                "second-source-comparison.toml",
            }
        }
        diagnostics = {
            path: content
            for path, content in source_files.items()
            if path.startswith("canonical/")
            or path.startswith("relocated/canonical/")
            or path.startswith("proof-state/")
            or Path(path).suffix.casefold()
            not in {".dra", ".brd", ".olb", ".dsn", ".mcm", ".sip", ".psm", ".pad", ".ssm", ".fsm"}
        }
        for outcome in ("success", "injected-failure"):
            for tier, expected in (
                ("minimal", minimal),
                ("diagnostics", diagnostics),
                ("full", source_files),
            ):
                with self.subTest(outcome=outcome, tier=tier), temporary_directory() as temp:
                    diagnostics_root = temp / "state" / "extractions" / str(uuid4())
                    diagnostics_root.mkdir(parents=True)
                    self._write_inventory(diagnostics_root, source_files)
                    retain_extraction_artifacts(diagnostics_root, tier)
                    self._assert_inventory(diagnostics_root, expected)

    def test_retention_rejects_unowned_tree_before_removing_anything(self):
        with temporary_directory() as root:
            diagnostics = root / "state" / "extractions" / "user-owned"
            diagnostics.mkdir(parents=True)
            artifact = diagnostics / "large.dra"
            artifact.write_bytes(b"preserve")
            with self.assertRaises(PlainEDAError) as caught:
                retain_extraction_artifacts(diagnostics, "minimal")
            self.assertEqual(caught.exception.diagnostic.code, "EXTRACTION_RETENTION_UNSAFE")
            self.assertEqual(artifact.read_bytes(), b"preserve")

    def _extract_with_tier(
        self,
        root: Path,
        *,
        mode: str,
        tier: str,
        fail_audit: bool = False,
        first_dra_observed: list[Path] | None = None,
    ) -> tuple[dict[str, str], Path, Path]:
        source = root / "input.dra"
        source.write_bytes(b"unchanged native input")
        state = root / "state"
        destination = root / "published"
        authored = Sources.empty(EntityId("footprint:retention"), "Retention", Units("mm", 4))
        decoded = Decoded(authored, (), ())
        observed = Observation("root", ("SYMBOL", "PACKAGE"), (), (), ())
        runtime = Mock()

        class Audit:
            def document(self):
                return table(freeze({"preservation": "complete"}))

            def require(self, diagnostics=""):
                if fail_audit:
                    raise PlainEDAError("INJECTED_AUDIT_FAILURE", "Injected retention failure.")

        def add_runtime_artifacts(directory: Path) -> None:
            directory.mkdir(parents=True, exist_ok=True)
            for name, data in (
                ("operation.il", b"runtime script"),
                ("payload.il", b"runtime payload"),
                ("stdout.log", b"runtime output"),
                ("execution.json", b"execution record"),
                ("result.dra", b"runtime database"),
                ("compiled.psm", b"compiled symbol"),
                ("compiled.pad", b"compiled padstack"),
                ("compiled.ssm", b"compiled shape symbol"),
                ("compiled.fsm", b"compiled flash symbol"),
            ):
                (directory / name).write_bytes(data)

        def fake_run(directory, *_args, **_kwargs):
            add_runtime_artifacts(Path(directory))

        def fake_observe(native, directory, *_args, **_kwargs):
            selected = Path(directory)
            selected.mkdir(parents=True, exist_ok=True)
            (selected / "observation.sexp").write_bytes(b"readable observation")
            (selected / "stderr.log").write_bytes(b"observer diagnostics")
            if Path(native).name == "first.dra" and first_dra_observed is not None:
                self.assertTrue(Path(native).is_file(), "first DRA must survive its reopen")
                first_dra_observed.append(Path(native))
            return observed

        def fake_build(_package, output, *_args, **_kwargs):
            target = Path(output)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"source-isolated native generation")
            return SimpleNamespace(output=target)

        patches = (
            patch("plaineda.native.allegro.extraction.observe", side_effect=fake_observe),
            patch("plaineda.native.allegro.extraction.metadata.read", return_value=None),
            patch("plaineda.native.allegro.extraction._decode", return_value=decoded),
            patch("plaineda.native.allegro.extraction.capture", return_value=()),
            patch("plaineda.native.allegro.extraction.preservation.audit", return_value=Audit()),
            patch("plaineda.native.allegro.extraction._require_certified_target"),
            patch("plaineda.native.allegro.extraction._require_complete_property_dictionary_discovery"),
            patch("plaineda.native.allegro.extraction.build", side_effect=fake_build),
            patch("plaineda.native.allegro.extraction.verify", return_value=()),
            patch(
                "plaineda.native.allegro.extraction.verification_report",
                side_effect=lambda path, *_args: Path(path).write_bytes(b"comparison"),
            ),
        )
        with self.subTest(mode=mode, tier=tier, failure=fail_audit):
            from contextlib import ExitStack

            with ExitStack() as stack:
                for selected in patches:
                    stack.enter_context(selected)
                runtime.run.side_effect = fake_run
                try:
                    extract(source, destination, state, runtime, mode=mode, artifact_tier=tier)
                except PlainEDAError as error:
                    if not fail_audit:
                        raise
                    self.assertEqual(error.diagnostic.code, "INJECTED_AUDIT_FAILURE")
                else:
                    if fail_audit:
                        self.fail("injected preservation failure was not raised")

        report_path = next((state / "extraction-reports").glob("*.toml"))
        report = load(report_path)
        stages = {row.require("name"): row.require("status") for row in report.require("stages")}
        run = next((state / "extractions").iterdir())
        if first_dra_observed is not None:
            self.assertTrue(first_dra_observed)
            self.assertFalse(
                first_dra_observed[0].exists(), "minimal retention prunes after reopen"
            )
        return stages, report_path, run

    def test_mode_stage_traces_are_identical_across_retention_tiers(self):
        traces: dict[str, dict[str, dict[str, str]]] = {"normal": {}, "debug": {}}
        for mode in traces:
            for tier in TIERS:
                with temporary_directory() as root:
                    stages, report_path, _ = self._extract_with_tier(
                        root, mode=mode, tier=tier
                    )
                    traces[mode][tier] = stages
                    report = load(report_path)
                    self.assertEqual(report.require("artifact_tier"), tier)
                    self.assertEqual(report.require("artifact_retention_status"), "COMPLETED")
        self.assertEqual(traces["normal"]["minimal"], traces["normal"]["diagnostics"])
        self.assertEqual(traces["normal"]["minimal"], traces["normal"]["full"])
        self.assertEqual(traces["debug"]["minimal"], traces["debug"]["diagnostics"])
        self.assertEqual(traces["debug"]["minimal"], traces["debug"]["full"])
        self.assertEqual(traces["normal"]["minimal"]["generation_1_build"], "NOT_RUN")
        self.assertEqual(traces["debug"]["minimal"]["generation_1_build"], "COMPLETED")

    def test_success_retention_has_exact_paths_content_and_byte_totals(self):
        for tier in TIERS:
            with self.subTest(tier=tier), temporary_directory() as root:
                _, _, run = self._extract_with_tier(root, mode="normal", tier=tier)
                self._assert_inventory(run, self._operation_inventory(tier))

    def test_injected_failure_applies_each_tier_and_keeps_report_truthful(self):
        for tier in TIERS:
            with self.subTest(tier=tier), temporary_directory() as root:
                _, report_path, run = self._extract_with_tier(
                    root, mode="normal", tier=tier, fail_audit=True
                )
                report = load(report_path)
                self.assertEqual(report.require("operation_status"), "REFUSED")
                self.assertEqual(report.require("failed_stage"), "preservation_requirement")
                self.assertEqual(report.require("artifact_retention_status"), "COMPLETED")
                self.assertFalse(report.require("canonical_source_published"))
                self._assert_inventory(run, self._operation_inventory(tier))

    def test_first_generation_dra_survives_until_its_reopen_in_minimal_debug(self):
        with temporary_directory() as root:
            observed_first: list[Path] = []
            self._extract_with_tier(
                root,
                mode="debug",
                tier="minimal",
                first_dra_observed=observed_first,
            )
            self.assertEqual(len(observed_first), 1)

    def test_invalid_tier_fails_before_creating_reports_or_artifacts(self):
        with temporary_directory() as root:
            with self.assertRaises(PlainEDAError) as caught:
                extract(
                    root / "missing.dra",
                    root / "published",
                    root / "state",
                    Mock(),
                    artifact_tier="trace-everything",
                )
            self.assertEqual(caught.exception.diagnostic.code, "EXTRACTION_ARTIFACT_TIER_INVALID")
            self.assertFalse((root / "state").exists())
            self.assertFalse((root / "published").exists())

    def test_default_tier_is_mode_specific_and_explicit_tier_wins(self):
        self.assertEqual(resolve_artifact_tier("normal", None), "minimal")
        self.assertEqual(resolve_artifact_tier("debug", None), "diagnostics")
        self.assertEqual(resolve_artifact_tier("normal", "full"), "full")
        self.assertEqual(resolve_artifact_tier("debug", "minimal"), "minimal")


if __name__ == "__main__":
    unittest.main()
