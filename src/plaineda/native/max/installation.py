"""Create a user-scoped Max extension with an explicit shared-core command."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.publication_group import PublicationGroup
from plaineda.core.transactions import Publication, content_digest


@dataclass(frozen=True)
class Installation:
    directory: Path
    startup: Path


def sources(checkout: Path | None) -> Path:
    root = checkout / "src/extensions/3dsmax" if checkout else Path(__file__).parent / "host"
    if not all((root / name).is_file() for name in ("plaineda_max.py", "plaineda_ui.py")):
        raise PlainEDAError(
            "MAX_EXTENSION_MISSING", "The Max extension is missing from this build."
        )
    return root


def install(
    destination: Path,
    state: Path,
    checkout: Path | None,
    *,
    replace: bool = False,
    startup: Path | None = None,
) -> Installation:
    if (
        destination.is_symlink()
        or destination.is_junction()
        or (startup is not None and (startup.is_symlink() or startup.is_junction()))
    ):
        raise PlainEDAError("SYMLINK_NOT_ALLOWED", "Cannot install through a linked destination.")
    destination = destination.resolve()
    startup = startup.resolve() if startup is not None else None
    if startup is not None and (
        startup.is_relative_to(destination) or destination.is_relative_to(startup)
    ):
        raise PlainEDAError(
            "MAX_STARTUP_OVERLAP", "The external startup must be outside the extension."
        )
    source = sources(checkout)
    if startup is not None and startup.exists():
        if not startup.read_text(encoding="utf-8").startswith("-- PlainEDA managed startup\n"):
            raise PlainEDAError("MAX_STARTUP_CONFLICT", "The startup file has another owner.")
        if not replace:
            raise PlainEDAError("DESTINATION_EXISTS", "Use --replace to update the Max extension.")
    entry = str((checkout / "plaineda.py").resolve()) if checkout else None
    configuration = {
        "schema": "plaineda/max-installation/1",
        "python": sys.executable,
        "entry": entry,
    }
    bootstrap = """# PlainEDA managed startup. Geometry is edited through public Max APIs.
import json
from pathlib import Path
import sys
root = Path(__file__).resolve().parent
if str(root) not in sys.path:
    sys.path.insert(0, str(root))
config = json.loads((root / "configuration.json").read_text(encoding="utf-8"))
import plaineda_max
import plaineda_ui
plaineda_max.configure(config["python"], config["entry"])
plaineda_ui.register()
"""
    inputs = tuple(
        (source / name, content_digest(source / name))
        for name in ("plaineda_max.py", "plaineda_ui.py")
    )
    publication = Publication(destination, state, replace=replace, inputs=inputs)
    registration = Publication(startup, state, replace=replace) if startup is not None else None
    publications = (publication, registration) if registration is not None else (publication,)
    with PublicationGroup(publications) as group:
        publication.staged.mkdir()
        for name in ("plaineda_max.py", "plaineda_ui.py"):
            (publication.staged / name).write_bytes((source / name).read_bytes())
        (publication.staged / "configuration.json").write_text(
            json.dumps(configuration, indent=2) + "\n", encoding="utf-8"
        )
        (publication.staged / "startup.py").write_text(bootstrap, encoding="utf-8")
        launcher = "-- PlainEDA managed startup\nPython.ExecuteFile " + json.dumps(
            (destination / "startup.py").as_posix()
        )
        (publication.staged / "PlainEDA.ms").write_text(launcher + "\n", encoding="utf-8")
        if registration is not None:
            registration.staged.write_text(launcher + "\n", encoding="utf-8")
        group.commit()
    return Installation(destination, startup or destination / "PlainEDA.ms")


def default_directory() -> Path:
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        raise PlainEDAError("MAX_PROFILE_UNAVAILABLE", "Choose a Max user startup directory.")
    return Path(local) / "Autodesk/3dsMax/2026 - 64bit/ENU/scripts/startup/PlainEDA"
