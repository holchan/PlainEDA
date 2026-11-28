"""Domain-owned analysis source descriptors and offline study planning."""

import re
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from decimal import Decimal, DecimalException, Inexact, InvalidOperation, Rounded, localcontext
from pathlib import Path
from typing import Literal, NoReturn, cast

from plaineda.analysis import em_ports, port_geometry
from plaineda.analysis import metal as metal_characterization
from plaineda.analysis.circuit import (
    parse_circuit,
    parse_voltage_vector,
    plan_circuit,
    validate_vectors,
)
from plaineda.analysis.deck import recover_deck
from plaineda.analysis.em_ports import EmLumpedPortsStudy
from plaineda.analysis.model import (
    BoardContact,
    BoardDcDropStudy,
    BoardMaterialBinding,
    BoardNetworkStudy,
    BoardPort,
    CircuitTransientStudy,
    DeckPlan,
    DielectricCharacterization,
    DielectricPoint,
    GroupedSink,
    InitialState,
    PowerBlock,
    PowerMap,
    Quantity,
    Study,
    ThermalPowerMapStudy,
)
from plaineda.application import (
    BuildRequest,
    Context,
    Descriptor,
    ExtractRequest,
    Loaded,
    Result,
    SourceType,
)
from plaineda.board import model as board_model
from plaineda.board import source as board_source
from plaineda.board.placement import component_pin_position, component_point_position_mm
from plaineda.board.validation import pin_selector_map
from plaineda.core.composition import field_part, field_path, selector_parts
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, canonical_json, freeze, sequence, table
from plaineda.core.geometry import Circle, Geometry, Line, Point
from plaineda.core.geometry import Path as GeometryPath
from plaineda.core.provenance import Provenance, explain
from plaineda.core.resolution import Resolver
from plaineda.core.source_graph import Ref, SourceGraph
from plaineda.core.transactions import Publication
from plaineda.footprint.contacts import Pad, Padstack, Pin
from plaineda.footprint.sources import Sources

SCHEMA = "plaineda/analysis/1"
_RC_ROOT_FIELDS = frozenset({"schema", "kind", "circuit", "initial_state", "time", "save"})
_DC_ROOT_FIELDS = frozenset(
    {"schema", "kind", "board", "project", "temperature", "source", "sink", "materials"}
)
_NETWORK_ROOT_FIELDS = frozenset(
    {"schema", "kind", "board", "temperature", "materials", "ports", "sweep"}
)
_THERMAL_ROOT_FIELDS = frozenset({"schema", "kind", "board", "power_map"})
_THERMAL_BINDING_FIELDS = frozenset({"component", "ref"})
_POWER_MAP_FIELDS = frozenset(
    {"schema", "footprint", "frame", "length_unit", "power_unit", "blocks"}
)
_POWER_BLOCK_FIELDS = frozenset({"name", "origin", "size", "power"})
_POWER_LENGTH_SCALE = {
    "um": Decimal("0.001"),
    "mm": Decimal(1),
    "cm": Decimal(10),
    "mil": Decimal("0.0254"),
    "in": Decimal("25.4"),
}
_POWER_SCALE = {"uW": Decimal("0.000001"), "mW": Decimal("0.001"), "W": Decimal(1)}
_TIME_FIELDS = frozenset({"stop", "maximum_step", "output_step"})
_DC_SOURCE_FIELDS = frozenset({"positive", "negative", "voltage", "sense"})
_DC_SINK_FIELDS = frozenset(
    {"positive", "negative", "current", "component", "distribution", "occurrence"}
)
_PORT_FIELDS = frozenset({"name", "positive", "negative", "reference_impedance"})
_SWEEP_FIELDS = frozenset({"start", "stop", "sampling"})
_CHARACTERIZATION_FIELDS = frozenset(
    {"schema", "material", "temperature", "interpolation", "points"}
)
_CHARACTERIZATION_POINT_FIELDS = frozenset({"frequency", "relative_permittivity", "loss_tangent"})
_CANONICAL_UNIT = {
    "time": "s",
    "frequency": "Hz",
    "voltage": "V",
    "current": "A",
    "resistance": "ohm",
    "temperature": "degC",
}
_QUANTITY = re.compile(
    r"(?P<number>[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)"
    r"[ ]+(?P<unit>[A-Za-z]+)\Z"
)
_UNIT_DIMENSION = {
    "s": ("time", 0),
    "ms": ("time", -3),
    "us": ("time", -6),
    "ns": ("time", -9),
    "ps": ("time", -12),
    "Hz": ("frequency", 0),
    "kHz": ("frequency", 3),
    "MHz": ("frequency", 6),
    "GHz": ("frequency", 9),
    "V": ("voltage", 0),
    "mV": ("voltage", -3),
    "A": ("current", 0),
    "mA": ("current", -3),
    "uA": ("current", -6),
    "ohm": ("resistance", 0),
    "kohm": ("resistance", 3),
    "degC": ("temperature", 0),
}


def _location(path: Path, field: str) -> str:
    return f"{path}:{field}"


def _fail(code: str, message: str, path: Path, field: str, remedy: str = "") -> NoReturn:
    raise PlainEDAError(code, message, _location(path, field), remedy)


def _fields(document: Table, allowed: frozenset[str], path: Path, prefix: str = "") -> None:
    extra = sorted({key for key, _ in document.entries} - allowed)
    if extra:
        field = f"{prefix}.{extra[0]}" if prefix else extra[0]
        _fail(
            "UNKNOWN_AUTHORED_FIELD",
            f"Unknown authored field {field!r}.",
            path,
            field,
            "Remove the unknown field or use a field from the selected analysis source reference.",
        )


def _required(document: Table, name: str, path: Path, prefix: str = "") -> Value:
    value = document.get(name)
    if value is None:
        field = f"{prefix}.{name}" if prefix else name
        _fail(
            "MISSING_FIELD",
            f"Required field {field!r} is missing.",
            path,
            field,
            "Add the required field with a value that matches this source contract.",
        )
    return value


def _text(value: Value, path: Path, field: str) -> str:
    if not isinstance(value, str):
        _fail("EXPECTED_TEXT", "Expected authored text.", path, field)
    return value


def _scale_decimal(value: Decimal, exponent: int) -> Decimal:
    sign, digits, source_exponent = value.as_tuple()
    return Decimal((sign, digits, cast(int, source_exponent) + exponent))


def _quantity(value: Value, path: Path, field: str, dimension: str) -> Quantity:
    if not isinstance(value, str):
        _fail(
            "UNIT_REQUIRED",
            "A physical interval needs a decimal literal and an explicit unit token.",
            path,
            field,
            'Write a quantity such as "5 us".',
        )
    if re.fullmatch(r"[+-]?(?:nan|inf(?:inity)?)[ ]+[A-Za-z]+", value, re.IGNORECASE):
        _fail("NONFINITE_QUANTITY", "Study quantities must be finite.", path, field)
    match = _QUANTITY.fullmatch(value)
    if match is None:
        _fail(
            "INVALID_QUANTITY",
            "Use a finite decimal or scientific literal, one ASCII space, and a case-sensitive "
            "unit token.",
            path,
            field,
            'Write a quantity such as "10 ns".',
        )
    unit = match.group("unit")
    selected = _UNIT_DIMENSION.get(unit)
    if selected is None:
        _fail("UNKNOWN_UNIT", f"Unknown unit token {unit!r}.", path, field)
    if selected[0] != dimension:
        _fail(
            "UNIT_DIMENSION_MISMATCH",
            f"Unit {unit!r} does not describe a {dimension} quantity.",
            path,
            field,
        )
    try:
        number = Decimal(match.group("number"))
    except InvalidOperation as exc:
        raise PlainEDAError(
            "INVALID_QUANTITY", "Quantity value is not a decimal literal.", _location(path, field)
        ) from exc
    if not number.is_finite():
        _fail("NONFINITE_QUANTITY", "Study quantities must be finite.", path, field)
    if len(number.as_tuple().digits) > 128 or abs(number.adjusted()) > 100:
        _fail(
            "QUANTITY_OUT_OF_RANGE",
            "Study quantities need a bounded decimal literal.",
            path,
            field,
        )
    normalized = _scale_decimal(number, selected[1])
    return Quantity(value, normalized, _CANONICAL_UNIT[dimension], match.group("number"), unit)


def _circuit_path(locator: str, path: Path, graph: SourceGraph) -> Path:
    if Path(locator).suffix.casefold() != ".cir":
        _fail(
            "CIRCUIT_ASSET_REQUIRED",
            "The circuit field must name an explicit .cir raw asset.",
            path,
            "circuit",
            "Select a portable relative .cir file owned by this study.",
        )
    try:
        target = graph.locator(locator, path)
    except PlainEDAError as error:
        diagnostic = error.diagnostic
        raise PlainEDAError(
            diagnostic.code,
            diagnostic.message,
            _location(path, "circuit"),
            diagnostic.remedy or "Use a relative circuit asset locator.",
        ) from error
    return target


def _board_path(locator: str, path: Path, graph: SourceGraph) -> Path:
    """Resolve the explicit Board reference without inferring folder ownership."""
    try:
        target = graph.locator(locator, path)
    except PlainEDAError as error:
        diagnostic = error.diagnostic
        raise PlainEDAError(
            diagnostic.code,
            diagnostic.message,
            _location(path, "board"),
            diagnostic.remedy or "Use a relative Board source locator.",
        ) from error
    if target.is_dir():
        target = target / "board.toml"
    if target.suffix.casefold() != ".toml":
        _fail(
            "BOARD_SOURCE_REQUIRED",
            "The board field must name a Board TOML source or package directory.",
            path,
            "board",
            "Select a relative board.toml source.",
        )
    return target


def _decimal(value: Value, path: Path, field: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (Decimal, int)):
        _fail("EXPECTED_NUMBER", "Expected a finite decimal number.", path, field)
    number = Decimal(value)
    if not number.is_finite():
        _fail("NONFINITE_NUMBER", "The number must be finite.", path, field)
    return number


def _contact(
    value: Value,
    path: Path,
    field: str,
    board: board_model.Board,
    selector_map: dict[str, tuple[str, str]],
    nets: dict[str, tuple[str, ...]],
) -> BoardContact:
    selector = _text(value, path, field)
    selected = selector_map.get(selector)
    if selected is None:
        _fail(
            "CONTACT_NOT_FOUND",
            f"Board physical contact {selector!r} is not declared.",
            path,
            field,
            "Choose an existing component physical pin such as J1.1.",
        )
    refdes, pin = selected
    matches = [(name, members) for name, members in nets.items() if selector in members]
    if not matches:
        _fail(
            "CONTACT_NOT_CONNECTED",
            f"Board physical contact {selector!r} has no logical Net membership.",
            path,
            field,
            "Assign the physical pin to a named electrical Net before selecting it.",
        )
    if len(matches) != 1:
        _fail(
            "CONTACT_NET_AMBIGUOUS",
            f"Board physical contact {selector!r} belongs to multiple Nets.",
            path,
            field,
            "Keep one unambiguous logical Net membership for the physical pin.",
        )
    net, members = matches[0]
    return BoardContact(
        selector,
        refdes,
        pin,
        net,
        tuple(sorted(members, key=lambda value: (value.casefold(), value))),
    )


def resolve_contacts(
    row: Table,
    path: Path,
    prefix: str,
    board: board_model.Board,
    selector_map: dict[str, tuple[str, str]],
    nets: dict[str, tuple[str, ...]],
) -> tuple[BoardContact, BoardContact]:
    positive = _contact(
        _required(row, "positive", path, prefix),
        path,
        f"{prefix}.positive",
        board,
        selector_map,
        nets,
    )
    negative = _contact(
        _required(row, "negative", path, prefix),
        path,
        f"{prefix}.negative",
        board,
        selector_map,
        nets,
    )
    if positive.authored == negative.authored:
        _fail(
            "COINCIDENT_CONTACTS",
            "Positive and negative contacts must be distinct physical pins.",
            path,
            prefix,
            "Select two distinct Board contacts for the differential pair.",
        )
    if positive.net == negative.net:
        _fail(
            "SAME_NET_CONTACTS",
            "Positive and negative contacts must belong to distinct logical Nets.",
            path,
            prefix,
            "Select contacts on separate Board Nets for a differential quantity.",
        )
    return positive, negative


def _current_total(contacts: tuple[BoardContact, ...]) -> Decimal:
    values = tuple(c.requested_current for c in contacts if c.requested_current is not None)
    if not values:
        return Decimal(0)
    exponent = min(cast(int, value.as_tuple().exponent) for value in values)
    precision = max(value.adjusted() for value in values) - exponent + len(str(len(values))) + 2
    with localcontext() as context:
        context.prec = precision
        return sum(values, Decimal(0)).copy_abs()


def _grouped_sink(
    row: Table,
    path: Path,
    board: board_model.Board,
    selectors: dict[str, tuple[str, str]],
    nets: dict[str, tuple[str, ...]],
) -> GroupedSink:
    component = _text(_required(row, "component", path, "sink"), path, "sink.component")
    occurrence = next(
        (item for item in board.placement.components if item.refdes == component), None
    )

    def fail(code: str, message: str, field: str) -> NoReturn:
        _fail(
            code,
            message,
            path,
            field,
            "Choose exact local numbered pins or a Board net within this occurrence; "
            "correct the selector, exclusions or Board membership.",
        )

    if occurrence is None:
        fail(
            "CONTACT_COMPONENT_UNKNOWN",
            f"Unknown exact Board occurrence {component!r}.",
            "sink.component",
        )
    distribution = row.get("distribution")
    if distribution is None:
        _fail(
            "CONTACT_DISTRIBUTION_REQUIRED",
            "A scoped sink requires an explicit distribution.",
            path,
            "sink.distribution",
            "Choose equal-current-per-pin, equipotential or specified-current-per-pin.",
        )
    distribution = _text(distribution, path, "sink.distribution")
    if distribution not in {"equal-current-per-pin", "equipotential", "specified-current-per-pin"}:
        _fail(
            "CONTACT_DISTRIBUTION_UNSUPPORTED",
            f"Unsupported distribution {distribution!r}.",
            path,
            "sink.distribution",
            "Choose equal-current-per-pin, equipotential or specified-current-per-pin.",
        )
    specified = distribution == "specified-current-per-pin"
    if specified and row.get("current") is not None:
        _fail(
            "CONTACT_CURRENT_CONFLICT",
            "Specified pin currents derive the aggregate; sink.current is not allowed.",
            path,
            "sink.current",
            "Remove sink.current and author each current beside its local pin.",
        )
    footprint = next(
        item.footprint for item in board.footprints if item.id.value == occurrence.footprint
    )
    numbered = {
        pin.number for pin in Pin.read_all(footprint.section("pins")) if pin.kind == "NUMBERED"
    }
    disconnected = {
        override.pin for override in occurrence.pin_overrides if override.no_connect is True
    }
    local = {pin: selector for selector, (owner, pin) in selectors.items() if owner == component}

    def pin_list(value: Value, field: str) -> tuple[str, ...]:
        pins = tuple(
            _text(item, path, f"{field}[{index}]")
            for index, item in enumerate(sequence(value, _location(path, field)))
        )
        if len(set(pins)) != len(pins):
            fail("CONTACT_MEMBER_DUPLICATE", "Duplicate local pin number.", field)
        return pins

    def side(name: str) -> tuple[BoardContact, ...]:
        field = "sink." + name
        value = _required(row, name, path, "sink")
        currents: dict[str, Decimal] = {}
        if specified:
            if not isinstance(value, tuple):
                fail("EXPECTED_ARRAY", "Specify an array of local pin/current records.", field)
            records = value
            for index, item in enumerate(records):
                origin = f"{field}[{index}]"
                if not isinstance(item, Table):
                    fail("EXPECTED_TABLE", "Specify one local pin and current in a record.", origin)
                record = item
                _fields(record, frozenset({"pin", "current"}), path, origin)
                pin = _text(_required(record, "pin", path, origin), path, origin + ".pin")
                if not pin or pin in currents:
                    fail(
                        "CONTACT_MEMBER_DUPLICATE",
                        "Use one distinct nonempty local pin.",
                        origin + ".pin",
                    )
                try:
                    current = _quantity(
                        _required(record, "current", path, origin),
                        path,
                        origin + ".current",
                        "current",
                    )
                except PlainEDAError as error:
                    diagnostic = error.diagnostic
                    _fail(
                        diagnostic.code,
                        diagnostic.message,
                        path,
                        origin + ".current",
                        "Set a positive current magnitude with A, mA or uA units.",
                    )
                if current.value <= 0:
                    _fail(
                        "CURRENT_NOT_POSITIVE",
                        "Pin current must be positive.",
                        path,
                        origin + ".current",
                        "Set a positive current magnitude with A, mA or uA units.",
                    )
                currents[pin] = current.value if name == "positive" else current.value.copy_negate()
            pins = tuple(currents)
        elif isinstance(value, Table):
            _fields(value, frozenset({"net", "exclude"}), path, field)
            net = _text(_required(value, "net", path, field), path, field + ".net")
            if net not in nets:
                fail("CONTACT_NET_UNKNOWN", f"Unknown exact Board net {net!r}.", field + ".net")
            pins = tuple(
                pin
                for pin, selector in local.items()
                if pin in numbered and pin not in disconnected and selector in nets[net]
            )
            exclusion_value = value.get("exclude")
            excluded = pin_list(
                exclusion_value if exclusion_value is not None else (), field + ".exclude"
            )
            for pin in excluded:
                if pin not in pins:
                    fail(
                        "CONTACT_EXCLUSION_NOT_MEMBER",
                        f"Excluded {component}.{pin} is not a usable member of {net!r}.",
                        field + ".exclude",
                    )
            pins = tuple(pin for pin in pins if pin not in excluded)
        else:
            pins = pin_list(value, field)
        if not pins:
            fail("CONTACT_GROUP_EMPTY", f"{field} selects no usable contacts.", field)
        contacts: list[BoardContact] = []
        for pin in sorted(pins):
            if pin not in local:
                fail("CONTACT_PIN_UNKNOWN", f"Unknown local pin {component}.{pin}.", field)
            if (
                pin not in numbered
                or pin in disconnected
                or not any(local[pin] in members for members in nets.values())
            ):
                fail(
                    "CONTACT_PIN_UNCONNECTED",
                    f"{component}.{pin} is not a connected numbered electrical pin.",
                    field,
                )
            contact = _contact(local[pin], path, field, board, selectors, nets)
            contacts.append(replace(contact, requested_current=currents.get(pin)))
        selected_nets = {contact.net for contact in contacts}
        if len(selected_nets) != 1:
            fail(
                "CONTACT_GROUP_MULTIPLE_NETS",
                f"{field} spans nets {', '.join(sorted(selected_nets))}.",
                field,
            )
        return tuple(contacts)

    positive, negative = side("positive"), side("negative")
    if positive[0].net == negative[0].net:
        fail(
            "CONTACT_POLARITY_CONFLICT",
            "Positive and negative groups must belong to distinct nets.",
            "sink",
        )
    if specified and _current_total(positive) != _current_total(negative):
        _fail(
            "CONTACT_CURRENT_IMBALANCE",
            "Positive and negative current sums must match exactly.",
            path,
            "sink",
            "Correct the per-pin magnitudes so both sides have exactly equal amperes.",
        )
    return GroupedSink(
        component,
        positive,
        negative,
        cast(
            'Literal["equal-current-per-pin", "equipotential", "specified-current-per-pin"]',
            distribution,
        ),
    )


