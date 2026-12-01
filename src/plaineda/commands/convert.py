"""Convert units in a complete, already-extracted Footprint or Board source package."""

from __future__ import annotations

import argparse
import shutil
from contextlib import nullcontext
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

from plaineda.application import Context
from plaineda.board import comparison as board_comparison
from plaineda.board import source as board_source
from plaineda.board.unit_conversion import ConvertedBoard, convert_board_units
from plaineda.commands.parsing import CommandGroup as CommandGroup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import (
    Table,
    Value,
    canonical_json,
    dumps,
    freeze,
    load,
    sequence,
    table,
    text,
)
from plaineda.core.package_layout import PackageLayout
from plaineda.core.project import Project
from plaineda.core.publication_group import PublicationGroup
from plaineda.core.resolution import Resolver
from plaineda.core.source_clone import clone
from plaineda.core.source_documents import resource_key
from plaineda.core.source_graph import Inline, Snapshot, SourceGraph, source
from plaineda.core.transactions import Publication, content_digest
from plaineda.core.values import EntityId, QuantizationPolicy, Units
from plaineda.core.workspace import Workspace
from plaineda.footprint import artwork_io
from plaineda.footprint import package as footprint_package
from plaineda.footprint.package import Footprint
from plaineda.footprint.sources import Sources, clone_document
from plaineda.footprint.unit_conversion import ConvertedFootprint, convert_sources_units

if TYPE_CHECKING:
    from plaineda.native.allegro.observation import NativeValue, Observation


@dataclass(frozen=True)
class _NativeConversion:
    candidate: Path
    source_units: Units
    target_units: Units
    report: Table
    method: str
    typed_owner_comparison: Literal["NOT_RUN", "PASSED"]
    normalizations: tuple[Table, ...] = ()


@dataclass(frozen=True)
class _SourceConversion:
    domain: Literal["footprint", "board"]
    graph: SourceGraph
    snapshot: Snapshot
    source_units: Units
    target_units: Units
    report: Table
    footprint: Footprint | None = None
    converted_footprint: ConvertedFootprint | None = None
    converted_board: ConvertedBoard | None = None


def parser(sub: CommandGroup) -> argparse.ArgumentParser:
    command = sub.add_parser(
        "convert", help="Convert units in extracted sources or native Allegro designs"
    )
    command.add_argument(
        "manifest", type=Path, help="Complete Footprint/Board TOML manifest or .dra/.brd file"
    )
    command.add_argument("--unit", choices=("mm", "mil", "in", "um"))
    command.add_argument("--accuracy", type=int, choices=range(7))
    command.add_argument(
        "--output",
        type=Path,
        metavar="DESTINATION",
        help=(
            "Write a package directory for TOML input or a same-extension native file; "
            "default: convert in place"
        ),
    )
    command.add_argument(
        "--project",
        type=Path,
        metavar="TOML",
        default=argparse.SUPPRESS,
        help="Use this Project's unit and accuracy defaults",
    )
    return command


def _convert_source_package(
    manifest: Path,
    args: argparse.Namespace,
    resolver: Resolver,
    selected_project: Project | None,
) -> _SourceConversion:
    """Load, convert, and check ownership of a Footprint or Board source package."""
    manifest_document = load(manifest)
    schema = text(manifest_document.get("schema"), "schema")
    if schema == "plaineda/footprint/1":
        graph = resolver.source_graph()
        footprint = footprint_package.read(manifest, resolver, graph=graph)
        snapshot = footprint.snapshot
        if snapshot is None:
            raise PlainEDAError(
                "MISSING_SOURCE_SNAPSHOT", "Footprint conversion needs a source snapshot."
            )
        source_units = footprint.units
        target_units = _target_units(args, selected_project, source_units)
        policy = (
            QuantizationPolicy("ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even")
            if target_units != source_units
            else None
        )
        converted = convert_sources_units(
            Sources.resolved(footprint), target_units, default_quantization=policy
        )
        result = _SourceConversion(
            domain="footprint",
            graph=graph,
            snapshot=snapshot,
            source_units=source_units,
            target_units=target_units,
            report=converted.report_document(source_units, target_units),
            footprint=footprint,
            converted_footprint=converted,
        )
    elif schema == "plaineda/board/1":
        graph = resolver.source_graph()
        resolved = board_source.load(manifest, graph)
        snapshot = resolved.snapshot
        source_units = resolved.value.units
        target_units = _target_units(args, selected_project, source_units)
        converted_board = convert_board_units(resolved.value, target_units, source_only=True)
        result = _SourceConversion(
            domain="board",
            graph=graph,
            snapshot=snapshot,
            source_units=source_units,
            target_units=target_units,
            report=converted_board.report_document(source_units, target_units),
            converted_board=converted_board,
        )
    else:
        raise PlainEDAError(
            "CONVERSION_DOMAIN_UNSUPPORTED",
            f"Unsupported source manifest schema {schema!r}; convert Footprint or Board TOML.",
            str(manifest),
        )
    if any(edge.relationship == "compose" for edge in result.snapshot.edges):
        raise PlainEDAError(
            "CONVERSION_COMPOSITION_UNSUPPORTED",
            "This conversion cannot safely rewrite a composed source without changing its "
            "declared ownership. Convert a complete package with direct owned sources.",
            str(manifest),
        )
    return result


def _validate_output_directory(args: argparse.Namespace, source_root: Path) -> Path:
    """Resolve and validate the target package directory for source conversion."""
    destination = args.output.absolute() if args.output is not None else source_root
    if args.output is not None and destination.suffix.casefold() == ".toml":
        raise PlainEDAError(
            "OUTPUT_PACKAGE_DIRECTORY_REQUIRED",
            "--output selects a package directory, not a manifest file.",
            str(destination),
        )
    if args.output is not None and (
        destination.resolve() == source_root.resolve()
        or destination.resolve().is_relative_to(source_root.resolve())
        or source_root.resolve().is_relative_to(destination.resolve())
    ):
        raise PlainEDAError(
            "OUTPUT_OVERLAPS_INPUT",
            "A package copy must use a destination outside the input package.",
            str(destination),
        )
    return destination


