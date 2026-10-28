"""Classify only independently verified redundant design parameter assignments."""

from dataclasses import replace

from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.allegro import parameter_properties as shared
from plaineda.native.allegro.observation import Fields, Observation
from plaineda.native.allegro.source_reader import read_units


def normalize(observed: Observation) -> Observation:
    """Native move may materialize backing properties without changing parameters.

    Reuse the Footprint verifier: each assignment must match its live typed
    dynamic-shape parameter and its exact built-in dictionary. Parameter values
    and all per-object overrides remain in the complete Board comparison.
    """
    root = observed.object(observed.root)
    if not isinstance(root.properties, tuple):
        return observed
    assignments = tuple(
        pair
        for pair in root.properties
        if isinstance(pair, tuple) and len(pair) == 2 and pair[0] in shared.NAMES
    )
    if not assignments:
        return observed
    rows = dict(observed.inventory).get("property_definitions")
    if not isinstance(rows, tuple):
        raise PlainEDAError("BOARD_NATIVE_PROPERTIES_UNCLASSIFIED", "Missing parameter dictionary.")
    dictionaries: dict[str, Fields] = {}
    for row in rows:
        fields = Fields.from_native(row)
        name = fields.get("name")
        if isinstance(name, str):
            if name in dictionaries:
                raise PlainEDAError("BOARD_NATIVE_PROPERTIES_UNCLASSIFIED", "Duplicate dictionary.")
            dictionaries[name] = fields
    names: set[str] = set()
    for name, raw in assignments:
        if not isinstance(name, str) or name in names or name not in dictionaries:
            raise PlainEDAError("BOARD_NATIVE_PROPERTIES_UNCLASSIFIED", "Invalid backing property.")
        fields = dictionaries[name]
        if (
            set(dict(fields.entries))
            != {
                "name",
                "objType",
                "dataType",
                "objects",
                "range",
                "readOnly",
                "write",
                "units",
                "useCount",
            }
            or fields.get("objType") != "PropDict"
            or fields.get("useCount") != 0
            or isinstance(fields.get("useCount"), bool)
        ):
            raise PlainEDAError(
                "BOARD_NATIVE_PROPERTIES_UNCLASSIFIED", "Backing dictionary differs."
            )
        shared.verify(name, raw, fields, observed, read_units(observed))
        names.add(name)
    return replace(
        observed,
        objects=tuple(
            replace(
                item, properties=tuple(pair for pair in root.properties if pair not in assignments)
            )
            if item is root
            else item
            for item in observed.objects
        ),
        inventory=tuple(
            (key, tuple(row for row in rows if Fields.from_native(row).get("name") not in names))
            if key == "property_definitions"
            else (key, value)
            for key, value in observed.inventory
        ),
    )
