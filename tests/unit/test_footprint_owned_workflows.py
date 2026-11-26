"""Property renames preserve direct artwork owners and explicit source boundaries."""

import shutil
from dataclasses import replace
from decimal import Decimal as D

import pytest

from plaineda.commands.refactor import prepare
from plaineda.core.constraints import ConstraintRule, CSet
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, table
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Artwork, Circle, Entity, Kind, Point
from plaineda.footprint.constraints import CONSTRAINTS_SCHEMA, Constraints
from plaineda.footprint.masters import PadMaster
from plaineda.footprint.operations import create
from plaineda.footprint.package import read
from plaineda.footprint.properties import Assignment, Definition
from plaineda.footprint.sources import Sources
from plaineda.footprint.step import Model, Step
from plaineda.footprint.text import FontStyle, Text
from plaineda.footprint.unit_conversion import convert_sources_units


def authored(role="ARTWORK", data_type="DISTANCE", nested=False):
    units = Units("mm", 4)
    layer = "PACKAGE GEOMETRY/ASSEMBLY_TOP" if role == "ARTWORK" else "ETCH/TOP"
    entity = Entity(
        None,
        Kind.SHAPE,
        layer,
        Circle(Point(D(0), D(0)), D("2.54")),
        filled=True,
        properties=table(freeze({"height": D("1.27"), "NATIVE_NOTE": "HEIGHT"})),
    )
    entities = (entity,)
    if nested and role != "SHAPE":
        entities += (
            Entity(
                None,
                Kind.VOID,
                layer,
                Circle(Point(D(0), D(0)), D("0.254")),
                owner=entity,
                properties=table(freeze({"HeIgHt": D(0)})),
            ),
        )
    artwork = Artwork(layer, units, entities, layer)
    style = FontStyle("LABEL", "Arial", D("1.27"), D("2.54"), 100)
    base = Sources.empty(EntityId("package"), "Package", units)
    return replace(
        base,
        design=base.design.with_field(
            "extents",
            table(
                freeze(
                    {
                        "min_x": D("-25.4"),
                        "min_y": D("-25.4"),
                        "max_x": D("25.4"),
                        "max_y": D("25.4"),
                    }
                )
            ),
        ),
        artworks=(artwork,) if role == "ARTWORK" else (),
        masters=() if role == "ARTWORK" else (PadMaster("MASTER", role, artwork),),
        definitions=(
            Definition("HEIGHT", data_type, ("shapes", "designs"), False, "", D(0), D("2.54")),
        ),
        assignments=(Assignment("design", "HeIgHt", D(0)),),
        texts=(
            Text(
                EntityId("label"),
                0,
                "HEIGHT",
                Point(0, 0),
                D(0),
                False,
                layer,
                None,
                font_style=style.name,
            ),
        ),
        font_styles=(style,),
        constraints=Constraints(
            csets=(
                CSet(
                    "POWER",
                    "physical",
                    (
                        ConstraintRule("width_min", D("0.254")),
                        ConstraintRule("width_max", D(0)),
                        ConstraintRule("vias", ()),
                    ),
                ),
            ),
            source_schema=CONSTRAINTS_SCHEMA,
        ),
    )


def owners(value):
    return (*value.artworks, *(master.artwork for master in value.masters))


