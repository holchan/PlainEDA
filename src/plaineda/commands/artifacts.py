"""Route common artifact operations from explicit sources, with optional workspace context."""

from __future__ import annotations

import argparse
from pathlib import Path

import plaineda.application as application
from plaineda.application import (
    BuildControls,
    BuildRequest,
    Context,
    EditRequest,
    ExtractRequest,
    Loaded,
    Result,
)
from plaineda.commands.parsing import CommandGroup
from plaineda.core.composition import field_path
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, canonical_json, digest, freeze, sequence, table
from plaineda.core.project import Project
from plaineda.core.resolution import Resolver
from plaineda.core.values import number
from plaineda.core.workspace import Workspace


def load(path: Path, resolver: Resolver, *, portable: bool = False) -> Loaded:
    return application.registry().load(path, Context(resolver), portable=portable)


def validation_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--portable", action="store_true", help="Reject absolute source references")


def parsers(
    sub: CommandGroup, *, compatibility: bool = False
) -> tuple[argparse.ArgumentParser, ...]:
    result: list[argparse.ArgumentParser] = []
    for action, description in (
        ("validate", "Validate a canonical artifact and its complete declared source closure"),
        ("inspect", "Read the resolved semantic state of an artifact"),
        ("graph", "Inspect declared dependency edges and exact input digests"),
        ("refs", "List the resolved dependency inputs"),
        ("why", "Explain a resolved field, its ownership and its origin"),
        ("build", "Build and independently verify a native artifact"),
        ("extract", "Extract explicit canonical sources from a native file"),
        ("edit", "Open a transient geometry editing session"),
    ):
        parser = (
            sub.add_parser(action) if compatibility else sub.add_parser(action, help=description)
        )
        if compatibility:
            parser.set_defaults(compatibility_alias=action)
        parser.add_argument("file", type=Path)
        if action == "validate":
            validation_options(parser)
        if action == "why":
            parser.add_argument("field", help="Dotted field path or semantic key selector")
        if action in {"build", "extract"}:
            parser.add_argument(
                "--output",
                type=Path,
                help=("Destination (default: Workspace storage)" if action == "extract" else None),
            )
            if action == "build":
                parser.add_argument("--replace", action="store_true")
            parser.add_argument("--cadence-root", type=Path)
            parser.add_argument("--timeout", type=int, default=120)
            parser.add_argument(
                "--product", help="Select the licensed native product where supported"
            )
            if action == "extract":
                if not compatibility:
                    parser.add_argument(
                        "--mode",
                        choices=("normal", "debug"),
                        default="normal",
                        help=(
                            "Select extraction stages supported by the native profile "
                            "(default: normal)"
                        ),
                    )
                parser.add_argument(
                    "--artifacts",
                    choices=("minimal", "diagnostics", "full"),
                    help=(
                        "Select retained extraction evidence (default: minimal for normal, "
                        "diagnostics for debug)"
                    ),
                )
                parser.add_argument(
                    "--keep",
                    action="store_true",
                    help=(
                        "Retain the previous source generation when a same-identity extraction "
                        "replaces it"
                    ),
                )
                parser.add_argument(
                    "--project",
                    type=Path,
                    metavar="TOML",
                    default=argparse.SUPPRESS,
                    help="Use this Project's unit and accuracy defaults",
                )
                parser.add_argument(
                    "--unit",
                    choices=("mm", "mil", "in", "um"),
                    help="Convert dimensional Footprint values to this unit",
                )
                parser.add_argument(
                    "--accuracy",
                    type=int,
                    choices=range(7),
                    help="Set target fractional digits independently from --unit",
                )
        if action == "build":
            parser.add_argument(
                "--curve-tolerance",
                type=number,
                help="Native curve error in source units, where supported",
            )
            parser.add_argument("--native-name", help="Native output basename, where supported")
            parser.add_argument(
                "--jobs",
                type=int,
                choices=range(1, 9),
                default=1,
                help="Isolated native workers, where supported",
            )
        if action == "edit":
            parser.add_argument(
                "--max", action="store_true", help="Use Max geometry editing (default)"
            )
            parser.add_argument("--owner", type=Path, help="Explicit owning Footprint")
            parser.add_argument("--artwork", help="Select CLASS/SUBCLASS or a named pad master key")
        result.append(parser)
    diff = (
        sub.add_parser("diff")
        if compatibility
        else sub.add_parser("diff", help="Compare resolved canonical semantic state")
    )
    if compatibility:
        diff.set_defaults(compatibility_alias="diff")
    diff.add_argument("left", type=Path)
    diff.add_argument("right", type=Path)
    return (*result, diff)


