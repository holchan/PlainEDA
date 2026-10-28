"""Source reference owned by the Schematic application descriptor."""

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, freeze, table
from plaineda.core.source_reference import ReferenceRequest
from plaineda.core.type_reference import TypeGraph


def provide(request: ReferenceRequest) -> Table:
    from plaineda.application import registry
    from plaineda.schematic.authoring import blank, blank_page
    from plaineda.schematic.contracts import CONTRACTS

    choices = {"schematic": blank(), "page": blank_page()}
    if request.schema:
        selected = next((c for c in CONTRACTS if request.schema in (c.section, c.schema)), None)
        if selected is None:
            raise PlainEDAError(
                "UNKNOWN_SECTION",
                "Choose one of: " + ", ".join(c.section for c in CONTRACTS),
                request.schema,
            )
        return type_graph().export(selected)
    if request.blank:
        selected_blank = choices.get(request.blank)
        if selected_blank is None:
            raise PlainEDAError(
                "UNKNOWN_SECTION", "Choose one of: " + ", ".join(choices), request.blank
            )
        return selected_blank
    return table(
        freeze(
            {
                "domain": "schematic",
                "sections": list(choices),
                "schema": "plaineda/schematic/1",
                "schema_export": False,
                "structure_export": "plaineda/source-reference/1",
                "structure_sections": [c.section for c in CONTRACTS],
            }
        )
    ).with_field("sources", registry().describe("schematic").require("sources"))


def type_graph() -> TypeGraph:
    from plaineda.core.source_reference import Field
    from plaineda.core.type_reference import node, reference
    from plaineda.native.capture.defaults import collection
    from plaineda.schematic import model as m
    from plaineda.schematic.contracts import CONTRACTS
    from plaineda.symbol.contracts import CONTRACTS as SYMBOL_CONTRACTS
    from plaineda.symbol.model import LINE_STYLES, QUARTER_TURNS, VIEW_NAMES
    from plaineda.symbol.reference import type_graph as shared

    graph = shared(
        (*SYMBOL_CONTRACTS, *CONTRACTS),
        {m.Page: m.PAGE_SCHEMA, m.Schematic: m.SCHEMA},
        extra_defaults=(("SchematicDefaults", collection("schematic")),),
    )
    graph.keys.update(
        {
            ("Instance", "reference"): "natural",
            ("Instance", "device"): "natural",
            ("Instance", "unit"): "reference to Unit.id",
            ("Scene", "name"): "natural",
            ("Scene", "pages"): "reference to Page.id",
            ("PinOverride", "pin"): "reference to Pin.id",
            ("TerminalOccurrenceOverride", "pin"): "reference to Pin.id",
            ("OccurrenceOverride", "path"): "alternating Page.id and Instance.key",
            ("Alias", "name"): "natural",
            ("Connection", "name"): "natural",
        }
    )
    symbol = reference("plaineda/symbol/1").with_field("relationships", ("inline", "file", "ref"))
    unit = reference("plaineda/symbol-unit/1").with_field(
        "relationships", ("inline", "file", "ref", "compose")
    )
    graph.overrides.update(
        {
            ("Instance", "definition"): Field(
                "definition",
                "union",
                True,
                structure=node(
                    "union", variants=(node("string", reference_to="Symbol.id"), unit, symbol)
                ),
            ),
            ("Connection", "definition"): Field(
                "definition",
                "union",
                True,
                structure=node(
                    "union", variants=(node("string", reference_to="Symbol.id"), symbol)
                ),
            ),
            ("Instance", "primitive"): Field(
                "primitive",
                "union",
                default=True,
                structure=node(
                    "union", variants=(node("boolean"), node("string", const="default"))
                ),
            ),
            ("Wire", "style"): Field(
                "style", "string", default="default", structure=node("string", choices=LINE_STYLES)
            ),
            ("Wire", "width"): Field(
                "width", "integer", default=3, structure=node("integer", choices=(0, 1, 2, 3))
            ),
            ("OccurrenceOverride", "properties"): Field(
                "properties", "table", default=Table(), structure=reference("Properties")
            ),
        }
    )
    for name in ("Instance", "Connection"):
        graph.overrides[name, "rotation"] = Field(
            "rotation", "integer", default=0, structure=node("integer", choices=QUARTER_TURNS)
        )
    graph.overrides["Instance", "view"] = Field(
        "view", "string", default="normal", structure=node("string", choices=VIEW_NAMES)
    )
    for model in (
        m.Instance,
        m.Wire,
        m.Connection,
        m.BusEntry,
        m.OccurrenceOverride,
        m.Scene,
        m.Bus,
    ):
        graph.model(model)
    for name in ("Wire", "Connection", "BusEntry"):
        graph.records[name] = graph.records[name].with_field(
            "compatibility_ignored_fields", ("id",)
        )
    graph.records["Bus"] = (
        graph.records["Bus"]
        .with_field("authored", False)
        .with_field("policy", "Derived from a named bus expression; not a separate authored table.")
    )
    return graph
