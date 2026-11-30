"""Immutable source values for the offline analysis study slices."""

from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Literal

from plaineda.analysis.em_ports import EmLumpedPortsStudy
from plaineda.analysis.metal import MetalBinding
from plaineda.board.model import Board
from plaineda.core.document import Table
from plaineda.core.geometry import Point
from plaineda.core.provenance import Provenance

InitialState = Literal["device-initial-conditions", "equilibrium"]


@dataclass(frozen=True)
class Quantity:
    authored: str
    value: Decimal
    unit: str
    number_text: str
    authored_unit: str

    @property
    def spice_literal(self) -> str:
        return self.number_text + self.authored_unit


@dataclass(frozen=True)
class BoardContact:
    authored: str
    refdes: str
    pin: str
    net: str
    members: tuple[str, ...]
    logical_pin: str | None = None
    origins: tuple[Provenance, ...] = ()
    requested_current: Decimal | None = None


@dataclass(frozen=True)
class GroupedSink:
    component: str
    positive: tuple[BoardContact, ...]
    negative: tuple[BoardContact, ...]
    distribution: Literal["equal-current-per-pin", "equipotential", "specified-current-per-pin"]


@dataclass(frozen=True)
class DielectricPoint:
    frequency: Quantity
    relative_permittivity: Decimal
    loss_tangent: Decimal


@dataclass(frozen=True)
class DielectricCharacterization:
    path: Path
    locator: str
    document: Table
    material: str
    temperature: Quantity
    interpolation: str
    points: tuple[DielectricPoint, ...]
    raw: bytes
    source_field: tuple[str, ...]


@dataclass(frozen=True)
class BoardMaterialBinding:
    board_material: str
    characterization: DielectricCharacterization
    board_value: Decimal | None
    layers: tuple[Table, ...]
    temperature_covered: bool
    evaluations: tuple[Table, ...]


@dataclass(frozen=True)
class BoardDcDropStudy:
    path: Path
    board_path: Path
    board_locator: str
    document: Table
    board: Board
    temperature: Quantity
    source: tuple[BoardContact, BoardContact]
    source_voltage: Quantity
    sink: tuple[BoardContact, BoardContact] | GroupedSink
    sink_current: Quantity
    return_status: str
    occurrence: tuple[str, ...] = ()
    material_bindings: tuple[MetalBinding, ...] = ()
    sense: tuple[BoardContact, BoardContact] | None = None


@dataclass(frozen=True)
class BoardPort:
    name: str
    positive: BoardContact
    negative: BoardContact
    reference_impedance: Quantity


@dataclass(frozen=True)
class BoardNetworkStudy:
    path: Path
    board_path: Path
    board_locator: str
    document: Table
    board: Board
    temperature: Quantity
    material_bindings: tuple[BoardMaterialBinding, ...]
    ports: tuple[BoardPort, ...]
    sweep_start: Quantity
    sweep_stop: Quantity
    sampling: str
    return_status: str
    layer_frequency_issues: tuple[Table, ...] = ()


@dataclass(frozen=True)
class PowerBlock:
    name: str
    origin: tuple[Decimal, Decimal]
    size: tuple[Decimal, Decimal]
    power: Decimal
    area: Decimal
    density: Decimal
    center: Point
    corners: tuple[Point, ...]


@dataclass(frozen=True)
class PowerMap:
    path: Path
    locator: str
    document: Table
    footprint: str
    frame: str
    length_unit: str
    power_unit: str
    total_power: Decimal
    blocks: tuple[PowerBlock, ...]


@dataclass(frozen=True)
class ThermalPowerMapStudy:
    path: Path
    board_path: Path
    board_locator: str
    document: Table
    board: Board
    component: str
    power_map: PowerMap


@dataclass(frozen=True)
class CircuitScalar:
    authored: str
    value: Decimal


@dataclass(frozen=True)
class Resistor:
    name: str
    positive: str
    negative: str
    resistance: CircuitScalar


@dataclass(frozen=True)
class Capacitor:
    name: str
    positive: str
    negative: str
    capacitance: CircuitScalar
    initial_voltage: CircuitScalar


@dataclass(frozen=True)
class VoltageVector:
    authored: str
    positive: str
    negative: str


@dataclass(frozen=True)
class ParsedCircuit:
    title: str
    observed_node: str
    resistor: Resistor
    capacitor: Capacitor
    end_line: int
    line_ending: bytes
    resistor_line: int = field(compare=False)
    capacitor_line: int = field(compare=False)


@dataclass(frozen=True)
class CircuitTransientStudy:
    path: Path
    circuit_path: Path
    circuit_locator: str
    document: Table
    initial_state: InitialState
    stop: Quantity
    maximum_step: Quantity
    output_step: Quantity
    save: tuple[VoltageVector, ...]
    circuit: ParsedCircuit
    raw_circuit: bytes


@dataclass(frozen=True)
class DeckPlan:
    directives: tuple[str, ...]
    deck: bytes


Study = (
    CircuitTransientStudy
    | BoardDcDropStudy
    | BoardNetworkStudy
    | ThermalPowerMapStudy
    | EmLumpedPortsStudy
)
