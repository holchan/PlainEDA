"""Receiving-table bindings survive public Board builds and source-only rebuilds."""

import json
import os
import subprocess
import sys
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

import pytest

from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.source import blank, from_data, load, write_source
from plaineda.core.geometry import Point
from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId
from plaineda.footprint.contacts import NamedFigure
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.board.observation import observe
from plaineda.native.allegro.contacts import native_point, numeric, related
from plaineda.native.allegro.observation import Foreign
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.board_component import component_sources
from tests.fixtures.pad_masters import sources as master_sources
from tests.native.test_board import retire

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(
    os.environ.get("PLAINEDA_NATIVE_TESTS") != "1", reason="Opt-in Allegro Board test."
)


def package_board(root, number, *, separate_label=False, drawing=False):
    definitions = []
    for name in ("OLD", "NEW"):
        source = component_sources()
        named = master_sources()
        master = replace(named.masters[0], name="SHAPE_" + name)
        # The existing compiled-offset control: recipe offset equals the
        # independently authored master registration, isolating text allocation.
        pad = replace(
            named.padstacks[0].pads[0],
            offset=Point(D("1.25"), D("-.75")),
            detail=NamedFigure(master.name),
        )
        recipe = replace(named.padstacks[0], name="PAD_" + name, pads=(pad,))
        reference = replace(source.text_blocks[0], index=number - 1, width=D(1))
        blocks = (reference,)
        label_number = number
        if separate_label:
            label_number = 22
            blocks += (
                replace(
                    reference,
                    id=EntityId("pin-label"),
                    index=21,
                    width=D(".6"),
                    height=D(".7"),
                    name="PIN_LABELS",
                ),
            )
        pin = replace(
            source.pins[0],
            position=Point(D(0), D(0)),
            padstack=EntityId(recipe.name),
            presentation=replace(source.pins[0].presentation, block=label_number, justify="CENTER"),
        )
        source = replace(
            source,
            id=EntityId(name),
            name=name,
            masters=(master,),
            padstacks=(recipe,),
            pins=(pin,),
            text_blocks=blocks,
            texts=(replace(source.texts[0], position=Point(D(0), D(-4))),),
        )
        footprint = source.write(root / "definitions" / name, root / "source-state")
        definitions.append(m.FootprintDefinition(footprint.id, footprint))
    return replace(
        from_data(blank("Package text blocks", "package-text")),
        footprints=tuple(definitions),
        placement=m.BoardPlacement(
            components=(
                m.Component("R1", "OLD", Point(D(10), D(10))),
                m.Component("R2", "NEW", Point(D(20), D(10))),
            )
        ),
        drawing=m.BoardDrawing(
            texts=(
                m.Text(
                    "Board note",
                    Point(D(30), D(20)),
                    "BOARD GEOMETRY/SILKSCREEN_TOP",
                    height=D("1.7"),
                    width=D(".7"),
                ),
            )
        )
        if drawing
        else m.BoardDrawing(),
    )


