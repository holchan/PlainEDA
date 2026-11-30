"""Source-only electrical metal characterization at a study temperature."""

import re
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

from plaineda.analysis.interpolation import linear_rational
from plaineda.analysis.quantities import decimal_from_rational
from plaineda.analysis.trace_resistance import inspection as trace_inspection
from plaineda.board.model import Board
from plaineda.core.composition import field_path
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, canonical_json, freeze, table
from plaineda.core.provenance import Provenance, explain
from plaineda.core.source_graph import Ref, SourceGraph
from plaineda.footprint.materials import Library


@dataclass(frozen=True)
class MetalBinding:
    """Retain one selected electrical curve and its unresolved layer overrides."""

    board_material: str
    source: Path
    locator: str
    material: str
    rows: tuple[tuple[Decimal, ...], ...]
    interpolation: str | None
    board_scalar: Decimal | None
    conductivity: Fraction | None
    evaluation: Table | None
    row_indices: tuple[int, ...]
    layers: tuple[Table, ...]
    issues: tuple[Table, ...]


def _document(value: object) -> Table:
    return table(freeze(value))


def _quantity(value: Decimal, unit: str) -> Table:
    return _document({"value": value, "unit": unit})


def _field(key: str) -> str:
    segment = key if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", key) else canonical_json(key)
    return "materials." + segment


