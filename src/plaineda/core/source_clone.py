"""Copy declared owned sources while retaining intentional shared dependencies."""

from __future__ import annotations

import errno
import hashlib
import os
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from plaineda.core.composition import field_part, field_path, lookup, relationship
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, dumps, sequence, table, text
from plaineda.core.source_graph import Compose, File, Snapshot, SourceGraph
from plaineda.core.source_graph import source as source_value
from plaineda.core.source_text import patch_strings
from plaineda.core.values import CanonicalPath

type Relocate = Callable[[str, str], str]
type Visit = Callable[[Value], Value]

_WINDOWS_DIRECTORY_ACCESS = 0x0001 | 0x0080
_WINDOWS_DIRECTORY_SHARE = 0x00000001 | 0x00000002  # Deliberately excludes FILE_SHARE_DELETE.
_WINDOWS_OPEN_EXISTING = 3
_WINDOWS_DIRECTORY_FLAGS = 0x02000000 | 0x00200000
_WINDOWS_ATTRIBUTE_DIRECTORY = 0x00000010
_WINDOWS_ATTRIBUTE_REPARSE_POINT = 0x00000400
_LITERAL_FIELDS = frozenset({"properties", "defaults", "values", "settings"})


@dataclass(frozen=True)
class Rewritten:
    document: Table
    handled: frozenset[str] = frozenset()


type DocumentRewriter = Callable[[Table, Relocate, Visit], Rewritten]


def staging_member_path(root: Path, relative: str) -> Path:
    """Return one confined package member, refusing traversal through links."""
    canonical = CanonicalPath(relative).value
    root = Path(os.path.abspath(root))
    path = root.joinpath(*PurePosixPath(canonical).parts)
    for candidate in reversed((path, *path.parents)):
        if candidate.is_symlink() or candidate.is_junction():
            raise PlainEDAError(
                "SYMLINK_NOT_ALLOWED",
                "A staged package cannot write through a symlink or junction.",
                str(candidate),
            )
    resolved_root = root.resolve()
    if not path.resolve().is_relative_to(resolved_root):
        raise PlainEDAError(
            "PATH_ESCAPE", "A package member resolves outside its staging directory.", relative
        )
    return path