def _publish_source_conversion(
    manifest: Path,
    source_root: Path,
    destination: Path,
    report_path: Path,
    conversion: _SourceConversion,
    context: Context,
    resolver: Resolver,
    *,
    in_place: bool,
    preferences: Snapshot | None = None,
) -> None:
    """Stage, validate, and transactionally commit a converted source package and report."""
    state = context.state(destination)
    inputs = (
        preferences.publication_inputs if preferences is not None else ()
    ) + _publication_inputs(conversion.snapshot, source_root)
    report_document = table(
        freeze(
            {
                "schema": "plaineda/source-unit-conversion/1",
                "domain": conversion.domain,
                "manifest": str(manifest),
                "package": str(destination.resolve()),
                "report": conversion.report,
            }
        )
    )
    if (
        in_place
        and conversion.domain == "board"
        and conversion.source_units != conversion.target_units
    ):
        _publish_board_members(
            manifest,
            source_root,
            report_path,
            conversion,
            context,
            resolver,
            report_document,
            preferences,
        )
        return
    package_publication = Publication(
        destination,
        state,
        replace=in_place,
        inputs=inputs,
        input_guard=preferences.verify_bindings if preferences is not None else None,
    )
    unchanged_board = (
        conversion.domain == "board" and conversion.source_units == conversion.target_units
    )
    keep_in_place = in_place and unchanged_board

    def verify_unchanged_inputs() -> None:
        package_publication.guard_destination_bindings()
        conversion.snapshot.verify_bindings()
        package_publication.verify_inputs()

    report_publication = Publication(
        report_path,
        state,
        inputs=inputs if keep_in_place else (),
        input_guard=verify_unchanged_inputs if keep_in_place else None,
    )
    publications = (
        (report_publication,) if keep_in_place else (package_publication, report_publication)
    )
    with (
        package_publication if keep_in_place else nullcontext(),
        PublicationGroup(publications) as group,
    ):
        if conversion.domain == "footprint":
            if conversion.converted_footprint is None or conversion.footprint is None:
                raise PlainEDAError(
                    "CONVERSION_STATE_INVALID", "Missing converted Footprint state."
                )
            _stage_footprint(
                source_root,
                manifest,
                conversion.graph,
                conversion.footprint,
                conversion.converted_footprint,
                destination,
                package_publication.staged,
                resolver,
            )
            candidate_manifest = package_publication.staged / "footprint.toml"
            candidate = footprint_package.read(
                package_publication.staged,
                resolver,
                graph=resolver.source_graph(locations=((package_publication.staged, destination),)),
            )
            if (
                candidate.units != conversion.target_units
                or candidate.manifest_path != candidate_manifest.resolve()
            ):
                raise PlainEDAError(
                    "CONVERSION_VALIDATION_FAILED", "Converted Footprint did not validate."
                )
        else:
            if conversion.converted_board is None:
                raise PlainEDAError("CONVERSION_STATE_INVALID", "Missing converted Board state.")
            if unchanged_board:
                board = conversion.converted_board.board
                package = clone(
                    conversion.graph,
                    manifest,
                    destination / manifest.name,
                    identity=board.id.value,
                    name=board.name,
                    rewrite_document=clone_document,
                    snapshot=conversion.snapshot,
                )
                package.write(package_publication.staged)
                for path in source_root.rglob("*"):
                    if path.is_symlink() or path.is_junction():
                        raise PlainEDAError(
                            "SYMLINK_NOT_ALLOWED",
                            "Source package entries cannot be links.",
                            str(path),
                        )
                    if path.is_dir():
                        (package_publication.staged / path.relative_to(source_root)).mkdir(
                            parents=True, exist_ok=True
                        )
            else:
                board_source.write_source(
                    conversion.converted_board.board,
                    package_publication.staged / "board.toml",
                    final_manifest=destination / "board.toml",
                    authored_routing=True,
                )
            _preserve_unrelated_files(
                source_root, package_publication.staged, conversion.snapshot, manifest
            )
            conversion.snapshot.verify()
            board_candidate = board_source.load(
                package_publication.staged / "board.toml",
                resolver.source_graph(locations=((package_publication.staged, destination),)),
            )
            board_candidate.snapshot.verify()
            conversion.snapshot.verify()
            changes = board_comparison.compare_source(
                conversion.converted_board.board, board_candidate.value
            )
            if changes:
                change = changes[0]
                expected = _board_source_value(change.before, change.path, conversion.target_units)
                reloaded = _board_source_value(change.after, change.path, conversion.target_units)
                raise PlainEDAError(
                    "CONVERSION_VALIDATION_FAILED",
                    f"Converted Board field {change.path} differs after reload: "
                    f"expected {expected}; reloaded {reloaded}.",
                    change.path,
                )
            report_document = report_document.with_field(
                "generation",
                freeze(
                    [
                        {
                            "path": str(destination / path.relative_to(package_publication.staged)),
                            "digest": content_digest(path),
                        }
                        for path in sorted(
                            board_candidate.snapshot.owned_sources(
                                (package_publication.staged / "board.toml").resolve()
                            )
                        )
                    ]
                ),
            )
        report_publication.staged.write_text(dumps(report_document), encoding="utf-8", newline="\n")
        group.commit()


