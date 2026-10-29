"""Retained storage reports count each run and committed publication output."""

import contextlib
import io
import json
import os
import sys
import unittest
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import disk_benchmark

from plaineda.core.transactions import Publication
from tests.support import directory_junction, temporary_directory


def publish(run_root: Path, destination: str, content: bytes):
    publication = Publication(
        run_root / destination,
        run_root / "state",
    )
    with publication:
        publication.staged.mkdir(parents=True)
        (publication.staged / "payload.bin").write_bytes(content)
        publication.commit(lambda _: None)
    return disk_benchmark.transaction_from_publication(publication, run_root)


class DiskBenchmarkTests(unittest.TestCase):
    def test_reports_per_run_and_committed_publication_bytes_without_source(self):
        with temporary_directory() as root:
            run_one = root / "run-one"
            run_two = root / "run-two"
            source_one = run_one / "source"
            source_two = run_two / "source"
            source_one.mkdir(parents=True)
            source_two.mkdir(parents=True)
            (source_one / "design.toml").write_bytes(b"x" * 101)
            (source_two / "design.toml").write_bytes(b"x" * 79)
            (run_one / "run.log").write_bytes(b"l" * 5)
            (run_two / "run.log").write_bytes(b"l" * 3)

            first = publish(run_one, "outputs/board-a", b"a" * 7)
            second = publish(run_one, "outputs/board-b", b"b" * 11)

            report_one = disk_benchmark.measure_run(
                "run-one",
                run_one,
                (source_one,),
                (second, first),
            )
            report_two = disk_benchmark.measure_run(
                "run-two", run_two, (source_two,), ()
            )

            self.assertEqual(report_one["schema"], disk_benchmark.SCHEMA)
            self.assertEqual(report_one["metric"], "logical_regular_file_bytes")
            rows = report_one["committed_transactions"]
            first_journal = run_one / first.transaction_directory / "journal.json"
            second_journal = run_one / second.transaction_directory / "journal.json"
            first_state_bytes = first_journal.stat().st_size
            second_state_bytes = second_journal.stat().st_size
            self.assertEqual(
                report_one["retained_logical_bytes_outside_source"],
                5 + 7 + 11 + first_state_bytes + second_state_bytes,
            )
            self.assertEqual(report_one["retained_regular_files_outside_source"], 5)
            self.assertTrue(report_one["transaction_bytes_included_in_run_total"])
            rows_by_identity = {row["identity"]: row for row in rows}
            first_row = rows_by_identity[first.identity]
            second_row = rows_by_identity[second.identity]
            self.assertEqual(
                (
                    first_row["phase"],
                    first_row["transaction_state_logical_bytes"],
                    first_row["destination_logical_bytes"],
                    first_row["retained_logical_bytes"],
                ),
                ("committed", first_state_bytes, 7, first_state_bytes + 7),
            )
            self.assertEqual(
                (
                    second_row["phase"],
                    second_row["transaction_state_logical_bytes"],
                    second_row["destination_logical_bytes"],
                    second_row["retained_logical_bytes"],
                ),
                ("committed", second_state_bytes, 11, second_state_bytes + 11),
            )
            self.assertEqual(report_two["retained_logical_bytes_outside_source"], 3)
            self.assertEqual(report_two["committed_transactions"], [])

    def test_rejects_uncommitted_duplicate_and_overlapping_transaction_records(self):
        with temporary_directory() as root:
            run = root / "run"
            source = root / "source"
            run.mkdir()
            source.mkdir()
            (run / "output.bin").write_bytes(b"1234")
            (run / "output").mkdir()
            (run / "output" / "child.bin").write_bytes(b"x")
            report_args = ("run", run, (source,))
            first = publish(run, "outputs/first", b"first")
            second = publish(run, "outputs/second", b"second")
            for transactions in (
                (replace(first, phase="staging"),),
                (
                    first,
                    first,
                ),
                (
                    first,
                    replace(second, destination="outputs/first/payload.bin"),
                ),
            ):
                with self.subTest(transactions=transactions), self.assertRaises(ValueError):
                    disk_benchmark.measure_run(*report_args, transactions)

    def test_rejects_journals_with_wrong_identity_phase_or_destination(self):
        with temporary_directory() as root:
            run = root / "run"
            source = root / "source"
            run.mkdir()
            source.mkdir()
            transaction = publish(run, "outputs/board", b"board")
            journal_path = run / transaction.transaction_directory / "journal.json"
            original = journal_path.read_bytes()
            fields = (
                ("id", "other-identity"),
                ("phase", "staging"),
                ("destination", str(run / "outputs/other-board")),
            )

            for field, value in fields:
                with self.subTest(field=field):
                    journal = json.loads(original)
                    journal[field] = value
                    journal_path.write_text(json.dumps(journal), encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, "journal"):
                        disk_benchmark.measure_run(
                            "run", run, (source,), (transaction,)
                        )
                    journal_path.write_bytes(original)

    def test_rejects_source_overlap_and_transaction_path_traversal(self):
        with temporary_directory() as root:
            run = root / "run"
            source = run / "source"
            source.mkdir(parents=True)
            (source / "design.toml").write_text("x", encoding="utf-8")
            (run / "output.bin").write_text("y", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "inside the source"):
                disk_benchmark.measure_run("run", source, (source,), ())
            with self.assertRaisesRegex(ValueError, "escapes or aliases"):
                disk_benchmark.measure_run(
                    "run",
                    run,
                    (source,),
                    (
                        disk_benchmark.CommittedTransaction(
                            "one", "committed", "../outside", "state/transactions/one"
                        ),
                    ),
                )

    @unittest.skipUnless(os.name == "nt", "Windows junction boundary")
    def test_refuses_junctions_in_measured_run(self):
        with temporary_directory() as root:
            run = root / "run"
            source = root / "source"
            outside = root / "outside"
            run.mkdir()
            source.mkdir()
            outside.mkdir()
            (outside / "payload.bin").write_bytes(b"x")
            directory_junction(run / "linked", outside)

            with self.assertRaisesRegex(ValueError, "link or junction"):
                disk_benchmark.measure_run("run", run, (source,), ())

    def test_cli_emits_machine_readable_run_totals(self):
        with temporary_directory() as root:
            run = root / "run"
            source = root / "source"
            run.mkdir()
            source.mkdir()
            (run / "log.txt").write_bytes(b"abc")
            (source / "input.toml").write_bytes(b"ignored")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                status = disk_benchmark.main(
                    [
                        "--run-id", "fixture-run",
                        "--run-root", str(run),
                        "--source", str(source),
                    ]
                )

            report = json.loads(output.getvalue())
            self.assertEqual(status, 0)
            self.assertEqual(report["run_id"], "fixture-run")
            self.assertEqual(report["retained_logical_bytes_outside_source"], 3)
