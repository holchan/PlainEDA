"""Factual contact selectors retain field-scoped conversion authorization."""

import json
import shutil
from contextlib import redirect_stdout
from dataclasses import replace
from decimal import Decimal as D
from io import StringIO
from pathlib import Path

import pytest

from plaineda.cli import main
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, load, table
from plaineda.core.values import EntityId, QuantizationPolicy, Units
from plaineda.core.workspace import initialize_workspace
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import (
    Drill,
    Pad,
    Padstack,
    PadstackRef,
    Pin,
    PinText,
    Via,
    pin_source_reference,
    via_source_reference,
)
from plaineda.footprint.electrical import Electrical, Net
from plaineda.footprint.package import read
from plaineda.footprint.properties import Assignment, Definition
from plaineda.footprint.sources import Sources
from plaineda.footprint.unit_conversion import convert_sources_units

ROOT = Path(__file__).resolve().parents[2]


def land_pair(root: Path, *, x: str = "0.54", variant: str = "rectangle") -> Path:
    """Edit a shipped source package using only authored geometry and membership."""
    package = root / "input"
    initialize_workspace(root / "workspace")
    shutil.copytree(ROOT / "docs/examples/footprint/smd-pair", package)
    path = package / "footprint.toml"
    electrical = {
        "nets": [{"id": "net:SIG", "name": "SIG"}, {"id": "net:GND", "name": "GND"}],
        "relations": [
            {
                "id": "relation:SIG",
                "kind": "NET_MEMBERS",
                "members": ["pin:number:1"],
                "net": "net:SIG",
            },
            {
                "id": "relation:GND",
                "kind": "NET_MEMBERS",
                "members": ["pin:number:2"],
                "net": "net:GND",
            },
        ],
    }
    if variant == "same-net":
        electrical["relations"] = [
            {
                "id": "relation:SIG",
                "kind": "NET_MEMBERS",
                "members": ["pin:number:1", "pin:number:2"],
                "net": "net:SIG",
            }
        ]
    elif variant == "unassigned":
        electrical["relations"] = electrical["relations"][:1]
    electrical["schema"] = "plaineda/footprint-electrical/1"
    (package / "electrical.toml").write_text(dumps(table(freeze(electrical))), encoding="utf-8")
    manifest = load(path)
    path.write_text(
        dumps(
            manifest.with_field(
                "domains",
                table(manifest.require("domains")).with_field("electrical", "electrical.toml"),
            )
        ),
        encoding="utf-8",
    )
    pin_path = package / "footprint.sources/pins.toml"
    pins = load(pin_path)
    rows = tuple(table(row) for row in pins.require("pins"))
    rows = (rows[0].with_field("x", D("-0.44")), rows[1].with_field("x", D(x)))
    recipe_path = package / "footprint.sources/padstacks/SMD_1_0x1_2.toml"
    recipe = load(recipe_path)
    pads = tuple(
        table(row).with_field("width", D("0.96"))
        if table(row).get("category") == "REGULAR"
        else table(row)
        for row in recipe.require("pads")
    )
    if variant in {"disks", "corner", "rotated", "bottom"}:
        first, second = pads[-1], pads[-1]
        if variant in {"disks", "corner"}:
            disk = table(
                freeze(
                    {
                        "selector": "TOP",
                        "category": "REGULAR",
                        "shape": "CIRCLE",
                        "diameter": D("0.96"),
                        "offset_x": 0,
                        "offset_y": 0,
                    }
                )
            )
            first = (
                disk
                if variant == "disks"
                else table(
                    freeze(
                        {
                            "selector": "TOP",
                            "category": "REGULAR",
                            "shape": "SQUARE",
                            "width": 1,
                            "offset_x": 0,
                            "offset_y": 0,
                        }
                    )
                )
            )
            second = disk if variant == "disks" else disk.with_field("diameter", 1)
            rows = (rows[0].with_field("x", 0), rows[1].with_field("y", D(x)))
            if variant == "corner":
                rows = (rows[0], rows[1].with_field("x", D("0.84")).with_field("y", D("0.94")))
        elif variant == "rotated":
            rows = tuple(
                row.with_field("x", 0).with_field("y", y).with_field("rotation", 90)
                for row, y in zip(rows, (D("-0.44"), D("0.74")), strict=True)
            )
            second = second.with_field("offset_x", D("-0.20"))
        else:
            second = second.with_field("selector", "BOTTOM")
        recipe_path.write_text(
            dumps(recipe.with_field("pads", (*pads[:-1], first))), encoding="utf-8"
        )
        other = recipe_path.with_name("OTHER.toml")
        other.write_text(
            dumps(recipe.with_field("name", "OTHER").with_field("pads", (second,))),
            encoding="utf-8",
        )
        rows = (rows[0], rows[1].with_field("padstack", "OTHER"))
        manifest = load(path)
        domains = table(manifest.require("domains"))
        path.write_text(
            dumps(
                manifest.with_field(
                    "domains",
                    domains.with_field(
                        "padstacks",
                        (
                            "footprint.sources/padstacks/SMD_1_0x1_2.toml",
                            "footprint.sources/padstacks/OTHER.toml",
                        ),
                    ),
                )
            ),
            encoding="utf-8",
        )
    else:
        recipe_path.write_text(dumps(recipe.with_field("pads", pads)), encoding="utf-8")
    pin_path.write_text(dumps(pins.with_field("pins", rows)), encoding="utf-8")
    return path