def _publish_board_members(
    manifest: Path,
    root: Path,
    report_path: Path,
    conversion: _SourceConversion,
    context: Context,
    resolver: Resolver,
    report: Table,
    preferences: Snapshot | None,
) -> None:
    """Publish changed Board files without renaming their containing directory."""
    converted = conversion.converted_board
    if converted is None:
        raise PlainEDAError("CONVERSION_STATE_INVALID", "Missing converted Board state.")
    identity = root.stat().st_dev, root.stat().st_ino
    owned = conversion.snapshot.owned_sources(manifest)
    # Fingerprint individual inputs: grouped publication relocates each retained file,
    # while the containing directory also holds the group's transient writer locks.
    inputs = dict(conversion.snapshot.publication_inputs)
    original_entries: set[Path] = set()
    for path in root.rglob("*"):
        original_entries.add(path)
        if path.is_symlink() or path.is_junction():
            raise PlainEDAError(
                "SYMLINK_NOT_ALLOWED", "Package entries cannot be links.", str(path)
            )
        if path.is_file():
            inputs[path.resolve()] = content_digest(path)
    if preferences is not None:
        inputs.update(preferences.publication_inputs)

    consumer_snapshots: list[Snapshot] = []
    permitted_entries = set(original_entries)
    owned_locks: set[Path] = set()

    def guard() -> None:
        if (root.stat().st_dev, root.stat().st_ino) != identity:
            raise PlainEDAError("DESTINATION_CHANGED", "The Board directory changed.", str(root))
        observed: set[Path] = set()
        for entry in root.rglob("*"):
            if entry.is_symlink() or entry.is_junction():
                raise PlainEDAError("INPUT_CHANGED", "A package entry became a link.", str(entry))
            if entry not in owned_locks:
                observed.add(entry)
        if not original_entries <= observed or not observed <= permitted_entries:
            raise PlainEDAError("INPUT_CHANGED", "The package entries changed.", str(root))
        conversion.snapshot.verify_bindings()
        for snapshot in consumer_snapshots:
            snapshot.verify_bindings()
        if preferences is not None:
            preferences.verify_bindings()

    def verify_board(path: Path, *, staged: bool) -> Snapshot:
        graph = resolver.source_graph(locations=((path.parent, root),) if staged else ())
        candidate = board_source.load(path, graph)
        candidate.snapshot.verify()
        changes = board_comparison.compare_source(converted.board, candidate.value)
        if changes:
            change = changes[0]
            expected = _board_source_value(change.before, change.path, conversion.target_units)
            reloaded = _board_source_value(change.after, change.path, conversion.target_units)
            raise PlainEDAError(
                "CONVERSION_VALIDATION_FAILED",
                f"Converted Board field {change.path} differs after reload: "
                f"expected {expected}; reloaded {reloaded}.",
                change.path,
            )
        return candidate.snapshot

    with TemporaryDirectory(prefix=".plaineda-convert-", dir=root.parent) as temporary:
        staged = Path(temporary) / "package"
        board_source.write_source(
            converted.board,
            staged / manifest.name,
            final_manifest=manifest,
            authored_routing=True,
        )
        original_manifest = load(manifest)
        candidate_manifest = load(staged / manifest.name)
        for name, declaration in original_manifest.entries:
            generated = candidate_manifest.get(name)
            if not isinstance(declaration, Table) or not isinstance(generated, Table):
                continue
            locator, generated_locator = declaration.get("file"), generated.get("file")
            if not isinstance(locator, str) or not isinstance(generated_locator, str):
                continue
            target = (root / locator).resolve()
            if not target.is_relative_to(root) or declaration.get("section") is not None:
                raise PlainEDAError(
                    "CONVERSION_OWNERSHIP_UNSUPPORTED",
                    "In-place conversion cannot publish this owned File binding.",
                    f"{manifest}: {name}.file -> {target}",
                )
            written = staged / generated_locator
            retained = staged / target.relative_to(root)
            if written != retained:
                retained.parent.mkdir(parents=True, exist_ok=True)
                written.replace(retained)
                candidate_manifest = candidate_manifest.with_field(name, declaration)
        (staged / manifest.name).write_text(
            dumps(candidate_manifest), encoding="utf-8", newline="\n"
        )
        _preserve_unrelated_files(root, staged, conversion.snapshot, manifest)
        # A writer can normalize unchanged declarations. Keep their authored bytes.
        for path in staged.rglob("*.toml"):
            original = root / path.relative_to(staged)
            if (
                original.resolve() in owned
                and original.is_file()
                and _same_document(load(original), load(path))
            ):
                shutil.copy2(original, path)
        candidate_snapshot = verify_board(staged / manifest.name, staged=True)
        candidate_owned = candidate_snapshot.owned_sources((staged / manifest.name).resolve())
        final_owned = frozenset(root / p.relative_to(staged) for p in candidate_owned)
        members: list[Publication] = []
        staged_files: list[Path] = []
        for path in sorted(staged.rglob("*")):
            if not path.is_file():
                continue
            target = root / path.relative_to(staged)
            if content_digest(path) == content_digest(target):
                continue
            if target.resolve() not in owned and (
                target.exists() or target.resolve() not in final_owned
            ):
                raise PlainEDAError(
                    "CONVERSION_PATH_COLLISION",
                    "Conversion would change an unowned file.",
                    str(target),
                )
            inputs.setdefault(target.resolve(), "absent")
            staged_files.append(path)
            members.append(
                Publication(
                    target,
                    context.state(root),
                    replace=True,
                    inputs=tuple(inputs.items()),
                    input_guard=guard,
                )
            )
        # Recognize complete co-located Boards by schema, never by folder ownership.
        for sibling in root.glob("*.toml"):
            if sibling == manifest:
                continue
            try:
                sibling_document = load(sibling)
            except PlainEDAError:
                continue
            if sibling_document.get("schema") != "plaineda/board/1":
                continue
            before = board_source.load(sibling, resolver.source_graph())
            inputs.update(before.snapshot.publication_inputs)
            consumer_snapshots.append(before.snapshot)
            after = board_source.load(
                staged / sibling.name, resolver.source_graph(locations=((staged, root),))
            )
            if board_comparison.compare_source(before.value, after.value):
                raise PlainEDAError(
                    "CONVERSION_CONSUMER_CHANGED",
                    "Conversion changes a co-located Board.",
                    str(sibling),
                )
        for member in members:
            member.inputs = tuple(inputs.items())
        report_publication = Publication(
            report_path,
            context.state(root),
            inputs=tuple(inputs.items()),
            input_guard=guard,
        )
        for publication in (*members, report_publication):
            owned_locks.add(publication.lock)
            for entry in (publication.destination, *publication.destination.parents):
                if entry == root:
                    break
                if entry.is_relative_to(root):
                    permitted_entries.add(entry)
        report = report.with_field(
            "generation",
            freeze(
                [
                    {"path": str(root / p.relative_to(staged)), "digest": content_digest(p)}
                    for p in sorted(candidate_owned)
                ]
            ),
        )
        conversion.snapshot.verify()
        guard()
        group = PublicationGroup((*members, report_publication))
        try:
            with group:
                for member, path in zip(members, staged_files, strict=True):
                    shutil.copy2(path, member.staged)
                report_publication.staged.write_text(dumps(report), encoding="utf-8", newline="\n")

                def verify_final() -> None:
                    verify_board(manifest, staged=False)
                    for publication in (*members, report_publication):
                        if content_digest(publication.destination) != publication.published:
                            raise PlainEDAError(
                                "DESTINATION_CHANGED",
                                "A published member changed before commit.",
                                str(publication.destination),
                            )

                group.commit(verify_final)
        except PlainEDAError as error:
            if group.phase != "conflict":
                raise
            diagnostic = error.diagnostic
            raise PlainEDAError(
                diagnostic.code,
                diagnostic.message,
                diagnostic.location,
                f"Review operation {group.identity} with recover {group.identity} "
                f'--state "{context.state(root)}" before retrying.',
            ) from error
        except OSError as error:
            blocked = next((m.destination for m in members if m.phase == "aborted"), root)
            raise PlainEDAError(
                "CONVERSION_PUBLICATION_FAILED",
                f"Board member publication failed: {error}",
                str(blocked),
                f"Review operation {group.identity} with recover {group.identity} "
                f'--state "{context.state(root)}" before retrying.',
            ) from error


