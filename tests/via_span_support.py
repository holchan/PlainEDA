"""Small real-source controls for Board via span readings and public evidence."""

import hashlib
import shutil
import tomllib
from decimal import Decimal
from pathlib import Path

from plaineda.core.document import dumps, freeze, table

FIXTURE = Path(__file__).parent / "fixtures/analysis/board-return-connectivity"
QUERY = "routing.vias[index=0].span_coverage"
CONTROLS = (
    ("clear", "2.4499", ("TOP",), "confirmed"),
    ("touch", "2.45", ("TOP",), "unverified"),
    ("overlap", "2.4501", ("TOP",), "unverified"),
    ("before-center", "2.7499", ("TOP",), "unverified"),
    ("at-center", "2.75", ("TOP",), "unverified"),
    ("past-center", "2.7501", ("TOP",), "unverified"),
    ("two-layer-flex", "2.7501", ("TOP", "BOTTOM"), "confirmed"),
)


def hashes(root):
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*")
        if p.is_file()
    }


def write(path, value):
    path.write_text(dumps(table(freeze(value))), encoding="utf-8")


def read(path):
    return tomllib.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)


def rectangle(left, bottom, right, top):
    return {
        "type": "path",
        "closed": True,
        "start": [Decimal(left), Decimal(bottom)],
        "segments": [
            {"kind": "line", "to": [Decimal(x), Decimal(y)]}
            for x, y in ((right, bottom), (right, top), (left, top), (left, bottom))
        ],
    }


def prepare(root, edge="2.45", layers=("TOP",), *, omitted=False):
    shutil.copytree(FIXTURE, root)
    package = root / "board-return-connectivity"
    technology = root / "coupon/board.sources/technology.toml"
    value = read(technology)
    value["stackups"] = [value["stackups"][0], {"name": "FLEX", "layers": layers}]
    value["zones"] = [
        {"name": "VIA_EDGE", "stackup": "FLEX", "boundary": rectangle("1.2", "6.5", edge, "7.3")}
    ]
    write(technology, value)
    write(
        package / "dc.toml",
        {
            "schema": "plaineda/analysis/1",
            "kind": "board-dc-drop",
            "board": "board.toml",
            "temperature": "20 degC",
            "source": {"positive": "J1.1", "negative": "J1.2", "voltage": "1 V"},
            "sink": {"positive": "J2.1", "negative": "J2.2", "current": "100 mA"},
        },
    )
    path = package / "board.toml"
    value = read(path)
    # The boundary coupon isolates the via from the separate BOTTOM return trace.
    value.pop("copper")
    value["routing"]["routes"].append(
        {
            "net": "GND",
            "layer": "BOTTOM",
            "start": [Decimal("3.04"), Decimal("6.9")],
            "width": Decimal("0.2"),
            "segments": [{"kind": "line", "to": [Decimal("22"), Decimal("6.9")]}],
        }
    )
    if omitted:
        value["routing"]["vias"][0].pop("from_layer")
        value["routing"]["vias"][0].pop("to_layer")
    write(path, value)
    return package, technology
