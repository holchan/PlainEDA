"""Small authored hierarchy distinguishing global and explicitly scoped connectors."""

from dataclasses import replace

from plaineda.core.geometry import Point
from plaineda.schematic.model import (
    Alias,
    Connection,
    ConnectionRole,
    Instance,
    Page,
    Scene,
    Schematic,
    Wire,
)
from plaineda.symbol.model import PhysicalMapping, Pin, Role, Symbol, Unit, View


def scenario(
    connector: ConnectionRole | None = ConnectionRole.PORT,
    *,
    name: str = "BACKUP",
    second_page: bool = False,
    alias: bool = False,
) -> Schematic:
    pin = Pin("P", "P", 0, Point(0, 0), Point(0, 0))
    leaf = Symbol(
        "leaf",
        "Leaf",
        (Unit("main", (View("normal", (pin,)),)),),
        mappings=(PhysicalMapping("main", ((0, "1"),)),),
    )
    power = Symbol("global", "Power", leaf.units, Role.GLOBAL)
    port = Symbol("port", "Port", leaf.units, Role.PORT)
    offpage = Symbol("offpage", "Offpage", leaf.units, Role.OFFPAGE)
    terminal = replace(pin, name=name, left_pointing=True, right_pointing=True)
    block = Unit("block", (View("normal", (terminal,)),))
    parent = Page(
        "parent",
        "Parent",
        (
            Instance("R1", "leaf", "main", Point(0, 0)),
            Instance("R2", "leaf", "main", Point(100, 100)),
            Instance("X1", block, "block", Point(100, 100), primitive=False, contents="child"),
        ),
        connections=(Connection(ConnectionRole.GLOBAL, "VDD", "global", Point(0, 0)),),
    )
    connections = (Connection(ConnectionRole.GLOBAL, "VDD", "global", Point(0, 0)),)
    if connector is not None:
        definition = "port" if connector == ConnectionRole.PORT else "offpage"
        connections += (Connection(connector, name, definition, Point(0, 0)),)
    child = Page(
        "child-page",
        "Child",
        (Instance("R3", "leaf", "main", Point(0, 0)),),
        wires=(Wire((Point(0, 0), Point(20, 0)), aliases=(Alias(name, Point(20, 0)),)),)
        if alias
        else (),
        connections=connections,
    )
    pages = (parent, child)
    child_pages = ("child-page",)
    if second_page:
        pages += (
            Page(
                "second",
                "Second",
                (Instance("R4", "leaf", "main", Point(0, 0)),),
                connections=(Connection(ConnectionRole.GLOBAL, "VDD", "global", Point(0, 0)),),
            ),
        )
        child_pages += ("second",)
    return Schematic(
        "scope",
        "Scope",
        pages,
        (leaf, power, port, offpage),
        scenes=(Scene("main", ("parent",)), Scene("child", child_pages)),
    )
