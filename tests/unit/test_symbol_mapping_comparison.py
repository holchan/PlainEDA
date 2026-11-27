"""Public Symbol comparison keys explicit devices without changing authored order."""

from copy import deepcopy
from dataclasses import replace
from decimal import getcontext

import pytest

from plaineda.application import Context, registry
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, table
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.core.transactions import content_digest
from plaineda.native.capture.mapping import (
    device_for,
    native_device_for,
    resolve_native_device,
    unit_for_device,
)
from plaineda.symbol.engine import load as load_symbol
from plaineda.symbol.engine import load_collection, write_collection, write_source
from plaineda.symbol.model import Library, Unit, select_mapping


def example():
    return {
        "schema": "plaineda/symbol/1",
        "id": "part",
        "name": "Part",
        "units": [
            {
                "schema": "plaineda/symbol-unit/1",
                "id": "A",
                "pins": [
                    {"id": "p", "name": "P", "position": 0, "start": [0, 0], "hotspot": [1, 0]},
                    {"id": "q", "name": "Q", "position": 1, "start": [0, 1], "hotspot": [1, 1]},
                ],
            }
        ],
        "mappings": [
            {
                "unit": "A",
                "designator": "D",
                "numbers": [{"position": 0, "number": ' "PAD 1" '}, {"position": 1, "number": ""}],
                "swaps": [{"position": 0, "group": 2}, {"position": 1, "group": 0}],
                "excluded": [1],
            },
            {
                "unit": "A",
                "designator": "E",
                "numbers": [{"position": 0, "number": "2"}, {"position": 1, "number": "3"}],
            },
        ],
    }


def write(path, document):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dumps(table(freeze(document))), encoding="utf8")
    return path


def source(root, original, unit_kind="inline", collection_kind="standalone"):
    document = deepcopy(original)
    if unit_kind != "inline":
        units = []
        for index, unit in enumerate(document["units"]):
            filename = f"unit-{index}.toml"
            write(root / filename, unit)
            units.append(
                {"compose": [{"source": filename}]}
                if unit_kind == "compose"
                else {unit_kind: filename}
            )
        document["units"] = units
    if collection_kind != "standalone":
        member = document
        if collection_kind != "inline":
            write(root / "symbol.toml", document)
            member = {collection_kind: "symbol.toml"}
        document = {"schema": "plaineda/collection/1", "domain": "symbol", "symbols": [member]}
    return write(root / "source.toml", document)


def compare(root, before, after, **kwargs):
    getcontext().clear_flags()
    paths = [
        source(root / side, doc, **kwargs) for side, doc in (("left", before), ("right", after))
    ]
    raw = {p.resolve(): p.read_bytes() for p in root.rglob("*.toml")}
    left, right, changes = registry().diff(*paths, Context(EMPTY_RESOLVER))
    for loaded, path in zip((left, right), paths, strict=True):
        loaded.snapshot.verify()
        expected = {p: content_digest(p) for p in raw if p.is_relative_to(path.parent.resolve())}
        assert {item.path: item.digest for item in loaded.snapshot.inputs} == expected
    assert {p: p.read_bytes() for p in raw} == raw
    assert not any(getcontext().flags.values())
    return left, right, changes


@pytest.mark.parametrize("numbering", (0, 1, 2))
@pytest.mark.parametrize("unit_kind", ("inline", "file", "ref", "compose"))
@pytest.mark.parametrize("collection_kind", ("standalone", "inline", "file", "ref"))
def test_explicit_device_permutations_are_equivalent(
    tmp_path, numbering, unit_kind, collection_kind
):
    before = example()
    before["numbering"] = numbering
    after = deepcopy(before)
    after["mappings"].reverse()
    left, right, changes = compare(
        tmp_path, before, after, unit_kind=unit_kind, collection_kind=collection_kind
    )
    assert changes == ()
    assert left.document != right.document
    digests = []
    for side, expected in (("left", ("D", "E")), ("right", ("E", "D"))):
        path = tmp_path / side / "source.toml"
        resolved = load_collection(path)
        digests.append(resolved.semantic_digest)
        symbol = resolved.value.symbols[0]
        assert tuple(mapping.designator for mapping in symbol.mappings) == expected
        for key, numbers, excluded in (
            ("D", ((0, ' "PAD 1" '), (1, "")), (1,)),
            ("E", ((0, "2"), (1, "3")), ()),
        ):
            mapping = select_mapping(symbol, "A", key)
            assert mapping.numbers == numbers
            assert mapping.excluded == excluded
            assert device_for(symbol, "A", key) == key
            assert unit_for_device(symbol, key).id == "A"
            if numbering == 0:
                slot = native_device_for(symbol, "A", key)
                assert resolve_native_device(symbol, slot) == (mapping, key)
    assert digests[0] != digests[1]


