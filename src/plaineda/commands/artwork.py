"""Canonical text artwork and transient host geometry editing operations."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

from plaineda.application import Context, state_directory
from plaineda.commands.parsing import CommandGroup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import (
    Table,
    canonical_json,
    digest,
    freeze,
    read_json,
    sequence,
    table,
    text,
)
from plaineda.core.resolution import Resolver
from plaineda.core.source_graph import SourceGraph
from plaineda.core.transactions import Publication, content_digest
from plaineda.core.workspace import Workspace
from plaineda.footprint import artwork_io
from plaineda.footprint.artwork import Artwork, artwork_data, artwork_from_data
from plaineda.footprint.artwork_context import validate_role
from plaineda.footprint.package import read as read_package


def parsers(sub: CommandGroup) -> tuple[argparse.ArgumentParser, ...]:
    root = sub.add_parser("artwork", help="List editable artwork scopes")
    commands = root.add_subparsers(dest="artwork_command", required=True, metavar="COMMAND")
    opened = commands.add_parser(
        "open", description="Internal Max transport: Create a transient Max geometry edit session."
    )
    opened.add_argument("file", type=Path, help="Artwork TOML or an owning Footprint")
    opened.add_argument("--owner", type=Path, help="Explicit owning Footprint for helpers/choices")
    opened.add_argument("--artwork", help="Select CLASS/SUBCLASS or a named pad master key")
    opened.add_argument("--session", type=Path, help="Choose the transient session transport")
    scopes = commands.add_parser("scopes", help="List declared editable geometry scopes")
    scopes.add_argument("file", type=Path, help="Footprint manifest or artwork source")
    decode = commands.add_parser(
        "decode",
        description="Internal Max transport: Read canonical artwork as exact geometry JSON.",
    )
    decode.add_argument("file", type=Path)
    decode.add_argument("--max-projection", action="store_true", help="Open a geometry session")
    decode.add_argument("--owner", type=Path, help="Explicit owning Footprint")
    encode = commands.add_parser(
        "encode", description="Internal Max transport: Write exact geometry JSON as canonical TOML."
    )
    encode.add_argument("file", type=Path, help="Geometry JSON input")
    encode.add_argument("--output", required=True, type=Path, help="Artwork TOML destination")
    encode.add_argument("--replace", action="store_true", help="Replace an existing destination")
    host = commands.add_parser(
        "reconcile",
        description="Internal Max transport: Validate an evaluated Max geometry witness.",
    )
    host.add_argument("file", type=Path, help="Transient geometry witness JSON")
    destination = host.add_mutually_exclusive_group(required=True)
    destination.add_argument("--output", type=Path, help="Artwork TOML destination")
    destination.add_argument("--check", action="store_true", help="Validate without writing")
    host.add_argument("--replace", action="store_true", help="Replace an existing destination")
    host.add_argument("--session", type=Path, help="Guard the session's complete input closure")
    host.add_argument("--bind", action="store_true", help="Bind a session to the saved copy")
    host.add_argument("--baseline", default="", help="Projection's semantic baseline digest")
    host.add_argument("--role", choices=("ARTWORK", "SHAPE", "FLASH"), default="ARTWORK")
    host.add_argument("--master-name", default="", help="Native basename for a pad master")
    session_parsers: list[argparse.ArgumentParser] = []
    for name, help_text in (
        ("save", "Commit an edit to its canonical source"),
        ("validate", "Validate a session candidate without saving"),
        ("reload", "Reread source and replace the session baseline"),
    ):
        operation = commands.add_parser(
            name, description="Internal Max transport: " + help_text + "."
        )
        operation.add_argument("file", type=Path, help="Transient session JSON")
        if name != "reload":
            operation.add_argument("--witness", required=True, type=Path)
            operation.add_argument("--baseline", default="")
        session_parsers.append(operation)
    for parser in (opened, decode, encode, host, *session_parsers):
        parser.set_defaults(internal_transport=True)
    return root, opened, scopes, decode, encode, host, *session_parsers


def _selection(
    args: argparse.Namespace, resolver: Resolver
) -> tuple[Path, Path | None, SourceGraph]:
    graph = resolver.source_graph()
    selected = resolver.select(args.file, graph)
    owner = resolver.select(args.owner, graph) if args.owner is not None else None
    if selected.is_dir() or graph.resolve_table(selected).get("schema") == "plaineda/footprint/1":
        owner = selected
        package = read_package(owner, resolver, graph=graph)
        identity = getattr(args, "artwork", None)
        choices = tuple(
            (key, path)
            for section in package.sections
            if section.name == "artwork"
            for key, path in section.resources
            if identity is None or key == identity
        )
        if len(choices) != 1:
            raise PlainEDAError(
                "ARTWORK_SCOPE_REQUIRED",
                "Select one scope with --artwork CLASS/SUBCLASS or a named master key.",
                str(selected),
            )
        selected = choices[0][1]
    return selected, owner, graph


def run(
    args: argparse.Namespace, workspace: Workspace | None, resolver: Resolver | None = None
) -> int:
    """Report rejected mutations separately from missing publication acknowledgements."""
    publications: list[Publication] = []
    try:
        return _run(args, workspace, resolver, observe_publication=publications.append)
    except Exception as exc:
        if not args.json or args.artwork_command not in {"save", "reconcile"}:
            raise
        # Only completed rejection/rollback states prove that retry cannot overwrite
        # a committed generation. Unknown failures retain the host's pending guard.
        rejected = all(
            publication.phase in {"created", "aborted", "rolled_back"}
            and not publication.destination_mutated
            and not publication.previous_retained
            for publication in publications
        )
        diagnostic = exc.diagnostic if isinstance(exc, PlainEDAError) else None
        fields = {
            "schema": "plaineda/max-save-outcome/1",
            "ok": False,
            "publication": "rejected" if rejected else "uncertain",
            "error": diagnostic.code if diagnostic else "OPERATION_FAILED",
            "message": diagnostic.message if diagnostic else str(exc),
            "location": diagnostic.location if diagnostic else "",
            "remedy": diagnostic.remedy if diagnostic else "",
        }
        if diagnostic is not None and diagnostic.report_path:
            fields["report_path"] = diagnostic.report_path
        print(canonical_json(table(freeze(fields))))
        return 1


def _run(
    args: argparse.Namespace,
    workspace: Workspace | None,
    resolver: Resolver | None,
    *,
    observe_publication: Callable[[Publication], None],
) -> int:
    action: str = args.artwork_command
    resolver = resolver if resolver is not None else Resolver.workspace(workspace)
    context = Context(resolver, workspace)
    if action == "scopes":
        graph = resolver.source_graph()
        selected = resolver.select(args.file, graph)
        if (
            selected.is_dir()
            or graph.resolve_table(selected).get("schema") == "plaineda/footprint/1"
        ):
            package = read_package(selected, resolver, graph=graph)
            owned = dict(
                next(section for section in package.sections if section.name == "artwork").resources
            )
            records: list[dict[str, str]] = []
            for item in sequence(package.section("artwork").require("documents")):
                row = table(item)
                identity = text(row.get("id", row.get("layer")))
                records.append(
                    {
                        "id": identity,
                        "source": str(owned[identity]),
                        "owner": str(selected),
                        "role": text(row.get("role", "ARTWORK")),
                        "label": text(row.get("name", row.get("layer", owned[identity].stem))),
                    }
                )
        else:
            artwork = graph.resolve(selected, artwork_from_data).value
            records = [
                {
                    "id": artwork.id,
                    "source": str(selected),
                    "owner": "",
                    "role": "ARTWORK",
                    "label": selected.stem,
                }
            ]
        print(canonical_json(table(freeze({"scopes": records}))))
        return 0
    if action == "open" or (action == "decode" and args.max_projection):
        from plaineda.native.max.edit_session import open_session, write_session

        selected, owner, graph = _selection(args, resolver)
        transport = getattr(args, "session", None) or (
            state_directory(workspace, selected) / "max/sessions" / str(uuid4()) / "session.json"
        )
        transport = transport.resolve()
        if transport.exists():
            raise PlainEDAError("DESTINATION_EXISTS", "Choose a fresh editing session path.")
        context.writable(transport)
        session = open_session(selected, owner=owner, resolver=resolver, graph=graph)
        write_session(transport, session)
        print(
            canonical_json(session.envelope(transport))
            if args.json or action == "decode"
            else f"Artwork ready: {session.baseline.id}\n"
            f"In the PlainEDA toolbar in Max, open: {session.owner or session.source}\n"
            f"Session: {transport}"
        )
        return 0
    if action == "decode":
        graph = resolver.source_graph()
        artwork = graph.resolve(resolver.select(args.file, graph), artwork_from_data).value
        print(canonical_json(artwork_data(artwork)))
        return 0
    if action in {"reload", "save", "validate"}:
        from plaineda.native.max.edit_session import (
            open_session,
            read_session,
            save,
            saved_bindings,
            write_session,
        )
        from plaineda.native.max.reconcile import reconcile

        session = read_session(args.file)
        if not getattr(args, "library", ()) and session.resolver.providers:
            resolver = session.resolver
        if action == "reload":
            context.writable(args.file)
            refreshed = open_session(session.source, owner=session.owner, resolver=resolver)
            write_session(args.file, refreshed)
            print(canonical_json(refreshed.envelope(args.file)))
        else:
            witness = table(read_json(args.witness.read_text(encoding="utf-8")))
            if args.baseline and args.baseline != digest(artwork_data(session.baseline)):
                raise PlainEDAError("SOURCE_CHANGED_DURING_EDIT", "Reload this older projection.")
            candidate = reconcile(witness)
            candidate = session.validate(candidate, witness)
            if action == "save":
                context.writable(session.source)
                bindings = saved_bindings(
                    witness, candidate, artwork_from_data(artwork_io.source_data(candidate))
                )
                refreshed = save(
                    args.file,
                    candidate,
                    state_directory(workspace, session.source),
                    resolver=resolver,
                    expected_baseline=args.baseline,
                    observe_publication=observe_publication,
                    witness=witness,
                )
                bindings = saved_bindings(
                    witness, candidate, artwork_from_data(artwork_data(refreshed.baseline))
                )
                print(
                    canonical_json(refreshed.envelope(args.file).with_field("bindings", bindings))
                )
            else:
                print(canonical_json(artwork_data(candidate)))
        return 0
    fingerprint = content_digest(args.file)
    data = table(read_json(args.file.read_text(encoding="utf-8")))
    artwork: Artwork
    if action == "reconcile":
        from plaineda.native.max.reconcile import reconcile

        artwork = reconcile(data)
    else:
        artwork = artwork_from_data(data)
    inputs = ((args.file.resolve(), fingerprint),)
    if action == "reconcile":
        validate_role(artwork, args.role, args.master_name)
        if args.session is not None:
            from plaineda.native.max.edit_session import read_session

            session = read_session(args.session)
            if args.baseline and args.baseline != digest(artwork_data(session.baseline)):
                raise PlainEDAError("SOURCE_CHANGED_DURING_EDIT", "Reload this older projection.")
            artwork = session.validate(artwork, data)
            session.verify()
            inputs = (
                *inputs,
                *session.inputs,
                (args.session.resolve(), content_digest(args.session)),
            )
        if args.check:
            print(canonical_json(artwork_data(artwork)))
            return 0
    destination: Path = args.output
    context.writable(destination)
    bindings: tuple[Table, ...] = ()
    if action == "reconcile":
        from plaineda.native.max.edit_session import saved_bindings

        # Validate the canonical writer's occurrence mapping before touching a destination.
        bindings = saved_bindings(data, artwork, artwork_from_data(artwork_io.source_data(artwork)))

    def validate_saved(path: Path) -> None:
        from plaineda.native.max.edit_session import saved_bindings

        observed = artwork_io.read(path)
        if action == "reconcile" and saved_bindings(data, artwork, observed) != bindings:
            raise PlainEDAError("MAX_SAVE_MISMATCH", "Staged artwork bindings differ.")

    publication = Publication(
        destination, state_directory(workspace, destination), replace=args.replace, inputs=inputs
    )
    observe_publication(publication)
    with publication:
        artwork_io.write(publication.staged, artwork)
        publication.commit(validate_saved)
    if action == "reconcile" and args.bind:
        from plaineda.native.max.edit_session import open_session, write_session

        transport = (
            state_directory(workspace, destination) / "max/sessions" / str(uuid4()) / "session.json"
        )
        try:
            refreshed = open_session(destination, resolver=resolver)
            write_session(transport, refreshed)
            print(canonical_json(refreshed.envelope(transport).with_field("bindings", bindings)))
        except Exception as exc:
            raise PlainEDAError(
                "MAX_SAVE_COMMITTED",
                "Artwork was committed; reopen it before another Save.",
                str(destination.resolve()),
            ) from exc
        return 0
    print(
        canonical_json(
            table(read_json('{"written":true}')).with_field("path", str(destination.resolve()))
        )
        if args.json
        else f"Saved artwork: {destination.resolve()}"
    )
    return 0