def run(
    args: argparse.Namespace,
    workspace: Workspace | None,
    resolver: Resolver,
    checkout: Path | None = None,
    *,
    domain: str | None = None,
    project: Project | None = None,
) -> int:
    action = args.command
    if action == "edit":
        if domain is not None:
            selected = application.registry().load(args.file, Context(resolver, workspace))
            if selected.domain != domain:
                raise PlainEDAError("SOURCE_DOMAIN_MISMATCH", "Choose a source in this domain.")
        result = application.registry().edit(
            EditRequest(args.file, args.owner, args.artwork), Context(resolver, workspace)
        )
        print(
            canonical_json(result.document)
            if args.json
            else f"Artwork editing session: {result.path}"
        )
        return 0
    if action == "build":
        request = BuildRequest(
            args.file,
            args.output,
            args.replace,
            args.cadence_root,
            args.timeout,
            BuildControls(args.product, args.curve_tolerance, args.native_name, args.jobs),
        )
        return build(request, Context(resolver, workspace), args.json, domain)
    if action == "extract":
        request = ExtractRequest(
            native=args.file,
            output=args.output,
            cadence_root=args.cadence_root,
            timeout=args.timeout,
            product=args.product,
            unit=args.unit,
            accuracy=args.accuracy,
            mode=getattr(args, "mode", "normal"),
            artifact_tier=getattr(args, "artifacts", None),
            keep=args.keep,
        )
        return extract(request, Context(resolver, workspace, project), args.json, domain)
    if action == "diff":
        before, _, changes = application.registry().diff(
            args.left, args.right, Context(resolver, workspace)
        )
        if domain is not None and before.domain != domain:
            raise PlainEDAError("SOURCE_DOMAIN_MISMATCH", "Choose sources in this domain.")
        output = table(freeze({"equivalent": not changes})).with_field(
            "changes", tuple(change.document() for change in changes)
        )
        if args.json:
            print(canonical_json(output))
        else:
            print(
                "Semantically equivalent" if not changes else f"{len(changes)} semantic differences"
            )
            for change in changes[:20]:
                print(f"  {change.path}: {_display(change.before)} -> {_display(change.after)}")
                if change.before_field is not None:
                    print(f"    before why: {change.before_field}")
                if change.after_field is not None:
                    print(f"    after why: {change.after_field}")
            if len(changes) > 20:
                print("  Use --json for the complete difference list.")
        return 2 if changes else 0
    return source_operation(
        action,
        args.file,
        Context(resolver, workspace),
        args.json,
        portable=getattr(args, "portable", False),
        field=getattr(args, "field", ""),
        domain=domain,
    )


def result_output(result: Result, action: str, machine: bool) -> int:
    if machine:
        print(canonical_json(result.document))
    else:
        print(f"{action.capitalize()} completed and verified: {result.path}")
        if result.document.get("comparison") == "CANONICALIZED_EQUIVALENT":
            print(
                "Native representation adjustments recorded in "
                f"{result.document.get('diagnostics')}"
            )
        operation_report = result.document.get("report_path")
        if action == "extract" and isinstance(operation_report, str):
            print(f"Operation report: {operation_report}")
        report = result.document.get("unit_conversion_report")
        if action == "extract" and isinstance(report, str) and report != operation_report:
            print(f"Unit conversion report: {report}")
    return 0


def build(request: BuildRequest, context: Context, machine: bool, domain: str | None = None) -> int:
    return result_output(
        application.registry().build(request, context, domain=domain), "build", machine
    )


def extract(
    request: ExtractRequest, context: Context, machine: bool, domain: str | None = None
) -> int:
    return result_output(
        application.registry().extract(request, context, domain=domain), "extract", machine
    )


def source_operation(
    action: str,
    path: Path,
    context: Context,
    machine: bool,
    *,
    portable: bool = False,
    field: str = "",
    domain: str | None = None,
) -> int:
    selected_registry = application.registry()
    selected = (
        selected_registry.dependencies(path, context, portable=portable)
        if action in {"graph", "refs"}
        else selected_registry.validate(path, context, portable=portable)
        if action == "validate" and domain is None
        else selected_registry.load(path, context, portable=portable)
    )
    if isinstance(selected, application.CapturedProject):
        output = selected.report
        if machine:
            print(canonical_json(output))
        else:
            print(
                f"Project: {output.require('project')}\n"
                f"Schematic <-> Board cross-domain validation passed "
                f"({output.require('components')} components, {output.require('nets')} nets)"
            )
        return 0
    value = selected
    if domain is not None and value.domain != domain:
        raise PlainEDAError(
            "SOURCE_DOMAIN_MISMATCH", "Select a source in the requested domain.", domain
        )
    if action == "inspect":
        output = value.display
    elif action == "why":
        selected_path = field_path(field)
        reading = selected_registry.read(value, selected_path)
        output = table(freeze({"field": field, "value": reading.value})).with_field(
            "origins",
            tuple(origin.document() for origin in reading.origins),
        )
        if reading.unit:
            output = output.with_field("unit", reading.unit)
        if reading.frame:
            output = output.with_field("frame", reading.frame)
    else:
        output = table(
            freeze(
                {
                    "domain": value.domain,
                    "semantic_digest": digest(value.semantic),
                    "snapshot_digest": value.snapshot.digest,
                    "inputs": [
                        {"path": str(item.path), "digest": item.digest}
                        for item in value.snapshot.inputs
                    ],
                }
            )
        )
        if action not in {"graph", "refs"} or value.domain != "project":
            output = output.with_field("valid", True)
        else:
            output = output.with_field("semantic_digest_scope", "project_manifest").with_field(
                "design_semantic_digests",
                table(freeze({role: digest(state) for role, state in value.design_semantics})),
            )
        if action in {"graph", "refs"}:
            output = output.with_field(
                "edges",
                tuple(
                    table(
                        freeze(
                            {
                                "owner": edge.owner,
                                "target": edge.target,
                                "relationship": edge.relationship,
                            }
                        )
                    )
                    for edge in value.snapshot.edges
                ),
            )
    print(canonical_json(output) if machine else human(value, action, output, path))
    return 0


