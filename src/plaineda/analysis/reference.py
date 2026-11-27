"""Human and machine syntax reference for the supported analysis source kind."""

from plaineda.analysis.application import SCHEMA
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, freeze, table
from plaineda.core.source_reference import Contract, Field, ReferenceRequest
from plaineda.core.type_reference import node, reference

_TIME_FIELDS = (
    Field("stop", "string", True, structure=node("string", pattern="decimal SPACE time-unit")),
    Field(
        "maximum_step", "string", True, structure=node("string", pattern="decimal SPACE time-unit")
    ),
    Field(
        "output_step", "string", True, structure=node("string", pattern="decimal SPACE time-unit")
    ),
)
_TIME_TYPE = table(
    freeze(
        {
            "kind": "record",
            "name": "TimeIntervals",
            "fields": tuple(member.document() for member in _TIME_FIELDS),
            "validation": "Finite positive time quantities; maximum_step and output_step do not "
            "exceed stop.",
        }
    )
)
_ROOT_FIELDS = (
    Field("schema", "string", True, structure=node("string", const=SCHEMA)),
    Field("kind", "string", True, structure=node("string", choices=("circuit-transient",))),
    Field(
        "circuit", "string", True, relationships=("asset",), structure=node("string", format=".cir")
    ),
    Field(
        "initial_state",
        "string",
        True,
        structure=node("string", choices=("device-initial-conditions", "equilibrium")),
    ),
    Field("time", "table", True, items="TimeIntervals", structure=reference("TimeIntervals")),
    Field(
        "save",
        "array",
        True,
        items="string",
        structure=node("array", items=node("string", pattern="V(positive-node,negative-node)")),
    ),
)
_CONTRACT = Contract(
    "circuit-transient",
    SCHEMA,
    _ROOT_FIELDS,
    "Passive RC transient study; the declared circuit asset is parsed offline.",
    natural_key="kind",
)


def blank() -> Table:
    return table(
        freeze(
            {
                "schema": SCHEMA,
                "kind": "circuit-transient",
                "circuit": "circuit.cir",
                "initial_state": "device-initial-conditions",
                "time": {"stop": "5 us", "maximum_step": "10 ns", "output_step": "50 ns"},
                "save": ["V(out,0)"],
            }
        )
    )


def provide(request: ReferenceRequest) -> Table:
    if request.schema:
        if request.schema not in {"circuit-transient", SCHEMA}:
            raise PlainEDAError("UNKNOWN_SECTION", "Choose circuit-transient.", request.schema)
        return (
            _CONTRACT.document()
            .with_field("fields", tuple(member.document() for member in _ROOT_FIELDS))
            .with_field("types", Table((("TimeIntervals", _TIME_TYPE),)))
            .with_field("type_graph_format", "plaineda/type-reference/1")
        )
    if request.blank:
        if request.blank != "circuit-transient":
            raise PlainEDAError("UNKNOWN_SECTION", "Choose circuit-transient.", request.blank)
        return blank()
    return table(
        freeze(
            {
                "domain": "analysis",
                "sections": ("circuit-transient",),
                "schema": SCHEMA,
                "schema_export": False,
                "structure_export": "plaineda/source-reference/1",
                "structure_sections": ("circuit-transient",),
            }
        )
    )
