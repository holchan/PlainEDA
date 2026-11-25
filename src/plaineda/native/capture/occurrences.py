"""Sparse occurrence properties; the complete occurrence tree is hierarchy materialization."""

from __future__ import annotations

import xml.etree.ElementTree as ET

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.native.capture.xml import Reader, element
from plaineda.schematic.hierarchy import occurrence_paths as paths
from plaineda.schematic.model import (
    Bus,
    Instance,
    OccurrenceOverride,
    Schematic,
    TerminalOccurrenceOverride,
    TitleBlockOccurrenceOverride,
    contents_for,
    symbol_for,
)
from plaineda.symbol.model import Pin


def terminal_properties(value: TerminalOccurrenceOverride) -> Table:
    result = value.properties
    if value.name is not None:
        result = result.with_field("Name", value.name)
    if value.number is not None:
        result = result.with_field("Number", value.number)
    return result


def read(
    node: ET.Element | None,
    value: Schematic,
    locators: dict[tuple[str, str], tuple[str, str]],
    titleblock_locators: dict[tuple[str, str], tuple[str, int]] | None = None,
) -> tuple[OccurrenceOverride, ...]:
    if node is None:
        return ()
    resolved = paths(value)
    result: list[OccurrenceOverride] = []

    def properties(reader: Reader, path: tuple[str, ...]) -> tuple[Table, str | None, str | None]:
        instance = resolved.get(path)
        rows: list[tuple[str, str]] = []
        selected_reference: str | None = None
        selected_part_reference: str | None = None
        selected_value: str | None = None
        for prop in reader.take("OccUserProp"):
            item = Reader(prop)
            name, content = item.text("name"), item.text("val")
            useredit = item.integer("useredit")
            item.finish()
            if useredit:
                raise PlainEDAError(
                    "CAPTURE_OCCURRENCE_OVERRIDE_UNCHARACTERIZED",
                    "Property edit provenance needs a typed route.",
                    name,
                )
            if name == "ID":
                continue  # Native occurrence identifier, never a source selector.
            if name == "Path Name":
                continue  # Dbo derives the hierarchical display path.
            if instance is not None:
                if name == "Part Reference" and content == instance.reference + instance.device:
                    continue
                if name == "Reference" and content == instance.reference:
                    continue
                if instance.properties.get(name) == content:
                    continue
            if name == "Reference":
                selected_reference = content
            elif name == "Part Reference":
                selected_part_reference = content
            elif name == "Value":
                selected_value = content
            else:
                rows.append((name, content))
        if selected_reference is None and selected_part_reference is not None:
            if (
                instance is not None
                and instance.device
                and selected_part_reference.endswith(instance.device)
            ):
                selected_reference = selected_part_reference[: -len(instance.device)]
            else:
                selected_reference = selected_part_reference
        elif (
            selected_reference is not None
            and selected_part_reference is not None
            and instance is not None
            and selected_part_reference != selected_reference + instance.device
        ):
            raise PlainEDAError(
                "CAPTURE_OCCURRENCE_OVERRIDE_UNCHARACTERIZED",
                "Occurrence reference and Part Reference disagree.",
                selected_part_reference,
            )
        return Table(tuple(sorted(rows))), selected_reference, selected_value

    def terminal(reader: Reader, instance: Instance) -> TerminalOccurrenceOverride | None:
        port_name = reader.text("refPortName")
        member_name = reader.text("refBusMemberName")
        key_type, key_ = reader.text("keyType"), reader.text("refKey")
        reader.text("refInstId")
        reader.text("refSchNetName")
        reader.text("FlatNetName")
        symbol = symbol_for(instance, value.definitions)
        view = next(
            v
            for u in symbol.units
            if u.id == instance.unit
            for v in u.views
            if v.name == instance.view
        )
        if key_type not in {"PinPosition", "PortName", "PinName", ""}:
            raise PlainEDAError(
                "CAPTURE_OCCURRENCE_OVERRIDE_UNCHARACTERIZED",
                "Occurrence terminal locator keyType needs a typed route.",
                f"{instance.key}/{key_type}/{key_}/{port_name}",
            )
        if key_type == "PinPosition":
            candidates = tuple(p for p in view.pins if str(p.position) == key_)
        elif key_type == "PortName":
            target_name = member_name or port_name
            candidates = (
                tuple(
                    p
                    for p in view.pins
                    if target_name in (Bus.parse(p.name).members if p.bus else (p.name,))
                )
                if target_name
                else ()
            )
        else:
            target_name = key_ or port_name
            candidates = tuple(p for p in view.pins if p.name == target_name)
        if len(candidates) > 1:
            raise PlainEDAError(
                "REFERENCE_AMBIGUOUS",
                "An occurrence terminal locator is ambiguous.",
                f"{instance.key}/{key_type}/{key_}/{port_name}",
            )
        if not candidates:
            raise PlainEDAError(
                "REFERENCE_NOT_FOUND",
                "An occurrence terminal locator is missing.",
                f"{instance.key}/{key_type}/{key_}/{port_name}",
            )
        pin = candidates[0]
        members = Bus.parse(pin.name).members if pin.bus else ()
        if member_name and member_name not in members:
            raise PlainEDAError("REFERENCE_NOT_FOUND", "An occurrence bus member is missing.")
        member = members.index(member_name) if member_name else None
        selected_name: str | None = None
        number: str | None = None
        rows: list[tuple[str, str]] = []
        base_name = member_name or pin.name
        for prop in reader.take("OccUserProp"):
            item = Reader(prop)
            name, content = item.text("name"), item.text("val")
            edit = item.integer("useredit")
            item.finish()
            if edit:
                raise PlainEDAError(
                    "CAPTURE_OCCURRENCE_EDIT_UNSUPPORTED",
                    "Terminal property edit provenance needs a typed route.",
                )
            if name in {"ID", "Path Name"} or (name == "Name" and content == base_name):
                continue
            if name == "Name":
                selected_name = content
            elif name == "Number":
                number = content
            else:
                rows.append((name, content))
        reader.finish()
        if not rows and selected_name is None and number is None:
            return None
        return TerminalOccurrenceOverride(
            pin.id, Table(tuple(sorted(rows))), member, selected_name, number
        )

    def visit(element_: ET.Element, parent: tuple[str, ...], scene: str) -> None:
        reader = Reader(element_)
        locator = reader.text("refInstId")
        reader.text("refPathName")  # Native path locator, resolved via object ownership below.
        if locator == "-1":
            path = ()
        else:
            selected = locators.get((scene, locator))
            if selected is None:
                raise PlainEDAError(
                    "REFERENCE_NOT_FOUND", "Occurrence instance locator is missing.", locator
                )
            path = (*parent, *selected)
        if path not in resolved:
            raise PlainEDAError(
                "REFERENCE_NOT_FOUND", "Occurrence does not match the derived hierarchy."
            )
        own_properties, occ_reference, occ_value = properties(reader, path)
        instance = resolved[path]
        terminals: list[TerminalOccurrenceOverride] = []
        titleblocks: list[TitleBlockOccurrenceOverride] = []
        child_scene = (
            contents_for(instance, value.definitions) if instance is not None else value.root
        )
        for child in reader.take("InstOccurrence"):
            visit(child, path, child_scene)
        for tag in ("PortOccurrence", "TitleBlockOccurrence", "OffPageOccurrence", "NetOccurrence"):
            for child in reader.take(tag):
                item = Reader(child)
                if tag == "PortOccurrence" and instance is not None:
                    selected = terminal(item, instance)
                    if selected is not None:
                        terminals.append(selected)
                    continue
                port_name = item.text("refPortName")
                ref_inst_id = item.text("refInstId")
                for attribute in (
                    "refBusMemberName",
                    "keyType",
                    "refKey",
                    "refSchNetName",
                    "FlatNetName",
                ):
                    item.text(attribute)
                tb_rows: list[tuple[str, str]] = []
                for prop in item.take("OccUserProp"):
                    prop_reader = Reader(prop)
                    name, content = prop_reader.text("name"), prop_reader.text("val")
                    prop_reader.integer("useredit", 0)
                    prop_reader.finish()
                    hierarchy_name = "/" + "/".join(
                        part.reference + part.device
                        for depth in range(2, len(path) + 1, 2)
                        if (part := resolved[path[:depth]]) is not None
                    )
                    if (
                        name in {"ID", "Path Name"}
                        or (name == "Schematic Path" and content == hierarchy_name)
                        or (tag == "PortOccurrence" and name == "Name" and content == port_name)
                    ):
                        continue
                    if tag == "TitleBlockOccurrence" and titleblock_locators is not None:
                        tb_rows.append((name, content))
                        continue
                    raise PlainEDAError(
                        "CAPTURE_OCCURRENCE_OVERRIDE_UNCHARACTERIZED",
                        "A pin/connector occurrence override needs a typed writer.",
                        name,
                    )
                if tb_rows and titleblock_locators is not None:
                    target = titleblock_locators.get((child_scene, ref_inst_id))
                    if target is None:
                        raise PlainEDAError(
                            "REFERENCE_NOT_FOUND",
                            "TitleBlock occurrence locator is missing.",
                            ref_inst_id,
                        )
                    titleblocks.append(
                        TitleBlockOccurrenceOverride(
                            target[0], target[1], Table(tuple(sorted(tb_rows)))
                        )
                    )
                item.finish()
        reader.finish()
        if (
            own_properties.entries
            or terminals
            or titleblocks
            or occ_reference is not None
            or occ_value is not None
        ):
            result.append(
                OccurrenceOverride(
                    path,
                    own_properties,
                    tuple(terminals),
                    occ_reference,
                    occ_value,
                    tuple(sorted(titleblocks, key=lambda tb: (tb.page, tb.index))),
                )
            )

    reader = Reader(node)
    for child in reader.take("InstOccurrence"):
        visit(child, (), value.root)
    reader.finish()
    return tuple(sorted(result, key=lambda item: item.path))


