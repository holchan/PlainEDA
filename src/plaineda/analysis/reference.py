"""Human and machine syntax reference for the supported analysis source kind."""

from plaineda.analysis import em_reference
from plaineda.analysis.application import SCHEMA
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, freeze, table
from plaineda.core.source_reference import Contract, Field, ReferenceRequest
from plaineda.core.type_reference import TypeGraph, node, project_field, reference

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
            "fields": tuple(project_field(member) for member in _TIME_FIELDS),
            "validation": "Finite positive time quantities; maximum_step and output_step do not "
            "exceed stop.",
        }
    )
)
_ROOT_FIELDS = (
    Field("schema", "string", True, structure=node("string", const=SCHEMA)),
    Field("kind", "string", True, structure=node("string", const="circuit-transient")),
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


_BOARD_FIELDS = (
    Field("schema", "string", True, structure=node("string", const=SCHEMA)),
    Field("board", "string", True, relationships=("ref",), structure=node("string")),
    Field("temperature", "string", True, structure=node("string", pattern="decimal SPACE degC")),
)
_CONTACT_FIELDS = (
    Field("positive", "string", True, structure=node("string", format="component.physical-pin")),
    Field("negative", "string", True, structure=node("string", format="component.physical-pin")),
)


def _record(name: str, fields: tuple[Field, ...], validation: str = "") -> Table:
    return table(
        freeze(
            {
                "kind": "record",
                "name": name,
                "fields": tuple(project_field(field) for field in fields),
                "validation": validation,
            }
        )
    )


def _quantity_field(name: str, units: str) -> Field:
    return Field(
        name, "string", True, structure=node("string", pattern="positive decimal SPACE " + units)
    )


_BINDING_TYPE = _record(
    "MaterialBinding",
    (Field("ref", "string", True, relationships=("ref",), structure=node("string")),),
)
_METAL_BINDING_TYPE = _record(
    "MetalBinding",
    (
        Field("ref", "string", True, relationships=("ref",), structure=node("string")),
        Field("material", "string", structure=node("string")),
        Field("interpolation", "string", structure=node("string", const="linear-in-temperature")),
    ),
    "Exact Board material key selects an explicit library metal member, case-insensitively. "
    "Omitting material uses the Board key; between-row temperatures require interpolation.",
)
_SENSE_TYPE = _record(
    "SenseContacts",
    _CONTACT_FIELDS,
    "Two distinct physical Board pins on distinct named nets; no continuity is inferred.",
)
_SOURCE_TYPE = _record(
    "VoltageSource",
    (
        *_CONTACT_FIELDS,
        _quantity_field("voltage", "V|mV"),
        Field("sense", "table", structure=reference("SenseContacts")),
    ),
    "Voltage is the requested positive-minus-negative sense differential. Omitted sense "
    "inherits the force contacts. Explicit sense requires a scalar physical sink; both "
    "leads retain independent authorship, including local leads.",
)
_PIN_GROUP_TYPE = _record(
    "NetPinGroup",
    (
        Field("net", "string", True),
        Field("exclude", "array", structure=node("array", items=node("string"))),
    ),
    "Exact Board net within sink.component; every excluded local pin must be a member.",
)
_PIN_CURRENT_TYPE = _record(
    "PinCurrent",
    (Field("pin", "string", True), _quantity_field("current", "A|mA|uA")),
    "One literal local physical pin and positive requested current magnitude.",
)
_SINK_CONTACT = node(
    "union",
    variants=(
        node(
            "string",
            format="component.physical-pin",
            validation="Without sink.occurrence, including with a Project locator.",
        ),
        node(
            "string",
            format="Symbol-pin-id",
            validation="With sink.occurrence; exact logical Symbol pin ID, not display name "
            "or physical pin number.",
        ),
        node("array", items=node("string")),
        reference("NetPinGroup"),
        node("array", items=reference("PinCurrent")),
    ),
)
_SINK_TYPE = _record(
    "CurrentSink",
    (
        Field("component", "string"),
        Field("occurrence", "array", structure=node("array", items=node("string"))),
        Field("positive", "string|array|table", True, structure=_SINK_CONTACT),
        Field("negative", "string|array|table", True, structure=_SINK_CONTACT),
        Field(
            "current", "string", structure=node("string", pattern="positive decimal SPACE A|mA|uA")
        ),
        Field(
            "distribution",
            "string",
            structure=node(
                "string",
                choices=("equal-current-per-pin", "equipotential", "specified-current-per-pin"),
            ),
        ),
    ),
    "With occurrence, a Project is required; "
    "use a full primitive path and scalar Symbol pin IDs, without component or distribution. "
    "Without component or occurrence, contacts are physical scalars and distribution is absent. "
    "With component, "
    "both contacts are local pin arrays or net selectors and distribution is required. "
    "Each side selects a nonempty unique single-net set; polarity nets are distinct. "
    "specified-current-per-pin requires pin/current records, exactly balanced side totals "
    "in amperes "
    "and no sink.current. Other forms require sink.current.",
)
_PORT_TYPE = _record(
    "Port",
    (
        Field("name", "string", True),
        *_CONTACT_FIELDS,
        _quantity_field("reference_impedance", "ohm|kohm"),
    ),
)
_SWEEP_TYPE = _record(
    "Sweep",
    (
        _quantity_field("start", "Hz|kHz|MHz|GHz"),
        _quantity_field("stop", "Hz|kHz|MHz|GHz"),
        Field("sampling", "string", True, structure=node("string", const="adaptive")),
    ),
    validation="Positive frequencies with start strictly below stop.",
)
_POINT_TYPE = _record(
    "DielectricPoint",
    (
        _quantity_field("frequency", "Hz|kHz|MHz|GHz"),
        Field("relative_permittivity", "number", True),
        Field("loss_tangent", "number", True),
    ),
)
_POWER_BLOCK_TYPE = _record(
    "PowerBlock",
    (
        Field("name", "string", True),
        Field(
            "origin",
            "array",
            True,
            structure=node("array", items=node("number"), length=2),
        ),
        Field(
            "size",
            "array",
            True,
            structure=node("array", items=node("number"), length=2),
        ),
        Field("power", "number", True),
    ),
    "A positive-size rectangle in the selected Footprint's local XY frame with nonnegative "
    "uniform dissipated power.",
)
_THERMAL_BINDING_TYPE = _record(
    "ThermalPowerMapBinding",
    (
        Field("component", "string", True),
        Field("ref", "string", True, relationships=("ref",), structure=node("string")),
    ),
    "One exact placed Board component and one shared rectangular power map.",
)
_POWER_MAP_CONTRACT = Contract(
    "power-map",
    "plaineda/power-map/1",
    (
        Field(
            "schema",
            "string",
            True,
            structure=node("string", const="plaineda/power-map/1"),
        ),
        Field("footprint", "string", True),
        Field("frame", "string", True, structure=node("string", const="footprint-xy")),
        Field(
            "length_unit",
            "string",
            True,
            structure=node("string", choices=("um", "mm", "cm", "mil", "in")),
        ),
        Field(
            "power_unit",
            "string",
            True,
            structure=node("string", choices=("uW", "mW", "W")),
        ),
        Field(
            "blocks",
            "array",
            True,
            items="PowerBlock",
            structure=node("array", items=reference("PowerBlock")),
        ),
    ),
    "Shared rectangular power map with finite coordinates, positive dimensions, nonnegative "
    "watts, unique names, and no positive-area overlap.",
    natural_key="footprint",
)
_THERMAL_CONTRACT = Contract(
    "thermal-power-map",
    SCHEMA,
    (
        Field("schema", "string", True, structure=node("string", const=SCHEMA)),
        Field(
            "kind",
            "string",
            True,
            structure=node("string", const="thermal-power-map"),
        ),
        Field("board", "string", True, relationships=("ref",), structure=node("string")),
        Field(
            "power_map",
            "table",
            True,
            structure=reference("ThermalPowerMapBinding"),
        ),
    ),
    "Offline projection of a shared Footprint-local power map onto one placed Board occurrence. "
    "Peak density compares exact ratios, and all positive exact ties are reported in name order. "
    "Terminating densities within Product's exact decimal bounds remain exact; repeating or "
    "over-limit terminating readings are rounded once to 50 significant digits, half-even, and "
    "each block reports density_rounded. Temperature results and native execution are unavailable.",
    natural_key="kind",
)
_MODEL_FIELDS = (
    Field(
        "schema",
        "string",
        True,
        structure=node("string", const="plaineda/dielectric-characterization/1"),
    ),
    Field("material", "string", True),
    Field("temperature", "string", True, structure=node("string", pattern="decimal SPACE degC")),
    Field("interpolation", "string", True, structure=node("string", const="linear-in-frequency")),
    Field(
        "points",
        "array",
        True,
        items="DielectricPoint",
        structure=node("array", items=reference("DielectricPoint")),
    ),
)
_CONTRACTS = {
    "circuit-transient": _CONTRACT,
    "thermal-power-map": _THERMAL_CONTRACT,
    "power-map": _POWER_MAP_CONTRACT,
    "board-dc-drop": Contract(
        "board-dc-drop",
        SCHEMA,
        (
            _BOARD_FIELDS[0],
            Field("board", "string", relationships=("ref",)),
            Field("project", "string", relationships=("ref",)),
            _BOARD_FIELDS[2],
            Field("kind", "string", True, structure=node("string", const="board-dc-drop")),
            Field("source", "table", True, structure=reference("VoltageSource")),
            Field("sink", "table", True, structure=reference("CurrentSink")),
            Field(
                "materials",
                "table",
                relationships=("ref",),
                structure=node("map", values=reference("MetalBinding")),
            ),
        ),
        "Choose exactly one design locator, board or project. "
        "Differential Board DC experiment; source inspection only. "
        "Source force contacts remain physical Board component.physical-pin selectors "
        "with either locator, including with sink.occurrence.",
        natural_key="kind",
    ),
    "board-network": Contract(
        "board-network",
        SCHEMA,
        (
            *_BOARD_FIELDS,
            Field("kind", "string", True, structure=node("string", const="board-network")),
            Field(
                "materials",
                "table",
                True,
                relationships=("ref",),
                structure=node("map", values=reference("MaterialBinding")),
            ),
            Field("ports", "array", True, structure=node("array", items=reference("Port"))),
            Field("sweep", "table", True, structure=reference("Sweep")),
        ),
        "Ordered two-port Board network experiment; source inspection only.",
        natural_key="kind",
    ),
    "dielectric-characterization": Contract(
        "dielectric-characterization",
        "plaineda/dielectric-characterization/1",
        _MODEL_FIELDS,
        "Temperature-specific dielectric curve with unique ascending frequencies. "
        "Linear interpolation evaluates the final coefficient exactly as a rational number. "
        "Representable terminating results remain exact; other results are rounded once to "
        "50 significant digits, half-even, independently of the caller's Decimal context. "
        "Each evaluation reports rounded.relative_permittivity and rounded.loss_tangent; "
        "exact knots have two false flags. Product numeric bounds apply.",
        natural_key="material",
    ),
}

_FAMILY_KINDS = (
    "board-dc-drop",
    "board-network",
    "circuit-transient",
    "em-lumped-ports",
    "thermal-power-map",
)


def _records() -> dict[str, Table]:
    records = {
        "CurrentSink": _SINK_TYPE,
        "DielectricPoint": _POINT_TYPE,
        "MaterialBinding": _BINDING_TYPE,
        "MetalBinding": _METAL_BINDING_TYPE,
        "NetPinGroup": _PIN_GROUP_TYPE,
        "PinCurrent": _PIN_CURRENT_TYPE,
        "Port": _PORT_TYPE,
        "PowerBlock": _POWER_BLOCK_TYPE,
        "SenseContacts": _SENSE_TYPE,
        "Sweep": _SWEEP_TYPE,
        "ThermalPowerMapBinding": _THERMAL_BINDING_TYPE,
        "TimeIntervals": _TIME_TYPE,
        "VoltageSource": _SOURCE_TYPE,
    }
    records.update(em_reference.type_definitions())
    return records


def _graph(contracts: tuple[Contract, ...], root: Contract, union: bool = False) -> TypeGraph:
    graph = TypeGraph((), {})
    graph.records.update(_records())
    for contract in contracts:
        graph.record(contract.section, contract.fields, natural_key=contract.natural_key)
    if union:
        graph.records[root.section] = table(
            freeze(
                {
                    "kind": "union",
                    "name": root.section,
                    "variants": tuple(reference(contract.section) for contract in contracts),
                }
            )
        )
    else:
        graph.record(root.section, root.fields, natural_key=root.natural_key)
    if "board-dc-drop" in graph.records:
        graph.records["board-dc-drop"] = graph.records["board-dc-drop"].with_field(
            "validation", _CONTRACTS["board-dc-drop"].reference
        )
    graph.check()
    return graph


def _document(contract: Contract, contracts: tuple[Contract, ...], union: bool = False) -> Table:
    graph = _graph(contracts, contract, union)
    fields = tuple(project_field(field) for field in contract.fields)
    types = graph.reachable((contract.section,))
    return (
        contract.document()
        .with_field("fields", fields)
        .with_field("types", Table(tuple(types.items())))
        .with_field("type_graph_format", "plaineda/type-reference/1")
    )


_EM_CONTRACT = em_reference.CONTRACT
_SECTION_CONTRACTS = tuple(
    _EM_CONTRACT if name == "em-lumped-ports" else _CONTRACTS[name] for name in _FAMILY_KINDS
)
_FAMILY_CONTRACT = Contract(
    "plaineda/analysis/1",
    SCHEMA,
    (
        Field("schema", "string", True, structure=node("string", const=SCHEMA)),
        Field("kind", "string", True, structure=node("string", choices=_FAMILY_KINDS)),
    ),
    "Analysis study family; select a kind-specific source section.",
    natural_key="kind",
)


def _board_blank(kind: str) -> Table:
    common = {"schema": SCHEMA, "kind": kind, "board": "board.toml", "temperature": "20 degC"}
    if kind == "board-dc-drop":
        return table(
            freeze(
                {
                    **common,
                    "source": {"positive": "J1.1", "negative": "J1.2", "voltage": "1 V"},
                    "sink": {"positive": "R1.2", "negative": "R1.1", "current": "100 mA"},
                }
            )
        )
    return table(
        freeze(
            {
                **common,
                "materials": {"LAMINATE": {"ref": "laminate.toml"}},
                "ports": (
                    {
                        "name": "input",
                        "positive": "J1.1",
                        "negative": "J1.2",
                        "reference_impedance": "50 ohm",
                    },
                    {
                        "name": "output",
                        "positive": "R1.2",
                        "negative": "R1.1",
                        "reference_impedance": "50 ohm",
                    },
                ),
                "sweep": {"start": "1 GHz", "stop": "10 GHz", "sampling": "adaptive"},
            }
        )
    )


def _thermal_blank() -> Table:
    return table(
        freeze(
            {
                "schema": SCHEMA,
                "kind": "thermal-power-map",
                "board": "board.toml",
                "power_map": {"component": "U1", "ref": "power-map.toml"},
            }
        )
    )


def _power_map_blank() -> Table:
    return table(
        freeze(
            {
                "schema": "plaineda/power-map/1",
                "footprint": "package-id",
                "frame": "footprint-xy",
                "length_unit": "mm",
                "power_unit": "W",
                "blocks": ({"name": "core", "origin": [0, 0], "size": [1, 1], "power": 1},),
            }
        )
    )


def provide(request: ReferenceRequest) -> Table:
    if (request.schema or request.blank) in em_reference.KINDS:
        return em_reference.provide(request)
    if request.schema:
        if request.schema == SCHEMA:
            return _document(_FAMILY_CONTRACT, _SECTION_CONTRACTS, union=True)
        selected = request.schema
        if selected == "plaineda/dielectric-characterization/1":
            selected = "dielectric-characterization"
        if selected == "plaineda/power-map/1":
            selected = "power-map"
        contract = _CONTRACTS.get(selected)
        if contract is None:
            raise PlainEDAError(
                "UNKNOWN_SECTION", "Choose a supported analysis kind or model.", selected
            )
        return _document(contract, (contract,))
    if request.blank:
        if request.blank == "thermal-power-map":
            return _thermal_blank()
        if request.blank in {"power-map", "plaineda/power-map/1"}:
            return _power_map_blank()
        if request.blank in {"board-dc-drop", "board-network"}:
            return _board_blank(request.blank)
        if request.blank == "dielectric-characterization":
            return table(
                freeze(
                    {
                        "schema": "plaineda/dielectric-characterization/1",
                        "material": "LAMINATE",
                        "temperature": "20 degC",
                        "interpolation": "linear-in-frequency",
                        "points": (
                            {"frequency": "1 GHz", "relative_permittivity": 4, "loss_tangent": 0},
                            {"frequency": "10 GHz", "relative_permittivity": 4, "loss_tangent": 0},
                        ),
                    }
                )
            )
        if request.blank != "circuit-transient":
            raise PlainEDAError(
                "UNKNOWN_SECTION", "Choose a supported analysis kind or model.", request.blank
            )
        return blank()
    return table(
        freeze(
            {
                "domain": "analysis",
                "sections": (
                    *_FAMILY_KINDS,
                    "port-geometry",
                    "power-map",
                    "dielectric-characterization",
                ),
                "schema": SCHEMA,
                "schema_export": False,
                "structure_export": "plaineda/source-reference/1",
                "structure_sections": (
                    *_FAMILY_KINDS,
                    "port-geometry",
                    "power-map",
                    "dielectric-characterization",
                ),
            }
        )
    )
