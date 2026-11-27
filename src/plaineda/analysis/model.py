"""Immutable source values for the offline circuit-transient study slice."""

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Literal

from plaineda.core.document import Table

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
