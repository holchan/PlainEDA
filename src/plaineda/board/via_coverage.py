"""Board-only via coverage readings from the shared bounded contact geometry."""

from decimal import MAX_EMAX, MIN_EMIN, Context, DecimalException, Inexact, Rounded, localcontext

from plaineda.board import model
from plaineda.board.conductor_coverage import CoverageUnavailable, land_coverage, via_metals
from plaineda.core.document import Table, canonical_json, freeze, table


def span_coverage(board: model.Board, via: model.Via, owner: str) -> Table:
    """Explain a declared span; absent or unsupported facts remain unverified."""
    recipe_field = f"padstacks[name={canonical_json(via.padstack)}]"
    fields = [owner + suffix for suffix in (".at", ".from_layer", ".to_layer", ".padstack")]
    fields.extend((recipe_field + ".drill", recipe_field + ".pads"))
    result: dict[str, object] = {
        "declared_span": {
            key: layer
            for key, layer in (("from_layer", via.from_layer), ("to_layer", via.to_layer))
            if layer
        },
        "at": (via.at.x, via.at.y),
        "unit": board.units.name,
        "basis": "bounded-land-and-bore-stackup-coverage",
        "status": "unverified",
        "required_lands": (),
    }
    missing = tuple(
        key
        for key, layer in (("from_layer", via.from_layer), ("to_layer", via.to_layer))
        if not layer
    )
    if missing:
        result["missing_span_fields"] = missing
    try:
        context = Context(prec=200, Emin=MIN_EMIN, Emax=MAX_EMAX)
        context.traps[Inexact] = True
        context.traps[Rounded] = True
        with localcontext(context):
            metals = via_metals(board, via, owner)
            lands: list[dict[str, object]] = []
            for metal in metals:
                decision = land_coverage(board, metal)
                contributing = list(decision.fields)
                contributing.extend(
                    f"technology.stackups[name={canonical_json(name)}].layers"
                    for name in decision.stackups
                )
                for index in decision.zones:
                    contributing.extend(
                        (
                            f"technology.zones[index={index}].boundary",
                            f"technology.zones[index={index}].stackup",
                        )
                    )
                fields.extend(contributing)
                lands.append(
                    {
                        "layer": metal.layer,
                        "status": "unverified" if decision.fields else "confirmed",
                        "stackups": decision.stackups,
                        "extent": metal.box,
                        "fields": tuple(dict.fromkeys(contributing)),
                    }
                )
            result["required_lands"] = lands
            result["status"] = (
                "unverified"
                if any(land["status"] == "unverified" for land in lands)
                else "confirmed"
            )
            if result["status"] == "unverified":
                result["reason"] = "stackup-coverage-unverified"
    except CoverageUnavailable as error:
        result["reason"] = error.reason
        fields.extend(error.fields)
        if error.reason == "unresolved-span":
            fields.insert(0, owner)
    except DecimalException:
        result["reason"] = "exact-arithmetic-unavailable"
    if result["status"] == "unverified":
        result["repair"] = (
            "Resolve the declared span, REGULAR land/bore geometry and local "
            "stackup layer lists at the cited sources."
        )
    result["fields"] = tuple(dict.fromkeys(fields))
    return table(freeze(result))
