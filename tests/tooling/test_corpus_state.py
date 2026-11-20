"""Interrupted corpus evidence is reusable only with all immutable bindings intact."""

import json
import os
import sys
import unittest
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "src"))

import corpus_state as state

from tests.support import directory_junction, temporary_directory


class CorpusStateTests(unittest.TestCase):
    def setUp(self):
        temporary = temporary_directory()
        self.root = temporary.__enter__()
        self.addCleanup(temporary.__exit__, None, None, None)
        self.output = self.root / "evidence"
        self.output.mkdir()
        self.binding = {
            "source": {"adapter.py": "source-v1"},
            "schemas": {"schema.json": "schema-v1"},
            "runtime": {"version": "native-v1", "callables": [["read", True]]},
            "contract": "closed-v1",
            "inputs": [["nested/source.dra", "source-sha"]],
        }

    def record(self):
        case = self.output / "case-0"
        attempt_id = uuid4().hex
        attempt = case / "attempts" / attempt_id
        attempt.mkdir(parents=True)
        source = attempt / "unavailable.dra"
        source.write_bytes(b"original source")
        (attempt / "proof.txt").write_bytes(b"independent first and second generation")
        digest = state.sha256(source)
        key = state.case_key(self.binding, "nested/source.dra", digest)
        record = {
            "file": "nested/source.dra",
            "sha256": digest,
            "cache_key": key,
            "stage": "closed",
            "status": "passed",
            "original_unchanged": True,
            "copy_unchanged": True,
            "copied_source": "unavailable.dra",
        }
        written = state.commit(case, attempt_id, record)
        return case, attempt, written

    def test_every_required_binding_change_invalidates_resume_and_case_key(self):
        bound = state.bind(self.output, self.binding, resume=False)
        self.assertEqual(state.bind(self.output, self.binding, resume=True), bound)
        key = state.case_key(bound, "a.dra", "sha")
        for name in ("source", "schemas", "runtime", "contract", "inputs"):
            changed = self.binding | {name: "changed"}
            with self.subTest(binding=name), self.assertRaisesRegex(ValueError, "fingerprints"):
                state.bind(self.output, changed, resume=True)
            self.assertNotEqual(state.case_key(changed, "a.dra", "sha"), key)
        with self.assertRaises(ValueError):
            state.bind(self.output, self.binding, resume=False)

    def test_per_case_resume_survives_missing_aggregate_and_abandoned_attempt(self):
        case, _, row = self.record()
        abandoned = case / "attempts" / uuid4().hex
        abandoned.mkdir()
        (abandoned / "partial.txt").write_text("interrupted Native operation")
        self.assertFalse((self.output / "cases.json").exists())
        actual = state.cached(case, row["file"], row["sha256"], row["cache_key"], "closed")
        self.assertEqual(actual, row)
        self.assertIsNone(state.cached(self.output / "unfinished", "a", "sha", "key", "closed"))

    def test_corrupt_or_added_output_never_reuses_a_completed_result(self):
        case, attempt, row = self.record()
        proof = attempt / "proof.txt"
        before = proof.read_bytes()
        for mutation in ("changed", "missing", "extra"):
            with self.subTest(mutation=mutation):
                if mutation == "changed":
                    proof.write_bytes(b"different native geometry")
                elif mutation == "missing":
                    proof.unlink()
                else:
                    (attempt / "decoy.step").write_text("undeclared geometry")
                with self.assertRaisesRegex(ValueError, "evidence changed"):
                    state.cached(case, row["file"], row["sha256"], row["cache_key"], "closed")
                proof.write_bytes(before)
                (attempt / "decoy.step").unlink(missing_ok=True)

    def test_forged_roles_or_wrong_retained_copy_are_not_accepted(self):
        case, attempt, row = self.record()
        for fields in (
            {"status": "running"},
            {"status": []},
            {"original_unchanged": 1},
            {"copy_unchanged": False},
            {"evidence": {}},
            {"attempt": "../elsewhere"},
            {"copied_source": "../original.dra"},
            {"copied_source": "/original.dra"},
            {"copied_source": "missing.dra"},
            {"cache_key": "old-contract-key"},
        ):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                (case / "result.json").write_text(json.dumps(row | fields))
                state.cached(case, row["file"], row["sha256"], row["cache_key"], "closed")
        (attempt / "unavailable.dra").write_bytes(b"different source")
        # Updating all output digests cannot make a different retained input the bound fixture.
        forged = row | {"evidence": state.files(attempt)}
        (case / "result.json").write_text(json.dumps(forged))
        with self.assertRaisesRegex(ValueError, "Retained input copy"):
            state.cached(case, row["file"], row["sha256"], row["cache_key"], "closed")

    def test_source_key_covers_schema_resources_and_tools_without_bytecode_noise(self):
        repository = self.root / "repository"
        (repository / "src/native/resources").mkdir(parents=True)
        (repository / "tools").mkdir()
        schema = repository / "src/schema.schema.json"
        schema.write_text('{"version":1}')
        resource = repository / "src/native/resources/observe.il"
        resource.write_text("public API observer")
        runner = repository / "tools/runner.py"
        runner.write_text("runner contract")
        before = state.source_fingerprint(repository, ("runner.py",))
        (repository / "src/__pycache__").mkdir()
        (repository / "src/__pycache__/noise.pyc").write_bytes(b"runtime bytecode")
        self.assertEqual(state.source_fingerprint(repository, ("runner.py",)), before)
        for path in (schema, resource, runner):
            raw = path.read_bytes()
            path.write_bytes(raw + b"changed")
            self.assertNotEqual(state.source_fingerprint(repository, ("runner.py",)), before)
            path.write_bytes(raw)
        with self.assertRaises(ValueError):
            state.source_fingerprint(repository, ("../runner.py",))

    def test_terminal_outcome_cannot_be_promoted_or_relabelled_outside_evidence(self):
        case, _, row = self.record()
        for fields in (
            {"status": "refused", "code": "UNSUPPORTED"},
            {"worker_count": 1},
            {"two_generations": True},
        ):
            with (
                self.subTest(fields=fields),
                self.assertRaisesRegex(ValueError, "terminal outcome"),
            ):
                (case / "result.json").write_text(json.dumps(row | fields))
                state.cached(case, row["file"], row["sha256"], row["cache_key"], "closed")
        directory = case / "attempts" / uuid4().hex
        directory.mkdir()
        (directory / "input.dra").write_bytes(b"source")
        error = state.commit(
            case,
            directory.name,
            {
                "file": "error.dra",
                "sha256": state.sha256(directory / "input.dra"),
                "cache_key": "bound",
                "stage": "closed",
                "status": "error",
                "code": "NATIVE_TIMEOUT",
                "original_unchanged": True,
                "copy_unchanged": True,
                "copied_source": "input.dra",
            },
        )
        self.assertIsNone(state.cached(case, "error.dra", error["sha256"], "bound", "closed"))
        (case / "result.json").write_text(json.dumps(error | {"status": "refused"}))
        with self.assertRaisesRegex(ValueError, "terminal outcome"):
            state.cached(case, "error.dra", error["sha256"], "bound", "closed")

    @unittest.skipUnless(os.name == "nt", "Windows directory junction boundary")
    def test_redirected_ancestors_refuse_reads_and_writes_before_following_them(self):
        case, attempt, row = self.record()
        state.bind(self.output, self.binding, resume=False)
        alias = self.root / "redirected"
        directory_junction(alias, self.output)
        self.assertTrue(alias.is_junction())
        self.addCleanup(alias.rmdir)
        before = state.files(self.output)
        linked_case = alias / case.name
        operations = (
            lambda: state.files(alias / attempt.relative_to(self.output)),
            lambda: state.cached(
                linked_case, row["file"], row["sha256"], row["cache_key"], "closed"
            ),
            lambda: state.cached(alias / "not-created", "a", "sha", "key", "closed"),
            lambda: state.bind(alias, self.binding, resume=True),
            lambda: state.bind(alias / "new-output", self.binding, resume=False),
            lambda: state.commit(linked_case, attempt.name, row | {"status": "refused"}),
        )
        for index, operation in enumerate(operations):
            with (
                self.subTest(operation=index),
                self.assertRaisesRegex(ValueError, "traverse links"),
            ):
                operation()
        self.assertEqual(state.files(self.output), before)


if __name__ == "__main__":
    unittest.main()
