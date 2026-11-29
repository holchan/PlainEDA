"""Report local prerequisites and optionally verify the actual Allegro runtime."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from uuid import uuid4

from plaineda.application import state_directory
from plaineda.commands.parsing import CommandGroup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Value, canonical_json, freeze, table
from plaineda.core.workspace import Workspace


def parser(sub: CommandGroup) -> argparse.ArgumentParser:
    command = sub.add_parser("doctor", help="Inspect local prerequisites and runtime readiness")
    command.add_argument("--cadence-root", type=Path, help="Select the Cadence installation")
    command.add_argument("--product", help="Select a licensed Allegro product")
    command.add_argument("--max-root", type=Path, help="Select the 3ds Max installation")
    command.add_argument(
        "--native",
        action="store_true",
        help="Launch an isolated Allegro session and verify its fingerprint",
    )
    command.add_argument(
        "--timeout", type=int, default=60, help="Maximum seconds for the native check"
    )
    return command


def run(args: argparse.Namespace, workspace: Workspace | None, checkout: Path | None) -> int:
    findings: list[Value] = [
        freeze({"name": "python", "status": "ready", "version": sys.version.split()[0]})
    ]
    try:
        from plaineda.native.allegro.profile import release, verify
        from plaineda.native.allegro.runtime import Runtime

        runtime = Runtime.discover(args.cadence_root, args.product, args.timeout)
        fields: dict[str, object] = {
            "name": "allegro",
            "status": "found",
            "root": str(runtime.root),
            "product": runtime.product,
            "expected_release": release(),
        }
        if args.native:
            base = checkout or Path.cwd()
            state = state_directory(workspace, base / "native-check")
            directory = state / "diagnostics" / str(uuid4())
            runtime.run(directory, "\n")
            fields.update(
                status="verified", release=verify(directory / "runtime.sexp"), logs=str(directory)
            )
        findings.append(freeze(fields))
    except PlainEDAError as exc:
        if args.native:
            raise
        findings.append(
            freeze(
                {
                    "name": "allegro",
                    "status": "unavailable",
                    "code": exc.diagnostic.code,
                    "message": exc.diagnostic.message,
                    "remedy": exc.diagnostic.remedy,
                }
            )
        )
    max_root = args.max_root or Path(
        os.environ.get("PLAINEDA_MAX_ROOT", "C:/Program Files/Autodesk/3ds Max 2026")
    )
    findings.append(
        freeze(
            {
                "name": "3dsmax",
                "status": "found" if (max_root / "3dsmax.exe").is_file() else "unavailable",
                "root": str(max_root),
                "host_verified": False,
            }
        )
    )
    output = table(freeze({"schema": "plaineda/doctor/1"})).with_field("checks", tuple(findings))
    if args.json:
        print(canonical_json(output))
    else:
        for finding in findings:
            value = table(finding)
            print(f"{value.get('name')}: {value.get('status')}")
            for key in ("version", "release", "root", "product", "logs", "message", "remedy"):
                if value.get(key):
                    print(f"  {key}: {value.get(key)}")
        if not args.native:
            print("Use --native to verify the Allegro runtime in an isolated session.")
    return 0
