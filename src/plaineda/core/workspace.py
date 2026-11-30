"""Create and discover workspaces without depending on Git or a CAD runtime."""

from __future__ import annotations

import json
import os
import re
import tomllib
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import cast
from uuid import UUID

from plaineda.core.diagnostics import PlainEDAError

MANIFEST = "plaineda.toml"
SCHEMA = "plaineda/workspace/1"
_RESERVED = re.compile(r"^(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³]|CONIN\$|CONOUT\$)(?:\.|$)", re.I)


class WorkspaceError(PlainEDAError):
    """Report an invalid workspace without changing its files."""

    def __init__(
        self,
        message: str,
        location: str = "",
        remedy: str = "",
        code: str = "WORKSPACE_CONFIGURATION_INVALID",
    ) -> None:
        super().__init__(code, message, location, remedy)


@dataclass(frozen=True)
class WorkspacePaths:
    """Name workspace-owned locations using portable relative paths."""

    library: str = "library"
    design: str = "design"
    project: str = "project"
    analysis: str = "analysis"
    native: str = "native"
    state: str = ".plaineda"

    def items(self) -> tuple[tuple[str, str], ...]:
        """Return locations in their stable declaration order."""
        return (
            ("library", self.library),
            ("design", self.design),
            ("project", self.project),
            ("analysis", self.analysis),
            ("native", self.native),
            ("state", self.state),
        )


@dataclass(frozen=True)
class Mount:
    """Bind one logical library name to workspace-owned storage."""

    name: str
    path: str
    read_only: bool


@dataclass(frozen=True)
class Workspace:
    """Describe a workspace independently of its current physical location."""

    root: Path
    identity: UUID | None
    name: str
    paths: WorkspacePaths
    mounts: tuple[Mount, ...]

    @property
    def id(self) -> str | None:
        """Expose a legacy identity only when reading an older manifest."""
        return None if self.identity is None else f"workspace:{self.identity}"


def portable_path(root: Path, value: str, location: str = "") -> Path:
    """Resolve a portable path, rejecting traversal and Windows name collisions."""
    parts = value.split("/")
    if not value or any(part in ("", ".", "..") for part in parts):
        raise WorkspaceError(
            f"Invalid relative path: {value!r}",
            location=location,
            remedy="Use a nonempty workspace-relative path without traversal.",
        )
    for part in parts:
        if any(
            ord(char) < 32
            or ord(char) == 127
            or (0xD800 <= ord(char) <= 0xDFFF)
            or char in '\\:*?"<>|'
            for char in part
        ):
            raise WorkspaceError(
                f"Nonportable path: {value!r}",
                location=location,
                remedy="Use a portable workspace-relative path.",
            )
        if part.endswith((" ", ".")) or _RESERVED.match(part):
            raise WorkspaceError(
                f"Nonportable path component: {part!r}",
                location=location,
                remedy="Rename the path component to a portable Windows name.",
            )
    result = (root / value).resolve()
    if not result.is_relative_to(root.resolve()):
        raise WorkspaceError(
            f"Path escapes its workspace: {value!r}",
            location=location,
            remedy="Choose a path contained by the workspace.",
        )
    return result


def _table(value: object, required: set[str], label: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise WorkspaceError(
            f"{label} must be a table.",
            location=label,
            remedy=f"Declare {label} as a TOML table with the supported fields.",
        )
    data = cast(dict[str, object], value)
    if set(data) != required:
        missing, unknown = sorted(required - data.keys()), sorted(data.keys() - required)
        raise WorkspaceError(
            f"Invalid {label} fields; missing={missing}, unknown={unknown}.",
            location=label,
            remedy=f"Keep only the supported {label} fields and add each missing field.",
        )
    return data


def _string(value: object, label: str) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or any(
            ord(c) < 32
            or ord(c) == 127
            or (0xD800 <= ord(c) <= 0xDFFF)
            for c in value
        )
    ):
        raise WorkspaceError(
            f"{label} must be a nonempty single-line string.",
            location=label,
            remedy="Use a nonempty single-line value of the required type.",
        )
    return value