def _board_and_nets(
    locator: str, path: Path, graph: SourceGraph
) -> tuple[Path, str, board_model.Board, dict[str, tuple[str, ...]]]:
    board_path = _board_path(locator, path, graph)
    graph.record(str(path), str(board_path), "ref")
    try:
        resolved = board_source.load(board_path, graph)
    except PlainEDAError as error:
        diagnostic = error.diagnostic
        raise PlainEDAError(
            diagnostic.code,
            diagnostic.message,
            _location(path, "board"),
            diagnostic.remedy or "Repair the referenced Board source closure.",
        ) from error
    board = resolved.value
    nets = {net.name: tuple(net.pins) for net in board.logical.nets}
    return board_path, locator, board, nets


def _power_number(value: Value, path: Path, field: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (Decimal, int)):
        _fail(
            "INVALID_NUMBER",
            "Expected a finite decimal number.",
            path,
            field,
            "Use a finite decimal number without quotes or boolean values.",
        )
    number = Decimal(value)
    if not number.is_finite():
        _fail(
            "INVALID_NUMBER",
            "Expected a finite decimal number.",
            path,
            field,
            "Use a finite decimal number without quotes or boolean values.",
        )
    return number


def _power_product(value: Decimal, scale: Decimal, path: Path, field: str) -> Decimal:
    try:
        with localcontext() as context:
            context.prec = max(
                context.prec, len(value.as_tuple().digits) + len(scale.as_tuple().digits)
            )
            result = value * scale
    except DecimalException:
        _fail(
            "INVALID_NUMBER",
            "The value is outside the supported finite range after conversion or arithmetic.",
            path,
            field,
            "Use finite values whose converted and derived quantities remain representable.",
        )
    if not result.is_finite() or (value and scale and not result):
        _fail(
            "INVALID_NUMBER",
            "The value is outside the supported finite range after conversion or arithmetic.",
            path,
            field,
            "Use finite values whose converted and derived quantities remain representable.",
        )
    return result


def _power_sum(left: Decimal, right: Decimal, path: Path, field: str) -> Decimal:
    if not left:
        return right
    if not right:
        return left
    left_exponent = cast(int, left.as_tuple().exponent)
    right_exponent = cast(int, right.as_tuple().exponent)
    precision = max(left.adjusted(), right.adjusted()) - min(left_exponent, right_exponent) + 1
    try:
        with localcontext() as context:
            context.prec = max(context.prec, precision)
            result = left + right
    except DecimalException:
        _fail(
            "INVALID_NUMBER",
            "The sum is outside the supported finite range.",
            path,
            field,
            "Use finite values whose sum remains exactly representable.",
        )
    if not result.is_finite():
        _fail(
            "INVALID_NUMBER",
            "The sum is outside the supported finite range.",
            path,
            field,
            "Use finite values whose sum remains exactly representable.",
        )
    return result


def _power_pair(value: Value, path: Path, field: str) -> tuple[Decimal, Decimal]:
    values = sequence(value, _location(path, field))
    if len(values) != 2:
        _fail(
            "EXPECTED_PAIR",
            "Expected exactly two finite coordinates.",
            path,
            field,
            "Provide exactly two finite coordinates in the declared unit.",
        )
    return tuple(_power_number(item, path, field) for item in values)  # type: ignore[return-value]


def _power_map(
    locator: str,
    path: Path,
    field: str,
    board: board_model.Board,
    component: board_model.Component,
    graph: SourceGraph,
) -> PowerMap:
    try:
        target = graph.locator(locator, path)
        graph.record(str(path), str(target), "ref")
        document = graph.resolve_table(
            Ref(locator), owner=path, expected_schema="plaineda/power-map/1"
        )
    except PlainEDAError as error:
        diagnostic = error.diagnostic
        raise PlainEDAError(
            diagnostic.code,
            diagnostic.message,
            _location(path, field),
            diagnostic.remedy or "Restore the declared portable power-map source.",
        ) from error
    owner = graph.owner(document, target)
    _fields(document, _POWER_MAP_FIELDS, owner)
    footprint = _text(_required(document, "footprint", owner), owner, "footprint")
    if footprint != component.footprint:
        _fail(
            "REFERENCE_ID_MISMATCH",
            f"Power map Footprint {footprint!r} does not match component {component.refdes!r}.",
            owner,
            "footprint",
            "Use the exact Footprint identity placed on the selected Board component.",
        )
    frame = _text(_required(document, "frame", owner), owner, "frame")
    if frame != "footprint-xy":
        _fail(
            "UNSUPPORTED_MAP_FRAME",
            "Only the footprint-xy power-map frame is supported.",
            owner,
            "frame",
            'Use frame = "footprint-xy".',
        )
    length_unit = _text(_required(document, "length_unit", owner), owner, "length_unit")
    if length_unit not in _POWER_LENGTH_SCALE:
        _fail(
            "UNKNOWN_UNIT",
            f"Unknown unit token {length_unit!r}.",
            owner,
            "length_unit",
            "Choose um, mm, cm, mil, or in.",
        )
    power_unit = _text(_required(document, "power_unit", owner), owner, "power_unit")
    if power_unit not in _POWER_SCALE:
        _fail(
            "UNKNOWN_UNIT",
            f"Unknown unit token {power_unit!r}.",
            owner,
            "power_unit",
            "Choose uW, mW, or W.",
        )
    rows = sequence(_required(document, "blocks", owner), _location(owner, "blocks"))
    if not rows:
        _fail(
            "EMPTY_POWER_MAP",
            "A power map needs at least one block.",
            owner,
            "blocks",
            "Add at least one named rectangular power block.",
        )
    length_scale = _POWER_LENGTH_SCALE[length_unit]
    power_scale = _POWER_SCALE[power_unit]
    blocks: list[PowerBlock] = []
    bounds: list[tuple[Decimal, Decimal, Decimal, Decimal]] = []
    names: set[str] = set()
    total_power = Decimal(0)
    for index, raw in enumerate(rows):
        row = table(raw, _location(owner, f"blocks[{index}]"))
        prefix = f"blocks[{index}]"
        _fields(row, _POWER_BLOCK_FIELDS, owner, prefix)
        name = _text(_required(row, "name", owner, prefix), owner, f"{prefix}.name")
        if not name.strip():
            _fail(
                "INVALID_BLOCK_NAME",
                "A block name must be nonempty.",
                owner,
                f"{prefix}.name",
                "Give each block a nonempty name.",
            )
        if name in names:
            _fail(
                "DUPLICATE_BLOCK_NAME",
                "Block names must be unique.",
                owner,
                f"{prefix}.name",
                "Give each power block a distinct name.",
            )
        names.add(name)
        raw_origin = _power_pair(_required(row, "origin", owner, prefix), owner, f"{prefix}.origin")
        origin = (
            _power_product(raw_origin[0], length_scale, owner, f"{prefix}.origin"),
            _power_product(raw_origin[1], length_scale, owner, f"{prefix}.origin"),
        )
        raw_size = _power_pair(_required(row, "size", owner, prefix), owner, f"{prefix}.size")
        size = (
            _power_product(raw_size[0], length_scale, owner, f"{prefix}.size"),
            _power_product(raw_size[1], length_scale, owner, f"{prefix}.size"),
        )
        if size[0] <= 0 or size[1] <= 0:
            _fail(
                "NONPOSITIVE_BLOCK_SIZE",
                "Block dimensions must be positive.",
                owner,
                f"{prefix}.size",
                "Set both block dimensions to positive finite lengths.",
            )
        power = _power_product(
            _power_number(_required(row, "power", owner, prefix), owner, f"{prefix}.power"),
            power_scale,
            owner,
            f"{prefix}.power",
        )
        if power < 0:
            _fail(
                "NEGATIVE_BLOCK_POWER",
                "Block power must be nonnegative.",
                owner,
                f"{prefix}.power",
                "Use a nonnegative dissipated-power value.",
            )
        total_power = _power_sum(total_power, power, owner, f"{prefix}.power")
        left, bottom = origin
        right = _power_sum(left, size[0], owner, f"{prefix}.origin")
        top = _power_sum(bottom, size[1], owner, f"{prefix}.origin")
        if not right.is_finite() or not top.is_finite() or right <= left or top <= bottom:
            _fail(
                "INVALID_NUMBER",
                "Block bounds must remain finite and have positive extent.",
                owner,
                f"{prefix}.origin",
                "Use finite coordinates whose block bounds remain distinct and representable.",
            )
        if any(
            max(left, old_left) < min(right, old_right)
            and max(bottom, old_bottom) < min(top, old_top)
            for old_left, old_bottom, old_right, old_top in bounds
        ):
            _fail(
                "POWER_BLOCK_OVERLAP",
                "Power blocks cannot overlap over a positive area.",
                owner,
                f"{prefix}.origin",
                "Move the later block so its positive-area rectangle does not overlap "
                "an earlier block.",
            )
        bounds.append((left, bottom, right, top))
        area = _power_product(size[0], size[1], owner, f"{prefix}.size")
        if area <= 0:
            _fail(
                "INVALID_NUMBER",
                "Block area must remain positive after unit conversion.",
                owner,
                f"{prefix}.size",
                "Use positive dimensions whose converted area remains representable.",
            )
        try:
            density = power / area
        except DecimalException:
            _fail(
                "INVALID_NUMBER",
                "Block power density is outside the supported finite range.",
                owner,
                f"{prefix}.power",
                "Choose finite power and size values whose density remains representable.",
            )
        if not density.is_finite():
            _fail(
                "INVALID_NUMBER",
                "Block power density is outside the supported finite range.",
                owner,
                f"{prefix}.power",
                "Choose finite power and size values whose density remains representable.",
            )
        corners = tuple(
            component_point_position_mm(board, component, Point(x, y))
            for x, y in ((left, bottom), (right, bottom), (right, top), (left, top))
        )
        center_local = Point(
            _power_sum(
                left,
                _power_product(size[0], Decimal("0.5"), owner, f"{prefix}.size"),
                owner,
                f"{prefix}.origin",
            ),
            _power_sum(
                bottom,
                _power_product(size[1], Decimal("0.5"), owner, f"{prefix}.size"),
                owner,
                f"{prefix}.origin",
            ),
        )
        center = component_point_position_mm(board, component, center_local)
        blocks.append(PowerBlock(name, origin, size, power, area, density, center, corners))
    return PowerMap(
        target.resolve(),
        locator,
        document,
        footprint,
        frame,
        length_unit,
        power_unit,
        total_power,
        tuple(blocks),
    )


def _resolve_thermal_power_map(path: Path, graph: SourceGraph) -> ThermalPowerMapStudy:
    source = graph.resolve_table(path, expected_schema=SCHEMA, allow_compose=False)
    path = graph.owner(source, path)
    _fields(source, _THERMAL_ROOT_FIELDS, path)
    kind = _text(_required(source, "kind", path), path, "kind")
    if kind != "thermal-power-map":
        _fail(
            "UNSUPPORTED_ANALYSIS_KIND", f"Analysis kind {kind!r} is not supported.", path, "kind"
        )
    locator = _text(_required(source, "board", path), path, "board")
    board_path, board_locator, board, _ = _board_and_nets(locator, path, graph)
    binding = table(_required(source, "power_map", path), _location(path, "power_map"))
    _fields(binding, _THERMAL_BINDING_FIELDS, path, "power_map")
    component = _text(
        _required(binding, "component", path, "power_map"), path, "power_map.component"
    )
    matches = tuple(item for item in board.placement.components if item.refdes == component)
    if len(matches) != 1:
        _fail(
            "COMPONENT_NOT_FOUND",
            f"Placed Board component {component!r} is not uniquely declared.",
            path,
            "power_map.component",
            "Select one exact placed Board refdes.",
        )
    ref = _text(_required(binding, "ref", path, "power_map"), path, "power_map.ref")
    power_map = _power_map(ref, path, "power_map.ref", board, matches[0], graph)
    return ThermalPowerMapStudy(
        path.resolve(), board_path.resolve(), board_locator, source, board, component, power_map
    )


def _return_status(board: board_model.Board, contacts: tuple[BoardContact, ...]) -> str:
    """Contact membership alone does not certify a geometric conducting path."""
    return "unverified"


_ReturnBox = tuple[Decimal, Decimal, Decimal, Decimal]


@dataclass(frozen=True)
class _ReturnMetal:
    owner: str
    layer: str
    net: str
    box: _ReturnBox
    holes: tuple[_ReturnBox, ...] = ()
    possible_holes: tuple[_ReturnBox, ...] | None = None
    possible_box: _ReturnBox | None = None


@dataclass(frozen=True)
class _ReturnPiece:
    metal: _ReturnMetal
    box: _ReturnBox
    index: int


class _ReturnContinuityUnavailable(Exception):
    def __init__(self, reason: str, fields: tuple[str, ...]) -> None:
        super().__init__(reason, fields)
        self.reason = reason
        self.fields = fields


def _return_intersection(first: _ReturnBox, second: _ReturnBox) -> _ReturnBox:
    return (
        max(first[0], second[0]),
        max(first[1], second[1]),
        min(first[2], second[2]),
        min(first[3], second[3]),
    )


def _return_box_contact(first: _ReturnBox, second: _ReturnBox, *, boundary: bool) -> bool:
    left, bottom, right, top = _return_intersection(first, second)
    if boundary:
        return left <= right and bottom <= top
    return left < right and bottom < top


