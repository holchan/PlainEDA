"""Expose creation, semantic comparison, and reviewable package edits."""

from __future__ import annotations

import fnmatch
import hashlib
import os
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from plaineda.core.comparison import Change as Change
from plaineda.core.comparison import compare as compare
from plaineda.core.composition import identity_selector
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
from plaineda.core.resolution import EMPTY_RESOLVER, Resolver
from plaineda.core.source_clone import clone
from plaineda.core.transactions import Publication, content_digest, copy_package
from plaineda.core.values import EntityId, Units
from plaineda.footprint.contacts import Padstack, Pin, padstack_registry
from plaineda.footprint.package import Footprint, blank, read, resource
from plaineda.footprint.schema import validate

DEFAULT_UNITS = Units("mm", 4)


def creation_identity(name: str, identity: str | None = None) -> str:
    """Select a stable name-derived identity before opening an authored publication."""
    if not name.strip() or any(ord(char) < 32 for char in name):
        raise PlainEDAError("INVALID_NAME", "A Footprint requires a nonempty display name.")
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", name).strip(".-").lower()
    result = identity or "footprint:" + (
        slug or hashlib.sha256(name.encode("utf-8")).hexdigest()[:16]
    )
    EntityId(result)
    return result


def write_creation(
    target: Path,
    destination: Path,
    name: str,
    *,
    units: Units = DEFAULT_UNITS,
    template: Footprint | None = None,
    identity: str | None = None,
    resolver: Resolver = EMPTY_RESOLVER,
) -> None:
    """Write a new source into caller-owned staging; the caller guards and publishes it."""
    from plaineda.footprint.sources import Sources, clone_document

    identity = creation_identity(name, identity)
    if template:
        for path, fingerprint in template.inputs:
            if content_digest(path) != fingerprint:
                raise PlainEDAError(
                    "INPUT_CHANGED", "The template changed before cloning.", str(path)
                )
        template_manifest = template.manifest_path or template.root / "footprint.toml"
        graph = resolver.source_graph()
        read(template_manifest, resolver, graph=graph)
        copied = clone(
            graph,
            template_manifest,
            destination / "footprint.toml",
            identity=identity,
            name=name,
            rewrite_document=clone_document,
        )
        guarded = dict(template.inputs)
        if any(guarded.get(item.path) != item.digest for item in copied.snapshot.inputs):
            raise PlainEDAError(
                "TEMPLATE_CONTEXT_CHANGED",
                "The template was resolved with a different dependency context.",
                str(template_manifest),
                "Reload the template with the selected library providers.",
            )
        target.mkdir()
        copied.write(target)
        return
    Sources.empty(EntityId(identity), name, units).stage(target)


def create(
    destination: Path,
    name: str,
    state: Path,
    *,
    units: Units = DEFAULT_UNITS,
    template: Footprint | None = None,
    resolver: Resolver = EMPTY_RESOLVER,
    identity: str | None = None,
) -> Footprint:
    """Create an editable package and artwork without copying a native seed."""
    identity = creation_identity(name, identity)
    with Publication(destination, state, inputs=template.inputs if template else ()) as publication:
        write_creation(
            publication.staged,
            destination,
            name,
            units=units,
            template=template,
            identity=identity,
            resolver=resolver,
        )
        publication.commit(lambda candidate: read(candidate, resolver, location=destination))
    return read(destination, resolver)


@dataclass(frozen=True)
class Replacement:
    footprint: Footprint
    changes: tuple[Change, ...]
    pins: Table
    imported_padstack: Table | None = None
    inputs: tuple[tuple[Path, str], ...] = ()