class StagingTree:
    """Create package members through stable, link-free directory handles."""

    def __init__(self, root: Path):
        self.root = root
        self._windows = os.name == "nt"
        self._api: Any = None
        self._handles: list[int] = []
        self._directories: dict[Path, int] = {}
        self._written: list[tuple[Path, str, int]] = []

    def open(self) -> None:
        if self._windows:
            self._open_windows_chain()
        else:
            self._open_posix_chain()

    def close(self) -> None:
        if self._windows:
            if self._api is not None:
                for handle in reversed(self._handles):
                    self._api.CloseHandle(handle)
        else:
            for handle in reversed(self._handles):
                os.close(handle)
        self._handles.clear()
        self._directories.clear()

    def ensure_parent(self, relative: str) -> None:
        current = self.root
        for component in PurePosixPath(relative).parts[:-1]:
            child = current / component
            if child not in self._directories:
                parent_handle = self._directories[current]
                if self._windows:
                    self._ensure_windows_directory(child)
                    child_handle = self._open_windows_directory(child)
                else:
                    child_handle = self._open_posix_directory(component, parent_handle, child)
                self._directories[child] = child_handle
            current = child

    def write_member(self, relative: str, payload: bytes) -> None:
        parts = PurePosixPath(relative).parts
        parent = self.root.joinpath(*parts[:-1])
        name = parts[-1]
        parent_handle = self._directories[parent]
        if self._windows:
            path = parent / name
            try:
                stream = path.open("xb")
            except FileExistsError as exc:
                raise PlainEDAError(
                    "DESTINATION_EXISTS",
                    "A clone cannot overwrite an existing staged member.",
                    str(path),
                ) from exc
            self._written.append((parent, name, parent_handle))
            with stream:
                stream.write(payload)
            return

        no_follow = getattr(os, "O_NOFOLLOW", None)
        if no_follow is None or os.open not in os.supports_dir_fd:
            raise PlainEDAError(
                "SYMLINK_NOT_ALLOWED",
                "This platform cannot safely create staged files through directory handles.",
                str(parent),
            )
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | no_follow
        try:
            descriptor = os.open(name, flags, 0o666, dir_fd=parent_handle)
        except FileExistsError as exc:
            raise PlainEDAError(
                "DESTINATION_EXISTS",
                "A clone cannot overwrite an existing staged member.",
                str(parent / name),
            ) from exc
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise PlainEDAError(
                    "SYMLINK_NOT_ALLOWED",
                    "A staged package cannot write through a symlink or junction.",
                    str(parent / name),
                ) from exc
            raise
        self._written.append((parent, name, parent_handle))
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)

    def remove_written(self) -> None:
        for parent, name, parent_handle in reversed(self._written):
            if self._windows:
                (parent / name).unlink(missing_ok=True)
            else:
                with suppress(FileNotFoundError):
                    os.unlink(name, dir_fd=parent_handle)
        self._written.clear()

    def _open_windows_chain(self) -> None:
        import ctypes
        from ctypes import wintypes

        self._api = ctypes.WinDLL("kernel32", use_last_error=True)
        self._api.CreateFileW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        self._api.CreateFileW.restype = wintypes.HANDLE
        self._api.CreateDirectoryW.argtypes = [wintypes.LPCWSTR, wintypes.LPVOID]
        self._api.CreateDirectoryW.restype = wintypes.BOOL
        self._api.GetFileInformationByHandleEx.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
        ]
        self._api.GetFileInformationByHandleEx.restype = wintypes.BOOL
        self._api.CloseHandle.argtypes = [wintypes.HANDLE]
        self._api.CloseHandle.restype = wintypes.BOOL

        anchor = Path(self.root.anchor)
        self._directories[anchor] = self._open_windows_directory(anchor)
        current = anchor
        for component in self.root.parts[len(anchor.parts) :]:
            child = current / component
            self._ensure_windows_directory(child)
            self._directories[child] = self._open_windows_directory(child)
            current = child

    def _ensure_windows_directory(self, path: Path) -> None:
        import ctypes

        if self._api.CreateDirectoryW(_extended_windows_path(path), None):
            return
        error = ctypes.get_last_error()
        if error not in {80, 183}:
            raise OSError(error, "Could not create a staged directory.", str(path))

    def _open_windows_directory(self, path: Path) -> int:
        import ctypes
        from ctypes import wintypes

        handle = self._api.CreateFileW(
            _extended_windows_path(path),
            _WINDOWS_DIRECTORY_ACCESS,
            _WINDOWS_DIRECTORY_SHARE,
            None,
            _WINDOWS_OPEN_EXISTING,
            _WINDOWS_DIRECTORY_FLAGS,
            None,
        )
        invalid = ctypes.c_void_p(-1).value
        if handle is None or handle == invalid:
            error = ctypes.get_last_error()
            raise OSError(error, "Could not lock a staged directory.", str(path))

        class FileAttributeTagInfo(ctypes.Structure):
            _fields_ = [("attributes", wintypes.DWORD), ("tag", wintypes.DWORD)]

        info = FileAttributeTagInfo()
        if not self._api.GetFileInformationByHandleEx(
            handle, 9, ctypes.byref(info), ctypes.sizeof(info)
        ):
            error = ctypes.get_last_error()
            self._api.CloseHandle(handle)
            raise OSError(error, "Could not inspect a staged directory.", str(path))
        if info.attributes & _WINDOWS_ATTRIBUTE_REPARSE_POINT:
            self._api.CloseHandle(handle)
            raise PlainEDAError(
                "SYMLINK_NOT_ALLOWED",
                "A staged package cannot write through a symlink or junction.",
                str(path),
            )
        if not info.attributes & _WINDOWS_ATTRIBUTE_DIRECTORY:
            self._api.CloseHandle(handle)
            raise PlainEDAError(
                "DESTINATION_EXISTS", "A clone member parent is occupied by a file.", str(path)
            )
        result = int(handle)
        self._handles.append(result)
        return result

    def _open_posix_chain(self) -> None:
        no_follow = getattr(os, "O_NOFOLLOW", None)
        directory = getattr(os, "O_DIRECTORY", None)
        if (
            no_follow is None
            or directory is None
            or os.open not in os.supports_dir_fd
            or os.mkdir not in os.supports_dir_fd
        ):
            raise PlainEDAError(
                "SYMLINK_NOT_ALLOWED",
                "This platform cannot safely create staged files through directory handles.",
                str(self.root),
            )
        flags = os.O_RDONLY | directory | no_follow
        anchor = Path(self.root.anchor)
        descriptor = os.open(str(anchor), flags)
        self._handles.append(descriptor)
        self._directories[anchor] = descriptor
        current = anchor
        for component in self.root.parts[len(anchor.parts) :]:
            child = current / component
            child_descriptor = self._open_posix_directory(
                component, self._directories[current], child
            )
            self._directories[child] = child_descriptor
            current = child

    def _open_posix_directory(self, component: str, parent: int, path: Path) -> int:
        no_follow = getattr(os, "O_NOFOLLOW", None)
        directory = getattr(os, "O_DIRECTORY", None)
        if not isinstance(no_follow, int) or not isinstance(directory, int):
            raise PlainEDAError(
                "SYMLINK_NOT_ALLOWED",
                "This platform cannot safely create staged files through directory handles.",
                str(path),
            )
        with suppress(FileExistsError):
            os.mkdir(component, dir_fd=parent)
        try:
            descriptor = os.open(component, os.O_RDONLY | directory | no_follow, dir_fd=parent)
        except OSError as exc:
            if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
                raise PlainEDAError(
                    "SYMLINK_NOT_ALLOWED",
                    "A staged package cannot write through a symlink or junction.",
                    str(path),
                ) from exc
            raise
        self._handles.append(descriptor)
        return descriptor