def _display(value: Value | None) -> str:
    if value is None:
        return "absent"
    if isinstance(value, tuple):
        return f"{len(value)} items"
    if isinstance(value, Table):
        return f"{len(value.entries)} fields"
    return str(value)


def human(value: Loaded, action: str, output: Table, path: Path) -> str:
    """Summarize authoring facts; complete normalized data remains available with --json."""
    title = str(value.document.get("name", value.document.get("id", path.stem)))
    descriptor = (
        application.registry().descriptor(value.source_type) if value.domain != "project" else None
    )
    label = descriptor.id if descriptor is not None else "project"
    rows = [f"{label.replace('-', ' ').title()}: {title}"]
    if action == "why":
        unit = output.get("unit", "")
        frame = output.get("frame", "")
        selected = output.get("value")
        structured_coverage = (
            value.domain == "board"
            and isinstance(selected, Table)
            and selected.get("basis") == "bounded-land-and-bore-stackup-coverage"
        )
        display = (
            canonical_json(selected)
            if (frame or structured_coverage) and selected is not None
            else _display(selected)
        )
        rows.append(
            f"{output.require('field')} = {display}"
            + (f" {unit}" if unit else "")
            + (f" ({frame})" if frame else "")
        )
        origins = tuple(table(row) for row in sequence(output.require("origins")))
        labels = {
            "inline": "Authored inline",
            "owned-file": "Authored in owned file",
            "asset": "Authored in owned asset",
            "shared-ref": "Shared reference",
            "compose-source": "Base composition source",
            "compose-edit": "Composition edit",
            "default/derived": "Deterministic model default or derived value",
        }
        for origin in origins:
            label = labels.get(str(origin.get("category")), str(origin.get("category")))
            source = origin.get("source", "")
            owner_field = origin.get("field")
            location = f": {source}" if source else ""
            if origin.get("line") is not None:
                location += f":line {origin.require('line')}"
            details: list[str] = []
            if owner_field and owner_field != output.get("field"):
                details.append(str(owner_field))
            if origin.get("operation") is not None:
                details.append(f"operation {origin.require('operation')}")
            if details:
                location += f" ({', '.join(details)})"
            rows.append(f"  {label}{location}")
    elif action in {"graph", "refs"}:
        rows.append(f"{len(value.snapshot.inputs)} declared inputs")
        labels = {
            "file": "Owned file",
            "ref": "Shared reference",
            "compose": "Composition",
            "asset": "Owned asset",
            "library": "Library index",
        }
        rows.extend(
            f"  {edge.owner} --{edge.relationship}--> {edge.target}"
            if action == "graph"
            else f"  {labels.get(edge.relationship, edge.relationship)}: {edge.target}"
            for edge in value.snapshot.edges
            if edge.relationship != "root"
        )
    elif action == "inspect":
        if descriptor is not None and descriptor.summary is not None:
            rows.extend(f"  {label}: {display}" for label, display in descriptor.summary(value))
        owned = value.snapshot.owned_sources(value.path or path.resolve())
        shared = {edge.target for edge in value.snapshot.edges if edge.relationship == "ref"}
        composed = {edge.target for edge in value.snapshot.edges if edge.relationship == "compose"}
        assets = {edge.target for edge in value.snapshot.edges if edge.relationship == "asset"}
        rows.extend(
            (
                f"  Owned sources: {len(owned)}",
                f"  Shared references: {len(shared)}",
                f"  Composition sources: {len(composed)}",
                f"  Assets: {len(assets)}",
            )
        )
        rows.append("Use --json for the complete resolved state.")
    else:
        rows.append(f"Valid source: {path}")
    return "\n".join(rows)
