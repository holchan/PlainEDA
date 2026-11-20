"""Capture corpus resume never substitutes historical existence for native proof."""

import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "src"))

import capture_corpus as corpus
import corpus_state as state

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from tests.support import temporary_directory


class CaptureCorpusTests(unittest.TestCase):
    def setUp(self):
        temporary = temporary_directory()
        self.root = temporary.__enter__()
        self.addCleanup(temporary.__exit__, None, None, None)
        self.source = self.root / "original.olb"
        self.source.write_bytes(b"native original")
        self.row = {
            "id": "one",
            "file": str(self.source),
            "kind": "olb",
            "sha256": state.sha256(self.source),
            "bytes": self.source.stat().st_size,
            "category": "maintained",
            "required": True,
            "available": True,
        }
        self.output = self.root / "evidence"

    def process(self, **options):
        return corpus.process(self.row, {}, self.output, SimpleNamespace(), 1, **options)

    def successful_native_fixture(self, row, directory, runtime):
        kind = row["kind"]
        (directory / f"input0.{kind}").rename(directory / f"unavailable0.{kind}")
        for number in (0, 1, 2):
            (directory / f"semantic{number}.json").write_text('{"exact":17}', encoding="utf-8")
            if number:
                (directory / f"unavailable{number}.{kind}").write_bytes(b"rebuilt")
        for operation in ("s0", "b1", "s1", "b2", "s2"):
            transaction = directory / operation / "transactions" / "fixture"
            transaction.mkdir(parents=True)
            (transaction / "journal.json").write_text('{"phase":"committed"}', encoding="utf-8")
            view = transaction / ("materialize" if operation.startswith("b") else "observe")
            observation = view / ("observer" if operation.startswith("b") else "observation")
            channels = [observation / "runtime"]
            if kind == "dsn":
                channels += [observation / "topology", view / "flat"]
            for channel in channels:
                channel.mkdir(parents=True)
                (channel / "native.log").write_text("PLAINEDA_COMPLETE\n", encoding="utf-8")
        return {
            "contract": corpus.CONTRACT,
            "generations": 2,
            "states": [state.sha256(directory / f"semantic{n}.json") for n in (0, 1, 2)],
            "relocated_sources": True,
            "native_source_references": False,
            "independent_scoped_topology": kind == "dsn",
            "independent_flat_partition": kind == "dsn",
            "native_symbol_reopen": kind == "olb",
        }

    def test_schematic_resume_requires_the_complete_independent_contract(self):
        self.row["kind"] = "dsn"
        with patch.object(
            corpus, "two_generations", side_effect=self.successful_native_fixture
        ) as run:
            first = self.process()
            self.assertEqual(first["status"], "passed")
            self.assertEqual(self.process(), first)
        self.assertEqual(run.call_count, 1)

    def test_old_log_locations_cannot_replace_required_independent_observations(self):
        for kind in ("olb", "dsn"):
            for operation in ("s0", "b1", "s1", "b2", "s2"):
                for channel in ("runtime", "topology", "flat") if kind == "dsn" else ("runtime",):
                    with (
                        self.subTest(kind=kind, operation=operation, channel=channel),
                        temporary_directory() as output,
                    ):
                        self.output = output
                        self.row["kind"] = kind

                        def incomplete(
                            row, directory, runtime, operation=operation, channel=channel
                        ):
                            proof = self.successful_native_fixture(row, directory, runtime)
                            view = (
                                directory
                                / operation
                                / "transactions/fixture"
                                / ("materialize" if operation.startswith("b") else "observe")
                            )
                            observation = view / (
                                "observer" if operation.startswith("b") else "observation"
                            )
                            correct = (view if channel == "flat" else observation) / channel
                            (correct / "native.log").unlink()
                            old = view / channel / "native.log"
                            if old.parent != correct:
                                old.parent.mkdir(parents=True, exist_ok=True)
                                old.write_text("PLAINEDA_COMPLETE\n", encoding="utf-8")
                            return proof

                        with patch.object(corpus, "two_generations", side_effect=incomplete):
                            result = self.process()
                        self.assertEqual(result["status"], "error")
                        self.assertIn("completed independent observation", result["diagnostic"])

    def test_resume_recovers_completed_case_without_aggregate_report(self):
        with patch.object(
            corpus, "two_generations", side_effect=self.successful_native_fixture
        ) as run:
            first = self.process()
            self.assertFalse((self.output / "cases.json").exists())
            second = self.process()
        self.assertEqual(run.call_count, 1)
        self.assertEqual(first, second)
        self.assertEqual(first["status"], "passed")
        self.assertEqual(self.source.read_bytes(), b"native original")

    def test_old_result_existence_without_keyed_evidence_is_rejected(self):
        case = self.output / "cases/one"
        case.mkdir(parents=True)
        (case / "result.json").write_text('{"native_ok":true}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "bound input"):
            self.process()

    def test_refusal_record_cannot_be_promoted_to_a_cached_pass(self):
        fault = PlainEDAError("CAPTURE_UNSUPPORTED_AUTHORED_STATE", "Required authored field")
        with patch.object(corpus, "two_generations", side_effect=fault):
            self.process()
        path = self.output / "cases/one/result.json"
        row = json.loads(path.read_text(encoding="utf-8"))
        row["status"] = "passed"
        path.write_text(json.dumps(row), encoding="utf-8")
        with (
            patch.object(corpus, "two_generations") as native,
            self.assertRaisesRegex(ValueError, "terminal outcome|complete native contract"),
        ):
            self.process()
        native.assert_not_called()

    def test_changed_completed_evidence_cannot_be_reused(self):
        with patch.object(corpus, "two_generations", side_effect=self.successful_native_fixture):
            row = self.process()
        attempt = self.output / "cases/one/attempts" / row["attempt"]
        (attempt / "semantic1.json").write_text("changed", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "evidence changed"):
            self.process()

    def test_passing_status_without_native_publications_is_not_committed(self):
        def incomplete(*args):
            proof = self.successful_native_fixture(*args)
            directory = args[1]
            (directory / "b2/transactions/fixture/journal.json").unlink()
            return proof

        with patch.object(corpus, "two_generations", side_effect=incomplete):
            row = self.process()
        self.assertEqual(row["status"], "error")
        self.assertIn("publication", row["diagnostic"])

    def test_native_acquisition_faults_are_errors_and_retried(self):
        for code in (
            "NATIVE_TIMEOUT",
            "NATIVE_PROCESS_FAILURE",
            "NATIVE_EXPORT_MISSING",
            "NATIVE_SEMANTIC_MISMATCH",
        ):
            with self.subTest(code=code), temporary_directory() as output:
                self.output = output
                fault = PlainEDAError(code, "Exact native diagnostic")
                with patch.object(corpus, "two_generations", side_effect=fault) as run:
                    first = self.process()
                    second = self.process()
                self.assertEqual(run.call_count, 2)
                self.assertEqual(second["status"], "error")
                self.assertEqual(second["code"], code)
                self.assertIn("Exact native diagnostic", second["diagnostic"])
                self.assertNotEqual(first["attempt"], second["attempt"])

    def test_explicit_semantic_refusal_reuses_evidence_until_requested_retry(self):
        fault = PlainEDAError("CAPTURE_PIN_SHAPE_CACHE_UNSUPPORTED", "Uncharacterized route")
        with patch.object(corpus, "two_generations", side_effect=fault) as run:
            first = self.process()
            second = self.process()
            third = self.process(retry_refused=True)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(second["status"], "refused")
        self.assertEqual(first["attempt"], second["attempt"])
        self.assertNotEqual(first["attempt"], third["attempt"])

    def test_error_stays_an_error_in_aggregate_while_resume_will_retry_it(self):
        binding = {"cases": [self.row]}
        with patch.object(
            corpus,
            "two_generations",
            side_effect=PlainEDAError("NATIVE_TIMEOUT", "Native acquisition timed out"),
        ):
            corpus.process(self.row, binding, self.output, SimpleNamespace(), 1)
        rows = corpus.records(binding, self.output)
        self.assertEqual(rows[0]["status"], "error")
        self.assertEqual(rows[0]["code"], "NATIVE_TIMEOUT")
        summary = corpus.report(binding, self.output, rows)
        self.assertEqual(summary["statuses"], {"error": 1})
        self.assertFalse(summary["full_corpus_passed"])

    def test_cancellation_and_keyboard_interrupt_leave_no_terminal_case(self):
        for fault in (PlainEDAError("CANCELLED", "Cancelled"), KeyboardInterrupt()):
            with self.subTest(fault=fault), temporary_directory() as output:
                self.output = output
                with (
                    patch.object(corpus, "two_generations", side_effect=fault),
                    self.assertRaises(KeyboardInterrupt),
                ):
                    self.process()
                self.assertFalse((self.output / "cases/one/result.json").exists())

    def test_missing_inputs_and_unrun_cases_never_become_a_full_pass(self):
        binding = {"cases": [self.row, {**self.row, "id": "missing", "available": False}]}
        rows = corpus.records(binding, self.output)
        self.assertEqual([row["status"] for row in rows], ["not_run", "unavailable"])
        self.output.mkdir()
        summary = corpus.report(binding, self.output, rows)
        self.assertFalse(summary["all_available_passed"])
        self.assertFalse(summary["full_corpus_passed"])
        self.assertEqual(summary["required_unavailable"], 1)

    def test_concurrency_requires_both_current_serial_smokes(self):
        with self.assertRaisesRegex(ValueError, "serial OLB"):
            corpus.smoke_required([], 8, 4)
        olb = {"kind": "olb", "status": "passed", "worker_count": 1}
        with self.assertRaisesRegex(ValueError, "serial DSN"):
            corpus.smoke_required([olb], 8, 4)
        corpus.smoke_required([olb, {**olb, "kind": "dsn"}], 8, 4)

    def test_freeze_records_missing_locators_and_rejects_changed_input_code_or_runtime(self):
        selection = self.root / "selection.json"
        selection.write_text(
            json.dumps(
                {
                    "schema": corpus.SELECTION,
                    "cases": [
                        {key: self.row[key] for key in ("file", "category", "required")},
                        {
                            "file": str(self.root / "legacy.olb"),
                            "category": "legacy",
                            "required": False,
                        },
                    ],
                }
            ),
            encoding="utf-8",
        )
        runtime = SimpleNamespace()
        with (
            patch.object(corpus.state, "source_fingerprint", return_value={"code": "one"}) as code,
            patch.object(
                corpus, "runtime_fingerprint", return_value={"root": "unused", "timeout": 1}
            ) as native,
            patch.object(corpus.Runtime, "discover", return_value=runtime),
        ):
            manifest = corpus.prepare(selection, self.root / "manifest.json", runtime)
            self.assertEqual(sum(row["available"] for row in manifest["binding"]["cases"]), 1)
            corpus.verify_manifest(manifest)
            code.return_value = {"code": "changed"}
            with self.assertRaisesRegex(ValueError, "source/schema/contract"):
                corpus.verify_manifest(manifest)
            code.return_value = {"code": "one"}
            native.return_value = {"root": "changed", "timeout": 1}
            with self.assertRaisesRegex(ValueError, "native runtime"):
                corpus.verify_manifest(manifest)
            native.return_value = {"root": "unused", "timeout": 1}
            self.source.write_bytes(b"changed original")
            with self.assertRaisesRegex(ValueError, "input availability or digest"):
                corpus.verify_manifest(manifest)

    def test_pipeline_relocates_sources_and_removes_each_native_locator_before_next_build(self):
        directory = self.root / "pipeline"
        directory.mkdir()
        (directory / "input0.olb").write_bytes(b"17")
        builds = []

        def extract(native, target, state, runtime):
            target.mkdir()
            source = target / "collection.toml"
            source.write_bytes(native.read_bytes())
            return source

        def load(source):
            return SimpleNamespace(
                value=Table((("value", int(source.read_text())),)),
                snapshot=SimpleNamespace(inputs=(SimpleNamespace(path=source),)),
            )

        def build(source, native, state, runtime):
            builds.append(source)
            previous = len(builds) - 1
            self.assertFalse(
                (directory / ("input0.olb" if previous == 0 else "native1.olb")).exists()
            )
            self.assertEqual(source.parent, directory / f"r{previous}")
            native.write_bytes(source.read_bytes())

        engine = SimpleNamespace(
            extract=extract, build=build, load_collection=load, semantic_state=lambda value: value
        )
        with patch.object(corpus, "symbol", engine):
            proof = corpus.two_generations(self.row, directory, SimpleNamespace())
        self.assertEqual(len(builds), 2)
        self.assertEqual(len(set(proof["states"])), 1)
        self.assertTrue(all((directory / f"unavailable{n}.olb").exists() for n in (0, 1, 2)))
        self.assertFalse(any((directory / f"p{n}").exists() for n in (0, 1, 2)))


if __name__ == "__main__":
    unittest.main()
