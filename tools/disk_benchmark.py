"""Measure retained logical file bytes for one completed engineering run.

The run root must be captured after the operation finishes. Source roots are
excluded from the run total. Committed transaction destinations are summarized
separately and are already included in that total; their bytes are not additive.
This reports logical file sizes, not allocated disk clusters or filesystem overhead.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Protocol, cast

SCHEMA = "plaineda/disk-retention-benchmark/1"
METRIC = "logical_regular_file_bytes"


class PublicationLike(Protocol):
    identity: str
    phase: str
    destination: Path
    directory: Path
    group: str | None


@dataclass(frozen=True)
class CommittedTransaction:
    identity: str
    phase: str
    destination: str
    transaction_directory: str


def _is_junction(path: Path) -> bool:
    return path.is_junction()


def _reject_link(path: Path) -> None:
    if path.is_symlink() or _is_junction(path):
        raise ValueError(f"Refusing to measure through a link or junction: {path}")


def _ordinary_absolute(path: Path) -> Path:
    absolute = path.absolute()
    for item in (absolute, *absolute.parents):
        _reject_link(item)
    return absolute.resolve()


def transaction_from_publication(
    publication: PublicationLike, run_root: Path
) -> CommittedTransaction:
    """Capture a committed Publication identity and its run-relative destination."""
    if publication.phase != "committed":
        raise ValueError("Only a committed Publication can enter the benchmark.")
    if publication.group is not None:
        raise ValueError("This benchmark slice does not include grouped publications.")
    identity = publication.identity
    if not identity.strip():
        raise ValueError("A committed Publication must have an identity.")

    root = _ordinary_absolute(run_root)
    destination = _ordinary_absolute(publication.destination)
    try:
        relative = destination.relative_to(root)
    except ValueError as exc:
        raise ValueError("Committed destinations must be inside the run root.") from exc
    if not relative.parts:
        raise ValueError("A committed destination cannot be the run root.")
    transaction_directory = _ordinary_absolute(publication.directory)
    try:
        relative_directory = transaction_directory.relative_to(root)
    except ValueError as exc:
        raise ValueError("Transaction state must be inside the run root.") from exc
    return CommittedTransaction(
        identity, publication.phase, relative.as_posix(), relative_directory.as_posix()
    )


def _relative_path(root: Path, value: str) -> Path:
    if not value or "\\" in value or ":" in value:
        raise ValueError("Transaction destinations must be nonempty relative POSIX paths.")
    if any(part in {"", ".", ".."} for part in value.split("/")):
        raise ValueError("Transaction destination escapes or aliases the run root.")
    relative = PurePosixPath(value)
    if relative.is_absolute():
        raise ValueError("Transaction destination escapes or aliases the run root.")
    destination = root.joinpath(*relative.parts)
    _reject_link(destination)
    for parent in destination.parents:
        if parent == root:
            break
        _reject_link(parent)
    resolved = destination.resolve()
    if not resolved.is_relative_to(root):
        raise ValueError("Transaction destination escapes the run root.")
    return resolved


def _verify_journal(
    transaction: CommittedTransaction, run_root: Path, destination: Path, directory: Path
) -> None:
    if directory.name != transaction.identity or len(directory.parts) < 2:
        raise ValueError("Transaction state path must end in transactions/<identity>.")
    if directory.parent.name != "transactions":
        raise ValueError("Transaction state path must end in transactions/<identity>.")
    journal_path = directory / "journal.json"
    _reject_link(journal_path)
    try:
        raw_journal: object = json.loads(journal_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Committed transaction journal cannot be read: {journal_path}") from exc
    if not isinstance(raw_journal, dict):
        raise ValueError("Transaction journal must contain a JSON object.")
    journal = cast(dict[str, object], raw_journal)
    if (
        journal.get("schema") != "plaineda/transaction/2"
        or journal.get("id") != transaction.identity
        or journal.get("phase") != "committed"
        or journal.get("group") is not None
        or not isinstance(journal.get("destination"), str)
    ):
        raise ValueError("Transaction journal does not prove a standalone committed publication.")
    journal_destination_value = journal["destination"]
    if not isinstance(journal_destination_value, str):
        raise ValueError("Transaction journal destination must be a path string.")
    journal_destination = _ordinary_absolute(Path(journal_destination_value))
    if journal_destination != destination or not destination.is_relative_to(run_root):
        raise ValueError("Transaction journal destination differs from the measured output.")


def _is_within(path: Path, root: Path) -> bool:
    return path == root or path.is_relative_to(root)


def _validate_source_roots(run_root: Path, source_roots: Sequence[Path]) -> tuple[Path, ...]:
    resolved: set[Path] = set()
    for source in source_roots:
        source_path = _ordinary_absolute(source)
        if not source_path.exists():
            raise ValueError(f"Source exclusion does not exist: {source_path}")
        if source_path == run_root or _is_within(run_root, source_path):
            raise ValueError("The measured run root cannot be inside the source.")
        if _is_within(source_path, run_root):
            resolved.add(source_path)
    return tuple(sorted(resolved, key=str))


def _count_files(root: Path, excluded: Sequence[Path] = ()) -> tuple[int, int]:
    _reject_link(root)
    if root.is_file():
        size = root.stat().st_size
        return size, 1
    if not root.is_dir():
        raise ValueError(f"Measured path is not a file or directory: {root}")

    total, count = 0, 0

    def raise_walk_error(error: OSError) -> None:
        raise error

    for directory, folders, names in os.walk(
        root, topdown=True, followlinks=False, onerror=raise_walk_error
    ):
        base = Path(directory)
        remaining_folders: list[str] = []
        for name in sorted(folders):
            child = base / name
            if any(_is_within(child, excluded_root) for excluded_root in excluded):
                continue
            _reject_link(child)
            remaining_folders.append(name)
        folders[:] = remaining_folders

        for name in sorted(names):
            item = base / name
            if any(_is_within(item, excluded_root) for excluded_root in excluded):
                continue
            _reject_link(item)
            if not item.is_file():
                continue
            total += item.stat().st_size
            count += 1
    return total, count


def measure_run(
    run_id: str,
    run_root: Path,
    source_roots: Sequence[Path],
    committed_transactions: Sequence[CommittedTransaction],
) -> dict[str, object]:
    """Return byte totals for one run and each committed output beneath it."""
    if not run_id.strip():
        raise ValueError("Run identity must be nonempty.")
    root = _ordinary_absolute(run_root)
    if not root.is_dir():
        raise ValueError(f"Run root is not a directory: {root}")
    excluded = _validate_source_roots(root, source_roots)
    run_bytes, run_files = _count_files(root, excluded)

    identities: set[str] = set()
    occupied: list[Path] = []
    rows: list[dict[str, object]] = []
    for transaction in committed_transactions:
        if transaction.phase != "committed":
            raise ValueError("Only committed transactions can be reported.")
        if not transaction.identity or transaction.identity in identities:
            raise ValueError("Transaction identities must be nonempty and unique.")
        identities.add(transaction.identity)
        destination = _relative_path(root, transaction.destination)
        transaction_directory = _relative_path(root, transaction.transaction_directory)
        if any(
            _is_within(path, prior) or _is_within(prior, path)
            for path in (destination, transaction_directory)
            for prior in occupied
        ):
            raise ValueError("Committed transaction files and destinations must not overlap.")
        if any(
            _is_within(path, source) or _is_within(source, path)
            for path in (destination, transaction_directory)
            for source in excluded
        ):
            raise ValueError("Committed transaction data cannot overlap an excluded source.")
        occupied.extend((destination, transaction_directory))
        _verify_journal(transaction, root, destination, transaction_directory)
        transaction_state_bytes, transaction_state_files = _count_files(transaction_directory)
        transaction_bytes, transaction_files = _count_files(destination)
        rows.append(
            {
                "identity": transaction.identity,
                "phase": transaction.phase,
                "destination": transaction.destination,
                "transaction_directory": transaction.transaction_directory,
                "transaction_state_logical_bytes": transaction_state_bytes,
                "transaction_state_regular_files": transaction_state_files,
                "destination_logical_bytes": transaction_bytes,
                "destination_regular_files": transaction_files,
                "retained_logical_bytes": transaction_state_bytes + transaction_bytes,
            }
        )

    rows.sort(key=lambda row: str(row["identity"]))
    return {
        "schema": SCHEMA,
        "run_id": run_id,
        "metric": METRIC,
        "retained_logical_bytes_outside_source": run_bytes,
        "retained_regular_files_outside_source": run_files,
        "committed_transactions": rows,
        "transaction_bytes_included_in_run_total": True,
    }


def _transaction_argument(value: str) -> CommittedTransaction:
    identity, separator, destination = value.partition("=")
    relative_destination, delimiter, transaction_directory = destination.partition("|")
    if (
        not separator
        or not identity
        or not delimiter
        or not relative_destination
        or not transaction_directory
    ):
        raise ValueError("Expected transaction as ID=DESTINATION|TRANSACTION_DIRECTORY.")
    return CommittedTransaction(
        identity, "committed", relative_destination, transaction_directory
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--run-root", type=Path, required=True)
    parser.add_argument("--source", type=Path, action="append", required=True)
    parser.add_argument(
        "--committed-transaction",
        action="append",
        default=[],
        metavar="ID=DESTINATION|TRANSACTION_DIRECTORY",
    )
    args = parser.parse_args(argv)
    try:
        report = measure_run(
            args.run_id,
            args.run_root,
            args.source,
            tuple(_transaction_argument(value) for value in args.committed_transaction),
        )
    except (OSError, ValueError) as exc:
        print(f"Disk benchmark failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