def replace_padstack(
    footprint: Footprint,
    replacement: str,
    *,
    previous: str | None = None,
    pins: tuple[str, ...] = (),
    imported: Path | None = None,
) -> Replacement:
    """Plan padstack replacement by native name and optional pin-number patterns."""
    imported_digest = content_digest(imported) if imported is not None else ""
    imported_document = load(imported) if imported is not None else None
    recipes = tuple(Padstack.read(section.document) for section in footprint.padstacks)
    existing = {recipe.name for recipe in recipes}
    aliases = padstack_registry(recipes)
    if imported_document is not None:
        validate(imported_document, str(imported))
        if imported_document.get("schema") != "plaineda/footprint-padstack/1":
            raise PlainEDAError(
                "PADSTACK_SCHEMA_REQUIRED", "Select a canonical padstack TOML file."
            )
        if imported_document.get("source", ""):
            raise PlainEDAError(
                "PADSTACK_IMPORT_SOURCE",
                "Import a resolved padstack; inherited sources must be bundled first.",
            )
        if imported_document.get("name") != replacement:
            raise PlainEDAError(
                "PADSTACK_NAME_MISMATCH", "Imported padstack name differs from --to."
            )
        if replacement in existing:
            raise PlainEDAError(
                "PADSTACK_NAME_COLLISION",
                "An imported padstack cannot overwrite an existing name.",
            )
    elif replacement not in existing:
        raise PlainEDAError(
            "PADSTACK_NOT_FOUND",
            f"Replacement padstack {replacement!r} is missing.",
            remedy="Use an existing native name or --padstack-path FILE.toml.",
        )
    if previous is not None and previous not in existing:
        raise PlainEDAError("PADSTACK_NOT_FOUND", f"Original padstack {previous!r} is missing.")
    document = footprint.section("pins")
    rows: list[Value] = []
    changes: list[Change] = []
    matched_patterns: set[str] = set()
    for raw, typed_pin in zip(sequence(document.get("pins")), Pin.read_all(document), strict=True):
        pin = table(raw)
        pin_number = text(pin.get("number", ""))
        matches = tuple(
            pattern for pattern in pins if pin_number and fnmatch.fnmatchcase(pin_number, pattern)
        )
        matched_patterns.update(matches)
        selected = (not pins or bool(matches)) and (
            previous is None or aliases[text(pin.require("padstack"))].name == previous
        )
        if selected and aliases[text(pin.require("padstack"))].name != replacement:
            selector = (
                identity_selector(pin, f"number={typed_pin.number}", key="number")
                if typed_pin.kind == "NUMBERED"
                else f"facts={canonical_json(pin.without('id', 'index'))}"
            )
            changes.append(Change(f"pins[{selector}].padstack", pin.get("padstack"), replacement))
            pin = pin.with_field("padstack", replacement)
        rows.append(pin)
    if set(pins) - matched_patterns:
        raise PlainEDAError(
            "PIN_SELECTOR_NOT_FOUND",
            "Some pin patterns did not match any pin.",
            ", ".join(sorted(set(pins) - matched_patterns)),
        )
    if not changes:
        raise PlainEDAError("NO_MATCHING_CHANGE", "The selection produces no padstack changes.")
    if imported is not None and content_digest(imported) != imported_digest:
        raise PlainEDAError("INPUT_CHANGED", "Imported padstack changed during planning.")
    extra = ((imported.resolve(), imported_digest),) if imported is not None else ()
    return Replacement(
        footprint,
        tuple(changes),
        document.with_field("pins", tuple(rows)),
        imported_document,
        (*footprint.inputs, *extra),
    )