def load_workspace(root: Path) -> Workspace:
    """Validate a manifest and return typed immutable workspace configuration."""
    root = root.resolve()
    manifest = root / MANIFEST
    if not manifest.resolve().is_relative_to(root):
        raise WorkspaceError(
            "The workspace manifest points outside its workspace.",
            location=str(manifest),
            remedy="Select a workspace directory containing its manifest.",
        )
    try:
        source = manifest.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise WorkspaceError(
            f"Workspace manifest not found: {manifest}",
            location=str(manifest),
            remedy="Select the directory containing the manifest.",
            code="SOURCE_NOT_FOUND",
        ) from exc
    except UnicodeError as exc:
        raise WorkspaceError(
            f"Workspace manifest is not valid UTF-8: {exc}",
            location=str(manifest),
            remedy="Repair the manifest encoding and save it as UTF-8 TOML.",
            code="INVALID_TOML",
        ) from exc
    except OSError as exc:
        raise WorkspaceError(
            f"Cannot read workspace manifest {manifest}: {exc}",
            location=str(manifest),
            remedy="Make the selected manifest a readable regular file.",
            code="WORKSPACE_READ_FAILED",
        ) from exc
    try:
        parsed = tomllib.loads(source)
    except (tomllib.TOMLDecodeError, ValueError) as exc:
        raise WorkspaceError(
            f"Invalid TOML in workspace manifest: {exc}",
            location=str(manifest),
            remedy="Repair the manifest TOML syntax and try again.",
            code="INVALID_TOML",
        ) from exc

    try:
        return _validate_workspace(root, parsed)
    except WorkspaceError as exc:
        diagnostic = exc.diagnostic
        location = str(manifest)
        if diagnostic.location:
            location = f"{location}:{diagnostic.location}"
        raise WorkspaceError(
            diagnostic.message,
            location=location,
            remedy=diagnostic.remedy,
            code=diagnostic.code,
        ) from exc


def _validate_workspace(root: Path, parsed: dict[str, object]) -> Workspace:
    """Validate parsed manifest data while retaining authored field locations."""
    required = {"schema", "name", "paths"}
    allowed = required | {"id", "mounts"}
    missing, unknown = sorted(required - parsed.keys()), sorted(parsed.keys() - allowed)
    if missing or unknown:
        raise WorkspaceError(
            f"Invalid workspace fields; missing={missing}, unknown={unknown}.",
            location="",
            remedy="Declare schema, name and paths, and remove unknown top-level fields.",
        )
    data = parsed
    if data["schema"] != SCHEMA:
        raise WorkspaceError(
            f"Unsupported workspace schema: {data['schema']!r}",
            location="schema",
            remedy=f"Set schema to {SCHEMA!r}.",
        )
    identity: UUID | None = None
    if "id" in data:
        identifier = _string(data["id"], "id")
        try:
            identity = UUID(identifier.removeprefix("workspace:"))
        except ValueError as exc:
            raise WorkspaceError(
                "id must be workspace:<UUID>.",
                location="id",
                remedy="Use a canonical workspace:<UUID> identity or omit the legacy id.",
            ) from exc
        if identifier != f"workspace:{identity}":
            raise WorkspaceError(
                "id must use the canonical workspace:<UUID> spelling.",
                location="id",
                remedy="Use lowercase canonical UUID spelling after workspace:.",
            )
    name = _string(data["name"], "name")
    raw_paths = _table(data["paths"], {key for key, _ in WorkspacePaths().items()}, "paths")
    paths = WorkspacePaths(
        library=_string(raw_paths["library"], "paths.library"),
        design=_string(raw_paths["design"], "paths.design"),
        project=_string(raw_paths["project"], "paths.project"),
        analysis=_string(raw_paths["analysis"], "paths.analysis"),
        native=_string(raw_paths["native"], "paths.native"),
        state=_string(raw_paths["state"], "paths.state"),
    )
    resolved: list[tuple[str, Path, Path]] = []
    for key, relative in paths.items():
        path = portable_path(root, relative, f"paths.{key}")
        folded = Path(relative.casefold())
        for other_key, other, physical in resolved:
            if (
                folded.is_relative_to(other)
                or other.is_relative_to(folded)
                or path.is_relative_to(physical)
                or physical.is_relative_to(path)
            ):
                raise WorkspaceError(
                    f"Workspace paths overlap: paths.{other_key} and paths.{key}.",
                    location=f"paths.{key}",
                    remedy=(
                        f"Edit paths.{key} so it is disjoint from paths.{other_key}."
                    ),
                )
        resolved.append((key, folded, path))
        if path.exists() and not path.is_dir():
            raise WorkspaceError(
                f"Workspace location is not a directory: {relative}",
                location=f"paths.{key}",
                remedy=f"Change paths.{key} to a directory or choose another path.",
            )
    raw_mounts = data.get("mounts", [])
    if not isinstance(raw_mounts, list):
        raise WorkspaceError(
            "mounts must be an array of tables.",
            location="mounts",
            remedy="Declare mounts as an array of tables or omit it.",
        )
    mounts: list[Mount] = []
    names: set[str] = set()
    for index, value in enumerate(cast(list[object], raw_mounts)):
        mount_location = f"mounts[{index}]"
        mount = _table(value, {"name", "path", "read_only"}, mount_location)
        mount_name = _string(mount["name"], f"{mount_location}.name")
        if not re.fullmatch(r"[a-z][a-z0-9_-]*", mount_name) or mount_name in names:
            if mount_name in names:
                reason = f"Duplicate mount name: {mount_name!r}."
                remedy = "Rename this mount so every provider name is unique."
            else:
                reason = f"Invalid mount name: {mount_name!r}."
                remedy = "Use a lowercase name matching [a-z][a-z0-9_-]*."
            raise WorkspaceError(
                reason,
                location=f"{mount_location}.name",
                remedy=remedy,
            )
        mount_path = _string(mount["path"], f"{mount_location}.path")
        location = portable_path(root, mount_path, f"{mount_location}.path")
        library = portable_path(root, paths.library, "paths.library")
        if not location.is_relative_to(library):
            raise WorkspaceError(
                "Workspace v1 mounts must live inside paths.library.",
                location=f"{mount_location}.path",
                remedy=f"Move this mount below paths.library ({paths.library!r}).",
            )
        read_only = mount["read_only"]
        if not isinstance(read_only, bool):
            raise WorkspaceError(
                "mount.read_only must be a Boolean.",
                location=f"{mount_location}.read_only",
                remedy="Set read_only to true or false.",
            )
        if location.exists() and not location.is_dir():
            raise WorkspaceError(
                f"Mount is not a directory: {mount_path}",
                location=f"{mount_location}.path",
                remedy="Change the mount path to a directory or choose another path.",
            )
        mounts.append(Mount(mount_name, mount_path, read_only))
        names.add(mount_name)
    if "local" not in names:
        mounts.insert(0, Mount("local", paths.library, False))
    return Workspace(root, identity, name, paths, tuple(mounts))


