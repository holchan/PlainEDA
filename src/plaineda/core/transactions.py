"""Publish staged changes with input checks, destination locks, and recovery journals."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from collections.abc import Callable
from contextlib import AbstractContextManager, suppress
from pathlib import Path
from types import TracebackType
from uuid import UUID, uuid4

from plaineda.core.destination_lease import DestinationLease
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.writer_lock import Owner, WriterLock, destination_lock


def _noop(phase: str) -> None:
    pass


def content_digest(path: Path) -> str:
    """Hash names and bytes, refusing links and filesystem case collisions."""
    if path.is_symlink() or path.is_junction():
        raise PlainEDAError(
            "SYMLINK_NOT_ALLOWED", "A publication input cannot be a symlink.", str(path)
        )
    if not path.exists():
        return "absent"
    result = hashlib.sha256()
    files = sorted(path.rglob("*")) if path.is_dir() else [path]
    names: set[str] = set()
    for item in files:
        if item.is_symlink() or item.is_junction():
            raise PlainEDAError(
                "SYMLINK_NOT_ALLOWED", "A package cannot contain symlinks.", str(item)
            )
        name = item.relative_to(path).as_posix() if path.is_dir() else ""
        folded = name.casefold()
        if folded in names:
            raise PlainEDAError("PATH_COLLISION", "Case-colliding package paths.", name)
        names.add(folded)
        if not item.is_file():
            continue
        encoded = name.encode("utf-8")
        result.update(len(encoded).to_bytes(8, "big"))
        result.update(encoded)
        result.update(item.stat().st_size.to_bytes(8, "big"))
        with item.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                result.update(chunk)
    return result.hexdigest()


def bytes_digest(content: bytes) -> str:
    """Use the regular-file snapshot framing for bytes already read once."""
    digest = hashlib.sha256()
    digest.update((0).to_bytes(8, "big"))
    digest.update(len(content).to_bytes(8, "big"))
    digest.update(content)
    return digest.hexdigest()


def _destination_parent_bindings(
    destination: Path,
) -> tuple[tuple[Path, str, tuple[int, int] | None], ...]:
    """Capture existing destination-parent identities before acquiring its writer lock."""
    bindings: list[tuple[Path, str, tuple[int, int] | None]] = []
    for alias in (destination.parent, *destination.parent.parents):
        resolved = os.path.normcase(str(alias.resolve(strict=False)))
        try:
            info = alias.stat()
        except FileNotFoundError:
            identity = None
        else:
            identity = (info.st_dev, info.st_ino)
        bindings.append((alias, resolved, identity))
    return tuple(bindings)


def _state_path_bindings(
    transaction_directory: Path,
) -> tuple[tuple[Path, str, tuple[int, int] | None], ...]:
    """Capture every directory identity used to write a transaction journal."""
    bindings: list[tuple[Path, str, tuple[int, int] | None]] = []
    for alias in (transaction_directory, *transaction_directory.parents):
        resolved = os.path.normcase(str(alias.resolve(strict=False)))
        try:
            info = alias.stat()
        except FileNotFoundError:
            identity = None
        else:
            identity = (info.st_dev, info.st_ino)
        bindings.append((alias, resolved, identity))
    return tuple(bindings)


def _nested_writer_lock(destination: Path) -> Path | None:
    """Find an owned-looking descendant lock without opening or following links."""
    if not destination.is_dir():
        return None

    def raise_walk_error(error: OSError) -> None:
        raise error

    for directory, names, files in os.walk(
        destination, onerror=raise_walk_error, followlinks=False
    ):
        root = Path(directory)
        names[:] = [
            name
            for name in names
            if not (root / name).is_symlink() and not (root / name).is_junction()
        ]
        for name in files:
            prefix, suffix = ".plaineda-", ".lock"
            if not name.startswith(prefix) or not name.endswith(suffix):
                continue
            key = name[len(prefix) : -len(suffix)]
            if len(key) == 64 and all(character in "0123456789abcdef" for character in key):
                return root / name
    return None


def atomic_json(path: Path, value: object) -> None:
    temporary = path.with_name(f"{path.name}.{uuid4().hex}.new")
    stream = temporary.open("x", encoding="utf-8", newline="\n")
    try:
        with stream:
            stream.write(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class Publication(AbstractContextManager["Publication"]):
    """Own staging and a lock until validated content is published or aborted."""

    def __init__(
        self,
        destination: Path,
        state: Path,
        *,
        replace: bool = False,
        inputs: tuple[tuple[Path, str], ...] = (),
        input_guard: Callable[[], None] | None = None,
        checkpoint: Callable[[str], None] | None = None,
        keep_previous: bool = True,
    ):
        self.destination = destination.absolute()
        self.state = state.absolute()
        self.replace = replace
        self.keep_previous = keep_previous
        self.inputs = inputs
        self.input_guard = input_guard
        self.checkpoint: Callable[[str], None] = checkpoint or _noop
        self.identity = str(uuid4())
        self.directory = self.state / "transactions" / self.identity
        self.staged = self.directory / "candidate"
        self.backup = self.directory / "previous"
        self.lock = destination_lock(self.destination)
        self.initial = ""
        self.published: str | None = None
        self.phase = "created"
        self.writer: WriterLock | None = None
        self.group: str | None = None
        self.owner = Owner.current(self.identity)
        self.destination_bindings: tuple[tuple[Path, str, tuple[int, int] | None], ...] = ()
        self.state_bindings: tuple[tuple[Path, str, tuple[int, int] | None], ...] = ()
        self.previous_retained = False
        self.destination_mutated = False

    def _journal(self, phase: str) -> None:
        self._guard_state_bindings()
        atomic_json(
            self.directory / "journal.json",
            {
                "schema": "plaineda/transaction/2",
                "id": self.identity,
                "pid": os.getpid(),
                "phase": phase,
                "destination": str(self.destination),
                "initial_digest": self.initial,
                "published_digest": self.published,
                "inputs": [{"path": str(path), "digest": digest} for path, digest in self.inputs],
                "owner": self.owner.document(),
                "group": self.group,
            },
        )
        self._guard_state_bindings()
        self.phase = phase
        self.checkpoint(phase)

    def _bind_created_state_path(self) -> None:
        """Bind state ancestors after transaction-directory creation."""
        bindings: list[tuple[Path, str, tuple[int, int] | None]] = []
        for alias, expected_resolved, expected_identity in self.state_bindings:
            if alias.is_symlink() or alias.is_junction():
                raise PlainEDAError(
                    "STATE_CHANGED",
                    "The transaction state path cannot contain a link.",
                    str(self.state),
                    "Restore the original state directories and retry the operation.",
                )
            try:
                resolved = os.path.normcase(str(alias.resolve(strict=False)))
                info = alias.stat()
            except OSError as exc:
                raise PlainEDAError(
                    "STATE_CHANGED",
                    "The transaction state path could not be bound after creation.",
                    str(self.state),
                    "Restore access to the original state directories and retry.",
                ) from exc
            identity = (info.st_dev, info.st_ino)
            if resolved != expected_resolved or (
                expected_identity is not None and identity != expected_identity
            ):
                raise PlainEDAError(
                    "STATE_CHANGED",
                    "The transaction state path changed during the operation.",
                    str(self.state),
                    "Restore the original state directories and retry the operation.",
                )
            bindings.append((alias, resolved, identity))
        self.state_bindings = tuple(bindings)

    def _guard_state_precreation_bindings(self) -> None:
        """Ensure the state path has not changed before creating transaction files."""
        for alias, expected_resolved, expected_identity in self.state_bindings:
            if alias.is_symlink() or alias.is_junction():
                raise PlainEDAError(
                    "STATE_CHANGED",
                    "The transaction state path changed before transaction setup.",
                    str(self.state),
                    "Restore the original state directories and retry the operation.",
                )
            try:
                resolved = os.path.normcase(str(alias.resolve(strict=False)))
                info = alias.stat()
            except FileNotFoundError:
                if expected_identity is not None:
                    raise PlainEDAError(
                        "STATE_CHANGED",
                        "A transaction state directory disappeared during setup.",
                        str(self.state),
                        "Restore the original state directories and retry the operation.",
                    ) from None
                continue
            except OSError as exc:
                raise PlainEDAError(
                    "STATE_CHANGED",
                    "The transaction state path could not be verified before setup.",
                    str(self.state),
                    "Restore access to the original state directories and retry.",
                ) from exc
            identity = (info.st_dev, info.st_ino)
            if (
                resolved != expected_resolved
                or expected_identity is None
                or identity != expected_identity
            ):
                raise PlainEDAError(
                    "STATE_CHANGED",
                    "The transaction state path changed before transaction setup.",
                    str(self.state),
                    "Restore the original state directories and retry the operation.",
                )

    def _guard_state_bindings(self) -> None:
        """Refuse to write journals through a replaced transaction-state directory."""
        for alias, expected_resolved, expected_identity in self.state_bindings:
            if alias.is_symlink() or alias.is_junction():
                raise PlainEDAError(
                    "STATE_CHANGED",
                    "The transaction state path changed during the operation.",
                    str(self.state),
                    "Restore the original state directories and retry the operation.",
                )
            try:
                resolved = os.path.normcase(str(alias.resolve(strict=False)))
                info = alias.stat()
            except OSError as exc:
                raise PlainEDAError(
                    "STATE_CHANGED",
                    "The transaction state path could not be verified.",
                    str(self.state),
                    "Restore access to the original state directories and retry.",
                ) from exc
            if resolved != expected_resolved or (
                expected_identity is not None and (info.st_dev, info.st_ino) != expected_identity
            ):
                raise PlainEDAError(
                    "STATE_CHANGED",
                    "The transaction state path changed during the operation.",
                    str(self.state),
                    "Restore the original state directories and retry the operation.",
                )

    def __enter__(self) -> Publication:
        if self.state.resolve().is_relative_to(
            self.destination.resolve()
        ) or self.destination.resolve().is_relative_to(self.state.resolve()):
            raise PlainEDAError(
                "STATE_DESTINATION_OVERLAP", "Transaction state must be outside the destination."
            )
        self.destination_bindings = _destination_parent_bindings(self.destination)
        for path in (self.state, self.destination):
            for item in (path, *path.parents):
                if item.is_symlink() or item.is_junction():
                    raise PlainEDAError("SYMLINK_NOT_ALLOWED", "Cannot publish through a link.")
        self.state_bindings = _state_path_bindings(self.directory)
        lease = DestinationLease.acquire(self.destination)
        transaction_directory_created = False
        try:
            if self.lock.exists():
                raise PlainEDAError(
                    "DESTINATION_LOCKED",
                    "An interrupted operation owns this destination.",
                    str(self.lock),
                    "Review its operation with recover before retrying.",
                )
            nested_lock = _nested_writer_lock(self.destination)
            if nested_lock is not None:
                raise PlainEDAError(
                    "DESTINATION_LOCKED",
                    "A nested operation owns a destination inside this directory.",
                    str(nested_lock),
                    "Wait for the nested operation to finish or recover it before "
                    "replacing this ancestor.",
                )
            self.initial = content_digest(self.destination)
            if self.initial != "absent" and not self.replace:
                raise PlainEDAError(
                    "DESTINATION_EXISTS",
                    "The destination already exists.",
                    str(self.destination),
                    "Select another destination or an explicit update operation.",
                )
            self._guard_state_precreation_bindings()
            self.directory.mkdir(parents=True)
            transaction_directory_created = True
            self._bind_created_state_path()
            # Journal ownership before writing the persistent lock. A crash after
            # this point is visible even if lock creation has not started.
            self._journal("prepared")
            self.writer = WriterLock.create(
                self.lock, self.identity, self.destination, lease=lease, owner=self.owner
            )
            self._bind_created_destination_parents()
            self._guard_destination_bindings()
            self._journal("staging")
            return self
        except BaseException:
            if self.writer is not None:
                self.writer.release()
            else:
                lease.release()
            if transaction_directory_created and self.phase == "created":
                with suppress(OSError):
                    self.directory.rmdir()
            raise

    def verify_inputs(self, relocations: tuple[tuple[Path, Path], ...] = ()) -> None:
        """Check original inputs, including retained generations this operation replaced."""
        for source, expected in self.inputs:
            observed = source
            for destination, previous in relocations:
                if source.is_relative_to(destination):
                    observed = previous / source.relative_to(destination)
                    break
            if content_digest(observed) != expected:
                raise PlainEDAError(
                    "INPUT_CHANGED", "An input changed during the operation.", str(source)
                )
        if self.input_guard is not None:
            self.input_guard()

    def _verify_destination_bindings(self) -> None:
        """Refuse a destination path whose parent alias changed after preflight."""
        for alias, expected_resolved, expected_identity in self.destination_bindings:
            if alias.is_symlink() or alias.is_junction():
                raise PlainEDAError(
                    "DESTINATION_CHANGED",
                    "The destination path changed during the operation.",
                    str(self.destination),
                    "Restore the original destination path and retry the operation.",
                )
            try:
                resolved = os.path.normcase(str(alias.resolve(strict=False)))
                info = alias.stat()
            except FileNotFoundError:
                resolved = os.path.normcase(str(alias.resolve(strict=False)))
                identity = None
            except OSError as exc:
                raise PlainEDAError(
                    "DESTINATION_CHANGED",
                    "The destination path could not be verified during the operation.",
                    str(self.destination),
                    "Restore access to the original destination path and retry.",
                ) from exc
            else:
                identity = (info.st_dev, info.st_ino)
            if resolved != expected_resolved or (
                expected_identity is not None and identity != expected_identity
            ):
                raise PlainEDAError(
                    "DESTINATION_CHANGED",
                    "The destination path changed during the operation.",
                    str(self.destination),
                    "Restore the original destination path and retry the operation.",
                )

    def _bind_created_destination_parents(self) -> None:
        """Bind parent directories that the writer-lock setup had to create."""
        self._verify_destination_bindings()
        bindings: list[tuple[Path, str, tuple[int, int] | None]] = []
        for alias, expected_resolved, expected_identity in self.destination_bindings:
            if expected_identity is not None:
                bindings.append((alias, expected_resolved, expected_identity))
                continue
            if alias.is_symlink() or alias.is_junction():
                raise PlainEDAError(
                    "DESTINATION_CHANGED",
                    "The destination path changed during the operation.",
                    str(self.destination),
                    "Restore the original destination path and retry the operation.",
                )
            try:
                resolved = os.path.normcase(str(alias.resolve(strict=False)))
                info = alias.stat()
            except FileNotFoundError:
                bindings.append((alias, expected_resolved, None))
                continue
            except OSError as exc:
                raise PlainEDAError(
                    "DESTINATION_CHANGED",
                    "The destination path could not be verified during the operation.",
                    str(self.destination),
                    "Restore access to the original destination path and retry.",
                ) from exc
            if resolved != expected_resolved:
                raise PlainEDAError(
                    "DESTINATION_CHANGED",
                    "The destination path changed during the operation.",
                    str(self.destination),
                    "Restore the original destination path and retry the operation.",
                )
            bindings.append((alias, expected_resolved, (info.st_dev, info.st_ino)))
        self.destination_bindings = tuple(bindings)

    def guard_destination_bindings(self) -> None:
        """Public internal guard shared with grouped publication."""
        self._guard_destination_bindings()

    def _guard_destination_bindings(self) -> None:
        """Journal an abort or conflict before refusing a changed destination path."""
        try:
            self._verify_destination_bindings()
        except PlainEDAError:
            phase = (
                "rollback_conflict"
                if self.previous_retained or self.destination_mutated
                else "aborted"
            )
            if self.phase != phase:
                self._journal(phase)
            raise

    def commit(
        self,
        validate: Callable[[Path], object],
        *,
        relocations: tuple[tuple[Path, Path], ...] = (),
    ) -> None:
        """Validate, compare generations, retain the old state, and publish."""
        validate(self.staged)
        self.published = content_digest(self.staged)
        if self.published == "absent":
            raise PlainEDAError("CANDIDATE_MISSING", "The candidate was not created.")
        self._journal("validated")
        self.guard_destination_bindings()
        self.verify_inputs(relocations)
        if content_digest(self.destination) != self.initial:
            raise PlainEDAError(
                "DESTINATION_CHANGED",
                "The destination changed during the operation.",
                str(self.destination),
            )
        self.destination.parent.mkdir(parents=True, exist_ok=True)
        if self.directory.stat().st_dev != self.destination.parent.stat().st_dev:
            raise PlainEDAError(
                "CROSS_VOLUME_PUBLICATION", "Staging and destination must share a volume."
            )
        self._journal("publishing")
        self._guard_destination_bindings()
        if content_digest(self.staged) != self.published:
            raise PlainEDAError("CANDIDATE_CHANGED", "The validated candidate changed.")
        if self.destination.exists():
            self._guard_destination_bindings()
            os.replace(self.destination, self.backup)
            self.previous_retained = True
            self._journal("previous_retained")
            self._guard_destination_bindings()
            if content_digest(self.backup) != self.initial:
                self._guard_destination_bindings()
                os.replace(self.backup, self.destination)
                self.previous_retained = False
                raise PlainEDAError(
                    "DESTINATION_CHANGED", "Concurrent edits were preserved; retry the operation."
                )
        try:
            self._guard_destination_bindings()
            os.replace(self.staged, self.destination)
            self.destination_mutated = True
        except BaseException:
            if self.backup.exists() and not self.destination.exists():
                self._guard_destination_bindings()
                os.replace(self.backup, self.destination)
                self.previous_retained = False
            raise
        self._guard_destination_bindings()
        if content_digest(self.destination) != self.published:
            self._journal("rollback_conflict")
            raise PlainEDAError("CANDIDATE_CHANGED", "Published content changed during the rename.")
        self.verify_inputs((*relocations, (self.destination, self.backup)))
        self._journal("committed")
        self._guard_destination_bindings()
        if not self.keep_previous and self.group is None:
            self.discard_previous()

    def discard_previous(self) -> None:
        self._guard_destination_bindings()
        if not self.backup.exists():
            return
        try:
            if content_digest(self.backup) != self.initial:
                raise PlainEDAError(
                    "PREVIOUS_GENERATION_CHANGED",
                    "The previous generation changed after the destination was replaced.",
                    str(self.backup),
                )
            self._guard_destination_bindings()
            if self.backup.is_dir():
                shutil.rmtree(self.backup)
            else:
                self.backup.unlink()
            self.previous_retained = False
        except (OSError, PlainEDAError) as error:
            if isinstance(error, PlainEDAError) and error.diagnostic.code == "DESTINATION_CHANGED":
                raise
            raise PlainEDAError(
                "POST_COMMIT_PREVIOUS_CLEANUP_FAILED",
                "The new generation is durably published, but cleanup of the previous "
                "generation failed.",
                str(self.backup),
                "The current destination is already published. Inspect the previous path "
                "before retrying.",
            ) from error

    def join_group(self, identity: str) -> None:
        if (
            str(UUID(identity)) != identity
            or self.phase != "staging"
            or self.group is not None
            or self.writer is None
            or not self.writer.owns()
        ):
            raise PlainEDAError("PUBLICATION_GROUP_STATE", "Only owned staging can join a group.")
        self.group = identity
        self._journal(self.phase)

    def rollback(self) -> None:
        """Restore a committed generation while its writer lock is still owned."""
        if self.phase != "committed":
            raise PlainEDAError("ROLLBACK_NOT_OWNED", "This publication cannot be rolled back.")
        self._restore_published()

    def _restore_published(self) -> None:
        if self.published is None or self.writer is None:
            raise PlainEDAError("ROLLBACK_NOT_OWNED", "This publication cannot be rolled back.")
        for attempt in range(6):
            self._guard_destination_bindings()
            if not self.writer.owns():
                raise PlainEDAError("ROLLBACK_NOT_OWNED", "This publication cannot be rolled back.")
            if (
                content_digest(self.destination) != self.published
                or content_digest(self.backup) != self.initial
            ):
                self._journal("rollback_conflict")
                raise PlainEDAError(
                    "ROLLBACK_CONFLICT",
                    "Concurrent destination edits were preserved.",
                    str(self.destination),
                    "Inspect the retained previous and candidate generations.",
                )
            self._journal("rollback_pending")
            self._guard_destination_bindings()
            try:
                os.replace(self.destination, self.staged)
                break
            except PermissionError as error:
                if getattr(error, "winerror", None) != 32 or attempt == 5:
                    raise
                time.sleep(0.01 * 2**attempt)
        self._guard_destination_bindings()
        if content_digest(self.staged) != self.published:
            if not self.destination.exists():
                self._guard_destination_bindings()
                os.replace(self.staged, self.destination)
                self.destination_mutated = True
            self._journal("rollback_conflict")
            raise PlainEDAError("ROLLBACK_CONFLICT", "Concurrent destination edits were preserved.")
        if self.backup.exists():
            if self.destination.exists():
                self._journal("rollback_conflict")
                raise PlainEDAError("ROLLBACK_CONFLICT", "A new destination was preserved.")
            self._guard_destination_bindings()
            os.rename(self.backup, self.destination)
            self.previous_retained = False
        self._guard_destination_bindings()
        self.destination_mutated = False
        self._journal("rolled_back")
        self._guard_destination_bindings()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        completed = False
        try:
            if self.phase not in {"committed", "rolled_back", "rollback_conflict"}:
                self._guard_destination_bindings()
                if (
                    self.published is not None
                    and not self.staged.exists()
                    and self.destination.exists()
                ):
                    self._restore_published()
                if self.backup.exists() and not self.destination.exists():
                    if content_digest(self.backup) != self.initial:
                        self._journal("rollback_conflict")
                        raise PlainEDAError(
                            "ROLLBACK_CONFLICT", "Changed previous content was kept."
                        )
                    self._guard_destination_bindings()
                    os.rename(self.backup, self.destination)
                    self.previous_retained = False
                self._guard_destination_bindings()
                self._journal("aborted")
            completed = True
        finally:
            if self.writer is not None:
                self.writer.release(remove=completed)


def copy_package(source: Path, destination: Path) -> None:
    """Copy an already checked package into an owned empty candidate directory."""
    before = content_digest(source)
    shutil.copytree(source, destination, symlinks=True)
    copied = content_digest(destination)
    after = content_digest(source)
    if before != copied or before != after:
        raise PlainEDAError(
            "INPUT_CHANGED", "The package changed while it was being copied.", str(source)
        )
