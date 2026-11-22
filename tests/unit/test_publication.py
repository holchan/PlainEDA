"""Exercise failures and concurrent changes around publication, not just the happy path."""

import json
import os
import shutil
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core import transactions as transaction_module
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.publication_group import PublicationGroup
from plaineda.core.transactions import Publication, atomic_json, content_digest, copy_package
from plaineda.core.writer_lock import WriterLock
from tests.support import directory_junction, temporary_directory


class PublicationTests(unittest.TestCase):
    def setUp(self):
        temporary = temporary_directory()
        self.root = temporary.__enter__()
        self.addCleanup(temporary.__exit__, None, None, None)
        self.target = self.root / "design"
        self.state = self.root / ".plaineda"

    def original(self):
        self.target.mkdir()
        (self.target / "authored.brd").write_bytes(b"unextracted user edits")
        return content_digest(self.target)

    def candidate(self, transaction):
        transaction.staged.mkdir()
        (transaction.staged / "new.toml").write_text('name = "new"\n', encoding="utf-8")

    def test_atomic_json_does_not_write_through_legacy_fixed_temporary_hardlink(self):
        sentinel = self.root / "sentinel.bin"
        sentinel.write_bytes(b"preserve this unrelated file")
        original = sentinel.read_bytes()
        journal = self.root / "journal.json"
        legacy_temporary = journal.with_name(journal.name + ".new")
        os.link(sentinel, legacy_temporary)

        atomic_json(journal, {"phase": "prepared"})

        self.assertEqual(sentinel.read_bytes(), original)
        self.assertTrue(os.path.samefile(legacy_temporary, sentinel))
        self.assertEqual(
            journal.read_text(encoding="utf-8"),
            '{\n  "phase": "prepared"\n}\n',
        )
        self.assertEqual(list(self.root.glob("journal.json.*.new")), [])

    def test_atomic_json_exclusive_temporary_collision_preserves_existing_hardlink(self):
        sentinel = self.root / "sentinel.bin"
        sentinel.write_bytes(b"preserve this unrelated file")
        original = sentinel.read_bytes()
        journal = self.root / "journal.json"
        temporary_identity = UUID(int=1234)
        candidate = journal.with_name(f"{journal.name}.{temporary_identity.hex}.new")
        os.link(sentinel, candidate)

        with (
            patch("plaineda.core.transactions.uuid4", return_value=temporary_identity),
            self.assertRaises(FileExistsError),
        ):
            atomic_json(journal, {"phase": "prepared"})

        self.assertEqual(sentinel.read_bytes(), original)
        self.assertTrue(os.path.samefile(candidate, sentinel))
        self.assertFalse(journal.exists())

    def test_atomic_json_cleans_its_private_temporary_when_serialization_fails(self):
        journal = self.root / "journal.json"
        journal.write_bytes(b"previous journal")

        with self.assertRaises(TypeError):
            atomic_json(journal, {"invalid": object()})

        self.assertEqual(journal.read_bytes(), b"previous journal")
        self.assertEqual(list(self.root.glob("journal.json.*.new")), [])

    def test_ancestor_publication_refuses_nested_live_writer_before_creating_state(self):
        parent = self.root / "output"
        child = parent / "child"
        child.mkdir(parents=True)
        authored = child / "old.bin"
        authored.write_bytes(b"child-generation-one")
        original = authored.read_bytes()
        parent_transaction = Publication(parent, self.state, replace=True)

        with Publication(child, self.state, replace=True) as child_transaction:
            with self.assertRaises(PlainEDAError) as caught:
                parent_transaction.__enter__()

            self.assertEqual(caught.exception.diagnostic.code, "DESTINATION_LOCKED")
            self.assertTrue(child_transaction.writer.owns())
            self.assertEqual(authored.read_bytes(), original)
            self.assertFalse(parent_transaction.directory.exists())
            self.assertFalse(parent_transaction.lock.exists())

        self.assertFalse(child_transaction.lock.exists())
        self.assertEqual(authored.read_bytes(), original)

    def test_failed_prepared_journal_write_removes_only_empty_transaction_directory(self):
        destination = self.root / "new-output"
        transaction = Publication(destination, self.state)

        with (
            patch("plaineda.core.transactions.atomic_json", side_effect=OSError("injected")),
            self.assertRaises(OSError),
        ):
            transaction.__enter__()

        self.assertFalse(transaction.directory.exists())
        self.assertFalse(transaction.lock.exists())

    def test_transaction_directory_collision_preserves_preexisting_contents(self):
        transaction = Publication(self.root / "new-output", self.state)
        transaction.directory.mkdir(parents=True)
        marker = transaction.directory / "authored.marker"
        marker.write_bytes(b"preserve pre-existing state")

        with self.assertRaises(FileExistsError):
            transaction.__enter__()

        self.assertEqual(marker.read_bytes(), b"preserve pre-existing state")
        self.assertFalse(transaction.lock.exists())

    def test_transaction_state_parent_retargeted_before_creation_is_rejected(self):
        state_transactions = self.state / "transactions"
        state_transactions.mkdir(parents=True)
        protected = self.root / "protected-state"
        protected.mkdir()
        sentinel = protected / "sentinel"
        sentinel.write_bytes(b"preserve protected state")
        retired = self.state / "retired-transactions"
        transaction = Publication(self.root / "new-output", self.state)
        capture = transaction_module._state_path_bindings

        def capture_then_retarget(path):
            bindings = capture(path)
            state_transactions.rename(retired)
            directory_junction(state_transactions, protected)
            return bindings

        try:
            with (
                patch(
                    "plaineda.core.transactions._state_path_bindings",
                    side_effect=capture_then_retarget,
                ),
                self.assertRaises(PlainEDAError) as caught,
            ):
                transaction.__enter__()

            self.assertEqual(caught.exception.diagnostic.code, "STATE_CHANGED")
            self.assertEqual({path.name for path in protected.iterdir()}, {"sentinel"})
            self.assertFalse(transaction.directory.exists())
            self.assertFalse(transaction.lock.exists())
        finally:
            if state_transactions.is_junction():
                state_transactions.rmdir()
            elif state_transactions.is_symlink():
                state_transactions.unlink()
            if retired.exists():
                shutil.rmtree(retired)

    def test_transaction_state_directory_retargeted_to_junction_is_rejected(self):
        protected = self.root / "protected-state"
        protected.mkdir()
        sentinel = protected / "sentinel"
        sentinel.write_bytes(b"preserve protected state")
        transaction = Publication(self.root / "new-output", self.state)
        retired = transaction.directory.with_name("retired")

        def replace_transaction_directory(phase: str) -> None:
            if phase == "prepared":
                transaction.directory.rename(retired)
                directory_junction(transaction.directory, protected)

        transaction.checkpoint = replace_transaction_directory
        try:
            with self.assertRaises(PlainEDAError) as caught:
                transaction.__enter__()

            self.assertEqual(caught.exception.diagnostic.code, "STATE_CHANGED")
            self.assertEqual(sentinel.read_bytes(), b"preserve protected state")
            self.assertEqual({path.name for path in protected.iterdir()}, {"sentinel"})
            self.assertFalse(transaction.lock.exists())
        finally:
            if transaction.writer is not None:
                transaction.writer.release()
                transaction.writer = None
            if transaction.directory.is_junction():
                transaction.directory.rmdir()
            elif transaction.directory.is_symlink():
                transaction.directory.unlink()
            if retired.exists():
                shutil.rmtree(retired)

    def test_transaction_state_directory_recreated_at_same_path_is_rejected(self):
        transaction = Publication(self.root / "new-output", self.state)
        retired = transaction.directory.with_name("retired")

        def replace_transaction_directory(phase: str) -> None:
            if phase == "prepared":
                transaction.directory.rename(retired)
                transaction.directory.mkdir()

        transaction.checkpoint = replace_transaction_directory
        try:
            with self.assertRaises(PlainEDAError) as caught:
                transaction.__enter__()

            self.assertEqual(caught.exception.diagnostic.code, "STATE_CHANGED")
            self.assertEqual(tuple(transaction.directory.iterdir()), ())
            self.assertTrue((retired / "journal.json").is_file())
            self.assertFalse(transaction.lock.exists())
        finally:
            if transaction.writer is not None:
                transaction.writer.release()
                transaction.writer = None
            if transaction.directory.is_junction():
                transaction.directory.rmdir()
            elif transaction.directory.is_symlink():
                transaction.directory.unlink()
            elif transaction.directory.exists():
                shutil.rmtree(transaction.directory)
            if retired.exists():
                shutil.rmtree(retired)

    def test_existing_destination_requires_explicit_update(self):
        before = self.original()
        with self.assertRaises(PlainEDAError), Publication(self.target, self.state):
            self.fail("must not enter")
        self.assertEqual(content_digest(self.target), before)
        self.assertEqual(list(self.target.parent.glob(".plaineda-*.lock")), [])

    def test_group_post_publish_failure_restores_all_existing_and_new_members(self):
        existing = self.root / "existing.toml"
        created = self.root / "created.toml"
        existing.write_bytes(b"previous")
        publications = (
            Publication(existing, self.state, replace=True),
            Publication(created, self.state),
        )

        def verify_published():
            self.assertEqual(existing.read_bytes(), b"candidate")
            self.assertEqual(created.read_bytes(), b"new")
            raise ValueError("semantic mismatch")

        with self.assertRaises(ValueError), PublicationGroup(publications) as group:
            publications[0].staged.write_bytes(b"candidate")
            publications[1].staged.write_bytes(b"new")
            group.commit(verify_published)
        self.assertEqual(existing.read_bytes(), b"previous")
        self.assertFalse(created.exists())
        self.assertTrue(all(member.staged.exists() for member in publications))
        self.assertTrue(all(not member.lock.exists() for member in publications))

    def test_group_post_publish_failure_restores_members_even_without_retention(self):
        f1 = self.root / "item1.toml"
        f2 = self.root / "item2.toml"
        f1.write_bytes(b"previous1")
        f2.write_bytes(b"previous2")
        publications = (
            Publication(f1, self.state, replace=True, keep_previous=False),
            Publication(f2, self.state, replace=True, keep_previous=False),
        )

        def verify_fail():
            raise ValueError("semantic check failed")

        with self.assertRaises(ValueError), PublicationGroup(publications) as group:
            publications[0].staged.write_bytes(b"new1")
            publications[1].staged.write_bytes(b"new2")
            group.commit(verify_fail)
        self.assertEqual(f1.read_bytes(), b"previous1")
        self.assertEqual(f2.read_bytes(), b"previous2")

    def test_group_rejects_equal_or_nested_destinations_before_creating_state(self):
        parent = self.root / "output"
        child = parent / "child"
        cases = (
            ("equal", (parent, parent)),
            ("parent-first", (parent, child)),
            ("child-first", (child, parent)),
        )

        for label, destinations in cases:
            with self.subTest(label=label):
                publications = tuple(
                    Publication(destination, self.state) for destination in destinations
                )

                with self.assertRaisesRegex(ValueError, "destinations overlap"):
                    PublicationGroup(publications)

                self.assertFalse(self.state.exists())
                self.assertFalse(parent.exists())
                self.assertTrue(all(not member.lock.exists() for member in publications))

    def test_failed_validation_preserves_authored_work(self):
        before = self.original()
        with (
            self.assertRaises(ValueError),
            Publication(self.target, self.state, replace=True) as transaction,
        ):
            self.candidate(transaction)
            transaction.commit(lambda _: (_ for _ in ()).throw(ValueError("invalid")))
        self.assertEqual(content_digest(self.target), before)
        self.assertTrue(transaction.staged.exists())
        self.assertFalse(transaction.lock.exists())

    def test_input_change_refuses_publication(self):
        source = self.root / "source.toml"
        source.write_bytes(b"original")
        with (
            self.assertRaises(PlainEDAError),
            Publication(
                self.target, self.state, inputs=((source, content_digest(source)),)
            ) as transaction,
        ):
            self.candidate(transaction)
            source.write_bytes(b"concurrent change")
            transaction.commit(lambda _: None)
        self.assertFalse(self.target.exists())

    def test_input_change_during_rename_restores_previous_output_and_keeps_candidate(self):
        source = self.root / "source.toml"
        source.write_bytes(b"original")
        before = self.original()

        def editor(phase):
            if phase == "publishing":
                source.write_bytes(b"concurrent edit")

        with (
            self.assertRaises(PlainEDAError) as caught,
            Publication(
                self.target,
                self.state,
                replace=True,
                inputs=((source, content_digest(source)),),
                checkpoint=editor,
            ) as transaction,
        ):
            self.candidate(transaction)
            transaction.commit(lambda _: None)
        self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
        self.assertEqual(content_digest(self.target), before)
        self.assertTrue(transaction.staged.exists())
        self.assertEqual(source.read_bytes(), b"concurrent edit")

    def test_group_can_replace_multiple_inputs_and_checks_late_external_edits(self):
        for late_edit in (False, True):
            with self.subTest(late_edit=late_edit), temporary_directory() as root:
                first, second, external = (
                    root / name for name in ("a.toml", "b.toml", "base.toml")
                )
                for path in (first, second, external):
                    path.write_bytes(b"old")
                guarded = tuple((path, content_digest(path)) for path in (first, second, external))
                members = tuple(
                    Publication(path, root / "state", replace=True, inputs=guarded)
                    for path in (first, second)
                )

                def committed(late_edit=late_edit, external=external):
                    if late_edit:
                        external.write_bytes(b"new external")

                try:
                    with PublicationGroup(members) as group:
                        for member in members:
                            member.staged.write_bytes(b"new")
                        group.commit(committed)
                except PlainEDAError as exc:
                    self.assertTrue(late_edit)
                    self.assertEqual(exc.diagnostic.code, "INPUT_CHANGED")
                else:
                    self.assertFalse(late_edit)
                self.assertEqual(first.read_bytes(), b"old" if late_edit else b"new")
                self.assertEqual(second.read_bytes(), b"old" if late_edit else b"new")

    def test_destination_change_is_preserved(self):
        self.original()
        with (
            self.assertRaises(PlainEDAError),
            Publication(self.target, self.state, replace=True) as transaction,
        ):
            self.candidate(transaction)
            (self.target / "authored.brd").write_bytes(b"new user edits")
            transaction.commit(lambda _: None)
        self.assertEqual((self.target / "authored.brd").read_bytes(), b"new user edits")

    def test_destination_parent_retargeted_to_junction_is_rejected(self):
        with temporary_directory() as root:
            destination_parent = root / "destination-parent"
            alternate_parent = root / "alternate-parent"
            retired_parent = root / "retired-destination-parent"
            state = root / ".plaineda"
            destination_parent.mkdir()
            alternate_parent.mkdir()
            destination = destination_parent / "design"

            original_create = WriterLock.create

            def retarget_before_lock(path, transaction, locked_destination, *, lease, owner):
                destination_parent.rename(retired_parent)
                try:
                    directory_junction(destination_parent, alternate_parent)
                except OSError as exc:
                    retired_parent.rename(destination_parent)
                    self.skipTest(f"Creating a directory junction is unavailable: {exc}")
                return original_create(
                    path, transaction, locked_destination, lease=lease, owner=owner
                )

            try:
                try:
                    with (
                        patch(
                            "plaineda.core.transactions.WriterLock.create",
                            side_effect=retarget_before_lock,
                        ),
                        Publication(destination, state) as transaction,
                    ):
                        self.candidate(transaction)
                        transaction.commit(lambda _: None)
                except PlainEDAError as caught:
                    self.assertEqual(caught.diagnostic.code, "DESTINATION_CHANGED")
                else:
                    redirected = alternate_parent / "design" / "new.toml"
                    self.fail(
                        "publication passed through the retargeted parent; "
                        f"alternate output exists={redirected.exists()}"
                    )
                self.assertFalse((alternate_parent / "design").exists())
                self.assertEqual(tuple(alternate_parent.glob(".plaineda-*.lock")), ())
            finally:
                if destination_parent.is_junction():
                    destination_parent.rmdir()
                if retired_parent.exists() and not destination_parent.exists():
                    retired_parent.rename(destination_parent)

    def test_new_destination_parent_is_bound_after_lock_setup(self):
        with temporary_directory() as root:
            destination = root / "new-parent" / "nested" / "design"
            publication = Publication(destination, root / ".plaineda")
            with publication:
                first_alias, _, identity = publication.destination_bindings[0]
                stat = first_alias.stat()
                self.assertEqual(identity, (stat.st_dev, stat.st_ino))
                self.candidate(publication)
                publication.commit(lambda _: None)

    def test_replace_refuses_changed_binding_after_previous_retained(self):
        with temporary_directory() as root:
            destination_parent = root / "destination-parent"
            state = root / ".plaineda"
            destination_parent.mkdir()
            destination = destination_parent / "design"
            destination.mkdir()
            (destination / "authored.brd").write_bytes(b"original generation")
            original = content_digest(destination)

            publication = None

            def invalidate_binding_after_previous(phase):
                nonlocal publication
                if phase == "previous_retained":
                    assert publication is not None
                    bindings = list(publication.destination_bindings)
                    alias, resolved, identity = bindings[0]
                    bindings[0] = (alias, resolved + ".changed", identity)
                    publication.destination_bindings = tuple(bindings)

            publication = Publication(
                destination,
                state,
                replace=True,
                checkpoint=invalidate_binding_after_previous,
            )
            with self.assertRaises(PlainEDAError) as caught, publication:
                self.candidate(publication)
                publication.commit(lambda _: None)
            self.assertEqual(caught.exception.diagnostic.code, "DESTINATION_CHANGED")
            self.assertEqual(content_digest(publication.backup), original)
            self.assertNotEqual(content_digest(publication.staged), "absent")
            journal_path = publication.directory / "journal.json"
            journal = json.loads(journal_path.read_text(encoding="utf-8"))
            self.assertEqual(journal["phase"], "rollback_conflict")

    def test_group_rollback_refuses_changed_member_binding(self):
        with temporary_directory() as root:
            destination_parent = root / "destination-parent"
            state = root / ".plaineda"
            destination_parent.mkdir()
            destination = destination_parent / "design"
            destination.mkdir()
            (destination / "authored.brd").write_bytes(b"original generation")
            original = content_digest(destination)
            publication = Publication(destination, state, replace=True)
            group = PublicationGroup((publication,))

            def invalidate_binding_after_publication():
                bindings = list(publication.destination_bindings)
                alias, resolved, identity = bindings[0]
                bindings[0] = (alias, resolved + ".changed", identity)
                publication.destination_bindings = tuple(bindings)
                raise RuntimeError("injected failure after member publication")

            with self.assertRaises(PlainEDAError) as caught, group:
                self.candidate(publication)
                group.commit(invalidate_binding_after_publication)
            self.assertEqual(caught.exception.diagnostic.code, "DESTINATION_CHANGED")
            self.assertEqual(content_digest(publication.backup), original)
            self.assertNotEqual(content_digest(destination), original)
            group_record = json.loads(group.path.read_text(encoding="utf-8"))
            self.assertEqual(group_record["phase"], "conflict")

    def test_group_does_not_commit_after_member_binding_changes_in_validation(self):
        with temporary_directory() as root:
            state = root / ".plaineda"
            destinations = (root / "first", root / "second")
            publications = tuple(
                Publication(destination, state, replace=True) for destination in destinations
            )
            originals: list[str] = []
            for destination in destinations:
                destination.mkdir()
                (destination / "authored.brd").write_bytes(f"original {destination.name}".encode())
                originals.append(content_digest(destination))
            group = PublicationGroup(publications)

            def invalidate_first_binding():
                bindings = list(publications[0].destination_bindings)
                alias, resolved, identity = bindings[0]
                bindings[0] = (alias, resolved + ".changed", identity)
                publications[0].destination_bindings = tuple(bindings)

            with self.assertRaises(PlainEDAError) as caught, group:
                for publication in publications:
                    self.candidate(publication)
                group.commit(invalidate_first_binding)
            self.assertEqual(caught.exception.diagnostic.code, "DESTINATION_CHANGED")
            self.assertEqual(content_digest(publications[0].backup), originals[0])
            self.assertNotEqual(content_digest(destinations[0]), originals[0])
            self.assertEqual(content_digest(destinations[1]), originals[1])
            group_record = json.loads(group.path.read_text(encoding="utf-8"))
            self.assertEqual(group_record["phase"], "conflict")

    def test_only_one_writer_can_own_a_destination(self):
        with Publication(self.target, self.state) as first:
            with self.assertRaises(PlainEDAError), Publication(self.target, self.state):
                self.fail("second writer must not enter")
            self.assertTrue(first.lock.exists())

    def test_exception_after_retaining_previous_restores_original_for_both_keep_modes(self):
        for keep_previous in (False, True):
            with self.subTest(keep_previous=keep_previous):
                self.target = self.root / f"design-{keep_previous}"
                before = self.original()

                def fail(phase):
                    if phase == "previous_retained":
                        raise RuntimeError("injected failure")

                with (
                    self.assertRaises(RuntimeError),
                    Publication(
                        self.target,
                        self.state,
                        replace=True,
                        keep_previous=keep_previous,
                        checkpoint=fail,
                    ) as transaction,
                ):
                    self.candidate(transaction)
                    transaction.commit(lambda _: None)
                self.assertEqual(content_digest(self.target), before)
                self.assertFalse(transaction.lock.exists())

    def test_success_retains_previous_generation_for_recovery(self):
        before = self.original()
        with Publication(self.target, self.state, replace=True) as transaction:
            self.candidate(transaction)
            expected = content_digest(transaction.staged)
            transaction.commit(lambda _: None)
        self.assertEqual(content_digest(self.target), expected)
        self.assertEqual(content_digest(transaction.backup), before)
        self.assertFalse(transaction.lock.exists())

    def test_success_discards_previous_only_after_durable_commit_when_requested(self):
        self.original()
        with Publication(self.target, self.state, replace=True, keep_previous=False) as transaction:
            self.candidate(transaction)
            expected = content_digest(transaction.staged)
            transaction.commit(lambda _: None)
        self.assertEqual(content_digest(self.target), expected)
        self.assertEqual(content_digest(transaction.backup), "absent")
        self.assertFalse(transaction.lock.exists())

    def test_previous_cleanup_failure_reports_that_new_generation_is_already_committed(self):
        before = self.original()
        real_rmtree = shutil.rmtree

        def fail_cleanup(path, *args, **kwargs):
            if Path(path).name == "previous":
                raise OSError("injected cleanup failure")
            return real_rmtree(path, *args, **kwargs)

        with (
            patch("plaineda.core.transactions.shutil.rmtree", fail_cleanup),
            self.assertRaises(PlainEDAError) as caught,
            Publication(self.target, self.state, replace=True, keep_previous=False) as transaction,
        ):
            self.candidate(transaction)
            expected = content_digest(transaction.staged)
            transaction.commit(lambda _: None)

        self.assertEqual(caught.exception.diagnostic.code, "POST_COMMIT_PREVIOUS_CLEANUP_FAILED")
        self.assertEqual(content_digest(self.target), expected)
        self.assertEqual(content_digest(transaction.backup), before)
        self.assertEqual(transaction.phase, "committed")
        self.assertFalse(transaction.lock.exists())

    def test_commit_journal_failure_restores_previous_and_retains_candidate(self):
        before = self.original()

        def fail(path, value):
            if value["phase"] == "committed":
                raise OSError("Cannot persist commit outcome")
            return atomic_json(path, value)

        with (
            patch("plaineda.core.transactions.atomic_json", fail),
            self.assertRaises(OSError),
            Publication(self.target, self.state, replace=True) as transaction,
        ):
            self.candidate(transaction)
            transaction.commit(lambda _: None)
        self.assertEqual(content_digest(self.target), before)
        self.assertTrue(transaction.staged.exists())
        self.assertEqual(transaction.phase, "aborted")

    def test_failed_abort_journal_retains_recoverable_ownership(self):
        before = self.original()

        def fail(path, value):
            if value["phase"] in {"committed", "aborted", "rolled_back"}:
                raise OSError("Journal write unavailable")
            return atomic_json(path, value)

        with (
            patch("plaineda.core.transactions.atomic_json", fail),
            self.assertRaises(OSError),
            Publication(self.target, self.state, replace=True) as transaction,
        ):
            self.candidate(transaction)
            transaction.commit(lambda _: None)
        self.assertEqual(content_digest(self.target), before)
        self.assertTrue(transaction.lock.exists())
        from plaineda.core.recovery import recover

        recover(self.state, transaction.identity, apply=True)
        self.assertFalse(transaction.lock.exists())

    def test_state_cannot_live_inside_published_directory(self):
        self.original()
        with (
            self.assertRaises(PlainEDAError),
            Publication(self.target, self.target / ".plaineda", replace=True),
        ):
            self.fail("overlap must fail")

    def test_copy_refuses_symlinks_without_reading_the_target(self):
        self.original()
        link = self.target / "link"
        try:
            link.symlink_to(self.root / "outside")
        except OSError:
            self.skipTest("Creating symlinks requires Windows Developer Mode or elevation.")
        with self.assertRaises(PlainEDAError):
            copy_package(self.target, self.root / "candidate")

    def test_copy_package_refuses_a_source_changed_and_restored_during_copy(self):
        initial = self.original()
        source_file = self.target / "authored.brd"
        original_bytes = source_file.read_bytes()
        real_copytree = shutil.copytree

        def transient_change(source, target, **kwargs):
            source_file.write_bytes(b"transient source generation")
            try:
                return real_copytree(source, target, **kwargs)
            finally:
                source_file.write_bytes(original_bytes)

        with (
            patch("plaineda.core.transactions.shutil.copytree", side_effect=transient_change),
            self.assertRaises(PlainEDAError) as caught,
            Publication(
                self.target, self.state, replace=True, inputs=((self.target, initial),)
            ) as transaction,
        ):
            copy_package(self.target, transaction.staged)
            transaction.commit(lambda _: None)

        self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
        self.assertEqual(transaction.phase, "aborted")
        self.assertEqual(content_digest(self.target), initial)
        self.assertEqual(source_file.read_bytes(), original_bytes)
        self.assertEqual(
            (transaction.staged / "authored.brd").read_bytes(), b"transient source generation"
        )


if __name__ == "__main__":
    unittest.main()