def discover_workspace(
    start: Path, explicit: Path | None = None, checkout: Path | None = None
) -> Workspace | None:
    """Prefer an explicit location, the nearest manifest, then the portable default."""
    if explicit is not None:
        return load_workspace(explicit)
    start = start.resolve()
    for root in (start, *start.parents):
        if (root / MANIFEST).exists():
            return load_workspace(root)
    if checkout is not None and (checkout / "workspace" / MANIFEST).exists():
        return load_workspace(checkout / "workspace")
    return None


def initialize_workspace(root: Path, name: str | None = None) -> tuple[Workspace, bool]:
    """Initialize an empty location; preserve existing manifests and unrelated files."""
    root = root.resolve()
    name = _string(name if name is not None else root.name, "name")

    if (root / MANIFEST).exists():
        return load_workspace(root), False

    standard_names = {
        "library",
        "design",
        "project",
        "analysis",
        "native",
        ".plaineda",
        ".gitignore",
        MANIFEST,
    }
    if root.exists():
        if not root.is_dir():
            raise WorkspaceError(f"Initialization requires an empty directory: {root}")
        for child in root.iterdir():
            if child.name not in standard_names:
                raise WorkspaceError(f"Initialization requires an empty directory: {root}")

    directories = (
        "library/symbol",
        "library/footprint",
        "design/schematic",
        "design/board",
        "project",
        "analysis",
    )
    for relative in (*directories, "library", "design", "native", ".plaineda"):
        location = root / relative
        if location.exists() and not location.is_dir():
            raise WorkspaceError(f"Workspace location is not a directory: {location}")
    ignore = root / ".gitignore"
    if ignore.exists() and not ignore.is_file():
        raise WorkspaceError(f"Workspace ignore policy is not a file: {ignore}")

    contents = (
        f'schema = "{SCHEMA}"\n'
        f"name = {json.dumps(name, ensure_ascii=False)}\n\n"
        '[paths]\nlibrary = "library"\ndesign = "design"\nproject = "project"\n'
        'analysis = "analysis"\nnative = "native"\nstate = ".plaineda"\n'
    )
    created: list[tuple[Path, bool, os.stat_result]] = []

    def create_directory(path: Path) -> None:
        try:
            path.mkdir()
        except FileNotFoundError:
            create_directory(path.parent)
            create_directory(path)
        except FileExistsError:
            if not path.is_dir():
                raise WorkspaceError(f"Workspace location is not a directory: {path}") from None
        else:
            created.append((path, True, path.stat()))

    try:
        create_directory(root)
        # Claim the manifest before sharing directories with another initializer.
        with (root / MANIFEST).open("x", encoding="utf-8", newline="\n") as stream:
            created.append((root / MANIFEST, False, os.fstat(stream.fileno())))
            for relative in directories:
                create_directory(root / relative)
            try:
                ignore_stream = ignore.open("x", encoding="utf-8", newline="\n")
            except FileExistsError:
                if not ignore.is_file():
                    raise WorkspaceError(
                        f"Workspace ignore policy is not a file: {ignore}"
                    ) from None
            else:
                with ignore_stream:
                    created.append((ignore, False, os.fstat(ignore_stream.fileno())))
                    ignore_stream.write("/native/\n/.plaineda/\n")
                    ignore_stream.flush()
                    os.fsync(ignore_stream.fileno())
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
        workspace = load_workspace(root)
        return workspace, True
    except (OSError, WorkspaceError):
        for path, is_directory, identity in reversed(created):
            with suppress(OSError):
                if os.path.samestat(identity, path.stat(follow_symlinks=False)):
                    if is_directory:
                        path.rmdir()
                    else:
                        path.unlink()
        raise