def apply_replacement(
    plan: Replacement, state: Path, resolver: Resolver = EMPTY_RESOLVER
) -> Footprint:
    """Apply a reviewed plan only if its exact input generation is still current."""
    footprint = plan.footprint
    if any(content_digest(path) != expected for path, expected in plan.inputs):
        raise PlainEDAError("INPUT_CHANGED", "The package changed after this plan was created.")
    with Publication(footprint.root, state, replace=True, inputs=plan.inputs) as publication:
        copy_package(footprint.root, publication.staged)
        manifest = footprint.manifest
        domains = table(manifest.get("domains"))
        selected = domains.get("pins", "")
        original_section = next(section for section in footprint.sections if section.name == "pins")
        if (
            (
                isinstance(selected, str)
                or isinstance(selected, Table)
                and selected.get("file") is not None
                and not selected.get("section")
            )
            and original_section.path is not None
            and footprint.snapshot is not None
            and original_section.path.is_relative_to(footprint.root)
            and original_section.path
            in footprint.snapshot.owned_sources(
                footprint.manifest_path or footprint.root / "footprint.toml"
            )
        ):
            relative = original_section.path.relative_to(footprint.root).as_posix()
            original = load(original_section.path)
        else:
            relative = "pins-local.toml"
            ordinal = 2
            while (footprint.root / relative).exists():
                relative = f"pins-local-{ordinal}.toml"
                ordinal += 1
            if isinstance(selected, Table):
                original = selected
            elif original_section.path is not None:
                try:
                    locator = Path(
                        os.path.relpath(original_section.path, footprint.root)
                    ).as_posix()
                except ValueError:
                    locator = original_section.path.as_posix()
                original = Table((("ref", locator),))
            else:
                original = blank("pins")
        pins_path = resource(publication.staged, relative)
        pins_path.parent.mkdir(parents=True, exist_ok=True)
        if original.get("inline") is not None:
            original = table(original.require("inline"))
        if original.get("ref") is not None:
            reference = original.without("ref").with_field("source", original.require("ref"))
            stream = (reference,)
        elif original.get("compose") is not None:
            stream = sequence(original.get("compose"))
        else:
            stream = (table(freeze({"source": text(original.get("source", ""))})),)
            authored = original.without("schema", "source")
            if authored.entries:
                stream = (*stream, Table((("set", authored),)))
        changes = Table(
            tuple(
                sorted(
                    (change.path, change.after)
                    for change in plan.changes
                    if change.after is not None
                )
            )
        )
        composed = Table(
            (
                ("compose", (*stream, Table((("set", changes),)))),
                ("domain", "pins"),
                ("schema", "plaineda/composition/1"),
            )
        )
        pins_path.write_text(dumps(composed), encoding="utf-8")
        domains = domains.with_field("pins", relative)
        if plan.imported_padstack is not None:
            padstack_directory = "footprint.sources/padstacks"
            directory = resource(publication.staged, padstack_directory)
            directory.mkdir(parents=True, exist_ok=True)
            from plaineda.core.source_encoding import filenames

            name = text(plan.imported_padstack.require("name"))
            safe_name = filenames(((name, name),))[name]
            destination = resource(directory, safe_name)
            if destination.exists():
                raise PlainEDAError(
                    "PADSTACK_PATH_COLLISION",
                    "The imported padstack filename already exists.",
                )
            destination.write_text(
                dumps(Padstack.read(plan.imported_padstack).document()), encoding="utf-8"
            )
            domains = domains.with_field(
                "padstacks",
                (
                    *sequence(domains.get("padstacks", ())),
                    destination.relative_to(publication.staged).as_posix(),
                ),
            )
        manifest_name = (footprint.manifest_path or footprint.root / "footprint.toml").name
        (publication.staged / manifest_name).write_text(
            dumps(manifest.with_field("domains", domains)), encoding="utf-8"
        )

        def validate_candidate(candidate: Path) -> Footprint:
            staged = read(candidate / manifest_name, resolver, location=footprint.root)
            if _pin_assignments(staged.section("pins")) != _pin_assignments(plan.pins):
                raise PlainEDAError(
                    "REPLACEMENT_PLAN_MISMATCH",
                    "Resolved pin assignments differ from the replacement plan.",
                )
            return staged

        publication.commit(
            validate_candidate
        )
    return read(footprint.root / manifest_name, resolver)


def _pin_assignments(document: Table) -> Counter[tuple[str, str, str]]:
    assignments: Counter[tuple[str, str, str]] = Counter()
    for raw in sequence(document.get("pins")):
        pin = table(raw)
        padstack = text(pin.get("padstack", ""))
        number = text(pin.get("number", ""))
        if number:
            assignments[("number", canonical_json(number), padstack)] += 1
        else:
            facts = canonical_json(pin.without("id", "index", "padstack"))
            assignments[("facts", facts, padstack)] += 1
    return assignments
