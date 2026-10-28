"""Small source covering every retained identity, presence and curve witness."""

from dataclasses import replace
from decimal import Decimal as D

from plaineda.core.document import freeze, table
from plaineda.core.values import EntityId
from plaineda.footprint.artwork import Arc, Artwork, Circle, Cubic, Entity, Kind, Line, Path, Point
from plaineda.footprint.constraints import Assignment as CAssignment
from plaineda.footprint.constraints import Constraints, Mode, Value
from plaineda.footprint.constraints import Definition as CDefinition
from plaineda.footprint.contacts import PadstackRef, Pin, PinText
from plaineda.footprint.electrical import Electrical, Net
from plaineda.footprint.parameters import TextBlock
from plaineda.footprint.properties import Assignment, Definition
from plaineda.footprint.sources import Sources
from plaineda.footprint.technology import DrawingLayer
from plaineda.footprint.text import Text
from plaineda.native.allegro.property_reader import default_definitions
from tests.fixtures.pad_masters import sources as pad_sources


def point(x: int | str, y: int | str) -> Point:
    return Point(D(x), D(y))


def sources() -> Sources:
    base = pad_sources()
    layer = DrawingLayer(EntityId("drawing:custom"), 0, "PACKAGE GEOMETRY/METADATA")
    block = TextBlock(
        EntityId("textblock:notes"),
        20,
        D("0.5"),
        D(1),
        D("0.1"),
        D("0.2"),
        D("1.2"),
        "Metadata notes",
    )
    paths = Artwork(
        "artwork:paths",
        base.units,
        (
            Entity(
                EntityId("entity:line"),
                Kind.LINE,
                layer.name,
                Path((Line(point(0, 0), point(1, 0)),)),
                D("0.1"),
                properties=table(freeze({"MN_HIDDEN_USED": "Native value"})),
            ),
            Entity(
                EntityId("entity:arc"),
                Kind.ARC,
                layer.name,
                Path((Arc(point(3, 0), point(2, 1), point(2, 0), False),)),
                D("0.1"),
            ),
            Entity(
                EntityId("entity:single-arc"),
                Kind.LINE,
                layer.name,
                Path((Arc(point(0, 4), point(1, 5), point(0, 5), False),)),
                D("0.1"),
            ),
            Entity(
                EntityId("entity:circle"),
                Kind.CIRCLE,
                layer.name,
                Circle(point(-3, 0), D(1)),
                D("0.1"),
            ),
            Entity(
                EntityId("entity:rectangle"),
                Kind.RECTANGLE,
                layer.name,
                Path(
                    tuple(
                        Line(a, b)
                        for a, b in zip(
                            (point(-2, -2), point(-1, -2), point(-1, -1), point(-2, -1)),
                            (point(-1, -2), point(-1, -1), point(-2, -1), point(-2, -2)),
                            strict=True,
                        )
                    ),
                    True,
                ),
            ),
            Entity(
                EntityId("entity:compound"),
                Kind.LINE,
                layer.name,
                Path(
                    (
                        Line(point(4, 0), point("4.5", 0)),
                        Arc(point("4.5", 0), point(5, "0.5"), point("4.5", "0.5"), False),
                        Line(point(5, "0.5"), point(5, 1)),
                    )
                ),
                D("0.1"),
            ),
            Entity(
                EntityId("entity:cubic"),
                Kind.LINE,
                layer.name,
                Path((Cubic(point(-3, 2), point(-3, 3), point(-2, 3), point(-2, 2)),)),
                D("0.1"),
            ),
        ),
    )
    net = Net(EntityId("net:authored"), "MN_NET")
    areas = Artwork(
        "artwork:areas",
        base.units,
        (
            Entity(
                EntityId("entity:area"),
                Kind.SHAPE,
                "ETCH/TOP",
                Circle(point(5, 4), D(2)),
                filled=True,
            ),
            Entity(
                EntityId("entity:area-void"),
                Kind.VOID,
                "ETCH/TOP",
                Circle(point(5, 4), D("0.5")),
                parent="entity:area",
            ),
            Entity(
                EntityId("entity:net-shape"),
                Kind.SHAPE,
                "ETCH/TOP",
                Circle(point(8, 0), D(1)),
                filled=True,
                net=net.name,
            ),
            Entity(
                EntityId("entity:cline"),
                Kind.CLINE,
                "ETCH/TOP",
                Path((Line(point(8, 0), point(12, 0)),)),
                D("0.1"),
                net=net.name,
            ),
        ),
    )
    physical = CDefinition(
        EntityId("constraint:physical"),
        "Physical",
        "MN_PHYSICAL",
        (
            Value("width_min", D("0.25"), "TOP"),
            Value("width_min", D("0.127"), "BOTTOM"),
            Value("allow_etch", False, "TOP"),
        ),
    )
    controls = Constraints(
        (
            physical,
            CDefinition(
                EntityId("constraint:spacing"),
                "Spacing",
                "MN_SPACING",
                (Value("line_line", D("0.2"), "TOP"),),
                locked=True,
            ),
            CDefinition(
                EntityId("constraint:electrical"),
                "Electrical",
                "MN_ELECTRICAL",
                (Value("Minimum_Line_Width", D("0.25")),),
            ),
        ),
        (CAssignment(net.id.value, physical.id),),
        (
            Mode("Electrical", "Minimum_Line_Width", "on"),
            Mode("Electrical", "Maximum_Via_Count", "on"),
            Mode("Physical", "width_min", "on"),
            Mode("Spacing", "line_line", "off"),
        ),
    )
    definitions = (
        Definition("MN_VISIBLE", "STRING", ("designs",), False, "", None, None),
        Definition("MN_HIDDEN_USED", "STRING", ("lines",), True, "", None, None),
        Definition("MN_HIDDEN_UNUSED", "STRING_ID", ("designs",), True, "", None, None),
        Definition("MN_VISIBLE_UNUSED", "STRING_ID", ("designs",), False, "", None, None),
        next(
            item for item in default_definitions() if item.name == "MECH_PIN_TO_CONDUCTOR_SPACING"
        ),
    )
    return replace(
        base,
        id=EntityId("footprint:metadata-minimum"),
        name="Metadata minimum",
        design=base.design.with_field(
            "extents", table(freeze({"min_x": -100, "min_y": -100, "max_x": 100, "max_y": 100}))
        ),
        technology=replace(base.technology, layers=(layer,)),
        pins=tuple(
            Pin(
                EntityId(identity),
                index,
                "NUMBERED",
                number,
                "",
                PadstackRef(base.padstacks[0].name),
                point(-5 + 2 * index, -5),
                D(0),
                False,
                PinText(21, point(0, 0), D(0), False, "CENTER"),
            )
            for index, (identity, number) in enumerate(
                (("pin:z-first", "2"), ("pin:a-second", "1"))
            )
        ),
        texts=tuple(
            Text(
                EntityId(identity),
                index,
                value,
                point(index * 2, -8),
                D(90),
                index == 0,
                layer.name,
                block.id,
                "RIGHT",
            )
            for index, (identity, value) in enumerate(
                (("text:z-first", "Zeta"), ("text:a-second", "Alpha"))
            )
        ),
        text_blocks=(block,),
        artworks=(paths, areas),
        definitions=definitions,
        assignments=(
            Assignment("design", "MECH_PIN_TO_CONDUCTOR_SPACING", D("0.2032")),
            Assignment("design", "MN_VISIBLE", "Native authored value"),
        ),
        electrical=Electrical((net,)),
        constraints=controls,
    )
