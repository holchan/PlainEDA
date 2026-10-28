"""Kill actual writers between publication steps; recover only unchanged generations."""

import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.recovery import Journal, recover
from plaineda.core.transactions import Publication, content_digest
from plaineda.core.writer_lock import Owner, WriterLock
from tests.support import temporary_directory

CRASH_WRITER = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from plaineda.core.transactions import Publication
import plaineda.core.transactions as transactions
destination, state, point = Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]
def checkpoint(phase):
    if phase == 'prepared':
        print(publication.identity, flush=True)
    if phase == point:
        os._exit(73)
original = transactions.os.replace
def rename(source, target):
    original(source, target)
    if ((point == 'after_previous_rename' and Path(target) == publication.backup)
        or (point == 'after_candidate_rename' and Path(source) == publication.staged)
        or (point == 'after_rollback_rename' and Path(target) == publication.staged)):
        os._exit(73)
transactions.os.replace = rename
publication = Publication(destination, state, replace=True, checkpoint=checkpoint)
with publication:
    publication.staged.mkdir()
    (publication.staged / 'data').write_bytes(b'candidate')
    publication.commit(lambda _: None)
    if point == 'after_rollback_rename':
        publication.rollback()
"""


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = temporary_directory()
        self.root = temporary.__enter__()
        self.addCleanup(temporary.__exit__, None, None, None)
        self.target = self.root / "design"
        self.state = self.root / "state"

    def original(self):
        self.target.mkdir()
        (self.target / "data").write_bytes(b"unextracted user edits")
        return content_digest(self.target)

    def crash(self, point):
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                CRASH_WRITER,
                str(ROOT / "src"),
                str(self.target),
                str(self.state),
                point,
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(result.returncode, 73, result.stderr)
        return result.stdout.strip()

    def test_crashed_update_restores_original_at_each_rename_boundary(self):
        for point in (
            "prepared",
            "staging",
            "validated",
            "publishing",
            "after_previous_rename",
            "previous_retained",
            "after_candidate_rename",
            "after_rollback_rename",
        ):
            with self.subTest(point=point):
                self.target = self.root / point
                before = self.original()
                identity = self.crash(point)
                journal = Journal.load(self.state, identity)
                destination_before = content_digest(self.target)
                reviewed = recover(self.state, identity)
                self.assertEqual(content_digest(self.target), destination_before)
                if point != "prepared":
                    self.assertTrue(journal.lock.exists(), "Review retains recovery ownership")
                self.assertNotEqual(reviewed.action, "conflict")
                result = recover(self.state, identity, apply=True)
                self.assertIn(result.journal.phase, {"aborted", "rolled_back"})
                self.assertEqual(content_digest(self.target), before)
                self.assertFalse(journal.lock.exists())
                if point not in {"prepared", "staging"}:
                    self.assertEqual((journal.candidate / "data").read_bytes(), b"candidate")
                self.assertEqual(recover(self.state, identity, apply=True).action, "release")

    def test_transaction_uuid_remains_in_its_journal_domain(self):
        identity = self.crash("validated")
        journal_path = self.state / "transactions" / identity / "journal.json"
        document = json.loads(journal_path.read_text(encoding="utf-8"))
        self.assertEqual(document["id"], identity)
        self.assertEqual(str(UUID(document["id"])), identity)
        self.assertEqual(Journal.load(self.state, identity).directory.name, identity)

    def test_new_destination_returns_to_absent_and_retains_candidate(self):
        identity = self.crash("after_candidate_rename")
        result = recover(self.state, identity, apply=True)
        self.assertFalse(self.target.exists())
        self.assertEqual((result.journal.candidate / "data").read_bytes(), b"candidate")

    def test_committed_result_is_kept_even_when_edited_after_the_crash(self):
        identity = self.crash("committed")
        (self.target / "data").write_bytes(b"new user edits")
        result = recover(self.state, identity, apply=True)
        self.assertEqual(result.action, "release")
        self.assertEqual((self.target / "data").read_bytes(), b"new user edits")
        self.assertEqual(result.journal.phase, "committed")

    def test_concurrent_destination_or_previous_edit_is_never_overwritten(self):
        for location in ("destination", "previous"):
            with self.subTest(location=location):
                self.target = self.root / location
                self.original()
                identity = self.crash("after_candidate_rename")
                journal = Journal.load(self.state, identity)
                changed = self.target if location == "destination" else journal.previous
                (changed / "data").write_bytes(b"concurrent user edits")
                before = content_digest(self.target), content_digest(journal.previous)
                with self.assertRaises(PlainEDAError) as error:
                    recover(self.state, identity, apply=True)
                self.assertEqual(error.exception.diagnostic.code, "RECOVERY_CONFLICT")
                self.assertEqual(
                    (content_digest(self.target), content_digest(journal.previous)), before
                )
                self.assertTrue(journal.lock.exists())

    def test_review_rechecks_content_before_applying(self):
        self.original()
        identity = self.crash("after_candidate_rename")
        from plaineda.core.recovery import Recovery, plan

        recovery = Recovery(Journal.load(self.state, identity))
        recovery.acquire()
        try:
            reviewed = plan(recovery.journal)
            (self.target / "data").write_bytes(b"edit made after review")
            with self.assertRaises(PlainEDAError) as error:
                recovery.apply(reviewed)
            self.assertEqual(error.exception.diagnostic.code, "RECOVERY_CHANGED")
            self.assertEqual((self.target / "data").read_bytes(), b"edit made after review")
        finally:
            recovery.close()

    def test_live_writer_cannot_be_recovered_or_entered_from_another_state(self):
        with Publication(self.target, self.state) as publication:
            for action in (
                lambda: recover(self.state, publication.identity, apply=True),
                lambda: Publication(self.target, self.root / "other-state").__enter__(),
            ):
                with self.assertRaises(PlainEDAError) as error:
                    action()
                self.assertEqual(error.exception.diagnostic.code, "DESTINATION_LOCKED")
            self.assertTrue(publication.writer.owns())

    def test_kernel_ownership_blocks_a_different_process_and_releases_on_death(self):
        script = CRASH_WRITER.replace("os._exit(73)", "sys.stdin.readline(); os._exit(73)")
        process = subprocess.Popen(
            [
                sys.executable,
                "-c",
                script,
                str(ROOT / "src"),
                str(self.target),
                str(self.state),
                "validated",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            identity = process.stdout.readline().strip()
            self.assertTrue(identity)
            for action in (
                lambda: recover(self.state, identity, apply=True),
                lambda: Publication(self.target, self.root / "second-state").__enter__(),
            ):
                with self.assertRaises(PlainEDAError) as error:
                    action()
                self.assertEqual(error.exception.diagnostic.code, "DESTINATION_LOCKED")
            process.communicate(input="\n", timeout=15)
            self.assertEqual(process.returncode, 73)
            self.assertEqual(recover(self.state, identity, apply=True).journal.phase, "aborted")
        finally:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=15)

    def test_recovery_requires_the_exact_nonce_not_a_reused_pid(self):
        identity = self.crash("validated")
        journal = Journal.load(self.state, identity)
        changed = journal.owner.document()
        changed["process"] = str(uuid4())
        journal.lock.write_text(json.dumps(changed) + "\n", encoding="utf-8")
        with self.assertRaises(PlainEDAError) as error:
            recover(self.state, identity, apply=True)
        self.assertEqual(error.exception.diagnostic.code, "RECOVERY_OWNER_MISMATCH")
        self.assertTrue(journal.lock.exists())

    def test_legacy_or_malformed_journal_has_no_automatic_recovery(self):
        identity = self.crash("validated")
        journal = Journal.load(self.state, identity)
        path = journal.directory / "journal.json"
        data = json.loads(path.read_text())
        data["schema"] = "plaineda/transaction/1"
        path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(PlainEDAError) as error:
            recover(self.state, identity, apply=True)
        self.assertEqual(error.exception.diagnostic.code, "RECOVERY_VERSION")
        with self.assertRaises(ValueError):
            recover(self.state, "../outside", apply=True)
        self.assertTrue(journal.lock.exists())

    def test_lock_creation_failure_releases_the_destination_lease(self):
        path = self.root / "lock"
        with (
            patch("plaineda.core.writer_lock.os.write", side_effect=OSError("failure")),
            self.assertRaises(OSError),
        ):
            WriterLock.create(path, str(uuid4()), self.target)
        writer = WriterLock.create(path, str(uuid4()), self.target)
        writer.release()
        self.assertFalse(path.exists())

    def test_owner_roundtrip_is_strict(self):
        owner = Owner.current(str(uuid4()))
        self.assertEqual(Owner.read(owner.document()), owner)
        for field, value in (("pid", True), ("process", "pid-reused"), ("created", "2026-10-10")):
            data = owner.document()
            data[field] = value
            with self.assertRaises(ValueError):
                Owner.read(data)


if __name__ == "__main__":
    unittest.main()
