"""Templates preserve declared source and exact asset ownership through relocation."""

import shutil
from pathlib import Path

import pytest

from plaineda.application import Context, CreateRequest, registry
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, freeze, table
from plaineda.core.document import load as document
from plaineda.core.geometry import Point
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.core.source_clone import clone
from plaineda.core.source_graph import SourceGraph
from plaineda.core.values import EntityId, Units
from plaineda.footprint.operations import create
from plaineda.footprint.package import read
from plaineda.footprint.sources import Sources
from plaineda.footprint.step import Model, Step
from plaineda.symbol.authoring import blank
from plaineda.symbol.engine import load
from plaineda.symbol.images import Bitmap, Image
from plaineda.symbol.images import data as image_data
from plaineda.symbol.source import clone_document
from tests.fixtures.capture_images import bitmap


def write(path: Path, value: Table) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dumps(value), encoding="utf-8")


def unit(identity: str, locator: str, payload: bytes) -> Table:
    zero = Point(0, 0)
    image = Image(zero, (zero, Point(20, 20)), Bitmap.decode(payload, locator))
    return table(
        freeze(
            {
                "schema": "plaineda/symbol-unit/1",
                "id": identity,
                "images": [image_data(image).with_field("id", "logo")],
            }
        )
    )


def copy_symbol(original: Path, output: Path) -> None:
    registry().create(
        "symbol",
        CreateRequest("Copy", output=output, template=original),
        Context(EMPTY_RESOLVER),
    )


@pytest.mark.parametrize("equal_bytes", (False, True))
@pytest.mark.parametrize("inline", (False, True))
def test_same_basename_assets_keep_exact_declared_origins(tmp_path, equal_bytes, inline):
    original = tmp_path / "original/symbol.toml"
    first = bitmap()
    second = first if equal_bytes else bitmap(0, 255, 0)
    children = []
    for identity, payload in (("A", first), ("B", second)):
        child = unit(identity, f"{identity}/image.bmp" if inline else "image.bmp", payload)
        if inline:
            children.append(Table((("inline", child),)))
        else:
            write(original.parent / identity / "unit.toml", child)
            children.append(Table((("file", f"{identity}/unit.toml"),)))
        asset = original.parent / identity / "image.bmp"
        asset.parent.mkdir(parents=True, exist_ok=True)
        asset.write_bytes(payload)
    write(
        original,
        blank("symbol:base", "Base")
        .with_field("units", tuple(children))
        .with_field("mappings", tuple(table(freeze({"unit": key})) for key in ("A", "B"))),
    )
    (original.parent / "undeclared.bmp").write_bytes(b"not owned")
    output = tmp_path / "copy/symbol.toml"
    copy_symbol(original, output)
    resolved = load(output)
    assets = tuple(item.path for item in resolved.snapshot.inputs if item.path.suffix == ".bmp")
    assert len(assets) == 2
    assert len(set(assets)) == 2
    assert not (output.parent / "symbol.sources/undeclared.bmp").exists()
    assert [u.views[0].images[0].asset.content for u in resolved.value.units] == [first, second]
    for asset in assets:
        assert asset.is_relative_to(output.parent)
    for identity in ("A", "B"):
        (original.parent / identity / "image.bmp").unlink()
        assert load(output).value == resolved.value
    shutil.rmtree(original.parent)
    assert load(output).value == resolved.value
    second_output = tmp_path / "second/again.toml"
    copy_symbol(output, second_output)
    shutil.rmtree(output.parent)
    assert [u.views[0].images[0].asset.content for u in load(second_output).value.units] == [
        first,
        second,
    ]


def test_reused_selected_file_sections_and_deliberate_ref_stay_distinct(tmp_path):
    original = tmp_path / "original/symbol.toml"
    container = original.parent / "sections.toml"
    shared = tmp_path / "shared/unit.toml"
    payload = bitmap()
    write(
        container,
        table(
            freeze(
                {
                    "sections": {
                        identity: unit(identity, f"{identity}/image.bmp", payload)
                        for identity in ("A", "B")
                    }
                }
            )
        ),
    )
    for identity in ("A", "B"):
        asset = original.parent / identity / "image.bmp"
        asset.parent.mkdir()
        asset.write_bytes(payload)
    write(shared, unit("C", "image.bmp", bitmap(0, 0, 255)))
    (shared.parent / "image.bmp").write_bytes(bitmap(0, 0, 255))
    children = tuple(
        table(freeze({"file": "sections.toml", "section": f"sections.{key}"})) for key in ("A", "B")
    )
    children += (table(freeze({"ref": "../shared/unit.toml"})),)
    write(
        original,
        blank("symbol:base", "Base")
        .with_field("units", children)
        .with_field("mappings", tuple(table(freeze({"unit": key})) for key in ("A", "B", "C"))),
    )
    output = tmp_path / "copy/symbol.toml"
    copy_symbol(original, output)
    resolved = load(output)
    owned = resolved.snapshot.owned_sources(output)
    assert len(owned) == 2
    assert shared not in owned
    assert shared in {item.path for item in resolved.snapshot.inputs}
    assert len(tuple((output.parent / "symbol.sources").rglob("sections.toml"))) == 1
    shutil.rmtree(original.parent)
    assert load(output).value == resolved.value
    shared.unlink()
    with pytest.raises(PlainEDAError, match="missing"):
        load(output)