def _return_subtract(box: _ReturnBox, hole: _ReturnBox) -> list[_ReturnBox]:
    left, bottom, right, top = _return_intersection(box, hole)
    if left >= right or bottom >= top:
        return [box]
    outer_left, outer_bottom, outer_right, outer_top = box
    tiles = (
        (outer_left, outer_bottom, left, outer_top),
        (right, outer_bottom, outer_right, outer_top),
        (left, outer_bottom, right, bottom),
        (left, top, right, outer_top),
    )
    return [tile for tile in tiles if tile[0] < tile[2] and tile[1] < tile[3]]


def _return_rectangle(geometry: Geometry) -> _ReturnBox | None:
    if isinstance(geometry, Circle):
        return None
    if not geometry.closed or len(geometry.segments) != 4:
        return None
    if any(not isinstance(segment, Line) for segment in geometry.segments):
        return None
    segments = cast(tuple[Line, ...], geometry.segments)
    points = tuple(segment.start for segment in segments)
    left, right = min(point.x for point in points), max(point.x for point in points)
    bottom, top = min(point.y for point in points), max(point.y for point in points)
    corners = {(left, bottom), (left, top), (right, bottom), (right, top)}
    if left == right or bottom == top or {(point.x, point.y) for point in points} != corners:
        return None
    if any(
        segment.start.x != segment.end.x and segment.start.y != segment.end.y
        for segment in segments
    ):
        return None
    if any(
        segment.end != segments[(index + 1) % 4].start for index, segment in enumerate(segments)
    ):
        return None
    return left, bottom, right, top


def _return_centered(
    anchor: tuple[Decimal, Decimal], width: Decimal, height: Decimal
) -> _ReturnBox:
    x, y = anchor
    return x - width / 2, y - height / 2, x + width / 2, y + height / 2


def _return_metal_pieces(metal: _ReturnMetal, *, definite: bool) -> tuple[_ReturnBox, ...]:
    pieces = [metal.box if definite or metal.possible_box is None else metal.possible_box]
    holes = metal.holes if definite or metal.possible_holes is None else metal.possible_holes
    for hole in holes:
        pieces = [piece for current in pieces for piece in _return_subtract(current, hole)]
    # A void can split a single owner into edge-connected tiles. Those tiles
    # remain one conductor, so the graph links them independently below.
    return tuple(pieces)


def _return_link(graph: dict[int, set[int]], first: int, second: int) -> None:
    graph[first].add(second)
    graph[second].add(first)


def _return_reachable(graph: dict[int, set[int]], starts: tuple[int, ...]) -> set[int]:
    seen = set(starts)
    queue = deque(starts)
    while queue:
        current = queue.popleft()
        for neighbor in sorted(graph[current]):
            if neighbor not in seen:
                seen.add(neighbor)
                queue.append(neighbor)
    return seen


def _return_path(
    graph: dict[int, set[int]], starts: tuple[int, ...], ends: tuple[int, ...]
) -> tuple[int, ...] | None:
    parents: dict[int, int | None] = dict.fromkeys(starts)
    queue = deque(starts)
    while queue:
        current = queue.popleft()
        if current in ends:
            result: list[int] = []
            item: int | None = current
            while item is not None:
                result.append(item)
                item = parents[item]
            return tuple(reversed(result))
        for neighbor in sorted(graph[current]):
            if neighbor not in parents:
                parents[neighbor] = current
                queue.append(neighbor)
    return None


def _return_graph(
    metals: tuple[_ReturnMetal, ...],
    via_owners: frozenset[str],
    plated_vias: frozenset[str],
    *,
    definite: bool,
) -> tuple[
    dict[int, set[int]],
    tuple[_ReturnPiece, ...],
    dict[tuple[str, str], tuple[int, ...]],
    tuple[tuple[str, str], ...],
]:
    pieces: list[_ReturnPiece] = []
    by_owner_layer: dict[tuple[str, str], list[int]] = defaultdict(list)
    for metal in metals:
        for index, box in enumerate(_return_metal_pieces(metal, definite=definite)):
            piece_index = len(pieces)
            pieces.append(_ReturnPiece(metal, box, index))
            by_owner_layer[(metal.owner, metal.layer)].append(piece_index)
    graph: dict[int, set[int]] = defaultdict(set)
    collisions: list[tuple[str, str]] = []
    for first_index, first in enumerate(pieces):
        for second_index in range(first_index + 1, len(pieces)):
            second = pieces[second_index]
            if first.metal.layer != second.metal.layer:
                continue
            touching = _return_box_contact(first.box, second.box, boundary=not definite)
            if first.metal.owner == second.metal.owner:
                left, bottom, right, top = _return_intersection(first.box, second.box)
                if left <= right and bottom <= top and (left < right or bottom < top):
                    _return_link(graph, first_index, second_index)
            elif touching:
                pair = tuple(sorted((first.metal.owner, second.metal.owner)))
                if first.metal.net == second.metal.net:
                    _return_link(graph, first_index, second_index)
                else:
                    collisions.append((pair[0], pair[1]))
    for owner in sorted(via_owners & plated_vias):
        layers = [key for key in by_owner_layer if key[0] == owner]
        if len(layers) != 2:
            continue
        first, second = (by_owner_layer[key] for key in sorted(layers))
        for first_index in first:
            for second_index in second:
                _return_link(graph, first_index, second_index)
    return (
        graph,
        tuple(pieces),
        {key: tuple(value) for key, value in by_owner_layer.items()},
        tuple(sorted(set(collisions))),
    )


def _return_pin_metals(
    board: board_model.Board,
    *,
    only: frozenset[str] | None = None,
) -> tuple[_ReturnMetal, ...]:
    definitions = {definition.id.value: definition.footprint for definition in board.footprints}
    membership = {pin: net.name for net in board.logical.nets for pin in net.pins}
    metals: list[_ReturnMetal] = []
    for component in board.placement.components:
        footprint = definitions.get(component.footprint)
        if footprint is None:
            raise _ReturnContinuityUnavailable(
                "unsupported-contact", (f"placement.components[{component.refdes}]",)
            )
        if component.pin_overrides:
            raise _ReturnContinuityUnavailable(
                "unsupported-contact", (f"placement.components[{component.refdes}].pin_overrides",)
            )
        sources = Sources.resolved(footprint)
        if sources.vias or sources.artworks:
            raise _ReturnContinuityUnavailable(
                "unsupported-conductors", (f"placement.components[{component.refdes}]",)
            )
        recipes = {recipe.name: recipe for recipe in sources.padstacks}
        for pin in sources.pins:
            owner = f"{component.refdes}.{pin.number}"
            if pin.kind != "NUMBERED" or owner not in membership:
                raise _ReturnContinuityUnavailable("unsupported-contact", (owner,))
            if only is not None and owner not in only:
                continue
            recipe = recipes.get(pin.padstack.value)
            if not isinstance(recipe, Padstack):
                raise _ReturnContinuityUnavailable("unsupported-contact", (owner,))
            if (
                pin.mirrored
                or pin.rotation
                or component.rotation % Decimal(90)
                or recipe.usage != "SMD"
                or recipe.drill.kind != "NONE"
            ):
                raise _ReturnContinuityUnavailable("unsupported-contact", (owner,))
            pads = tuple(pad for pad in recipe.pads if pad.category == "REGULAR")
            if len(pads) != 1:
                raise _ReturnContinuityUnavailable("unsupported-contact", (owner,))
            pad = pads[0]
            if (
                pad.shape != "RECTANGLE"
                or pad.offset.x
                or pad.offset.y
                or pad.selector.upper() not in {"TOP", "BOTTOM"}
            ):
                raise _ReturnContinuityUnavailable("unsupported-contact", (owner,))
            anchor = component_pin_position(board, component, footprint, pin)
            if anchor is None:
                raise _ReturnContinuityUnavailable("unsupported-contact", (owner,))
            width = footprint.units.convert(pad.width, board.units)
            height = footprint.units.convert(pad.height, board.units)
            if int(component.rotation / 90) % 2:
                width, height = height, width
            layer = pad.selector.upper()
            if component.side is board_model.Side.BOTTOM:
                layer = "BOTTOM" if layer == "TOP" else "TOP"
            metals.append(
                _ReturnMetal(
                    owner,
                    layer,
                    membership[owner],
                    _return_centered((anchor.x, anchor.y), width, height),
                )
            )
    return tuple(metals)


def _return_path_document(study: BoardNetworkStudy) -> Table:
    return _contact_path_document(study.board, tuple(port.negative for port in study.ports))


def _scalar_dc_path_document(
    board: board_model.Board, contacts: tuple[BoardContact, BoardContact]
) -> Table:
    try:
        with localcontext(prec=200) as context:
            context.traps[Inexact] = True
            context.traps[Rounded] = True
            return _contact_path_document(board, contacts, scalar_dc=True)
    except DecimalException:
        return table(
            freeze(
                {
                    "net": contacts[0].net,
                    "contacts": tuple(contact.authored for contact in contacts),
                    "basis": "declared-copper",
                    "status": "unverified",
                    "reason": "exact-arithmetic-unavailable",
                    "fields": ("board",),
                }
            )
        )


def _contact_path_document(
    board: board_model.Board,
    contacts: tuple[BoardContact, ...],
    *,
    scalar_dc: bool = False,
) -> Table:
    result: dict[str, object] = {
        "net": contacts[0].net,
        "contacts": tuple(contact.authored for contact in contacts),
        "basis": "declared-copper",
    }

    def unavailable(reason: str, *fields: str) -> Table:
        return table(freeze({**result, "status": "unverified", "reason": reason, "fields": fields}))

    if len(contacts) != 2 or len({contact.net for contact in contacts}) != 1:
        return unavailable(
            "incompatible-contacts" if scalar_dc else "incompatible-ports",
            "sink" if scalar_dc else "ports",
        )
    try:
        for field, values in (
            ("placement.modules", board.placement.modules),
            ("placement.via_structures", board.placement.via_structures),
            ("routing.via_arrays", board.routing.via_arrays),
        ):
            if values:
                raise _ReturnContinuityUnavailable("unsupported-conductors", (field,))
        canonical_indexes = _projection_copper_indexes(board)

        def shape_field(index: int) -> str:
            return f"copper.shapes[index={canonical_indexes[index]}]"

        stack_layers = tuple(
            layer
            for stackup in board.technology.effective_stackups
            for layer in stackup.layers
            if next(
                item.function for item in board.technology.effective_layers if item.name == layer
            )
            is not board_model.LayerFunction.DIELECTRIC
        )
        stackups = board.technology.effective_stackups
        if len(stackups) != 1 or board.technology.zones or set(stack_layers) != {"TOP", "BOTTOM"}:
            raise _ReturnContinuityUnavailable("unsupported-stackup", ("technology.stackups",))
        for index, via in enumerate(board.routing.vias):
            field = f"routing.vias[index={index}]"
            if not via.from_layer or not via.to_layer:
                raise _ReturnContinuityUnavailable("unresolved-span", (field,))
            if via.from_layer not in stack_layers or via.to_layer not in stack_layers:
                raise _ReturnContinuityUnavailable("unsupported-span", (field,))
            if {via.from_layer, via.to_layer} != {"TOP", "BOTTOM"}:
                raise _ReturnContinuityUnavailable("unsupported-span", (field,))
        metals = list(_return_pin_metals(board))
        via_owners: set[str] = set()
        plated_vias: set[str] = set()
        via_nets: dict[str, str] = {}
        for index, via in enumerate(board.routing.vias):
            owner = f"routing.vias[index={index}]"
            via_nets[owner] = via.net
            recipe = next((item for item in board.padstacks if item.name == via.padstack), None)
            if not isinstance(recipe, Padstack):
                raise _ReturnContinuityUnavailable("unsupported-contact", (owner,))
            if (
                recipe.usage != "THROUGH_VIA"
                or recipe.drill.kind != "CIRCLE_DRILL"
                or recipe.drill.offset.x
                or recipe.drill.offset.y
                or recipe.plural_via
                or recipe.drill.manufacturing.actual
                or recipe.drill.manufacturing.counter
                or recipe.drill.manufacturing.backdrill
                or recipe.drill.manufacturing.multidrill
            ):
                raise _ReturnContinuityUnavailable("unsupported-contact", (owner,))
            pads: dict[str, Pad] = {}
            for pad in recipe.pads:
                if pad.category == "REGULAR" and pad.selector.upper() in {"TOP", "BOTTOM"}:
                    pads[pad.selector.upper()] = pad
            if (
                len(recipe.pads) != 2
                or set(pads) != {"TOP", "BOTTOM"}
                or any(
                    pad.shape != "RECTANGLE" or pad.offset.x or pad.offset.y
                    for pad in pads.values()
                )
            ):
                raise _ReturnContinuityUnavailable("unsupported-contact", (owner,))
            via_owners.add(owner)
            if recipe.drill.plating == "PLATED":
                plated_vias.add(owner)
            elif recipe.drill.plating != "NON_PLATED":
                raise _ReturnContinuityUnavailable("unsupported-plating", (owner,))
            for layer, pad in pads.items():
                width = pad.width
                height = pad.height
                hole_side = recipe.drill.width
                if min(width, height) <= hole_side:
                    raise _ReturnContinuityUnavailable("unsupported-contact", (owner,))
                box = _return_centered((via.at.x, via.at.y), width, height)
                bore = _return_centered((via.at.x, via.at.y), hole_side, hole_side)
                possible_bore = _return_centered(
                    (via.at.x, via.at.y),
                    hole_side * Decimal("0.7"),
                    hole_side * Decimal("0.7"),
                )
                metal = _ReturnMetal(owner, layer, via.net, box, (bore,), (possible_bore,))
                metals.append(metal)
        for index, shape in enumerate(board.copper.shapes):
            field = shape_field(index)
            if shape.kind is not board_model.ShapeKind.STATIC or shape.parameters is not None:
                raise _ReturnContinuityUnavailable("unresolved-fill", (field,))
            box = _return_rectangle(shape.boundary)
            if box is None:
                raise _ReturnContinuityUnavailable("unsupported-geometry", (field,))
            holes: list[_ReturnBox] = []
            for void_index, void in enumerate(shape.voids):
                hole = _return_rectangle(void)
                if hole is None:
                    raise _ReturnContinuityUnavailable(
                        "unsupported-geometry", (f"{field}.voids[index={void_index}]",)
                    )
                holes.append(hole)
            metals.append(_ReturnMetal(field, shape.layer, shape.net, box, tuple(holes)))
        for index, route in enumerate(board.routing.routes):
            owner = f"routing.routes[index={index}]"
            for segment in route.segments:
                if (
                    not isinstance(segment.geometry, Line)
                    or route.dynamic_fillet
                    or segment.taper
                    or segment.static_fillet
                    or segment.route_tab
                ):
                    raise _ReturnContinuityUnavailable("unsupported-route", (owner,))
                width = segment.width if segment.width is not None else route.width
                start, end = segment.geometry.start, segment.geometry.end
                if start.x != end.x and start.y != end.y:
                    raise _ReturnContinuityUnavailable("unsupported-route", (owner,))
                radius = width / 2
                inner = (
                    (min(start.x, end.x), start.y - radius, max(start.x, end.x), start.y + radius)
                    if start.y == end.y
                    else (
                        start.x - radius,
                        min(start.y, end.y),
                        start.x + radius,
                        max(start.y, end.y),
                    )
                )
                metals.append(
                    _ReturnMetal(
                        owner,
                        route.layer,
                        route.net,
                        inner,
                        possible_box=(
                            min(start.x, end.x) - radius,
                            min(start.y, end.y) - radius,
                            max(start.x, end.x) + radius,
                            max(start.y, end.y) + radius,
                        ),
                    )
                )
        bores = tuple(metal for metal in metals if metal.owner in via_owners)
        for index, first in enumerate(bores):
            for second in bores[index + 1 :]:
                if (
                    first.layer == second.layer
                    and first.owner != second.owner
                    and _return_box_contact(first.holes[0], second.holes[0], boundary=True)
                ):
                    raise _ReturnContinuityUnavailable(
                        "unsupported-drill-overlap", (first.owner, second.owner)
                    )
        all_metals = tuple(
            replace(
                metal,
                holes=metal.holes
                + tuple(hole for bore in bores if bore.layer == metal.layer for hole in bore.holes),
                possible_holes=(
                    metal.possible_holes if metal.possible_holes is not None else metal.holes
                )
                + tuple(
                    hole
                    for bore in bores
                    if bore.layer == metal.layer
                    for hole in (bore.possible_holes or ())
                ),
            )
            for metal in metals
        )
        if any(metal.layer not in stack_layers for metal in all_metals):
            raise _ReturnContinuityUnavailable("unsupported-layer", ("copper.shapes", "routing"))
        lower, lower_pieces, lower_by_owner, lower_collisions = _return_graph(
            all_metals, frozenset(via_owners), frozenset(plated_vias), definite=True
        )
        upper, upper_pieces, upper_by_owner, upper_collisions = _return_graph(
            all_metals, frozenset(via_owners), frozenset(plated_vias), definite=False
        )
        start_pieces = lower_by_owner.get((contacts[0].authored, "TOP"), ())
        end_pieces = lower_by_owner.get((contacts[1].authored, "TOP"), ())
        if not start_pieces or not end_pieces:
            return unavailable(
                "unsupported-terminal-layer",
                *(
                    contact.authored
                    for contact in contacts
                    if not lower_by_owner.get((contact.authored, "TOP"))
                ),
            )

        def terminal(
            contact: BoardContact,
            pieces: tuple[_ReturnPiece, ...],
            by_owner: dict[tuple[str, str], tuple[int, ...]],
        ) -> dict[str, object]:
            top_vias: set[str] = set()
            landings: list[dict[str, str]] = []
            for via_owner in sorted(via_owners):
                if via_nets[via_owner] != contact.net:
                    continue
                via_top = by_owner.get((via_owner, "TOP"), ())
                if any(
                    _return_box_contact(piece.box, lower_pieces[v].box, boundary=False)
                    for piece in pieces
                    for v in via_top
                ):
                    top_vias.add(via_owner)
                    if via_owner not in plated_vias:
                        continue
                    for shape_index in range(len(board.copper.shapes)):
                        owner = shape_field(shape_index)
                        shape = board.copper.shapes[shape_index]
                        if shape.layer != "BOTTOM" or shape.net != contact.net:
                            continue
                        shape_bottom = by_owner.get((owner, "BOTTOM"), ())
                        if any(
                            _return_box_contact(
                                lower_pieces[v].box, lower_pieces[s].box, boundary=False
                            )
                            for v in by_owner.get((via_owner, "BOTTOM"), ())
                            for s in shape_bottom
                        ):
                            landings.append({"via": via_owner, "layer": "BOTTOM", "shape": owner})
            return {
                "contact": contact.authored,
                "top_vias": sorted(top_vias),
                "landings": sorted(landings, key=lambda item: (item["via"], item["shape"])),
            }

        terminals = [
            terminal(contacts[0], tuple(lower_pieces[i] for i in start_pieces), lower_by_owner),
            terminal(contacts[1], tuple(lower_pieces[i] for i in end_pieces), lower_by_owner),
        ]
        upper_starts = upper_by_owner[(contacts[0].authored, "TOP")]
        upper_ends = upper_by_owner[(contacts[1].authored, "TOP")]
        lower_route = _return_path(lower, start_pieces, end_pieces)
        upper_route = _return_path(upper, upper_starts, upper_ends)
        lower_component = _return_reachable(lower, start_pieces + end_pieces)
        upper_component = _return_reachable(upper, upper_starts + upper_ends)

        def relevant(
            collisions: tuple[tuple[str, str], ...],
            component: set[int],
            pieces: tuple[_ReturnPiece, ...],
        ) -> tuple[tuple[str, str], ...]:
            owners = {pieces[index].metal.owner for index in component}
            return tuple(pair for pair in collisions if pair[0] in owners or pair[1] in owners)

        definite_conflicts = relevant(lower_collisions, lower_component, lower_pieces)
        if definite_conflicts:
            return table(
                freeze(
                    {
                        **result,
                        "status": "conflict",
                        "reason": "distinct-net-contact",
                        "pairs": definite_conflicts,
                    }
                )
            )
        possible_conflicts = relevant(upper_collisions, upper_component, upper_pieces)
        if possible_conflicts:
            return table(
                freeze(
                    {
                        **result,
                        "status": "unverified",
                        "reason": "possible-distinct-net-contact",
                        "pairs": possible_conflicts,
                    }
                )
            )
        if lower_route is not None:
            owners: list[str] = []
            for index in lower_route:
                owner = lower_pieces[index].metal.owner
                if not owners or owners[-1] != owner:
                    owners.append(owner)
            return table(
                freeze(
                    {**result, "terminals": terminals, "status": "connected", "path": tuple(owners)}
                )
            )
        if upper_route is not None:
            lower_edges = {
                frozenset((lower_pieces[first].metal.owner, lower_pieces[second].metal.owner))
                for first, neighbors in lower.items()
                for second in neighbors
            }
            uncertain = {
                upper_pieces[index].metal.owner
                for first, second in zip(upper_route, upper_route[1:], strict=False)
                if frozenset((upper_pieces[first].metal.owner, upper_pieces[second].metal.owner))
                not in lower_edges
                and upper_pieces[first].metal.owner != upper_pieces[second].metal.owner
                for index in (first, second)
            }
            if not uncertain:
                uncertain = {upper_pieces[index].metal.owner for index in upper_route}
            return table(
                freeze(
                    {
                        **result,
                        "terminals": terminals,
                        "status": "unverified",
                        "reason": "contact-unresolved",
                        "fields": tuple(sorted(uncertain)),
                    }
                )
            )
        if scalar_dc and not board.routing.vias and not board.routing.routes:
            rail_shapes = tuple(
                metal
                for metal in metals
                if metal.net == contacts[0].net and metal.owner.startswith("copper.shapes[")
            )
            if len(rail_shapes) == 2 and not any(metal.holes for metal in rail_shapes):
                first, second = rail_shapes
                terminal_metals = tuple(
                    next(metal for metal in metals if metal.owner == contact.authored)
                    for contact in contacts
                )
                aligned = any(
                    _return_box_contact(terminal_metals[0].box, left.box, boundary=False)
                    and _return_box_contact(terminal_metals[1].box, right.box, boundary=False)
                    for left, right in ((first, second), (second, first))
                )
                if aligned:
                    fields = tuple(sorted(metal.owner for metal in rail_shapes))
                    if first.layer == second.layer == "TOP":
                        return table(
                            freeze(
                                {
                                    **result,
                                    "status": "separated",
                                    "reason": "coplanar-gap",
                                    "fields": fields,
                                }
                            )
                        )
                    if _return_box_contact(first.box, second.box, boundary=False):
                        return table(
                            freeze(
                                {
                                    **result,
                                    "status": "separated",
                                    "reason": "layer-discontinuity",
                                    "fields": tuple(
                                        sorted(
                                            metal.owner
                                            for metal in rail_shapes
                                            if metal.layer != "TOP"
                                        )
                                    ),
                                }
                            )
                        )
        if any(not item["top_vias"] for item in terminals):
            reason = "no-pad-via-contact"
        elif any(
            not plated_vias.intersection(cast(list[str], item["top_vias"])) for item in terminals
        ):
            reason = "no-conducting-barrel"
        elif any(not item["landings"] for item in terminals):
            reason = "no-via-shape-contact"
        else:
            reason = "separate-islands"
        return table(
            freeze({**result, "terminals": terminals, "status": "separated", "reason": reason})
        )
    except _ReturnContinuityUnavailable as refusal:
        return unavailable(refusal.reason, *refusal.fields)


