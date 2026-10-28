"""A private corpus verdict must reject corrupt records and changed originals."""

import json
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "src"))

import corpus
import corpus_extraction as extraction

from plaineda.core.diagnostics import PlainEDAError
from plaineda.footprint.operations import create
from tests.support import temporary_directory

VALID = '((0 ("SYMBOL" "PACKAGE" "millimeters" 4 2 0 0 0 nil)))'


class CensusRuntime:
    def __init__(self, value=VALID, change=None, fail=False):
        self.value, self.change, self.fail = value, change, fail

    def run(self, directory, code, **options):
        directory.mkdir()
        (directory / "census.sexp").write_text(self.value, encoding="utf-8")
        if self.change:
            self.change.write_bytes(b"changed by regression fixture")
        if self.fail:
            raise PlainEDAError("NATIVE_TIMEOUT", "Deliberate timeout fixture")


class CorpusTests(unittest.TestCase):
    def setUp(self):
        temporary = temporary_directory()
        self.root = temporary.__enter__()
        self.addCleanup(temporary.__exit__, None, None, None)
        self.source = self.root / "source.dra"
        self.source.write_bytes(b"opaque native regression input")

    def batch(self, runtime):
        return corpus.census_batch([("source.dra", self.source)], self.root / "evidence", runtime)

    def test_inventory_copies_input_and_keeps_original_hash(self):
        before = corpus.snapshot(self.root)
        records = self.batch(CensusRuntime())
        self.assertEqual(records[0]["status"], "observed")
        self.assertEqual(records[0]["sha256"], before["source.dra"])
        self.assertEqual(
            (self.root / "evidence/inputs/case-0000.dra").read_bytes(), self.source.read_bytes()
        )
        self.assertEqual(records[0]["stage"], "native-inventory")

    def test_discovery_keeps_nested_paths_and_matches_suffix_case(self):
        nested = self.root / "vendor/shapes/CUSTOM.SSM"
        nested.parent.mkdir(parents=True)
        nested.write_bytes(b"compiled test resource")
        other = self.root / "other/CUSTOM.ssm"
        other.parent.mkdir()
        other.write_bytes(b"different compiled test resource")
        discovered = corpus.discover_files(self.root, ".ssm")
        self.assertEqual(
            {p.relative_to(self.root).as_posix() for p in discovered},
            {"vendor/shapes/CUSTOM.SSM", "other/CUSTOM.ssm"},
        )
        snapshot = corpus.snapshot(self.root)
        self.assertNotEqual(snapshot["vendor/shapes/CUSTOM.SSM"], snapshot["other/CUSTOM.ssm"])

    def test_native_batch_failure_never_promotes_written_rows(self):
        record = self.batch(CensusRuntime(fail=True))[0]
        self.assertEqual(record["status"], "failed")
        self.assertEqual(record["code"], "NATIVE_TIMEOUT")

    def test_original_change_is_detected(self):
        with self.assertRaisesRegex(ValueError, "Original changed"):
            self.batch(CensusRuntime(change=self.source))

    def test_duplicate_indices_and_invalid_count_types_fail(self):
        for value in (
            VALID.replace("4 2 0", '4 "two" 0'),
            VALID[:-1] + VALID[1:],
            VALID.replace("(0 (", "(1 ("),
        ):
            with (
                self.subTest(value=value),
                temporary_directory() as root,
                self.assertRaises(ValueError),
            ):
                corpus.census_batch(
                    [("source.dra", self.source)], root / "case", CensusRuntime(value)
                )


def closed_extract(source, destination, state, runtime):
    package = create(destination, "Closed corpus fixture", state / "publication")
    proof = state / "extractions/fixture"
    proof.mkdir(parents=True)
    (proof / "preservation.toml").write_text("complete = true\nsurfaces = []\n")
    for name in ("original", "first-independent", "second-independent"):
        (proof / name).mkdir()
        (proof / name / "observation.sexp").write_text("independent " + name)
    for name in ("first-source-comparison.toml", "second-source-comparison.toml"):
        (proof / name).write_text('classification = "EXACT"\n')
    return package


