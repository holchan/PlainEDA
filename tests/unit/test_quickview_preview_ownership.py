"""Literal source controls for preview completeness and mixed-layer text ownership."""

import json
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal

from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Artwork, Circle, Entity, Kind, Point
from plaineda.footprint.sources import Sources
from plaineda.footprint.text import Text
from plaineda.native.allegro import foreign_attachments, layer_state
from plaineda.native.allegro.observation import Fields, Observation
from plaineda.native.allegro.source_reader import Decoded


def context():
    units = Units("mm", 4)
    layers = ("PACKAGE GEOMETRY/ASSEMBLY_TOP", "PACKAGE GEOMETRY/SILKSCREEN_TOP")
    profile = layer_state.profile()
    # Deliberately equal colors: ownership must still distinguish the two layers.
    parameters = [("paramDesign", Fields(()))]
    for layer in layers:
        parent, child = layer.split("/")
        parameters.append(
            (
                f"paramLayerGroup:{parent}/paramLayer:{child}",
                Fields(
                    (
                        ("color", 74),
                        ("name", child),
                        ("objType", "paramLayer"),
                        ("parentName", parent),
                    )
                ),
            )
        )
    observed = Observation(
        "root",
        ("SYMBOL", "PACKAGE"),
        (),
        tuple(parameters),
        (),
        (
            (
                "layer_palette",
                (
                    profile.palette.background,
                    profile.palette.colors,
                    len(profile.palette.colors),
                    profile.patterns,
                ),
            ),
        ),
    )
    sources = Sources.empty(EntityId("preview"), "authored-title", units)
    sources = replace(
        sources,
        texts=tuple(
            Text(
                EntityId(f"label:{index}"),
                index,
                "SAME",
                Point(index, 2),
                Decimal(0),
                False,
                layer,
                None,
            )
            for index, layer in enumerate(layers)
        ),
    )
    rows = [
        {
            "points": [{"x": 100, "y": 200}, {"x": 300, "y": 400}],
            "type": "text",
            "text": "SAME",
            "color": [{"r": 117, "g": 255, "b": 217, "a": 255}],
            "class": "PACKAGE GEOMETRY",
            "subclass": subclass,
        }
        for subclass in ("ASSEMBLY_TOP", "SILKSCREEN_TOP")
    ]
    value = {
        "design": {"comps": [*rows, {}]},
        "text": {
            "comps": [
                {
                    "name": "plaineda_build",
                    "type": "Package",
                    "units": "Millimeters",
                    "accuracy": 4,
                    "pins": 0,
                }
            ]
        },
    }
    return observed, Decoded(sources, (), ()), value


def accepts(value, observed, decoded, **kwargs):
    return foreign_attachments.generated_preview(
        "_QuickViewJson", json.dumps(value).encode(), observed, decoded, **kwargs
    )


def test_empty_sentinel_cannot_omit_supported_text_or_artwork():
    observed, decoded, value = context()
    value["design"]["comps"] = [{}]
    assert not accepts(value, observed, decoded)
    circle = Entity(
        None, Kind.CIRCLE, "PACKAGE GEOMETRY/ASSEMBLY_TOP", Circle(Point(2, 4), Decimal("0.5"))
    )
    artwork = Artwork(circle.layer, decoded.sources.units, (circle,), circle.layer)
    source = replace(decoded.sources, texts=(), artworks=(artwork,))
    assert not accepts(value, observed, replace(decoded, sources=source))
    empty = replace(decoded.sources, texts=())
    assert accepts(value, observed, replace(decoded, sources=empty))


def test_mixed_layer_labels_require_exact_layer_and_multiplicity():
    observed, decoded, value = context()
    assert accepts(value, observed, decoded)
    for rows in (
        [value["design"]["comps"][0], {}],
        [value["design"]["comps"][0]] * 2 + [{}],
        value["design"]["comps"][:-1] * 2 + [{}],
    ):
        changed = deepcopy(value)
        changed["design"]["comps"] = rows
        assert not accepts(changed, observed, decoded)
    changed = deepcopy(value)
    changed["design"]["comps"][:2] = reversed(changed["design"]["comps"][:2])
    assert accepts(changed, observed, decoded)


def test_glyph_bounds_are_cache_not_exact_text_owner_identity():
    observed, decoded, value = context()
    changed = deepcopy(value)
    changed["design"]["comps"][0]["points"] = [{"x": -9000, "y": 0}, {"x": 1, "y": 2}]
    assert accepts(changed, observed, decoded)
    changed["design"]["comps"][0]["text"] = "OTHER"
    assert not accepts(changed, observed, decoded)


def test_saved_summary_name_requires_explicit_expectation():
    observed, decoded, value = context()
    value["text"]["comps"][0]["name"] = "input"
    assert not accepts(value, observed, decoded)
    assert not accepts(value, observed, decoded, design_name=decoded.sources.name)
    assert accepts(value, observed, decoded, design_name="input")


def test_unsupported_text_remains_refused_even_with_empty_sentinel():
    observed, decoded, value = context()
    source = replace(
        decoded.sources, texts=(replace(decoded.sources.texts[0], rotation=Decimal(90)),)
    )
    for rows in (value["design"]["comps"], [{}]):
        changed = deepcopy(value)
        changed["design"]["comps"] = rows
        assert not accepts(changed, observed, replace(decoded, sources=source))