class _ReturnProjectionUnavailable(Exception):
    def __init__(self, reason: str, field: str) -> None:
        super().__init__(reason, field)
        self.reason = reason
        self.field = field


def _projection_bounds(geometry: Geometry, field: str) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    if (
        not isinstance(geometry, GeometryPath)
        or not geometry.closed
        or len(geometry.segments) != 4
        or any(not isinstance(segment, Line) for segment in geometry.segments)
    ):
        raise _ReturnProjectionUnavailable("unsupported-geometry", field)
    vertices = tuple(segment.start for segment in geometry.segments)
    left = min(point.x for point in vertices)
    right = max(point.x for point in vertices)
    bottom = min(point.y for point in vertices)
    top = max(point.y for point in vertices)
    corners = {
        (left, bottom),
        (left, top),
        (right, bottom),
        (right, top),
    }
    if (
        len(vertices) != 4
        or len(corners) != 4
        or left == right
        or bottom == top
        or any(
            segment.start.x != segment.end.x and segment.start.y != segment.end.y
            for segment in geometry.segments
        )
        or set((point.x, point.y) for point in vertices) != corners
    ):
        raise _ReturnProjectionUnavailable("unsupported-geometry", field)
    return left, bottom, right, top


def _projection_cross_section(
    bounds: tuple[Decimal, Decimal, Decimal, Decimal],
    y: Decimal,
    route_start: Decimal,
    route_end: Decimal,
    field: str,
) -> tuple[Decimal, Decimal] | None:
    left, bottom, right, top = bounds
    route_low, route_high = sorted((route_start, route_end))
    if y in (bottom, top):
        if max(left, route_low) < min(right, route_high):
            raise _ReturnProjectionUnavailable("boundary-coincidence", field)
        return None
    return (left, right) if bottom < y < top else None


def _projection_partition(
    start: Decimal,
    end: Decimal,
    y: Decimal,
    bounds: tuple[tuple[Decimal, Decimal] | None, ...],
    describe: Callable[[Decimal], dict[str, object] | None],
) -> list[dict[str, object]]:
    cuts = {start, end}
    route_low, route_high = sorted((start, end))
    for span in bounds:
        if span is not None:
            cuts.update(value for value in span if route_low < value < route_high)
    ordered = sorted(cuts, reverse=start > end)
    rows: list[dict[str, object]] = []
    previous: dict[str, object] | None = None
    for left, right in zip(ordered, ordered[1:], strict=False):
        midpoint = (left + right) / 2
        facts = describe(midpoint)
        if facts is None:
            previous = None
            continue
        if rows and facts == previous and rows[-1]["to"] == [left, y]:
            rows[-1]["to"] = [right, y]
        else:
            rows.append({"from": [left, y], "to": [right, y], **facts})
        previous = facts
    return rows


def _projection_copper_indexes(board: board_model.Board) -> dict[int, int]:
    rows: list[tuple[str, int]] = []
    for source_index, shape in enumerate(board.copper.shapes):
        encoded = sequence(
            board_source.section_data("copper", board_model.BoardCopper((shape,))).require("shapes")
        )[0]
        rows.append((canonical_json(encoded), source_index))
    rows.sort(key=lambda item: item[0])
    return {source_index: canonical_index for canonical_index, (_, source_index) in enumerate(rows)}


def _board_return_projection(study: BoardNetworkStudy) -> Table:
    """Project only an explicitly anchored horizontal route across rectangular sources."""

    def unavailable(reason: str, field: str) -> Table:
        return table(freeze({"status": "unavailable", "reason": reason, "field": field}))

    try:
        with localcontext() as context:
            context.prec = max(context.prec, 200)
            board = study.board
            first_port, last_port = study.ports
            signal_net = first_port.positive.net
            return_net = first_port.negative.net
            if (
                signal_net == return_net
                or last_port.positive.net != signal_net
                or last_port.negative.net != return_net
            ):
                raise _ReturnProjectionUnavailable("incompatible-ports", "ports")
            positive_pins = (first_port.positive.authored, last_port.positive.authored)
            matches = [
                (index, route)
                for index, route in enumerate(board.routing.routes)
                if route.net == signal_net
                and {route.start_pin, route.end_pin} == set(positive_pins)
            ]
            if len(matches) > 1:
                raise _ReturnProjectionUnavailable("ambiguous-route", "routing.routes")
            if not matches:
                raise _ReturnProjectionUnavailable("route-not-found", "routing.routes")
            route_index, route = matches[0]
            route_field = f"routing.routes[index={route_index}]"
            if (
                board.units.name != "mm"
                or route.layer != "TOP"
                or len(route.segments) != 1
                or not isinstance(route.segments[0].geometry, Line)
            ):
                raise _ReturnProjectionUnavailable("unsupported-route", route_field)
            segment = route.segments[0]
            route_start = segment.geometry.start
            route_end = segment.geometry.end
            if route_start.y != route_end.y or route_start.x == route_end.x:
                raise _ReturnProjectionUnavailable("unsupported-route", route_field)
            start, end = (
                (route_start, route_end)
                if route.start_pin == positive_pins[0]
                else (route_end, route_start)
            )
            y = start.y
            outline_rows = [
                (index, item)
                for index, item in enumerate(board.drawing.geometry)
                if item.role is board_model.MechanicalRole.DESIGN_OUTLINE
            ]
            if len(outline_rows) != 1:
                raise _ReturnProjectionUnavailable("unsupported-outline", "drawing.geometry")
            outline_index, outline = outline_rows[0]
            outline_field = f"drawing.geometry[index={outline_index}]"
            outline_bounds = _projection_bounds(outline.geometry, outline_field)
            left, bottom, right, top = outline_bounds
            route_low, route_high = sorted((start.x, end.x))
            if y in (bottom, top) or route_low < left or route_high > right or not bottom < y < top:
                raise _ReturnProjectionUnavailable("route-outside-outline", outline_field)

            stacks = {item.name: item.layers for item in board.technology.effective_stackups}
            primary = stacks.get("PRIMARY")
            if primary is None:
                raise _ReturnProjectionUnavailable("primary-stackup-missing", "technology.stackups")
            zones: list[tuple[tuple[Decimal, Decimal] | None, board_model.Zone, int]] = []
            for index, zone in enumerate(board.technology.zones):
                field = f"technology.zones[index={index}]"
                zone_bounds = _projection_bounds(zone.boundary, field)
                span = _projection_cross_section(zone_bounds, y, start.x, end.x, field)
                zones.append((span, zone, index))
            active_zones = [
                (span, zone, index)
                for span, zone, index in zones
                if span is not None and max(route_low, span[0]) < min(route_high, span[1])
            ]
            for first_index, (first_span, _, _) in enumerate(active_zones):
                for second_span, _, _ in active_zones[first_index + 1 :]:
                    if max(route_low, first_span[0], second_span[0]) < min(
                        route_high, first_span[1], second_span[1]
                    ):
                        raise _ReturnProjectionUnavailable("ambiguous-stackup", "technology.zones")

            canonical_indexes = _projection_copper_indexes(board)
            return_shapes = [
                (canonical_indexes[index], shape)
                for index, shape in enumerate(board.copper.shapes)
                if shape.net == return_net
            ]
            return_shapes.sort(key=lambda item: item[0])
            layers = {shape.layer for _, shape in return_shapes}
            if len(layers) > 1:
                raise _ReturnProjectionUnavailable("ambiguous-return-layer", "copper.shapes")
            if not return_shapes:
                raise _ReturnProjectionUnavailable("return-copper-missing", "copper.shapes")
            (return_layer,) = layers
            copper: list[
                tuple[
                    str,
                    tuple[Decimal, Decimal] | None,
                    tuple[tuple[tuple[Decimal, Decimal] | None, str], ...],
                ]
            ] = []
            bounds: list[tuple[Decimal, Decimal] | None] = [span for span, _, _ in zones]
            for index, shape in return_shapes:
                shape_field = f"copper.shapes[index={index}]"
                if (
                    shape.kind is not board_model.ShapeKind.STATIC
                    or shape.parameters is not None
                    or shape.priority is not None
                ):
                    raise _ReturnProjectionUnavailable("unsupported-geometry", shape_field)
                outer_bounds = _projection_bounds(shape.boundary, shape_field)
                outer = _projection_cross_section(outer_bounds, y, start.x, end.x, shape_field)
                voids: list[tuple[tuple[Decimal, Decimal] | None, str]] = []
                for void_index, void in enumerate(shape.voids):
                    void_field = f"{shape_field}.voids[index={void_index}]"
                    void_bounds = _projection_bounds(void, void_field)
                    span = _projection_cross_section(void_bounds, y, start.x, end.x, void_field)
                    voids.append((span, void_field))
                    bounds.append(span)
                copper.append((shape_field, outer, tuple(voids)))
                bounds.append(outer)

            def interval_facts(x: Decimal) -> dict[str, object]:
                local_zones = [
                    (zone, index)
                    for span, zone, index in zones
                    if span is not None and span[0] < x < span[1]
                ]
                zone, _ = local_zones[0] if local_zones else (None, None)
                stackup_name = zone.stackup if zone is not None else "PRIMARY"
                stackup_layers = stacks.get(stackup_name)
                if stackup_layers is None:
                    raise _ReturnProjectionUnavailable(
                        "unknown-stackup", f"technology.zones[index={local_zones[0][1]}]"
                    )
                facts: dict[str, object] = {
                    "stackup": stackup_name,
                    "state": "uncovered",
                    "copper": [],
                    "openings": [],
                }
                if zone is not None and zone.name is not None:
                    facts["zone"] = zone.name
                if return_layer not in stackup_layers:
                    facts["state"] = "layer-absent"
                    return facts
                contributors: list[str] = []
                openings: list[str] = []
                for selector, outer, voids in copper:
                    if outer is None or not outer[0] < x < outer[1]:
                        continue
                    active_voids = [
                        void_field
                        for span, void_field in voids
                        if span is not None and span[0] < x < span[1]
                    ]
                    if active_voids:
                        openings.extend(active_voids)
                    else:
                        contributors.append(selector)
                facts["copper"] = contributors
                facts["openings"] = openings
                facts["state"] = (
                    "covered" if contributors else "opening" if openings else "uncovered"
                )
                return facts

            intervals = _projection_partition(start.x, end.x, y, tuple(bounds), interval_facts)
            lengths = {
                name: Decimal(0) for name in ("covered", "opening", "layer-absent", "uncovered")
            }
            for interval in intervals:
                interval_start = cast(list[Decimal], interval["from"])
                interval_end = cast(list[Decimal], interval["to"])
                lengths[str(interval["state"])] += abs(interval_end[0] - interval_start[0])

            board_net = next(net for net in board.logical.nets if net.name == signal_net)
            physical_class = board_net.classes.physical
            csets = {item.name: item for item in board.constraints.csets}
            region_spans: list[
                tuple[
                    tuple[Decimal, Decimal] | None,
                    board_model.Region,
                    board_model.RegionClassRule,
                    Decimal,
                ]
            ] = []
            for region in board.constraints.regions:
                matching_rules = [
                    rule
                    for rule in region.class_rules
                    if rule.domain is board_model.NetClassDomain.PHYSICAL
                    and rule.class_name == physical_class
                ]
                if not matching_rules:
                    continue
                if len(region.shapes) != 1:
                    raise _ReturnProjectionUnavailable(
                        "unsupported-geometry", f"constraints.regions[{region.name}].shapes"
                    )
                shape = region.shapes[0]
                region_field = f"constraints.regions[{region.name}]"
                if shape.layer != "CONSTRAINT REGION/OUTER_LAYERS":
                    raise _ReturnProjectionUnavailable(
                        "unsupported-geometry", f"{region_field}.shapes[index=0].layer"
                    )
                span = _projection_cross_section(
                    _projection_bounds(shape.geometry, f"{region_field}.shapes[index=0]"),
                    y,
                    start.x,
                    end.x,
                    f"{region_field}.shapes[index=0]",
                )
                for rule in matching_rules:
                    cset = csets.get(rule.cset)
                    if cset is None or cset.family != "physical" or cset.layers:
                        raise _ReturnProjectionUnavailable(
                            "unsupported-width-rule", f"{region_field}.class_rules"
                        )
                    minimum_value = next(
                        (item.value for item in cset.rules if item.name == "width_min"), None
                    )
                    if isinstance(minimum_value, bool) or not isinstance(
                        minimum_value, Decimal | int
                    ):
                        raise _ReturnProjectionUnavailable(
                            "unsupported-width-rule", f"{region_field}.class_rules"
                        )
                    region_spans.append((span, region, rule, Decimal(minimum_value)))

            width = segment.width if segment.width is not None else route.width

            def width_facts(x: Decimal) -> dict[str, object] | None:
                active = sorted(
                    (
                        (region, rule, minimum)
                        for span, region, rule, minimum in region_spans
                        if span is not None and span[0] < x < span[1]
                    ),
                    key=lambda item: (item[0].name.casefold(), item[0].name),
                )
                if not active:
                    return None
                rules = [
                    {
                        "region": region.name,
                        "class": rule.class_name,
                        "cset": rule.cset,
                        "width_min": minimum,
                        "below_minimum": width < minimum,
                    }
                    for region, rule, minimum in active
                ]
                return {"rules": rules, "precedence": "unresolved" if len(rules) > 1 else "single"}

            width_scopes = _projection_partition(
                start.x,
                end.x,
                y,
                tuple(span for span, _, _, _ in region_spans),
                width_facts,
            )
            return table(
                freeze(
                    {
                        "status": "described",
                        "unit": board.units.name,
                        "route": route_field,
                        "signal_net": signal_net,
                        "signal_layer": route.layer,
                        "return_net": return_net,
                        "return_layer": return_layer,
                        "width": width,
                        "intervals": intervals,
                        "lengths": lengths,
                        "width_scopes": width_scopes,
                    }
                )
            )
    except _ReturnProjectionUnavailable as refusal:
        return unavailable(refusal.reason, refusal.field)