def write(
    parent: ET.Element,
    value: Schematic,
    locators: dict[tuple[str, str], int],
    titleblock_locators: dict[tuple[str, int], int] | None = None,
) -> None:
    resolved = paths(value)
    overrides = {override.path: override for override in value.occurrence_overrides}
    if any(path not in resolved for path in overrides):
        raise PlainEDAError("REFERENCE_NOT_FOUND", "An override targets an unknown occurrence.")
    terminal_pins: dict[tuple[tuple[str, ...], str, int | None], tuple[Pin, str]] = {}
    for path, override in overrides.items():
        instance = resolved[path]
        if instance is None:
            continue
        symbol = symbol_for(instance, value.definitions)
        view = next(
            v
            for u in symbol.units
            if u.id == instance.unit
            for v in u.views
            if v.name == instance.view
        )
        pins = {pin.id: pin for pin in view.pins}
        for terminal in override.pins:
            pin = pins.get(terminal.pin)
            if pin is None or (
                terminal.member is not None
                and (not pin.bus or terminal.member >= len(Bus.parse(pin.name).members))
            ):
                raise PlainEDAError("REFERENCE_NOT_FOUND", "An occurrence terminal is missing.")
            terminal_pins[(path, terminal.pin, terminal.member)] = (
                pin,
                Bus.parse(pin.name).members[terminal.member]
                if terminal.member is not None
                else "",
            )
    root = element(parent, "Occurrences")
    nodes: dict[tuple[str, ...], ET.Element] = {}
    for path in resolved:
        node = element(
            root if not path else nodes[path[:-2]],
            "InstOccurrence",
            refInstId=-1 if not path else locators[(path[-2], path[-1])],
        )
        nodes[path] = node
        override = overrides.get(path)
        instance = resolved[path]
        if override is not None:
            for name, content in override.properties.entries:
                element(node, "OccUserProp", name=name, val=content, useredit=0)
            if override.reference is not None and instance is not None:
                element(node, "OccUserProp", name="Reference", val=override.reference, useredit=0)
                element(
                    node,
                    "OccUserProp",
                    name="Part Reference",
                    val=override.reference + instance.device,
                    useredit=0,
                )
            if override.value is not None:
                element(node, "OccUserProp", name="Value", val=override.value, useredit=0)
        if override is not None and instance is not None:
            symbol = symbol_for(instance, value.definitions)
            view = next(
                v
                for u in symbol.units
                if u.id == instance.unit
                for v in u.views
                if v.name == instance.view
            )
            for terminal in override.pins:
                pin, member = terminal_pins[(path, terminal.pin, terminal.member)]
                child = element(
                    node,
                    "PortOccurrence",
                    keyType="PinPosition",
                    refKey=pin.position,
                    refPortName=pin.name,
                    refBusMemberName=member,
                )
                for name, content in terminal_properties(terminal).entries:
                    element(child, "OccUserProp", name=name, val=content, useredit=0)
        if override is not None and titleblock_locators is not None:
            for tb_override in override.titleblocks:
                locator = titleblock_locators.get((tb_override.page, tb_override.index))
                if locator is None:
                    raise PlainEDAError(
                        "TITLEBLOCK_NOT_FOUND",
                        "A TitleBlock occurrence override targets an unknown page or "
                        "titleblock index.",
                        f"{tb_override.page}[{tb_override.index}]",
                    )
                tb_child = element(
                    node,
                    "TitleBlockOccurrence",
                    refInstId=locator,
                )
                for name, content in tb_override.properties.entries:
                    element(tb_child, "OccUserProp", name=name, val=content, useredit=0)
