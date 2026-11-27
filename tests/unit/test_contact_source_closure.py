"""Contact source relocation preserves the existing recipe resolution contract."""

import contextlib
import io
from dataclasses import replace
from decimal import getcontext
from pathlib import Path

import pytest

from plaineda.cli import main
from plaineda.commands.refactor import prepare
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, load, sequence, table
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.core.values import EntityId
from plaineda.footprint.contacts import (
    PadstackRef,
    padstack_registry,
    pin_padstack,
    pin_source_reference,
    via_source_reference,
)
from plaineda.footprint.package import read
from plaineda.footprint.sources import Sources
from tests.unit.test_footprint_binding_closure import LITERAL, authored


@pytest.fixture(autouse=True)
def clear_decimal_flags():
    getcontext().clear_flags()


@pytest.mark.parametrize("factual", [False, True])
def test_legacy_contact_writer_relocates_all_owner_dependencies(tmp_path: Path, factual: bool):
    value = authored(mechanical=True)
    alias = PadstackRef(value.padstacks[0].id.value)
    pin = replace(value.pins[0], padstack=alias)
    via = replace(value.vias[0], padstack=alias)
    targets = {
        pin.id.value: pin_source_reference(pin) if factual else pin.id.value,
        via.id.value: via_source_reference(via) if factual else via.id.value,
    }
    value = replace(
        value,
        pins=(pin,),
        vias=(via,),
        assignments=tuple(replace(row, target=targets[row.target]) for row in value.assignments),
        constraints=replace(
            value.constraints,
            assignments=tuple(
                replace(row, target=targets[row.target]) for row in value.constraints.assignments
            ),
        ),
        electrical=replace(
            value.electrical,
            relations=tuple(
                replace(row, members=tuple(EntityId(targets[m.value]) for m in row.members))
                for row in value.electrical.relations
            ),
        ),
    )
    package = value.write(tmp_path / "source", tmp_path / "state")
    resolved = Sources.resolved(package)
    assert {pin.padstack.value, via.padstack.value} == {alias.value}
    for rows in (resolved.assignments, resolved.constraints.assignments):
        assert all('"padstack":"PDM_PAD"' in row.target for row in rows)
        assert all(alias.value not in row.target for row in rows)
    assert all(row.value == LITERAL for row in resolved.assignments)
    assert "PDM_PAD" in resolved.electrical.relations[0].members[0].value
    relocated = resolved.write(tmp_path / "relocated", tmp_path / "relocated-state")
    fixed = Sources.resolved(read(relocated.root)).write(
        tmp_path / "fixed", tmp_path / "fixed-state"
    )
    assert Sources.resolved(relocated).documents() == Sources.resolved(fixed).documents()
    assert all(path.suffix == ".toml" for path in relocated.root.rglob("*") if path.is_file())


@pytest.mark.parametrize("mechanical", [False, True])
@pytest.mark.parametrize("template", [False, True])
def test_case_alias_rename_and_template_fixed_point(
    tmp_path: Path, mechanical: bool, template: bool
):
    package = authored(mechanical=mechanical).write(tmp_path / "source", tmp_path / "state")
    path = next(section.path for section in package.sections if section.name == "pins")
    assert path is not None
    document = load(path)
    document = document.with_field(
        "pins",
        tuple(
            table(row).with_field("padstack", "pdm_pad")
            for row in sequence(document.require("pins"))
        ),
    )
    path.write_text(dumps(document), encoding="utf-8")
    source = package.root / "footprint.toml"
    if template:
        with contextlib.redirect_stdout(io.StringIO()) as output:
            status = main(
                [
                    "footprint",
                    "new",
                    "Copy",
                    "--template",
                    str(source),
                    "--output",
                    str(tmp_path / "copy"),
                ]
            )
        assert status == 0, output.getvalue()
        source = tmp_path / "copy/footprint.toml"
    before = Sources.resolved(read(source))
    canonical = before.write(tmp_path / "canonical", tmp_path / "canonical-state")
    assert Sources.resolved(canonical).pins[0].padstack.value == "PDM_PAD"
    plan, validate = prepare(source, "padstack", "PDM_PAD", "OTHER", EMPTY_RESOLVER)
    plan.apply(tmp_path / "apply-state", validate)
    after = Sources.resolved(read(source))
    assert after.pins[0].padstack.value == "OTHER"
    assert after.vias[0].padstack.value == "OTHER"
    assert tuple(row.value for row in after.assignments) == (LITERAL, LITERAL)
    assert after.pins[0].name == before.pins[0].name
    relocated = after.write(tmp_path / "relocated", tmp_path / "relocated-state")
    fixed = Sources.resolved(relocated).write(tmp_path / "fixed", tmp_path / "fixed-state")
    assert Sources.resolved(relocated).documents() == Sources.resolved(fixed).documents()


