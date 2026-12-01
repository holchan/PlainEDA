"""Create Analysis sources through the shared guarded publication policy."""

import argparse
from pathlib import Path

from plaineda.analysis.creation import create, kinds
from plaineda.application import Context
from plaineda.commands.parsing import CommandGroup
from plaineda.core.document import canonical_json


def parsers(sub: CommandGroup) -> tuple[argparse.ArgumentParser, ...]:
    """Register Analysis creation and its editable reference kinds."""
    root = sub.add_parser("analysis", help="Create editable Analysis sources")
    commands = root.add_subparsers(dest="analysis_command", required=True, metavar="COMMAND")
    created = commands.add_parser("new", help="Create an editable UTF-8 TOML starter")
    created.add_argument(
        "kind", choices=kinds(), metavar="KIND", help="Analysis study or model kind"
    )
    created.add_argument(
        "--output", type=Path, help="Destination TOML file (default: KIND.toml in cwd)"
    )
    return root, created


def run(args: argparse.Namespace, context: Context) -> int:
    """Publish the selected starter and report its written path."""
    result = create(args.kind, args.output, context)
    print(canonical_json(result.document) if args.json else f"Created Analysis: {result.path}")
    return 0
