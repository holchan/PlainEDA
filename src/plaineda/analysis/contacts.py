"""Physical Board pin and net selection for analysis studies."""

from pathlib import Path

from plaineda.analysis.model import BoardContact
from plaineda.analysis.source import fail as _fail
from plaineda.analysis.source import load_board
from plaineda.analysis.source import required as _required
from plaineda.analysis.source import text as _text
from plaineda.board import model as board_model
from plaineda.core.document import Table, Value, freeze, sequence, table
from plaineda.core.source_graph import SourceGraph


def resolve_contact(
    value: Value,
    path: Path,
    field: str,
    board: board_model.Board,
    selector_map: dict[str, tuple[str, str]],
    nets: dict[str, tuple[str, ...]],
) -> BoardContact:
    selector = _text(value, path, field)
    selected = selector_map.get(selector)
    if selected is None:
        _fail(
            "CONTACT_NOT_FOUND",
            f"Board physical contact {selector!r} is not declared.",
            path,
            field,
            "Choose an existing component physical pin such as J1.1.",
        )
    refdes, pin = selected
    matches = [(name, members) for name, members in nets.items() if selector in members]
    if not matches:
        _fail(
            "CONTACT_NOT_CONNECTED",
            f"Board physical contact {selector!r} has no logical Net membership.",
            path,
            field,
            "Assign the physical pin to a named electrical Net before selecting it.",
        )
    if len(matches) != 1:
        _fail(
            "CONTACT_NET_AMBIGUOUS",
            f"Board physical contact {selector!r} belongs to multiple Nets.",
            path,
            field,
            "Keep one unambiguous logical Net membership for the physical pin.",
        )
    net, members = matches[0]
    return BoardContact(
        selector,
        refdes,
        pin,
        net,
        tuple(sorted(members, key=lambda value: (value.casefold(), value))),
    )


def resolve_contacts(
    row: Table,
    path: Path,
    prefix: str,
    board: board_model.Board,
    selector_map: dict[str, tuple[str, str]],
    nets: dict[str, tuple[str, ...]],
) -> tuple[BoardContact, BoardContact]:
    positive = resolve_contact(
        _required(row, "positive", path, prefix),
        path,
        f"{prefix}.positive",
        board,
        selector_map,
        nets,
    )
    negative = resolve_contact(
        _required(row, "negative", path, prefix),
        path,
        f"{prefix}.negative",
        board,
        selector_map,
        nets,
    )
    if positive.authored == negative.authored:
        _fail(
            "COINCIDENT_CONTACTS",
            "Positive and negative contacts must be distinct physical pins.",
            path,
            prefix,
            "Select two distinct Board contacts for the differential pair.",
        )
    if positive.net == negative.net:
        _fail(
            "SAME_NET_CONTACTS",
            "Positive and negative contacts must belong to distinct logical Nets.",
            path,
            prefix,
            "Select contacts on separate Board Nets for a differential quantity.",
        )
    return positive, negative


def load_board_nets(
    locator: str, path: Path, graph: SourceGraph
) -> tuple[Path, str, board_model.Board, dict[str, tuple[str, ...]]]:
    board_path, board = load_board(locator, path, graph)
    nets = {net.name: tuple(net.pins) for net in board.logical.nets}
    return board_path, locator, board, nets


def contact_document(contact: BoardContact) -> Table:
    result = table(
        freeze(
            {
                "contact": contact.authored,
                "refdes": contact.refdes,
                "pin": contact.pin,
                "net": contact.net,
                "members": contact.members,
            }
        )
    )

    return result.with_field("logical_pin", contact.logical_pin) if contact.logical_pin else result


def describe_pair(value: Value) -> str:
    item = table(value)
    positive, negative = table(item.require("positive")), table(item.require("negative"))
    detail = f"{positive.require('contact')} (+), {negative.require('contact')} (-)"
    if item.get("occurrence") is not None:
        detail += " at " + " / ".join(str(p) for p in sequence(item.require("occurrence")))
        detail += f" ({positive.require('logical_pin')} +, {negative.require('logical_pin')} -)"
    return detail
