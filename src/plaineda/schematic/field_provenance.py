"""Map indexed Page instance reads to their natural authored selectors."""

from plaineda.application import Loaded
from plaineda.core.composition import field_part, lookup, selector_parts
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, canonical_json, sequence, table
from plaineda.core.provenance import Provenance, explain
from plaineda.symbol.application import symbol_provenance


def provenance(value: Loaded, path: tuple[str, ...]) -> tuple[Provenance, ...]:
    graph, owner = value.graph, value.path
    if graph is None or owner is None:
        raise PlainEDAError("MISSING_SOURCE_CONTEXT", "Provenance requires a source closure.")
    value.snapshot.verify()
    root = graph.document(owner)
    if (
        len(path) >= 4
        and tuple(field_part(part)[0] for part in path[:4]) == ("symbols", "units", "views", "pins")
        and all(field_part(part)[1] for part in path[:4])
    ):
        return symbol_provenance(value, path)
    prefix: tuple[str, ...] = ()
    tail = path
    if value.source_type == "schematic":
        if not path or field_part(path[0])[0] != "pages" or not field_part(path[0])[1]:
            return explain(graph, root, path, owner)
        page = lookup(value.display, path[:1])
        rows = sequence(value.display.require("pages"))
        index = next((i for i, row in enumerate(rows) if row is page), None)
        if index is None:
            return explain(graph, root, path, owner)
        prefix, tail = path[:1], path[1:]
    if not tail or field_part(tail[0])[0] != "instances" or not field_part(tail[0])[1]:
        return explain(graph, root, path, owner)
    name, selector = field_part(tail[0])
    selected_field = field_part(tail[1])[0] if len(tail) > 1 else ""
    if selected_field not in {"at", "rotation", "mirror", "properties"}:
        return explain(graph, root, path, owner)
    display = value.display
    if prefix:
        display = table(lookup(display, prefix))
    selected = lookup(display, tail[:1])
    if selector:
        key, explicit, _ = selector_parts(selector)
        if explicit and key == "index" and isinstance(selected, Table):
            reference = selected.get("reference")
            if isinstance(reference, str):
                tail = (f"{name}[reference={canonical_json(reference)}]", *tail[1:])
    return explain(graph, root, (*prefix, *tail), owner)
