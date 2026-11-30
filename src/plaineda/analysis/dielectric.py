"""Dielectric characterization sources, Board bindings and evaluations."""

from decimal import Decimal
from pathlib import Path

from plaineda.analysis.interpolation import linear
from plaineda.analysis.model import (
    BoardMaterialBinding,
    DielectricCharacterization,
    DielectricPoint,
    Quantity,
)
from plaineda.analysis.quantities import parse_quantity, quantity_document
from plaineda.analysis.source import fail as _fail
from plaineda.analysis.source import fields as _fields
from plaineda.analysis.source import location as _location
from plaineda.analysis.source import required as _required
from plaineda.analysis.source import text as _text
from plaineda.board import model as board_model
from plaineda.core.composition import field_part, lookup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, freeze, sequence, table
from plaineda.core.provenance import Provenance, explain
from plaineda.core.source_graph import Ref, SourceGraph

SCHEMA = "plaineda/dielectric-characterization/1"
_CHARACTERIZATION_FIELDS = frozenset(
    {"schema", "material", "temperature", "interpolation", "points"}
)
_CHARACTERIZATION_POINT_FIELDS = frozenset({"frequency", "relative_permittivity", "loss_tangent"})


def _decimal(value: Value, path: Path, field: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (Decimal, int)):
        _fail("EXPECTED_NUMBER", "Expected a finite decimal number.", path, field)
    number = Decimal(value)
    if not number.is_finite():
        _fail("NONFINITE_NUMBER", "The number must be finite.", path, field)
    return number


def load(
    locator: str,
    path: Path,
    field: str,
    graph: SourceGraph,
) -> DielectricCharacterization:
    try:
        target = graph.locator(locator, path)
    except PlainEDAError as error:
        diagnostic = error.diagnostic
        raise PlainEDAError(
            diagnostic.code,
            diagnostic.message,
            _location(path, field),
            diagnostic.remedy or "Restore the declared dielectric characterization source.",
        ) from error
    document = graph.resolve_table(Ref(locator), owner=path, expected_schema=SCHEMA)
    owner = graph.owner(document, target)
    origin = explain(graph, graph.document(target), (), target)[-1]
    _fields(document, _CHARACTERIZATION_FIELDS, owner, "")
    material = _text(_required(document, "material", owner), owner, "material")
    temperature = parse_quantity(
        _required(document, "temperature", owner), owner, "temperature", "temperature"
    )
    interpolation = _text(_required(document, "interpolation", owner), owner, "interpolation")
    if interpolation != "linear-in-frequency":
        _fail(
            "INTERPOLATION_UNSUPPORTED",
            "Only linear-in-frequency dielectric interpolation is supported.",
            owner,
            "interpolation",
            "Choose linear-in-frequency.",
        )
    rows = sequence(_required(document, "points", owner), _location(owner, "points"))
    if len(rows) < 2:
        _fail(
            "CHARACTERIZATION_TOO_FEW_POINTS",
            "A dielectric characterization needs at least two frequency points.",
            owner,
            "points",
        )
    points: list[DielectricPoint] = []
    previous: Decimal | None = None
    for index, raw_point in enumerate(rows):
        point = table(raw_point, _location(owner, f"points[{index}]"))
        prefix = f"points[{index}]"
        _fields(point, _CHARACTERIZATION_POINT_FIELDS, owner, prefix)
        frequency = parse_quantity(
            _required(point, "frequency", owner, prefix),
            owner,
            f"{prefix}.frequency",
            "frequency",
        )
        if frequency.value <= 0:
            _fail(
                "FREQUENCY_NOT_POSITIVE",
                "Frequencies must be positive.",
                owner,
                f"{prefix}.frequency",
            )
        if previous is not None and frequency.value <= previous:
            code = (
                "DUPLICATE_FREQUENCY" if frequency.value == previous else "FREQUENCY_NOT_ASCENDING"
            )
            _fail(
                code,
                "Dielectric frequencies must be unique and ascending.",
                owner,
                f"{prefix}.frequency",
            )
        permittivity = _decimal(
            _required(point, "relative_permittivity", owner, prefix),
            owner,
            f"{prefix}.relative_permittivity",
        )
        if permittivity <= 0:
            _fail(
                "PERMITTIVITY_NOT_POSITIVE",
                "Relative permittivity must be positive.",
                owner,
                f"{prefix}.relative_permittivity",
            )
        loss = _decimal(
            _required(point, "loss_tangent", owner, prefix), owner, f"{prefix}.loss_tangent"
        )
        if loss < 0:
            _fail(
                "LOSS_TANGENT_NEGATIVE",
                "Loss tangent must be nonnegative.",
                owner,
                f"{prefix}.loss_tangent",
            )
        points.append(DielectricPoint(frequency, permittivity, loss))
        previous = frequency.value
    return DielectricCharacterization(
        owner,
        locator,
        document,
        material,
        temperature,
        interpolation,
        tuple(points),
        graph.read_bytes(owner),
        origin.field,
    )


