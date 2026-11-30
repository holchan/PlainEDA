"""Authoring reference for bounded EM port studies and rectangular geometry."""

from plaineda.core.document import Table, freeze, table
from plaineda.core.source_reference import Contract, Field, ReferenceRequest
from plaineda.core.type_reference import TypeGraph, node, project_field, reference

SCHEMA = "plaineda/analysis/1"
GEOMETRY_SCHEMA = "plaineda/port-geometry/1"
KINDS = ("em-lumped-ports", "port-geometry", "plaineda/port-geometry/1")


def _record(name: str, fields: tuple[Field, ...], validation: str) -> Table:
    return table(
        freeze(
            {
                "kind": "record",
                "name": name,
                "fields": tuple(project_field(f) for f in fields),
                "validation": validation,
            }
        )
    )


_XYZ = node("array", items=node("number"), length=3)
_BOUNDS = (Field("min", "array", True, structure=_XYZ), Field("max", "array", True, structure=_XYZ))
_TYPES = Table(
    tuple(
        sorted(
            {
                "PortBounds": _record(
                    "PortBounds",
                    _BOUNDS,
                    "Finite decimal XYZ; solids have three positive spans and sheet faces "
                    "exactly two. Bounds are in length_unit, with min <= max.",
                ),
                "PortSheet": _record(
                    "PortSheet",
                    (
                        Field(
                            "faces",
                            "array",
                            True,
                            structure=node("array", items=reference("PortBounds")),
                        ),
                    ),
                    "Ordered authored rows of axis-aligned rectangles; row indices are "
                    "provenance, not persistent identity.",
                ),
                "PortGeometryRef": _record(
                    "PortGeometryRef",
                    (
                        Field(
                            "ref", "string", True, relationships=("ref",), structure=node("string")
                        ),
                    ),
                    "Explicit shared port-geometry source.",
                ),
                "PortSurface": _record(
                    "PortSurface",
                    (
                        Field("sheet", "string", True),
                        Field(
                            "at",
                            "array",
                            True,
                            structure=node(
                                "array",
                                items=node("string", pattern="decimal SPACE um|mm|mil|in"),
                                length=3,
                            ),
                        ),
                    ),
                    "Exact named sheet and unique relative-interior physical pick; closed "
                    "containment detects all ambiguous rows.",
                ),
                "LumpedPort": _record(
                    "LumpedPort",
                    (
                        Field("name", "string", True),
                        Field("surface", "table", True, structure=reference("PortSurface")),
                        Field("positive", "string", True),
                        Field("reference", "string", True),
                        Field(
                            "reference_impedance",
                            "string",
                            True,
                            structure=node("string", pattern="positive decimal SPACE ohm|kohm"),
                        ),
                    ),
                    "Case-insensitively unique nonempty name; exact distinct conductor keys; "
                    "positive real impedance. Opposite whole-edge contacts, no third metal "
                    "or assigned surface touch.",
                ),
            }.items()
        )
    )
)

CONTRACT = Contract(
    "em-lumped-ports",
    SCHEMA,
    (
        Field("schema", "string", True, structure=node("string", const=SCHEMA)),
        Field("kind", "string", True, structure=node("string", const="em-lumped-ports")),
        Field(
            "geometry",
            "table",
            True,
            relationships=("ref",),
            structure=reference("PortGeometryRef"),
        ),
        Field("ports", "array", True, structure=node("array", items=reference("LumpedPort"))),
    ),
    "Exact axis-aligned offline port neighborhood. Native execution is blocked; network output "
    "is unavailable.",
    natural_key="kind",
)


def _geometry_contract() -> Contract:
    return Contract(
        "port-geometry",
        GEOMETRY_SCHEMA,
        (
            Field("schema", "string", True, structure=node("string", const=GEOMETRY_SCHEMA)),
            Field(
                "length_unit",
                "string",
                True,
                structure=node("string", choices=("um", "mm", "mil", "in")),
            ),
            Field(
                "conductors", "table", True, structure=node("map", values=reference("PortBounds"))
            ),
            Field("sheets", "table", True, structure=node("map", values=reference("PortSheet"))),
        ),
        "Exact axis-aligned offline port neighborhood. Native execution is blocked; network output "
        "is unavailable.",
    )


def type_definitions() -> dict[str, Table]:
    """Return authored EM records through a typed public module contract."""
    return {name: table(value) for name, value in _TYPES.entries}


def _graph(contract: Contract) -> TypeGraph:
    graph = TypeGraph((), {})
    graph.records.update(type_definitions())
    graph.record(contract.section, contract.fields, natural_key=contract.natural_key)
    graph.check()
    return graph


def _document(contract: Contract) -> Table:
    graph = _graph(contract)
    return (
        contract.document()
        .with_field("fields", tuple(project_field(field) for field in contract.fields))
        .with_field("types", Table(tuple(graph.reachable((contract.section,)).items())))
        .with_field("type_graph_format", "plaineda/type-reference/1")
    )


def provide(request: ReferenceRequest) -> Table:
    """Expose the same closed source records to humans and programs."""
    geometry = (request.schema or request.blank) != "em-lumped-ports"
    schema = GEOMETRY_SCHEMA if geometry else SCHEMA
    if request.blank:
        return table(
            freeze(
                {
                    "schema": schema,
                    "length_unit": "mm",
                    "conductors": {
                        "SIG": {"min": [0, -1, 1], "max": [1, 1, 2]},
                        "REF": {"min": [0, -1, -1], "max": [1, 1, 0]},
                    },
                    "sheets": {"launch": {"faces": [{"min": [0, -1, 0], "max": [0, 1, 1]}]}},
                }
                if geometry
                else {
                    "schema": schema,
                    "kind": "em-lumped-ports",
                    "geometry": {"ref": "geometry.toml"},
                    "ports": [
                        {
                            "name": "input",
                            "surface": {"sheet": "launch", "at": ["0 mm", "0 mm", "0.5 mm"]},
                            "positive": "SIG",
                            "reference": "REF",
                            "reference_impedance": "50 ohm",
                        }
                    ],
                }
            )
        )
    return _document(_geometry_contract() if geometry else CONTRACT)