def _text(value: Value | None, location: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PlainEDAError("EXPECTED_TEXT", "Expected nonempty text.", location)
    return value


def _issue(code: str, location: str, message: str) -> Table:
    return _document(
        {
            "code": code,
            "location": location,
            "message": message,
            "remedy": "Resolve the authored material selection before physical analysis.",
        }
    )


def _evaluate(
    rows: tuple[tuple[Decimal, ...], ...], temperature: Decimal, policy: str | None
) -> tuple[Table | None, tuple[int, ...], str, Fraction | None]:
    ordered = sorted((row[0], row[1], index) for index, row in enumerate(rows))
    for coordinate, sigma, index in ordered:
        if coordinate == temperature:
            return (
                _document(
                    {
                        "evaluation": "exact",
                        "rows": (index,),
                        "rounded": False,
                        "conductivity": _quantity(sigma, "S/m"),
                        "temperature": _quantity(temperature, "degC"),
                    }
                ),
                (index,),
                "",
                Fraction(sigma),
            )
    if temperature < ordered[0][0] or temperature > ordered[-1][0]:
        return None, (), "MODEL_TEMPERATURE_UNCOVERED", None
    if policy is None:
        return None, (), "INTERPOLATION_REQUIRED", None
    upper = next(index for index, row in enumerate(ordered) if row[0] > temperature)
    lo, low_value, low_row = ordered[upper - 1]
    hi, high_value, high_row = ordered[upper]
    coefficient = linear_rational(temperature, lo, hi, low_value, high_value)
    value, rounded = decimal_from_rational(coefficient)
    return (
        _document(
            {
                "evaluation": "interpolated",
                "rows": (low_row, high_row),
                "rounded": rounded,
                "conductivity": _quantity(value, "S/m"),
                "temperature": _quantity(temperature, "degC"),
            }
        ),
        (low_row, high_row),
        "",
        coefficient,
    )


def _within_number_bounds(value: Fraction) -> bool:
    """Match the bounded Analysis-number magnitude contract without Decimal rounding."""
    magnitude = abs(value)
    return magnitude < Fraction(10**101) and magnitude >= Fraction(1, 10**100)


def _sheet_resistance(conductivity: Fraction, thickness: Decimal, millimeters: Decimal) -> Table:
    """Render 1/(sigma*t) using exact decimal inputs and Analysis rounding policy."""
    thickness_m = Fraction(thickness) * Fraction(millimeters) / 1000
    quotient = Fraction(1, 1) / (conductivity * thickness_m)
    if not _within_number_bounds(quotient):
        return _document({"sheet_resistance_limitation": {"reason": "product-number-bounds"}})
    try:
        value, rounded = decimal_from_rational(quotient, round_terminating_over_limit=True)
    except PlainEDAError as error:
        if error.diagnostic.code != "INVALID_NUMBER":
            raise
        return _document({"sheet_resistance_limitation": {"reason": "product-number-bounds"}})
    if not _within_number_bounds(Fraction(value)):
        return _document({"sheet_resistance_limitation": {"reason": "product-number-bounds"}})
    return _document(
        {
            "sheet_resistance": _quantity(value, "ohm/sq"),
            "rounded": rounded,
        }
    )


def resolve(
    source: Table,
    path: Path,
    board: Board,
    temperature: Decimal,
    graph: SourceGraph,
    *,
    board_path: Path,
) -> tuple[MetalBinding, ...]:
    """Resolve explicit library members, refusing unsupported or invalid metal data."""
    raw = source.get("materials")
    if raw is None:
        return ()
    bindings: list[MetalBinding] = []
    for key, raw_binding in table(raw, f"{path}:materials").entries:
        field = _field(key)
        location = f"{path}:{field}"
        relation = table(raw_binding, location)
        for name, _ in relation.entries:
            if name not in {"ref", "material", "interpolation"}:
                raise PlainEDAError(
                    "UNKNOWN_AUTHORED_FIELD",
                    "Unsupported material binding field.",
                    f"{location}.{name}",
                )
        locator = _text(relation.get("ref"), location + ".ref")
        member = _text(relation.get("material", key), location + ".material")
        raw_policy = relation.get("interpolation")
        if raw_policy is not None and raw_policy != "linear-in-temperature":
            raise PlainEDAError(
                "INTERPOLATION_UNSUPPORTED",
                "Expected linear-in-temperature.",
                location + ".interpolation",
            )
        policy = "linear-in-temperature" if raw_policy is not None else None
        bulk = next((item for item in board.technology.materials if item.name == key), None)
        if bulk is None:
            raise PlainEDAError("MATERIAL_IDENTITY_NOT_FOUND", "Unknown Board material.", location)
        try:
            target = graph.locator(locator, path)
            document = graph.resolve_table(
                Ref(locator),
                owner=path,
                expected_schema="plaineda/footprint-materials/1",
                allow_compose=False,
            )
        except PlainEDAError as error:
            diagnostic = error.diagnostic
            raise PlainEDAError(
                diagnostic.code, diagnostic.message, location + ".ref", diagnostic.remedy
            ) from error
        target = graph.owner(document, target)
        try:
            library = Library.read(document)
        except PlainEDAError as error:
            diagnostic = error.diagnostic
            raise PlainEDAError(
                diagnostic.code,
                diagnostic.message,
                f"{target}:{diagnostic.location or 'materials'}",
                diagnostic.remedy,
            ) from error
        material = next(
            (item for item in library.materials if item.name.casefold() == member.casefold()), None
        )
        if material is None:
            raise PlainEDAError(
                "MATERIAL_MEMBER_NOT_FOUND",
                "Missing explicit library material.",
                location + ".material" if relation.get("material") is not None else location,
            )
        model = next((item for item in material.models if item.kind == "metal"), None)
        selector = f"materials[name={canonical_json(material.name)}].models[type=metal]"
        if model is None:
            raise PlainEDAError(
                "METAL_MODEL_REQUIRED",
                "The selected material needs a metal table.",
                f"{target}:materials[name={canonical_json(material.name)}].models",
            )
        for index, row in enumerate(model.rows):
            if row[1] <= 0:
                raise PlainEDAError(
                    "CONDUCTIVITY_NOT_POSITIVE",
                    "Metal conductivity must be positive.",
                    f"{target}:{selector}.rows[index={index}]",
                )
        evaluation, row_indices, issue, conductivity = _evaluate(model.rows, temperature, policy)
        problems: list[Table] = []
        if issue:
            issue_location = (
                location if issue == "INTERPOLATION_REQUIRED" else f"{path}:temperature"
            )
            problems.append(
                _issue(issue, issue_location, "The metal curve cannot cover this query.")
            )
        layers: list[Table] = []
        for layer in board.technology.layers:
            if layer.material != key or layer.function.value not in {"signal", "plane"}:
                continue
            item = _document({"name": layer.name})
            if layer.conductivity is not None:
                item = item.with_field("disposition", "override-unresolved").with_field(
                    "board_override", _quantity(layer.conductivity, "mho/cm")
                )
                layer_field = f"technology.layers[name={canonical_json(layer.name)}].conductivity"
                origins = explain(
                    graph,
                    graph.document(board_path),
                    field_path(layer_field),
                    board_path,
                )
                owner = origins[-1]
                problems.append(
                    _issue(
                        "MATERIAL_LAYER_PRECEDENCE_UNDEFINED",
                        f"{owner.source}:{'.'.join(owner.field)}",
                        "The layer conductivity override has no defined model precedence.",
                    )
                )
            elif evaluation is None:
                item = item.with_field("disposition", "unavailable")
            else:
                item = item.with_field("disposition", "bound").with_field(
                    "effective_conductivity", evaluation.require("conductivity")
                )
                if layer.thickness is None:
                    item = item.with_field(
                        "sheet_resistance_limitation",
                        Table((("reason", "missing-thickness"),)),
                    )
                elif layer.thickness == 0:
                    item = item.with_field(
                        "sheet_resistance_limitation",
                        Table((("reason", "zero-thickness"),)),
                    )
                elif conductivity is not None:
                    for name, value in _sheet_resistance(
                        conductivity, layer.thickness, board.units.millimeters
                    ).entries:
                        item = item.with_field(name, value)
            item = item.with_field(
                "trace_segments", trace_inspection(board, board_path, graph, item, conductivity)
            )
            layers.append(item)
        bindings.append(
            MetalBinding(
                key,
                target,
                locator,
                material.name,
                model.rows,
                policy,
                bulk.conductivity,
                conductivity,
                evaluation,
                row_indices,
                tuple(layers),
                tuple(problems),
            )
        )
    return tuple(bindings)


def inspection(bindings: tuple[MetalBinding, ...]) -> Table:
    """Describe characterized conductivity without granting solver readiness."""
    return Table(
        tuple(
            (
                binding.board_material,
                _document(
                    {
                        "source": str(binding.source),
                        "ref": binding.locator,
                        "material": binding.material,
                        "evaluations": (binding.evaluation,)
                        if binding.evaluation is not None
                        else (),
                        "layers": binding.layers,
                        **(
                            {"board_scalar": _quantity(binding.board_scalar, "mho/cm")}
                            if binding.board_scalar is not None
                            else {}
                        ),
                    }
                ),
            )
            for binding in bindings
        )
    )


def issues(bindings: tuple[MetalBinding, ...]) -> tuple[Table, ...]:
    """Collect located query coverage and layer precedence dispositions."""
    return tuple(issue for binding in bindings for issue in binding.issues)


def semantic(bindings: tuple[MetalBinding, ...]) -> Table:
    """Retain complete selected curves while excluding relocatable source paths."""
    return Table(
        tuple(
            (
                binding.board_material,
                _document(
                    {
                        "material": binding.material,
                        "rows": binding.rows,
                        **(
                            {"interpolation": binding.interpolation}
                            if binding.interpolation
                            else {}
                        ),
                    }
                ),
            )
            for binding in bindings
        )
    )


def provenance(
    binding: MetalBinding,
    owner: Path,
    graph: SourceGraph,
    *,
    layer_name: str | None = None,
    board: Board | None = None,
    board_path: Path | None = None,
) -> tuple[Provenance, ...]:
    """Locate temperature, contributing model rows and optional layer inputs."""
    origins = list(explain(graph, graph.document(owner), ("temperature",), owner))
    selector = f"materials[name={canonical_json(binding.material)}].models[type=metal].rows"
    for index in binding.row_indices:
        origins.extend(
            explain(
                graph,
                graph.document(binding.source),
                field_path(f"{selector}[index={index}]"),
                binding.source,
            )
        )
    if layer_name is not None:
        study_document = graph.document(owner)
        relation = table(table(study_document.require("materials")).require(binding.board_material))
        binding_path = _field(binding.board_material)
        for field in ("ref", "material", "interpolation"):
            if relation.get(field) is not None:
                origins.extend(
                    explain(
                        graph,
                        study_document,
                        field_path(f"{binding_path}.{field}"),
                        owner,
                    )
                )
        if board is not None and board_path is not None:
            layer = next(item for item in board.technology.layers if item.name == layer_name)
            layer_field = f"technology.layers[name={canonical_json(layer_name)}]"
            board_document = graph.document(board_path)
            for field in ("material", "thickness"):
                if field == "thickness" and layer.thickness is None:
                    continue
                origins.extend(
                    explain(
                        graph,
                        board_document,
                        field_path(f"{layer_field}.{field}"),
                        board_path,
                    )
                )
            origins.extend(explain(graph, board_document, ("units",), board_path))
    return tuple(dict.fromkeys(origins))