@pytest.mark.parametrize("domain", ("symbol", "schematic"))
@pytest.mark.parametrize("equal_bytes", (False, True))
def test_composed_image_locator_edit_relocates_and_keeps_shared_source(
    tmp_path, domain, equal_bytes
):
    original = tmp_path / "original/symbol.toml"
    shared = tmp_path / "shared/unit.toml"
    payload = bitmap() if equal_bytes else bitmap(0, 0, 255)
    write(shared, unit("A", "old.bmp", bitmap()))
    (shared.parent / "old.bmp").write_bytes(bitmap())
    composition = table(
        freeze(
            {
                "compose": [
                    {"source": "../shared/unit.toml"},
                    {
                        "set": {
                            "images[logo].asset.ref": "new.bmp",
                            "images[logo].asset.sha256": Bitmap.decode(payload).digest,
                            "properties.NOTE": "new.bmp",
                        }
                    },
                ]
            }
        )
    )
    write(original, blank("symbol:base", "Base").with_field("units", (composition,)))
    (original.parent / "new.bmp").write_bytes(payload)
    selected = original
    if domain == "schematic":
        from plaineda.schematic.authoring import blank as blank_schematic

        selected = original.parent / "schematic.toml"
        write(
            selected,
            blank_schematic("schematic:base", "Base").with_field(
                "symbols", (Table((("file", "symbol.toml"),)),)
            ),
        )
    output = tmp_path / f"copy/{domain}.toml"
    registry().create(
        domain, CreateRequest("Copy", output=output, template=selected), Context(EMPTY_RESOLVER)
    )
    resolved = registry().load(output, Context(EMPTY_RESOLVER))
    assert shared in {item.path for item in resolved.snapshot.inputs}
    owned_assets = [item.path for item in resolved.snapshot.inputs if item.path.name == "new.bmp"]
    assert len(owned_assets) == 1
    assert owned_assets[0].is_relative_to(output.parent)
    assert owned_assets[0].read_bytes() == payload
    authored = "\n".join(path.read_text(encoding="utf-8") for path in output.parent.rglob("*.toml"))
    assert '"properties.NOTE" = "new.bmp"' in authored
    assert "../shared/unit.toml" in authored or "../../shared/unit.toml" in authored
    shutil.rmtree(original.parent)
    assert registry().load(output, Context(EMPTY_RESOLVER)).document == resolved.document
    owned_assets[0].write_bytes(bitmap(0, 255, 0))
    with pytest.raises(PlainEDAError) as caught:
        registry().load(output, Context(EMPTY_RESOLVER))
    assert caught.value.diagnostic.code == "IMAGE_DIGEST_MISMATCH"


def test_composed_step_locator_edit_keeps_exact_asset_and_shared_base(tmp_path):
    original = Sources.empty(EntityId("base"), "Base", Units("mm", 4)).write(
        tmp_path / "original", tmp_path / "state"
    )
    source = original.root / "footprint.toml"
    shared = tmp_path / "shared/step.toml"
    write(shared, Step((Model(EntityId("body"), "old.step", "primary"),)).document())
    payload = b"ISO-10303-21;\nHEADER;ENDSEC;\nDATA;ENDSEC;\nEND-ISO-10303-21;\n"
    (shared.parent / "old.step").write_bytes(payload)
    external_asset = tmp_path / "owned/new.step"
    external_asset.parent.mkdir()
    external_asset.write_bytes(payload)
    manifest = document(source)
    write(
        source,
        manifest.with_field(
            "domains",
            table(manifest.require("domains")).with_field(
                "step",
                table(
                    freeze(
                        {
                            "compose": [
                                {"source": "../shared/step.toml"},
                                {"set": {"models[body].file": "../owned/new.step"}},
                            ]
                        }
                    )
                ),
            ),
        ),
    )
    copied = create(tmp_path / "copy", "Copy", tmp_path / "state", template=read(source))
    assert copied.assets[0].path.is_relative_to(copied.root)
    assert copied.assets[0].path.read_bytes() == payload
    assert shared in {path for path, _ in copied.inputs}
    shutil.rmtree(source.parent)
    external_asset.unlink()
    assert read(copied.root).assets[0].path.read_bytes() == payload