def _characterization(
    locator: str,
    path: Path,
    field: str,
    graph: SourceGraph,
) -> DielectricCharacterization:
    try:
        target = graph.locator(locator, path)
        graph.record(str(path), str(target), "ref")
        raw = graph.read_bytes(target)
        document = graph.resolve_table(
            Ref(locator), owner=path, expected_schema="plaineda/dielectric-characterization/1"
        )
    except PlainEDAError as error:
        diagnostic = error.diagnostic
        raise PlainEDAError(
            diagnostic.code,
            diagnostic.message,
            _location(path, field),
            diagnostic.remedy or "Restore the declared dielectric characterization source.",
        ) from error
    owner = graph.owner(document, target)
    _fields(document, _CHARACTERIZATION_FIELDS, owner, "")
    material = _text(_required(document, "material", owner), owner, "material")
    temperature = _quantity(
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
        frequency = _quantity(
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
        target.resolve(),
        locator,
        document,
        material,
        temperature,
        interpolation,
        tuple(points),
        raw,
    )


def _material_binding(
    key: str,
    relation: Table,
    path: Path,
    board: board_model.Board,
    graph: SourceGraph,
    evaluation_frequencies: tuple[Quantity, ...],
) -> BoardMaterialBinding:
    _fields(relation, frozenset({"ref"}), path, f"materials.{key}")
    locator = _text(
        _required(relation, "ref", path, f"materials.{key}"), path, f"materials.{key}.ref"
    )
    characterization = _characterization(locator, path, f"materials.{key}.ref", graph)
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
                    "disposition": "bound" if layer.material == key else "not-selected",
                }
            )
        )
        for layer in board.technology.layers
        if layer.material == key or layer.frequency is not None
    )
    evaluations = tuple(
        _evaluate_characterization(characterization, frequency, path, "sweep")
        for frequency in evaluation_frequencies
        if characterization.points[0].frequency.value
        <= frequency.value
        <= characterization.points[-1].frequency.value
    )
    return BoardMaterialBinding(
        key,
        characterization,
        board_material.dielectric_constant,
        layers,
        evaluations,
    )


def _midpoint(start: Decimal, stop: Decimal) -> Decimal:
    with localcontext() as context:
        context.prec = 256
        return (start + stop) / 2


def _evaluate_characterization(
    model: DielectricCharacterization,
    frequency: Quantity,
    path: Path,
    location: str,
) -> Table:
    points = model.points
    exact = next((point for point in points if point.frequency.value == frequency.value), None)
    if exact is not None:
        permittivity, loss, method = exact.relative_permittivity, exact.loss_tangent, "exact"
        basis = f"{model.path}:points[{points.index(exact)}]"
    else:
        lower = next(
            (
                point
                for point, upper in zip(points, points[1:], strict=False)
                if point.frequency.value < frequency.value <= upper.frequency.value
            ),
            None,
        )
        if lower is None:
            _fail(
                "MODEL_OUT_OF_RANGE",
                "The requested frequency is outside the characterization.",
                path,
                location,
            )
        upper = next(point for point in points if point.frequency.value > lower.frequency.value)
        with localcontext() as context:
            context.prec = 50
            ratio = (frequency.value - lower.frequency.value) / (
                upper.frequency.value - lower.frequency.value
            )
            permittivity = lower.relative_permittivity + ratio * (
                upper.relative_permittivity - lower.relative_permittivity
            )
            loss = lower.loss_tangent + ratio * (upper.loss_tangent - lower.loss_tangent)
        method = "interpolated"
        basis = f"{model.path}:points[{points.index(lower)}:{points.index(upper)}]"
    return table(
        freeze(
            {
                "frequency": {"value": frequency.value, "unit": frequency.unit},
                "relative_permittivity": permittivity,
                "loss_tangent": loss,
                "evaluation": method,
                "source": str(model.path),
                "model": model.material,
                "basis": basis,
            }
        )
    )


def _resolve_circuit_study(path: Path, graph: SourceGraph) -> CircuitTransientStudy:
    """Resolve a source and its raw circuit asset into one immutable typed study."""
    source = graph.resolve_table(path, expected_schema=SCHEMA, allow_compose=False)
    path = graph.owner(source, path)
    _fields(source, _RC_ROOT_FIELDS, path)
    schema = _text(_required(source, "schema", path), path, "schema")
    if schema != SCHEMA:
        _fail("SOURCE_DOMAIN_MISMATCH", f"Expected {SCHEMA!r}.", path, "schema")
    kind = _text(_required(source, "kind", path), path, "kind")
    if kind != "circuit-transient":
        _fail(
            "UNSUPPORTED_ANALYSIS_KIND",
            f"Analysis kind {kind!r} is not supported by this source slice.",
            path,
            "kind",
            "Use the supported circuit-transient kind.",
        )

    locator = _text(_required(source, "circuit", path), path, "circuit")
    circuit_path = _circuit_path(locator, path, graph)
    graph.record(str(path), str(circuit_path), "asset")
    try:
        raw_circuit = graph.read_bytes(circuit_path)
    except PlainEDAError as error:
        diagnostic = error.diagnostic
        raise PlainEDAError(
            diagnostic.code,
            diagnostic.message,
            _location(path, f"circuit -> {locator}"),
            diagnostic.remedy or "Restore the declared circuit asset beside the study.",
        ) from error
    parsed_circuit = parse_circuit(raw_circuit, circuit_path)

    initial_state_text = _text(_required(source, "initial_state", path), path, "initial_state")
    initial_state = cast(InitialState, initial_state_text)
    if initial_state not in {"device-initial-conditions", "equilibrium"}:
        _fail(
            "INITIAL_STATE_UNSUPPORTED",
            f"Initial state {initial_state!r} is not supported.",
            path,
            "initial_state",
            "Choose device-initial-conditions or equilibrium.",
        )
    time = table(_required(source, "time", path), _location(path, "time"))
    _fields(time, _TIME_FIELDS, path, "time")
    stop = _quantity(_required(time, "stop", path, "time"), path, "time.stop", "time")
    maximum_step = _quantity(
        _required(time, "maximum_step", path, "time"), path, "time.maximum_step", "time"
    )
    output_step = _quantity(
        _required(time, "output_step", path, "time"), path, "time.output_step", "time"
    )
    for field, quantity in (
        ("time.stop", stop),
        ("time.maximum_step", maximum_step),
        ("time.output_step", output_step),
    ):
        if quantity.value <= 0:
            _fail("INTERVAL_NOT_POSITIVE", "Time intervals must be positive.", path, field)
    if maximum_step.value > stop.value:
        _fail(
            "INTERVAL_EXCEEDS_STOP",
            "The maximum integration step cannot exceed the stop time.",
            path,
            "time.maximum_step",
        )
    if output_step.value > stop.value:
        _fail(
            "INTERVAL_EXCEEDS_STOP",
            "The output interval cannot exceed the stop time.",
            path,
            "time.output_step",
        )

    save_rows = sequence(_required(source, "save", path), _location(path, "save"))
    if not save_rows:
        _fail(
            "SAVE_VECTOR_REQUIRED",
            "At least one signed voltage vector is required.",
            path,
            "save",
        )
    vectors = tuple(
        parse_voltage_vector(_text(row, path, f"save[{index}]"), path, index)
        for index, row in enumerate(save_rows)
    )
    validate_vectors(vectors, frozenset({"0", parsed_circuit.observed_node}), path)
    return CircuitTransientStudy(
        path.resolve(),
        circuit_path.resolve(),
        locator,
        source,
        initial_state,
        stop,
        maximum_step,
        output_step,
        vectors,
        parsed_circuit,
        raw_circuit,
    )


def _resolve_board_dc_drop(path: Path, graph: SourceGraph) -> BoardDcDropStudy:
    source = graph.resolve_table(path, expected_schema=SCHEMA, allow_compose=False)
    path = graph.owner(source, path)
    _fields(source, _DC_ROOT_FIELDS, path)
    kind = _text(_required(source, "kind", path), path, "kind")
    if kind != "board-dc-drop":
        _fail(
            "UNSUPPORTED_ANALYSIS_KIND", f"Analysis kind {kind!r} is not supported.", path, "kind"
        )
    from plaineda.analysis import occurrence as logical

    captured = None
    if source.get("project") is not None:
        if source.get("board") is not None:
            _fail(
                "STUDY_DESIGN_AMBIGUOUS",
                "Choose exactly one of project or board.",
                path,
                "project",
                "Remove either the board or project locator.",
            )
        locator = _text(source.require("project"), path, "project")
        captured = logical.project(locator, path, graph)
        board_path, board_locator, board = captured.board_path, locator, captured.board
        nets = {net.name: tuple(net.pins) for net in board.logical.nets}
    else:
        locator = _text(_required(source, "board", path), path, "board")
        board_path, board_locator, board, nets = _board_and_nets(locator, path, graph)
    selectors = pin_selector_map(board)
    temperature = _quantity(
        _required(source, "temperature", path), path, "temperature", "temperature"
    )
    source_row = table(_required(source, "source", path), _location(path, "source"))
    _fields(source_row, _DC_SOURCE_FIELDS, path, "source")
    sink_row = table(_required(source, "sink", path), _location(path, "sink"))
    _fields(sink_row, _DC_SINK_FIELDS, path, "sink")
    source_contacts = resolve_contacts(source_row, path, "source", board, selectors, nets)
    sink_contacts: tuple[BoardContact, BoardContact] | GroupedSink
    occurrence: tuple[str, ...] = ()
    if sink_row.get("occurrence") is not None:
        if sink_row.get("component") is not None:
            _fail(
                "CONTACT_SELECTOR_CONFLICT",
                "Choose component or occurrence.",
                path,
                "sink.occurrence",
                "Select a Project and one full primitive occurrence path.",
            )
        if captured is None:
            _fail(
                "CONTACT_PROJECT_REQUIRED",
                "An occurrence requires an explicit Project.",
                path,
                "sink.occurrence",
                "Select a Project and one full primitive occurrence path.",
            )
        _fields(
            sink_row, frozenset({"positive", "negative", "current", "occurrence"}), path, "sink"
        )
        occurrence = logical.select_path(sink_row.require("occurrence"), path)
        sink_contacts = logical.contacts(sink_row, path, graph, captured, occurrence)
    elif sink_row.get("component") is not None:
        sink_contacts = _grouped_sink(sink_row, path, board, selectors, nets)
    else:
        _fields(sink_row, frozenset({"positive", "negative", "current"}), path, "sink")
        sink_contacts = resolve_contacts(sink_row, path, "sink", board, selectors, nets)
    sense = None
    if source_row.get("sense") is not None:
        if isinstance(sink_contacts, GroupedSink) or occurrence:
            _fail(
                "UNSUPPORTED_SENSE_CONTACTS",
                "Explicit sense requires a scalar physical Board pin sink.",
                path,
                "source.sense",
                "Use scalar physical sink contacts or omit source.sense.",
            )
        sense_row = table(source_row.require("sense"), _location(path, "source.sense"))
        _fields(sense_row, frozenset({"positive", "negative"}), path, "source.sense")
        sense = resolve_contacts(sense_row, path, "source.sense", board, selectors, nets)
    voltage = _quantity(
        _required(source_row, "voltage", path, "source"), path, "source.voltage", "voltage"
    )
    if (
        isinstance(sink_contacts, GroupedSink)
        and sink_contacts.distribution == "specified-current-per-pin"
    ):
        total = _current_total(sink_contacts.positive)
        current = Quantity(str(total) + " A", total, "A", str(total), "A")
    else:
        current = _quantity(
            _required(sink_row, "current", path, "sink"), path, "sink.current", "current"
        )
    if voltage.value <= 0:
        _fail(
            "VOLTAGE_NOT_POSITIVE", "The source voltage must be positive.", path, "source.voltage"
        )
    if current.value <= 0:
        _fail("CURRENT_NOT_POSITIVE", "The sink current must be positive.", path, "sink.current")
    return BoardDcDropStudy(
        path.resolve(),
        board_path.resolve(),
        board_locator,
        source,
        board,
        temperature,
        source_contacts,
        voltage,
        sink_contacts,
        current,
        _return_status(
            board,
            (
                *source_contacts,
                *(
                    (*sink_contacts.positive, *sink_contacts.negative)
                    if isinstance(sink_contacts, GroupedSink)
                    else sink_contacts
                ),
            ),
        ),
        occurrence,
        metal_characterization.resolve(
            source, path, board, temperature.value, graph, board_path=board_path
        ),
        sense,
    )


