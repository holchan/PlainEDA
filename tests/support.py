"""Provide isolated test storage with inherited filesystem permissions."""

import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from shutil import rmtree
from uuid import uuid4


def directory_junction(link: Path, target: Path) -> None:
    """Create a private Windows junction for real path-boundary regressions."""

    def quote(path: Path) -> str:
        return "'" + str(path).replace("'", "''") + "'"

    subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "New-Item -ItemType Junction -Path "
            + quote(link)
            + " -Target "
            + quote(target)
            + " -ErrorAction Stop | Out-Null",
        ],
        capture_output=True,
        text=True,
        check=True,
    )


@contextmanager
def temporary_directory() -> Iterator[Path]:
    """Own and clean one directory inside the repository's ignored test state."""
    state = Path(__file__).resolve().parents[1] / ".plaineda/tests"
    state.mkdir(parents=True, exist_ok=True)
    directory = state / str(uuid4())
    # Inherit the workspace ACL; Windows mkdir(mode=0o700) can exclude restricted tokens.
    directory.mkdir()
    try:
        yield directory
    finally:
        if not directory.resolve().is_relative_to(state.resolve()):
            raise RuntimeError("Test cleanup escaped its owned state directory.")
        rmtree(directory)
