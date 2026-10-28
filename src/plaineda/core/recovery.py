"""Recover journaled publications without trusting PIDs or overwriting edited content."""

from __future__ import annotations

import json
import re
import socket
from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast
from uuid import UUID

from plaineda.core.destination_lease import DestinationLease
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.transactions import atomic_json, content_digest
from plaineda.core.writer_lock import Owner, WriterLock, destination_lock

PHASES = frozenset(
    {
        "prepared",
        "staging",
        "validated",
        "publishing",
        "previous_retained",
        "committed",
        "rollback_pending",
        "rolled_back",
        "aborted",
        "rollback_conflict",
    }
)
TERMINAL = frozenset({"committed", "rolled_back", "aborted", "rollback_conflict"})


def identifier(value: object) -> str:
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError("Transaction identifiers must be canonical UUIDs.")
    return value


def unlinked(path: Path) -> None:
    for item in (path, *path.parents):
        if item.is_symlink() or item.is_junction():
            raise PlainEDAError("SYMLINK_NOT_ALLOWED", "Recovery cannot follow a link.", str(item))


def read_record(path: Path) -> dict[str, object]:
    unlinked(path)
    if path.stat().st_size > 1024 * 1024:
        raise ValueError("Recovery journal exceeds its bounded size.")

    def pairs(entries: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in entries:
            if key in result:
                raise ValueError(f"Duplicate recovery field {key!r}.")
            result[key] = value
        return result

    try:
        value: object = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=pairs)
    except RecursionError as exc:
        raise ValueError("Recovery journal nesting exceeds its supported depth.") from exc
    if not isinstance(value, dict):
        raise ValueError("Recovery journal must be an object.")
    return cast(dict[str, object], value)


def _digest(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"absent|[a-f0-9]{64}", value):
        raise ValueError("Invalid recovery content fingerprint.")
    return value


@dataclass(frozen=True)
class Journal:
    directory: Path
    identity: str
    phase: str
    destination: Path
    initial: str
    published: str | None
    inputs: tuple[tuple[Path, str], ...]
    owner: Owner
    group: str | None

    @property
    def candidate(self) -> Path:
        return self.directory / "candidate"

    @property
    def previous(self) -> Path:
        return self.directory / "previous"

    @property
    def lock(self) -> Path:
        return destination_lock(self.destination)

    def document(self) -> dict[str, object]:
        return {
            "schema": "plaineda/transaction/2",
            "id": self.identity,
            "pid": self.owner.pid,
            "phase": self.phase,
            "destination": str(self.destination),
            "initial_digest": self.initial,
            "published_digest": self.published,
            "inputs": [{"path": str(path), "digest": digest} for path, digest in self.inputs],
            "owner": self.owner.document(),
            "group": self.group,
        }

    def write(self, phase: str) -> Journal:
        updated = replace(self, phase=phase)
        atomic_json(self.directory / "journal.json", updated.document())
        return updated

    @classmethod
    def load(cls, state: Path, identity: str) -> Journal:
        identity = identifier(identity)
        state = state.absolute()
        directory = state / "transactions" / identity
        data = read_record(directory / "journal.json")
        if data.get("schema") != "plaineda/transaction/2":
            raise PlainEDAError(
                "RECOVERY_VERSION",
                "This journal has no supported recovery ownership record.",
                str(directory),
                "Keep its files for manual inspection; do not remove its lock.",
            )
        if set(data) != {
            "schema",
            "id",
            "pid",
            "phase",
            "destination",
            "initial_digest",
            "published_digest",
            "inputs",
            "owner",
            "group",
        }:
            raise ValueError("Invalid recovery journal fields.")
        owner = Owner.read(data["owner"])
        phase, raw_destination = data["phase"], data["destination"]
        if (
            identifier(data["id"]) != identity
            or owner.transaction != identity
            or data["pid"] != owner.pid
            or type(data["pid"]) is not int
            or not isinstance(phase, str)
            or phase not in PHASES
            or not isinstance(raw_destination, str)
        ):
            raise ValueError("Inconsistent recovery journal identity or phase.")
        destination = Path(raw_destination)
        if not destination.is_absolute():
            raise ValueError("Recovery destination must be absolute.")
        unlinked(destination)
        if destination.resolve().is_relative_to(state.resolve()) or state.resolve().is_relative_to(
            destination.resolve()
        ):
            raise ValueError("Recovery state and destination overlap.")
        raw_inputs = data["inputs"]
        if not isinstance(raw_inputs, list):
            raise ValueError("Recovery inputs must be a list.")
        inputs: list[tuple[Path, str]] = []
        for item in cast(list[object], raw_inputs):
            if not isinstance(item, dict):
                raise ValueError("Invalid recovery input.")
            entry = cast(dict[str, object], item)
            path = entry.get("path")
            if set(entry) != {"path", "digest"} or not isinstance(path, str):
                raise ValueError("Invalid recovery input fields.")
            if not Path(path).is_absolute():
                raise ValueError("Recovery input path must be absolute.")
            inputs.append((Path(path), _digest(entry["digest"])))
        published = data["published_digest"]
        if phase not in {"prepared", "staging", "aborted"} and published in (None, "absent"):
            raise ValueError("A publication phase requires a validated candidate fingerprint.")
        return cls(
            directory,
            identity,
            phase,
            destination,
            _digest(data["initial_digest"]),
            _digest(published) if published is not None else None,
            tuple(inputs),
            owner,
            identifier(data["group"]) if data["group"] is not None else None,
        )


