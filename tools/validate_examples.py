"""Validate complete TOML examples through schemas and actual typed domain decoders."""

from __future__ import annotations

import json
import tomllib
from decimal import Decimal
from pathlib import Path

from jsonschema import Draft202012Validator

from plaineda.application import Context, registry
from plaineda.board.source import load as load_board
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import freeze, table
from plaineda.core.resolution import Resolver
from plaineda.footprint import artwork_io
from plaineda.footprint.package import read as read_footprint
from plaineda.footprint.properties import Assignment, Definition, validate_assignments
from plaineda.schematic.source import load as load_schematic
from plaineda.schematic.source import load_page
from plaineda.symbol.source import load_collection, unit_source_state

ROOT = Path(__file__).resolve().parents[1]


def load(path: Path) -> dict:
    """Parse TOML decimals without passing through binary floating point."""
    return tomllib.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)


def schemas() -> dict[str, dict]:
    """Return checked Footprint schemas indexed by their declared source tag."""
    result = {}
    for path in (ROOT / "src/plaineda/footprint/schemas/v1").glob("*.schema.json"):
        value = json.loads(path.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(value)
        tag = value["properties"]["schema"]["const"]
        if tag in result:
            raise ValueError(f"Duplicate source schema: {tag}")
        result[tag] = value
    return result


def semantic_errors(data: dict) -> list[str]:
    """Check cross-field invariants not expressed by the structural JSON Schema."""
    errors = []
    if "extents" in data:
        e = data["extents"]
        if e["min_x"] >= e["max_x"] or e["min_y"] >= e["max_y"]:
            errors.append("Design extents must have positive width and height.")
    for key in ["pins", "texts", "layers", "models", "sets", "nets", "relations", "definitions"]:
        items = data.get(key, [])
        for field in ["id", "index", "name"]:
            values = [item[field] for item in items if field in item]
            if len(values) != len(set(values)):
                errors.append(f"Duplicate {key}.{field}")
    if data.get("schema") == "plaineda/footprint-properties/1":
        try:
            document = table(freeze(data))
            validate_assignments(Definition.read_all(document), Assignment.read_all(document))
        except PlainEDAError as exc:
            errors.append(str(exc))
    for operation in data.get("compose", []):
        if ("include" in operation or "exclude" in operation) and "source" not in operation:
            errors.append("Composition filters require a source operation.")
    return errors


def validate(*, canonical: bool = True) -> list[str]:
    """Validate all complete examples and local package references."""
    validators = {tag: Draft202012Validator(schema) for tag, schema in schemas().items()}
    errors = []
    paths = sorted((ROOT / "docs/examples").rglob("*.toml"))
    contextual_pages: set[Path] = set()
    contextual_board_sources: set[Path] = set()
    for path in paths:
        if load(path).get("schema") == "plaineda/board/1":
            try:
                board = load_board(path)
                contextual_board_sources.update(item.path for item in board.snapshot.inputs)
            except (PlainEDAError, OSError) as exc:
                errors.append(f"{path.relative_to(ROOT)}: {exc}")
        if load(path).get("schema") != "plaineda/schematic/1":
            continue
        try:
            resolved = load_schematic(path)
            contextual_pages.update(resolved.snapshot.owned_sources(path))
        except (PlainEDAError, OSError) as exc:
            errors.append(f"{path.relative_to(ROOT)}: {exc}")
    for path in paths:
        data = load(path)
        validator = validators.get(data.get("schema"))
        if validator is None:
            tag = data.get("schema")
            try:
                if tag in {"plaineda/symbol/1", "plaineda/collection/1"}:
                    load_collection(path)
                elif tag == "plaineda/symbol-unit/1":
                    unit_source_state(table(freeze(data)))
                elif tag == "plaineda/schematic-page/1":
                    # A private Page is checked in its declared Schematic scope.
                    # Unrelated neighboring files cannot supply missing definitions.
                    if path.resolve() not in contextual_pages:
                        load_page(path)
                elif tag == "plaineda/schematic/1":
                    pass  # Checked above, including every declared Page and definition.
                elif tag in {"plaineda/board/1", "plaineda/analysis/1"}:
                    if tag == "plaineda/analysis/1":
                        _validate_analysis_source(path, errors)
                    # Board sources are checked above with their complete explicit closure.
                elif tag == "plaineda/power-map/1":
                    _validate_analysis_source(path, errors)
                elif isinstance(tag, str) and tag.startswith("plaineda/board-"):
                    if path.resolve() not in contextual_board_sources:
                        errors.append(
                            f"Board section has no checked owner: {path.relative_to(ROOT)}"
                        )
                else:
                    errors.append(f"Unknown example schema: {path.relative_to(ROOT)}")
            except (PlainEDAError, OSError) as exc:
                errors.append(f"{path.relative_to(ROOT)}: {exc}")
            continue
        local_errors = sorted(validator.iter_errors(data), key=lambda error: str(error.path))
        for error in local_errors:
            errors.append(f"{path.relative_to(ROOT)}: {list(error.path)}: {error.message}")
        if not local_errors:
            for error in semantic_errors(data):
                errors.append(f"{path.relative_to(ROOT)}: {error}")
            for operation in data.get("compose", []):
                source = operation.get("source")
                if source:
                    try:
                        target = Path(source)
                        if not target.is_absolute():
                            target = path.parent / target
                        if not target.is_file():
                            errors.append(f"Missing composition source: {source}")
                    except ValueError as exc:
                        errors.append(str(exc))
        if data.get("schema") == "plaineda/artwork/1" and not local_errors:
            try:
                artwork_io.read(path)
            except (PlainEDAError, OSError) as exc:
                errors.append(f"{path.relative_to(ROOT)}: {exc}")
        if data.get("kind") == "footprint" and not local_errors:
            try:
                read_footprint(path)
            except (PlainEDAError, OSError) as exc:
                errors.append(f"{path.relative_to(ROOT)}: {exc}")
    if canonical and not errors:
        from canonical_examples import validate as canonical_validation

        errors.extend(canonical_validation(ROOT))
    return errors


def _validate_analysis_source(path: Path, errors: list[str]) -> None:
    """Validate an Analysis source or reusable map through the portable reader."""
    try:
        registry().load(path, Context(Resolver(())), portable=True)
    except PlainEDAError as exc:
        diagnostic = exc.diagnostic
        errors.append(
            f"{path.relative_to(ROOT)}: {diagnostic.code} at {diagnostic.location}: "
            f"{diagnostic.message}"
        )
    except OSError as exc:
        errors.append(f"{path.relative_to(ROOT)}: {exc}")


if __name__ == "__main__":
    result = validate()
    for error in result:
        print(error)
    raise SystemExit(bool(result))
