"""Expose a preview-first semantic refactor over explicitly selected source roots."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path

from plaineda.application import Context, state_directory
from plaineda.commands.parsing import CommandGroup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import canonical_json, freeze, table
from plaineda.core.refactor import Index, Plan, rows
from plaineda.core.resolution import Reference, Resolver
from plaineda.core.workspace import Workspace


def parsers(sub: CommandGroup) -> tuple[argparse.ArgumentParser, ...]:
    root = sub.add_parser("refactor", help="Review and apply typed semantic-key changes")
    actions = root.add_subparsers(dest="refactor_command", required=True)
    keys = actions.add_parser("keys", help="List supported semantic keys and parent scopes")
    keys.add_argument("file", type=Path)
    rename = actions.add_parser(
        "rename",
        help="Preview a semantic rename; --apply recomputes from current sources",
        description=(
            "Preview lists edits for the sources read by that invocation. "
            "Preview again after changing inputs or the selection. "
            "Apply recomputes and validates the rename from current sources; "
            "input checks and recoverable publication apply within that invocation."
        ),
    )
    rename.add_argument("file", type=Path)
    rename.add_argument("kind")
    rename.add_argument("old")
    rename.add_argument("new")
    rename.add_argument("--scope", default="", help="Exact parent scope from refactor keys")
    rename.add_argument(
        "--within",
        action="append",
        type=Path,
        default=[],
        metavar="SOURCE",
        help="Include an explicit consumer or shared source; repeat to extend the closure",
    )
    rename.add_argument(
        "--apply",
        action="store_true",
        help="Recompute and validate current sources, then publish as one recoverable group",
    )
    return root, keys, rename


def _collect(index: Index, path: Path, resolver: Resolver) -> None:
    graph = index.graph
    schema = graph.resolve_table(path).get("schema")
    if schema == "plaineda/library-index/1":
        from plaineda.core.library import Index as LibraryIndex

        document = graph.document(path)
        LibraryIndex.read(document)
        for row in rows(document, "artifacts"):
            index.key(row, "id", "library-artifact", str(graph.location(path)))
    elif schema == "plaineda/footprint/1":
        from plaineda.footprint.refactor import collect

        collect(index, path, resolver)
    elif schema == "plaineda/footprint-padstack/1":
        from plaineda.footprint.contacts import Padstack

        document = graph.resolve_table(path)
        Padstack.read(document)
        index.key(document, "name", "padstack", str(graph.location(path)))
        if document.get("id") is not None:
            index.key(document, "id", "padstack-id", str(graph.location(path)))
    elif schema == "plaineda/board/1":
        from plaineda.board.refactor import collect

        collect(index, path)
    elif schema == "plaineda/analysis/1":
        from plaineda.analysis.refactor import collect

        collect(index, path)
    elif schema in {"plaineda/symbol/1", "plaineda/collection/1", "plaineda/symbol-unit/1"}:
        from plaineda.symbol.images import provider
        from plaineda.symbol.refactor import collect
        from plaineda.symbol.source import load_collection, unit_source_state

        if schema == "plaineda/symbol-unit/1":
            graph.resolve(path, lambda document: unit_source_state(document, provider(graph, path)))
        else:
            load_collection(path, graph)
        collect(index, path)
    elif schema in {"plaineda/schematic/1", "plaineda/schematic-page/1"}:
        from plaineda.schematic.refactor import collect
        from plaineda.schematic.source import load, load_page

        (load_page if schema == "plaineda/schematic-page/1" else load)(path, graph)
        collect(index, path)
    else:
        raise PlainEDAError(
            "REFACTOR_SOURCE_UNSUPPORTED",
            "Select a Footprint, Symbol, Unit, collection, Page, Schematic or Board.",
            str(path),
        )
    root = graph.resolve_table(path)
    location = index.location(root, "id")
    for token, key in enumerate(index.keys):
        if key.location == location and key.kind in {
            "footprint",
            "symbol",
            "schematic",
            "board",
            "unit",
            "page",
        }:
            index.links(token, graph.document(path), path)
            break


def open_sources(
    primary: Path, within: tuple[Path, ...], resolver: Resolver
) -> tuple[Index, set[int], tuple[Path, ...]]:
    graph = resolver.source_graph()
    index = Index(graph)
    roots: list[Path] = []
    selected: set[int] = set()
    for ordinal, source in enumerate((primary, *within)):
        path = resolver.select(source, graph)
        if path.is_dir():
            from plaineda.application import registry

            candidates = [
                path / name
                for descriptor in registry().descriptors
                for name in descriptor.manifests
                if (path / name).is_file()
            ]
            if len(candidates) != 1:
                raise PlainEDAError("SOURCE_MANIFEST_AMBIGUOUS", "Select the root source file.")
            path = candidates[0]
        roots.append(path.resolve())
        _collect(index, path, resolver)
        if ordinal == 0:
            selected = set(range(len(index.keys)))
    graph.snapshot().verify()
    index.library_references(resolver)
    return index, selected, tuple(dict.fromkeys(roots))


def prepare(
    primary: Path,
    kind: str,
    old: str,
    new: str,
    resolver: Resolver,
    *,
    within: tuple[Path, ...] = (),
    scope: str = "",
) -> tuple[Plan, Callable[[tuple[tuple[Path, Path], ...]], None]]:
    index, selected, roots = open_sources(primary, within, resolver)
    if kind == "library-artifact":
        before, after = Reference.parse(old), Reference.parse(new)
        if before.domain != after.domain or after.provider or after.section:
            raise PlainEDAError(
                "INVALID_RENAME",
                "Keep the artifact domain and use an unqualified complete library key.",
            )
    if kind.startswith("board-cset-") and (
        old.casefold() == "default" or new.casefold() == "default"
    ):
        raise PlainEDAError(
            "INVALID_RENAME",
            "Cannot rename to or from the reserved DEFAULT CSet.",
        )
    plan = index.plan(selected, kind, old, new, scope, roots)
    if plan.key.kind == "board-layer":
        if plan.key.value in {"TOP", "BOTTOM"}:
            raise PlainEDAError(
                "INVALID_RENAME",
                f"{plan.key.value} is a built-in Board conductor and cannot be renamed.",
                plan.key.value,
            )
        if new in {"TOP", "BOTTOM"}:
            raise PlainEDAError(
                "REFACTOR_KEY_COLLISION",
                "The destination key is a built-in Board conductor.",
                new,
            )

    def validate(locations: tuple[tuple[Path, Path], ...]) -> None:
        graph = resolver.source_graph(locations=locations)
        candidate = Index(graph)
        for path in roots:
            _collect(candidate, path, resolver)
        candidate.graph.snapshot().verify()

    plan.validate(validate, state_directory(None, roots[0]))
    return plan, validate


def run(args: argparse.Namespace, workspace: Workspace | None, resolver: Resolver) -> int:
    if args.refactor_command == "keys":
        index, selected, _ = open_sources(args.file, (), resolver)
        keys = [key for ordinal, key in enumerate(index.keys) if ordinal in selected]
        if args.json:
            print(
                canonical_json(
                    table(
                        freeze(
                            {
                                "keys": [
                                    {
                                        "kind": key.kind,
                                        "key": key.value,
                                        "scope": key.scope,
                                        "file": str(key.location.file) if key.location else "",
                                        "field": key.location.label if key.location else "",
                                    }
                                    for key in keys
                                ]
                            }
                        )
                    )
                )
            )
        else:
            for key in keys:
                print(f"{key.kind}: {key.value}  (scope: {key.scope})")
        return 0
    plan, validate = prepare(
        args.file,
        args.kind,
        args.old,
        args.new,
        resolver,
        within=tuple(args.within),
        scope=args.scope,
    )
    if args.apply:
        context = Context(resolver, workspace)
        for path, _ in plan.documents:
            context.writable(path)
        plan.apply(state_directory(workspace, args.file.resolve()), validate)
    if args.json:
        print(
            canonical_json(
                table(
                    freeze(
                        {
                            "applied": args.apply,
                            "kind": plan.key.kind,
                            "old": plan.key.value,
                            "new": plan.new,
                            "scope": plan.key.scope,
                            "changes": [
                                {
                                    "file": str(change.location.file),
                                    "field": change.location.label,
                                    "path": change.location.path,
                                    "field_name": change.location.field_name,
                                    "before": change.before
                                    if change.before is not None
                                    else "<omitted>",
                                    "after": change.after,
                                }
                                for change in plan.changes
                            ],
                        }
                    )
                )
            )
        )
    else:
        print(
            f"{'Applied' if args.apply else 'Preview'}: {plan.key.kind} "
            f"{plan.key.value} -> {plan.new}"
        )
        for change in plan.changes:
            print(
                f"  {change.location.file}: {change.location.label}: "
                f"{change.before!r} -> {change.after!r}"
            )
        if not args.apply:
            print(
                "Sources unchanged. Preview describes the sources read by this invocation. "
                "Preview again after changing inputs or the selection. "
                "With --apply, the rename is recomputed and validated from current sources; "
                "input checks and recoverable publication apply within that invocation."
            )
    return 0
