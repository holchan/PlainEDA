import io
import json
import shutil
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from plaineda.application import Context, registry
from plaineda.cli import main
from plaineda.core.composition import field_path
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.core.source_graph import ImportedOrigin, source
from tests.support import temporary_directory

FIRST = 'pins[number="P.1"].x'
INNER_SET = f"[[compose]]\nset = {{ '{FIRST}' = 11 }}\n"
OUTER_SET = INNER_SET.replace("11", "99")
LATE = '[[compose]]\nsource = "pins.toml"\ninclude = ["schema"]\n'


def cli(*args):
    with redirect_stdout(io.StringIO()) as output:
        status = main([*(str(arg) for arg in args), "--json"])
    result = json.loads(output.getvalue())
    assert status == 0, result
    return result


@pytest.fixture
def package():
    with temporary_directory() as root:
        (root / "layers/preset").mkdir(parents=True)
        (root / "footprint.toml").write_text(
            'schema = "plaineda/footprint/1"\nid = "footprint:probe-pair"\n'
            'name = "Probe pair"\n[requires]\nallegro_profile = "25.1-2025-s010"\n'
            '[domains]\npins = { file = "layers/outer.toml" }\n'
            '[domains.design]\nschema = "plaineda/footprint-design/1"\n'
            'units = "mm"\naccuracy = 4\ndesign_type = "PACKAGE"\n'
            "extents = { min_x = -110, max_x = 110, min_y = -10, max_y = 10 }\n"
            '[[domains.padstacks]]\nschema = "plaineda/footprint-padstack/1"\n'
            'name = "PROBE"\nusage = "SMD"\ndrill = { kind = "NONE" }\n'
            'pads = [{ selector = "TOP", category = "REGULAR", shape = "CIRCLE", '
            "diameter = 2, offset_x = 0, offset_y = 0 }]\n",
            encoding="utf-8",
        )
        pins = 'schema = "plaineda/footprint-pins/1"\n'
        for number, x, y in (("Z.2", 22, 2), ("P.1", 11, 1)):
            pins += (
                f'[[pins]]\nkind = "NUMBERED"\nnumber = "{number}"\n'
                f'padstack = "PROBE"\nx = {x}\ny = {y}\n'
            )
        for path in ("layers/preset/pins.toml", "layers/pins.toml"):
            (root / path).write_text(pins, encoding="utf-8")
        write_stream(root / "layers/preset/inner.toml", "pins.toml", INNER_SET)
        write_stream(root / "layers/outer.toml", "preset/inner.toml", OUTER_SET + LATE)
        yield root


def write_stream(path, provider, edits=""):
    path.write_text(
        'schema = "plaineda/composition/1"\ndomain = "pins"\n'
        f'[[compose]]\nsource = "{provider}"\n' + edits,
        encoding="utf-8",
    )


def reading(root, value, *options, index=0, field="x"):
    manifest = root / "footprint.toml"
    number = ("P.1", "Z.2")[index]
    indexed = cli("why", manifest, f"pins.pins[index={index}].{field}", *options)
    keyed = cli("why", manifest, f'pins.pins[number="{number}"].{field}', *options)
    assert indexed["value"] == keyed["value"] == value
    assert indexed["origins"] == keyed["origins"]
    return keyed["origins"]


def owner(events, path, category, operation=None):
    final = events[-1]
    assert Path(final["source"]) == path
    assert final["category"] == category
    assert final["field"].replace('"', "") == "pins.pins[number=P.1].x"
    if operation is not None:
        assert final["operation"] == operation


@pytest.mark.parametrize(
    "filtered", [LATE, LATE.replace('include = ["schema"]', 'exclude = ["pins"]'), ""]
)
@pytest.mark.parametrize(
    "relationship",
    ['{ file = "layers/outer.toml" }', '"layers/outer.toml"', '{ ref = "layers/outer.toml" }'],
)
def test_outer_writer_survives_filtered_source(package, filtered, relationship):
    manifest = package / "footprint.toml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace(
            '{ file = "layers/outer.toml" }', relationship
        ),
        encoding="utf-8",
    )
    outer = package / "layers/outer.toml"
    write_stream(outer, "preset/inner.toml", OUTER_SET + filtered)
    events = reading(package, 99)
    owner(events, outer, "compose-edit", 1)
    assert all(event.get("source") != str(package / "layers/pins.toml") for event in events)
    inherited = reading(package, 22, index=1)
    assert Path(inherited[-1]["source"]) == package / "layers/preset/pins.toml"
    assert all(event["category"] != "compose-edit" for event in inherited)
    with redirect_stdout(io.StringIO()) as output:
        status = main(["why", str(manifest), "pins.pins[index=0].x"])
    assert status == 0
    assert str(outer) in output.getvalue().splitlines()[-1]
    assert "operation 1" in output.getvalue().splitlines()[-1]