def source_files(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*.toml")}


@pytest.mark.parametrize("role", ["ARTWORK", "SHAPE", "FLASH"])
@pytest.mark.parametrize("data_type", ["DISTANCE", "DESIGN_UNITS", "ALTITUDE", "LAYER_THICKNESS"])
def test_rename_then_exact_conversion_and_relocated_writer_fixed_point(tmp_path, role, data_type):
    package = authored(role, data_type, nested=True).write(tmp_path / "source", tmp_path / "state")
    source = package.root / "footprint.toml"
    before = Sources.resolved(package)
    plan, validate = prepare(source, "property", "HEIGHT", "CLEARANCE", EMPTY_RESOLVER)
    plan.validate(validate, tmp_path / "state")
    assert Sources.resolved(read(source)) == before
    plan.apply(tmp_path / "state", validate)
    changed = Sources.resolved(read(source))
    assert changed.definitions[0].name == "CLEARANCE"
    assert changed.assignments[0] == Assignment("design", "CLEARANCE", D(0))
    assert changed.texts == before.texts
    assert changed.constraints == before.constraints
    assert owners(changed)[0].entities[0].properties == table(
        freeze({"CLEARANCE": D("1.27"), "NATIVE_NOTE": "HEIGHT"})
    )
    if role != "SHAPE":
        assert owners(changed)[0].entities[1].properties == table(freeze({"CLEARANCE": D(0)}))

    converted = convert_sources_units(changed, Units("mil", 4))
    assert not any(row.quantized for row in converted.report)
    assert owners(converted.sources)[0].entities[0].properties.require("CLEARANCE") == D(50)
    if role != "SHAPE":
        assert owners(converted.sources)[0].entities[1].properties.require("CLEARANCE") == D(0)
    assert converted.sources.definitions[0].maximum == D(100)
    assert converted.sources.constraints.csets[0].rules == (
        ConstraintRule("vias", ()),
        ConstraintRule("width_max", D(0)),
        ConstraintRule("width_min", D(10)),
    )
    assert convert_sources_units(converted.sources, before.units).sources == changed

    first = converted.sources.write(tmp_path / "first", tmp_path / "state")
    relocated = tmp_path / "relocated"
    shutil.copytree(first.root, relocated)
    first.root.rename(tmp_path / "unavailable-first")
    package.root.rename(tmp_path / "unavailable-source")
    loaded = Sources.resolved(read(relocated))
    second = loaded.write(tmp_path / "second", tmp_path / "state")
    assert source_files(relocated) == source_files(second.root)
    assert read(relocated).semantic_state == second.semantic_state
    assert all(entity.id is None for art in owners(loaded) for entity in art.entities)
    assert second.section("text").require("texts")[0].get("id") is None


@pytest.mark.parametrize("inline", [False, True])
def test_property_rename_tracks_inline_dictionary_and_file_aliases(tmp_path, inline):
    package = authored(nested=True).write(tmp_path / "source", tmp_path / "state")
    source = package.root / "footprint.toml"
    domains = package.manifest.require("domains")
    if inline:
        domains = domains.with_field(
            "properties", table(freeze({"inline": package.section("properties")}))
        )
    index = next(s for s in package.sections if s.name == "artwork")
    leaf = package.artworks[0][0]
    alias = leaf.with_name("alias.toml")
    alias.write_text(dumps(table(freeze({"file": leaf.name}))), encoding="utf8")
    row = index.document.require("documents")[0]
    index.path.write_text(
        dumps(
            index.document.with_field(
                "documents",
                (row.with_field("file", alias.relative_to(index.path.parent).as_posix()),),
            )
        ),
        encoding="utf8",
    )
    source.write_text(dumps(package.manifest.with_field("domains", domains)), encoding="utf8")
    alias_bytes = alias.read_bytes()
    plan, validate = prepare(source, "property", "HEIGHT", "CLEARANCE", EMPTY_RESOLVER)
    plan.apply(tmp_path / "state", validate)
    assert alias.read_bytes() == alias_bytes
    assert "CLEARANCE" in dict(
        Sources.resolved(read(source)).artworks[0].entities[0].properties.entries
    )


@pytest.mark.parametrize("role", ["ARTWORK", "SHAPE", "FLASH"])
def test_shared_artwork_requires_explicit_owner_selection(tmp_path, role):
    package = authored(role).write(tmp_path / "source", tmp_path / "state")
    index = next(s for s in package.sections if s.name == "artwork")
    row = index.document.require("documents")[0]
    shared_row = row.without("file").with_field("ref", row.require("file"))
    index.path.write_text(
        dumps(index.document.with_field("documents", (shared_row,))), encoding="utf8"
    )
    source = package.root / "footprint.toml"
    before = source_files(package.root)
    with pytest.raises(PlainEDAError) as failure:
        prepare(source, "property", "HEIGHT", "CLEARANCE", EMPTY_RESOLVER)
    assert failure.value.diagnostic.code == "REFACTOR_SHARED_SOURCE"
    assert source_files(package.root) == before

    selected = package.root / "selected.toml"
    leaf = index.resources[0][1]
    owned_row = row.with_field("file", leaf.relative_to(package.root).as_posix())
    domains = package.manifest.require("domains").with_field(
        "artwork", table(freeze({"inline": index.document.with_field("documents", (owned_row,))}))
    )
    selected.write_text(
        dumps(package.manifest.with_field("id", "selected").with_field("domains", domains)),
        encoding="utf8",
    )
    plan, validate = prepare(
        source, "property", "HEIGHT", "CLEARANCE", EMPTY_RESOLVER, within=(selected,)
    )
    plan.apply(tmp_path / "state", validate)
    assert "CLEARANCE" in dict(
        owners(Sources.resolved(read(source)))[0].entities[0].properties.entries
    )
    assert read(source).section("artwork").require("documents")[0].get("ref") is not None


@pytest.mark.parametrize("failure_kind", ["collision", "map_collision", "compose", "race"])
def test_rename_conflicts_and_refusals_preserve_sources(tmp_path, failure_kind):
    value = authored()
    if failure_kind == "collision":
        value = replace(
            value, definitions=(*value.definitions, replace(value.definitions[0], name="CLEARANCE"))
        )
    if failure_kind == "map_collision":
        art = value.artworks[0]
        entity = art.entities[0]
        value = replace(
            value,
            artworks=(
                art.with_entities(
                    (replace(entity, properties=entity.properties.with_field("CLEARANCE", D(2))),)
                ),
            ),
        )
    package = value.write(tmp_path / "source", tmp_path / "state")
    source = package.root / "footprint.toml"
    if failure_kind == "compose":
        domains = package.manifest.require("domains")
        domains = domains.with_field(
            "properties", table(freeze({"compose": [{"source": domains.require("properties")}]}))
        )
        source.write_text(dumps(package.manifest.with_field("domains", domains)), encoding="utf8")
    before = source_files(package.root)
    with pytest.raises(PlainEDAError) as failure:
        plan, validate = prepare(source, "property", "HEIGHT", "CLEARANCE", EMPTY_RESOLVER)
        if failure_kind == "race":
            leaf = package.artworks[0][0]
            leaf.write_text(
                leaf.read_text(encoding="utf8") + "\n# concurrent author edit\n", encoding="utf8"
            )
            before = source_files(package.root)
        plan.apply(tmp_path / "state", validate)
    if failure_kind == "compose":
        assert failure.value.diagnostic.code == "REFACTOR_COMPOSITION_UNSUPPORTED"
    elif failure_kind == "race":
        assert failure.value.diagnostic.code == "INPUT_CHANGED"
    else:
        assert failure.value.diagnostic.code == "REFACTOR_KEY_COLLISION"
    assert source_files(package.root) == before


def test_owned_artwork_file_outside_package_is_renamed(tmp_path):
    package = authored().write(tmp_path / "source", tmp_path / "state")
    index = next(s for s in package.sections if s.name == "artwork")
    leaf = package.artworks[0][0]
    external = tmp_path / "owned-artwork.toml"
    leaf.rename(external)
    row = index.document.require("documents")[0].with_field(
        "file", external.relative_to(index.path.parent, walk_up=True).as_posix()
    )
    index.path.write_text(dumps(index.document.with_field("documents", (row,))), encoding="utf8")
    source = package.root / "footprint.toml"
    plan, validate = prepare(source, "property", "HEIGHT", "CLEARANCE", EMPTY_RESOLVER)
    plan.apply(tmp_path / "state", validate)
    assert "CLEARANCE" in external.read_text(encoding="utf8")
    assert read(source).artworks[0][0] == external


def test_template_copies_linked_local_asset_and_retains_shared_dictionary(tmp_path):
    package = authored().write(tmp_path / "source", tmp_path / "state")
    asset = tmp_path / "body.step"
    payload = b"ISO-10303-21;\nHEADER;ENDSEC;\nDATA;ENDSEC;\nEND-ISO-10303-21;\n"
    asset.write_bytes(payload)
    step = package.root / "step.toml"
    step.write_text(
        dumps(Step((Model(EntityId("body"), "../body.step", "primary"),)).document()),
        encoding="utf8",
    )
    domains = package.manifest.require("domains")
    properties = domains.require("properties")
    domains = domains.with_field("properties", table(freeze({"ref": properties}))).with_field(
        "step", "step.toml"
    )
    source = package.root / "footprint.toml"
    source.write_text(dumps(package.manifest.with_field("domains", domains)), encoding="utf8")
    copied = create(tmp_path / "copy", "Copy", tmp_path / "state", template=read(source))
    assert copied.assets[0].path.read_bytes() == payload
    assert copied.assets[0].path.is_relative_to(copied.root)
    assert copied.manifest.require("domains").require("properties").get("ref") is not None
    asset.unlink()
    assert read(copied.root).assets[0].path.read_bytes() == payload
    with pytest.raises(PlainEDAError) as failure:
        prepare(copied.root / "footprint.toml", "property", "HEIGHT", "CLEARANCE", EMPTY_RESOLVER)
    assert failure.value.diagnostic.code == "REFACTOR_SHARED_SOURCE"