@dataclass(frozen=True)
class RecoveryPlan:
    journal: Journal
    action: str
    destination_digest: str
    candidate_digest: str
    previous_digest: str


def plan(journal: Journal, *, restore_committed: bool = False) -> RecoveryPlan:
    destination = content_digest(journal.destination)
    candidate = content_digest(journal.candidate)
    previous = content_digest(journal.previous)
    action = "conflict"
    if journal.phase in TERMINAL and not (restore_committed and journal.phase == "committed"):
        action = "conflict" if journal.phase == "rollback_conflict" else "release"
    elif destination == journal.initial and previous == "absent":
        action = "abort"
    elif (
        journal.published is not None
        and previous == journal.initial
        and destination == "absent"
        and candidate == journal.published
    ):
        action = "restore"
    elif (
        journal.published is not None
        and destination == journal.published
        and candidate == "absent"
        and previous == journal.initial
    ):
        action = "unpublish"
    return RecoveryPlan(journal, action, destination, candidate, previous)


class Recovery:
    """Hold ownership through review, guarded restoration and lock cleanup."""

    def __init__(self, journal: Journal):
        self.journal = journal
        self.writer: WriterLock | None = None
        self.lease: DestinationLease | None = None

    def acquire(self) -> None:
        if self.journal.owner.host != socket.gethostname():
            raise PlainEDAError("RECOVERY_HOST", "Recover this operation on its original host.")
        if self.journal.lock.exists():
            self.writer = WriterLock.reclaim(
                self.journal.lock, self.journal.owner, self.journal.destination
            )
        elif self.journal.phase in TERMINAL or self.journal.phase == "prepared":
            self.lease = DestinationLease.acquire(self.journal.destination)
        else:
            raise PlainEDAError("RECOVERY_OWNER_MISSING", "The interrupted writer lock is missing.")
        # The journal may have changed while waiting to acquire its destination.
        try:
            current = Journal.load(self.journal.directory.parents[1], self.journal.identity)
            if current != self.journal:
                raise PlainEDAError("RECOVERY_CHANGED", "The journal changed during recovery.")
        except BaseException:
            self.close()
            raise

    def close(self, *, completed: bool = False) -> None:
        if self.writer is not None:
            self.writer.release(remove=completed)
        if self.lease is not None:
            self.lease.release()

    def apply(self, reviewed: RecoveryPlan) -> Journal:
        if reviewed != plan(self.journal, restore_committed=reviewed.action != "release"):
            raise PlainEDAError("RECOVERY_CHANGED", "Recovery content changed after review.")
        if reviewed.action == "conflict":
            raise PlainEDAError(
                "RECOVERY_CONFLICT",
                "Recovery found concurrent or inconsistent content.",
                str(self.journal.directory),
                "Keep destination, candidate and previous for review.",
            )
        if reviewed.action == "release":
            return self.journal
        journal = self.journal.write("rollback_pending")
        if reviewed.action == "unpublish":
            journal.destination.rename(journal.candidate)
            if content_digest(journal.candidate) != reviewed.destination_digest:
                if not journal.destination.exists():
                    journal.candidate.rename(journal.destination)
                journal.write("rollback_conflict")
                raise PlainEDAError("RECOVERY_CONFLICT", "Concurrent destination edits were kept.")
        if reviewed.action in {"restore", "unpublish"} and journal.previous.exists():
            if (
                journal.destination.exists()
                or content_digest(journal.previous) != reviewed.previous_digest
            ):
                journal.write("rollback_conflict")
                raise PlainEDAError("RECOVERY_CONFLICT", "A concurrent edit prevents restoration.")
            journal.previous.rename(journal.destination)
        return journal.write("rolled_back" if reviewed.action != "abort" else "aborted")