def run(
    args: argparse.Namespace,
    workspace: Workspace | None,
    resolver: Resolver,
    project: Project | None,
) -> int:
    """Validate, convert, and transactionally publish one complete source package or design."""
    selected_project = project
    manifest = args.manifest.absolute()
    if manifest.is_symlink() or manifest.is_junction():
        raise PlainEDAError(
            "SYMLINK_NOT_ALLOWED", "A conversion manifest must be a regular file.", str(manifest)
        )
    if manifest.suffix.casefold() in {".dra", ".brd"}:
        return _run_native(manifest, args, workspace, resolver, selected_project)
    if manifest.name.casefold() not in {"footprint.toml", "board.toml"}:
        raise PlainEDAError(
            "CONVERSION_MANIFEST_REQUIRED",
            "Select the complete footprint.toml or board.toml manifest.",
            str(manifest),
        )
    manifest = manifest.resolve()
    source_root = manifest.parent
    if not manifest.is_file():
        raise PlainEDAError(
            "SOURCE_NOT_FOUND", "The selected source manifest does not exist.", str(manifest)
        )

    conversion = _convert_source_package(manifest, args, resolver, selected_project)
    destination = _validate_output_directory(args, source_root)
    context = Context(resolver, workspace, selected_project)
    context.writable(destination)
    if args.output is None:
        context.writable(source_root)
    report_path = _report_path(workspace, destination)
    _publish_source_conversion(
        manifest,
        source_root,
        destination,
        report_path,
        conversion,
        context,
        resolver,
        in_place=args.output is None,
        preferences=_project_snapshot(args, selected_project),
    )

    output = table(
        freeze(
            {
                "ok": True,
                "domain": conversion.domain,
                "manifest": str(manifest),
                "package": str(destination.resolve()),
                "source_units": conversion.source_units.name,
                "source_accuracy": conversion.source_units.accuracy,
                "target_units": conversion.target_units.name,
                "target_accuracy": conversion.target_units.accuracy,
                "converted_fields": conversion.report.get("converted_fields", 0),
                "quantized_fields": conversion.report.get("quantized_fields", 0),
                "report": str(report_path.resolve()),
                "in_place": args.output is None,
            }
        )
    )
    print(canonical_json(output) if args.json else _human(output))
    return 0


def _validate_native_destination(source: Path, suffix: str, args: argparse.Namespace) -> Path:
    """Resolve and validate the output path for native Allegro conversion."""
    destination = args.output.absolute() if args.output is not None else source
    if args.output is None:
        return destination
    if destination.suffix.casefold() != suffix:
        raise PlainEDAError(
            "NATIVE_OUTPUT_EXTENSION_MISMATCH",
            f"Native {suffix} conversion output must also use {suffix}.",
            str(destination),
        )
    if destination.is_dir():
        raise PlainEDAError(
            "NATIVE_OUTPUT_FILE_REQUIRED",
            "--output must be a native file path.",
            str(destination),
        )
    if destination.resolve() == source:
        raise PlainEDAError(
            "OUTPUT_EQUALS_INPUT",
            "--output must differ from the input when the original must remain unchanged.",
            str(destination),
        )
    if destination.exists():
        raise PlainEDAError(
            "DESTINATION_EXISTS",
            "Native conversion does not overwrite an existing --output file.",
            str(destination),
        )
    return destination


def _native_report_document(
    source: Path,
    destination: Path,
    suffix: str,
    prepared: _NativeConversion,
    source_digest: str,
    candidate_digest: str,
) -> Table:
    """Build the native unit-conversion audit report document."""
    return table(
        freeze(
            {
                "schema": "plaineda/native-unit-conversion/1",
                "domain": "board" if suffix == ".brd" else "footprint",
                "source": str(source),
                "destination": str(destination.resolve()),
                "method": prepared.method,
                "source_units": prepared.source_units.name,
                "source_accuracy": prepared.source_units.accuracy,
                "target_units": prepared.target_units.name,
                "target_accuracy": prepared.target_units.accuracy,
                "conversion": prepared.report,
                "native_normalizations": prepared.normalizations,
                "typed_owner_comparison": prepared.typed_owner_comparison,
                "lossless_extraction_claimed": False,
                "source_sha256": source_digest,
                "candidate_sha256": candidate_digest,
            }
        )
    )


