"""Recursive Board source reference from immutable model annotations and codec projections."""

from dataclasses import replace

from plaineda.board import model as m
from plaineda.board._codec import hints
from plaineda.board.contracts import CONTRACTS
from plaineda.board.source import blank, section_schema
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, freeze, sequence, table, text
from plaineda.core.geometry import Arc, Circle, Line, Path
from plaineda.core.source_reference import Field, ReferenceRequest
from plaineda.core.type_reference import TypeGraph, node, reference
from plaineda.core.values import EntityId


def type_graph() -> TypeGraph:
    aliases: dict[type, str] = {kind: section_schema(name) for name, kind in m.SECTIONS.items()}
    aliases.update(
        {
            m.Board: m.SCHEMA,
            m.ModuleDefinition: section_schema("module"),
            m.ViaStructureDefinition: section_schema("via-structure"),
        }
    )
    aliases.update({m.Bus: "BoardBus", m.PinOverride: "BoardPinOverride"})
    graph = TypeGraph(CONTRACTS, aliases)
    graph.special[EntityId] = node("string")
    graph.special[Path] = reference("Geometry")
    graph.special[Circle] = reference("Geometry")
    graph.special[Line] = reference("RouteEdge")
    graph.special[Arc] = reference("RouteEdge")
    graph.special[m.RouteSegment] = reference("RouteEdge")
    graph.record(
        "Geometry",
        (
            Field("type", "string", True, structure=node("string", choices=("path", "circle"))),
            Field("start", "point"),
            Field("segments", "array", items="GeometryEdge"),
            Field("closed", "boolean", default=False),
            Field("center", "point"),
            Field("radius", "decimal"),
        ),
        validation="Paths use Core strict connected geometry; areas require closed contours.",
    )
    graph.record(
        "GeometryEdge",
        (
            Field(
                "kind", "string", True, structure=node("string", choices=("line", "arc", "cubic"))
            ),
            Field("to", "point", True),
            Field("center", "point"),
            Field("clockwise", "boolean"),
            Field("control1", "point"),
            Field("control2", "point"),
        ),
    )
    graph.record(
        "RouteEdge",
        (
            Field("kind", "string", True, structure=node("string", choices=("line", "arc"))),
            Field("to", "point", True),
            Field("center", "point"),
            Field("clockwise", "boolean"),
            Field("width", "decimal"),
            Field("taper", "table", items="Taper"),
            Field("static_fillet", "table", items="StaticFillet"),
            Field("route_tab", "table", items="RouteTab"),
            Field("fixed", "boolean", default=False),
        ),
    )
    graph.record(
        "Attachment",
        (
            Field("name", "string", True),
            Field("media_type", "string", True),
            Field("file", "string", relationships=("file",)),
            Field("ref", "string", relationships=("ref",)),
        ),
        validation="Exactly one declared file/ref asset. Payload bytes enter the guarded snapshot.",
    )
    # Shared Footprint and padstack codecs own their fields; the Board never
    # introspects runtime paths/snapshots into a shadow definition schema.
    graph.record("plaineda/footprint/1", (), external_reference="reference/source-format.adoc")
    graph.record(
        "plaineda/footprint-padstack/1", (), external_reference="reference/source-format.adoc"
    )
    graph.model(m.Taper)
    graph.model(m.StaticFillet)
    graph.model(m.RouteTab)
    for contract in CONTRACTS:
        selected = next(
            (kind for kind, schema in aliases.items() if schema == contract.schema), None
        )
        if selected is None or selected is m.Board:
            continue
        annotations = hints(selected)
        members: list[Field] = []
        for member in contract.fields:
            if member.name == "schema":
                members.append(member)
                continue
            members.append(
                Field(
                    member.name,
                    member.kind,
                    member.required,
                    member.default,
                    member.policy,
                    structure=graph.annotation(annotations[member.name]),
                    key=member.key,
                )
            )
        # TypeGraph.export registers contracts last, so replace their default
        # descriptors with fully projected structures through immutable contracts.
        index = graph.contracts.index(contract)
        graph.contracts = (
            *graph.contracts[:index],
            replace(contract, fields=tuple(members)),
            *graph.contracts[index + 1 :],
        )
    graph.omitted["Route"] = frozenset({"segments"})
    graph.overrides["Route", "segments"] = Field("segments", "array", True, items="RouteEdge")
    graph.model(m.Route)
    # Source chain carries one start and endpoint-only edges, never per-edge DBIDs.
    graph.record(
        "Route",
        (
            Field("net", "string", True),
            Field("layer", "string", True),
            Field("width", "decimal", True),
            Field("start", "point", True),
            Field("segments", "array", True, items="RouteEdge"),
            Field("start_pin", "string", default=""),
            Field("end_pin", "string", default=""),
            Field("start_via", "table", items="ViaLocator"),
            Field("end_via", "table", items="ViaLocator"),
            Field("fixed", "boolean", default=False),
            Field("dynamic_fillet", "table", items="DynamicFilletPolicy"),
        ),
    )
    graph.model(m.ViaLocator)
    graph.model(m.DynamicFilletPolicy)
    return graph


