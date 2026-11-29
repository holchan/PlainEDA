"""Check official generated packages against their writers, layout and second generation."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from shutil import rmtree
from uuid import uuid4

from plaineda.board.comparison import state as board_state
from plaineda.board.source import load as load_board
from plaineda.board.source import write_source as write_board
from plaineda.core.document import dumps, equal, load
from plaineda.footprint import artwork_io
from plaineda.footprint.package import read as read_footprint
from plaineda.footprint.sources import Sources
from plaineda.schematic.comparison import state as schematic_state
from plaineda.schematic.source import load as load_schematic
from plaineda.schematic.source import load_page
from plaineda.schematic.source import write_source as write_schematic
from plaineda.schematic.source import page_source_data
from plaineda.symbol.comparison import collection as symbol_collection
from plaineda.symbol.source import load as load_symbol
from plaineda.symbol.source import load_collection, write_collection, write_source as write_symbol
from plaineda.symbol.source import representation_source_data, representation_views


@contextmanager
def scratch(root: Path):
    state = (root / ".plaineda/canonical-examples").resolve()
    state.mkdir(parents=True, exist_ok=True)
    directory = state / str(uuid4())
    directory.mkdir()
    try:
        yield directory
    finally:
        if not directory.resolve().is_relative_to(state):
            raise RuntimeError("Canonical example cleanup escaped its owned state.")
        rmtree(directory)


def packages(root: Path) -> tuple[Path, ...]:
    result = []
    for path in sorted((root / "docs/examples").rglob("*.toml")):
        document = load(path)
        schema = document.get("schema")
        if (
            path.name == "footprint.toml"
            and schema == "plaineda/footprint/1"
            or path.name == "symbol.toml"
            and schema == "plaineda/symbol/1"
            or path.name == "schematic.toml"
            and schema == "plaineda/schematic/1"
            or path.name == "board.toml"
            and schema == "plaineda/board/1"
            or schema == "plaineda/collection/1"
            and document.get("domain") == "symbol"
        ):
            result.append(path)
    return tuple(result)


def tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def render(source: Path, destination: Path) -> tuple[dict[str, bytes], frozenset[Path]]:
    """Write one generated package and verify semantic equivalence with its input."""
    schema = load(source).require("schema")
    path = destination / source.name
    if schema == "plaineda/footprint/1":
        before = read_footprint(source)
        after = Sources.resolved(before).write(destination, destination.parent / "state")
        same = equal(before.semantic_state, after.semantic_state)
        inputs = frozenset(path for path, _ in before.inputs)
    elif schema == "plaineda/board/1":
        before = load_board(source)
        write_board(before.value, path)
        after = load_board(path)
        same = board_state(before.value) == board_state(after.value)
        inputs = frozenset(item.path for item in before.snapshot.inputs)
    elif schema == "plaineda/schematic/1":
        before = load_schematic(source)
        write_schematic(before.value, path)
        after = load_schematic(path)
        same = schematic_state(before.value) == schematic_state(after.value)
        inputs = frozenset(item.path for item in before.snapshot.inputs)
    else:
        before = load_collection(source)
        if schema == "plaineda/symbol/1":
            write_symbol(load_symbol(source).value, path)
        else:
            write_collection(before.value, path)
        after = load_collection(path)
        same = symbol_collection(before.value.symbols, before.value.defaults) == symbol_collection(
            after.value.symbols, after.value.defaults
        )
        inputs = frozenset(item.path for item in before.snapshot.inputs)
    if not same:
        raise ValueError(f"Canonical writer changed source semantics: {source}")
    return tree(destination), inputs


def validate(root: Path) -> list[str]:
    errors = []
    consumed: set[Path] = set()
    with scratch(root) as storage:
        for index, source in enumerate(packages(root)):
            first = storage / str(index) / "first"
            second = storage / str(index) / "second"
            try:
                expected, inputs = render(source, first)
                consumed.update(inputs)
                repeated, _ = render(first / source.name, second)
                if repeated != expected:
                    errors.append(
                        f"Writer is not a package fixed point: {source.relative_to(root)}"
                    )
                if load(source).get("schema") == "plaineda/collection/1":
                    actual = {source.name: source.read_bytes()}
                    bundle = source.parent / (source.stem + ".sources")
                    actual.update(
                        {bundle.name + "/" + key: value for key, value in tree(bundle).items()}
                    )
                else:
                    actual = tree(source.parent)
                if actual != expected:
                    changed = sorted(
                        key
                        for key in actual.keys() | expected.keys()
                        if actual.get(key) != expected.get(key)
                    )
                    errors.append(
                        f"Noncanonical example package {source.relative_to(root)}: "
                        + ", ".join(changed)
                    )
            except (ValueError, OSError) as exc:
                errors.append(f"{source.relative_to(root)}: {exc}")
        # Standalone sections and composition examples are independent source files.
        for path in sorted((root / "docs/examples").rglob("*.toml")):
            if path.resolve() in consumed:
                continue
            try:
                document = load(path)
                schema = str(document.require("schema"))
                if schema == "plaineda/artwork/1":
                    document = artwork_io.source_data(artwork_io.read(path))
                elif schema == "plaineda/symbol-unit/1":
                    views = representation_views(document)
                    if len(views) != 1:
                        raise ValueError(
                            "A canonical standalone Unit source declares one representation."
                        )
                    document = representation_source_data(str(document.require("id")), views[0])
                elif schema == "plaineda/schematic-page/1":
                    document = page_source_data(load_page(path).value)
                elif schema.startswith("plaineda/footprint-") and document.get("source") == "":
                    document = document.without("source")
                if path.read_bytes() != dumps(document).encode("utf-8"):
                    errors.append(f"Noncanonical standalone example: {path.relative_to(root)}")
            except (ValueError, OSError) as exc:
                errors.append(f"{path.relative_to(root)}: {exc}")
    return errors