def cli(*args):
    result = subprocess.run(
        [sys.executable, "-B", str(ROOT / "plaineda.py"), "--json", *map(str, args)],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result


def check_text(observed, number, label_number):
    units = from_data(blank()).units
    packages = [
        item
        for item in related(observed.object(observed.root).attributes.get("symdefs"), observed)
        if item.attributes.get("type") == "PACKAGE"
    ]
    owners = [(owner, "REF*", Point(D(0), D(-4)), Point(D(0), D(0))) for owner in packages]
    for component in related(observed.object(observed.root).attributes.get("components"), observed):
        refdes = component.attributes.get("name")
        owner = observed.object(component.attributes.get("symbol").representation)
        x = D(10) if refdes == "R1" else D(20)
        owners.append((owner, refdes, Point(x, D(6)), Point(x, D(10))))
    assert len(owners) == 4
    attached = {
        row[0].representation: related(row[1], observed)
        for row in dict(observed.inventory)["pin_text"]
    }
    for owner, value, anchor, label_anchor in owners:
        texts = [
            item
            for item in related(owner.attributes.get("children"), observed)
            if item.attributes.get("objType") == "text"
        ]
        assert len(texts) == 1
        ref = texts[0]
        assert ref.attributes.get("text") == value
        assert native_point(ref.attributes.get("xy"), units) == anchor
        assert ref.attributes.get("textBlock") == str(number)
        pins = related(owner.attributes.get("pins"), observed)
        assert len(pins) == 1
        (label,) = attached[pins[0].locator]
        assert label.attributes.get("parent") == Foreign(pins[0].locator)
        assert label.attributes.get("textBlock") == str(label_number)
        assert native_point(label.attributes.get("xy"), units) == label_anchor
        for text in (ref, label):
            assert numeric(text.attributes.get("rotation"), units) == D(0)
            assert text.attributes.get("isMirrored") is None
        assert ref.attributes.get("layer") == "REF DES/ASSEMBLY_TOP"
        assert ref.attributes.get("justify") == "LEFT"
        assert label.attributes.get("layer") == "PACKAGE GEOMETRY/PIN_NUMBER"
        assert label.attributes.get("justify") == "CENTER"
    for block_number, width, height, name in (
        (number, D(1), D(".5"), ""),
        (
            label_number,
            D(".6") if label_number != number else D(1),
            D(".7") if label_number != number else D(".5"),
            "PIN_LABELS" if label_number != number else "",
        ),
    ):
        fields = dict(observed.parameters)[f"paramTextBlock:{block_number}"]
        assert numeric(fields.get("width"), units) == width
        assert numeric(fields.get("height"), units) == height
        assert numeric(fields.get("photoWidth"), units) == D(".1")
        assert numeric(fields.get("charSpace"), units) == D(".1")
        assert numeric(fields.get("lineSpace"), units) == D(1)
        assert (
            dict(observed.inventory).get(f"text-block-name:paramTextBlock:{block_number}") or ""
        ) == name

    # Independent literal TOP land witnesses are identical in the block-17
    # control and block-21 case. The circle master registration and recipe
    # offset are (1.25,-.75); the resulting radius-two land centers are below.
    for component in related(observed.object(observed.root).attributes.get("components"), observed):
        refdes = component.attributes.get("name")
        (pin,) = related(component.attributes.get("pins"), observed)
        (pad,) = tuple(
            pad
            for pad in related(pin.attributes.get("pads"), observed)
            if pad.attributes.get("layer") == "ETCH/TOP" and pad.attributes.get("type") == "REGULAR"
        )
        assert pad.attributes.get("name") == ("SHAPE_OLD" if refdes == "R1" else "SHAPE_NEW")
        assert native_point(pad.attributes.get("offset"), units) == Point(D("1.25"), D("-.75"))
        (path,) = dict(observed.inventory)["board-pad-geometry:" + pad.locator]
        _, (width, segments) = path
        assert width == D(0) and len(segments) == 2
        x = D("11.25") if refdes == "R1" else D("21.25")
        assert native_point(segments[1][1], units) == Point(x, D("9.25"))
        assert native_point(segments[1][0], units) == Point(x + 2, D("9.25"))
        assert segments[1][2] is True and segments[1][3] == D(0)


@pytest.mark.parametrize(
    "number,separate_label,drawing", [(17, False, False), (21, False, False), (1, True, True)]
)
def test_package_bindings_source_only(number, separate_label, drawing):
    root = Path(os.environ["PLAINEDA_NATIVE_RUN_DIR"]) / ("package-text-" + str(uuid4()))
    root.mkdir()
    print(f"Package text evidence: {root}", flush=True)
    board = package_board(root, number, separate_label=separate_label, drawing=drawing)
    source = write_source(board, root / "authored/board.toml")
    first = root / "first.brd"
    cli("build", source, "--output", first)
    runtime = Runtime.discover(timeout=180)
    check_text(
        observe(first, root / "independent-g1", runtime), number, 22 if separate_label else number
    )
    extracted = root / "extracted"
    cli("extract", first, "--output", extracted)
    manifest = extracted / "board.toml"
    assert compare(board, load(manifest).value) == ()
    rewritten = write_source(load(manifest).value, root / "canonical/board.toml")
    assert compare(load(manifest).value, load(rewritten).value) == ()
    for definition in load(manifest).value.footprints:
        assert {
            block.index + 1 for block in Sources.resolved(definition.footprint).text_blocks
        } == {number, 22 if separate_label else number}
    retire(root, source.parent, "retired-authored")
    retire(root, root / "definitions", "retired-definitions")
    retire(root, first, "retired-first.brd")
    retire(root, root / ".plaineda", "retired-native-state")
    retire(root, root / "source-state", "retired-source-state")
    second = root / "second.brd"
    cli("build", manifest, "--output", second)
    check_text(
        observe(second, root / "independent-g2", runtime), number, 22 if separate_label else number
    )


def test_incompatible_or_aliased_blocks_preserve_replace_destination():
    root = Path(os.environ["PLAINEDA_NATIVE_RUN_DIR"]) / ("package-text-refusal-" + str(uuid4()))
    root.mkdir()
    print(f"Package text refusal evidence: {root}", flush=True)
    board = package_board(root, 21)
    destination = root / "existing.brd"
    source = write_source(board, root / "existing-source/board.toml")
    cli("build", source, "--output", destination)
    check_refusals(root, board, destination)


def check_refusals(root, board, destination):
    """Keep a previously verified native Board usable after either refusal."""
    guard = content_digest(destination)
    for case in ("unequal", "aliased"):
        definitions = []
        for definition in board.footprints:
            source = Sources.resolved(definition.footprint)
            if definition.id.value == "NEW":
                if case == "unequal":
                    source = replace(
                        source, text_blocks=(replace(source.text_blocks[0], width=D("1.2")),)
                    )
                else:
                    source = replace(
                        source,
                        text_blocks=(replace(source.text_blocks[0], index=16),),
                        texts=tuple(replace(item, block_number=17) for item in source.texts),
                        pins=tuple(
                            replace(pin, presentation=replace(pin.presentation, block=17))
                            for pin in source.pins
                        ),
                    )
            footprint = source.write(root / case / definition.id.value, root / "state")
            definitions.append(m.FootprintDefinition(footprint.id, footprint))
        candidate = replace(board, footprints=tuple(definitions))
        manifest = write_source(candidate, root / case / "source/board.toml")
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                str(ROOT / "plaineda.py"),
                "--json",
                "build",
                str(manifest),
                "--output",
                str(destination),
                "--replace",
            ],
            capture_output=True,
            text=True,
            cwd=ROOT,
        )
        (root / f"{case}.json").write_text(result.stdout + result.stderr)
        assert result.returncode == 1
        diagnostic = json.loads(result.stdout)
        assert "footprints[" in diagnostic["location"]
        if case == "unequal":
            assert diagnostic["error"] == "BOARD_UNSUPPORTED_NATIVE_COMPONENT"
            assert "21" in diagnostic["message"]
        else:
            assert diagnostic["error"] == "BOARD_NATIVE_PACKAGE_TEXT_MISMATCH", diagnostic
            assert "17" in diagnostic["message"] and "21" in diagnostic["message"]
        assert content_digest(destination) == guard
