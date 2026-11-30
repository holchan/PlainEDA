"""Execute public Allegro operations in isolated, owned runtime directories."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.transactions import content_digest
from plaineda.native.allegro import failures
from plaineda.native.allegro.assets import Resource
from plaineda.native.allegro.profile import BASE_FUNCTIONS, prelude, verify
from plaineda.native.allegro.session import Lease, session
from plaineda.native.allegro.skill import string

if TYPE_CHECKING:
    from plaineda.native.allegro.workers import Workers

ArtifactTier = Literal["minimal", "diagnostics", "full"]
NATIVE_MATERIALIZATION_SUFFIXES = frozenset(
    {
        ".dra",
        ".brd",
        ".olb",
        ".dsn",
        ".mcm",
        ".sip",
        ".psm",
        ".pad",
        ".ssm",
        ".fsm",
    }
)


def _copy_run_artifacts(
    source: Path,
    destination: Path,
    *,
    artifact_tier: ArtifactTier,
    output_names: frozenset[str],
) -> None:
    """Copy a completed runtime tree without retaining bulky inputs in lean tiers."""
    if artifact_tier == "full":
        shutil.copytree(source, destination, dirs_exist_ok=True)
        return
    for current, directories, filenames in os.walk(source, followlinks=False):
        directory = Path(current)
        directories[:] = [
            name
            for name in directories
            if not (directory / name).is_symlink() and not (directory / name).is_junction()
        ]
        for filename in filenames:
            item = directory / filename
            if item.is_symlink() or item.is_junction():
                continue
            relative = item.relative_to(source)
            if (
                item.suffix.casefold() in NATIVE_MATERIALIZATION_SUFFIXES
                and relative.as_posix().casefold() not in output_names
            ):
                continue
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)


def _output_names(outputs: tuple[str, ...]) -> frozenset[str]:
    """Validate the leaf outputs an operation hands to its next consumer."""
    normalized: set[str] = set()
    for output in outputs:
        if type(output) is not str:
            raise PlainEDAError(
                "INVALID_NATIVE_OUTPUT",
                "Native operation outputs must be relative leaf names.",
                str(output),
            )
        path = Path(output)
        if (
            not output
            or path.is_absolute()
            or path.drive
            or path.parent != Path(".")
            or path.name != output
            or ":" in output
            or "/" in output
            or "\\" in output
            or output in {".", ".."}
            or path.suffix.casefold() not in NATIVE_MATERIALIZATION_SUFFIXES
        ):
            raise PlainEDAError(
                "INVALID_NATIVE_OUTPUT",
                "Native operation outputs must be relative leaf names.",
                str(output),
            )
        folded = output.casefold()
        if folded in normalized:
            raise PlainEDAError(
                "NATIVE_OUTPUT_COLLISION",
                "Native operation outputs must have unique names.",
                output,
            )
        normalized.add(folded)
    return frozenset(normalized)


@dataclass(frozen=True)
class Runtime:
    root: Path
    product: str
    release: str = "25.1"
    timeout: int = 120
    lease: Lease | None = field(default=None, repr=False, compare=False)
    artifact_tier: ArtifactTier = "full"

    def __post_init__(self) -> None:
        if self.artifact_tier not in {"minimal", "diagnostics", "full"}:
            raise PlainEDAError(
                "EXTRACTION_ARTIFACT_TIER_INVALID",
                "Choose minimal, diagnostics, or full artifact retention.",
                str(self.artifact_tier),
            )

    def check_active(self) -> None:
        if self.lease is not None and self.lease.cancelled.is_set():
            raise PlainEDAError("CANCELLED", "The native worker pool was interrupted.")

    @contextmanager
    def publication(self) -> Generator[None]:
        """Keep cancellation from overtaking the verified destination commit."""
        if self.lease is None:
            yield
        else:
            with self.lease.publication():
                yield

    @contextmanager
    def workers(self, jobs: int) -> Generator[Workers]:
        from plaineda.native.allegro.workers import pool

        with pool(self, jobs) as workers:
            yield workers

    def wait(self, process: subprocess.Popen[bytes]) -> int:
        """Stop only owned processes when a pool fails or the operation times out."""
        started = time.monotonic()
        while True:
            if self.lease is not None and self.lease.cancelled.is_set():
                raise KeyboardInterrupt
            remaining = self.timeout - (time.monotonic() - started)
            if remaining <= 0:
                raise subprocess.TimeoutExpired(process.args, self.timeout)
            try:
                return process.wait(timeout=min(remaining, 0.25))
            except subprocess.TimeoutExpired:
                continue

    @classmethod
    def discover(
        cls, root: Path | None = None, product: str | None = None, timeout: int = 120
    ) -> Runtime:
        selected = root or (Path(os.environ["CDSROOT"]) if os.environ.get("CDSROOT") else None)
        if selected is None and Path("C:/Cadence/SPB_25.1/tools/bin/allegro.exe").is_file():
            selected = Path("C:/Cadence/SPB_25.1")
        if selected is None or not (selected / "tools/bin/allegro.exe").is_file():
            raise PlainEDAError(
                "ALLEGRO_NOT_FOUND",
                "An Allegro installation was not found.",
                remedy="Select it with --cadence-root PATH or CDSROOT.",
            )
        selected_product = product or os.environ.get("PLAINEDA_ALLEGRO_PRODUCT")
        if selected_product is None:
            cache_root = Path(os.environ.get("ALLEGRO_PCBENV", str(Path.home() / "pcbenv")))
            available: set[str] = set()
            for cache in sorted(cache_root.glob("license_cache_allegro_25.1*.txt")):
                for line in cache.read_text(encoding="utf-8", errors="strict").splitlines():
                    fields = line.split()
                    if len(fields) >= 2 and "YES" in fields:
                        available.add(fields[0])
            priority = (
                "Allegro_Venture_PCB_Designer",
                "Allegro_Enterprise_PCB_Designe",
                "Allegro_X_Platinum_Layout",
                "Allegro_performance",
            )
            selected_product = next((name for name in priority if name in available), None)
        if selected_product is None:
            raise PlainEDAError(
                "ALLEGRO_PRODUCT_REQUIRED",
                "Select the licensed Allegro product.",
                remedy="Use --product NAME or PLAINEDA_ALLEGRO_PRODUCT.",
            )
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]+", selected_product) or timeout < 1:
            raise PlainEDAError("INVALID_RUNTIME_OPTION", "Invalid product or timeout.")
        return cls(selected.resolve(), selected_product, timeout=timeout)

    def environment(self, directory: Path) -> dict[str, str]:
        environment = os.environ.copy()
        home = directory / "home"
        pcbenv = home / "pcbenv"
        pcbenv.mkdir(parents=True)
        environment.update(
            {
                "CDSROOT": str(self.root),
                "HOME": str(home),
                "ALLEGRO_PCBENV": str(pcbenv),
                "PADPATH": str(directory),
                "PSMPATH": str(directory),
                "STEPPATH": str(directory),
                "TEMP": str(directory),
                "TMP": str(directory),
            }
        )
        bins = (self.root / "tools/bin", self.root / "tools/pcb/bin", self.root / "tools/fet/bin")
        environment["PATH"] = (
            os.pathsep.join(map(str, bins)) + os.pathsep + environment.get("PATH", "")
        )
        return environment

    def run(
        self,
        directory: Path,
        code: str,
        *,
        source: Path | None = None,
        new_name: str | None = None,
        new_kind: Literal["PACKAGE", "BOARD"] = "PACKAGE",
        resources: tuple[Resource, ...] = (),
        required: tuple[str, ...] = BASE_FUNCTIONS,
        outputs: tuple[str, ...] = (),
    ) -> RunResult:
        output_names = set(_output_names(outputs))
        if new_name is not None:
            output_names.add("result.dra")
        with session(self.root, self.timeout, self.lease):
            directory.mkdir(parents=True, exist_ok=False)
            # Cadence's native file APIs do not reliably support long Windows
            # working directories. Keep execution short and retain its complete
            # evidence at the caller's chosen location, including failed runs.
            base = Path(tempfile.gettempdir()).resolve()
            # Create directly so Windows inherits the temp root's ACL. Python's
            # TemporaryDirectory applies a private ACL that can exclude the
            # restricted token running this process in managed environments.
            scratch_path = base / f"plaineda-{uuid4().hex}"
            scratch_path.mkdir()
            scratch: Path | None = None
            try:
                scratch = scratch_path.resolve()
                if scratch.parent != base:
                    raise PlainEDAError("NATIVE_TEMP_PATH", "Invalid owned native directory.")
                native = scratch / "run"
                try:
                    result = self._run(
                        native,
                        code,
                        source=source,
                        new_name=new_name,
                        new_kind=new_kind,
                        resources=resources,
                        required=required,
                    )
                except PlainEDAError as exc:
                    diagnostic = exc.diagnostic
                    raise PlainEDAError(
                        diagnostic.code,
                        diagnostic.message,
                        diagnostic.location.replace(str(native), str(directory)),
                        (diagnostic.remedy + " Native diagnostics: " + str(directory)).strip(),
                    ) from exc
                finally:
                    if native.is_dir():
                        _copy_run_artifacts(
                            native,
                            directory,
                            artifact_tier=self.artifact_tier,
                            output_names=frozenset(output_names),
                        )
                return RunResult(result.returncode, result.seconds, result.errors, directory)
            finally:
                # A Cadence helper can retain the working directory after the
                # editor exits. Cleanup must not replace the native verdict.
                try:
                    still_owned = (
                        scratch is not None
                        and scratch_path.resolve() == scratch
                        and not scratch_path.is_symlink()
                        and not scratch_path.is_junction()
                    )
                except OSError:
                    still_owned = False
                if still_owned:
                    shutil.rmtree(scratch_path, ignore_errors=True)

    def _run(
        self,
        directory: Path,
        code: str,
        *,
        source: Path | None = None,
        new_name: str | None = None,
        new_kind: Literal["PACKAGE", "BOARD"] = "PACKAGE",
        resources: tuple[Resource, ...] = (),
        required: tuple[str, ...] = BASE_FUNCTIONS,
    ) -> RunResult:
        """Run once, retain diagnostics, and terminate only this invocation on interruption."""
        directory.mkdir(parents=True, exist_ok=False)
        names: set[str] = set()
        for resource in resources:
            if resource.name.value.casefold() in names:
                raise PlainEDAError(
                    "NATIVE_RESOURCE_COLLISION", "Native assets share a destination name."
                )
            names.add(resource.name.value.casefold())
            if content_digest(resource.source) != resource.digest:
                raise PlainEDAError(
                    "INPUT_CHANGED",
                    "A native resource changed before copying.",
                    str(resource.source),
                )
            target = directory / resource.name.value
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(resource.source, target)
            if content_digest(target) != resource.digest:
                raise PlainEDAError(
                    "INPUT_CHANGED",
                    "A native resource changed while copying.",
                    str(resource.source),
                )
        environment = self.environment(directory)
        script = directory / "operation.il"
        payload = directory / "payload.il"
        # SKILL limits the number of arguments to a single progn. Large real
        # packages exceed that limit; load evaluates generated top-level forms
        # sequentially within the same guarded operation and database session.
        payload.write_text(code + "\n", encoding="utf-8", newline="\n")
        # Closing a design can change Allegro's current directory. Open the
        # marker port in the owned directory before any operation changes it.
        completion = """\n(setq pedaCloseResult (errset (axlKillDesign) t))
