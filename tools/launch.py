"""Prepare a checkout-local Python environment and run that checkout's PlainEDA."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    """Keep bootstrap state local and preserve the caller's working directory."""
    if sys.version_info < (3, 13):  # noqa: UP036 -- Bootstrap may start on an older Python.
        print("PlainEDA requires Python 3.13 or later.", file=sys.stderr)
        return 1
    if sys.argv[1:2] == ["--_run"]:
        sys.path.insert(0, str(ROOT / "src"))
        from plaineda.cli import main as run

        return run(sys.argv[2:], checkout=ROOT)
    fingerprint = hashlib.sha256(
        json.dumps([str(ROOT), sys.executable, sys.version, "stdlib-runtime-v1"]).encode()
    ).hexdigest()[:20]
    state = ROOT / ".plaineda/runtime"
    environment = state / fingerprint
    python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    ready = environment / ".ready"
    try:
        state.mkdir(parents=True, exist_ok=True)
        if not ready.is_file() or not python.is_file():
            lock = state / f"{fingerprint}.lock"
            try:
                descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                print(
                    f"Runtime preparation is locked: {lock}\n"
                    "Wait for the other launch. After an interrupted preparation, verify no "
                    "launcher is active before removing this lock and retrying.",
                    file=sys.stderr,
                )
                return 1
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                    stream.write(f"pid={os.getpid()}\nroot={ROOT}\n")
                if not ready.is_file() or not python.is_file():
                    print(
                        "Preparing the local PlainEDA environment...", file=sys.stderr, flush=True
                    )
                    venv.EnvBuilder(with_pip=False, symlinks=False).create(environment)
                    ready.write_text(fingerprint + "\n", encoding="utf-8")
            finally:
                lock.unlink(missing_ok=True)
        return subprocess.call(
            [str(python), "-I", "-B", "-X", "utf8", str(__file__), "--_run", *sys.argv[1:]]
        )
    except OSError as exc:
        print(f"PlainEDA could not prepare its local environment: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