def invoke_conversion(path: Path, *options: str) -> tuple[int, dict]:
    output = StringIO()
    with redirect_stdout(output):
        code = main(
            [
                "convert",
                str(path),
                *options,
                "--workspace",
                str(path.parent.parent / "workspace"),
                "--json",
            ],
            checkout=ROOT,
        )
    return code, json.loads(output.getvalue())


@pytest.mark.parametrize(
    "variant,x",
    [
        ("rectangle", "0.54"),
        ("rectangle", "0.56"),
        ("rotated", "0.54"),
        ("disks", "0.74"),
        ("corner", "0.84"),
    ],
)
@pytest.mark.parametrize("in_place", [False, True])
def test_public_conversion_refuses_new_land_contact(
    tmp_path: Path, variant: str, x: str, in_place: bool
):
    path = land_pair(tmp_path, x=x, variant=variant)
    before = {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    destination = tmp_path / "converted"
    options = [] if in_place else ["--output", str(destination)]
    code, result = invoke_conversion(path, "--accuracy", "1", *options)
    assert code != 0, result
    assert result["error"] == "FOOTPRINT_UNIT_CONVERSION_PAD_COLLISION"
    for value in ("'SIG'", "'GND'", "TOP", "'1'", "'2'"):
        assert value in result["message"]
    assert "pins[number=1]" in result["location"]
    assert "pins[number=2]" in result["location"]
    assert "finer" in result["remedy"]
    assert not destination.exists()
    assert {
        p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()
    } == before


@pytest.mark.parametrize(
    "variant,x,unit,accuracy",
    [
        ("rectangle", "0.74", "mm", "1"),
        ("rectangle", "0.50", "mm", "1"),
        ("rectangle", "0.54", "um", "0"),
        ("same-net", "0.54", "mm", "1"),
        ("unassigned", "0.54", "mm", "1"),
        ("bottom", "0.54", "mm", "1"),
        ("disks", "0.84", "mm", "1"),
    ],
)
def test_public_conversion_land_contact_controls(
    tmp_path: Path, variant: str, x: str, unit: str, accuracy: str
):
    path = land_pair(tmp_path, x=x, variant=variant)
    original = read(path)
    destination = tmp_path / "converted"
    code, result = invoke_conversion(
        path, "--unit", unit, "--accuracy", accuracy, "--output", str(destination)
    )
    assert code == 0, result
    reopened = read(destination / "footprint.toml")
    assert reopened.units == Units(unit, int(accuracy))
    assert {(m.pin.number, m.net.name) for m in reopened.net_members.members} == {
        (m.pin.number, m.net.name) for m in original.net_members.members
    }
    assert Path(result["report"]).is_file()
    if variant == "rectangle" and x != "0.50":
        source = Sources.resolved(reopened)
        width = next(p.width for p in source.padstacks[0].pads if p.category == "REGULAR")
        gap = source.pins[1].position.x - source.pins[0].position.x - width
        assert gap == (D("20") if unit == "um" else D("0.1"))


@pytest.mark.parametrize("turns", [1, 2, 3, -1])
def test_bottom_offset_lands_follow_literal_pin_numbers(tmp_path: Path, turns: int):
    path = land_pair(tmp_path, variant="rotated")
    pin_path = path.parent / "footprint.sources/pins.toml"
    document = load(pin_path)
    rows = []
    for raw in document.require("pins"):
        row = table(raw)
        x, y = row.require("x"), row.require("y")
        for _ in range(turns % 4):
            x, y = -y, x
        rows.append(
            row.with_field("x", x).with_field("y", y).with_field("rotation", 90 + 90 * turns)
        )
    # Source row order and private legacy IDs cannot be the matching key.
    pin_path.write_text(dumps(document.with_field("pins", tuple(reversed(rows)))), encoding="utf-8")
    for recipe_path in (path.parent / "footprint.sources/padstacks").glob("*.toml"):
        recipe = load(recipe_path)
        pads = tuple(
            table(raw).with_field("selector", "BOTTOM")
            if table(raw).get("category") == "REGULAR"
            else table(raw)
            for raw in recipe.require("pads")
        )
        recipe_path.write_text(dumps(recipe.with_field("pads", pads)), encoding="utf-8")
    code, result = invoke_conversion(path, "--accuracy", "1")
    assert code != 0
    assert result["error"] == "FOOTPRINT_UNIT_CONVERSION_PAD_COLLISION"
    assert "BOTTOM" in result["message"]


POLICY = QuantizationPolicy("ROUND_HALF_EVEN", "footprint/units.adoc#policy-a-half-even")
TARGET = Units("mm", 3)


def contacts(kind: str) -> tuple[Sources, str, str]:
    origin = Point(D(0), D(0))
    recipe = Padstack(
        EntityId("padstack:test"),
        "CONTACT",
        "THROUGH",
        Drill("CIRCLE_DRILL", D("0.1"), D("0.1"), "PLATED", origin),
        tuple(
            Pad(layer, "REGULAR", "CIRCLE", D("0.25"), D("0.25"), origin)
            for layer in ("TOP", "BOTTOM")
        ),
    )
    source = replace(
        Sources.empty(EntityId("footprint:contacts"), "Contacts", Units("mm", 4)),
        padstacks=(recipe,),
        electrical=Electrical((Net(EntityId("net:GND"), "GND"),)),
    )
    first = Point(D("0.4005"), D("0.4"))
    second = Point(D("0.8"), D("0.4"))
    if kind == "via":
        via = Via(EntityId("via:first"), None, PadstackRef(recipe.name), first, net="GND")
        other_via = replace(via, id=EntityId("via:second"), position=second)
        source = replace(source, vias=(via, other_via))
        owner, other = (via_source_reference(item, (recipe,)) for item in source.vias)
    else:
        pin = Pin(
            EntityId("pin:first"),
            None,
            "MECHANICAL",
            "",
            "",
            PadstackRef(recipe.name),
            first,
            D(0),
            False,
            PinText(1, origin, D(0), False, "CENTER"),
        )
        other_pin = replace(pin, id=EntityId("pin:second"), position=second)
        source = replace(source, pins=(pin, other_pin))
        owner, other = (pin_source_reference(item) for item in source.pins)
    return source, owner, other


@pytest.mark.parametrize("kind", ("via", "mechanical"))
def test_factual_contact_policy_converts_and_rewrites_property_reference(kind: str, tmp_path: Path):
    source, owner, _ = contacts(kind)
    source = replace(
        source,
        definitions=(Definition("TAG", "STRING", ("vias", "pins"), False, "", None, None),),
        assignments=(Assignment(owner, "TAG", "keep"),),
    )
    converted = convert_sources_units(source, TARGET, policies={(owner, "position.x"): POLICY})
    result = converted.sources
    placed = result.vias if kind == "via" else result.pins
    assert tuple(item.position for item in placed) == (
        Point(D("0.4"), D("0.4")),
        Point(D("0.8"), D("0.4")),
    )
    new_owner = (
        via_source_reference(result.vias[0], result.padstacks)
        if kind == "via"
        else pin_source_reference(result.pins[0])
    )
    assert result.assignments == (Assignment(new_owner, "TAG", "keep"),)
    changed = [row for row in converted.report if row.quantized]
    assert len(changed) == 1
    assert (changed[0].owner, changed[0].field) == (owner, "position.x")
    assert changed[0].quantization_evidence == POLICY.evidence
    assert source.units == Units("mm", 4)
    assert (source.vias or source.pins)[0].position.x == D("0.4005")
    package = result.write(tmp_path / "converted", tmp_path / "state")
    reopened = Sources.resolved(package)
    assert reopened.assignments == result.assignments
    assert tuple(item.position for item in (reopened.vias or reopened.pins)) == tuple(
        item.position for item in placed
    )
    rewritten = reopened.write(tmp_path / "rewritten", tmp_path / "state")
    assert rewritten.semantic_state == package.semantic_state


@pytest.mark.parametrize("kind", ("via", "mechanical"))
@pytest.mark.parametrize("wrong_scope", ("owner", "field"))
def test_factual_contact_policy_cannot_authorize_another_owner_or_field(
    kind: str,
    wrong_scope: str,
):
    source, owner, other = contacts(kind)
    key = (other, "position.x") if wrong_scope == "owner" else (owner, "position.y")
    with pytest.raises(PlainEDAError) as caught:
        convert_sources_units(source, TARGET, policies={key: POLICY})
    assert caught.value.diagnostic.code == "UNCHARACTERIZED_QUANTIZATION"
    assert caught.value.diagnostic.location == owner + ".position.x"


@pytest.mark.parametrize("kind", ("via", "mechanical"))
def test_stale_factual_contact_policy_is_refused_even_with_a_default(kind: str):
    source, owner, _ = contacts(kind)
    with pytest.raises(PlainEDAError) as caught:
        convert_sources_units(
            source,
            TARGET,
            policies={(owner, "position.z"): POLICY},
            default_quantization=POLICY,
        )
    assert caught.value.diagnostic.code == "UNUSED_QUANTIZATION_POLICY"
    assert caught.value.diagnostic.location == owner + ".position.z"