(when (and pedaOperationResult pedaCloseResult (car pedaCloseResult))
(fprintf pedaComplete "plaineda/operation-complete/1\\n"))
(close pedaComplete)
"""
        guarded = (
            "\n(setq pedaOperationResult (errset (progn\n"
            + prelude(required)
            + failures.program()
            + '(unless (load "payload.il") (error "OPERATION_LOAD_FAILED"))'
            + "\nt) t))\n"
        )
        script.write_text(
            '(setq pedaComplete (outfile "operation.complete"))\n' + guarded + completion,
            encoding="utf-8",
            newline="\n",
        )
        commands = [f"version {self.release}", "setwindow pcb"]
        if new_name is not None:
            if source is not None or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", new_name):
                raise PlainEDAError(
                    "INVALID_NEW_DESIGN", "Select a safe, fresh symbol name without a source."
                )
            if new_kind not in {"PACKAGE", "BOARD"}:
                raise PlainEDAError("INVALID_NEW_DESIGN", "Unknown fresh design type.")
            suffix, label = ("dra", "Package Symbol") if new_kind == "PACKAGE" else ("brd", "Board")
            commands.extend(["new", f'newdrawfillin "{new_name}.{suffix}" "{label}"'])
        commands.extend([f"skill load {string(script.as_posix())}", "exit"])
        replay = directory / "operation.scr"
        replay.write_text("\n".join(commands) + "\n", encoding="utf-8", newline="\n")
        # Cadence's message-passing namespace is separate from cwd/HOME.
        # Owned batch jobs must not join another editor's cross-probing session.
        mps_session = "plaineda_" + uuid4().hex
        command = [
            str(self.root / "tools/bin/allegro.exe"),
            "-product",
            self.product,
            "-nographic",
            "-mpssession",
            mps_session,
        ]
        source_digest = ""
        if source is not None:
            suffix = source.suffix.lower()
            if not source.is_file() or suffix not in {".dra", ".brd"}:
                raise PlainEDAError(
                    "NATIVE_SOURCE_NOT_FOUND", "Select an existing .dra or .brd file.", str(source)
                )
            source_name = "input" + suffix
            source_digest = content_digest(source)
            shutil.copy2(source, directory / source_name)
            if (
                content_digest(source) != source_digest
                or content_digest(directory / source_name) != source_digest
            ):
                raise PlainEDAError(
                    "INPUT_CHANGED", "The native source changed while copying.", str(source)
                )
            command.append(source_name)
        command.extend(["-s", str(replay)])
        started = time.monotonic()
        with (
            (directory / "stdout.log").open("wb") as stdout,
            (directory / "stderr.log").open("wb") as stderr,
        ):
            process = subprocess.Popen(
                command,
                cwd=directory,
                env=environment,
                stdout=stdout,
                stderr=stderr,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            try:
                returncode = self.wait(process)
            except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
                if os.name == "nt":
                    subprocess.run(
                        ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                        capture_output=True,
                        timeout=15,
                        check=False,
                    )
                else:
                    process.kill()
                process.wait(timeout=15)
                raise PlainEDAError(
                    "NATIVE_TIMEOUT" if isinstance(exc, subprocess.TimeoutExpired) else "CANCELLED",
                    "Native operation was interrupted.",
                    str(directory),
                    "Inspect the retained operation logs.",
                ) from exc
        combined = "\n".join(
            (directory / name).read_text(encoding="utf-8", errors="replace")
            for name in (
                "stdout.log",
                "stderr.log",
                *(path.name for path in sorted(directory.glob("*.jrl"))),
            )
        )
        errors = tuple(
            line
            for line in combined.splitlines()
            if re.search(
                r"\*Error\*|\bFATAL\b|^\s*E-|^\s*ERROR\b|\bERROR\s*[:(]|MINIDUMP", line, re.I
            )
        )
        result = RunResult(returncode, time.monotonic() - started, errors, directory)
        for resource in resources:
            if content_digest(resource.source) != resource.digest:
                raise PlainEDAError(
                    "INPUT_CHANGED",
                    "A native resource changed during execution.",
                    str(resource.source),
                )
        (directory / "execution.json").write_text(
            json.dumps(
                {
                    "returncode": returncode,
                    "seconds": result.seconds,
                    "errors": errors,
                    "product": self.product,
                    "mps_session": mps_session,
                    "warnings": [
                        line
                        for line in combined.splitlines()
                        if re.search(r"^\s*W-|\*WARNING\*", line, re.I)
                    ],
                    "source_digest": source_digest,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        if (directory / "runtime.sexp").is_file():
            verify(directory / "runtime.sexp", required)
        if returncode or errors:
            diagnostic = failures.read(directory / failures.FILENAME)
            if diagnostic is not None:
                raise PlainEDAError(
                    diagnostic.code,
                    diagnostic.message,
                    diagnostic.location,
                    "Keep the canonical source; inspect the retained native diagnostics.",
                )
            raise PlainEDAError(
                "NATIVE_EXECUTION_FAILED",
                "Allegro reported an execution failure.",
                str(directory),
                "Inspect stdout.log and stderr.log.",
            )
        verify(directory / "runtime.sexp", required)
        if source is not None and content_digest(source) != source_digest:
            raise PlainEDAError(
                "INPUT_CHANGED", "The native source changed during observation.", str(source)
            )
        completed = directory / "operation.complete"
        if (
            not completed.is_file()
            or completed.read_text(encoding="utf-8") != "plaineda/operation-complete/1\n"
        ):
            raise PlainEDAError(
                "NATIVE_OPERATION_INCOMPLETE",
                "The native operation did not complete.",
                str(directory),
            )
        return result


@dataclass(frozen=True)
class RunResult:
    returncode: int
    seconds: float
    errors: tuple[str, ...]
    directory: Path