class ClosedRuntime:
    @contextmanager
    def workers(self, jobs):
        self.jobs = jobs
        yield self

    def map(self, operation, entries):
        return tuple(operation(self, entry) for entry in entries)


class ExtractionCorpusTests(unittest.TestCase):
    def setUp(self):
        temporary = temporary_directory()
        self.root = temporary.__enter__()
        self.addCleanup(temporary.__exit__, None, None, None)
        self.dataset = self.root / "dataset"
        self.dataset.mkdir()
        self.source = self.dataset / "source.dra"
        self.source.write_bytes(b"original private native input")
        (self.dataset / "unused.pad").write_bytes(b"companion remains inventory only")
        self.repository = self.root / "repository"
        (self.repository / "src").mkdir(parents=True)
        (self.repository / "tools").mkdir()
        (self.repository / "src/test.schema.json").write_text('{"version":1}')
        for name in ("corpus.py", "corpus_extraction.py", "corpus_state.py"):
            (self.repository / "tools" / name).write_text("frozen tool " + name)
        self.output = self.root / "output"
        self.output.mkdir()
        self.originals = corpus.snapshot(self.dataset)
        self.runtime = ClosedRuntime()

    def run_corpus(self, *, resume=False, retry=False):
        return extraction.run(
            self.dataset,
            self.output,
            [("source.dra", self.source)],
            self.originals,
            self.runtime,
            self.repository,
            resume=resume,
            retry_failed=retry,
            jobs=2,
            complete_selection=True,
        )

    @patch("corpus_extraction.runtime_fingerprint", return_value={"release": "native-v1"})
    def test_durable_case_survives_aggregate_writer_crash_without_native_replay(self, fingerprint):
        actual_writer = extraction.atomic_json

        def fail_aggregate(path, value):
            if path.name == "cases.json":
                raise OSError("interrupted report writer")
            actual_writer(path, value)

        with patch("corpus_extraction.extract", side_effect=closed_extract) as native:
            with (
                patch("corpus_extraction.atomic_json", side_effect=fail_aggregate),
                self.assertRaisesRegex(OSError, "interrupted report"),
            ):
                self.run_corpus()
            self.assertEqual(native.call_count, 1)
            self.assertEqual(self.run_corpus(resume=True), 0)
            self.assertEqual(native.call_count, 1)
        summary = json.loads((self.output / "summary.json").read_text())
        self.assertTrue(summary["full_dra_corpus_passed"])
        self.assertFalse(summary["full_library_roundtrip_proven"])
        self.assertFalse(summary["standalone_pad_compiled_roundtrips"])
        self.assertEqual(summary["resource_files"][".pad"], 1)

    @patch("corpus_extraction.runtime_fingerprint", return_value={"release": "native-v1"})
    def test_refusal_is_terminal_but_never_success_and_explicit_retry_retains_attempts(self, fp):
        with patch(
            "corpus_extraction.extract",
            side_effect=PlainEDAError(
                "NATIVE_CAPABILITY_UNAVAILABLE", "Unsupported required authored field"
            ),
        ) as native:
            self.assertEqual(self.run_corpus(), 1)
            self.assertEqual(self.run_corpus(resume=True), 1)
            self.assertEqual(native.call_count, 1)
            self.assertEqual(self.run_corpus(resume=True, retry=True), 1)
            self.assertEqual(native.call_count, 2)
        case = self.output / "case-00000"
        self.assertEqual(len(tuple((case / "attempts").iterdir())), 2)
        summary = json.loads((self.output / "summary.json").read_text())
        self.assertFalse(summary["full_dra_corpus_passed"])
        self.assertEqual(summary["statuses"], {"refused": 1})

    def test_missing_second_proof_is_error_and_copy_mutation_aborts(self):
        bound = extraction.bindings(
            self.repository, {}, [("source.dra", self.source)], self.originals
        )
        entry = (0, "source.dra", self.source, self.originals["source.dra"])

        def incomplete(*args):
            result = closed_extract(*args)
            state = args[2]
            (state / "extractions/fixture/second-independent/observation.sexp").unlink()
            return result

        row = extraction.run_case(
            self.runtime, entry, self.output, bound, self.repository, extractor=incomplete
        )
        self.assertEqual(row["status"], "error")
        self.assertFalse(row["two_generations"])

        def changed(copy, *args):
            result = closed_extract(copy, *args)
            copy.write_bytes(b"native actor changed the owned input")
            return result

        with self.assertRaisesRegex(ValueError, "original, isolated copy"):
            extraction.run_case(
                self.runtime, entry, self.output, bound, self.repository, extractor=changed
            )
        row = json.loads((self.output / "case-00000/result.json").read_text())
        self.assertEqual(row["status"], "error")
        self.assertEqual(row["code"], "INPUT_CHANGED")
        self.assertTrue(row["original_unchanged"])
        self.assertFalse(row["copy_unchanged"])

    def test_changed_runtime_and_native_execution_error_are_not_capability_success(self):
        with (
            patch("corpus_extraction.runtime_fingerprint", return_value={"release": "native-v1"}),
            patch(
                "corpus_extraction.extract",
                side_effect=PlainEDAError("NATIVE_EXECUTION_FAILED", "Vendor execution failed"),
            ),
        ):
            self.assertEqual(self.run_corpus(), 1)
        row = json.loads((self.output / "case-00000/result.json").read_text())
        self.assertEqual(row["status"], "error")
        with (
            patch("corpus_extraction.runtime_fingerprint", return_value={"release": "native-v2"}),
            self.assertRaisesRegex(ValueError, "fingerprints differ"),
        ):
            self.run_corpus(resume=True)

    def test_failure_subset_cannot_promote_refusals_or_select_unknown_status(self):
        path = self.root / "previous.json"
        path.write_text(
            json.dumps(
                {
                    "cases": [
                        {"file": "passed.dra", "status": "passed"},
                        {"file": "unsupported.dra", "status": "refused"},
                        {"file": "error.dra", "status": "error"},
                    ]
                }
            )
        )
        self.assertEqual(extraction.failed_files(path), {"unsupported.dra", "error.dra"})
        path.write_text(json.dumps([{"file": "bad.dra", "status": "observed"}]))
        with self.assertRaises(ValueError):
            extraction.failed_files(path)

    @patch("corpus_extraction.runtime_fingerprint", return_value={"release": "native-v1"})
    def test_process_acquisition_faults_always_retry_and_cancellation_keeps_partial_only(self, fp):
        for code in ("NATIVE_TIMEOUT", "NATIVE_OBSERVATION_INCOMPLETE", "INVALID_NATIVE_RECORD"):
            with self.subTest(code=code):
                self.output = self.root / code
                self.output.mkdir()
                with patch(
                    "corpus_extraction.extract",
                    side_effect=PlainEDAError(
                        code,
                        "Exact native fault detail",
                        "actor/location",
                        "Inspect retained evidence",
                    ),
                ) as native:
                    self.assertEqual(self.run_corpus(), 1)
                    self.assertEqual(self.run_corpus(resume=True), 1)
                    self.assertEqual(native.call_count, 2)
                row = json.loads((self.output / "case-00000/result.json").read_text())
                self.assertEqual(row["status"], "error")
                self.assertEqual(row["outcome"], "NATIVE_OR_HARNESS_FAULT")
                self.assertEqual(row["message"], "Exact native fault detail")
                self.assertEqual(row["location"], "actor/location")
        self.output = self.root / "cancelled"
        self.output.mkdir()
        with (
            patch(
                "corpus_extraction.extract", side_effect=PlainEDAError("CANCELLED", "Interrupted")
            ),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.run_corpus()
        self.assertFalse((self.output / "case-00000/result.json").exists())
        with patch("corpus_extraction.extract", side_effect=closed_extract) as native:
            self.assertEqual(self.run_corpus(resume=True), 0)
            self.assertEqual(native.call_count, 1)


if __name__ == "__main__":
    unittest.main()
