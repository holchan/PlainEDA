"""Recognize only Capture's generated, empty Common BOM membership."""

import xml.etree.ElementTree as ET

from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.capture.xml import Reader, require_definition


def verify_default(
    node: ET.Element | None, occurrences: ET.Element | None, references: dict[str, str]
) -> None:
    """No part number, variant, group policy or unmatched membership is discarded."""
    if node is None:
        return

    def refuse() -> None:
        raise PlainEDAError(
            "CAPTURE_CIS_STATE_UNSUPPORTED",
            "Only generated Common membership with empty part numbers is characterized.",
            "CIS",
        )

    def container(element: ET.Element) -> Reader:
        if element.attrib or (element.text or "").strip():
            refuse()
        return Reader(element)

    expected: set[tuple[str, str]] = set()
    identities: set[str] = set()
    used: set[str] = set()
    if occurrences is not None:
        for occurrence in occurrences.iter("InstOccurrence"):
            locator = require_definition(occurrence).get("refInstId", "")
            reference = references.get(locator)
            if reference is None:
                continue
            used.add(locator)
            ids = [
                require_definition(prop).get("val", "")
                for prop in occurrence.findall("OccUserProp")
                if require_definition(prop).get("name") == "ID"
            ]
            if len(ids) != 1 or not ids[0] or ids[0] in identities:
                refuse()
            identities.add(ids[0])
            expected.add((ids[0], reference))
    if used != set(references):
        refuse()

    reader = container(node)
    groups, variants = reader.one("Groups"), reader.one("BOMVariants")
    reader.finish()
    if variants is not None:
        container(variants).finish()
    common: ET.Element | None = None
    if groups is not None:
        group_reader = container(groups)
        common = group_reader.one("Common")
        group_reader.finish()
    actual: set[tuple[str, str]] = set()
    if common is not None:
        common_reader = container(common)
        for part in common_reader.take("CommonCorePart"):
            if (
                set(part.attrib) != {"OccId", "PartNumber", "Reference"}
                or part.get("PartNumber")
                or len(part)
                or (part.text or "").strip()
            ):
                refuse()
            member = part.get("OccId", ""), part.get("Reference", "")
            if member in actual:
                refuse()
            actual.add(member)
        common_reader.finish()
    if actual != expected:
        refuse()
