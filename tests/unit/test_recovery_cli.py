"""Keep recovery discoverable, selected, read-only by default and machine-readable."""

import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.cli import main
from plaineda.commands.recover import pending
from plaineda.core.recovery import GroupJournal
from plaineda.core.transactions import content_digest
from tests.unit import test_group_recovery as group_tests
from tests.unit import test_recovery as recovery_tests


class RecoveryCommandTests(unittest.TestCase):
    setUp = recovery_tests.RecoveryTests.setUp
    original = recovery_tests.RecoveryTests.original
    crash = recovery_tests.RecoveryTests.crash

    def test_cli_reviews_without_mutation_then_applies_selected_operation(self):
        before = self.original()
        identity = self.crash("after_candidate_rename")
        destination = content_digest(self.target)
        for arguments in ([], [identity]):
            output = io.StringIO()
            with redirect_stdout(output):
                result = main(["recover", *arguments, "--state", str(self.state), "--json"])
            self.assertEqual(result, 0)
            data = json.loads(output.getvalue())
            self.assertEqual(len(data["operations"]), 1)
            self.assertEqual(data["operations"][0]["members"][0]["action"], "unpublish")
            self.assertEqual(content_digest(self.target), destination)
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["recover", "--apply", "--state", str(self.state), "--json"]), 1)
        self.assertEqual(json.loads(output.getvalue())["error"], "RECOVERY_SELECTION_REQUIRED")
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["recover", identity, "--apply", "--state", str(self.state)]), 0)
        self.assertIn("unpublish:", output.getvalue())
        self.assertEqual(content_digest(self.target), before)
        self.assertEqual(pending(self.state), ())

    def test_cli_reports_a_live_writer_and_does_not_clear_its_lock(self):
        from plaineda.core.transactions import Publication

        with Publication(self.target, self.state) as publication:
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(main(["recover", "--state", str(self.state), "--json"]), 0)
            record = json.loads(output.getvalue())["operations"][0]
            self.assertEqual(record["error"], "DESTINATION_LOCKED")
            self.assertTrue(publication.writer.owns())

    def test_bad_journal_does_not_hide_other_pending_operations(self):
        identity = self.crash("validated")
        import uuid

        malformed = self.state / "transactions" / str(uuid.uuid4()) / "journal.json"
        malformed.parent.mkdir()
        malformed.write_bytes(b"{bad json}")
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["recover", "--state", str(self.state), "--json"]), 0)
        records = json.loads(output.getvalue())["operations"]
        self.assertEqual(len(records), 2)
        good = next(record for record in records if record["id"] == identity)
        self.assertEqual(good["members"][0]["action"], "abort")
        bad = next(record for record in records if record["id"] == malformed.parent.name)
        self.assertEqual(bad["error"], "RECOVERY_INVALID")


class GroupRecoveryCommandTests(unittest.TestCase):
    setUp = group_tests.GroupRecoveryTests.setUp
    crash = group_tests.GroupRecoveryTests.crash
    digests = group_tests.GroupRecoveryTests.digests

    def test_member_selection_reviews_and_recovers_the_entire_group(self):
        identity = self.crash("extension_committed")
        group = GroupJournal.load(self.state, identity)
        self.assertEqual(pending(self.state), (identity,), "Completed history stays out of view")
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(
                main(
                    [
                        "recover",
                        group.members[0],
                        "--state",
                        str(self.state),
                        "--apply",
                        "--json",
                    ]
                ),
                0,
            )
        record = json.loads(output.getvalue())["operations"][0]
        self.assertEqual(record["id"], identity)
        self.assertEqual(len(record["members"]), 2)
        self.assertEqual(self.digests(), self.before)
        self.assertEqual(pending(self.state), ())
