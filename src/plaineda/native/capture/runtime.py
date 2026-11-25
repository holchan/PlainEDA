"""Isolated Cadence x64 Tcl/Dbo transport. No GUI process or shared design state."""

from __future__ import annotations

import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError


def quoted(value: str | Path) -> str:
    """One Tcl word with no command, variable or backslash interpolation."""
    item = str(value).replace("\\", "/") if isinstance(value, Path) else value
    return (
        '"'
        + item.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "\\$")
        .replace("[", "\\[")
        .replace("{", "\\{")
        .replace("}", "\\}")
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        + '"'
    )


def _remove_cache_alias(home: Path) -> None:
    """Remove only Windows' internal IE cache alias after its actor has exited."""
    cache = home / "AppData/Local/Microsoft/Windows/INetCache"
    target = cache / "IE"
    # Keep any unexpected redirect untouched so evidence validation can reject it.
    if any(path.is_symlink() or path.is_junction() for path in (target, *target.parents)):
        return
    alias = cache / "Content.IE5"
    if alias.is_junction() and alias.resolve() == target.resolve():
        # rmdir removes the junction itself, never the target or its cache files.
        alias.rmdir()


@dataclass(frozen=True)
class Runtime:
    root: Path
    timeout: int = 120

    @classmethod
    def discover(cls, root: Path | None = None, timeout: int = 120) -> Runtime:
        result = cls(
            (root or Path(os.environ.get("CDSROOT", "C:/Cadence/SPB_25.1"))).resolve(), timeout
        )
        result.validate()
        return result

    @property
    def executable(self) -> Path:
        return self.root / "tools" / "bin" / "tclsh.exe"

    @property
    def library(self) -> Path:
        return self.root / "tools" / "bin" / "orDb_Dll_Tcl64.dll"

    def validate(self) -> None:
        if not self.executable.is_file() or not self.library.is_file():
            raise PlainEDAError(
                "CAPTURE_RUNTIME_NOT_FOUND",
                "Select a Cadence x64 Tcl/Dbo installation.",
                str(self.root),
            )
        if self.timeout < 1:
            raise PlainEDAError("INVALID_TIMEOUT", "Timeout must be positive.")

    def run(self, script: str, directory: Path) -> str:
        self.validate()
        directory = directory.resolve()
        directory.mkdir(parents=True, exist_ok=True)
        temporary = directory / "temporary"
        home = directory / "home"
        temporary.mkdir(exist_ok=True)
        home.mkdir(exist_ok=True)
        body = (
            "fconfigure stdout -encoding utf-8\n"
            "fconfigure stderr -encoding utf-8\n"
            f"load {quoted(self.library)} DboTclWriteBasic\n"
            "foreach command {XMATIC_DSN2XML XMATIC_XML2DSN XMATIC_OLB2XML "
            "XMATIC_XML2OLB DboTclHelper_sCreateSession} {\n"
            " if {[llength [info commands $command]] != 1} {"
            'error "CAPTURE_CAPABILITY_MISSING $command"}\n'
            "}\n"
            "set ::env(CAPTURE_WRITE_TCL_ONXMLIMPORT) 0\n"
            "if {[catch {\n" + script + "\n} message options]} {\n"
            ' puts stderr "PLAINEDA_ERROR $message"\n exit 1\n}\n'
            "puts PLAINEDA_COMPLETE\nexit 0\n"
        )
        source = directory / "operation.tcl"
        source.write_text(body, encoding="utf-8", newline="\n")
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        with tempfile.TemporaryDirectory(prefix="plaineda-capture-") as short_temporary:
            env = os.environ.copy()
            env.update(
                CDSROOT=str(self.root),
                TEMP=str(temporary),
                TMP=short_temporary,
                HOME=str(home),
                USERPROFILE=str(home),
            )
            env["PATH"] = os.pathsep.join(
                (
                    str(self.root / "tools" / "bin"),
                    str(self.root / "tools" / "capture"),
                    env.get("PATH", ""),
                )
            )
            try:
                process = subprocess.run(
                    [str(self.executable), "-encoding", "utf-8", str(source)],
                    cwd=directory,
                    env=env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=self.timeout,
                    creationflags=flags,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise PlainEDAError(
                    "NATIVE_TIMEOUT", "Headless Capture timed out.", str(source)
                ) from exc
            except OSError as exc:
                raise PlainEDAError("NATIVE_PROCESS_FAILURE", str(exc), str(source)) from exc
            finally:
                _remove_cache_alias(home)
        (directory / "native.log").write_text(
            f"process_returncode={process.returncode}\n" + process.stdout + process.stderr,
            encoding="utf-8",
        )
        if (
            process.returncode
            or "PLAINEDA_COMPLETE" not in process.stdout
            or "ParserError:" in process.stdout
            or "ParserError:" in process.stderr
        ):
            raise PlainEDAError(
                "NATIVE_PROCESS_FAILURE",
                f"Headless Capture did not complete (exit code {process.returncode}).",
                str(directory / "native.log"),
            )
        return process.stdout

    def export(self, native: Path, xml: Path, directory: Path) -> None:
        extension = native.suffix.lower()
        if extension not in (".olb", ".dsn"):
            raise PlainEDAError("CAPTURE_NATIVE_TYPE", "Select an OLB or DSN.", str(native))
        command = "XMATIC_OLB2XML" if extension == ".olb" else "XMATIC_DSN2XML"
        self.run(f"{command} {quoted(native.resolve())} {quoted(xml.resolve())}", directory)
        if not xml.is_file() or not xml.stat().st_size:
            raise PlainEDAError(
                "NATIVE_EXPORT_MISSING", "Capture did not export an observation.", str(xml)
            )

    def materialize(self, xml: Path, native: Path, directory: Path) -> None:
        extension = native.suffix.lower()
        if extension not in (".olb", ".dsn"):
            raise PlainEDAError("CAPTURE_NATIVE_TYPE", "Select an OLB or DSN destination.")
        command = "XMATIC_XML2OLB" if extension == ".olb" else "XMATIC_XML2DSN"
        self.run(f"{command} {quoted(xml.resolve())} {quoted(native.resolve())}", directory)
        if not native.is_file() or not native.stat().st_size:
            raise PlainEDAError(
                "NATIVE_OUTPUT_MISSING", "Capture did not materialize the design.", str(native)
            )
