"""Resolved Footprint text positions retain their authored presentation owners."""

import io
import json
import shutil
from contextlib import redirect_stdout

import pytest

from plaineda.cli import main
from plaineda.core.document import dumps, freeze, load, sequence, table
from plaineda.footprint.package import read
from plaineda.footprint.sources import Sources

ASSEMBLY = "PACKAGE GEOMETRY/ASSEMBLY_TOP"
SILK = "PACKAGE GEOMETRY/SILKSCREEN_TOP"


def invoke(action, source, field=""):
    output = io.StringIO()
    with redirect_stdout(output):
        status = main([action, str(source), *([field] if field else []), "--json"])
    result = json.loads(output.getvalue())
    assert status == 0, result
    return result


def write(path, document):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dumps(table(freeze(document))), encoding="utf-8")


def authored(root, *, composed=True, duplicates=False):
    rows = [
        {
            "value": "SAME",
            "x": x,
            "y": 2,
            "rotation": 0,
            "mirrored": False,
            "layer": layer,
            "font_style": style,
        }
        for x, layer, style in [(9, SILK, "Z_STYLE"), (1, ASSEMBLY, "A_STYLE")]
    ]
    if duplicates:
        rows.append(dict(rows[0]))
    presentation = {
        "schema": "plaineda/footprint-text/1",
        "texts": rows,
        "font_styles": [
            {"name": name, "font": font, "height": 1, "line_spacing": 2, "width_scale_percent": 100}
            for name, font in [("Z_STYLE", "Arial"), ("A_STYLE", "Courier New")]
        ],
    }
    shared = root / "shared/presentation.toml"
    write(shared, {"profiles": {"normal": presentation}})
    text = {"ref": "shared/presentation.toml", "section": "profiles.normal"}
    if composed:
        text = {
            "compose": [
                {"source": "shared/presentation.toml", "section": "profiles.normal"},
                {
                    "set": {
                        'texts[layer="' + ASSEMBLY + '"].x': 4,
                        'font_styles[name="A_STYLE"].font': "Arial",
                    }
                },
            ]
        }
    write(
        root / "shared/artwork.toml",
        {
            "schema": "plaineda/artwork/1",
            "layer": ASSEMBLY,
            "units": "mm",
            "accuracy": 4,
            "entities": [
                {"kind": "CIRCLE", "geometry": {"type": "circle", "center": [0, 0], "radius": 2}}
            ],
        },
    )
    write(
        root / "footprint.toml",
        {
            "schema": "plaineda/footprint/1",
            "id": "public:labels",
            "name": "Equal labels",
            "requires": {"allegro_profile": "25.1-2025-s010"},
            "domains": {
                "design": {
                    "inline": {
                        "schema": "plaineda/footprint-design/1",
                        "units": "mm",
                        "accuracy": 4,
                        "design_type": "PACKAGE",
                        "extents": {"min_x": -10, "min_y": -10, "max_x": 10, "max_y": 10},
                    }
                },
                "text": text,
                "parameters": {
                    "inline": {
                        "schema": "plaineda/footprint-parameters/1",
                        "display": {"layers": {ASSEMBLY: {"color": 24}, SILK: {"color": 24}}},
                        "text_blocks": [],
                    }
                },
                "artwork": {
                    "inline": {
                        "schema": "plaineda/footprint-artwork/1",
                        "documents": [{"layer": ASSEMBLY, "ref": "shared/artwork.toml"}],
                    }
                },
            },
        },
    )
    return root / "footprint.toml"


