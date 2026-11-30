"""Keep command presentation separate from shared Footprint semantics."""

from __future__ import annotations

import argparse
from pathlib import Path
from uuid import uuid4

from plaineda.application import BuildControls, BuildRequest, Context, ExtractRequest
from plaineda.application import state_directory as state_directory
from plaineda.commands.artifacts import validation_options
from plaineda.commands.parsing import CommandGroup as CommandGroup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, canonical_json, freeze, table
from plaineda.core.project import Project
from plaineda.core.resolution import Resolver
from plaineda.core.values import number
from plaineda.core.workspace import Workspace
from plaineda.footprint.application import summary as summary
from plaineda.footprint.operations import (
    apply_replacement,
    compare,
    replace_padstack,
)
from plaineda.footprint.package import Footprint, read


def parsers(sub: CommandGroup) -> tuple[argparse.ArgumentParser, ...]:
    root = sub.add_parser("footprint", help="Create, inspect, and edit Footprints")
    commands = root.add_subparsers(dest="footprint_command", required=True, metavar="COMMAND")
    new = commands.add_parser("new", help="Create a minimal Footprint or copy a template")
    new.add_argument("name", help="Display name")
    new.add_argument("--id", dest="identity", help="Choose a stable artifact identity")
    new.add_argument("--output", type=Path, help="Destination (default: workspace library)")
    new.add_argument("--template", help="Canonical package path or logical Footprint reference")
    new.add_argument("--unit", choices=("mm", "mil", "in", "um"))
    new.add_argument("--accuracy", type=int, choices=range(7))
    validate = commands.add_parser(
        "validate", description="Compatibility alias for plaineda validate."
    )
    validate.set_defaults(compatibility_alias="validate")
    validate.add_argument("artifact", help="Package path or footprint: reference")
    validation_options(validate)
    inspect = commands.add_parser("inspect", help="Inspect native DRA or one canonical section")
    inspect.add_argument("artifact", help="Package path or footprint: reference")
    inspect.add_argument("--section", help="Select one resolved section")
    inspect.add_argument(
        "--attachments",
        action="store_true",
        help="Read and hash attachment contents when inspecting a native .dra",
    )
    inspect.add_argument(
        "--cadence-root", type=Path, help="Select Allegro for native .dra inspection"
    )
    inspect.add_argument("--product", help="Select the licensed Allegro product")
    inspect.add_argument(
        "--timeout", type=int, default=120, help="Maximum seconds for native inspection"
    )
    diff = commands.add_parser("compare", help="Compare two resolved canonical packages")
    diff.add_argument("left")
    diff.add_argument("right")
    replace = commands.add_parser(
        "replace-padstack", help="Review or apply a pin padstack replacement"
    )
    replace.add_argument("artifact")
    replace.add_argument(
        "--to", required=True, dest="replacement", help="Replacement native padstack name"
    )
    replace.add_argument(
        "--from", dest="previous", help="Select pins using this native padstack name"
    )
    replace.add_argument(
        "--pins",
        action="append",
        default=[],
        metavar="PATTERN",
        help="Pin number pattern; repeat to combine",
    )
    replace.add_argument("--padstack-path", type=Path, help="Import this canonical padstack TOML")
    replace.add_argument("--apply", action="store_true", help="Apply the plan after validation")
    build = commands.add_parser("build", description="Compatibility alias for plaineda build.")
    build.set_defaults(compatibility_alias="build")
    build.add_argument("artifact", help="Canonical package path or Footprint reference")
    build.add_argument(
        "--output",
        type=Path,
        help="Library directory or a .dra path (default: workspace native library)",
    )
    build.add_argument("--native-name", help="Override the native library basename")
    build.add_argument(
        "--jobs",
        type=int,
        choices=range(1, 9),
        default=1,
        help="Maximum isolated native workers for pad-master compilation",
    )
    build.add_argument(
        "--replace", action="store_true", help="Replace the destination with a retained backup"
    )
    build.add_argument("--cadence-root", type=Path, help="Select the Allegro installation")
    build.add_argument("--product", help="Select the licensed Allegro product")
    build.add_argument(
        "--curve-tolerance",
        type=number,
        help="Maximum native curve error in the package unit (default: four grid steps)",
    )
    build.add_argument(
        "--timeout", type=int, default=120, help="Seconds allowed for each native session"
    )
    extract = commands.add_parser(
        "extract", description="Compatibility alias for plaineda extract."
    )
    extract.set_defaults(compatibility_alias="extract")
    extract.add_argument("artifact", type=Path, help="Native Allegro symbol drawing")
    extract.add_argument("--output", type=Path, help="Destination (default: Workspace library)")
    extract.add_argument("--cadence-root", type=Path)
    extract.add_argument("--product")
    extract.add_argument("--timeout", type=int, default=120)
    extract.add_argument(
        "--project",
        type=Path,
        metavar="TOML",
        default=argparse.SUPPRESS,
        help="Use this Project's unit and accuracy defaults",
    )
    extract.add_argument("--unit", choices=("mm", "mil", "in", "um"))
    extract.add_argument("--accuracy", type=int, choices=range(7))
    extract.add_argument(
        "--mode",
        choices=("normal", "debug"),
        default="normal",
        help="Select extraction stages (default: normal)",
    )
    extract.add_argument(
        "--artifacts",
        choices=("minimal", "diagnostics", "full"),
        help=("Select retained evidence (default: minimal for normal, diagnostics for debug)"),
    )
    extract.add_argument(
        "--keep",
        action="store_true",
        help="Retain the previous source generation when same-identity extraction replaces it",
    )
    return root, new, validate, inspect, diff, replace, build, extract


