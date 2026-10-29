"""Convert units in a complete, already-extracted Footprint or Board source package."""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from plaineda.application import Context
from plaineda.board import source as board_source
from plaineda.board.unit_conversion import ConvertedBoard, convert_board_units
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, canonical_json, dumps, freeze, load, sequence, table, text
from plaineda.core.package_layout import PackageLayout
from plaineda.core.project import Project
from plaineda.core.publication_group import PublicationGroup
from plaineda.core.resolution import Resolver
from plaineda.core.source_clone import clone
from plaineda.core.source_documents import resource_key
from plaineda.core.source_graph import Inline, Snapshot, SourceGraph, source
from plaineda.core.transactions import Publication, content_digest
from plaineda.core.values import QuantizationPolicy, Units
from plaineda.core.workspace import Workspace
from plaineda.footprint import artwork_io
from plaineda.footprint import package as footprint_package
from plaineda.footprint.package import Footprint
from plaineda.footprint.sources import Sources, clone_document
from plaineda.footprint.unit_conversion import ConvertedFootprint, convert_sources_units


class CommandGroup(Protocol):
    def add_parser(self, name: str, *, help: str = "") -> argparse.ArgumentParser: ...


def parser(sub: CommandGroup) -> argparse.ArgumentParser:
    command = sub.add_parser(
        "convert", help="Convert units in an extracted Footprint or Board source package"
    )
    command.add_argument("manifest", type=Path, help="Complete footprint.toml or board.toml")
    command.add_argument("--unit", choices=("mm", "mil", "in", "um"))
    command.add_argument("--accuracy", type=int, choices=range(7))
    command.add_argument(
        "--output",
        type=Path,
        metavar="DIRECTORY",
        help="Write a converted package copy (default: convert the input package in place)",
    )
    command.add_argument(
        "--project",
        type=Path,
        metavar="TOML",
        default=argparse.SUPPRESS,
        help="Use this Project's unit and accuracy defaults",
    )
    return command


def run(
    args: argparse.Namespace,
    workspace: Workspace | None,
    resolver: Resolver,
    project: Project | None,
) -> int:
    """Validate, convert, and transactionally publish one complete source package."""
    selected_project = project
    manifest = args.manifest.absolute()
    if manifest.is_symlink() or manifest.is_junction():
        raise PlainEDAError(
            "SYMLINK_NOT_ALLOWED", "A conversion manifest must be a regular file.", str(manifest)
        )
    if manifest.suffix.casefold() in {".dra", ".brd"}:
        raise PlainEDAError(
            "NATIVE_CONVERSION_UNAVAILABLE",
            "This command converts extracted TOML sources. Direct Allegro binary conversion "
            "needs a separately qualified native operation.",
            str(manifest),
            "Extract the native file first, then pass its footprint.toml or board.toml manifest.",
        )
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
    manifest_document = load(manifest)
    schema = text(manifest_document.get("schema"), "schema")
    footprint: Footprint | None = None
    if schema == "plaineda/footprint/1":
        domain = "footprint"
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
        report = converted.report_document(source_units, target_units)
        converted_footprint = converted
        converted_board: ConvertedBoard | None = None
    elif schema == "plaineda/board/1":
        domain = "board"
        graph = resolver.source_graph()
        resolved = board_source.load(manifest, graph)
        snapshot = resolved.snapshot
        source_units = resolved.value.units
        target_units = _target_units(args, selected_project, source_units)
        converted_board = convert_board_units(resolved.value, target_units, source_only=True)
        report = converted_board.report_document(source_units, target_units)
        converted_footprint = None
    else:
        raise PlainEDAError(
            "CONVERSION_DOMAIN_UNSUPPORTED",
            f"Unsupported source manifest schema {schema!r}; convert Footprint or Board TOML.",
            str(manifest),
        )

    if any(edge.relationship == "compose" for edge in snapshot.edges):
        raise PlainEDAError(
            "CONVERSION_COMPOSITION_UNSUPPORTED",
            "This conversion cannot safely rewrite a composed source without changing its "
            "declared ownership. Convert a complete package with direct owned sources.",
            str(manifest),
        )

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
    context = Context(resolver, workspace, selected_project)
    context.writable(destination)
    if args.output is None:
        context.writable(source_root)

    state = context.state(destination)
    inputs = _publication_inputs(snapshot, source_root)
    report_path = _report_path(workspace, destination)
    report_document = table(
        freeze(
            {
                "schema": "plaineda/source-unit-conversion/1",
                "domain": domain,
                "manifest": str(manifest),
                "package": str(destination.resolve()),
                "report": report,
            }
        )
    )

    package_publication = Publication(
        destination,
        state,
        replace=args.output is None,
        inputs=inputs,
    )
    report_publication = Publication(report_path, state)
    with PublicationGroup((package_publication, report_publication)) as group:
        if domain == "footprint":
            if converted_footprint is None or footprint is None:
                raise PlainEDAError(
                    "CONVERSION_STATE_INVALID", "Missing converted Footprint state."
                )
            _stage_footprint(
                source_root,
                manifest,
                graph,
                footprint,
                converted_footprint,
                destination,
                package_publication.staged,
                resolver,
            )
            candidate_manifest = package_publication.staged / "footprint.toml"
            candidate = footprint_package.read(
                package_publication.staged, resolver, graph=resolver.source_graph()
            )
            if (
                candidate.units != target_units
                or candidate.manifest_path != candidate_manifest.resolve()
            ):
                raise PlainEDAError(
                    "CONVERSION_VALIDATION_FAILED", "Converted Footprint did not validate."
                )
        else:
            if converted_board is None:
                raise PlainEDAError("CONVERSION_STATE_INVALID", "Missing converted Board state.")
            board_source.write_source(
                converted_board.board, package_publication.staged / "board.toml"
            )
            _preserve_unrelated_files(
                source_root,
                package_publication.staged,
                snapshot,
                manifest,
            )
            candidate = board_source.load(
                package_publication.staged / "board.toml", resolver.source_graph()
            )
            if candidate.value.units != target_units:
                raise PlainEDAError(
                    "CONVERSION_VALIDATION_FAILED", "Converted Board did not validate."
                )
        report_publication.staged.write_text(dumps(report_document), encoding="utf-8", newline="\n")
        group.commit()

    output = table(
        freeze(
            {
                "ok": True,
                "domain": domain,
                "manifest": str(manifest),
                "package": str(destination.resolve()),
                "source_units": source_units.name,
                "source_accuracy": source_units.accuracy,
                "target_units": target_units.name,
                "target_accuracy": target_units.accuracy,
                "converted_fields": report.get("converted_fields", 0),
                "quantized_fields": report.get("quantized_fields", 0),
                "report": str(report_path.resolve()),
                "in_place": args.output is None,
            }
        )
    )
    print(canonical_json(output) if args.json else _human(output))
    return 0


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