def test_exact_case_precedes_folded_aliases_and_ambiguity_is_explicit():
    recipe = authored().padstacks[0]
    other = replace(recipe, name="OTHER", id=EntityId("pdm_pad"))
    registry = padstack_registry((recipe, other))
    assert pin_padstack("PDM_PAD", registry) == recipe
    assert pin_padstack("pdm_pad", registry) == other
    with pytest.raises(PlainEDAError) as caught:
        pin_padstack("Pdm_Pad", registry)
    assert caught.value.diagnostic.code == "PADSTACK_REFERENCE_CONFLICT"
    for collision, code in (
        (replace(other, name="pdm_pad"), "DUPLICATE_PADSTACK_NAME"),
        (replace(other, id=recipe.id), "PADSTACK_REFERENCE_CONFLICT"),
        (replace(other, id=EntityId(recipe.name)), "PADSTACK_REFERENCE_CONFLICT"),
    ):
        with pytest.raises(PlainEDAError) as caught:
            padstack_registry((recipe, collision))
        assert caught.value.diagnostic.code == code


def test_via_electrical_membership_remains_unsupported(tmp_path: Path):
    value = authored(mechanical=True)
    relation = replace(value.electrical.relations[0], members=(value.vias[0].id,))
    value = replace(value, electrical=replace(value.electrical, relations=(relation,)))
    with pytest.raises(PlainEDAError) as caught:
        value.write(tmp_path / "source", tmp_path / "state")
    assert caught.value.diagnostic.code == "RELATION_TARGET_NOT_FOUND"
    assert not (tmp_path / "source").exists()


@pytest.mark.parametrize("kind", ["padstack", "padstack-id"])
def test_public_exact_alias_rename_does_not_capture_folded_name(tmp_path: Path, kind: str):
    package = authored().write(tmp_path / "source", tmp_path / "state")
    source = package.root / "footprint.toml"
    recipe = package.padstacks[0]
    assert recipe.path is not None
    other = recipe.path.with_name("other.toml")
    other.write_text(
        dumps(load(recipe.path).with_field("name", "OTHER").with_field("id", "pdm_pad")),
        encoding="utf-8",
    )
    manifest = load(source)
    domains = table(manifest.require("domains"))
    domains = domains.with_field(
        "padstacks",
        (*sequence(domains.require("padstacks")), other.relative_to(package.root).as_posix()),
    )
    source.write_text(dumps(manifest.with_field("domains", domains)), encoding="utf-8")
    pins = next(section.path for section in package.sections if section.name == "pins")
    assert pins is not None
    document = load(pins)
    original = document

    def select(reference):
        pins.write_text(
            dumps(
                document.with_field(
                    "pins",
                    tuple(
                        table(row).with_field("padstack", reference)
                        for row in sequence(original.require("pins"))
                    ),
                )
            ),
            encoding="utf-8",
        )

    select("Pdm_Pad")
    with pytest.raises(PlainEDAError) as caught:
        read(source)
    assert caught.value.diagnostic.code == "PADSTACK_REFERENCE_CONFLICT"
    select("pdm_pad")
    read(source)
    old = "PDM_PAD" if kind == "padstack" else "pdm_pad"
    plan, validate = prepare(source, kind, old, "RENAMED", EMPTY_RESOLVER)
    plan.apply(tmp_path / "apply-state", validate)
    after = Sources.resolved(read(source))
    assert after.pins[0].padstack.value == ("pdm_pad" if kind == "padstack" else "RENAMED")
    assert after.vias[0].padstack.value == ("RENAMED" if kind == "padstack" else "PDM_PAD")
    canonical = after.write(tmp_path / "canonical", tmp_path / "canonical-state")
    assert Sources.resolved(canonical).pins[0].padstack.value == "OTHER"
