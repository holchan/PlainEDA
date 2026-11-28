"""Expose workspace operations through one installed and portable command interface."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import overload

from plaineda.commands import artifacts as artifact_commands
from plaineda.commands import artwork as artwork_command
from plaineda.commands import board as board_commands
from plaineda.commands import capture as capture_commands
from plaineda.commands import convert as convert_command
from plaineda.commands import doctor as doctor_command
from plaineda.commands import footprint as footprint_commands
from plaineda.commands import max as max_commands
from plaineda.commands import recover as recover_command
from plaineda.commands import refactor as refactor_commands
from plaineda.commands import reference as reference_command
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, canonical_json, freeze, table
from plaineda.core.project import Project, resolve_project
from plaineda.core.resolution import Provider, Resolver
from plaineda.core.workspace import (
    Workspace,
    WorkspaceError,
    discover_workspace,
    initialize_workspace,
)
from plaineda.documentation import manual_path, serve_manual

from . import __version__


class ProductParser(argparse.ArgumentParser):
    """Accept shared options anywhere without losing repeated library providers."""

    @overload
    def parse_args(
        self, args: Iterable[str] | None = None, namespace: None = None
    ) -> argparse.Namespace: ...

    @overload
    def parse_args[T](self, args: Iterable[str] | None, namespace: T) -> T: ...

    @overload
    def parse_args[T](self, *, namespace: T) -> T: ...

    def parse_args(
        self, args: Iterable[str] | None = None, namespace: object | None = None
    ) -> object:
        tokens = list(sys.argv[1:] if args is None else args)
        shared: list[str] = []
        remaining: list[str] = []
        index = 0
        while index < len(tokens):
            token = tokens[index]
            if token == "--":
                remaining.extend(tokens[index:])
                break
            option = token.split("=", 1)[0]
            if option in {"--workspace", "--library", "--json", "--project"}:
                shared.append(token)
                if option != "--json" and "=" not in token and index + 1 < len(tokens):
                    index += 1
                    shared.append(tokens[index])
            else:
                remaining.append(token)
            index += 1
        return super().parse_args(
            [*shared, *remaining], argparse.Namespace() if namespace is None else namespace
        )


@dataclass(frozen=True)
class CommandInterface:
    """Retain parser instances for generation of the exact command reference."""

    root: argparse.ArgumentParser
    commands: tuple[argparse.ArgumentParser, ...]


def command_interface() -> CommandInterface:
    """Build the parser shared by every entry point and generated reference."""
    parser = ProductParser(
        prog="plaineda", description="Create, inspect, and rebuild electronic design sources."
    )
    parser.add_argument("--version", action="version", version=f"PlainEDA {__version__}")
    parser.add_argument(
        "--workspace", type=Path, metavar="PATH", help="Select a workspace explicitly"
    )
    parser.add_argument(
        "--project",
        type=Path,
        metavar="TOML",
        help="Select a Project's unit and accuracy preferences where supported",
    )
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")
    parser.add_argument("--json", action="store_true", help="Emit exact JSON for automation")
    parser.add_argument(
        "--library",
        action="append",
        default=[],
        metavar="NAME=PATH",
        help="Add an explicit library provider; repeat to combine",
    )
    init = sub.add_parser("init", help="Create a workspace in an empty directory")
    init.add_argument("path", type=Path, nargs="?", help="Directory to initialize")
    init.add_argument("--name", help="Workspace display name")
    status = sub.add_parser("status", help="Inspect workspace and configured locations")
    docs = sub.add_parser("docs", help="Open the local documentation")
    result = sub.add_parser("result", help="Read a saved offline analysis result")
    result.add_argument("report", type=Path)
    result.add_argument("quantity", nargs="?")
    result.add_argument("--at", dest="at")
    result.add_argument("--at-hz", dest="at_hz", help=argparse.SUPPRESS)
    result.add_argument("--at-s", help="Exact stored time in seconds (CSDF only)")
    result.add_argument("--voltage", nargs=2, metavar=("POSITIVE", "NEGATIVE"))
    result.add_argument("--events", action="store_true", help="Stored CSDF digital updates")
    docs.add_argument("--path", type=Path, help="Use a specific built documentation directory")
    docs.add_argument(
        "--port", type=int, default=8765, help="Preferred loopback port (0 selects a port)"
    )
    docs.add_argument("--no-open", action="store_true", help="Serve without opening a browser")
    footprint = footprint_commands.parsers(sub)
    doctor = doctor_command.parser(sub)
    artwork = artwork_command.parsers(sub)
    max_editor = max_commands.parsers(sub)
    recovery = recover_command.parser(sub)
    artifacts = artifact_commands.parsers(sub)
    capture = capture_commands.parsers(sub)
    board = board_commands.parsers(sub)
    new_cmd = sub.add_parser(
        "new", help="Create a new Footprint, Symbol, Schematic, or Board source"
    )
    new_cmd.add_argument("domain", choices=("footprint", "symbol", "schematic", "board"))
    new_cmd.add_argument("name", help="Display name")
    new_cmd.add_argument("--id", dest="identity", help="Choose a stable source key")
    new_cmd.add_argument("--template", help="Copy an existing source or template")
    new_cmd.add_argument("--output", type=Path, help="Destination path")
    new_cmd.add_argument("--unit", choices=("mm", "mil", "in", "um"), default="mm")
    new_cmd.add_argument("--accuracy", type=int, choices=range(7), default=4)
    refactor = refactor_commands.parsers(sub)
    reference = sub.add_parser(
        "reference", help="Consult canonical schemas and deterministic defaults"
    )
    conversion = convert_command.parser(sub)
    from plaineda.application import registry

    reference.add_argument("domain", choices=registry().domains)
    selection = reference.add_mutually_exclusive_group()
    selection.add_argument(
        "--schema",
        metavar="SECTION",
        help="Emit JSON Schema or a typed source-structure descriptor",
    )
    selection.add_argument("--blank", metavar="SECTION", help="Emit the section's blank TOML")
    commands = (
        init,
        status,
        docs,
        result,
        *footprint,
        reference,
        conversion,
        doctor,
        *artwork,
        *max_editor,
        recovery,
        *artifacts,
        *capture,
        *board,
        new_cmd,
        *refactor,
    )
    for command in commands:
        command.add_argument(
            "--json",
            action="store_true",
            default=argparse.SUPPRESS,
            help="Emit JSON for automation",
        )
        command.add_argument(
            "--workspace",
            type=Path,
            default=argparse.SUPPRESS,
            metavar="PATH",
            help="Select a workspace explicitly",
        )
        command.add_argument(
            "--library",
            action="append",
            default=argparse.SUPPRESS,
            metavar="NAME=PATH",
            help="Add an explicit library provider",
        )
    return CommandInterface(parser, commands)


def _workspace_document(workspace: Workspace) -> Table:
    return table(
        freeze(
            {
                "name": workspace.name,
                "path": str(workspace.root),
                "valid": True,
                "paths": dict(workspace.paths.items()),
                "mounts": [
                    {"name": mount.name, "path": mount.path, "read_only": mount.read_only}
                    for mount in workspace.mounts
                ],
            }
        )
    )


def _status(workspace: Workspace, machine: bool = False) -> None:
    if machine:
        print(canonical_json(_workspace_document(workspace)))
        return
    print(f"Workspace: {workspace.name}")
    print(f"Location:  {workspace.root}")
    print("Manifest:  valid")
    print("\nLocations (relative to the workspace):")
    for key, value in workspace.paths.items():
        print(f"  {key:<10} {value}/")
    print("\nLibrary mounts:")
    for mount in workspace.mounts:
        mode = "read only" if mount.read_only else "writable"
        print(f"  {mount.name}: {mount.path}/ ({mode})")


def _home(
    checkout: Path | None, explicit: Path | None, interactive: bool, machine: bool = False
) -> int:
    workspace = discover_workspace(Path.cwd(), explicit, checkout)
    if machine:
        output = table(
            freeze(
                {
                    "version": __version__,
                    "workspace_found": workspace is not None,
                    "commands": [
                        "new",
                        "footprint",
                        "symbol",
                        "schematic",
                        "board",
                        "validate",
                        "inspect",
                        "graph",
                        "refs",
                        "why",
                        "diff",
                        "build",
                        "extract",
                        "edit",
                        "convert",
                        "artwork",
                        "doctor",
                        "reference",
                        "refactor",
                        "max",
                        "recover",
                        "init",
                        "status",
                        "docs",
                    ],
                }
            )
        )
        if workspace:
            output = output.with_field("workspace", _workspace_document(workspace))
        print(canonical_json(output))
        return 0
    print(f"PlainEDA {__version__}")
    if workspace:
        print(f"Workspace: {workspace.name}\nLocation: {workspace.root}")
    else:
        print("Use source files directly, or create a workspace: plaineda init <directory>")
    print(
        "\nCreate: new · footprint · symbol · schematic · board\n"
        "Use: validate · inspect · edit · build · extract · convert\n"
        "Explore: reference · docs · --help"
    )
    if not interactive:
        return 0
    while True:
        print(
            "\n1  Inspect workspace\n2  Create a workspace\n3  Open documentation"
            "\n4  Create a Footprint\n5  Create a Symbol\n6  Create a Schematic"
            "\n7  Create a Board\n0  Exit"
        )
        try:
            choice = input("\nSelect an action: ").strip()
            if choice == "0":
                return 0
            if choice == "1":
                if workspace:
                    _status(workspace)
                else:
                    print("No workspace selected. Create one with action 2.")
            elif choice == "2":
                default = checkout / "workspace" if checkout else Path.cwd()
                entered = input(f"Workspace directory [{default}]: ").strip()
                workspace, created = initialize_workspace(Path(entered) if entered else default)
                print(
                    f"Workspace {'created' if created else 'already initialized'}: {workspace.root}"
                )
            elif choice == "3":
                serve_manual(manual_path(checkout))
            elif choice in {"4", "5", "6", "7"}:
                domain = {"4": "footprint", "5": "symbol", "6": "schematic", "7": "board"}[choice]
                name = input(f"{domain.title()} name: ").strip()
                arguments = [domain, "new", name]
                if workspace is not None:
                    arguments.extend(["--workspace", str(workspace.root)])
                if workspace is None:
                    label = "directory" if domain == "footprint" else "TOML file"
                    destination = input(f"Destination {label}: ").strip()
                    if not destination:
                        print("Choose a destination to create this source.")
                        continue
                    arguments.extend(["--output", destination])
                main(arguments, checkout=checkout)
            else:
                print("Choose an action from 0 to 7.")
        except (OSError, WorkspaceError, ValueError) as exc:
            print(f"PlainEDA: {exc}", file=sys.stderr)
        except (EOFError, KeyboardInterrupt):
            print()
            return 0


def _resolver(args: argparse.Namespace, workspace: Workspace | None) -> Resolver:
    providers: list[Provider] = []
    for item in args.library:
        name, separator, path = item.partition("=")
        if not separator or not name or not path:
            raise PlainEDAError("INVALID_LIBRARY", "Use --library NAME=PATH.")
        providers.append(Provider(name, Path(path).resolve()))
    return Resolver.workspace(workspace, tuple(providers))


def main(argv: list[str] | None = None, *, checkout: Path | None = None) -> int:
    """Run the same shared operations from installed and portable entry points."""
    args = command_interface().root.parse_args(argv)
    try:
        project: Project | None = None
        generic_project_supported_extract = args.command == "extract" and Path(
            args.file
        ).suffix.lower() in {".dra", ".brd"}
        project_supported_extract = (
            generic_project_supported_extract
            or (args.command == "footprint" and args.footprint_command == "extract")
            or (args.command == "board" and args.board_command == "extract")
        )
        capture_extract = (
            args.command in {"symbol", "schematic"} and args.capture_command == "extract"
        ) or (args.command == "extract" and Path(args.file).suffix.lower() in {".olb", ".dsn"})
        is_extract = project_supported_extract or capture_extract
        supports_project = project_supported_extract or args.command == "convert"
        workspace_context: Workspace | None = None
        if args.project is not None and not supports_project:
            raise PlainEDAError(
                "PROJECT_CONTEXT_UNSUPPORTED",
                "--project supplies unit and accuracy preferences only to Footprint/Board "
                "extraction and source conversion.",
                str(args.project),
            )
        if is_extract or supports_project:
            workspace_context = discover_workspace(Path.cwd(), args.workspace, checkout)
            if supports_project:
                project = resolve_project(args.project, workspace_context)
            if is_extract and getattr(args, "output", None) is None and workspace_context is None:
                if checkout is None:
                    raise PlainEDAError(
                        "WORKSPACE_REQUIRED",
                        "Extraction without --output requires a selected Workspace.",
                        remedy=(
                            "Pass --output PATH, select an initialized workspace with "
                            "--workspace PATH, or run from a portable checkout."
                        ),
                    )
                workspace_context, _ = initialize_workspace(checkout / "workspace")
        if args.command == "result":
            from plaineda.analysis import csdf_readback, pspice_readback, touchstone_readback
            from plaineda.analysis.readback import ReportError, parse_frequency

            try:
                raw = args.report.read_bytes()
                csdf = (
                    args.report.suffix.lower() == ".csd"
                    or re.match(rb"#H[ \t]*(?:\r|\n|$)", raw.lstrip()) is not None
                )
                if csdf:
                    waveform = csdf_readback.read(raw)
                    selectors = sum(
                        (args.quantity is not None, args.voltage is not None, args.events)
                    )
                    coordinates = sum((args.at is not None, args.at_s is not None))
                    if (
                        args.at_hz is not None
                        or selectors > 1
                        or coordinates > 1
                        or bool(selectors) != bool(coordinates)
                    ):
                        raise PlainEDAError(
                            "RESULT_QUERY_INVALID",
                            "Select one CSDF query and one time, or inventory only.",
                            str(args.report),
                            "Use a stored alias, --voltage POS NEG or --events with --at '46 ns'.",
                        )
                    if not selectors:
                        result = waveform.inventory()
                    else:
                        seconds = csdf_readback.parse_time(
                            args.at_s if args.at_s is not None else args.at,
                            bare_seconds=args.at_s is not None,
                        )
                        if args.voltage is not None:
                            voltage = waveform.voltage(args.voltage[0], args.voltage[1], seconds)
                            result = voltage.document()
                            if not args.json:
                                print(
                                    f"V({args.voltage[0]},{args.voltage[1]}): {voltage.value} V "
                                    f"at {seconds} s (derived)"
                                )
                                return 0
                        elif args.events:
                            events = waveform.events(seconds)
                            result = events.document()
                            if not args.json:
                                print(
                                    f"Digital updates at {seconds} s: {len(events.records)} records"
                                )
                                channels = waveform.digital.channels
                                for record in events.records:
                                    words = ", ".join(
                                        f"{channels[word.index - 1].aliases[0].name}={word.token}"
                                        for word in record.words
                                    )
                                    print(f"  line {record.line}: {words}")
                                return 0
                        else:
                            stored = waveform.query(args.quantity, seconds)
                            result = stored.document()
                            if not args.json:
                                print(
                                    f"{args.quantity}: {stored.value} {stored.channel.unit} "
                                    f"at {seconds} s"
                                )
                                return 0
                    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
                    return 0
                if args.at_s is not None or args.voltage is not None or args.events:
                    raise PlainEDAError(
                        "RESULT_QUERY_INVALID",
                        "Time, voltage and event selectors require CSDF.",
                        str(args.report),
                        "Use frequency options for AC Print or Touchstone.",
                    )
                touchstone = args.report.suffix.lower() == ".s2p" or raw.lstrip().startswith(
                    (b"!", b"#", b"[")
                )
                report = touchstone_readback.read(raw) if touchstone else pspice_readback.read(raw)
                if args.quantity is None:
                    if args.at is not None or args.at_hz is not None:
                        raise PlainEDAError(
                            "RESULT_QUERY_INVALID",
                            "Supply a quantity with a frequency.",
                            str(args.report),
                            "Select a quantity from the report inventory.",
                        )
                    result = report.inventory()
                else:
                    if (args.at is None) == (args.at_hz is None):
                        raise PlainEDAError(
                            "RESULT_QUERY_INVALID",
                            "Supply exactly one frequency option.",
                            str(args.report),
                            "Use --at '1 kHz' with the saved quantity.",
                        )
                    hz = parse_frequency(
                        args.at_hz if args.at_hz is not None else args.at,
                        bare_hz=args.at_hz is not None,
                        allow_zero=touchstone,
                    )
                    sample = report.query(args.quantity, hz)
                    result = sample.document()
                    if not args.json:
                        value = (
                            f"{sample.value[0]} + ({sample.value[1]})j"
                            if isinstance(sample, touchstone_readback.Sample)
                            else sample.value
                        )
                        print(f"{sample.quantity}: {value} {sample.unit} at {sample.at_hz} Hz")
                        return 0
                print(
                    json.dumps(result, sort_keys=True, separators=(",", ":"))
                    if isinstance(result, dict)
                    else canonical_json(result)
                )
                return 0
            except ReportError as exc:
                diagnostic = exc.diagnostic
                raise PlainEDAError(
                    diagnostic.code,
                    diagnostic.message,
                    f"{args.report}:line {exc.line}",
                    diagnostic.remedy,
                ) from exc
            except OSError as exc:
                raise PlainEDAError(
                    "RESULT_READ_FAILED",
                    str(exc),
                    str(args.report),
                    "Provide a readable saved report file.",
                ) from exc
        if args.command == "convert":
            return convert_command.run(
                args,
                workspace_context,
                _resolver(args, workspace_context),
                project,
            )
        if args.command == "init":
            if args.path is not None and args.workspace is not None:
                raise WorkspaceError("Select the init destination using PATH or --workspace, once.")
            target = (
                args.path or args.workspace or (checkout / "workspace" if checkout else Path.cwd())
            )
            workspace, created = initialize_workspace(target, args.name)
            if args.json:
                print(canonical_json(_workspace_document(workspace).with_field("created", created)))
                return 0
            print(f"Workspace {'created' if created else 'already initialized'}: {workspace.root}")
            print("Version plaineda.toml and the canonical sources in Git.")
        elif args.command == "status":
            workspace = discover_workspace(Path.cwd(), args.workspace, checkout)
            if workspace is None:
                raise WorkspaceError("No workspace found. Run plaineda init <directory>.")
            _status(workspace, args.json)
        elif args.command == "artwork":
            workspace = discover_workspace(Path.cwd(), args.workspace, checkout)
            return artwork_command.run(args, workspace, _resolver(args, workspace))
        elif args.command == "refactor":
            workspace = discover_workspace(Path.cwd(), args.workspace, checkout)
            return refactor_commands.run(args, workspace, _resolver(args, workspace))
        elif args.command in {"symbol", "schematic"}:
            workspace = discover_workspace(Path.cwd(), args.workspace, checkout)
            return capture_commands.run(args, workspace, _resolver(args, workspace))
        elif args.command == "board":
            workspace = discover_workspace(Path.cwd(), args.workspace, checkout)
            return board_commands.run(args, workspace, _resolver(args, workspace), project)
        elif args.command == "new":
            workspace = discover_workspace(Path.cwd(), args.workspace, checkout)
            resolver = _resolver(args, workspace)
            if args.domain == "footprint":
                selected = argparse.Namespace(**{**vars(args), "footprint_command": "new"})
                return footprint_commands.run(selected, workspace, resolver, project)
            template_path = Path(args.template) if args.template else None
            if args.domain in {"symbol", "schematic"}:
                selected = argparse.Namespace(
                    **{
                        **vars(args),
                        "capture_domain": args.domain,
                        "capture_command": "new",
                        "template": template_path,
                    }
                )
                return capture_commands.run(selected, workspace, resolver)
            selected = argparse.Namespace(
                **{**vars(args), "board_command": "new", "template": template_path}
            )
            return board_commands.run(selected, workspace, resolver, project)
        elif args.command == "max":
            workspace = discover_workspace(Path.cwd(), args.workspace, checkout)
            return max_commands.run(args, workspace, checkout)
        elif args.command == "recover":
            workspace = discover_workspace(Path.cwd(), args.workspace, checkout)
            return recover_command.run(args, workspace)
        elif args.command == "doctor":
            workspace = discover_workspace(Path.cwd(), args.workspace, checkout)
            return doctor_command.run(args, workspace, checkout)
        elif args.command == "footprint" or args.command in {
            "validate",
            "inspect",
            "graph",
            "refs",
            "why",
            "build",
            "extract",
            "edit",
            "diff",
        }:
            workspace = discover_workspace(Path.cwd(), args.workspace, checkout)
            resolver = _resolver(args, workspace)
            return (
                footprint_commands.run(args, workspace, resolver, project)
                if args.command == "footprint"
                else artifact_commands.run(args, workspace, resolver, checkout, project=project)
            )
        elif args.command == "reference":
            return reference_command.run(args)
        elif args.command == "docs":
            serve_manual(manual_path(checkout, args.path), args.port, not args.no_open)
        else:
            return _home(
                checkout, args.workspace, sys.stdin.isatty() and sys.stdout.isatty(), args.json
            )
    except (OSError, ValueError, StopIteration) as exc:
        if args.json:
            diagnostic = exc.diagnostic if isinstance(exc, PlainEDAError) else None
            fields = {
                "ok": False,
                "error": diagnostic.code if diagnostic else "OPERATION_FAILED",
                "message": diagnostic.message if diagnostic else str(exc),
                "location": diagnostic.location if diagnostic else "",
                "remedy": diagnostic.remedy if diagnostic else "",
            }
            if diagnostic is not None and diagnostic.report_path:
                fields["report_path"] = diagnostic.report_path
            print(canonical_json(table(freeze(fields))))
        else:
            print(f"PlainEDA: {exc}", file=sys.stderr)
            if isinstance(exc, PlainEDAError):
                if exc.diagnostic.location:
                    print(f"At: {exc.diagnostic.location}", file=sys.stderr)
                if exc.diagnostic.remedy:
                    print(exc.diagnostic.remedy, file=sys.stderr)
                if exc.diagnostic.report_path:
                    print(f"Report: {exc.diagnostic.report_path}", file=sys.stderr)
        return 1
    except KeyboardInterrupt as exc:
        report_path = getattr(exc, "report_path", "")
        if args.json:
            fields = {
                "ok": False,
                "error": "CANCELLED",
                "message": "Operation interrupted.",
                "location": "",
                "remedy": "",
            }
            if report_path:
                fields["report_path"] = str(report_path)
            print(canonical_json(table(freeze(fields))))
        else:
            print("\nPlainEDA: Operation interrupted.", file=sys.stderr)
            if report_path:
                print(f"Report: {report_path}", file=sys.stderr)
        return 130
    return 0
