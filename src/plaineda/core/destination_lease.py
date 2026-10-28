"""Serialize destination ownership across workspaces, including lock cleanup."""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from threading import Lock
from typing import cast

from plaineda.core.diagnostics import PlainEDAError

_active: set[str] = set()
_guard = Lock()

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    _kernel.CreateMutexW.restype = wintypes.HANDLE
    _kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    _kernel.WaitForSingleObject.restype = wintypes.DWORD
    _kernel.ReleaseMutex.argtypes = (wintypes.HANDLE,)
    _kernel.ReleaseMutex.restype = wintypes.BOOL
    _kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    _kernel.CloseHandle.restype = wintypes.BOOL
else:
    import fcntl


class DestinationLease:
    def __init__(self, key: str, handle: int):
        self.key, self.handle = key, handle

    @classmethod
    def acquire(cls, destination: Path) -> DestinationLease:
        key = hashlib.sha256(os.path.normcase(str(destination.resolve())).encode()).hexdigest()
        with _guard:
            if key in _active:
                raise PlainEDAError("DESTINATION_LOCKED", "Another writer owns this destination.")
            _active.add(key)
        try:
            if os.name == "nt":
                handle = cast(
                    int | None, _kernel.CreateMutexW(None, False, f"Global\\PlainEDA.{key}")
                )
                if not handle:
                    raise ctypes.WinError(ctypes.get_last_error())
                status = _kernel.WaitForSingleObject(handle, 0)
                # Abandonment releases the kernel lease, not the journal's ownership.
                if status not in (0, 0x80):
                    error = ctypes.get_last_error()
                    _kernel.CloseHandle(handle)
                    if status == 0x102:
                        raise PlainEDAError(
                            "DESTINATION_LOCKED", "Another writer owns this destination."
                        )
                    raise ctypes.WinError(error)
            else:
                root = Path(tempfile.gettempdir()) / f"plaineda-writers-{os.getuid()}"
                root.mkdir(mode=0o700, exist_ok=True)
                path = root / f"{key}.lock"
                if root.is_symlink() or path.is_symlink():
                    raise PlainEDAError("SYMLINK_NOT_ALLOWED", "A writer lease cannot be linked.")
                handle = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError as exc:
                    os.close(handle)
                    raise PlainEDAError(
                        "DESTINATION_LOCKED", "Another writer owns this destination."
                    ) from exc
            return cls(key, handle)
        except BaseException:
            with _guard:
                _active.remove(key)
            raise

    def release(self) -> None:
        if self.handle < 0:
            return
        handle, self.handle = self.handle, -1
        try:
            if os.name == "nt":
                if not _kernel.ReleaseMutex(handle):
                    raise ctypes.WinError(ctypes.get_last_error())
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)
        finally:
            if os.name == "nt":
                _kernel.CloseHandle(handle)
            else:
                os.close(handle)
            with _guard:
                _active.remove(self.key)