def test_asset_change_after_resolution_refuses_before_clone_write(tmp_path):
    original = tmp_path / "original/symbol.toml"
    payload = bitmap()
    write(
        original,
        blank("symbol:base", "Base").with_field("units", (unit("A", "image.bmp", payload),)),
    )
    asset = original.parent / "image.bmp"
    asset.write_bytes(payload)
    graph = SourceGraph()
    load(original, graph)
    candidate = clone(
        graph,
        original,
        tmp_path / "copy/symbol.toml",
        identity="copy",
        name="Copy",
        rewrite_document=clone_document,
    )
    asset.write_bytes(bitmap(0, 255, 0))
    with pytest.raises(PlainEDAError) as caught:
        candidate.write(tmp_path / "staged")
    assert caught.value.diagnostic.code == "INPUT_CHANGED"
    assert not (tmp_path / "staged").exists()


def test_composed_source_file_edit_relocates_owned_dependency_closure(tmp_path):
    from plaineda.schematic.authoring import blank as blank_schematic
    from plaineda.schematic.authoring import blank_page
    from plaineda.schematic.engine import load as load_schematic

    original = tmp_path / "original/schematic.toml"
    shared = tmp_path / "shared/page.toml"
    write(
        shared,
        blank_page().with_field(
            "instances",
            (
                table(
                    freeze(
                        {
                            "reference": "X1",
                            "definition": {"file": "old.toml"},
                            "unit": "A",
                            "at": [0, 0],
                        }
                    )
                ),
            ),
        ),
    )
    write(shared.parent / "old.toml", blank("old", "Old"))
    symbol = original.parent / "new.toml"
    write(symbol, blank("new", "New").with_field("units", (unit("A", "image.bmp", bitmap()),)))
    (symbol.parent / "image.bmp").write_bytes(bitmap())
    write(
        original,
        blank_schematic("base", "Base").with_field(
            "pages",
            (
                table(
                    freeze(
                        {
                            "compose": [
                                {"source": "../shared/page.toml"},
                                {"set": {"instances[reference=X1].definition.file": "new.toml"}},
                            ]
                        }
                    )
                ),
            ),
        ),
    )
    before = load_schematic(original)
    output = tmp_path / "copy/schematic.toml"
    registry().create(
        "schematic",
        CreateRequest("Copy", output=output, template=original),
        Context(EMPTY_RESOLVER),
    )
    after = load_schematic(output)
    assert after.value.pages[0].instances == before.value.pages[0].instances
    assert after.value.pages[0].symbols[0].units[0].views[0].images[0].asset.content == bitmap()
    assert len(after.snapshot.owned_sources(output)) == 2
    assert shared in {item.path for item in after.snapshot.inputs}
    shutil.rmtree(original.parent)
    assert load_schematic(output).value == after.value


