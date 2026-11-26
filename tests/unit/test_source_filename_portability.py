"""Natural keys remain unchanged when their split filenames need escaping."""

import shutil

import pytest

from plaineda.core.document import dumps
from plaineda.core.source_encoding import filenames
from plaineda.core.values import CanonicalPath
from plaineda.symbol.engine import load, write_source
from plaineda.symbol.model import Symbol, Unit, View
from plaineda.symbol.source import source_data


@pytest.mark.parametrize("name", ["CON", "CON.convert", "aux.part", "COM1.alt", "NUL.x", "LPT9.x"])
def test_reserved_basename_and_extension_generate_portable_stable_filenames(name):
    first = filenames((("unit", name), ("other", "ordinary")))
    reordered = filenames((("new", "another"), ("other", "ordinary"), ("unit", name)))
    assert first == {key: reordered[key] for key in first}
    assert first["other"] == "ordinary.toml"
    assert first["unit"].startswith("source-")
    assert CanonicalPath(first["unit"]).value == first["unit"]


@pytest.mark.parametrize("key", ["CON", "CON.convert", "aux.part", "COM1.alt"])
def test_accepted_multiview_unit_key_roundtrips_and_relocates(key, tmp_path):
    value = Symbol("part", "Part", (Unit(key, (View("normal"), View("convert"))),))
    authored = tmp_path / "authored.toml"
    authored.write_text(dumps(source_data(value)), encoding="utf-8")
    assert load(authored).value == value
    first = tmp_path / "first/symbol.toml"
    write_source(load(authored).value, first)
    assert load(first).value == value
    second = tmp_path / "second/symbol.toml"
    write_source(load(first).value, second)
    snapshot = {p.relative_to(first.parent): p.read_bytes() for p in first.parent.rglob("*.toml")}
    assert snapshot == {
        p.relative_to(second.parent): p.read_bytes() for p in second.parent.rglob("*.toml")
    }
    relocated = tmp_path / "relocated"
    shutil.move(second.parent, relocated)
    shutil.rmtree(first.parent)
    authored.unlink()
    assert load(relocated / "symbol.toml").value == value


def test_escaped_collisions_and_explicit_reserved_paths_still_refuse():
    from plaineda.core.diagnostics import PlainEDAError

    name = filenames((("unit", "CON.convert"),))["unit"]
    with pytest.raises(PlainEDAError) as caught:
        filenames((("unit", "CON.convert"), ("literal", name[:-5])))
    assert caught.value.diagnostic.code == "SOURCE_FILENAME_COLLISION"
    with pytest.raises(PlainEDAError) as caught:
        filenames((("unit", "CON.convert"),), reserved=(name,))
    assert caught.value.diagnostic.code == "SOURCE_FILENAME_COLLISION"
