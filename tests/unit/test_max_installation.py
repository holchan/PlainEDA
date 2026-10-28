"""Keep extension code and startup registration consistent on failed updates."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.transactions import Publication, content_digest
from plaineda.native.max.installation import install
from tests.support import temporary_directory


class MaxInstallationTests(unittest.TestCase):
    def setUp(self):
        temporary = temporary_directory()
        self.root = temporary.__enter__()
        self.addCleanup(temporary.__exit__, None, None, None)
        self.destination = self.root / "extension"
        self.startup = self.root / "startup/PlainEDA.ms"
        self.state = self.root / "state"

    def create(self, replace=False):
        return install(self.destination, self.state, ROOT, replace=replace, startup=self.startup)

    def test_failed_registration_removes_only_its_new_extension(self):
        original_commit = Publication.commit

        def fail_registration(publication, validate, **kwargs):
            if publication.destination == self.startup:
                raise OSError("Startup destination is unavailable.")
            return original_commit(publication, validate, **kwargs)

        with patch.object(Publication, "commit", fail_registration), self.assertRaises(OSError):
            self.create()
        self.assertFalse(self.destination.exists())
        self.assertFalse(self.startup.exists())
        self.assertEqual(list(self.root.rglob(".plaineda-*.lock")), [])

    def test_failed_update_restores_previous_code_and_registration(self):
        self.create()
        (self.destination / "plaineda_max.py").write_bytes(b"previous installed generation")
        before = content_digest(self.destination), content_digest(self.startup)
        original_commit = Publication.commit

        def fail_registration(publication, validate, **kwargs):
            if publication.destination == self.startup:
                raise OSError("Registration failure")
            return original_commit(publication, validate, **kwargs)

        with patch.object(Publication, "commit", fail_registration), self.assertRaises(OSError):
            self.create(replace=True)
        self.assertEqual((content_digest(self.destination), content_digest(self.startup)), before)

    def test_failure_after_registration_commit_rolls_back_both_generations(self):
        self.create()
        (self.destination / "plaineda_max.py").write_bytes(b"previous installed generation")
        before = content_digest(self.destination), content_digest(self.startup)
        original_commit = Publication.commit

        def fail_after_registration(publication, validate, **kwargs):
            original_commit(publication, validate, **kwargs)
            if publication.destination == self.startup:
                raise OSError("Failure after publishing registration")

        with (
            patch.object(Publication, "commit", fail_after_registration),
            self.assertRaises(OSError),
        ):
            self.create(replace=True)
        self.assertEqual((content_digest(self.destination), content_digest(self.startup)), before)

    def test_locked_registration_prevents_any_extension_update(self):
        self.create()
        before = content_digest(self.destination)
        with Publication(self.startup, self.state, replace=True), self.assertRaises(PlainEDAError):
            self.create(replace=True)
        self.assertEqual(content_digest(self.destination), before)

    def test_registration_owned_by_another_tool_is_preserved(self):
        self.startup.parent.mkdir()
        self.startup.write_bytes(b"other tool's authored script")
        with self.assertRaises(PlainEDAError):
            self.create(replace=True)
        self.assertEqual(self.startup.read_bytes(), b"other tool's authored script")
        self.assertFalse(self.destination.exists())

    def test_concurrent_extension_edit_is_preserved_instead_of_rolled_back(self):
        self.create()
        original_commit = Publication.commit

        def concurrently_edit(publication, validate, **kwargs):
            if publication.destination == self.startup:
                (self.destination / "user.py").write_bytes(b"concurrent user edits")
                raise OSError("Registration failed")
            return original_commit(publication, validate, **kwargs)

        with (
            patch.object(Publication, "commit", concurrently_edit),
            self.assertRaises(PlainEDAError) as error,
        ):
            self.create(replace=True)
        self.assertEqual(error.exception.diagnostic.code, "ROLLBACK_CONFLICT")
        self.assertEqual((self.destination / "user.py").read_bytes(), b"concurrent user edits")

    def test_registration_conflict_still_restores_unchanged_extension(self):
        self.create()
        (self.destination / "plaineda_max.py").write_bytes(b"previous installed generation")
        before = content_digest(self.destination)
        original_commit = Publication.commit

        def concurrently_edit(publication, validate, **kwargs):
            original_commit(publication, validate, **kwargs)
            if publication.destination == self.startup:
                self.startup.write_bytes(b"concurrent startup edits")
                raise OSError("Failure after registration")

        with (
            patch.object(Publication, "commit", concurrently_edit),
            self.assertRaises(PlainEDAError),
        ):
            self.create(replace=True)
        self.assertEqual(content_digest(self.destination), before)
        self.assertEqual(self.startup.read_bytes(), b"concurrent startup edits")

    def test_external_startup_cannot_overlap_published_extension(self):
        with self.assertRaises(PlainEDAError):
            install(self.destination, self.state, ROOT, startup=self.destination / "other.ms")
        self.assertFalse(self.destination.exists())
