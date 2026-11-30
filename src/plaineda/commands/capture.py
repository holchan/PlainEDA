"""Present Symbol and Schematic workflows through shared typed engines."""

from __future__ import annotations

import argparse
from pathlib import Path

from plaineda.application import BuildRequest, Context, ExtractRequest
from plaineda.commands.artifacts import validation_options
from plaineda.commands.parsing import CommandGroup
from plaineda.core.document import canonical_json
from plaineda.core.resolution import Resolver
from plaineda.core.workspace import Workspace


def parsers(sub: CommandGroup) -> tuple[argparse.ArgumentParser, ...]:
    parsers: list[argparse.ArgumentParser] = []
    for domain in ("symbol", "schematic"):
        root = sub.add_parser(domain, help=f"Create {domain} sources")
        root.set_defaults(capture_domain=domain)
        commands = root.add_subparsers(dest="capture_command", required=True, metavar="COMMAND")
        parsers.append(root)
        created = commands.add_parser("new", help=f"Create a minimal {domain} source")
        created.add_argument("name")
        created.add_argument("--id", dest="identity", help="Choose a stable source identity")
        created.add_argument(
            "--template",
            type=Path,
            help="Copy a canonical template as an independent source",
        )
        created.add_argument(
            "--output", type=Path, help="Destination (default: workspace source location)"
        )
        created.add_argument("--unit", choices=("mm", "mil", "in", "um"))
        created.add_argument("--accuracy", type=int, choices=range(7))
        parsers.append(created)
        for action in ("validate", "inspect", "build", "extract"):
            parser = commands.add_parser(
                action, description=f"Compatibility alias for plaineda {action}."
            )
            parser.set_defaults(compatibility_alias=action)
            parser.add_argument("file", type=Path)
            if action == "validate":
                validation_options(parser)
            if action in {"extract", "build"}:
                parser.add_argument(
                    "--output",
                    type=Path,
                    help=(
                        "Destination (default: Workspace storage)" if action == "extract" else None
                    ),
                )
                if action == "build":
                    parser.add_argument("--replace", action="store_true")
                else:
                    parser.add_argument(
                        "--keep",
                        action="store_true",
                        help=(
                            "Retain the previous source generation when a same-identity "
                            "extraction replaces it"
                        ),
                    )
                    parser.add_argument(
                        "--mode",
                        choices=("normal", "debug"),
                        default="normal",
                        help="Select a supported normal or deep debug extraction proof",
                    )
                parser.add_argument("--cadence-root", type=Path)
                parser.add_argument("--timeout", type=int, default=120)
            parsers.append(parser)
    return tuple(parsers)


def run(
    args: argparse.Namespace,
    workspace: Workspace | None,
    resolver: Resolver | None = None,
) -> int:
    resolver = resolver if resolver is not None else Resolver.workspace(workspace)
    action = args.capture_command
    if action == "new":
        from plaineda.application import CreateRequest, registry

        result = registry().create(
            args.capture_domain,
            CreateRequest(
                args.name,
                args.output,
                args.identity,
                args.template,
                getattr(args, "unit", None),
                getattr(args, "accuracy", None),
            ),
            Context(resolver, workspace),
        )
        print(
            canonical_json(result.document)
            if args.json
            else f"Created {args.capture_domain}: {result.path}"
        )
        return 0
    elif action in {"build", "extract"}:
        from plaineda.commands.artifacts import build, extract

        context = Context(resolver, workspace)
        if action == "build":
            return build(
                BuildRequest(args.file, args.output, args.replace, args.cadence_root, args.timeout),
                context,
                args.json,
                args.capture_domain,
            )
        return extract(
            ExtractRequest(
                native=args.file,
                output=args.output,
                cadence_root=args.cadence_root,
                timeout=args.timeout,
                keep=getattr(args, "keep", False),
                mode=getattr(args, "mode", "normal"),
            ),
            context,
            args.json,
            args.capture_domain,
        )
    else:
        from plaineda.commands.artifacts import source_operation

        return source_operation(
            action,
            args.file,
            Context(resolver, workspace),
            args.json,
            portable=getattr(args, "portable", False),
            domain=args.capture_domain,
        )
