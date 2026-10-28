"""Hold an operating-system lock for the entire destination mutation window."""

from __future__ import annotations

import hashlib
import json
import os
import socket
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast
from uuid import UUID, uuid4

from plaineda.core.destination_lease import DestinationLease
from plaineda.core.diagnostics import PlainEDAError

PROCESS = str(uuid4())


def destination_lock(destination: Path) -> Path:
    """Share destination ownership even when writers use different workspaces."""
    resolved = destination.resolve()
    key = hashlib.sha256(os.path.normcase(str(resolved)).encode()).hexdigest()
    return resolved.parent / f".plaineda-{key}.lock"


def peek_owner(path: Path) -> Owner | None:
    """Read informational ownership without touching the locked first byte.

    This is only a history filter. Recovery still acquires both OS locks and
    compares the complete payload, including its first byte.
    """
    if path.is_symlink() or path.is_junction():
        return None
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
        try:
            os.lseek(descriptor, 1, os.SEEK_SET)
            payload = b"{" + os.read(descriptor, 16384)
        finally:
            os.close(descriptor)
        return Owner.read(json.loads(payload))
    except (OSError, ValueError):
        return None


@dataclass(frozen=True)
class Owner:
    transaction: str
    pid: int
    host: str
    process: str
    created: str

    @classmethod
    def current(cls, transaction: str) -> Owner:
        return cls(
            transaction, os.getpid(), socket.gethostname(), PROCESS, datetime.now(UTC).isoformat()
        )

    def document(self) -> dict[str, str | int]:
        return {
            "schema": "plaineda/writer-lock/2",
            "transaction": self.transaction,
            "pid": self.pid,
            "host": self.host,
            "process": self.process,
            "created": self.created,
        }

    @classmethod
    def read(cls, value: object) -> Owner:
        if not isinstance(value, dict):
            raise ValueError("Writer ownership must be an object.")
        data = cast(dict[str, object], value)
        if set(data) != {"schema", "transaction", "pid", "host", "process", "created"}:
            raise ValueError("Invalid writer ownership fields.")
        transaction, pid = data["transaction"], data["pid"]
        host, process, created = data["host"], data["process"], data["created"]
        if (
            data["schema"] != "plaineda/writer-lock/2"
            or not isinstance(transaction, str)
            or type(pid) is not int
            or pid < 1
            or not isinstance(host, str)
            or not host
            or not isinstance(process, str)
            or not isinstance(created, str)
        ):
            raise ValueError("Invalid writer ownership values.")
        if str(UUID(transaction)) != transaction or str(UUID(process)) != process:
            raise ValueError("Writer identifiers must use canonical UUIDs.")
        if datetime.fromisoformat(created).tzinfo is None:
            raise ValueError("Writer creation time needs a timezone.")
        return cls(transaction, pid, host, process, created)


def _lock(descriptor: int) -> None:
    os.lseek(descriptor, 0, os.SEEK_SET)
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(descriptor: int) -> None:
    os.lseek(descriptor, 0, os.SEEK_SET)
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(descriptor, fcntl.LOCK_UN)


class WriterLock:
    def __init__(self, path: Path, owner: Owner, descriptor: int, lease: DestinationLease):
        self.path, self.owner, self.descriptor = path, owner, descriptor
        self.lease = lease

    @classmethod
    def create(
        cls,
        path: Path,
        transaction: str,
        destination: Path,
        *,
        lease: DestinationLease | None = None,
        owner: Owner | None = None,
    ) -> WriterLock:
        lease = lease or DestinationLease.acquire(destination)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            descriptor = os.open(
                path, os.O_CREAT | os.O_EXCL | os.O_RDWR | getattr(os, "O_BINARY", 0), 0o600
            )
        except FileExistsError as exc:
            lease.release()
            raise PlainEDAError(
                "DESTINATION_LOCKED",
                "Another operation owns this destination.",
                str(path),
                "Inspect the transaction before recovery.",
            ) from exc
        except BaseException:
            lease.release()
            raise
        owner = owner or Owner.current(transaction)
        try:
            os.write(descriptor, b"\0")
            _lock(descriptor)
            os.lseek(descriptor, 0, os.SEEK_SET)
            payload = (json.dumps(owner.document()) + "\n").encode("utf-8")
            os.write(descriptor, payload)
            os.ftruncate(descriptor, len(payload))
            os.fsync(descriptor)
            return cls(path, owner, descriptor, lease)
        except BaseException:
            try:
                original = os.fstat(descriptor)
                os.close(descriptor)
                if path.exists():
                    current = path.stat()
                    if (original.st_dev, original.st_ino) == (current.st_dev, current.st_ino):
                        path.unlink()
            finally:
                lease.release()
            raise

    @classmethod
    def reclaim(cls, path: Path, owner: Owner, destination: Path) -> WriterLock:
        """Acquire abandoned ownership; a PID or timestamp cannot release a live lock."""
        if path.is_symlink() or path.is_junction():
            raise PlainEDAError("SYMLINK_NOT_ALLOWED", "A writer lock cannot be linked.")
        lease = DestinationLease.acquire(destination)
        try:
            descriptor = os.open(path, os.O_RDWR | getattr(os, "O_BINARY", 0))
        except BaseException:
            lease.release()
            raise
        try:
            try:
                _lock(descriptor)
            except OSError as exc:
                raise PlainEDAError(
                    "DESTINATION_LOCKED", "The original writer is still active.", str(path)
                ) from exc
            result = cls(path, owner, descriptor, lease)
            if not result.owns():
                raise PlainEDAError(
                    "RECOVERY_OWNER_MISMATCH",
                    "The lock and journal have different owners.",
                    str(path),
                    "Preserve the journal and inspect this destination.",
                )
            return result
        except BaseException:
            os.close(descriptor)
            lease.release()
            raise

    def owns(self) -> bool:
        if (
            self.descriptor < 0
            or not self.path.is_file()
            or self.path.is_symlink()
            or self.path.is_junction()
        ):
            return False
        original, current = os.fstat(self.descriptor), self.path.stat()
        if (original.st_dev, original.st_ino) != (current.st_dev, current.st_ino):
            return False
        os.lseek(self.descriptor, 0, os.SEEK_SET)
        return os.read(self.descriptor, 16384) == (json.dumps(self.owner.document()) + "\n").encode(
            "utf-8"
        )

    def release(self, *, remove: bool = True) -> None:
        if self.descriptor < 0:
            return
        try:
            owned = self.owns()
        except OSError:
            owned = False
        descriptor, self.descriptor = self.descriptor, -1
        try:
            try:
                _unlock(descriptor)
            finally:
                os.close(descriptor)
            if remove and owned and self.path.is_file() and not self.path.is_symlink():
                try:
                    value = json.loads(self.path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    return
                if value == self.owner.document():
                    self.path.unlink()
        finally:
            self.lease.release()
