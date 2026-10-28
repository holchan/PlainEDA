"""Adapt established Footprint schema/default authority to application reference."""

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, freeze, table
from plaineda.core.source_reference import ReferenceRequest


def provide(request: ReferenceRequest) -> Table:
    from plaineda.application import registry
    from plaineda.footprint.package import DOMAINS, blank
    from plaineda.footprint.schema import schemas

    if request.schema:
        tag = (
            request.schema
            if request.schema.startswith("plaineda/")
            else (
                "plaineda/artwork/1"
                if request.schema == "drawing"
                else f"plaineda/footprint-{request.schema}/1"
                if request.schema != "footprint"
                else "plaineda/footprint/1"
            )
        )
        selected = next((value for key, value in schemas() if key == tag), None)
        if selected is None:
            raise PlainEDAError("UNKNOWN_SECTION", "Unknown Footprint section.", request.schema)
        return selected
    if request.blank:
        return blank(request.blank).without("source")
    return table(
        freeze(
            {
                "domain": "footprint",
                "sections": list(DOMAINS),
                "schema": "plaineda/footprint/1",
                "padstack_schema": "plaineda/footprint-padstack/1",
            }
        )
    ).with_field("sources", registry().describe("footprint").require("sources"))
