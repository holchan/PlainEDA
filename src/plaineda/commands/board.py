"""Concise Board authoring entry; common operations retain the shared CLI behavior."""

import argparse
from pathlib import Path

from plaineda.application import Context, CreateRequest, registry
from plaineda.commands import artifacts
from plaineda.commands.footprint import CommandGroup
from plaineda.core.document import canonical_json
from plaineda.core.project import Project
from plaineda.core.resolution import Resolver
from plaineda.core.workspace import Workspace


def parsers(sub: CommandGroup) -> tuple[argparse.ArgumentParser, ...]:
    root = sub.add_parser("board", help="Create and rebuild Board sources")
    commands = root.add_subparsers(dest="board_command", required=True, metavar="COMMAND")
    created = commands.add_parser("new", help="Create a minimal Board source")
    created.add_argument("name")
    created.add_argument("--id", dest="identity", help="Choose a source key")
    created.add_argument("--template", type=Path, help="Copy an independent source package")
    created.add_argument("--output", type=Path, help="Destination Board TOML file")
    created.add_argument("--unit", choices=("mm", "mil", "in", "um"), default="mm")
    created.add_argument("--accuracy", type=int, choices=range(7), default=4)
    return root, created, *artifacts.parsers(commands, compatibility=True)


def run(
    args: argparse.Namespace,
    workspace: Workspace | None,
    resolver: Resolver,
    project: Project | None = None,
) -> int:
    if args.board_command == "new":
        result = registry().create(
            "board",
            CreateRequest(
                args.name, args.output, args.identity, args.template, args.unit, args.accuracy
            ),
            Context(resolver, workspace),
        )
        print(canonical_json(result.document) if args.json else f"Created Board: {result.path}")
        return 0
    selected = argparse.Namespace(**{**vars(args), "command": args.board_command})
    return artifacts.run(selected, workspace, resolver, domain="board", project=project)
