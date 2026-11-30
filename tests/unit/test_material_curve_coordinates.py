"""Material curves use temperature and frequency as their independent axes."""

import hashlib
import io
import json
import shutil
from contextlib import redirect_stdout
from decimal import Decimal as D
from decimal import getcontext
from pathlib import Path

import pytest

from plaineda.cli import main
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, load, loads, table
from plaineda.core.source_graph import SourceGraph
from plaineda.footprint.materials import MODEL_COLUMNS, SWITCHED_MODELS, Library, Material, Model
from plaineda.footprint.package import read
from plaineda.native.allegro import materials as codec


def source_text(kind, rows, name="Measured foil"):
    return (
        'schema = "plaineda/footprint-materials/1"\n'
        f'[[materials]]\nname = "{name}"\nflags = []\n'
        f'[[materials.models]]\ntype = "{kind}"\nrows = {rows}\n'
    )


def xml_payload(kind, rows):
    tag = {"metal": "Metal", "dielectric": "Dielectric"}[kind]
    return (
        '<Cadence_Material_Lib Version="1.050"><Material name="Measured foil">'
        f"<{tag}><Model>{rows}</Model></{tag}></Material></Cadence_Material_Lib>"
    ).encode()


@pytest.mark.parametrize("kind", ["metal", "dielectric"])
@pytest.mark.parametrize("same_dependent", [False, True])
@pytest.mark.parametrize("coordinates", [("40", "40.0"), ("4e1", "40.00"), ("-0.0", "0")])
@pytest.mark.parametrize("route", ["typed", "source", "xml"])
def test_duplicate_independent_coordinate_is_refused(kind, same_dependent, coordinates, route):
    first = [coordinates[0], "4.2"] + (["0.02"] if kind == "dielectric" else [])
    second = [coordinates[1], "4.2" if same_dependent else "4.1"] + (
        ["0.02"] if kind == "dielectric" else []
    )
    getcontext().clear_flags()
    with pytest.raises(PlainEDAError) as caught:
        if route == "typed":
            Model(kind, (tuple(map(D, first)), tuple(map(D, second))))
        elif route == "source":
            rows = "[" + ",".join("[" + ",".join(row) + "]" for row in (first, second)) + "]"
            Library.read(loads(source_text(kind, rows)))
        else:
            codec.read(xml_payload(kind, " ".join(first) + "\n" + " ".join(second)))
    diagnostic = caught.value.diagnostic
    assert diagnostic.code == "DUPLICATE_MATERIAL_COORDINATE"
    assert kind in diagnostic.message
    assert ("temperature" if kind == "metal" else "frequency") in diagnostic.message
    assert ("0" if coordinates[1] == "0" else "40") in diagnostic.message
    if route != "typed":
        assert diagnostic.location == f"material[name=Measured foil].model[type={kind}]"
    assert not any(getcontext().flags.values())


@pytest.mark.parametrize(
    ("kind", "column"),
    [("metal", 0), ("metal", 1), ("dielectric", 0), ("dielectric", 1), ("dielectric", 2)],
)
@pytest.mark.parametrize("bad", ["NaN", "sNaN", "Infinity", "-Infinity"])
def test_typed_and_xml_nonfinite_values_remain_refused(kind, bad, column):
    row = ["40", "4.2"] + (["0.02"] if kind == "dielectric" else [])
    row[column] = bad
    getcontext().clear_flags()
    with pytest.raises(PlainEDAError):
        Model(kind, (tuple(map(D, row)),))
    with pytest.raises(PlainEDAError):
        codec.read(xml_payload(kind, " ".join(row)))
    assert not any(getcontext().flags.values())


@pytest.mark.parametrize("bad", ["nan", "inf", "-inf"])
@pytest.mark.parametrize("kind", ["metal", "dielectric"])
def test_raw_source_nonfinite_values_remain_refused(kind, bad):
    rows = f"[[40, {bad}" + (", 0.02" if kind == "dielectric" else "") + "]]"
    getcontext().clear_flags()
    with pytest.raises(PlainEDAError):
        Library.read(loads(source_text(kind, rows)))
    assert not any(getcontext().flags.values())


@pytest.mark.parametrize("kind", sorted(set(MODEL_COLUMNS) - {"metal", "dielectric"}))
def test_unrelated_model_coordinates_retain_existing_semantics(kind):
    row = tuple(D(40) for _ in range(MODEL_COLUMNS[kind]))
    model = Model(
        kind,
        (row, row),
        False if kind in SWITCHED_MODELS else None,
        D(20) if kind == "cte" else None,
    )
    state = Library((Material("Other model", (), (model,)),))
    assert Library.read(loads(dumps(state.document()))) == state
    assert codec.read(codec.write(state)) == state