def _resolve_board_network(path: Path, graph: SourceGraph) -> BoardNetworkStudy:
    source = graph.resolve_table(path, expected_schema=SCHEMA, allow_compose=False)
    path = graph.owner(source, path)
    _fields(source, _NETWORK_ROOT_FIELDS, path)
    kind = _text(_required(source, "kind", path), path, "kind")
    if kind != "board-network":
        _fail(
            "UNSUPPORTED_ANALYSIS_KIND", f"Analysis kind {kind!r} is not supported.", path, "kind"
        )
    locator = _text(_required(source, "board", path), path, "board")
    board_path, board_locator, board, nets = _board_and_nets(locator, path, graph)
    selectors = pin_selector_map(board)
    temperature = _quantity(
        _required(source, "temperature", path), path, "temperature", "temperature"
    )
    materials = table(_required(source, "materials", path), _location(path, "materials"))
    if not materials.entries:
        _fail(
            "MATERIAL_BINDING_REQUIRED",
            "At least one dielectric binding is required.",
            path,
            "materials",
        )
    ports_rows = sequence(_required(source, "ports", path), _location(path, "ports"))
    if len(ports_rows) != 2:
        _fail(
            "PORT_COUNT_UNSUPPORTED",
            "The first Board network profile needs exactly two ports.",
            path,
            "ports",
        )
    sweep = table(_required(source, "sweep", path), _location(path, "sweep"))
    _fields(sweep, _SWEEP_FIELDS, path, "sweep")
    sweep_start = _quantity(
        _required(sweep, "start", path, "sweep"), path, "sweep.start", "frequency"
    )
    sweep_stop = _quantity(_required(sweep, "stop", path, "sweep"), path, "sweep.stop", "frequency")
    for field, value in (("sweep.start", sweep_start), ("sweep.stop", sweep_stop)):
        if value.value <= 0:
            _fail("FREQUENCY_NOT_POSITIVE", "Sweep frequencies must be positive.", path, field)
    if sweep_start.value >= sweep_stop.value:
        _fail("SWEEP_NOT_ASCENDING", "Sweep start must be lower than sweep stop.", path, "sweep")
    sampling = _text(_required(sweep, "sampling", path, "sweep"), path, "sweep.sampling")
    if sampling != "adaptive":
        _fail(
            "SAMPLING_UNSUPPORTED",
            "The first Board network profile requires adaptive sampling.",
            path,
            "sweep.sampling",
        )
    ports: list[BoardPort] = []
    names: set[str] = set()
    for index, raw_port in enumerate(ports_rows):
        port = table(raw_port, _location(path, f"ports[{index}]"))
        prefix = f"ports[{index}]"
        _fields(port, _PORT_FIELDS, path, prefix)
        name = _text(_required(port, "name", path, prefix), path, f"{prefix}.name")
        if not name or name.casefold() in names:
            _fail(
                "PORT_NAME_DUPLICATE",
                "Port names must be non-empty and unique.",
                path,
                f"{prefix}.name",
            )
        names.add(name.casefold())
        contacts = resolve_contacts(port, path, prefix, board, selectors, nets)
        impedance = _quantity(
            _required(port, "reference_impedance", path, prefix),
            path,
            f"{prefix}.reference_impedance",
            "resistance",
        )
        if impedance.value <= 0:
            _fail(
                "REFERENCE_IMPEDANCE_NOT_POSITIVE",
                "Reference impedance must be positive.",
                path,
                f"{prefix}.reference_impedance",
            )
        ports.append(BoardPort(name, contacts[0], contacts[1], impedance))
    evaluation_frequencies = (
        sweep_start,
        Quantity("sweep midpoint", _midpoint(sweep_start.value, sweep_stop.value), "Hz", "", "Hz"),
        sweep_stop,
    )
    bindings: list[BoardMaterialBinding] = []
    for key, raw_binding in materials.entries:
        if not isinstance(raw_binding, Table):
            _fail("EXPECTED_TABLE", "A material binding must be a table.", path, f"materials.{key}")
        bindings.append(
            _material_binding(key, raw_binding, path, board, graph, evaluation_frequencies)
        )
    all_contacts = tuple(contact for port in ports for contact in (port.positive, port.negative))
    return BoardNetworkStudy(
        path.resolve(),
        board_path.resolve(),
        board_locator,
        source,
        board,
        temperature,
        tuple(bindings),
        tuple(ports),
        sweep_start,
        sweep_stop,
        sampling,
        _return_status(board, all_contacts),
    )


def resolve_study(path: Path, graph: SourceGraph) -> Study:
    """Dispatch one analysis root while retaining the RC resolver's public API."""
    source = graph.resolve_table(path, expected_schema=SCHEMA, allow_compose=False)
    path = graph.owner(source, path)
    kind = _text(_required(source, "kind", path), path, "kind")
    if kind == "em-lumped-ports":
        return em_ports.resolve(path, graph, lambda v, p, f: _quantity(v, p, f, "resistance").value)
    if kind == "circuit-transient":
        return _resolve_circuit_study(path, graph)
    if kind == "board-dc-drop":
        return _resolve_board_dc_drop(path, graph)
    if kind == "board-network":
        return _resolve_board_network(path, graph)
    if kind == "thermal-power-map":
        return _resolve_thermal_power_map(path, graph)
    _fail(
        "UNSUPPORTED_ANALYSIS_KIND",
        f"Analysis kind {kind!r} is not supported by this source slice.",
        path,
        "kind",
        "Choose circuit-transient, board-dc-drop, board-network, thermal-power-map, or "
        "em-lumped-ports.",
    )


def _quantity_document(quantity: Quantity) -> Table:
    return table(freeze({"value": quantity.value, "unit": quantity.unit}))


def _circuit_semantic(study: CircuitTransientStudy) -> Table:
    circuit = study.circuit
    resistor_nodes = tuple(sorted((circuit.resistor.positive, circuit.resistor.negative)))
    return table(
        freeze(
            {
                "schema": SCHEMA,
                "kind": "circuit-transient",
                "initial_state": study.initial_state,
                "time": {
                    "stop": _quantity_document(study.stop),
                    "maximum_step": _quantity_document(study.maximum_step),
                    "output_step": _quantity_document(study.output_step),
                },
                "save": tuple(
                    {"positive": item.positive, "negative": item.negative} for item in study.save
                ),
                "circuit": {
                    "nodes": tuple(sorted({"0", circuit.observed_node})),
                    "observed_node": circuit.observed_node,
                    "resistor": {
                        "name": circuit.resistor.name.casefold(),
                        "terminals": resistor_nodes,
                        "resistance": {"value": circuit.resistor.resistance.value, "unit": "ohm"},
                    },
                    "capacitor": {
                        "name": circuit.capacitor.name.casefold(),
                        "terminals": (circuit.capacitor.positive, circuit.capacitor.negative),
                        "capacitance": {"value": circuit.capacitor.capacitance.value, "unit": "F"},
                        "initial_voltage": {
                            "value": circuit.capacitor.initial_voltage.value,
                            "unit": "V",
                        },
                    },
                },
            }
        )
    )


def _circuit_inspection(study: CircuitTransientStudy) -> Table:
    circuit = study.circuit
    issue = table(
        freeze(
            {
                "code": "NATIVE_EXECUTION_UNQUALIFIED",
                "message": "No native transient execution profile has been qualified for "
                "this source slice.",
                "location": f"{study.path}:kind",
                "remedy": "Use source inspection and deck planning offline; qualify a named "
                "backend and version before execution is exposed.",
            }
        )
    )
    circuit_view = {
        "title": circuit.title,
        "observed_node": circuit.observed_node,
        "ground": "0",
        "resistor": {
            "name": circuit.resistor.name,
            "terminals": (circuit.resistor.positive, circuit.resistor.negative),
            "resistance": {"value": circuit.resistor.resistance.value, "unit": "ohm"},
            "authored_value": circuit.resistor.resistance.authored,
        },
        "capacitor": {
            "name": circuit.capacitor.name,
            "positive": circuit.capacitor.positive,
            "negative": circuit.capacitor.negative,
            "capacitance": {"value": circuit.capacitor.capacitance.value, "unit": "F"},
            "initial_voltage": {"value": circuit.capacitor.initial_voltage.value, "unit": "V"},
            "authored_capacitance": circuit.capacitor.capacitance.authored,
            "authored_initial_voltage": circuit.capacitor.initial_voltage.authored,
        },
    }
    return table(
        freeze(
            {
                "schema": SCHEMA,
                "kind": "circuit-transient",
                "circuit": study.circuit_locator,
                "initial_state": study.initial_state,
                "save": tuple(item.authored for item in study.save),
                "time": {
                    "stop": _quantity_document(study.stop),
                    "maximum_step": _quantity_document(study.maximum_step),
                    "output_step": _quantity_document(study.output_step),
                },
                "circuit_semantics": circuit_view,
                "readiness": {"status": "blocked", "issues": (issue,)},
            }
        )
    )


def _contact_document(contact: BoardContact) -> Table:
    result = table(
        freeze(
            {
                "contact": contact.authored,
                "refdes": contact.refdes,
                "pin": contact.pin,
                "net": contact.net,
                "members": contact.members,
            }
        )
    )

    return result.with_field("logical_pin", contact.logical_pin) if contact.logical_pin else result


def _characterization_document(model: DielectricCharacterization) -> Table:
    return table(
        freeze(
            {
                "schema": "plaineda/dielectric-characterization/1",
                "material": model.material,
                "temperature": _quantity_document(model.temperature),
                "interpolation": model.interpolation,
                "points": tuple(
                    {
                        "frequency": _quantity_document(point.frequency),
                        "relative_permittivity": point.relative_permittivity,
                        "loss_tangent": point.loss_tangent,
                    }
                    for point in model.points
                ),
            }
        )
    )


def _sink_document(study: BoardDcDropStudy, *, authored: bool = False) -> Table:
    sink = study.sink
    if not isinstance(sink, GroupedSink):
        result = table(
            freeze(
                {
                    "positive": _contact_document(sink[0]),
                    "negative": _contact_document(sink[1]),
                    "current": _quantity_document(study.sink_current),
                }
            )
        )
        return result.with_field("occurrence", study.occurrence) if study.occurrence else result
    resolved: dict[str, Value] = {}
    for name, contacts, sign in (("positive", sink.positive, 1), ("negative", sink.negative, -1)):
        resolved[name] = tuple(
            table(
                freeze(
                    {
                        "component": contact.refdes,
                        "pin": contact.pin,
                        "net": contact.net,
                        **(
                            {"requested_current": {"value": contact.requested_current, "unit": "A"}}
                            if contact.requested_current is not None
                            else {}
                        ),
                    }
                )
            )
            for contact in contacts
        )
        if sink.distribution == "equal-current-per-pin":
            resolved[name + "_current_per_pin"] = table(
                freeze(
                    {
                        "total": _quantity_document(study.sink_current),
                        "divisor": len(contacts),
                        "sign": sign,
                        "direction": "into-sink" if sign == 1 else "out-of-sink",
                        "status": "requested",
                    }
                )
            )
        elif sink.distribution == "equipotential":
            resolved[name + "_constraint"] = "common-potential"
    result = table(
        freeze(
            {
                "component": sink.component,
                "distribution": sink.distribution,
                "current": _quantity_document(study.sink_current),
                "resolved": Table(tuple(sorted(resolved.items()))),
            }
        )
    )
    if authored:
        source = table(study.document.require("sink"))
        result = result.with_field("source", str(study.path))
        result = result.with_field("positive", source.require("positive"))
        result = result.with_field("negative", source.require("negative"))
    return result


def _board_experiment(study: BoardDcDropStudy | BoardNetworkStudy) -> Table:
    common = table(
        freeze(
            {
                "schema": SCHEMA,
                "kind": "board-dc-drop" if isinstance(study, BoardDcDropStudy) else "board-network",
                "temperature": _quantity_document(study.temperature),
            }
        )
    )
    if isinstance(study, BoardDcDropStudy):
        return common.with_field(
            "source",
            table(
                freeze(
                    {
                        "positive": _contact_document(study.source[0]),
                        "negative": _contact_document(study.source[1]),
                        "voltage": _quantity_document(study.source_voltage),
                        "sense": {
                            "selection": "explicit"
                            if study.sense is not None
                            else "force-contacts",
                            "positive": _contact_document((study.sense or study.source)[0]),
                            "negative": _contact_document((study.sense or study.source)[1]),
                        },
                    }
                )
            ),
        ).with_field(
            "sink",
            _sink_document(study),
        )
    return (
        common.with_field(
            "ports",
            tuple(
                table(
                    freeze(
                        {
                            "name": port.name,
                            "positive": _contact_document(port.positive),
                            "negative": _contact_document(port.negative),
                            "reference_impedance": _quantity_document(port.reference_impedance),
                        }
                    )
                )
                for port in study.ports
            ),
        )
        .with_field(
            "sweep",
            table(
                freeze(
                    {
                        "start": _quantity_document(study.sweep_start),
                        "stop": _quantity_document(study.sweep_stop),
                        "sampling": study.sampling,
                    }
                )
            ),
        )
        .with_field(
            "materials",
            Table(
                tuple(
                    (binding.board_material, _characterization_document(binding.characterization))
                    for binding in study.material_bindings
                )
            ),
        )
    )


def _point_document(point: Point) -> tuple[Decimal, Decimal]:
    return point.x, point.y


def _power_map_document(study: ThermalPowerMapStudy, *, source: bool) -> Table:
    power_map = study.power_map
    by_name = sorted(power_map.blocks, key=lambda item: item.name)
    blocks = tuple(
        {
            "name": block.name,
            "area": block.area,
            "power": block.power,
            "density": block.density,
            "center": _point_document(block.center),
            "corners": tuple(_point_document(point) for point in block.corners),
        }
        for block in by_name
    )
    total = power_map.total_power
    peak = max((block.density for block in by_name), default=Decimal(0))
    peaks = tuple(block.name for block in by_name if peak > 0 and block.density == peak)
    values: dict[str, object] = {
        "component": study.component,
        "footprint": power_map.footprint,
        "side": next(
            item.side.value
            for item in study.board.placement.components
            if item.refdes == study.component
        ),
        "frame": "board-xy",
        "length_unit": "mm",
        "area_unit": "mm2",
        "power_unit": "W",
        "density_unit": "W/mm2",
        "total_power": total,
        "peak_density": peak,
        "peak_blocks": peaks,
        "blocks": blocks,
    }
    if source:
        values["source"] = str(power_map.path)
    return table(freeze(values))


def _thermal_semantic(study: ThermalPowerMapStudy) -> Table:
    board = board_source.data(study.board)
    raw_logical = board.get("logical")
    if raw_logical is not None:
        logical = table(raw_logical)
        pins_by_net = {
            net.name: tuple(sorted(net.pins, key=lambda value: (value.casefold(), value)))
            for net in study.board.logical.nets
        }
        nets = tuple(
            table(net).with_field("pins", pins_by_net[str(table(net).require("name"))])
            for net in sequence(logical.get("nets"), "Nets")
        )
        board = board.with_field("logical", logical.with_field("nets", nets))
    return table(
        freeze(
            {
                "schema": SCHEMA,
                "kind": "thermal-power-map",
                "board": board,
                "power_map": _power_map_document(study, source=False),
            }
        )
    )


