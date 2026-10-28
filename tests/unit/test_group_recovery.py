"""Interrupt the actual Max installer, then recover both publication participants."""

import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.recovery import GroupJournal, Journal, recover, recover_group
from plaineda.core.transactions import atomic_json, content_digest
from plaineda.native.max.installation import install
from tests.support import temporary_directory

CRASH_INSTALLER = """
import os, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]) / 'src'))
from plaineda.native.max.installation import install
import plaineda.core.publication_group as groups
import plaineda.core.transactions as transactions
root, destination, startup, state, point = (
    Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]), sys.argv[5]
)
original_journal = groups.atomic_json
def journal(path, value):
    original_journal(path, value)
    if value['phase'] == 'preparing':
        print(value['id'], flush=True)
    if point == 'group_' + value['phase']:
        os._exit(73)
groups.atomic_json = journal
original_commit = transactions.Publication.commit
def commit(publication, validate, **kwargs):
    def checkpoint(phase):
        name = 'extension' if publication.destination == destination else 'startup'
        if point == name + '_' + phase:
            os._exit(73)
    publication.checkpoint = checkpoint
    return original_commit(publication, validate, **kwargs)
transactions.Publication.commit = commit
install(destination, state, root, replace=True, startup=startup)
"""


class GroupRecoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = temporary_directory()
        self.root = temporary.__enter__()
        self.addCleanup(temporary.__exit__, None, None, None)
        self.destination = self.root / "extension"
        self.startup = self.root / "startup/PlainEDA.ms"
        self.state = self.root / "state"
        install(self.destination, self.state, ROOT, startup=self.startup)
        (self.destination / "plaineda_max.py").write_bytes(b"previous installed code")
        self.startup.write_bytes(b"-- PlainEDA managed startup\n-- previous registration\n")
        self.before = content_digest(self.destination), content_digest(self.startup)

    def crash(self, point):
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                CRASH_INSTALLER,
                str(ROOT),
                str(self.destination),
                str(self.startup),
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

    def digests(self):
        return content_digest(self.destination), content_digest(self.startup)

    def test_group_recovers_each_interruption_before_the_group_commit(self):
        for point in (
            "group_preparing",
            "group_prepared",
            "extension_previous_retained",
            "extension_committed",
            "startup_previous_retained",
            "startup_committed",
        ):
            with self.subTest(point=point):
                identity = self.crash(point)
                current = self.digests()
                reviewed = recover_group(self.state, identity)
                self.assertEqual(self.digests(), current, "Review must be read-only")
                self.assertEqual(len(reviewed.members), 2)
                result = recover_group(self.state, identity, apply=True)
                self.assertEqual(result.group.phase, "recovered")
                self.assertEqual(self.digests(), self.before)
                for member in result.members:
                    self.assertFalse(member.journal.lock.exists())
                self.assertEqual(
                    recover_group(self.state, identity, apply=True).group.phase, "recovered"
                )

    def test_committed_group_keeps_new_code_and_registration(self):
        identity = self.crash("group_committed")
        after = self.digests()
        self.assertNotEqual(after, self.before)
        self.assertEqual(recover_group(self.state, identity, apply=True).group.phase, "committed")
        self.assertEqual(self.digests(), after)

    def test_conflict_in_one_member_prevents_any_group_restoration(self):
        identity = self.crash("extension_committed")
        self.startup.write_bytes(b"new user startup edits")
        current = self.digests()
        with self.assertRaises(PlainEDAError) as error:
            recover_group(self.state, identity, apply=True)
        self.assertEqual(error.exception.diagnostic.code, "RECOVERY_CONFLICT")
        self.assertEqual(self.digests(), current)
        group = GroupJournal.load(self.state, identity)
        for member in group.members:
            self.assertTrue(Journal.load(self.state, member).lock.exists())

    def test_a_group_member_cannot_be_restored_independently(self):
        identity = self.crash("extension_committed")
        group = GroupJournal.load(self.state, identity)
        with self.assertRaises(PlainEDAError) as error:
            recover(self.state, group.members[0], apply=True)
        self.assertEqual(error.exception.diagnostic.code, "RECOVERY_GROUP_REQUIRED")
        self.assertEqual(error.exception.diagnostic.location, identity)

    def test_recovery_itself_can_be_interrupted_and_repeated(self):
        identity = self.crash("startup_committed")
        script = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import plaineda.core.recovery as recovery
original = recovery.atomic_json
def write(path, value):
    original(path, value)
    if value.get('phase') == 'rolled_back':
        os._exit(74)
recovery.atomic_json = write
recovery.recover_group(Path(sys.argv[2]), sys.argv[3], apply=True)
"""
        result = subprocess.run(
            [sys.executable, "-c", script, str(ROOT / "src"), str(self.state), identity],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(result.returncode, 74, result.stderr)
        self.assertEqual(GroupJournal.load(self.state, identity).phase, "recovering")
        self.assertEqual(recover_group(self.state, identity, apply=True).group.phase, "recovered")
        self.assertEqual(self.digests(), self.before)

    def test_group_commit_journal_failure_restores_both_previous_generations(self):
        def fail(path, value):
            if value["phase"] == "committed":
                raise OSError("Group commit cannot be recorded")
            return atomic_json(path, value)

        with (
            patch("plaineda.core.publication_group.atomic_json", fail),
            self.assertRaises(OSError),
        ):
            install(self.destination, self.state, ROOT, replace=True, startup=self.startup)
        self.assertEqual(self.digests(), self.before)


if __name__ == "__main__":
    unittest.main()