# Compatibility for internal tests that intercept the writer while other core
# modules use the non-private name for this shared safe staging primitive.
_StagingTree = StagingTree


def _extended_windows_path(path: Path) -> str:
    value = str(path)
    if value.startswith("\\\\?\\"):
        return value
    if value.startswith("\\\\"):
        return "\\\\?\\UNC\\" + value[2:]
    return "\\\\?\\" + value


@dataclass(frozen=True)
class Clone:
    """A guarded package candidate, ready for the caller's publication transaction."""

    root: str
    files: tuple[tuple[str, bytes], ...]
    snapshot: Snapshot

    def write(self, target: Path) -> None:
        self.snapshot.verify()
        root = Path(os.path.abspath(target))
        if not self.files:
            raise PlainEDAError("INVALID_CLONE", "A clone must contain at least one file.")
        root_name = CanonicalPath(self.root).value
        if "/" in root_name:
            raise PlainEDAError("INVALID_CLONE", "A clone root must be a file name.", self.root)
        names: set[str] = set()
        paths: list[Path] = []
        root_members = 0
        for relative, payload in self.files:
            path = staging_member_path(root, relative)
            canonical = CanonicalPath(relative).value
            folded = canonical.casefold()
            if folded in names:
                raise PlainEDAError(
                    "CLONE_PATH_COLLISION", "Clone members select the same package path.", relative
                )
            if type(payload) is not bytes:
                raise PlainEDAError(
                    "INVALID_CLONE", "Clone member payloads must be bytes.", relative
                )
            if path.exists():
                raise PlainEDAError(
                    "DESTINATION_EXISTS",
                    "A clone cannot overwrite an existing staged member.",
                    str(path),
                )
            for parent in path.parents:
                if parent == root.parent:
                    break
                if parent.exists() and not parent.is_dir():
                    raise PlainEDAError(
                        "DESTINATION_EXISTS",
                        "A clone member parent is occupied by a file.",
                        str(parent),
                    )
            names.add(folded)
            paths.append(path)
            if canonical == root_name:
                root_members += 1
        if root_members != 1:
            raise PlainEDAError(
                "INVALID_CLONE", "A clone must contain exactly one file matching its root name."
            )
        for name in names:
            parts = name.split("/")
            if any("/".join(parts[:index]) in names for index in range(1, len(parts))):
                raise PlainEDAError(
                    "CLONE_PATH_COLLISION",
                    "A clone file cannot also be a parent directory.",
                    name,
                )
        tree = StagingTree(root)
        try:
            tree.open()
            for relative, _payload in self.files:
                tree.ensure_parent(relative)
            for relative, payload in self.files:
                tree.write_member(relative, payload)
            for relative, _payload in self.files:
                staging_member_path(root, relative)
            self.snapshot.verify()
        except BaseException:
            tree.remove_written()
            raise
        finally:
            tree.close()