@pytest.mark.parametrize("composed", [False, True])
@pytest.mark.parametrize("duplicates", [False, True])
def test_sorted_equal_labels_keep_field_owners_after_relocation(tmp_path, composed, duplicates):
    source = authored(tmp_path / "original", composed=composed, duplicates=duplicates)
    before = read(source)
    original_state = before.semantic_state
    shared_bytes = (source.parent / "shared/presentation.toml").read_bytes()
    relocated = tmp_path / "relocated"
    shutil.copytree(source.parent, relocated)
    shutil.rmtree(source.parent)
    source = relocated / "footprint.toml"
    invoke("validate", source)
    assert read(source).semantic_state == original_state
    state = invoke("inspect", source)
    texts = state["text"]["texts"]
    assert len(texts) == 2 + duplicates
    assert texts[0]["layer"] == ASSEMBLY
    assert [r["value"] for r in texts] == ["SAME"] * len(texts)
    assert [r["x"] for r in texts] == [4 if composed else 1, *([9] * (1 + duplicates))]
    for index, font in enumerate(["Arial" if composed else "Courier New", "Arial"]):
        result = invoke("why", source, f"text.font_styles[index={index}].font")
        assert result["value"] == font
        final = result["origins"][-1]
        assert final["category"] == (
            "compose-edit"
            if composed and index == 0
            else "compose-source"
            if composed
            else "shared-ref"
        )
        assert final["source"] == str(
            source if composed and index == 0 else relocated / "shared/presentation.toml"
        )
    for index in range(len(texts)):
        result = invoke("why", source, f"text.texts[index={index}].x")
        assert result["value"] == texts[index]["x"]
        final = result["origins"][-1]
        assert final["category"] == (
            "compose-edit"
            if composed and index == 0
            else "compose-source"
            if composed
            else "shared-ref"
        )
        assert final["source"] == str(
            source if composed and index == 0 else relocated / "shared/presentation.toml"
        )
        if composed and index == 0:
            assert final["operation"] == 2
        default = invoke("why", source, f"text.texts[index={index}].justify")
        assert default["value"] == "LEFT"
        assert default["origins"][-1]["category"] == "default/derived"
        assert "source" not in default["origins"][-1]
    for layer in (ASSEMBLY, SILK):
        color = invoke("why", source, f'parameters.display.layers."{layer}".color')
        assert color["value"] == 24
        assert color["origins"][-1]["category"] == "inline"
        assert color["origins"][-1]["source"] == str(source)
    assert (relocated / "shared/presentation.toml").read_bytes() == shared_bytes
    assert len(Sources.resolved(read(source)).texts) == len(texts)


@pytest.mark.parametrize("same_values", [False, True])
def test_selected_profile_and_equal_local_edits_keep_separate_owners(tmp_path, same_values):
    source = authored(tmp_path / "package", composed=True)
    shared = source.parent / "shared/presentation.toml"
    shared_document = load(shared)
    profile = table(table(shared_document.require("profiles")).require("normal"))
    rows = list(sequence(profile.require("texts")))
    rows[0] = table(rows[0]).with_field("index", 8)
    rows[1] = table(rows[1]).with_field("index", 2)
    if same_values:
        rows[1] = table(rows[1]).with_field("x", 4)
    styles = list(sequence(profile.require("font_styles")))
    if same_values:
        styles[1] = table(styles[1]).with_field("font", "Arial")
    profile = profile.with_field("texts", tuple(rows)).with_field("font_styles", tuple(styles))
    other = profile.with_field("texts", (table(rows[0]).with_field("x", -7),))
    shared.write_text(
        dumps(
            shared_document.with_field(
                "profiles", table(freeze({"normal": profile, "other": other}))
            )
        ),
        encoding="utf-8",
    )
    expected_bytes = shared.read_bytes()
    for field, expected in (("x", 4), ("y", 2), ("layer", ASSEMBLY), ("font_style", "A_STYLE")):
        structural = invoke("why", source, f"text.texts[index=0].{field}")
        natural = invoke("why", source, f'text.texts[layer="{ASSEMBLY}"].{field}')
        assert structural["value"] == natural["value"] == expected
        assert structural["origins"] == natural["origins"]
        final = structural["origins"][-1]
        assert final["source"] == str(source if field == "x" else shared)
        assert final["category"] == ("compose-edit" if field == "x" else "compose-source")
    font = invoke("why", source, "text.font_styles[index=0].font")
    assert font["value"] == "Arial"
    assert font["origins"][-1]["source"] == str(source)
    assert font["origins"][-1]["operation"] == 1
    assert shared.read_bytes() == expected_bytes
    resolved = Sources.resolved(read(source))
    first = resolved.write(tmp_path / "first", tmp_path / "state-first")
    shutil.rmtree(source.parent)
    second = Sources.resolved(read(first.root)).write(
        tmp_path / "second", tmp_path / "state-second"
    )
    assert read(first.root).semantic_state == read(second.root).semantic_state
    assert tuple(
        item.source_document() for item in Sources.resolved(read(second.root)).texts
    ) == tuple(item.source_document() for item in resolved.texts)
