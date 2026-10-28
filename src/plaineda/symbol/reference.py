"""Source reference owned by the Symbol application descriptor."""

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, freeze, table
from plaineda.core.source_reference import Contract, ReferenceRequest
from plaineda.core.type_reference import TypeGraph


def provide(request: ReferenceRequest) -> Table:
    from plaineda.application import registry
    from plaineda.symbol.authoring import blank, blank_unit
    from plaineda.symbol.contracts import CONTRACTS

    choices = {"symbol": blank(), "unit": blank_unit()}
    if request.schema:
        selected = next((c for c in CONTRACTS if request.schema in (c.section, c.schema)), None)
        if selected is None:
            raise PlainEDAError(
                "UNKNOWN_SECTION",
                "Choose one of: " + ", ".join(c.section for c in CONTRACTS),
                request.schema,
            )
        return type_graph(CONTRACTS).export(selected)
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
                "domain": "symbol",
                "sections": list(choices),
                "schema": "plaineda/symbol/1",
                "schema_export": False,
                "structure_export": "plaineda/source-reference/1",
                "structure_sections": [c.section for c in CONTRACTS],
            }
        )
    ).with_field("sources", registry().describe("symbol").require("sources"))


def type_graph(
    contracts: tuple[Contract, ...],
    aliases: dict[type, str] | None = None,
    *,
    extra_defaults: tuple[tuple[str, Table], ...] = (),
) -> TypeGraph:
    """Project shared immutable models into authored records, without shadow models."""
    from plaineda.core import geometry as g
    from plaineda.core.source_reference import Field
    from plaineda.core.type_reference import encoded, node, reference
    from plaineda.native.capture.defaults import PAGE, collection
    from plaineda.symbol import model as m
    from plaineda.symbol.images import Image

    graph = TypeGraph(contracts, {m.Symbol: m.SCHEMA, m.Unit: m.UNIT_SCHEMA, **(aliases or {})})
    graph.omitted["Graphic"] = frozenset({"stroke"})
    graph.keys.update(
        {
            ("Pin", "id"): "referenced",
            ("Pin", "position"): "order",
            ("View", "name"): "natural",
            ("GraphicGroup", "name"): "natural",
            ("PhysicalMapping", "unit"): "reference to Unit.id",
            ("PhysicalMapping", "designator"): "natural",
        }
    )
    graph.special[g.Path] = node("union", variants=(reference("Path"), reference("LegacyPath")))
    graph.overrides.update(
        {
            ("Image", "asset"): Field("asset", "table", True, structure=reference("Asset")),
            ("GraphicGroup", "at"): Field("at", "point", default=(0, 0)),
            ("Graphic", "arc_bounds"): Field(
                "arc_bounds",
                "array",
                default=(),
                structure=node("array", items=node("point"), lengths=(0, 2)),
            ),
            ("View", "name"): Field(
                "name",
                "string",
                True,
                structure=node("string", choices=m.VIEW_NAMES),
                key="natural",
            ),
            ("PhysicalMapping", "numbers"): Field(
                "numbers", "array", default=(), items="PinNumber"
            ),
            ("PhysicalMapping", "swaps"): Field("swaps", "array", default=(), items="PinSwap"),
            ("Ellipse", "rotation"): Field("rotation", "decimal", True),
            ("Arc", "clockwise"): Field("clockwise", "boolean", True),
        }
    )
    for name in ("Display", "Graphic"):
        graph.overrides[name, "rotation"] = Field(
            "rotation", "integer", default=0, structure=node("integer", choices=m.QUARTER_TURNS)
        )
    graph.overrides["Display", "mode"] = Field(
        "mode", "integer", default=1, structure=node("integer", choices=m.DISPLAY_MODES)
    )
    graph.record("Properties", (), values=node("string"), additional_keys=True)
    for kind in ("file", "ref"):
        graph.record(
            "Unit" + kind.title(),
            (
                Field(kind, "string", True),
                Field("id", "string", policy="optional expected Unit key"),
                Field("schema", "string", policy="optional expected Unit schema"),
                Field("section", "string", policy="optional explicit field selection"),
                Field(
                    "convert_file",
                    "string",
                    policy="optional owned alternate Unit source with convert=true",
                ),
            ),
            applies_to="Symbol.units",
            semantic_schema=m.UNIT_SCHEMA,
        )
    graph.record(
        "Asset",
        (
            Field("ref", "string", True),
            Field("sha256", "string", True),
            Field("media_type", "string", True, structure=node("string", const="image/bmp")),
        ),
    )
    graph.record(
        "PinNumber",
        (Field("position", "integer", True, key="order"), Field("number", "string", True)),
    )
    graph.record(
        "PinSwap",
        (Field("position", "integer", True, key="order"), Field("group", "integer", True)),
    )
    for name, fields in (
        (
            "Path",
            (
                Field("type", "string", True, structure=node("string", const="path")),
                Field("start", "point", True),
                Field(
                    "segments",
                    "array",
                    True,
                    structure=node(
                        "array",
                        items=node(
                            "union",
                            variants=tuple(
                                reference("Edge" + label) for label in ("Line", "Arc", "Cubic")
                            ),
                        ),
                    ),
                ),
                Field("closed", "boolean", default=False),
            ),
        ),
        (
            "LegacyPath",
            (
                Field("type", "string", True, structure=node("string", const="path")),
                Field(
                    "segments",
                    "array",
                    True,
                    structure=node(
                        "array",
                        items=node(
                            "union",
                            variants=tuple(reference(label) for label in ("Line", "Arc", "Cubic")),
                        ),
                    ),
                ),
                Field("closed", "boolean", default=False),
            ),
        ),
    ):
        graph.record(name, fields)
    for label, extras in (
        ("Line", ()),
        ("Arc", ("center", "clockwise")),
        ("Cubic", ("control1", "control2")),
    ):
        graph.record(
            "Edge" + label,
            (
                Field("kind", "string", True, structure=node("string", const=label.lower())),
                Field("to", "point", True),
                *(
                    Field(name, "boolean" if name == "clockwise" else "point", True)
                    for name in extras
                ),
            ),
        )
    graph.tags.update(
        {
            "Line": "line",
            "Arc": "arc",
            "Cubic": "cubic",
            "Circle": "circle",
            "DrawingLine": "line",
            "DrawingArc": "drawing-arc",
            "DrawingPolyline": "polyline",
            "Rectangle": "rectangle",
            "Ellipse": "ellipse",
        }
    )
    for model in (m.View, m.PhysicalMapping, g.Line, g.Arc, g.Cubic, Image):
        graph.model(model)
    graphic = graph.records["Graphic"]
    from plaineda.core.document import sequence

    members = sequence(graphic.require("fields"))
    stroke = tuple(
        graph.field(
            Field(
                name,
                "string" if name in {"style", "fill"} else "integer",
                default=encoded(getattr(m.Stroke(), name)),
                structure=node("string", choices=choices) if choices else None,
            )
        )
        for name, choices in (
            ("style", m.LINE_STYLES),
            ("width", ()),
            ("fill", ("solid", "hollow", "hatched")),
            ("hatch", ()),
        )
    )
    graph.records["Graphic"] = graphic.with_field("fields", (*members, *stroke))
    for name in ("Graphic", "GraphicGroup", "Label", "Image"):
        graph.records[name] = graph.records[name].with_field(
            "compatibility_ignored_fields", ("id",)
        )

    def defaults_record(name: str, values: Table, required: bool = False) -> None:
        members: list[Field] = []
        for key, value in values.entries:
            structure = None
            if isinstance(value, Table):
                nested = name + "_" + key
                defaults_record(nested, value)
                structure = reference(nested)
            elif isinstance(value, tuple) and value and isinstance(value[0], Table):
                nested = name + "_" + key + "_item"
                defaults_record(nested, value[0], required=True)
                structure = node("array", items=reference(nested))
            else:
                structure = node(
                    "boolean"
                    if isinstance(value, bool)
                    else "integer"
                    if isinstance(value, int)
                    else "string"
                    if isinstance(value, str)
                    else "array",
                    **({"items": node("decimal"), "length": 2} if isinstance(value, tuple) else {}),
                )
            members.append(
                Field(
                    key,
                    "value",
                    required,
                    default=None if required else value,
                    structure=structure,
                    key="order" if key == "index" else "",
                )
            )
        graph.record(name, tuple(members))

    defaults_record("SymbolDefaults", collection("symbol"))
    for name, values in extra_defaults:
        defaults_record(name, values)
    defaults_record("PageSettings", PAGE)
    page = graph.records["PageSettings"]
    graph.records["PageSettings"] = page.with_field(
        "fields",
        (
            *sequence(page.require("fields")),
            graph.field(Field("label_font", "table", structure=reference("Font"))),
        ),
    )
    return graph