def recover(state: Path, identity: str, *, apply: bool = False) -> RecoveryPlan:
    journal = Journal.load(state, identity)
    if journal.group is not None:
        raise PlainEDAError(
            "RECOVERY_GROUP_REQUIRED", "Recover the complete publication group.", journal.group
        )
    recovery = Recovery(journal)
    completed = False
    try:
        recovery.acquire()
        reviewed = plan(journal)
        if apply:
            updated = recovery.apply(reviewed)
            completed = True
            return replace(reviewed, journal=updated)
        return reviewed
    finally:
        recovery.close(completed=completed)


@dataclass(frozen=True)
class GroupJournal:
    path: Path
    identity: str
    phase: str
    members: tuple[str, ...]

    @classmethod
    def load(cls, state: Path, identity: str) -> GroupJournal:
        identity = identifier(identity)
        path = state / "groups" / identity / "journal.json"
        data = read_record(path)
        phase, members = data.get("phase"), data.get("members")
        if (
            set(data) != {"schema", "id", "phase", "members"}
            or data["schema"] != "plaineda/publication-group/1"
            or identifier(data["id"]) != identity
            or not isinstance(phase, str)
            or phase
            not in {
                "preparing",
                "prepared",
                "publishing",
                "committed",
                "aborted",
                "conflict",
                "recovering",
                "recovered",
            }
            or not isinstance(members, list)
            or not members
        ):
            raise ValueError("Invalid publication group journal.")
        ids = tuple(identifier(value) for value in cast(list[object], members))
        if len(set(ids)) != len(ids):
            raise ValueError("A publication group has duplicate members.")
        return cls(path, identity, phase, ids)

    def write(self, phase: str) -> GroupJournal:
        updated = replace(self, phase=phase)
        atomic_json(
            self.path,
            {
                "schema": "plaineda/publication-group/1",
                "id": self.identity,
                "phase": phase,
                "members": list(self.members),
            },
        )
        return updated


@dataclass(frozen=True)
class GroupPlan:
    group: GroupJournal
    members: tuple[RecoveryPlan, ...]


def recover_group(state: Path, identity: str, *, apply: bool = False) -> GroupPlan:
    group = GroupJournal.load(state, identity)
    journals = tuple(Journal.load(state, member) for member in group.members)
    if any(
        j.group != group.identity
        and not (
            group.phase in {"preparing", "recovering", "recovered", "aborted"}
            and j.group is None
            and j.phase in {"staging", "aborted"}
        )
        for j in journals
    ):
        raise ValueError("The publication group and its members disagree.")
    destinations = tuple(j.destination.resolve() for j in journals)
    for index, destination in enumerate(destinations):
        if any(
            destination.is_relative_to(other) or other.is_relative_to(destination)
            for other in destinations[:index]
        ):
            raise ValueError("Publication group destinations overlap.")
    recoveries = tuple(Recovery(j) for j in journals)
    completed = False
    try:
        for recovery in sorted(recoveries, key=lambda r: str(r.journal.destination).casefold()):
            recovery.acquire()
        if GroupJournal.load(state, identity) != group:
            raise PlainEDAError("RECOVERY_CHANGED", "The publication group changed during review.")
        restore = group.phase not in {"committed", "aborted", "recovered"}
        plans = tuple(plan(j, restore_committed=restore) for j in journals)
        if apply:
            if any(p.action == "conflict" for p in plans):
                raise PlainEDAError(
                    "RECOVERY_CONFLICT",
                    "A group member has concurrent or inconsistent edits.",
                    group.identity,
                    "Inspect all group members before recovery.",
                )
            if restore:
                group = group.write("recovering")
            updated: list[RecoveryPlan] = []
            for recovery, reviewed in zip(recoveries, plans, strict=True):
                if recovery.journal.group is None:
                    recovery.journal = replace(recovery.journal, group=group.identity)
                    recovery.journal.write(recovery.journal.phase)
                    reviewed = replace(reviewed, journal=recovery.journal)
                updated.append(replace(reviewed, journal=recovery.apply(reviewed)))
            if restore:
                group = group.write("recovered")
            completed = True
            return GroupPlan(group, tuple(updated))
        return GroupPlan(group, plans)
    finally:
        for recovery in reversed(recoveries):
            recovery.close(completed=completed)