@pytest.mark.parametrize("field", ("number", "blank", "swaps", "excluded", "designator", "unit"))
def test_literal_mapping_changes_remain_distinct(tmp_path, field):
    before = example()
    after = deepcopy(before)
    mapping = after["mappings"][0]
    if field == "number":
        mapping["numbers"][0]["number"] = '"PAD 1"'
    elif field == "blank":
        mapping["numbers"].pop()
    elif field == "swaps":
        mapping["swaps"][1]["group"] = 3
    elif field == "excluded":
        mapping["excluded"] = []
    elif field == "designator":
        mapping["designator"] = "D "
    else:
        for doc in (before, after):
            doc["units"].append({**deepcopy(doc["units"][0]), "id": "B"})
            doc["mappings"].append({"unit": "B", "designator": "F"})
        mapping["unit"] = "B"
    after["mappings"].reverse()
    assert compare(tmp_path, before, after)[2]


@pytest.mark.parametrize("numbering", (0, 1))
@pytest.mark.parametrize("mixed", (False, True))
def test_implicit_device_order_remains_meaningful(tmp_path, numbering, mixed):
    before = example()
    before["numbering"] = numbering
    before["units"].append({**deepcopy(before["units"][0]), "id": "B"})
    before["mappings"][1]["unit"] = "B"
    before["mappings"][0]["designator"] = ""
    before["mappings"][1]["designator"] = "E" if mixed else ""
    after = deepcopy(before)
    after["mappings"].reverse()
    assert compare(tmp_path, before, after)[2]
    left = load_symbol(tmp_path / "left/source.toml").value
    right = load_symbol(tmp_path / "right/source.toml").value
    assert select_mapping(left, "A") == select_mapping(right, "A")
    assert device_for(left, "A") != device_for(right, "A")


def test_unit_order_remains_meaningful(tmp_path):
    before = example()
    before["units"].append({**deepcopy(before["units"][0]), "id": "B"})
    before["mappings"][1]["unit"] = "B"
    after = deepcopy(before)
    after["units"].reverse()
    after["mappings"].reverse()
    assert compare(tmp_path, before, after)[2]


@pytest.mark.parametrize("field", ("designator", "numbers", "swaps", "excluded", "implicit"))
def test_duplicate_keys_remain_refused(tmp_path, field):
    document = example()
    mapping = document["mappings"][0]
    if field == "designator":
        document["mappings"].append(deepcopy(mapping))
    elif field == "implicit":
        mapping["designator"] = ""
    else:
        mapping[field].append(deepcopy(mapping[field][0]))
    with pytest.raises(PlainEDAError) as caught:
        registry().load(source(tmp_path, document), Context(EMPTY_RESOLVER))
    assert caught.value.diagnostic.code == (
        "INVALID_PHYSICAL_MAPPING" if field == "implicit" else "DUPLICATE_ID"
    )


@pytest.mark.parametrize("multipart", (False, True))
@pytest.mark.parametrize("library", (False, True))
def test_relocated_writer_fixed_point_preserves_mapping_order(tmp_path, multipart, library):
    document = example()
    document["mappings"].reverse()
    symbol = load_symbol(source(tmp_path / "original", document, unit_kind="compose")).value
    if multipart:
        unit = symbol.units[0]
        unit = replace(unit, views=(*unit.views, replace(unit.views[0], name="convert")))
        symbol = replace(
            symbol,
            units=(unit, Unit("B", unit.views)),
            mappings=(*symbol.mappings, replace(symbol.mappings[0], unit="B", designator="F")),
        )
    first, second = tmp_path / "first/source.toml", tmp_path / "relocated/source.toml"
    if library:
        write_collection(Library((symbol,)), first)
        reloaded = load_collection(first).value.symbols[0]
        write_collection(Library((reloaded,)), second)
    else:
        write_source(symbol, first)
        reloaded = load_symbol(first).value
        write_source(reloaded, second)
    assert reloaded == symbol == load_collection(second).value.symbols[0]
    assert tuple(m.designator for m in reloaded.mappings) == (
        ("E", "D", "F") if multipart else ("E", "D")
    )
    assert {p.relative_to(first.parent): p.read_bytes() for p in first.parent.rglob("*.toml")} == {
        p.relative_to(second.parent): p.read_bytes() for p in second.parent.rglob("*.toml")
    }
    reordered = replace(symbol, mappings=tuple(reversed(symbol.mappings)))
    third = tmp_path / "reordered/symbol.toml"
    if library:
        write_collection(Library((reordered,)), third)
    else:
        write_source(reordered, third)
    assert registry().diff(first, third, Context(EMPTY_RESOLVER))[2] == ()