def clone(
    graph: SourceGraph,
    source: Path,
    destination: Path,
    *,
    identity: str,
    name: str,
    owned_directory: str = "",
    rewrite_document: DocumentRewriter | None = None,
    snapshot: Snapshot | None = None,
    root_document: Table | None = None,
) -> Clone:
    """Preserve package boundaries; ownership comes exclusively from typed graph edges.

    A caller publishing a standalone root file can reserve a sidecar directory for
    its copied children. Directory publications need no prefix. Assets belong to
    their declaring source; assets reached only through Ref remain shared too.
    A scoped snapshot and root document can materialize an Inline owned artifact
    without cloning unrelated children of its containing source.
    """
    source, destination = source.resolve(), destination.resolve()
    if owned_directory:
        CanonicalPath(owned_directory)
    snapshot = snapshot if snapshot is not None else graph.snapshot()
    snapshot.verify()
    owned = snapshot.owned_sources(source)
    assets: set[Path] = set()
    assets.update(
        Path(edge.target)
        for edge in snapshot.edges
        if edge.relationship == "asset" and Path(edge.owner) in owned
    )
    paths: dict[Path, Path] = {source: destination}
    for path in sorted((owned | assets) - {source}):
        relative = (
            path.relative_to(source.parent)
            if path.is_relative_to(source.parent)
            else Path("owned")
            / hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:12]
            / path.name
        )
        # Standalone-file publication reserves a named owned-source bundle.
        # Re-cloning replaces that wrapper, rather than nesting it every generation.
        if owned_directory and relative.parts[0] == source.stem + ".sources":
            relative = Path(*relative.parts[1:])
        paths[path] = destination.parent / owned_directory / relative
    targets = [str(path).casefold() for path in paths.values()]
    if len(set(targets)) != len(targets):
        raise PlainEDAError("CLONE_PATH_COLLISION", "Owned sources select the same destination.")

    def locator(value: str, owner: Path, target: Path, kind: str) -> str:
        if not value:
            return value
        # Provider qualification is preserved verbatim. It never denotes ownership.
        prefix, separator, _ = value.partition(":")
        if separator and len(prefix) > 1 and not Path(value).is_absolute():
            if kind == "file":
                File(value)
            if kind in {"ref", "compose"}:
                return value
        selected = graph.locator(value, owner)
        if kind in {"file", "asset"}:
            if selected not in paths:
                raise PlainEDAError(
                    "CLONE_OWNERSHIP_MISMATCH",
                    "An owned source is absent from the resolved closure.",
                    f"{owner}: {value}",
                )
            selected = paths[selected]
        elif kind == "compose" and selected in paths:
            selected = paths[selected]
        else:
            selected = graph.location(selected)
        if graph.locator(value, target) == selected:
            # Keep authored spelling whenever it still selects the required source:
            # absolute shared refs and unchanged relative scopes need no relocation.
            return value
        try:
            result = Path(os.path.relpath(selected, target.parent)).as_posix()
        except ValueError:
            if kind in {"file", "asset"}:
                raise PlainEDAError(
                    "CLONE_OWNERSHIP_MISMATCH", "Owned files must stay portable."
                ) from None
            result = selected.as_posix()
        return result

    def rewrite(
        value: Value, owner: Path, target: Path, relocation: Relocate | None = None
    ) -> Value:
        relocate: Relocate = relocation or (
            lambda selected, kind: locator(selected, owner, target, kind)
        )
        if isinstance(value, tuple):
            return tuple(rewrite(row, owner, target, relocation) for row in value)
        if not isinstance(value, Table):
            return value
        if relationship(value) and value.get("compose") is None:
            kind = "file" if value.get("file") is not None else "ref"
            if value.get(kind) is not None:
                return value.with_field(kind, relocate(text(value.require(kind)), kind))
        adapted = (
            rewrite_document(
                value,
                relocate,
                lambda child: rewrite(child, owner, target, relocation),
            )
            if rewrite_document is not None
            else Rewritten(value)
        )
        result = adapted.document

        def rewrite_set(field: str, payload: Value) -> Value:
            fields = field_path(field)
            if any(field_part(part)[0] in _LITERAL_FIELDS for part in fields):
                return payload
            if (
                relocation is None
                and isinstance(payload, str)
                and field_part(fields[-1])[0] in {"file", "ref", "source", "convert_file"}
            ):
                selected = source_value(value)
                if isinstance(selected, Compose):
                    resolved, _ = graph.composition_resolution(selected, owner)
                    if lookup(resolved, fields) == payload:
                        # Classify the selected field without relocating equal siblings.
                        contextual = table(
                            rewrite(
                                resolved,
                                owner,
                                target,
                                lambda selected, kind: (
                                    f"{kind}:{selected}" if selected == payload else selected
                                ),
                            )
                        )
                        classified = text(lookup(contextual, fields))
                        return (
                            relocate(payload, classified.partition(":")[0])
                            if classified != payload
                            else payload
                        )
            return rewrite(payload, owner, target, relocation)

        for key, child in adapted.document.entries:
            if key in adapted.handled or (
                key in _LITERAL_FIELDS
                and not (
                    key == "properties"
                    and value.get("schema") == "plaineda/board/1"
                    and isinstance(child, Table)
                    and relationship(child)
                )
            ):
                continue
            if key == "compose":
                operations: list[Table] = []
                for raw in sequence(child):
                    operation = table(raw)
                    if operation.get("set") is not None:
                        operation = operation.with_field(
                            "set",
                            Table(
                                tuple(
                                    (
                                        field,
                                        rewrite_set(field, payload),
                                    )
                                    for field, payload in table(operation.require("set")).entries
                                )
                            ),
                        )
                    else:
                        operation = table(rewrite(operation, owner, target, relocation))
                    if operation.get("source") is not None:
                        operation = operation.with_field(
                            "source",
                            relocate(
                                text(operation.require("source")),
                                "compose",
                            ),
                        )
                    operations.append(operation)
                result = result.with_field(key, tuple(operations))
            else:
                result = result.with_field(key, rewrite(child, owner, target, relocation))
        return result

    files: list[tuple[str, bytes]] = []
    for path, target in sorted(paths.items(), key=lambda item: str(item[1])):
        if path in owned:
            raw = (
                root_document
                if path == source and root_document is not None
                else graph.document(path)
            )
            if path == source and (relationship(raw) or not raw.get("schema")):
                raise PlainEDAError(
                    "CLONE_ROOT_RELATION",
                    "Select a complete artifact source as the template.",
                    str(path),
                )
            document = table(rewrite(raw, path, target))
            if path == source:
                document = document.with_field("id", identity).with_field("name", name)
            if path == source and root_document is not None:
                # A selected Inline owned artifact has no standalone source text
                # to patch. Its declared children still use ordinary graph cloning.
                payload = dumps(document).encode("utf-8")
            else:
                payload = patch_strings(
                    graph.read_bytes(path).decode("utf-8"), raw, document
                ).encode("utf-8")
        else:
            payload = graph.read_bytes(path)
        files.append((target.relative_to(destination.parent).as_posix(), payload))
    snapshot.verify()
    return Clone(destination.name, tuple(files), snapshot)
