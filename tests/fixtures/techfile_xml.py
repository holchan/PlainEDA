"""Lossless structural comparison for Allegro's exported technology XML."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from collections import Counter


class TechfileXmlError(ValueError):
    """The XML is malformed or contains ambiguous property assignments."""


def _local_name(tag: object) -> str:
    if isinstance(tag, str):
        return tag.rsplit("}", 1)[-1]
    return str(tag)


def _expanded_name(tag: object) -> str:
    if isinstance(tag, str):
        return tag
    if tag is ET.Comment:
        return "#comment"
    if tag is ET.ProcessingInstruction:
        return "#processing-instruction"
    return _local_name(tag)


def _path_segment(node: ET.Element, index: int, counts: Counter[tuple[str, str]]) -> str:
    tag = _local_name(node.tag)
    name = node.attrib.get("Name")
    if name is not None and counts[(tag, name)] == 1:
        return f"{tag}[@Name={json.dumps(name, ensure_ascii=False)}]"
    return f"{tag}[{index}]"


def _snapshot(xml: str | bytes) -> dict[str, tuple[object, ...]]:
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True, insert_pis=True))
    try:
        root = ET.fromstring(xml, parser=parser)
    except ET.ParseError as exc:
        raise TechfileXmlError("The Allegro technology file is not well-formed XML.") from exc

    # Allegro serializes each object's named attributes as repeated XML records.
    # Their order varies across otherwise equivalent saves, so compare them by
    # native Name while retaining every key, value, and all other node order.
    for parent in root.iter():
        if _local_name(parent.tag) != "object":
            continue
        positions = [
            index
            for index, child in enumerate(parent)
            if _local_name(child.tag) == "attribute"
        ]
        attributes = [parent[index] for index in positions]
        names = [node.attrib.get("Name") for node in attributes]
        folded = [name.casefold() for name in names if name is not None]
        if any(name is None or name == "" for name in names) or len(folded) != len(set(folded)):
            raise TechfileXmlError("An object has missing or duplicate named attribute records.")
        for index, node in zip(
            positions,
            sorted(
                attributes,
                key=lambda item: (item.attrib["Name"].casefold(), item.attrib["Name"]),
            ),
            strict=True,
        ):
            parent[index] = node

    # Formatting indentation is not data; non-whitespace text and all leaf text
    # are retained exactly, as are comments and processing instructions.
    for parent in root.iter():
        if len(parent):
            text_nodes = [parent.text, *(child.tail for child in parent)]
            element_only = all(value is None or not value.strip() for value in text_nodes)
            if element_only:
                parent.text = None
                for child in parent:
                    child.tail = None

    records: dict[str, tuple[object, ...]] = {}

    def visit(node: ET.Element, path: str) -> None:
        records[path] = (
            _expanded_name(node.tag),
            tuple(sorted(node.attrib.items())),
            node.text,
            node.tail,
        )
        counts = Counter(
            (_local_name(child.tag), child.attrib.get("Name", "")) for child in node
        )
        for index, child in enumerate(node):
            segment = _path_segment(child, index, counts)
            visit(child, f"{path}/{segment}")

    visit(root, f"/{_local_name(root.tag)}")
    return records


def structural_diff(left: str | bytes, right: str | bytes) -> tuple[str, ...]:
    """Return exact XML paths whose element, attributes, or text differ."""
    first, second = _snapshot(left), _snapshot(right)
    return tuple(
        path
        for path in sorted(first.keys() | second.keys())
        if first.get(path) != second.get(path)
    )


def stable_snapshot(xml: str | bytes) -> tuple[tuple[str, tuple[object, ...]], ...]:
    """Return a deterministic, lossless record snapshot for evidence hashing."""
    records = _snapshot(xml)
    return tuple(sorted(records.items()))