def test_equal_valued_writers_have_distinct_ownership(package):
    outer = package / "layers/outer.toml"
    inner = package / "layers/preset/inner.toml"
    base = inner.with_name("pins.toml")
    write_stream(outer, "preset/inner.toml")
    owner(reading(package, 11), inner, "compose-edit", 1)
    semantic = cli("validate", package / "footprint.toml")["semantic_digest"]
    write_stream(inner, "pins.toml")
    owner(reading(package, 11), base, "compose-source")
    assert cli("validate", package / "footprint.toml")["semantic_digest"] == semantic
    write_stream(outer, "preset/inner.toml", INNER_SET + INNER_SET + LATE)
    owner(reading(package, 11), outer, "compose-edit", 2)
    assert cli("validate", package / "footprint.toml")["semantic_digest"] == semantic
    write_stream(outer, "preset/inner.toml", OUTER_SET + INNER_SET + LATE)
    owner(reading(package, 11), outer, "compose-edit", 2)


@pytest.mark.parametrize("projection", ['"pins"', "'pins[number=\"P.1\"]'"])
def test_contributing_source_takes_ownership(package, projection):
    outer = package / "layers/outer.toml"
    write_stream(outer, "preset/inner.toml", OUTER_SET + LATE.replace('"schema"', projection))
    owner(reading(package, 11), package / "layers/pins.toml", "compose-source", 2)
    reading(package, 1, field="y")


def test_library_uses_selected_manifest_relationship(package):
    library = package / "catalog"
    shutil.copytree(package / "layers", library / "layers")
    shutil.copyfile(package / "footprint.toml", library / "footprint.toml")
    manifest = library / "footprint.toml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace(
            "layers/outer.toml", "layers/preset/inner.toml"
        ),
        encoding="utf-8",
    )
    index = library / "plaineda-library.toml"
    index.write_text(
        'schema = "plaineda/library-index/1"\n'
        'artifacts = [{ id = "footprint:probe-pair", path = "footprint.toml" }]\n',
        encoding="utf-8",
    )
    outer = package / "layers/outer.toml"
    write_stream(outer, "footprint@parts:probe-pair#pins", LATE)
    options = ("--library", f"parts={library}")
    selected = library / "layers/preset/inner.toml"
    owner(reading(package, 11, *options), selected, "compose-edit", 1)
    write_stream(package / "layers/preset/inner.toml", "pins.toml", OUTER_SET)
    reading(package, 11, *options)
    write_stream(selected, "pins.toml", OUTER_SET)
    owner(reading(package, 99, *options), selected, "compose-edit", 1)
    inputs = cli("validate", package / "footprint.toml", *options)["inputs"]
    assert {Path(row["path"]) for row in inputs} == {
        package / "footprint.toml",
        outer,
        package / "layers/pins.toml",
        index,
        manifest,
        selected,
        selected.with_name("pins.toml"),
    }


@pytest.mark.parametrize("provider", ["layers/preset/pins.toml", "layers/pins.toml"])
def test_captured_query_refuses_changed_effective_or_filtered_input(package, provider):
    selected = registry()
    captured = selected.load(package / "footprint.toml", Context(EMPTY_RESOLVER), portable=True)
    target = package / provider
    target.write_text(
        target.read_text(encoding="utf-8").replace("x = 22", "x = 23"), encoding="utf-8"
    )
    with pytest.raises(PlainEDAError) as raised:
        selected.read(captured, field_path("pins.pins[index=0].x"))
    assert raised.value.diagnostic.code == "INPUT_CHANGED"
    assert Path(raised.value.diagnostic.location) == target
    reading(package, 99)
    reading(package, 23 if "preset" in provider else 22, index=1)


def test_stream_local_origins_preserve_aggregate_history(package):
    captured = registry().load(package / "footprint.toml", Context(EMPTY_RESOLVER), portable=True)
    graph = captured.graph
    assert graph is not None
    outer = package / "layers/outer.toml"
    relationship = source(graph.document(outer))
    _, origins = graph.composition_resolution(relationship, outer)
    assert len(captured.origins) > len(origins) == 3
    assert [origin.operation for origin in origins] == [0, 1, 2]
    imported = origins[-1]
    assert isinstance(imported, ImportedOrigin)
    assert imported.document is not None and imported.document.get("pins") is None
    assert imported.source_owner == outer
    assert any(
        origin.source == str(package / "layers/preset/inner.toml") for origin in captured.origins
    )