def _run_native(
    source: Path,
    args: argparse.Namespace,
    workspace: Workspace | None,
    resolver: Resolver,
    project: Project | None,
) -> int:
    """Convert one native Allegro file and publish only an independently verified candidate."""
    source = source.resolve()
    if not source.is_file():
        raise PlainEDAError("SOURCE_NOT_FOUND", "The native design does not exist.", str(source))
    suffix = source.suffix.casefold()
    if suffix not in {".dra", ".brd"}:
        raise PlainEDAError("NATIVE_FILE_REQUIRED", "Select a .dra or .brd design.", str(source))

    # If the requested profile is fully known from CLI and Project inputs,
    # reject unsupported profiles before launching Allegro or creating outputs.
    _preflight_native_profile(args, project, suffix)
    destination = _validate_native_destination(source, suffix, args)

    context = Context(resolver, workspace, project)
    context.writable(destination)
    if args.output is None:
        context.writable(source)
    source_digest = content_digest(source)
    state = context.state(destination)
    report_path = _report_path(workspace, destination)
    context.writable(report_path)

    preferences = _project_snapshot(args, project)
    native_publication = Publication(
        destination,
        state,
        replace=args.output is None,
        inputs=(preferences.publication_inputs if preferences is not None else ())
        + ((source, source_digest),),
        input_guard=preferences.verify_bindings if preferences is not None else None,
    )
    report_publication = Publication(report_path, state)
    with PublicationGroup((native_publication, report_publication)) as group:
        work = native_publication.directory / "native-work"
        work.mkdir()
        prepared = (
            _prepare_native_board(source, work, args, resolver, project)
            if suffix == ".brd"
            else _prepare_native_footprint(source, work, args, project)
        )
        if content_digest(source) != source_digest:
            raise PlainEDAError(
                "INPUT_CHANGED", "The native source changed during conversion.", str(source)
            )
        candidate_digest = content_digest(prepared.candidate)
        if candidate_digest == "absent":
            raise PlainEDAError(
                "NATIVE_CANDIDATE_MISSING", "The converted native candidate is absent."
            )
        shutil.copyfile(prepared.candidate, native_publication.staged)
        report_document = _native_report_document(
            source, destination, suffix, prepared, source_digest, candidate_digest
        )
        report_publication.staged.write_text(dumps(report_document), encoding="utf-8", newline="\n")

        def verify_published_candidate() -> None:
            if content_digest(native_publication.destination) != candidate_digest:
                raise PlainEDAError(
                    "NATIVE_CANDIDATE_CHANGED",
                    "The published native candidate differs from the verified bytes.",
                    str(native_publication.destination),
                )

        group.commit(verify_published_candidate)

    output = table(
        freeze(
            {
                "ok": True,
                "native": True,
                "domain": "board" if suffix == ".brd" else "footprint",
                "source": str(source),
                "output": str(destination.resolve()),
                "source_units": prepared.source_units.name,
                "source_accuracy": prepared.source_units.accuracy,
                "target_units": prepared.target_units.name,
                "target_accuracy": prepared.target_units.accuracy,
                "converted_fields": prepared.report.get("converted_fields", 0),
                "quantized_fields": prepared.report.get("quantized_fields", 0),
                "report": str(report_path.resolve()),
                "in_place": args.output is None,
                "method": prepared.method,
            }
        )
    )
    print(canonical_json(output) if args.json else _native_human(output))
    return 0


def _preflight_native_profile(
    args: argparse.Namespace, project: Project | None, suffix: str
) -> None:
    unit = args.unit if args.unit is not None else project.units if project else None
    accuracy = args.accuracy if args.accuracy is not None else project.accuracy if project else None
    if unit is not None and accuracy is not None:
        _require_native_profile(Units(unit, accuracy), suffix)


def _target_native_units(args: argparse.Namespace, project: Project | None, source: Units) -> Units:
    unit = (
        args.unit
        if args.unit is not None
        else project.units
        if project and project.units is not None
        else source.name
    )
    accuracy = (
        args.accuracy
        if args.accuracy is not None
        else project.accuracy
        if project and project.accuracy is not None
        else source.accuracy
    )
    return Units(unit, accuracy)


def _require_native_profile(units: Units, suffix: str) -> None:
    if suffix == ".brd":
        from plaineda.native.allegro.board.port import bootstrap

        bootstrap(units)
    else:
        from plaineda.native.allegro.build import require_certified_accuracy

        require_certified_accuracy(units)


def _require_native_source_profile(source: Units, target: Units, suffix: str) -> None:
    """Refuse conversions that cannot faithfully reconstruct an observed source grid."""
    if source == target:
        return
    if source.name == "mil" and source.accuracy == 5:
        raise PlainEDAError(
            "NATIVE_SOURCE_ACCURACY_UNCERTIFIED",
            "The original native design uses mil/5. Its observed precision is preserved, "
            "but faithful geometric conversion is not certified; no downgrade or output "
            "was published.",
            "design.units=mil, design.accuracy=5",
        )
    _require_native_profile(source, suffix)


def _empty_conversion_report(source: Units, target: Units) -> Table:
    return table(
        freeze(
            {
                "schema": "plaineda/length-conversion-report/1",
                "source_units": source.name,
                "source_accuracy": source.accuracy,
                "target_units": target.name,
                "target_accuracy": target.accuracy,
                "converted_fields": 0,
                "quantized_fields": 0,
                "conversions": (),
            }
        )
    )


