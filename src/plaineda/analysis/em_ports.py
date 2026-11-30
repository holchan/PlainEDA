"""Offline rectangular lumped-port selection, signed lines and authored provenance."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from math import prod
from pathlib import Path

from plaineda.analysis import port_geometry
from plaineda.analysis.port_geometry import (
    LENGTH,
    SCHEMA,
    XYZ,
    Box,
    PortGeometry,
    array,
    fail,
    parse,
    record,
    triple,
)
from plaineda.core.composition import field_part, field_path, lookup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, format_key, format_string, freeze, table
from plaineda.core.provenance import Provenance, explain
from plaineda.core.source_graph import Ref, SourceGraph
from plaineda.core.values import decimal_from_fraction


@dataclass(frozen=True)
class LumpedPort:
    """One selected physical surface and its signed reference-to-positive line."""

    name: str
    sheet: str
    face_index: int
    face: Box
    positive: str
    reference: str
    impedance: Decimal
    start: XYZ
    end: XYZ


@dataclass(frozen=True)
class EmLumpedPortsStudy:
    """A guarded source study with no qualified execution or network output."""

    path: Path
    document: Table
    geometry: PortGeometry
    ports: tuple[LumpedPort, ...]


def _pick(value: Value, location: str) -> Fraction:
    if not isinstance(value, str):
        fail("UNIT_REQUIRED", location)
    match = re.fullmatch(
        r"([+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?) +([A-Za-z]+)", value
    )
    if match is None:
        fail("INVALID_QUANTITY", location)
    unit = match[2]
    if unit not in LENGTH:
        fail(
            "UNIT_DIMENSION_MISMATCH"
            if unit in ("ohm", "kohm", "s", "V", "A", "Hz")
            else "UNKNOWN_UNIT",
            location,
        )
    number = Decimal(match[1])
    if len(number.as_tuple().digits) > 128 or abs(number.adjusted()) > 100:
        fail("QUANTITY_OUT_OF_RANGE", location)
    return Fraction(number) * LENGTH[unit]


def _terminal(face: Box, metal: Box, location: str, owner: str) -> tuple[int, XYZ]:
    contact = face.intersection(metal)
    if contact is not None and len(contact.axes) == 1:
        along = contact.axes[0]
        across = next(i for i in face.axes if i != along)
        if (
            contact.low[along] == face.low[along]
            and contact.high[along] == face.high[along]
            and contact.low[across] in (face.low[across], face.high[across])
        ):
            return along, tuple((a + b) / 2 for a, b in zip(contact.low, contact.high, strict=True))
    fail("PORT_EDGE_CONTACT_REQUIRED", location, owner)


def resolve(
    path: Path, graph: SourceGraph, parse_impedance: Callable[[Value, Path, str], Decimal]
) -> EmLumpedPortsStudy:
    """Resolve all ports from the same captured study and geometry closure."""
    source = graph.resolve_table(path, expected_schema="plaineda/analysis/1", allow_compose=False)
    path = graph.owner(source, path)
    record(source, ("schema", "kind", "geometry", "ports"), str(path) + ":")
    binding = record(source.get("geometry"), ("ref",), f"{path}:geometry")
    locator = binding.get("ref")
    if not isinstance(locator, str):
        fail("EXPECTED_TEXT", f"{path}:geometry.ref")
    try:
        geometry_path = graph.locator(locator, path)
        raw = graph.resolve_table(
            Ref(locator), owner=path, expected_schema=SCHEMA, allow_compose=False
        )
    except PlainEDAError as exc:
        raise PlainEDAError(
            exc.diagnostic.code,
            exc.diagnostic.message,
            f"{path}:geometry.ref",
            "Use a portable existing port-geometry Ref. " + exc.diagnostic.remedy,
        ) from exc
    geometry_path = graph.owner(raw, geometry_path)
    geometry = parse(raw, geometry_path)
    sheets, metals = dict(geometry.sheets), dict(geometry.conductors)
    ports: list[LumpedPort] = []
    rows = array(source.get("ports"), f"{path}:ports")
    if not rows:
        fail("PORT_REQUIRED", f"{path}:ports")
    for i, value in enumerate(rows):
        loc = f"{path}:ports[{i}]"
        row = record(
            value, ("name", "surface", "positive", "reference", "reference_impedance"), loc
        )
        name = row.get("name")
        if not isinstance(name, str):
            fail("EXPECTED_TEXT", loc + ".name")
        if not name.strip() or any(p.name.casefold() == name.casefold() for p in ports):
            fail("PORT_NAME_DUPLICATE", loc + ".name")
        surface = record(row.get("surface"), ("sheet", "at"), loc + ".surface")
        sheet = surface.get("sheet")
        if not isinstance(sheet, str) or sheet not in sheets:
            fail("SHEET_NOT_FOUND", loc + ".surface.sheet")
        point = tuple(
            _pick(v, f"{loc}.surface.at[{j}]")
            for j, v in enumerate(triple(surface.get("at"), loc + ".surface.at"))
        )
        hits = [(j, face) for j, face in enumerate(sheets[sheet]) if face.contains(point)]
        if not hits:
            fail("PORT_SURFACE_NOT_FOUND", loc + ".surface.at")
        if len(hits) > 1:
            fail(
                "PORT_SURFACE_AMBIGUOUS",
                loc + ".surface.at",
                *(f"{geometry_path}:sheets.{format_key(sheet)}.faces[{j}]" for j, _ in hits),
            )
        face_index, face = hits[0]
        if any(point[j] in (face.low[j], face.high[j]) for j in face.axes):
            fail("PORT_SURFACE_BOUNDARY", loc + ".surface.at")
        positive, reference = row.get("positive"), row.get("reference")
        for role, conductor in (("positive", positive), ("reference", reference)):
            if not isinstance(conductor, str) or conductor not in metals:
                fail("CONDUCTOR_NOT_FOUND", loc + "." + role)
        if not isinstance(positive, str) or not isinstance(reference, str):
            fail("EXPECTED_TEXT", loc)
        if positive == reference:
            fail("PORT_CONDUCTORS_COINCIDENT", loc + ".reference")
        pos_axis, end = _terminal(
            face,
            metals[positive],
            loc + ".positive",
            f"{geometry_path}:conductors.{format_key(positive)}",
        )
        ref_axis, start = _terminal(
            face,
            metals[reference],
            loc + ".reference",
            f"{geometry_path}:conductors.{format_key(reference)}",
        )
        if pos_axis != ref_axis or start == end:
            fail("PORT_EDGES_NOT_OPPOSITE", loc + ".reference")
        for conductor, metal in geometry.conductors:
            if conductor not in (positive, reference) and face.intersection(metal) is not None:
                fail(
                    "PORT_FOREIGN_METAL",
                    loc + ".surface",
                    f"{geometry_path}:conductors.{format_key(conductor)}",
                )
        for previous in ports:
            if face.intersection(previous.face) is not None:
                fail("PORT_SURFACES_TOUCH", loc + ".surface", previous.name)
        impedance = parse_impedance(
            row.require("reference_impedance"),
            path,
            f"ports[{i}].reference_impedance",
        )
        if impedance <= 0:
            fail("REFERENCE_IMPEDANCE_NOT_POSITIVE", loc + ".reference_impedance")
        ports.append(
            LumpedPort(name, sheet, face_index, face, positive, reference, impedance, start, end)
        )
    return EmLumpedPortsStudy(path, source, geometry, tuple(ports))


def port_document(port: LumpedPort) -> Table:
    """Expose physical port meaning independently of row ordering and source spelling."""
    face = port.face
    return table(
        freeze(
            {
                "name": port.name,
                "positive": port.positive,
                "reference": port.reference,
                "reference_impedance": {"value": port.impedance, "unit": "ohm"},
                "surface": {
                    "sheet": port.sheet,
                    "min_mm": tuple(map(decimal_from_fraction, face.low)),
                    "max_mm": tuple(map(decimal_from_fraction, face.high)),
                    "area_mm2": decimal_from_fraction(
                        Fraction(prod(face.high[i] - face.low[i] for i in face.axes))
                    ),
                },
                "line": {
                    "from_mm": tuple(map(decimal_from_fraction, port.start)),
                    "to_mm": tuple(map(decimal_from_fraction, port.end)),
                },
            }
        )
    )


def _port_facts(study: EmLumpedPortsStudy) -> Table:
    return table(
        freeze(
            {
                "schema": "plaineda/analysis/1",
                "kind": "em-lumped-ports",
                "ports": tuple(port_document(p) for p in study.ports),
            }
        )
    )


def semantic(study: EmLumpedPortsStudy) -> Table:
    """Return ordered port facts and the complete normalized study geometry."""
    return _port_facts(study).with_field("geometry", port_geometry.document(study.geometry))


def inspection(study: EmLumpedPortsStudy) -> Table:
    """Publish selected port facts without expanding the study's full geometry."""
    return (
        _port_facts(study)
        .with_field("geometry_source", str(study.geometry.path))
        .with_field(
            "output",
            freeze({"status": "unavailable", "port_order": tuple(p.name for p in study.ports)}),
        )
        .with_field(
            "readiness",
            freeze(
                {
                    "status": "blocked",
                    "issues": (
                        {
                            "code": "NATIVE_EXECUTION_UNQUALIFIED",
                            "location": f"{study.path}:kind",
                            "message": "No native lumped-port execution is qualified.",
                            "remedy": "Qualify an independent native reopen and saved "
                            "network result before execution.",
                        },
                    ),
                }
            ),
        )
    )


