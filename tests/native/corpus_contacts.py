"""Private-corpus effective-contact regression, explicitly excluding full extraction.

This projection is a test fixture, never an authored recipe recovery API. Native
NULL provenance, artwork, properties, unused/named text-block metadata, technology,
constraints, electrical state and STEP are outside its stated comparison scope.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, table
from plaineda.core.transactions import atomic_json
from plaineda.core.values import Units
from plaineda.footprint.contacts import Padstack, Pin
from plaineda.footprint.operations import create
from plaineda.footprint.package import Footprint, read
from plaineda.footprint.parameters import TextBlock
from plaineda.native.allegro import contacts, textblocks
from plaineda.native.allegro.build import build, verify
from plaineda.native.allegro.contacts import native_point, numeric, related
from plaineda.native.allegro.observation import Foreign, Observation, observe
from plaineda.native.allegro.runtime import Runtime


def project(observation: Observation, destination: Path, state: Path) -> None:
    """Materialize only the explicitly scoped effective-contact test fixture."""
    if observation.design_type != ("SYMBOL", "PACKAGE"):
        raise PlainEDAError("PROJECTION_UNSUPPORTED", "A Package Symbol is required.")
    design = dict(observation.parameters)["paramDesign"]
    units = Units(
        {"millimeters": "mm", "mils": "mil", "inches": "in", "microns": "um"}[
            str(design.get("units"))
        ],
        int(str(design.get("accuracy"))),
    )
    footprint = create(destination, "Effective contacts regression", state, units=units)
    root = observation.object(observation.root).attributes
    padstacks = related(root.get("padstacks"), observation)
    ids = {item.locator: f"padstack:test-{index}" for index, item in enumerate(padstacks)}
    (destination / "padstacks").mkdir()
    for index, item in enumerate(padstacks):
        data = item.attributes
        if data.get("holeType") != "none" or data.get("usage") != "Smd":
            raise PlainEDAError("PROJECTION_UNSUPPORTED", "Only undrilled SMD recipes are scoped.")
        pads = []
        for pad in related(data.get("pads"), observation):
            fields = pad.attributes
            shape = fields.get("figureName")
            if shape == "NULL":
                continue
            layer, category = str(fields.get("layer")), str(fields.get("type"))
            selector = layer.split("/", 1)[-1]
            if selector.startswith(("SOLDERMASK_", "PASTEMASK_")):
                category = selector.split("_")[0]
            else:
                category = {"ANTI": "ANTIPAD"}.get(category, category)
            bounds = fields.get("bBox")
            if (
                not isinstance(bounds, tuple)
                or len(bounds) != 2
                or shape not in {"CIRCLE", "RECTANGLE"}
            ):
                raise PlainEDAError("PROJECTION_UNSUPPORTED", "Unsupported effective pad geometry.")
            low, high = (
                native_point(value, Units(units.name, units.accuracy + 1)) for value in bounds
            )
            offset = native_point(fields.get("offset"), units)
            row = {
                "selector": selector,
                "category": category,
                "shape": shape,
                "offset_x": offset.x,
                "offset_y": offset.y,
            }
            if shape == "CIRCLE":
                if high.x - low.x != high.y - low.y:
                    raise PlainEDAError("PROJECTION_UNSUPPORTED", "Unequal circle bounds.")
                row["diameter"] = high.x - low.x
            else:
                row.update(width=high.x - low.x, height=high.y - low.y)
            pads.append(row)
        document = table(
            freeze(
                {
                    "schema": "plaineda/footprint-padstack/1",
                    "id": ids[item.locator],
                    "name": str(data.get("name")),
                    "usage": "SMD",
                    "drill": {"kind": "NONE"},
                    "pads": pads,
                }
            )
        )
        (destination / f"padstacks/recipe-{index}.toml").write_text(
            dumps(document), encoding="utf-8"
        )
    attached = dict(observation.inventory).get("pin_text")
    if not isinstance(attached, tuple):
        raise PlainEDAError("PROJECTION_UNSUPPORTED", "Pin text observation is required.")
    texts = {
        row[0].representation: related(row[1], observation)
        for row in attached
        if isinstance(row, tuple) and len(row) == 2 and isinstance(row[0], Foreign)
    }
    pins = []
    blocks = {}
    for index, item in enumerate(related(root.get("pins"), observation)):
        fields = item.attributes
        definition = fields.get("definition")
        if not isinstance(definition, Foreign):
            raise PlainEDAError("PROJECTION_UNSUPPORTED", "Pin padstack definition is missing.")
        position = native_point(fields.get("xy"), units)
        mechanical = fields.get("isMech") is True
        row = {
            "id": f"pin:test-{index}",
            "index": index,
            "kind": "MECHANICAL" if mechanical else "NUMBERED",
            "padstack": ids[definition.representation],
            "x": position.x,
            "y": position.y,
            "rotation": numeric(fields.get("rotation"), Units("mm", 4)),
            "mirrored": fields.get("isMirrored") is True,
        }
        pin_texts = texts.get(item.locator, ())
        if len(pin_texts) != (0 if mechanical else 1):
            raise PlainEDAError("PROJECTION_UNSUPPORTED", "Unsupported pin text cardinality.")
        if pin_texts:
            text = pin_texts[0].attributes
            location = native_point(text.get("xy"), units)
            row["number"] = str(fields.get("number"))
            row["presentation"] = {
                "text_block": int(str(text.get("textBlock"))),
                "offset_x": location.x - position.x,
                "offset_y": location.y - position.y,
                "rotation": numeric(text.get("rotation"), Units("mm", 4)),
                "mirrored": text.get("isMirrored") is True,
                "justify": str(text.get("justify")),
            }
            block = int(str(text.get("textBlock")))
            definition = dict(observation.parameters)[f"paramTextBlock:{block}"]
            blocks[block] = {
                "id": f"textblock:test-{block}",
                "index": block - 1,
                "width": numeric(definition.get("width"), units),
                "height": numeric(definition.get("height"), units),
                "line_width": numeric(definition.get("photoWidth"), units),
                "character_spacing": numeric(definition.get("charSpace"), units),
                "line_spacing": numeric(definition.get("lineSpace"), units),
            }
        pins.append(row)
    (destination / "pins.toml").write_text(
        dumps(table(freeze({"schema": "plaineda/footprint-pins/1", "pins": pins}))),
        encoding="utf-8",
    )
    manifest = footprint.manifest
    domains = (
        table(manifest.require("domains"))
        .with_field("pins", "pins.toml")
        .with_field(
            "padstacks",
            tuple(
                p.relative_to(destination).as_posix()
                for p in sorted((destination / "padstacks").glob("*.toml"))
            ),
        )
        .with_field("parameters", "parameters.toml")
    )
    (destination / "footprint.toml").write_text(
        dumps(manifest.with_field("domains", domains)), encoding="utf-8"
    )
    bounds = design.get("bBox")
    if not isinstance(bounds, tuple) or len(bounds) != 2:
        raise PlainEDAError("PROJECTION_UNSUPPORTED", "Missing design bounds.")
    low, high = (native_point(value, units) for value in bounds)
    document = footprint.section("design").with_field(
        "extents", table(freeze({"min_x": low.x, "min_y": low.y, "max_x": high.x, "max_y": high.y}))
    )
    (destination / "design.toml").write_text(dumps(document), encoding="utf-8")
    parameters = footprint.section("parameters").with_field(
        "text_blocks", tuple(table(freeze(blocks[index])) for index in sorted(blocks))
    )
    (destination / "parameters.toml").write_text(dumps(parameters), encoding="utf-8")


def verify_projection(footprint: Footprint, source: Observation) -> None:
    """Check the projected fixture against the source's complete effective pad queries."""
    native_pins = related(source.object(source.root).attributes.get("pins"), source)
    pins = Pin.read_all(footprint.section("pins"))
    identified = {pin.id.value: native_pins[pin.index] for pin in pins}
    contacts.verify(
        tuple(Padstack.read(section.document) for section in footprint.padstacks),
        pins,
        footprint.units,
        source,
        identified,
    )
    textblocks.verify(TextBlock.read_all(footprint.section("parameters")), footprint.units, source)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("files", nargs="+")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.dataset.is_symlink() or args.dataset.is_junction():
        parser.error("The corpus root cannot be a link")
    dataset, output = args.dataset.resolve(), args.output.resolve()
    if (
        not dataset.is_dir()
        or output.exists()
        or output.is_relative_to(dataset)
        or dataset.is_relative_to(output)
    ):
        parser.error("Select an existing corpus and a new external evidence directory")
    sources = []
    for name in args.files:
        source = dataset / name
        if (
            not source.resolve().is_relative_to(dataset)
            or source.is_symlink()
            or source.is_junction()
            or not source.is_file()
            or source.suffix.lower() != ".dra"
            or any(p.is_symlink() or p.is_junction() for p in source.parents if p != dataset.parent)
        ):
            parser.error("Select existing DRA files within the corpus without links")
        sources.append((name, source))
    if len({source.resolve() for _, source in sources}) != len(sources):
        parser.error("Select each source once")
    runtime = Runtime.discover(timeout=120)
    output.mkdir(parents=True)
    records = []
    for index, (name, source) in enumerate(sources):
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        case = output / f"case-{index:04d}"
        case.mkdir()
        record = {
            "file": name,
            "sha256": digest,
            "scope": "effective-contacts",
            "full_roundtrip": False,
        }
        try:
            observed = observe(source, case / "source", runtime)
            project(observed, case / "package", case / "state")
            footprint = read(case / "package")
            verify_projection(footprint, observed)
            result = build(footprint, case / "result.dra", case / "state", runtime)
            # Read the saved output once more, outside the builder's own gate.
            verify(footprint, observe(result.output, case / "final", runtime))
            record.update(
                status="passed",
                pins=len(footprint.section("pins").require("pins")),
                padstacks=len(footprint.padstacks),
                drc_count=result.drc_count,
                source_projection_verified=True,
            )
        except PlainEDAError as exc:
            if exc.diagnostic.code == "CANCELLED":
                raise KeyboardInterrupt from exc
            record.update(status="failed", code=exc.diagnostic.code, diagnostic=str(exc))
        if hashlib.sha256(source.read_bytes()).hexdigest() != digest:
            raise ValueError("The original source changed")
        record["original_unchanged"] = True
        records.append(record)
        atomic_json(output / "cases.json", records)
        print(json.dumps(record), flush=True)
    summary = {
        "scope": "effective-contacts",
        "full_roundtrip": False,
        "excluded": [
            "authored NULL/default provenance",
            "artwork",
            "properties",
            "unused/named text-block metadata and TrueType styles",
            "technology",
            "constraints",
            "electrical state",
            "STEP",
        ],
        "statuses": dict(Counter(row["status"] for row in records)),
        "pins": sum(row.get("pins", 0) for row in records),
    }
    atomic_json(output / "summary.json", summary)
    return int(any(row["status"] != "passed" for row in records))


if __name__ == "__main__":
    raise SystemExit(main())
