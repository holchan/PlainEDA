"""Install the 3ds Max artwork extension without changing product installations."""

from __future__ import annotations

import argparse
from pathlib import Path

from plaineda.application import state_directory
from plaineda.commands.parsing import CommandGroup
from plaineda.core.document import canonical_json, freeze, table
from plaineda.core.workspace import Workspace


def parsers(sub: CommandGroup) -> tuple[argparse.ArgumentParser, ...]:
    root = sub.add_parser("max", help="Set up the 3ds Max artwork editor")
    commands = root.add_subparsers(dest="max_command", required=True, metavar="COMMAND")
    setup = commands.add_parser("install", help="Install the user-scoped Max artwork extension")
    setup.add_argument("--directory", type=Path, help="Choose an extension directory")
    setup.add_argument("--replace", action="store_true", help="Update an existing installation")
    return root, setup


def run(args: argparse.Namespace, workspace: Workspace | None, checkout: Path | None) -> int:
    from plaineda.native.max.installation import default_directory, install

    destination = args.directory or default_directory()
    startup = destination.parent / "PlainEDA.ms" if args.directory is None else None
    installed = install(
        destination,
        state_directory(workspace, destination),
        checkout,
        replace=args.replace,
        startup=startup,
    )
    if args.json:
        print(
            canonical_json(
                table(
                    freeze(
                        {
                            "installed": True,
                            "directory": str(installed.directory),
                            "startup": str(installed.startup),
                        }
                    )
                )
            )
        )
    else:
        print(f"Max artwork extension: {installed.directory}")
        print(f"Run this script in Max: {installed.startup}")
        if startup is not None:
            print("The extension loads automatically when Max starts.")
        print("Find PlainEDA artwork in Customize > category PlainEDA.")
    return 0