def test_literal_valid_curves_preserve_order_coefficients_and_material_scope(tmp_path):
    metal = ((D(80), D("57000000.125")), (D(40), D("58000000.250")))
    dielectric = ((D(1000), D("4.2"), D("0.02")), (D(40), D("4.2"), D("0.03")))
    expected = Library(
        (
            Material("Measured foil", (), (Model("metal", metal), Model("dielectric", dielectric))),
            Material("Second foil", (), (Model("metal", ((D(40), D(60000000)),)),)),
        )
    )
    raw = source_text("metal", "[[80, 57000000.125], [40, 58000000.250]]") + (
        '[[materials.models]]\ntype = "dielectric"\n'
        "rows = [[1000, 4.2, 0.02], [40, 4.2, 0.03]]\n"
        '[[materials]]\nname = "Second foil"\nflags = []\n'
        '[[materials.models]]\ntype = "metal"\nrows = [[40, 60000000]]\n'
    )
    original = tmp_path / "original" / "materials.toml"
    original.parent.mkdir()
    original.write_text(raw, encoding="utf-8")
    source_hash = hashlib.sha256(original.read_bytes()).hexdigest()
    source_bytes = original.read_bytes()
    snapshot_hash = hashlib.sha256(
        bytes(8) + len(source_bytes).to_bytes(8, "big") + source_bytes
    ).hexdigest()
    getcontext().clear_flags()
    resolved = SourceGraph().resolve(original, Library.read)
    assert resolved.value == expected
    assert resolved.snapshot.inputs[0].digest == snapshot_hash
    resolved.snapshot.verify()
    assert hashlib.sha256(original.read_bytes()).hexdigest() == source_hash
    canonical = dumps(expected.document())
    relocated = tmp_path / "relocated" / "materials.toml"
    relocated.parent.mkdir()
    relocated.write_text(canonical, encoding="utf-8")
    original.unlink()
    rebuilt = SourceGraph(portable=True).resolve(relocated, Library.read)
    assert rebuilt.value == expected
    assert rebuilt.snapshot.inputs[0].path == relocated.resolve()
    assert len(rebuilt.snapshot.inputs) == 1
    rebuilt.snapshot.verify()
    assert dumps(rebuilt.value.document()) == canonical
    payload = codec.write(expected)
    literal_xml = (
        b'<Cadence_Material_Lib Version="1.050"><Material name="Measured foil">'
        b"<Metal><Model>80 57000000.125\n40 58000000.250</Model></Metal>"
        b"<Dielectric><Model>1000 4.2 0.02\n40 4.2 0.03</Model></Dielectric>"
        b'</Material><Material name="Second foil">'
        b"<Metal><Model>40 60000000</Model></Metal>"
        b"</Material></Cadence_Material_Lib>"
    )
    assert codec.read(literal_xml) == expected
    assert codec.read(payload) == expected
    assert codec.write(codec.read(payload)) == payload
    assert Library.read(load(relocated)) == expected
    assert expected.materials[0].models[0].rows == dielectric
    assert expected.materials[0].models[1].rows == metal
    assert not any(getcontext().flags.values())


def test_characterized_factory_profile_remains_exact():
    getcontext().clear_flags()
    profile = codec.defaults()
    assert Library.read(loads(dumps(profile.document()))) == profile
    assert codec.read(codec.write(profile)) == profile
    assert profile.delta(profile) == Library()
    assert not any(getcontext().flags.values())


def material_cli(*arguments):
    output = io.StringIO()
    with redirect_stdout(output):
        status = main([*map(str, arguments), "--json"])
    return status, json.loads(output.getvalue(), parse_float=D)


