"""Run owned Max batch scenes with private startup, macros, configuration and logs."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, canonical_json
from plaineda.core.transactions import content_digest


@dataclass(frozen=True)
class Runtime:
    root: Path
    timeout: int = 180

    @classmethod
    def discover(cls, root: Path | None = None, timeout: int = 180) -> Runtime:
        selected = root or Path(
            os.environ.get("PLAINEDA_MAX_ROOT", "C:/Program Files/Autodesk/3ds Max 2026")
        )
        if not (selected / "3dsmaxbatch.exe").is_file() or type(timeout) is not int or timeout < 1:
            raise PlainEDAError(
                "MAX_RUNTIME_UNAVAILABLE",
                "Select an installed Max 2026 batch runtime and a positive timeout.",
            )
        return cls(selected.resolve(), timeout)

    def run(
        self, directory: Path, worker: Path, configuration: Table, *, startup: Path | None = None
    ) -> Table:
        directory.mkdir(parents=True, exist_ok=False)
        fingerprint = content_digest(worker)
        script = directory / "worker.py"
        shutil.copy2(worker, script)
        (directory / "config.json").write_text(canonical_json(configuration), encoding="utf-8")
        scripts, macros = directory / "scripts", directory / "macros"
        scripts.mkdir()
        macros.mkdir()
        startup_directory = startup or directory / "startup"
        startup_directory.mkdir(parents=True, exist_ok=True)
        settings = directory / "3dsmax.ini"
        settings.write_text(
            "[Directories]\n"
            + f"Scripts={self.root / 'scripts'}\n"
            + f"Startup Scripts={self.root / 'scripts/startup'}\n"
            + f"Additional Scripts={scripts}\nAdditional Macros={macros}\n"
            + f"Additional Startup Scripts={startup_directory}\n",
            encoding="utf-16",
        )
        plugins = directory / "Plugin.UserSettings.ini"
        plugins.write_text(
            f"[Directories]\nStandard plugins={self.root / 'stdplugs'}\n"
            f"Additional plugins={self.root / 'plugins'}\n",
            encoding="utf-16",
        )
        command = [
            str(self.root / "3dsmaxbatch.exe"),
            str(script),
            "-i",
            str(settings),
            "-p",
            str(plugins),
            "-listenerlog",
            str(directory / "listener.log"),
            "-log",
            str(directory / "max.log"),
        ]
        with (
            (directory / "stdout.log").open("wb") as stdout,
            (directory / "stderr.log").open("wb") as stderr,
        ):
            process = subprocess.Popen(
                command,
                cwd=directory,
                stdout=stdout,
                stderr=stderr,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            try:
                returncode = process.wait(timeout=self.timeout)
            except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
                if os.name == "nt":
                    subprocess.run(
                        ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                        capture_output=True,
                        check=False,
                        timeout=15,
                    )
                else:
                    process.kill()
                process.wait(timeout=15)
                raise PlainEDAError(
                    "MAX_TIMEOUT", "The owned Max batch operation was interrupted.", str(directory)
                ) from exc
        if content_digest(worker) != fingerprint:
            raise PlainEDAError(
                "INPUT_CHANGED", "The Max worker changed during execution.", str(worker)
            )
        marker = directory / "operation.complete"
        if (
            returncode
            or not marker.is_file()
            or marker.read_text(encoding="utf-8").strip() != "plaineda/max-operation-complete/1"
        ):
            raise PlainEDAError(
                "MAX_EXECUTION_FAILED",
                "Max did not complete its owned operation.",
                str(directory),
                "Inspect the retained batch and listener logs.",
            )
        from plaineda.core.document import read_json, table

        result = table(read_json((directory / "result.json").read_text(encoding="utf-8")))
        (directory / "execution.json").write_text(
            json.dumps({"returncode": returncode, "worker_digest": fingerprint}, indent=2),
            encoding="utf-8",
        )
        return result