def artifact(value: str, resolver: Resolver) -> Footprint:
    graph = resolver.source_graph()
    return read(resolver.select(value, graph), resolver, graph=graph)


def emit(value: Table, message: str, machine: bool) -> None:
    print(canonical_json(value) if machine else message)


def run(
    args: argparse.Namespace,
    workspace: Workspace | None,
    resolver: Resolver,
    project: Project | None = None,
) -> int:
    action: str = args.footprint_command
    if action == "extract":
        from plaineda.commands.artifacts import extract

        return extract(
            ExtractRequest(
                native=args.artifact,
                output=args.output,
                cadence_root=args.cadence_root,
                timeout=args.timeout,
                product=args.product,
                unit=args.unit,
                accuracy=args.accuracy,
                mode=args.mode,
                artifact_tier=args.artifacts,
                keep=args.keep,
            ),
            Context(resolver, workspace, project),
            args.json,
            "footprint",
        )
    if action == "build":
        from plaineda.commands.artifacts import build

        return build(
            BuildRequest(
                Path(args.artifact),
                args.output,
                args.replace,
                args.cadence_root,
                args.timeout,
                BuildControls(args.product, args.curve_tolerance, args.native_name, args.jobs),
            ),
            Context(resolver, workspace),
            args.json,
            "footprint",
        )
    if action == "validate" or (
        action == "inspect"
        and not args.section
        and not args.attachments
        and Path(args.artifact).suffix.lower() != ".dra"
    ):
        from plaineda.commands.artifacts import source_operation

        return source_operation(
            action,
            Path(args.artifact),
            Context(resolver, workspace),
            args.json,
            portable=getattr(args, "portable", False),
            domain="footprint",
        )
    if action == "new":
        from plaineda.application import CreateRequest, registry

        result = registry().create(
            "footprint",
            CreateRequest(
                args.name,
                args.output,
                args.identity,
                Path(args.template) if args.template else None,
                args.unit,
                args.accuracy,
            ),
            Context(resolver, workspace),
        )
        emit(
            result.document,
            f"Created {result.document.get('name')}\n{result.path}",
            args.json,
        )
        return 0
    if action == "compare":
        left, right = artifact(args.left, resolver), artifact(args.right, resolver)
        changes = compare(left.semantic_state, right.semantic_state)
        output = table(
            freeze(
                {
                    "equivalent": not changes,
                    "left_digest": left.semantic_digest,
                    "right_digest": right.semantic_digest,
                }
            )
        ).with_field("changes", tuple(change.document() for change in changes))
        emit(
            output,
            "Equivalent canonical semantics."
            if not changes
            else "\n".join(
                f"{change.path}: {change.before!r} → {change.after!r}" for change in changes
            ),
            args.json,
        )
        return 2 if changes else 0
    if action == "inspect" and Path(args.artifact).suffix.lower() == ".dra":
        from plaineda.core.transactions import content_digest
        from plaineda.native.allegro.attachment_reader import capture
        from plaineda.native.allegro.inspection import report
        from plaineda.native.allegro.observation import observe
        from plaineda.native.allegro.runtime import Runtime

        if args.section:
            raise PlainEDAError(
                "CANONICAL_SECTION_REQUIRED", "--section selects canonical package content."
            )
        source = Path(args.artifact).resolve()
        fingerprint = content_digest(source)
        directory = state_directory(workspace, source) / "diagnostics" / str(uuid4())
        runtime = Runtime.discover(args.cadence_root, args.product, args.timeout)
        observation = observe(source, directory, runtime)
        attachments = (
            capture(source, directory / "attachments", runtime) if args.attachments else None
        )
        if content_digest(source) != fingerprint:
            raise PlainEDAError("INPUT_CHANGED", "Native source changed during inspection.")
        value = report(observation, source, directory, attachments=attachments)
        emit(
            value,
            f"Native drawing: {source}\n"
            + "\n".join(f"{kind}: {count}" for kind, count in table(value.get("objects")).entries)
            + (
                f"\nAttachment contents observed: {len(attachments)}"
                if attachments is not None
                else ""
            )
            + "\nUse extract to create and verify canonical sources.",
            args.json,
        )
        return 0
    if action == "inspect" and args.attachments:
        raise PlainEDAError("NATIVE_INPUT_REQUIRED", "--attachments requires a native .dra input.")
    footprint = artifact(args.artifact, resolver)
    if action == "inspect":
        value = footprint.section(args.section) if args.section else summary(footprint)
        print(
            canonical_json(value)
            if args.json or args.section
            else f"{footprint.name}\n{footprint.root}\nIdentity: {footprint.id.value}\n"
            f"Semantic digest: {footprint.semantic_digest}\n"
            + "\n".join(
                f"{key}: {value}" for key, value in table(summary(footprint).get("counts")).entries
            )
        )
    elif action == "replace-padstack":
        plan = replace_padstack(
            footprint,
            args.replacement,
            previous=args.previous,
            pins=tuple(args.pins),
            imported=args.padstack_path,
        )
        if args.apply:
            Context(resolver, workspace).writable(footprint.root)
            apply_replacement(plan, state_directory(workspace, footprint.root), resolver)
        value = Table(
            (
                ("applied", bool(args.apply)),
                ("changes", tuple(change.document() for change in plan.changes)),
            )
        )
        emit(
            value,
            ("Applied" if args.apply else "Plan")
            + f": replace padstacks on {len(plan.changes)} pins.\n"
            + "\n".join(
                f"  {change.path}: {change.before} → {change.after}" for change in plan.changes
            )
            + ("" if args.apply else "\nAdd --apply to perform this change."),
            args.json,
        )
    else:
        raise PlainEDAError("UNKNOWN_COMMAND", f"Unknown Footprint operation {action!r}.")
    return 0