def placement_json_schema(graph: TypeGraph, schema: str) -> Table:
    """Project the registered placement closure to an offline Draft 2020-12 schema."""

    def project(value: Table) -> Table:
        target = value.get("ref")
        if target is not None:
            escaped = text(target).replace("~", "~0").replace("/", "~1")
            return Table((("$ref", "#/$defs/" + escaped),))
        kind = text(value.require("kind"))
        if kind == "record":
            members = tuple(table(item) for item in sequence(value.require("fields")))
            return table(
                freeze(
                    {
                        "type": "object",
                        "properties": Table(
                            tuple(
                                sorted(
                                    (
                                        text(member.require("name")),
                                        project(table(member.require("type"))),
                                    )
                                    for member in members
                                )
                            )
                        ),
                        "required": tuple(
                            member.require("name")
                            for member in members
                            if member.require("required")
                        ),
                        "additionalProperties": False,
                    }
                )
            )
        if kind == "union":
            # Numeric branches overlap (an integer is also a JSON number).
            return Table(
                (
                    (
                        "anyOf",
                        tuple(project(table(item)) for item in sequence(value.require("variants"))),
                    ),
                )
            )
        if kind in {"array", "point"}:
            result = Table((("items", project(table(value.require("items")))), ("type", "array")))
            if kind == "point":
                length = value.require("length")
                result = result.with_field("minItems", length).with_field("maxItems", length)
            return result
        if kind not in {"string", "boolean", "integer", "decimal"}:
            raise PlainEDAError(
                "REFERENCE_TYPE_UNSUPPORTED", "No placement JSON Schema projection.", kind
            )
        result = Table((("type", "number" if kind == "decimal" else kind),))
        if value.get("choices") is not None:
            result = result.with_field("enum", value.require("choices"))
        if value.get("const") is not None:
            result = result.with_field("const", value.require("const"))
        return result

    records = graph.reachable((schema,))
    root = project(records[schema])
    properties = table(root.require("properties"))
    properties = properties.with_field("schema", Table((("const", schema), ("type", "string"))))
    return (
        root.with_field("properties", properties)
        .with_field("$schema", "https://json-schema.org/draft/2020-12/schema")
        .with_field(
            "$defs",
            Table(
                tuple((name, project(record)) for name, record in records.items() if name != schema)
            ),
        )
    )


def provide(request: ReferenceRequest) -> Table:
    choices = {contract.section: contract for contract in CONTRACTS}
    if request.blank:
        if request.blank == "board":
            return blank()
        if request.blank in m.SECTIONS:
            return Table((("schema", section_schema(request.blank)),))
        raise PlainEDAError(
            "UNKNOWN_SECTION", "Choose one of: " + ", ".join(choices), request.blank
        )
    if request.schema:
        selected = next(
            (
                contract
                for contract in CONTRACTS
                if request.schema in {contract.section, contract.schema}
            ),
            None,
        )
        if selected is None:
            raise PlainEDAError(
                "UNKNOWN_SECTION", "Choose one of: " + ", ".join(choices), request.schema
            )
        graph = type_graph()
        selected = next(
            contract for contract in graph.contracts if contract.schema == selected.schema
        )
        exported = graph.export(selected)
        if request.format == "json-schema" and selected.section == "placement":
            return placement_json_schema(graph, selected.schema)
        return exported
    return table(
        freeze(
            {
                "domain": "board",
                "schema": m.SCHEMA,
                "schema_export": False,
                "structure_export": "plaineda/source-reference/1",
                "sections": tuple(choices),
                "structure_sections": tuple(choices),
            }
        )
    )