def _semantic(study: Study) -> Table:
    if isinstance(study, EmLumpedPortsStudy):
        return em_ports.semantic(study)
    if isinstance(study, CircuitTransientStudy):
        return _circuit_semantic(study)
    if isinstance(study, ThermalPowerMapStudy):
        return _thermal_semantic(study)
    board = board_source.data(study.board)
    logical = table(board.get("logical"))
    pins_by_net = {
        net.name: tuple(sorted(net.pins, key=lambda value: (value.casefold(), value)))
        for net in study.board.logical.nets
    }
    nets = tuple(
        table(net).with_field("pins", pins_by_net[str(table(net).require("name"))])
        for net in sequence(logical.get("nets"), "Nets")
    )
    board = board.with_field("logical", logical.with_field("nets", nets))
    experiment = _board_experiment(study)
    if isinstance(study, BoardDcDropStudy) and study.material_bindings:
        experiment = experiment.with_field(
            "materials", metal_characterization.semantic(study.material_bindings)
        )
    if isinstance(study, BoardDcDropStudy) and isinstance(study.sink, GroupedSink):
        sink = table(experiment.require("sink"))
        resolved = table(sink.require("resolved"))
        for side, contacts in (
            ("positive", study.sink.positive),
            ("negative", study.sink.negative),
        ):
            resolved = resolved.with_field(
                side,
                table(
                    freeze(
                        {
                            study.sink.component: {
                                contact.pin: {
                                    "net": contact.net,
                                    **(
                                        {
                                            "requested_current": {
                                                "value": contact.requested_current,
                                                "unit": "A",
                                            }
                                        }
                                        if contact.requested_current is not None
                                        else {}
                                    ),
                                }
                                for contact in contacts
                            }
                        }
                    )
                ),
            )
        experiment = experiment.with_field("sink", sink.with_field("resolved", resolved))
    return experiment.with_field("board", board)


def _inspection(study: Study) -> Table:
    if isinstance(study, EmLumpedPortsStudy):
        return em_ports.inspection(study)
    if isinstance(study, CircuitTransientStudy):
        return _circuit_inspection(study)
    if isinstance(study, ThermalPowerMapStudy):
        thermal_issue = table(
            freeze(
                {
                    "code": "NATIVE_EXECUTION_UNQUALIFIED",
                    "location": _location(study.path, "kind"),
                    "message": "No thermal solver profile is qualified.",
                    "remedy": "Inspect the power map offline; qualify a thermal backend "
                    "before execution.",
                }
            )
        )
        return table(
            freeze(
                {
                    "schema": SCHEMA,
                    "kind": "thermal-power-map",
                    "board": study.board_locator,
                    "board_source": str(study.board_path),
                    "power_map": _power_map_document(study, source=True),
                    "output": {"temperature": {"status": "unavailable"}},
                    "readiness": {"status": "blocked", "issues": (thermal_issue,)},
                }
            )
        )
    issues: list[Table] = []

    def issue(code: str, field: str, message: str, remedy: str) -> None:
        issues.append(
            table(
                freeze(
                    {
                        "code": code,
                        "location": _location(study.path, field),
                        "message": message,
                        "remedy": remedy,
                    }
                )
            )
        )

    issue(
        "NATIVE_EXECUTION_UNQUALIFIED",
        "kind",
        "No Board solver profile is qualified.",
        "Inspect the source offline; qualify a backend before execution.",
    )
    issue(
        "RETURN_PATH_UNVERIFIED",
        "board",
        "Physical return continuity is not certified.",
        "Verify conducting geometry, contact layers and return transitions independently.",
    )
    result = _board_experiment(study).with_field("board", study.board_locator)
    if isinstance(study, BoardDcDropStudy):
        result = result.with_field("sink", _sink_document(study, authored=True))
        if study.material_bindings:
            result = result.with_field(
                "materials", metal_characterization.inspection(study.material_bindings)
            )
            issues.extend(metal_characterization.issues(study.material_bindings))
    result = result.with_field("board_source", str(study.board_path))
    result = result.with_field(
        "continuity",
        (
            table(
                freeze(
                    {
                        "status": "unverified",
                        "basis": "Logical membership is resolved; "
                        "geometric continuity is unproven.",
                    }
                )
            )
            if isinstance(study, BoardDcDropStudy)
            else table(
                freeze(
                    {
                        "status": "unverified",
                        "basis": "Logical membership is resolved; "
                        "geometric continuity is unproven.",
                        "return_path": _return_path_document(study),
                    }
                )
            )
        ),
    )
    if isinstance(study, BoardDcDropStudy) and not isinstance(study.sink, GroupedSink):
        continuity = table(result.require("continuity"))
        for index, key, code in (
            (0, "supply_path", "SUPPLY_PATH_OPEN"),
            (1, "return_path", "RETURN_PATH_OPEN"),
        ):
            path = _scalar_dc_path_document(study.board, (study.source[index], study.sink[index]))
            continuity = continuity.with_field(key, path)
            if path.require("status") == "separated":
                issue(
                    code,
                    "sink." + ("positive" if index == 0 else "negative"),
                    f"Declared copper separates the {key.replace('_', ' ')}.",
                    "Inspect the reported conductors, gaps and contact layers; repair the rail.",
                )
        result = result.with_field("continuity", continuity)
    if isinstance(study, BoardNetworkStudy):
        bindings: list[tuple[str, Value]] = []
        for binding in study.material_bindings:
            model = binding.characterization
            if (
                study.sweep_start.value < model.points[0].frequency.value
                or study.sweep_stop.value > model.points[-1].frequency.value
            ):
                issue(
                    "MODEL_OUT_OF_RANGE",
                    "sweep",
                    "The sweep exceeds characterized frequencies.",
                    "Restrict the sweep or bind a characterization covering its complete band.",
                )
            if study.temperature.value != model.temperature.value:
                issue(
                    "MODEL_TEMPERATURE_UNCOVERED",
                    "temperature",
                    "The model covers another temperature.",
                    "Use the characterized temperature or bind a matching model.",
                )
            for layer in binding.layers:
                if layer.get("frequency") is not None:
                    issue(
                        "MATERIAL_LAYER_PRECEDENCE_UNDEFINED",
                        "materials." + binding.board_material,
                        "The Board layer frequency setting has no defined model precedence.",
                        "Resolve the layer setting explicitly before physical analysis.",
                    )
            bindings.append(
                (
                    binding.board_material,
                    table(
                        freeze(
                            {
                                "ref": model.locator,
                                "source": str(model.path),
                                "model": _characterization_document(model),
                                **(
                                    {"board_scalar": binding.board_value}
                                    if binding.board_value is not None
                                    else {}
                                ),
                                "disposition": "study model replaces Board scalar",
                                "layers": binding.layers,
                                "evaluations": binding.evaluations,
                            }
                        )
                    ),
                )
            )
        result = result.with_field("materials", Table(tuple(bindings)))
        result = result.with_field(
            "output",
            table(
                freeze(
                    {
                        "quantity": "full complex two-port S matrix",
                        "port_order": tuple(p.name for p in study.ports),
                        "orientation": "positive minus negative",
                        "basis": "declared real reference impedances",
                        "status": "unavailable",
                        "complex_convention": "unqualified",
                    }
                )
            ),
        )
        result = result.with_field("return_projection", _board_return_projection(study))
    return result.with_field(
        "readiness", table(freeze({"status": "blocked", "issues": tuple(issues)}))
    )


def load(path: Path, context: Context, graph: SourceGraph) -> Loaded:
    """Adapt one validated typed study to the existing shared application surface."""
    _ = context
    root = graph.document(path)
    if root.get("schema") == port_geometry.SCHEMA:
        geometry = port_geometry.parse(root, path)
        facts = port_geometry.document(geometry)
        return Loaded(
            "analysis",
            root,
            facts,
            graph.snapshot(),
            inspection=port_geometry.document(geometry, sort_faces=False),
        )
    if root.get("schema") == "plaineda/dielectric-characterization/1":
        model = _characterization(path.name, path, "", graph)
        facts = _characterization_document(model)
        return Loaded("analysis", model.document, facts, graph.snapshot(), inspection=facts)
    study = resolve_study(path, graph)
    return Loaded(
        "analysis",
        study.document,
        _semantic(study),
        graph.snapshot(),
        inspection=_inspection(study),
    )


def plan_deck(study: CircuitTransientStudy) -> DeckPlan:
    """Return the effective study directives and staged bytes without side effects."""
    options = ".OPTIONS NUMDGT=8"
    skip = " SKIPBP" if study.initial_state == "device-initial-conditions" else ""
    transient = (
        f".TRAN {study.output_step.spice_literal} {study.stop.spice_literal} "
        f"0 {study.maximum_step.spice_literal}{skip}"
    )
    directives = (
        options,
        transient,
        *(".PRINT TRAN " + item.authored.strip(" \t") for item in study.save),
    )
    return DeckPlan(
        directives,
        plan_circuit(study.circuit, study.raw_circuit, directives=directives),
    )


def extract(request: ExtractRequest, context: Context) -> Result:
    """Recover a standalone deck without consulting a native runtime."""
    acquisition = context.resolver.source_graph()
    raw = acquisition.read_bytes(request.native)
    snapshot = acquisition.snapshot()
    manifest, circuit = recover_deck(raw, request.native)
    destination = request.destination
    if request.native.resolve().is_relative_to(destination.resolve()):
        raise PlainEDAError("INPUT_OUTPUT_OVERLAP", "The output overlaps the acquisition deck.")
    with Publication(
        destination,
        context.state(destination),
        replace=request.replace,
        inputs=snapshot.publication_inputs,
        input_guard=snapshot.verify_bindings,
        keep_previous=request.keep,
    ) as publication:
        publication.staged.mkdir()
        study_path = publication.staged / "study.toml"
        study_path.write_bytes(manifest)
        (publication.staged / "circuit.cir").write_bytes(circuit)
        graph = Resolver(()).source_graph(portable=True)
        study = _resolve_circuit_study(study_path, graph)
        expected = _circuit_semantic(study)
        plan = plan_deck(study)
        graph.snapshot().verify()

        def verify(staged: Path) -> None:
            independent = Resolver(()).source_graph(portable=True)
            if independent.read_bytes(staged / "study.toml") != manifest:
                raise PlainEDAError(
                    "CANDIDATE_CHANGED", "The staged manifest differs from recovery."
                )
            observed = _resolve_circuit_study(staged / "study.toml", independent)
            if (
                observed.document != study.document
                or observed.raw_circuit != circuit
                or _circuit_semantic(observed) != expected
                or plan_deck(observed) != plan
            ):
                raise PlainEDAError("CANDIDATE_CHANGED", "The staged study differs from recovery.")
            independent.snapshot().verify()

        publication.commit(verify)
    path = destination / "study.toml"
    return Result(path, table(freeze({"path": str(path.resolve()), "verified": True})))


def build(request: BuildRequest, context: Context, loaded: Loaded) -> Result:
    """Publish only a passive circuit-transient deck from the captured source graph."""
    if loaded.document.get("kind") != "circuit-transient":
        raise PlainEDAError("OPERATION_UNSUPPORTED", "Analysis does not support build.", "analysis")
    if request.output is None:
        raise PlainEDAError("DESTINATION_REQUIRED", "Select --output FILE.cir.")
    if loaded.path is None or loaded.graph is None:
        raise PlainEDAError("MISSING_SOURCE_CONTEXT", "Build requires a resolved source closure.")
    loaded.snapshot.verify()
    study = _resolve_circuit_study(loaded.path, loaded.graph)
    snapshot = loaded.graph.snapshot()
    destination = request.output
    if any(item.path.is_relative_to(destination.resolve()) for item in snapshot.inputs):
        raise PlainEDAError("INPUT_OUTPUT_OVERLAP", "The output overlaps a declared source input.")
    plan = plan_deck(study)
    expected = _circuit_semantic(study)
    with Publication(
        destination,
        context.state(destination),
        replace=request.replace,
        inputs=snapshot.publication_inputs,
        input_guard=snapshot.verify_bindings,
    ) as publication:
        publication.staged.write_bytes(plan.deck)

        def verify(staged: Path) -> None:
            raw = staged.read_bytes()
            manifest, circuit = recover_deck(raw, staged)
            observed_root = publication.directory / "observed"
            observed_root.mkdir()
            observed_path = observed_root / "study.toml"
            observed_path.write_bytes(manifest)
            (observed_root / "circuit.cir").write_bytes(circuit)
            independent = Resolver(()).source_graph(portable=True)
            observed = _resolve_circuit_study(observed_path, independent)
            if (
                raw != plan.deck
                or circuit != study.raw_circuit
                or _circuit_semantic(observed) != expected
                or plan_deck(observed).deck != raw
            ):
                raise PlainEDAError("CANDIDATE_CHANGED", "The staged deck differs from its study.")
            independent.snapshot().verify()

        publication.commit(verify)
    return Result(
        destination, table(freeze({"path": str(destination.resolve()), "verified": True}))
    )


def provenance(value: Loaded, path: tuple[str, ...]) -> tuple[Provenance, ...]:
    """Explain expanded sink members through the study and Board source owners."""
    if value.graph is None or value.path is None:
        raise PlainEDAError("MISSING_SOURCE_CONTEXT", "Explanation requires a source closure.")
    graph, owner = value.graph, value.path
    if value.document.get("schema") == port_geometry.SCHEMA:
        return explain(graph, value.document, path, owner)
    study = resolve_study(owner, graph)
    if (
        isinstance(study, BoardDcDropStudy)
        and len(path) >= 3
        and path[:2] == ("source", "sense")
        and path[2] in {"positive", "negative"}
    ):
        target = ("source", "sense", path[2]) if study.sense is not None else ("source", path[2])
        return explain(graph, graph.document(owner), target, owner)
    if isinstance(study, BoardDcDropStudy) and len(path) >= 3 and path[0] == "materials":
        name, _ = field_part(path[1])
        binding = next(
            (item for item in study.material_bindings if item.board_material == name), None
        )
        if binding is not None and path[2].startswith("evaluations["):
            return metal_characterization.provenance(binding, study.path, graph)
    if isinstance(study, EmLumpedPortsStudy):
        return em_ports.provenance(study, graph, path)
    if (
        isinstance(study, BoardDcDropStudy)
        and study.occurrence
        and len(path) >= 2
        and path[0] == "sink"
        and path[1] in {"positive", "negative"}
        and not isinstance(study.sink, GroupedSink)
    ):
        contact = study.sink[0 if path[1] == "positive" else 1]
        return (
            *explain(graph, graph.document(owner), ("sink", "occurrence"), owner),
            *explain(graph, graph.document(owner), ("sink", path[1]), owner),
            *contact.origins,
        )
    if isinstance(study, ThermalPowerMapStudy) and len(path) >= 2 and path[0] == "power_map":
        map_path = study.power_map.path

        def authored(field: str, location: Path) -> Provenance:
            return Provenance(
                "shared-ref" if location == map_path else "inline", str(location), (field,)
            )

        def map_field(field: str) -> tuple[Provenance, ...]:
            return explain(graph, graph.document(map_path), field_path(field), map_path)

        def study_field(field: str) -> tuple[Provenance, ...]:
            return explain(graph, graph.document(owner), field_path(field), owner)

        def board_field(field: str) -> tuple[Provenance, ...]:
            return explain(
                graph,
                graph.document(study.board_path),
                field_path(field),
                study.board_path,
            )

        def block_fields(block: PowerBlock, *fields: str) -> list[Provenance]:
            selector = f"blocks[name={canonical_json(block.name)}]"
            return [authored(f"{selector}.{field}", map_path) for field in fields]

        def all_block_fields(*fields: str) -> list[Provenance]:
            return [
                origin
                for block in study.power_map.blocks
                for origin in block_fields(block, *fields)
            ]

        def selected_placement(field: str) -> tuple[Provenance, ...]:
            return board_field(
                f"placement.components[refdes={canonical_json(study.component)}].{field}"
            )

        def unique(origins: list[Provenance]) -> tuple[Provenance, ...]:
            return tuple(dict.fromkeys(origins))

        if path[1].startswith("blocks[") and len(path) >= 3:
            _, identity = field_part(path[1])
            key, explicit, selected = selector_parts(identity)
            target = next(
                (
                    block
                    for block in study.power_map.blocks
                    if (not explicit or key == "name") and block.name == selected
                ),
                None,
            )
            if target is None:
                raise PlainEDAError(
                    "FIELD_NOT_FOUND", "Resolved field does not exist.", ".".join(path)
                )
            field = path[-1]
            if field == "power":
                origins = [*block_fields(target, "power"), authored("power_unit", map_path)]
            elif field in {"center", "corners"}:
                origins = [
                    *block_fields(target, "origin", "size"),
                    authored("length_unit", map_path),
                    *study_field("power_map.component"),
                    *board_field("units"),
                    *selected_placement("at"),
                    *selected_placement("side"),
                    *selected_placement("rotation"),
                ]
            elif field == "area":
                origins = [*block_fields(target, "size"), authored("length_unit", map_path)]
            elif field == "density":
                origins = [
                    *block_fields(target, "power", "size"),
                    authored("power_unit", map_path),
                    authored("length_unit", map_path),
                ]
            else:
                origins = block_fields(target, field)
            return unique(origins)

        field = path[1]
        if field == "component":
            return study_field("power_map.component")
        if field == "footprint":
            return unique([*map_field("footprint"), *selected_placement("footprint")])
        if field == "side":
            return selected_placement("side")
        if field in {"length_unit", "area_unit"}:
            return (authored("length_unit", map_path),)
        if field in {"power_unit", "density_unit"}:
            return (authored("power_unit", map_path),)
        if field == "frame":
            return (authored("frame", map_path),)
        if field == "source":
            return study_field("power_map.ref")
        if field == "total_power":
            return unique([*all_block_fields("power"), authored("power_unit", map_path)])
        if field in {"peak_density", "peak_blocks"}:
            return unique(
                [
                    *all_block_fields("power", "size"),
                    authored("power_unit", map_path),
                    authored("length_unit", map_path),
                ]
            )
        return explain(graph, graph.document(owner), path, owner)
    if (
        path == ("sink", "current")
        and isinstance(study, BoardDcDropStudy)
        and isinstance(study.sink, GroupedSink)
        and study.sink.distribution == "specified-current-per-pin"
    ):
        return tuple(
            dict.fromkeys(
                origin
                for side in ("positive", "negative")
                for index, _ in enumerate(
                    sequence(table(study.document.require("sink")).require(side))
                )
                for origin in explain(
                    graph,
                    graph.document(owner),
                    ("sink", f"{side}[index={index}]", "current"),
                    owner,
                )
            )
        )
    if (
        len(path) >= 2
        and path[:2] == ("sink", "resolved")
        and isinstance(study, BoardDcDropStudy)
        and isinstance(study.sink, GroupedSink)
    ):
        sides = ("positive", "negative")
        if len(path) > 2:
            sides = tuple(side for side in sides if path[2].startswith(side))
        origins: list[Provenance] = []
        for side in sides:
            for field in (side, "component", "distribution", "current"):
                if table(study.document.require("sink")).get(field) is not None:
                    origins.extend(explain(graph, graph.document(owner), ("sink", field), owner))
            contacts = study.sink.positive if side == "positive" else study.sink.negative
            if study.sink.distribution == "specified-current-per-pin":
                selected_contacts = contacts
                if len(path) > 2:
                    _, identity = field_part(path[2])
                    if identity:
                        key, _, selected = selector_parts(identity)
                        selected_contacts = tuple(
                            contact
                            for index, contact in enumerate(contacts)
                            if (key == "index" and str(index) == selected)
                            or (key == "pin" and contact.pin == selected)
                        )
                selected_pins = {contact.pin for contact in selected_contacts}
                for index, record in enumerate(
                    sequence(table(study.document.require("sink")).require(side))
                ):
                    if table(record).require("pin") in selected_pins:
                        for field in ("pin", "current"):
                            origins.extend(
                                explain(
                                    graph,
                                    graph.document(owner),
                                    ("sink", f"{side}[index={index}]", field),
                                    owner,
                                )
                            )
            origins.extend(
                explain(
                    graph,
                    graph.document(study.board_path),
                    ("logical", f"nets[name={contacts[0].net}]", "pins"),
                    study.board_path,
                )
            )
        return tuple(dict.fromkeys(origins))
    return explain(graph, graph.document(owner), path, owner)