def _prepare_native_board(
    source: Path,
    work: Path,
    args: argparse.Namespace,
    resolver: Resolver,
    project: Project | None,
) -> _NativeConversion:
    from plaineda.board import engine as board_engine
    from plaineda.board.comparison import compare as compare_board
    from plaineda.native.allegro.board.port import AllegroBoardPort
    from plaineda.native.allegro.runtime import Runtime

    runtime = Runtime.discover(timeout=240)
    port = AllegroBoardPort(runtime)
    observed = port.inspect_native(source, work / "source-observation")
    source_units = observed.board.units
    target_units = _target_native_units(args, project, source_units)
    if source_units == target_units:
        return _NativeConversion(
            source,
            source_units,
            target_units,
            _empty_conversion_report(source_units, target_units),
            "native-copy-no-change",
            "NOT_RUN",
        )

    # Changing units from an uncertified source grid could silently discard
    # original precision, so require both profiles before source reconstruction.
    _require_native_source_profile(source_units, target_units, ".brd")
    _require_native_profile(target_units, ".brd")
    board_engine.audit(observed, port)
    converted = convert_board_units(observed.board, target_units, source_only=True)

    source_manifest = work / "converted-source" / "board.toml"
    board_source.write_source(converted.board, source_manifest)
    resolved = board_source.load(source_manifest, resolver.source_graph())
    if compare_board(
        converted.board,
        resolved.value,
        technology_defaults=observed.technology_defaults,
    ):
        raise PlainEDAError(
            "NATIVE_CONVERSION_SOURCE_MISMATCH",
            "Converted Board source changed during serialization.",
            str(source_manifest),
        )

    candidate = work / "converted.brd"
    board_engine.build(
        source_manifest,
        candidate,
        work / "build-state",
        port,
        graph=resolver.source_graph(),
    )
    return _NativeConversion(
        candidate,
        source_units,
        target_units,
        converted.report_document(source_units, target_units),
        "typed-source-rebuild-independent-reopen",
        "PASSED",
    )


def _prepare_native_footprint(
    source: Path,
    work: Path,
    args: argparse.Namespace,
    project: Project | None,
) -> _NativeConversion:
    from plaineda.native.allegro import observation, source_comparator, source_reader
    from plaineda.native.allegro.profile import BASE_FUNCTIONS
    from plaineda.native.allegro.runtime import Runtime
    from plaineda.native.allegro.skill import string

    runtime = Runtime.discover(timeout=240)
    before = observation.observe(source, work / "source-observation", runtime)
    source_units = source_reader.read_units(before)
    target_units = _target_native_units(args, project, source_units)
    if source_units == target_units:
        return _NativeConversion(
            source,
            source_units,
            target_units,
            _empty_conversion_report(source_units, target_units),
            "native-copy-no-change",
            "NOT_RUN",
        )

    _require_native_source_profile(source_units, target_units, ".dra")
    _require_native_profile(target_units, ".dra")
    label = source.stem
    artifact = EntityId("footprint:native-convert")
    decoded = source_reader.read(before, artifact, label)
    conversion_policy = QuantizationPolicy(
        "ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even"
    )
    converted = convert_sources_units(
        decoded.sources,
        target_units,
        default_quantization=conversion_policy,
    )

    native_units = {
        "mm": "millimeters",
        "mil": "mils",
        "in": "inches",
        "um": "microns",
    }
    operation = work / "native-conversion"
    runtime.run(
        operation,
        f"(axlDBChangeDesignUnits {string(native_units[target_units.name])} "
        f"{target_units.accuracy} nil)\n"
        '(unless (axlSaveDesign ?design "converted.dra" ?noMru t ?noConfirm t) '
        '(error "SAVE_FAILED"))',
        source=source,
        required=(*BASE_FUNCTIONS, "axlDBChangeDesignUnits"),
    )
    candidate = operation / "converted.dra"
    if not candidate.is_file():
        raise PlainEDAError(
            "NATIVE_CANDIDATE_MISSING", "Allegro did not produce a converted DRA.", str(candidate)
        )

    after = observation.observe(candidate, work / "independent-reopen", runtime)
    actual = source_reader.read(after, artifact, label)
    try:
        normalizations = source_comparator.verify(
            converted.sources, actual.sources, master_frames=actual.master_frames
        )
    except PlainEDAError as exc:
        if exc.diagnostic.code != "NATIVE_SOURCE_MISMATCH":
            raise
        raise PlainEDAError(
            "NATIVE_CONVERSION_UNACCOUNTED_CHANGE",
            "The independently reopened DRA differs from the owner-level conversion result; "
            "the candidate and report were not published.",
            exc.diagnostic.location,
            "Keep the original design. This owner/unit route needs a native oracle before it "
            "can convert the observed difference safely.",
        ) from exc
    _verify_native_property_names(before, after)
    return _NativeConversion(
        candidate,
        source_units,
        target_units,
        converted.report_document(source_units, target_units),
        "native-allegro-unit-change-independent-reopen",
        "PASSED",
        tuple(item.document() for item in normalizations),
    )


def _verify_native_property_names(before: Observation, after: Observation) -> None:
    """Require stable visible dictionary name/visibility inventories around DRA conversion."""
    before_inventory = dict(before.inventory)
    after_inventory = dict(after.inventory)
    before_definitions = _property_definition_names(before_inventory.get("property_definitions"))
    after_definitions = _property_definition_names(after_inventory.get("property_definitions"))
    if before_definitions != after_definitions:
        raise PlainEDAError(
            "NATIVE_CONVERSION_STATE_MISMATCH",
            "Native property dictionary names changed during conversion.",
            "property_definitions",
        )
    for key in ("property_user", "property_visibility"):
        left, right = before_inventory.get(key), after_inventory.get(key)
        if left != right:
            raise PlainEDAError(
                "NATIVE_CONVERSION_STATE_MISMATCH",
                "Visible native property name/visibility inventory changed during conversion.",
                key,
            )


