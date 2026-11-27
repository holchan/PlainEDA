"""Material curves use temperature and frequency as their independent axes."""

import hashlib
from decimal import Decimal as D
from decimal import getcontext

import pytest

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, load, loads
from plaineda.core.source_graph import SourceGraph
from plaineda.footprint.materials import MODEL_COLUMNS, SWITCHED_MODELS, Library, Material, Model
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