@pytest.mark.parametrize("edited_kind", ("file", "ref"))
@pytest.mark.parametrize("sibling_kind", ("file", "ref"))
@pytest.mark.parametrize("locator", ("new.toml", "ref", "asset"))
def test_composed_locator_classification_does_not_relocate_equal_siblings(
    tmp_path, edited_kind, sibling_kind, locator
):
    from plaineda.schematic.authoring import blank as blank_schematic
    from plaineda.schematic.authoring import blank_page
    from plaineda.schematic.engine import load as load_schematic

    original = tmp_path / "original/schematic.toml"
    shared = tmp_path / "shared/page.toml"
    instances = tuple(
        table(
            freeze(
                {
                    "reference": reference,
                    "definition": {kind: selected},
                    "unit": "A",
                    "at": [position, 0],
                }
            )
        )
        for reference, kind, selected, position in (
            ("X1", edited_kind, "old.toml", 0),
            ("X2", sibling_kind, locator, 100),
        )
    )
    write(shared, blank_page().with_field("instances", instances))
    first, second = bitmap(), bitmap(0, 255, 0)
    for path, identity, payload in (
        (shared.parent / "old.toml", "old", first),
        (shared.parent / locator, "inherited", first),
        (original.parent / locator, "local", second),
    ):
        write(
            path, blank(identity, identity).with_field("units", (unit("A", "image.bmp", payload),))
        )
        (path.parent / "image.bmp").write_bytes(payload)
    composed = table(
        freeze(
            {
                "compose": [
                    {"source": "../shared/page.toml"},
                    {"set": {f"instances[reference=X1].definition.{edited_kind}": locator}},
                ]
            }
        )
    )
    write(original, blank_schematic("base", "Base").with_field("pages", (composed,)))
    before = load_schematic(original)
    assert (str(original), str(original.parent / locator), edited_kind) in {
        (edge.owner, edge.target, edge.relationship) for edge in before.snapshot.edges
    }
    assert (str(shared), str(shared.parent / locator), sibling_kind) in {
        (edge.owner, edge.target, edge.relationship) for edge in before.snapshot.edges
    }
    output = tmp_path / "copy/schematic.toml"
    registry().create(
        "schematic",
        CreateRequest("Copy", output=output, template=original),
        Context(EMPTY_RESOLVER),
    )
    after = load_schematic(output)
    assert after.value.pages[0].instances == before.value.pages[0].instances
    assert [symbol.id for symbol in after.value.pages[0].symbols] == [
        symbol.id for symbol in before.value.pages[0].symbols
    ]
    inputs = {item.path for item in after.snapshot.inputs}
    assert shared in inputs
    assert shared.parent / locator in inputs
    assert shared.parent / "image.bmp" in inputs
    assert len(after.snapshot.owned_sources(output)) == (2 if edited_kind == "file" else 1)
    if edited_kind == "file":
        assert original.parent / locator not in inputs
        shutil.rmtree(original.parent)
    else:
        assert original.parent / locator in inputs
        original.unlink()
    assert load_schematic(output).value == after.value


@pytest.mark.parametrize("domain", ("symbol", "schematic"))
@pytest.mark.parametrize("equal_bytes", (False, True))
def test_composed_equal_image_locators_preserve_independent_asset_owners(
    tmp_path, domain, equal_bytes
):
    from plaineda.schematic.authoring import blank as blank_schematic

    original = tmp_path / "original/symbol.toml"
    shared = tmp_path / "shared/unit.toml"
    first, second = bitmap(), bitmap() if equal_bytes else bitmap(0, 255, 0)
    inherited = unit("A", "new.bmp", second)
    image = table(inherited.require("images")[0])
    write(shared, inherited.with_field("images", (image, image.with_field("id", "untouched"))))
    (shared.parent / "new.bmp").write_bytes(second)
    composed = table(
        freeze(
            {
                "compose": [
                    {"source": "../shared/unit.toml"},
                    {
                        "set": {
                            "images[logo].asset.ref": "new.bmp",
                            "images[logo].asset.sha256": Bitmap.decode(first).digest,
                            "properties.NOTE": "new.bmp",
                        }
                    },
                ]
            }
        )
    )
    write(original, blank("base", "Base").with_field("units", (composed,)))
    (original.parent / "new.bmp").write_bytes(first)
    selected = original
    if domain == "schematic":
        selected = original.parent / "schematic.toml"
        write(
            selected,
            blank_schematic("base", "Base").with_field(
                "symbols", (Table((("file", "symbol.toml"),)),)
            ),
        )
    registry().load(selected, Context(EMPTY_RESOLVER))
    output = tmp_path / f"copy/{domain}.toml"
    registry().create(
        domain, CreateRequest("Copy", output=output, template=selected), Context(EMPTY_RESOLVER)
    )
    resolved = registry().load(output, Context(EMPTY_RESOLVER))
    inputs = {item.path for item in resolved.snapshot.inputs}
    assert shared.parent / "new.bmp" in inputs
    owned = [
        path for path in inputs if path.name == "new.bmp" and path != shared.parent / "new.bmp"
    ]
    assert len(owned) == 1
    assert owned[0].is_relative_to(output.parent)
    assert owned[0].read_bytes() == first
    assert (shared.parent / "new.bmp").read_bytes() == second
    authored = "\n".join(path.read_text(encoding="utf-8") for path in output.parent.rglob("*.toml"))
    assert '"properties.NOTE" = "new.bmp"' in authored
    shutil.rmtree(original.parent)
    assert registry().load(output, Context(EMPTY_RESOLVER)).document == resolved.document
    (shared.parent / "new.bmp").write_bytes(bitmap(0, 0, 255))
    with pytest.raises(PlainEDAError) as caught:
        registry().load(output, Context(EMPTY_RESOLVER))
    assert caught.value.diagnostic.code == "IMAGE_DIGEST_MISMATCH"