def _publication_inputs(snapshot: Snapshot, root: Path) -> tuple[tuple[Path, str], ...]:
    inputs = dict(snapshot.publication_inputs)
    inputs[root.resolve()] = content_digest(root)
    return tuple(sorted(inputs.items(), key=lambda item: str(item[0])))


def _report_path(workspace: Workspace | None, destination: Path) -> Path:
    if workspace is not None and workspace.root.anchor.casefold() == destination.anchor.casefold():
        directory = workspace.root / workspace.paths.analysis / "unit-conversions"
    else:
        directory = destination.parent / ".plaineda-conversion-reports"
    return directory / f"{uuid4()}.toml"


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
    candidate = footprint_package.read(staged_root, resolver, graph=resolver.source_graph())
    if candidate.snapshot is None:
        raise PlainEDAError("CONVERSION_STATE_INVALID", "Missing staged Footprint snapshot.")
    owned: frozenset[Path] = candidate.snapshot.owned_sources(staged_manifest.resolve())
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

    converted_padstacks = {item.name: item for item in converted.sources.padstacks}
    for section in candidate.padstacks:
        name = text(section.document.get("name"), "padstack.name")
        desired_padstack = converted_padstacks.get(name)
        if desired_padstack is None:
            raise PlainEDAError(
                "CONVERSION_PADSTACK_MISMATCH", "Converted Padstack is missing.", name
            )
        desired = desired_padstack.document()
        if not _same_document(desired, section.document):
            if section.path is None:
                raise PlainEDAError(
                    "CONVERSION_INLINE_SOURCE_UNSUPPORTED",
                    "Inline Padstacks cannot be rewritten.",
                    name,
                )
            _write_owned_document(section.path, desired, owned, staged_root, f"padstack {name}")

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
            _write_artwork(path, selected.artwork, owned, staged_root, name, preserve_id=True)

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
        if not path.is_file():
            continue
        if path.is_symlink() or path.is_junction():
            raise PlainEDAError(
                "SYMLINK_NOT_ALLOWED", "Source package files cannot be links.", str(path)
            )
        target = candidate_root / path.relative_to(source_root)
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