def _property_definition_names(value: NativeValue) -> tuple[str, ...]:
    if not isinstance(value, tuple):
        return ()
    names: list[str] = []
    for row in value:
        if not isinstance(row, tuple) or len(row) % 2:
            raise PlainEDAError(
                "NATIVE_CONVERSION_STATE_UNCLASSIFIED",
                "Native property dictionary inventory is malformed.",
                "property_definitions",
            )
        fields: dict[str, NativeValue] = {}
        for index in range(0, len(row), 2):
            key = row[index]
            if not isinstance(key, str):
                raise PlainEDAError(
                    "NATIVE_CONVERSION_STATE_UNCLASSIFIED",
                    "Native property dictionary field has no string key.",
                    "property_definitions",
                )
            fields[key] = row[index + 1]
        name = fields.get("name")
        if not isinstance(name, str):
            raise PlainEDAError(
                "NATIVE_CONVERSION_STATE_UNCLASSIFIED",
                "Native property dictionary entry has no name.",
                "property_definitions",
            )
        names.append(name.casefold())
    if len(names) != len(set(names)):
        raise PlainEDAError(
            "NATIVE_CONVERSION_STATE_UNCLASSIFIED",
            "Native property dictionary inventory has duplicate names.",
            "property_definitions",
        )
    return tuple(sorted(names))


def _native_human(value: Table) -> str:
    action = "copied" if not value.require("in_place") else "converted in place"
    return "\n".join(
        (
            f"Native {value.require('domain')} {action}: {value.require('output')}",
            f"Units: {value.require('source_units')}/{value.require('source_accuracy')} -> "
            f"{value.require('target_units')}/{value.require('target_accuracy')}",
            f"Changed {value.require('converted_fields')} dimension fields; "
            f"{value.require('quantized_fields')} were quantized.",
            f"Verification: {value.require('method')}",
            f"Conversion report: {value.require('report')}",
        )
    )


def _target_units(args: argparse.Namespace, project: Project | None, source: Units) -> Units:
    selected = project
    unit = args.unit if args.unit is not None else selected.units if selected else None
    accuracy = (
        args.accuracy if args.accuracy is not None else selected.accuracy if selected else None
    )
    if unit is None and accuracy is None:
        raise PlainEDAError(
            "CONVERSION_TARGET_REQUIRED",
            "Specify --unit or --accuracy, or select a Project with at least one preference.",
        )
    return Units(unit or source.name, accuracy if accuracy is not None else source.accuracy)


def _project_snapshot(args: argparse.Namespace, project: Project | None) -> Snapshot | None:
    if project is not None and (args.unit is None or args.accuracy is None):
        return project.snapshot
    return None


def _publication_inputs(snapshot: Snapshot, root: Path) -> tuple[tuple[Path, str], ...]:
    inputs = dict(snapshot.publication_inputs)
    inputs[root.resolve()] = content_digest(root)
    return tuple(sorted(inputs.items(), key=lambda item: str(item[0])))


def _board_source_value(value: Value | None, field: str, units: Units) -> str:
    if value is None:
        if field.endswith(".width") and ".segments[" in field:
            return "inherited from the route default (no explicit override)"
        return "absent"
    if field.endswith(".width") and isinstance(value, int | Decimal):
        return f"{value} {units.name}"
    return repr(value) if isinstance(value, str) else canonical_json(value)


def _report_path(workspace: Workspace | None, destination: Path) -> Path:
    if workspace is not None and workspace.root.anchor.casefold() == destination.anchor.casefold():
        directory = workspace.root / workspace.paths.analysis / "unit-conversions"
    else:
        directory = destination.parent / ".plaineda-conversion-reports"
    return directory / f"{uuid4()}.toml"


def _stage_footprint_sections(
    candidate: Footprint,
    converted: ConvertedFootprint,
    owned: frozenset[Path],
    staged_root: Path,
) -> Table:
    """Update owned section files or inline manifest domains and return the manifest table."""
    documents = dict(converted.sources.documents())
    manifest_document = candidate.manifest
    domains = table(manifest_document.get("domains", Table()))
    for section in candidate.sections:
        if section.name == "artwork":
            continue
        desired = documents.get(section.name)
        if desired is None or _same_document(desired, section.document):
            continue
        if section.path is not None:
            _write_owned_document(section.path, desired, owned, staged_root, section.name)
            continue
        raw = domains.get(section.name)
        if not isinstance(raw, Table) or not isinstance(source(raw), Inline):
            raise PlainEDAError(
                "CONVERSION_INLINE_SOURCE_UNSUPPORTED",
                "A converted inline section is not declared as an editable inline source.",
                section.name,
            )
        updated = raw.with_field("inline", desired) if raw.get("inline") is not None else desired
        domains = domains.with_field(section.name, updated)
        manifest_document = manifest_document.with_field("domains", domains)
    return manifest_document


def _stage_footprint_padstacks(
    candidate: Footprint,
    converted: ConvertedFootprint,
    owned: frozenset[Path],
    staged_root: Path,
) -> None:
    """Write modified owned padstack documents for a staged Footprint."""
    converted_padstacks = {item.name: item for item in converted.sources.padstacks}
    for section in candidate.padstacks:
        name = text(section.document.get("name"), "padstack.name")
        desired_padstack = converted_padstacks.get(name)
        if desired_padstack is None:
            raise PlainEDAError(
                "CONVERSION_PADSTACK_MISMATCH", "Converted Padstack is missing.", name
            )
        desired = desired_padstack.document()
        if _same_document(desired, section.document):
            continue
        if section.path is None:
            raise PlainEDAError(
                "CONVERSION_INLINE_SOURCE_UNSUPPORTED",
                "Inline Padstacks cannot be rewritten.",
                name,
            )
        _write_owned_document(section.path, desired, owned, staged_root, f"padstack {name}")


