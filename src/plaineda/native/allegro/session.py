"""Serialize PlainEDA's native sessions; OS locks release automatically on exit."""

from __future__ import annotations

import errno
import hashlib
import os
import tempfile
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from threading import BoundedSemaphore, Condition, Event, Lock

if os.name == "nt":
    import ctypes
    from ctypes import wintypes
else:
    import fcntl

from plaineda.core.diagnostics import PlainEDAError


@contextmanager
def _windows_lock(key: str, timeout: int) -> Generator[None]:
    """The desktop's installation mutex is independent of per-worker TEMP paths."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateMutexW
    create.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    create.restype = wintypes.HANDLE
    wait = kernel.WaitForSingleObject
    wait.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    wait.restype = wintypes.DWORD
    release = kernel.ReleaseMutex
    release.argtypes = (wintypes.HANDLE,)
    release.restype = wintypes.BOOL
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    handle = create(None, False, "Local\\PlainEDA.Native." + key)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    acquired = False
    started = time.monotonic()
    try:
        while True:
            verdict = wait(handle, 100)
            if verdict in {0, 0x80}:  # Acquired, or abandoned by an exited process.
                acquired = True
                break
            if verdict != 0x102:
                raise ctypes.WinError(ctypes.get_last_error())
            if time.monotonic() - started >= timeout:
                raise PlainEDAError(
                    "NATIVE_SESSION_BUSY", "Another PlainEDA native session is still running."
                )
        yield
    finally:
        if acquired:
            release(handle)
        close(handle)


class Lease:
    """Bounded admission under one installation lock, owned by a worker pool."""

    def __init__(self, installation: Path, jobs: int):
        self.installation = installation.resolve()
        self.cancelled = Event()
        self._slots = BoundedSemaphore(jobs)
        self._guard = Condition()
        self._closed = False
        self._active = 0
        self._publication = Lock()

    def cancel(self) -> None:
        """Cancellation and final publication have one ordered boundary."""
        with self._publication:
            self.cancelled.set()

    @contextmanager
    def publication(self) -> Generator[None]:
        with self._publication:
            if self.cancelled.is_set():
                raise PlainEDAError("CANCELLED", "The native worker pool was interrupted.")
            yield

    def close(self) -> None:
        self.cancel()
        with self._guard:
            self._closed = True
            while self._active:
                self._guard.wait()

    @contextmanager
    def borrow(self, installation: Path, timeout: int) -> Generator[None]:
        if installation.resolve() != self.installation:
            raise PlainEDAError(
                "NATIVE_POOL_INSTALLATION", "Worker installation differs from its lease."
            )
        started = time.monotonic()
        while True:
            with self._guard:
                if self._closed:
                    raise PlainEDAError("NATIVE_POOL_CLOSED", "The native worker pool has closed.")
            if self.cancelled.is_set():
                raise PlainEDAError("CANCELLED", "The native worker pool was interrupted.")
            if self._slots.acquire(timeout=0.1):
                break
            if time.monotonic() - started >= timeout:
                raise PlainEDAError("NATIVE_SESSION_BUSY", "No native worker became available.")
        entered = False
        try:
            with self._guard:
                if self._closed or self.cancelled.is_set():
                    raise PlainEDAError("CANCELLED", "The native worker pool was interrupted.")
                self._active += 1
                entered = True
            yield
        finally:
            with self._guard:
                if entered:
                    self._active -= 1
                    self._guard.notify_all()
            self._slots.release()


@contextmanager
def session(installation: Path, timeout: int, lease: Lease | None = None) -> Generator[None]:
    if lease is not None:
        with lease.borrow(installation, timeout):
            yield
        return
    key = hashlib.sha256(str(installation.resolve()).casefold().encode()).hexdigest()
    if os.name == "nt":
        with _windows_lock(key, timeout):
            yield
        return
    root = Path(tempfile.gettempdir()) / "plaineda-native"
    root.mkdir(exist_ok=True)
    path = root / f"{key}.lock"
    if root.is_symlink() or root.is_junction() or path.is_symlink() or path.is_junction():
        raise PlainEDAError("NATIVE_LOCK_LINK", "The native session lock cannot use a link.")
    with path.open("a+b") as stream:
        if stream.seek(0, os.SEEK_END) == 0:
            stream.write(b"0")
            stream.flush()
        started = time.monotonic()
        while True:
            try:
                stream.seek(0)
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                    raise
                if time.monotonic() - started >= timeout:
                    raise PlainEDAError(
                        "NATIVE_SESSION_BUSY", "Another PlainEDA native session is still running."
                    ) from exc
                time.sleep(0.1)
        try:
            yield
        finally:
            stream.seek(0)
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