def material_package(root, *, relation="file", reverse=False, mutation=""):
    shutil.copytree(Path(__file__).resolve().parents[2] / "docs/examples/footprint/blank", root)
    materials = [
        Material(
            "FR4", ("Used",),
            (
                Model("metal", ((D(30), D(123)),)),
                Model("dielectric", ((D(1000000000), D("4.2"), D("0.02")),)),
            ),
            D("0.1"), "mm",
        ),
        Material(
            "Foil", (),
            (Model("metal", ((D(20), D(58000000)), (D(80), D(57000000)))),),
        ),
    ]
    document = Library(tuple(materials), ("Z_removed", "A_removed")).document()
    # Author a deliberately noncanonical declaration and model order.
    rows = list(document.require("materials"))
    rows = [row.with_field("models", tuple(reversed(row.require("models")))) for row in rows]
    if mutation == "conductivity":
        foil = rows[0]
        model = foil.require("models")[0].with_field(
            "rows", ((D(20), D(58000001)), (D(80), D(57000000)))
        )
        rows[0] = foil.with_field("models", (model,))
    elif mutation == "rows":
        foil = rows[0]
        model = foil.require("models")[0]
        rows[0] = foil.with_field(
            "models", (model.with_field("rows", tuple(reversed(model.require("rows")))),)
        )
    elif mutation == "owner":
        dielectric = next(
            model for model in rows[1].require("models")
            if model.require("type") == "dielectric"
        )
        rows[0] = rows[0].with_field("models", (*rows[0].require("models"), dielectric))
        rows[1] = rows[1].with_field(
            "models", tuple(model for model in rows[1].require("models") if model is not dielectric)
        )
    if reverse:
        rows.reverse()
        rows = [row.with_field("models", tuple(reversed(row.require("models")))) for row in rows]
    document = document.with_field("materials", tuple(rows)).with_field(
        "removed", ("Z_removed", "A_removed") if reverse else ("A_removed", "Z_removed")
    )
    declaring = root / "footprint.sources/materials.toml"
    declaring.write_text(dumps(document), encoding="utf-8")
    manifest = root / "footprint.toml"
    raw = load(manifest)
    domains = table(raw.require("domains")).with_field(
        "materials", table(freeze({relation: "footprint.sources/materials.toml"}))
    )
    manifest.write_text(dumps(raw.with_field("domains", domains)), encoding="utf-8")
    return manifest, declaring


def test_footprint_material_identity_comparison_and_snapshot(tmp_path):
    left, declaring = material_package(tmp_path / "left")
    right, _ = material_package(tmp_path / "right", reverse=True)
    before, after = read(left), read(right)
    assert before.semantic_digest == after.semantic_digest
    assert material_cli("diff", left, right)[0] == 0
    assert material_cli("footprint", "compare", left, right)[0] == 0
    library = Library.read(before.section("materials"))
    assert before.semantic_state.require("materials") == library.document().without("schema")
    embedded = read(left, manifest=load(left))
    assert embedded.semantic_state == before.semantic_state
    declaring.write_text(dumps(Library.read(load(declaring)).document()), encoding="utf-8")
    with pytest.raises(PlainEDAError) as caught:
        before.snapshot.verify()
    assert caught.value.diagnostic.code == "INPUT_CHANGED"


@pytest.mark.parametrize("mutation", ["conductivity", "owner", "rows"])
def test_footprint_material_changes_remain_observable(tmp_path, mutation):
    left, _ = material_package(tmp_path / "left")
    right, _ = material_package(tmp_path / "right", mutation=mutation)
    assert read(left).semantic_digest != read(right).semantic_digest
    assert material_cli("diff", left, right)[0] == 2
    assert material_cli("footprint", "compare", left, right)[0] == 2


@pytest.mark.parametrize("relation", ["file", "ref"])
@pytest.mark.parametrize("reverse", [False, True])
def test_footprint_material_why_tracks_named_material_and_model(tmp_path, relation, reverse):
    manifest, declaring = material_package(tmp_path / "package", relation=relation, reverse=reverse)
    state = read(manifest).semantic_state
    library = table(state.require("materials"))
    for index, raw in enumerate(library.require("materials")):
        for model_index, model in enumerate(raw.require("models")):
            query = f"materials.materials[index={index}].models[index={model_index}].rows[index=0]"
            status, result = material_cli("why", manifest, query)
            assert status == 0, result
            assert result["value"] == list(model.require("rows")[0])
            origin = result["origins"][-1]
            assert Path(origin["source"]) == declaring
            assert origin["category"] == ("owned-file" if relation == "file" else "shared-ref")
            assert f'materials[name="{raw.require("name")}"]' in origin["field"]
            assert f'models[type="{model.require("type")}"]' in origin["field"]
    status, result = material_cli("why", manifest, "materials.removed[index=0]")
    assert status == 0, result
    assert result["value"] == "A_removed"
    assert Path(result["origins"][-1]["source"]) == declaring
    assert result["origins"][-1]["field"].endswith(f"removed[index={1 if reverse else 0}]")
    assert material_cli("why", manifest, "materials.materials[index=9].name")[0] != 0