def _stage_footprint_artworks(
    candidate: Footprint,
    converted: ConvertedFootprint,
    owned: frozenset[Path],
    staged_root: Path,
) -> None:
    """Write modified owned artwork layers and pad masters for a staged Footprint."""
    converted_artworks = {item.layer: item for item in converted.sources.artworks}
    for path, artwork in candidate.artworks:
        desired = converted_artworks.get(artwork.layer)
        if desired is None:
            raise PlainEDAError(
                "CONVERSION_ARTWORK_MISMATCH", "Converted artwork layer is missing.", artwork.layer
            )
        if artwork != desired:
            _write_artwork(path, desired, owned, staged_root, artwork.layer)

    converted_masters = {item.name: item for item in converted.sources.masters}
    artwork_section = next(item for item in candidate.sections if item.name == "artwork")
    resources = dict(artwork_section.resources)
    for raw in sequence(artwork_section.document.get("documents", ())):
        row = table(raw)
        if text(row.get("role", "ARTWORK")) == "ARTWORK":
            continue
        name = text(row.require("name"), "artwork.name")
        selected = converted_masters.get(name)
        if selected is None:
            raise PlainEDAError(
                "CONVERSION_ARTWORK_MISMATCH", "Converted pad master is missing.", name
            )
        path = resources[resource_key(row)]
        if selected.artwork != next(
            item.artwork for item in candidate.masters if item.name == name
        ):
            _write_artwork(path, selected.artwork, owned, staged_root, name)


def _stage_footprint(
    source_root: Path,
    source_manifest: Path,
    graph: SourceGraph,
    original: Footprint,
    converted: ConvertedFootprint,
    final_root: Path,
    staged_root: Path,
    resolver: Resolver,
) -> None:
    if original.snapshot is None:
        raise PlainEDAError("CONVERSION_STATE_INVALID", "Missing typed Footprint conversion state.")
    final_manifest = final_root / source_manifest.name
    package = clone(
        graph,
        source_manifest,
        final_manifest,
        identity=original.id.value,
        name=original.name,
        owned_directory=PackageLayout.source(final_manifest).bundle,
        rewrite_document=clone_document,
        snapshot=original.snapshot,
    )
    package.write(staged_root)
    _preserve_unrelated_files(source_root, staged_root, original.snapshot, source_manifest)

    staged_manifest = staged_root / source_manifest.name
    candidate = footprint_package.read(
        staged_root,
        resolver,
        graph=resolver.source_graph(locations=((staged_root, final_root),)),
    )
    if candidate.snapshot is None:
        raise PlainEDAError("CONVERSION_STATE_INVALID", "Missing staged Footprint snapshot.")
    owned: frozenset[Path] = candidate.snapshot.owned_sources(staged_manifest.resolve())
    manifest_document = _stage_footprint_sections(candidate, converted, owned, staged_root)
    _stage_footprint_padstacks(candidate, converted, owned, staged_root)
    _stage_footprint_artworks(candidate, converted, owned, staged_root)

    if manifest_document != candidate.manifest:
        staged_manifest.write_text(dumps(manifest_document), encoding="utf-8", newline="\n")


def _same_document(left: Table, right: Table) -> bool:
    return left.without("source") == right.without("source")


def _write_owned_document(
    path: Path, document: Table, owned: frozenset[Path], root: Path, owner: str
) -> None:
    selected = path.resolve()
    if selected not in owned:
        raise PlainEDAError(
            "CONVERSION_SHARED_SOURCE",
            "Unit conversion would modify a shared Ref source; it remains unchanged.",
            f"{owner}: {selected}",
            "Create an owned source copy before converting this package.",
        )
    if not selected.is_relative_to(root.resolve()):
        raise PlainEDAError(
            "CONVERSION_OWNED_SOURCE_RELOCATION_FAILED",
            "An owned source was not staged inside the package candidate.",
            str(selected),
        )
    selected.write_text(dumps(document), encoding="utf-8", newline="\n")


def _write_artwork(
    path: Path,
    artwork: object,
    owned: frozenset[Path],
    root: Path,
    owner: str,
    *,
    preserve_id: bool = False,
) -> None:
    from plaineda.footprint.artwork import Artwork

    if not isinstance(artwork, Artwork):
        raise PlainEDAError(
            "CONVERSION_ARTWORK_MISMATCH", "Invalid converted artwork value.", owner
        )
    selected = path.resolve()
    if selected not in owned:
        raise PlainEDAError(
            "CONVERSION_SHARED_SOURCE",
            "Unit conversion would modify shared artwork; the Ref remains unchanged.",
            f"{owner}: {selected}",
            "Create an owned artwork source before converting this package.",
        )
    if not selected.is_relative_to(root.resolve()):
        raise PlainEDAError(
            "CONVERSION_OWNED_SOURCE_RELOCATION_FAILED",
            "An owned artwork source was not staged inside the package candidate.",
            str(selected),
        )
    artwork_io.write_sources(selected, artwork, preserve_id=preserve_id)


def _preserve_unrelated_files(
    source_root: Path,
    candidate_root: Path,
    snapshot: Snapshot,
    manifest: Path,
) -> None:
    owned_sources = snapshot.owned_sources(manifest.resolve())
    owned = set(owned_sources)
    owned.update(
        Path(edge.target).resolve()
        for edge in snapshot.edges
        if edge.relationship == "asset" and Path(edge.owner).resolve() in owned_sources
    )
    for path in source_root.rglob("*"):
        if path.is_symlink() or path.is_junction():
            raise PlainEDAError(
                "SYMLINK_NOT_ALLOWED", "Source package files cannot be links.", str(path)
            )
        target = candidate_root / path.relative_to(source_root)
        if path.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        if not path.is_file():
            continue
        if target.exists():
            if path.resolve() in owned:
                continue
            if content_digest(target) != content_digest(path):
                raise PlainEDAError(
                    "CONVERSION_PATH_COLLISION",
                    "A generated package file collides with unrelated input content.",
                    str(target),
                )
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)


def _human(value: Table) -> str:
    return "\n".join(
        (
            f"Converted {value.require('domain')} package: {value.require('package')}",
            f"Units: {value.require('source_units')}/{value.require('source_accuracy')} -> "
            f"{value.require('target_units')}/{value.require('target_accuracy')}",
            f"Changed {value.require('converted_fields')} dimension fields; "
            f"{value.require('quantized_fields')} were quantized.",
            f"Conversion report: {value.require('report')}",
        )
    )