def bind(
    key: str,
    relation: Table,
    path: Path,
    board: board_model.Board,
    graph: SourceGraph,
    study_temperature: Quantity,
    evaluation_frequencies: tuple[Quantity, ...],
) -> BoardMaterialBinding:
    _fields(relation, frozenset({"ref"}), path, f"materials.{key}")
    locator = _text(
        _required(relation, "ref", path, f"materials.{key}"), path, f"materials.{key}.ref"
    )
    characterization = load(locator, path, f"materials.{key}.ref", graph)
    if characterization.material != key:
        _fail(
            "MATERIAL_IDENTITY_MISMATCH",
            f"Characterization material {characterization.material!r} "
            f"does not match Board identity {key!r}.",
            path,
            f"materials.{key}.ref",
            "Bind a characterization whose material identity is declared by the Board.",
        )
    board_material = next((item for item in board.technology.materials if item.name == key), None)
    if board_material is None:
        _fail(
            "MATERIAL_IDENTITY_NOT_FOUND",
            f"Board material identity {key!r} is not declared by the referenced Board.",
            path,
            f"materials.{key}",
            "Use the exact material identity from Board Technology.",
        )
    temperature_covered = study_temperature.value == characterization.temperature.value
    layers = tuple(
        table(
            freeze(
                {
                    "name": layer.name,
                    "function": layer.function.value,
                    "material": layer.material,
                    **(
                        {"board_scalar": board_material.dielectric_constant}
                        if board_material.dielectric_constant is not None
                        else {}
                    ),
                    **(
                        {"conductivity": layer.conductivity}
                        if layer.conductivity is not None
                        else {}
                    ),
                    **({"frequency": layer.frequency} if layer.frequency is not None else {}),
                    "disposition": (
                        "override-unresolved"
                        if layer.frequency is not None
                        else "bound"
                        if temperature_covered
                        else "unavailable"
                    ),
                }
            )
        )
        for layer in board.technology.layers
        if layer.material == key
    )
    evaluations = tuple(
        _evaluate_characterization(characterization, frequency, path)
        for frequency in evaluation_frequencies
        if temperature_covered
        and characterization.points[0].frequency.value
        <= frequency.value
        <= characterization.points[-1].frequency.value
    )
    return BoardMaterialBinding(
        board_material=key,
        characterization=characterization,
        board_value=board_material.dielectric_constant,
        layers=layers,
        temperature_covered=temperature_covered,
        evaluations=evaluations,
    )


def _bracket(model: DielectricCharacterization, hz: Decimal, study: Path) -> tuple[int, int]:
    for index, point in enumerate(model.points):
        if hz == point.frequency.value:
            return index, index
        if hz < point.frequency.value:
            if index:
                return index - 1, index
            break
    _fail(
        "MODEL_OUT_OF_RANGE",
        "The requested frequency is outside the characterization.",
        study,
        "sweep",
    )


def _evaluate_characterization(
    model: DielectricCharacterization,
    frequency: Quantity,
    path: Path,
) -> Table:
    first, last = _bracket(model, frequency.value, path)
    lower, upper = model.points[first], model.points[last]
    if first == last:
        permittivity, loss, method = lower.relative_permittivity, lower.loss_tangent, "exact"
        permittivity_rounded = loss_rounded = False
    else:
        permittivity, permittivity_rounded = linear(
            frequency.value,
            lower.frequency.value,
            upper.frequency.value,
            lower.relative_permittivity,
            upper.relative_permittivity,
        )
        loss, loss_rounded = linear(
            frequency.value,
            lower.frequency.value,
            upper.frequency.value,
            lower.loss_tangent,
            upper.loss_tangent,
        )
        method = "interpolated"
    bracket = str(first) if first == last else f"{first}:{last}"
    basis_path = ".".join((*model.source_field, f"points[{bracket}]"))
    basis = f"{model.path}:{basis_path}"
    return table(
        freeze(
            {
                "frequency": {"value": frequency.value, "unit": frequency.unit},
                "relative_permittivity": permittivity,
                "loss_tangent": loss,
                "rounded": {
                    "relative_permittivity": permittivity_rounded,
                    "loss_tangent": loss_rounded,
                },
                "evaluation": method,
                "source": str(model.path),
                "model": model.material,
                "basis": basis,
            }
        )
    )


def coefficient_origins(
    model: DielectricCharacterization, hz: Decimal, field: str, study: Path, graph: SourceGraph
) -> tuple[Provenance, ...]:
    first, last = _bracket(model, hz, study)
    paths: list[tuple[str, ...]] = [("temperature",)]
    if first != last:
        paths.append(("interpolation",))
    for index in range(first, last + 1):
        row = f"points[index={index}]"
        paths.extend([(row, "frequency"), (row, field)])
    return tuple(
        event
        for p in paths
        for event in explain(
            graph,
            graph.document(model.path),
            (*model.source_field, *p),
            model.path,
            category="shared-ref",
        )
    )


def provenance(
    graph: SourceGraph, owner: Path, display: Table, path: tuple[str, ...]
) -> tuple[Provenance, ...]:
    if path:
        name, selector = field_part(path[0])
        if name == "points" and selector:
            point = lookup(display, path[:1])
            points = sequence(display.require("points"))
            if isinstance(point, Table):
                path = (f"points[index={points.index(point)}]", *path[1:])
        if (len(path) == 2 and name == "temperature") or (
            len(path) == 3 and name == "points" and field_part(path[1])[0] == "frequency"
        ):
            path = path[:-1]
    return explain(graph, graph.document(owner), path, owner)


def document(model: DielectricCharacterization) -> Table:
    return table(
        freeze(
            {
                "schema": SCHEMA,
                "material": model.material,
                "temperature": quantity_document(model.temperature),
                "interpolation": model.interpolation,
                "points": tuple(
                    {
                        "frequency": quantity_document(point.frequency),
                        "relative_permittivity": point.relative_permittivity,
                        "loss_tangent": point.loss_tangent,
                    }
                    for point in model.points
                ),
            }
        )
    )