def summary(value: Loaded) -> tuple[tuple[str, str], ...]:
    document = value.display
    if document.get("schema") == port_geometry.SCHEMA:
        return (
            ("Kind", "port-geometry"),
            ("Length unit", str(document.require("length_unit"))),
            ("Conductors", ", ".join(k for k, _ in table(document.require("conductors")).entries)),
            ("Sheets", ", ".join(k for k, _ in table(document.require("sheets")).entries)),
        )
    if document.get("kind") == "em-lumped-ports":
        return (
            ("Kind", "em-lumped-ports"),
            ("Geometry source", str(document.require("geometry_source"))),
            *(
                (str(port.require("name")), canonical_json(port))
                for port in map(table, sequence(document.require("ports")))
            ),
            ("Readiness", "blocked; native execution unqualified; network output unavailable"),
        )
    if document.get("kind") != "circuit-transient":
        rows = [
            ("Kind", str(document.get("kind", "dielectric-characterization"))),
            ("Source", str(document.get("board", document.get("material", "")))),
        ]

        def quantity(value: Value) -> str:
            item = table(value)
            return f"{item.require('value')} {item.require('unit')}"

        def pair(value: Value) -> str:
            item = table(value)
            positive, negative = table(item.require("positive")), table(item.require("negative"))
            detail = f"{positive.require('contact')} (+), {negative.require('contact')} (-)"
            if item.get("occurrence") is not None:
                detail += " at " + " / ".join(str(p) for p in sequence(item.require("occurrence")))
                detail += (
                    f" ({positive.require('logical_pin')} +, {negative.require('logical_pin')} -)"
                )
            return detail

        if document.get("kind") == "thermal-power-map":
            power_map = table(document.require("power_map"))
            rows.extend(
                (
                    ("Board source", str(document.require("board_source"))),
                    ("Component", str(power_map.require("component"))),
                    ("Total power", f"{power_map.require('total_power')} W"),
                    (
                        "Peak density",
                        f"{power_map.require('peak_density')} W/mm2",
                    ),
                    (
                        "Peak blocks",
                        ", ".join(str(item) for item in sequence(power_map.require("peak_blocks"))),
                    ),
                )
            )
            for raw in sequence(power_map.require("blocks")):
                block = table(raw)
                rows.append(
                    (
                        "Power block",
                        f"{block.require('name')}: {block.require('power')} W, "
                        f"{block.require('density')} W/mm2 at {block.require('center')}",
                    )
                )
        if document.get("kind") in {"board-dc-drop", "board-network"}:
            rows.append(("Board source", str(document.require("board_source"))))
            rows.append(("Temperature", quantity(document.require("temperature"))))
            continuity = table(document.require("continuity"))
            rows.append(("Physical continuity", str(continuity.require("status"))))
        if document.get("kind") == "board-dc-drop":
            source = table(document.require("source"))
            sense = table(source.require("sense"))
            rows.append(
                ("Sense", pair(sense) + ", setpoint " + quantity(source.require("voltage")))
            )
            dc_continuity = table(document.require("continuity"))
            for key in ("supply_path", "return_path"):
                path = dc_continuity.get(key)
                if isinstance(path, Table):
                    names = " -> ".join(str(item) for item in sequence(path.require("contacts")))
                    detail = f"{path.require('net')}: {names}, {path.require('status')}"
                    if path.get("reason") is not None:
                        detail += f" ({path.require('reason')})"
                    rows.append((key.replace("_", " ").capitalize(), detail))
            for name, raw in table(document.get("materials", Table(()))).entries:
                binding = table(raw)
                detail = str(binding.require("material"))
                for evaluation in sequence(binding.require("evaluations")):
                    detail += "; " + quantity(table(evaluation).require("conductivity"))
                rows.append(("Material " + name, detail))
            for label, field, setting in (
                ("Force", "source", "voltage"),
                ("Load", "sink", "current"),
            ):
                item = table(document.require(field))
                if field == "sink" and item.get("resolved") is not None:
                    rows.append(
                        (
                            "Load " + str(item.require("component")),
                            quantity(item.require("current"))
                            + ", "
                            + str(item.require("distribution")),
                        )
                    )
                    resolved = table(item.require("resolved"))
                    for side in ("positive", "negative"):
                        contacts = tuple(table(row) for row in sequence(resolved.require(side)))
                        if item.require("distribution") == "specified-current-per-pin":
                            for contact in contacts:
                                rows.append(
                                    (
                                        side.capitalize() + " · " + str(contact.require("net")),
                                        str(contact.require("component"))
                                        + "."
                                        + str(contact.require("pin"))
                                        + "; "
                                        + quantity(contact.require("requested_current")),
                                    )
                                )
                            continue
                        names = ", ".join(
                            str(row.require("component")) + "." + str(row.require("pin"))
                            for row in contacts
                        )
                        constraint = (
                            quantity(item.require("current"))
                            + f" / {len(contacts)} at each "
                            + ("into sink" if side == "positive" else "out of sink")
                            if item.require("distribution") == "equal-current-per-pin"
                            else "common potential; individual currents unavailable"
                        )
                        rows.append(
                            (
                                side.capitalize() + " · " + str(contacts[0].require("net")),
                                names + "; " + constraint,
                            )
                        )
                        selector = item.get(side)
                        if isinstance(selector, Table) and selector.get("exclude"):
                            excluded = ", ".join(
                                str(item.require("component")) + "." + str(pin)
                                for pin in sequence(selector.require("exclude"))
                            )
                            rows.append(
                                ("Excluded", excluded + " on " + str(selector.require("net")))
                            )
                else:
                    detail = pair(item)
                    if field == "sink":
                        detail += ", " + quantity(item.require(setting))
                    rows.append((label, detail))
        elif document.get("kind") == "board-network":
            network_continuity = table(document.require("continuity"))
            for raw in sequence(document.require("ports")):
                port = table(raw)
                rows.append(
                    (
                        str(port.require("name")),
                        pair(port) + ", " + quantity(port.require("reference_impedance")),
                    )
                )
            sweep = table(document.require("sweep"))
            rows.append(
                (
                    "Sweep",
                    quantity(sweep.require("start"))
                    + " to "
                    + quantity(sweep.require("stop"))
                    + ", "
                    + str(sweep.require("sampling")),
                )
            )
            for name, binding in table(document.require("materials")).entries:
                rows.append(("Material " + name, str(table(binding).require("source"))))
            rows.append(("Output", str(table(document.require("output")).require("status"))))
            return_path_value = network_continuity.get("return_path")
            if isinstance(return_path_value, Table):
                return_path = return_path_value
                contacts = tuple(
                    str(contact) for contact in sequence(return_path.require("contacts"))
                )
                status = str(return_path.require("status"))
                detail = status
                if status == "connected":
                    path_owners = tuple(
                        str(owner) for owner in sequence(return_path.require("path"))
                    )
                    detail += ": " + " → ".join(path_owners)
                elif return_path.get("reason") is not None:
                    detail += " (" + str(return_path.require("reason")) + ")"
                terminal_value = return_path.get("terminals")
                contact_details: list[str] = []
                if terminal_value is not None:
                    for raw_terminal in sequence(terminal_value):
                        terminal = table(raw_terminal)
                        contact = str(terminal.require("contact"))
                        top_vias = tuple(
                            str(owner) for owner in sequence(terminal.require("top_vias"))
                        )
                        landings = tuple(
                            table(raw_landing)
                            for raw_landing in sequence(terminal.require("landings"))
                        )
                        if top_vias:
                            contact_details.append(contact + " TOP via " + ", ".join(top_vias))
                        for landing in landings:
                            contact_details.append(
                                contact
                                + " "
                                + str(landing.require("layer"))
                                + " "
                                + str(landing.require("shape"))
                            )
                suffix = "; terminal contact: " + "; ".join(contact_details)
                if not contact_details:
                    fields = return_path.get("fields")
                    if fields is not None:
                        suffix += "; unresolved: " + ", ".join(
                            str(field) for field in sequence(fields)
                        )
                rows.append(
                    (
                        "Return path",
                        str(return_path.require("net"))
                        + " from "
                        + contacts[0]
                        + " to "
                        + contacts[-1]
                        + " "
                        + detail
                        + suffix,
                    )
                )
            projection_value = document.get("return_projection")
            if isinstance(projection_value, Table):
                projection = projection_value
                if projection.get("status") != "described":
                    rows.append(
                        (
                            "Return projection",
                            "Unavailable: "
                            + str(projection.require("reason"))
                            + " at "
                            + str(projection.require("field")),
                        )
                    )
                else:
                    ports = tuple(table(raw) for raw in sequence(document.require("ports")))
                    first_positive = table(ports[0].require("positive"))
                    last_positive = table(ports[-1].require("positive"))
                    rows.append(
                        (
                            "Return projection",
                            str(projection.require("signal_net"))
                            + "/"
                            + str(projection.require("signal_layer"))
                            + " from "
                            + str(first_positive.require("contact"))
                            + " to "
                            + str(last_positive.require("contact"))
                            + "; return "
                            + str(projection.require("return_net"))
                            + "/"
                            + str(projection.require("return_layer"))
                            + "; drawn width "
                            + str(projection.require("width"))
                            + " "
                            + str(projection.require("unit")),
                        )
                    )
                    lengths = table(projection.require("lengths"))
                    rows.append(
                        (
                            "Return coverage",
                            ", ".join(
                                str(lengths.require(state))
                                + " "
                                + str(projection.require("unit"))
                                + " "
                                + label
                                for state, label in (
                                    ("covered", "covered"),
                                    ("opening", "opening"),
                                    ("layer-absent", "layer absent"),
                                    ("uncovered", "uncovered"),
                                )
                            ),
                        )
                    )
                    for raw_interval in sequence(projection.require("intervals")):
                        interval = table(raw_interval)
                        state = str(interval.require("state"))
                        if state == "covered":
                            continue
                        start_point = sequence(interval.require("from"))
                        end_point = sequence(interval.require("to"))
                        cause = "no declared same-net copper"
                        openings = tuple(
                            str(item) for item in sequence(interval.require("openings"))
                        )
                        if state == "opening":
                            cause = "opening " + ", ".join(openings)
                        elif state == "layer-absent":
                            zone = interval.get("zone")
                            cause = (
                                str(projection.require("return_layer"))
                                + " absent from "
                                + str(interval.require("stackup"))
                                + (" zone " + str(zone) if zone is not None else " stackup")
                            )
                        rows.append(
                            (
                                "Return gap",
                                "from "
                                + str(start_point[0])
                                + " to "
                                + str(end_point[0])
                                + " "
                                + str(projection.require("unit"))
                                + ": "
                                + cause,
                            )
                        )
                    for raw_scope in sequence(projection.require("width_scopes")):
                        scope = table(raw_scope)
                        start_point = sequence(scope.require("from"))
                        end_point = sequence(scope.require("to"))
                        owners: list[str] = []
                        for raw_rule in sequence(scope.require("rules")):
                            rule = table(raw_rule)
                            owners.append(
                                str(rule.require("region"))
                                + "/"
                                + str(rule.require("class"))
                                + "/"
                                + str(rule.require("cset"))
                                + " min "
                                + str(rule.require("width_min"))
                                + " "
                                + str(projection.require("unit"))
                                + (" (below)" if rule.require("below_minimum") else "")
                            )
                        rows.append(
                            (
                                "Width scope",
                                str(start_point[0])
                                + " to "
                                + str(end_point[0])
                                + " "
                                + str(projection.require("unit"))
                                + ": "
                                + "; ".join(owners)
                                + "; precedence "
                                + str(scope.require("precedence")),
                            )
                        )
        readiness = document.get("readiness")
        if isinstance(readiness, Table):
            rows.append(("Readiness", str(readiness.require("status"))))
            for raw in sequence(readiness.require("issues")):
                item = table(raw)
                rows.append(
                    (
                        "Cannot run",
                        str(item.require("code"))
                        + ": "
                        + str(item.require("message"))
                        + " "
                        + str(item.require("remedy")),
                    )
                )
        return tuple(rows)
    circuit = table(document.require("circuit_semantics"))
    resistor = table(circuit.require("resistor"))
    capacitor = table(circuit.require("capacitor"))
    readiness = table(document.require("readiness"))
    return (
        ("Kind", "circuit-transient"),
        ("Circuit", str(document.require("circuit"))),
        ("Resistor", f"{resistor.require('name')} = {resistor.require('resistance')}"),
        ("Capacitor", f"{capacitor.require('name')} = {capacitor.require('capacitance')}"),
        ("Native execution", str(readiness.require("status"))),
    )


def descriptors() -> tuple[Descriptor, ...]:
    from plaineda.analysis.reference import provide

    return (
        Descriptor(
            "analysis",
            "analysis",
            (
                SourceType(SCHEMA),
                SourceType("plaineda/dielectric-characterization/1"),
                SourceType(port_geometry.SCHEMA),
            ),
            load,
            build=build,
            extract=extract,
            native_inputs=(".cir",),
            native_outputs=(".cir",),
            manifests=("study.toml",),
            summary=summary,
            provenance=provenance,
            reference=provide,
        ),
    )