def provenance(
    study: EmLumpedPortsStudy, owner: Path, graph: SourceGraph, path: tuple[str, ...]
) -> tuple[Provenance, ...]:
    """Trace a resolved port line to the currently selected authored face and contacts."""
    if not path:
        return explain(graph, graph.document(owner), path, owner)
    if len(path) < 2:
        return explain(graph, graph.document(owner), path, owner)
    field, field_selector = field_part(path[1])
    if field not in ("line", "surface") or field_selector:
        return explain(graph, graph.document(owner), path, owner)
    name, selector = field_part(path[0])
    if name != "ports" or not selector:
        return explain(graph, graph.document(owner), path, owner)
    selected = lookup(inspection(study), path[:1])
    matched = next(
        ((i, p) for i, p in enumerate(study.ports) if port_document(p) == selected), None
    )
    if matched is None:
        raise PlainEDAError("FIELD_NOT_FOUND", "Resolved field does not exist.", ".".join(path))
    index, port = matched
    prefix = f"ports[index={index}]"
    fields = [f"{prefix}.surface.sheet", f"{prefix}.surface.at"]
    declaration = explain(graph, graph.document(owner), (), owner)[-1]
    result = [
        Provenance(
            declaration.category, declaration.source, (*declaration.field, "geometry", "ref")
        ),
        *(
            origin
            for field in fields
            for origin in explain(graph, graph.document(owner), field_path(field), owner)
        ),
    ]
    geometry_fields = [
        "length_unit",
        *(
            f"sheets.{format_string(port.sheet)}.faces[index={port.face_index}].{k}"
            for k in ("min", "max")
        ),
    ]
    result.extend(
        Provenance("shared-ref", str(study.geometry.path), field_path(field))
        for field in geometry_fields
    )
    if field == "line":
        endpoint, endpoint_selector = field_part(path[2]) if len(path) > 2 else ("", "")
        for field, role, conductor in (
            ("from_mm", "reference", port.reference),
            ("to_mm", "positive", port.positive),
        ):
            if endpoint_selector or (endpoint and endpoint != field):
                continue
            result.extend(explain(graph, graph.document(owner), (prefix, role), owner))
            result.extend(
                Provenance(
                    "shared-ref",
                    str(study.geometry.path),
                    field_path(f"conductors.{format_string(conductor)}.{k}"),
                )
                for k in ("min", "max")
            )
    return tuple(result)
