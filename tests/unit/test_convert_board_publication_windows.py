"""Installed Windows Board conversion preserves directory and recovery ownership."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import tomllib
from ctypes import wintypes
from pathlib import Path

import pytest

from plaineda.board import comparison
from plaineda.board.source import load as load_board
from plaineda.board.unit_conversion import convert_board_units
from plaineda.core.transactions import content_digest
from plaineda.core.values import Units

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Real Windows sharing semantics")


def require(condition, detail):
    """Keep the acceptance checks active under optimized Python."""
    if not condition:
        raise RuntimeError(detail)


def record(directory, value):
    with (directory / "commands.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(value, default=str) + "\n")


@pytest.fixture(scope="session")
def installed(tmp_path_factory):
    directory = tmp_path_factory.getbasetemp()
    target = directory / "installed"
    command = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--no-deps",
        "--no-build-isolation",
        "--target",
        str(target),
        str(ROOT),
    ]
    result = subprocess.run(command, capture_output=True, text=True, timeout=180, check=False)
    record(
        directory,
        {
            "command": command,
            "cwd": ROOT,
            "status": result.returncode,
            "stdout": result.stdout,
            "stderr": result.stderr,
        },
    )
    require(result.returncode == 0, result.stdout + result.stderr)
    cli = target / "bin/plaineda.exe"
    require(cli.is_file(), f"Installed public CLI missing: {cli}")
    equivalence = {}
    for path in (ROOT / "src/plaineda").rglob("*.py"):
        copied = target / "plaineda" / path.relative_to(ROOT / "src/plaineda")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        require(
            copied.is_file() and hashlib.sha256(copied.read_bytes()).hexdigest() == digest,
            f"Installed source mismatch: {path}",
        )
        equivalence[str(path.relative_to(ROOT))] = digest
    (directory / "installed-equivalence.json").write_text(json.dumps(equivalence, indent=2))
    environment = dict(
        os.environ,
        PYTHONPATH=str(target),
        PYTHONNOUSERSITE="1",
        PYTHONOPTIMIZE=str(sys.flags.optimize),
    )
    return cli, environment, directory


def invoke(installed, cwd, *arguments, status=0):
    cli, environment, evidence = installed
    command = [str(cli), *map(str, arguments), "--json"]
    result = subprocess.run(
        command, cwd=cwd, env=environment, capture_output=True, text=True, timeout=60, check=False
    )
    record(
        evidence,
        {
            "command": command,
            "cwd": cwd,
            "status": result.returncode,
            "stdout": result.stdout,
            "stderr": result.stderr,
        },
    )
    require(result.returncode == status, result.stdout + result.stderr)
    return json.loads(result.stdout)


def tree(root):
    return {
        str(p.relative_to(root)): p.read_bytes() if p.is_file() else None
        for p in root.rglob("*")
        if not p.name.startswith(".plaineda-")
    }


@pytest.fixture
def package(tmp_path):
    root = tmp_path / "board"
    shutil.copytree(ROOT / "docs/examples/board/two-components-routed", root)
    (root / "fabrication-note.txt").write_bytes(b"Preserve fabrication note\r\n")
    (root / "empty-child").mkdir()
    (tmp_path / "before.json").write_text(
        json.dumps(
            {
                "directory_identity": identity(root),
                "members": {
                    name: hashlib.sha256(value).hexdigest() if value is not None else None
                    for name, value in tree(root).items()
                },
            },
            indent=2,
        )
    )
    return root


def identity(root):
    return root.stat().st_dev, root.stat().st_ino


def check_generation(installed, root, expected, directory_identity, original):
    require(identity(root) == directory_identity, "Board directory identity changed")
    require((root / "empty-child").is_dir(), "Empty child lost")
    require(
        (root / "fabrication-note.txt").read_bytes() == original["fabrication-note.txt"],
        "Fabrication note changed",
    )
    value = load_board(root / "board.toml")
    require(
        not comparison.compare_source(expected, value.value), "Complete converted geometry differs"
    )
    value.snapshot.verify()
    invoke(installed, root, "validate", "board.toml", "--portable")
    return value


@pytest.mark.parametrize("mode", ["inside", "held", "same", "copy"])
def test_installed_working_directory_and_controls(installed, package, tmp_path, mode):
    before = tree(package)
    original = load_board(package / "board.toml")
    target_units = Units("mm" if mode == "same" else "um", 4)
    expected = convert_board_units(original.value, target_units, source_only=True).board
    holder = None
    if mode == "held":
        holder = subprocess.Popen(
            [sys.executable, "-c", "import sys; print('holding', flush=True); sys.stdin.read()"],
            cwd=package,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        require(holder.stdout.readline().strip() == "holding", "Directory holder did not start")
    try:
        destination = tmp_path / "copy" if mode == "copy" else package
        directory_identity = identity(package)
        cwd = package if mode in {"inside", "same"} else tmp_path
        manifest = "board.toml" if cwd == package else package / "board.toml"
        options = ["--output", destination] if mode == "copy" else []
        reply = invoke(installed, cwd, "convert", manifest, "--unit", target_units.name, *options)
        if mode == "copy":
            require(tree(package) == before, "Output copy changed original bytes")
            require(identity(package) == directory_identity, "Output copy replaced input directory")
            directory_identity = identity(destination)
        candidate = check_generation(installed, destination, expected, directory_identity, before)
        report = Path(reply["report"])
        require(report.is_file(), "Committed conversion report missing")
        reports = list(report.parent.glob("*.toml"))
        require(reports == [report], "Expected exactly one committed report")
        if mode in {"inside", "held"}:
            data = tomllib.loads(report.read_text(encoding="utf-8"))
            for member in data["generation"]:
                require(
                    content_digest(Path(member["path"])) == member["digest"],
                    "Report does not describe the committed source generation",
                )
            require(
                {p for p in original.snapshot.owned_sources(package / "board.toml")}
                == candidate.snapshot.owned_sources(destination / "board.toml"),
                "Ownership changed",
            )
        if mode == "same":
            require(tree(package) == before, "Same-grid declaration bytes changed")
    finally:
        if holder is not None:
            holder.communicate("", timeout=10)


def windows_kernel():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    kernel.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    return kernel


def test_installed_locked_member_restores_earlier_publication(installed, package, tmp_path):
    before = tree(package)
    directory_identity = identity(package)
    kernel = windows_kernel()
    locked = package / "board.sources/routing.toml"
    handle = kernel.CreateFileW(str(locked), 0x80000000, 3, None, 3, 0, None)
    require(handle != wintypes.HANDLE(-1).value, "Could not hold real member lock")
    try:
        reply = invoke(installed, package, "convert", "board.toml", "--unit", "um", status=1)
    finally:
        kernel.CloseHandle(handle)
    require(reply["error"] == "CONVERSION_PUBLICATION_FAILED", reply)
    require(Path(reply["location"]) == locked, reply)
    require(tree(package) == before, "Locked-member failure changed prior bytes")
    require(identity(package) == directory_identity, "Failure replaced package directory")
    journals = [
        json.loads(p.read_text())
        for p in (tmp_path / ".plaineda/transactions").glob("*/journal.json")
    ]
    require(
        any(j["phase"] == "rolled_back" and Path(j["destination"]) != locked for j in journals),
        "Failure did not occur after an earlier member publication",
    )
    require(
        not list((tmp_path / ".plaineda-conversion-reports").glob("*.toml")),
        "Failure committed a report",
    )
    invoke(installed, package, "validate", "board.toml", "--portable")


@pytest.mark.parametrize("edit", [False, True])
def test_installed_interruption_recovery_and_editor_conflict(installed, package, tmp_path, edit):
    before = tree(package)
    directory_identity = identity(package)
    cli, environment, evidence = installed
    command = [str(cli), "convert", "board.toml", "--unit", "um", "--json"]
    kernel = windows_kernel()
    job = kernel.CreateJobObjectW(None, None)
    process = subprocess.Popen(
        command,
        cwd=package,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    require(
        kernel.AssignProcessToJobObject(job, int(process._handle)), "Cannot own CLI process tree"
    )
    manifest = package / "board.toml"
    watched = package / "board.sources/copper.toml"
    prior_watched = identity(watched)
    deadline = time.monotonic() + 45
    interrupted = False
    try:
        while process.poll() is None and time.monotonic() < deadline:
            try:
                changed = identity(watched) != prior_watched
            except (FileNotFoundError, PermissionError):
                continue
            if changed:
                require(kernel.TerminateJobObject(job, 73), "Could not interrupt CLI process tree")
                interrupted = True
                break
        stdout, stderr = process.communicate(timeout=15)
        record(
            evidence,
            {
                "command": command,
                "cwd": package,
                "status": process.returncode,
                "stdout": stdout,
                "stderr": stderr,
                "interrupted": interrupted,
            },
        )
    finally:
        if process.poll() is None:
            kernel.TerminateJobObject(job, 74)
            process.wait(timeout=15)
        kernel.CloseHandle(job)
    require(interrupted, "CLI finished before interruption: acceptance not exercised")
    state = tmp_path / ".plaineda"
    listing = invoke(installed, tmp_path, "recover", "--state", state)
    operations = listing["operations"]
    require(len(operations) == 1 and operations[0]["kind"] == "group", listing)
    operation = operations[0]
    require(operation["phase"] == "publishing", operation)
    require(any(m["action"] == "unpublish" for m in operation["members"]), operation)
    require(
        not list((tmp_path / ".plaineda-conversion-reports").glob("*.toml")),
        "Interrupted publication committed a report",
    )
    if edit:
        watched.write_bytes(watched.read_bytes() + b"\n# editor bytes must survive\n")
        edited = tree(package)
        review = invoke(installed, tmp_path, "recover", operation["id"], "--state", state)
        require(any(m["action"] == "conflict" for m in review["operations"][0]["members"]), review)
        refused = invoke(
            installed, tmp_path, "recover", operation["id"], "--state", state, "--apply", status=1
        )
        require(refused["error"] == "RECOVERY_CONFLICT", refused)
        require(tree(package) == edited, "Recovery changed intervening editor bytes")
        require(identity(package) == directory_identity, "Recovery replaced directory")
        return
    snapshot = tree(package)
    invoke(installed, tmp_path, "recover", operation["id"], "--state", state)
    require(tree(package) == snapshot, "Recovery review changed bytes")
    invoke(installed, tmp_path, "recover", operation["id"], "--state", state, "--apply")
    require(tree(package) == before, "Recovery did not restore complete prior generation")
    require(identity(package) == directory_identity, "Recovery changed directory identity")
    invoke(installed, package, "validate", "board.toml", "--portable")
    require(
        not invoke(installed, tmp_path, "recover", "--state", state)["operations"],
        "Recovery left pending members",
    )
    expected = convert_board_units(
        load_board(manifest).value, Units("um", 4), source_only=True
    ).board
    invoke(installed, package, "convert", "board.toml", "--unit", "um")
    check_generation(installed, package, expected, directory_identity, before)
