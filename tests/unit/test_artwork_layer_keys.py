"""Layer keys replace ordinary document IDs without weakening ownership or legacy assertions."""

import json
import shutil
import sys
import unittest
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, freeze, load, sequence, table
from plaineda.core.source_graph import Ref, SourceGraph
from plaineda.core.values import EntityId, Units
from plaineda.footprint import artwork_io
from plaineda.footprint.artwork import (
    Artwork,
    Circle,
    Entity,
    Kind,
    Line,
    Path,
    Point,
    artwork_from_data,
)
from plaineda.footprint.contacts import Drill, PadstackRef
from plaineda.footprint.package import blank, read
from plaineda.footprint.sources import Sources
from plaineda.native.allegro import foreign_attachments, layer_state
from plaineda.native.allegro.observation import Fields, Observation
from plaineda.native.allegro.source_reader import Decoded
from plaineda.native.max.edit_session import open_session, save, write_session
from plaineda.symbol.model import graphic_from_data
from plaineda.symbol.source import presentation
from tests.fixtures.board_component import component_sources
from tests.fixtures.pad_masters import sources as master_sources
from tests.support import temporary_directory


class ArtworkLayerKeyTests(unittest.TestCase):
    def setUp(self):
        temporary = temporary_directory()
        self.root = temporary.__enter__()
        self.addCleanup(temporary.__exit__, None, None, None)
        self.layer = "PACKAGE GEOMETRY/SILKSCREEN_TOP"
        self.units = Units("mm", 4)
        self.entity = Entity(
            EntityId("body"), Kind.CIRCLE, self.layer, Circle(Point(1, 2), Decimal(1))
        )
        self.art = Artwork("legacy:document", self.units, (self.entity,))
        self.source = replace(master_sources(), artworks=(self.art,))

    def test_canonical_layer_keys_relocate_and_keep_masters_independent(self):
        first = self.source.write(self.root / "first", self.root / "state")
        rows = tuple(table(row) for row in sequence(first.section("artwork").require("documents")))
        ordinary = next(row for row in rows if row.get("role", "ARTWORK") == "ARTWORK")
        self.assertEqual(set(dict(ordinary.entries)), {"layer", "file"})
        self.assertEqual(ordinary.require("layer"), self.layer)
        leaf, artwork = first.artworks[0]
        self.assertIsNone(load(leaf).get("id"))
        self.assertEqual(artwork.id, self.layer)
        self.assertEqual(
            {master.id.value for master in first.masters},
            {"master:shape:pdm_shape", "master:flash:pdm_flash"},
        )
        second = Sources.resolved(first).write(self.root / "second", self.root / "state")

        def tree(root):
            return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}

        self.assertEqual(tree(first.root), tree(second.root))
        shutil.copytree(second.root, self.root / "relocated")
        self.assertEqual(first.semantic_digest, read(self.root / "relocated").semantic_digest)

    def test_legacy_mixed_layer_source_exports_one_document_per_observed_layer(self):
        other_layer = "PACKAGE GEOMETRY/ASSEMBLY_TOP"
        mixed = replace(
            self.art,
            entities=(self.entity, replace(self.entity, id=EntityId("other"), layer=other_layer)),
        )
        legacy = self.root / "legacy.toml"
        artwork_io.write(legacy, mixed, preserve_id=True)
        first = Sources.empty(EntityId("test:mixed"), "Mixed layers", self.units).write(
            self.root / "package", self.root / "state"
        )
        domains = table(first.manifest.require("domains")).with_field(
            "artwork",
            table(
                freeze(
                    {
                        "inline": {
                            "schema": "plaineda/footprint-artwork/1",
                            "documents": [{"file": "../legacy.toml", "id": mixed.id}],
                        }
                    }
                )
            ),
        )
        first.manifest_path.write_text(
            dumps(first.manifest.with_field("domains", domains)), encoding="utf-8"
        )
        loaded = read(first.root)
        expected = {art.layer: artwork_io.source_data(art) for art in artwork_io.by_layer((mixed,))}
        exported = Sources.resolved(loaded).write(self.root / "export", self.root / "state")
        shutil.copytree(exported.root, self.root / "relocated")
        shutil.rmtree(first.root)
        shutil.rmtree(exported.root)
        legacy.unlink()
        relocated = read(self.root / "relocated")
        self.assertEqual(len(relocated.artworks), 2)
        self.assertEqual(
            {art.layer: artwork_io.source_data(art) for _, art in relocated.artworks},
            expected,
        )
        rows = sequence(relocated.section("artwork").require("documents"))
        self.assertEqual({table(row).require("layer") for row in rows}, {self.layer, other_layer})
        self.assertTrue(all(table(row).get("id") is None for row in rows))

    def test_legacy_assertions_are_checked_before_canonical_export(self):
        legacy = self.root / "legacy.toml"
        artwork_io.write(legacy, self.art, preserve_id=True)
        self.assertEqual(
            SourceGraph().resolve(Ref(str(legacy), "legacy:document"), artwork_from_data).value.id,
            "legacy:document",
        )
        with self.assertRaises(PlainEDAError) as failure:
            SourceGraph().resolve(Ref(str(legacy), "wrong"), artwork_from_data)
        self.assertEqual(failure.exception.diagnostic.code, "REFERENCE_ID_MISMATCH")
        first = Sources.empty(EntityId("test:legacy"), "Legacy", self.units).write(
            self.root / "package", self.root / "state"
        )
        manifest = first.manifest.with_field(
            "domains",
            table(first.manifest.require("domains")).with_field(
                "artwork",
                Table(
                    (
                        (
                            "inline",
                            blank("artwork").with_field(
                                "documents",
                                (Table((("file", "../legacy.toml"), ("id", "legacy:document"))),),
                            ),
                        ),
                    )
                ),
            ),
        )
        first.manifest_path.write_text(dumps(manifest), encoding="utf-8")
        restored = read(first.root)
        self.assertEqual(restored.artworks[0][1].id, self.layer)
        exported = Sources.resolved(restored).write(self.root / "export", self.root / "state")
        self.assertNotIn(
            "legacy:document", "".join(p.read_text() for p in exported.root.rglob("*.toml"))
        )
        self.assertIn('id = "legacy:document"', legacy.read_text())

    def test_duplicate_and_wrong_layer_assertions_fail_instead_of_guessing(self):
        first = self.source.write(self.root / "package", self.root / "state")
        index = first.root / "footprint.sources/artwork.toml"
        original = load(index)
        rows = sequence(original.require("documents"))
        ordinary = next(table(row) for row in rows if table(row).get("layer") == self.layer)
        index.write_text(
            dumps(original.with_field("documents", (*rows, ordinary))), encoding="utf-8"
        )
        with self.assertRaises(PlainEDAError) as failure:
            read(first.root)
        self.assertEqual(failure.exception.diagnostic.code, "DUPLICATE_ARTWORK_LAYER")
        changed = tuple(
            table(row).with_field("layer", "PACKAGE GEOMETRY/ASSEMBLY_TOP")
            if table(row) == ordinary
            else row
            for row in rows
        )
        index.write_text(dumps(original.with_field("documents", changed)), encoding="utf-8")
        with self.assertRaises(PlainEDAError) as failure:
            read(first.root)
        self.assertEqual(failure.exception.diagnostic.code, "ARTWORK_LAYER_MISMATCH")

    def test_empty_layer_save_and_stale_session_remain_guarded(self):
        first = self.source.write(self.root / "package", self.root / "state")
        leaf, _ = first.artworks[0]
        session = open_session(leaf, owner=first.root)
        transport = self.root / "session.json"
        write_session(transport, session)
        empty = replace(session.baseline, entities=())
        refreshed = save(transport, empty, self.root / "state")
        self.assertEqual(refreshed.baseline.layer, self.layer)
        self.assertIsNone(load(leaf).get("id"))
        self.assertEqual(read(first.root).artworks[0][1].entities, ())
        leaf.write_text(leaf.read_text() + "\n# Concurrent text edit\n")
        with self.assertRaises(PlainEDAError) as failure:
            save(transport, empty, self.root / "state")
        self.assertEqual(failure.exception.diagnostic.code, "SOURCE_CHANGED_DURING_EDIT")

    def test_symbol_graphic_defaults_are_sparse_without_changing_semantics(self):
        value = table(
            freeze(
                {
                    "arc_bounds": [],
                    "fill": "hollow",
                    "hatch": 0,
                    "style": "solid",
                    "width": 0,
                    "geometry": {"type": "circle", "center": [1, 2], "radius": 1},
                }
            )
        )
        compact = presentation(value)
        self.assertEqual(set(dict(compact.entries)), {"geometry"})
        self.assertEqual(graphic_from_data(value), graphic_from_data(compact))
        self.assertEqual(presentation(value.with_field("width", 2)).require("width"), 2)

    def test_legacy_unscoped_edits_keep_the_scope_when_reduced_to_one_entity(self):
        other = replace(self.entity, id=EntityId("other"), layer="PACKAGE GEOMETRY/ASSEMBLY_TOP")
        for name, entities in (("empty", ()), ("mixed", (self.entity, other))):
            with self.subTest(name=name):
                path = self.root / (name + ".toml")
                legacy = replace(self.art, entities=entities)
                artwork_io.write(path, legacy, preserve_id=True)
                session = open_session(path)
                self.assertEqual(session.baseline.id, legacy.id)
                self.assertEqual(session.baseline.layer, "")
                transport = self.root / (name + "-session.json")
                write_session(transport, session)
                candidate = replace(session.baseline, entities=(self.entity,))
                refreshed = save(transport, candidate, self.root / "state")
                self.assertEqual(refreshed.baseline, candidate)
                self.assertIsNone(load(path).get("layer"))
                before = path.read_bytes()
                save(transport, candidate, self.root / "state")
                self.assertEqual(path.read_bytes(), before)

    def test_circle_preview_checks_geometry_palette_multiplicity_and_closed_grammar(self):
        palette = layer_state.profile().palette
        etch_color = layer_state.profile().style("ETCH/TOP").color
        self.assertIsInstance(etch_color, int)
        etch_rgb = palette.colors[etch_color - 1]
        observed = Observation(
            "root",
            ("SYMBOL", "PACKAGE"),
            (),
            (
                ("paramDesign", Fields(())),
                (
                    "paramLayerGroup:PACKAGE GEOMETRY/paramLayer:SILKSCREEN_TOP",
                    Fields(
                        (
                            ("color", 24),
                            ("name", "SILKSCREEN_TOP"),
                            ("objType", "paramLayer"),
                            ("parentName", "PACKAGE GEOMETRY"),
                        )
                    ),
                ),
                (
                    "paramLayerGroup:ETCH/paramLayer:TOP",
                    Fields(
                        (
                            ("color", etch_color),
                            ("name", "TOP"),
                            ("objType", "paramLayer"),
                            ("parentName", "ETCH"),
                        )
                    ),
                ),
            ),
            (),
            (
                (
                    "layer_palette",
                    (
                        palette.background,
                        palette.colors,
                        len(palette.colors),
                        layer_state.profile().patterns,
                    ),
                ),
            ),
        )
        # Use acquired-style preview coordinates independently of the verifier.
        value = {
            "design": {
                "comps": [
                    {
                        "points": [{"x": 0, "y": 10000}, {"x": 20000, "y": 30000}],
                        "type": 3,
                        "text": "",
                        "orientation": 3,
                        "radius": 10000,
                        "width": 0,
                        "color": [{"r": 99, "g": 139, "b": 58, "a": 255}],
                        "class": "PACKAGE GEOMETRY",
                        "subclass": "SILKSCREEN_TOP",
                    },
                    {},
                ]
            },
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
        decoded = Decoded(replace(self.source, masters=(), padstacks=()), (), ())

        def accepts(candidate, source=decoded, native=observed):
            return foreign_attachments.generated_preview(
                "_QuickViewJson", json.dumps(candidate).encode(), native, source
            )

        self.assertTrue(accepts(value))
        changed_name = deepcopy(value)
        changed_name["text"]["comps"][0]["name"] = "uncharacterized"
        self.assertFalse(accepts(changed_name))
        body = Entity(
            EntityId("shape:body"),
            Kind.SHAPE,
            "ETCH/TOP",
            Circle(Point(0, 0), Decimal(2)),
            filled=True,
        )
        hole = Entity(
            EntityId("void:body"),
            Kind.VOID,
            "ETCH/TOP",
            Circle(Point(0, 0), Decimal("0.5")),
            parent=body.id.value,
        )
        etch = Artwork("ETCH/TOP", self.units, (body, hole), "ETCH/TOP")
        etch_source = replace(
            decoded,
            sources=replace(decoded.sources, artworks=(*decoded.sources.artworks, etch)),
        )
        self.assertFalse(accepts(value, source=etch_source))

        def etch_circle(center, radius, *, filled):
            x, y, size = center[0] * 10000, center[1] * 10000, radius * 10000
            red, green, blue = etch_rgb
            row = {
                "points": [
                    {"x": x - size, "y": y - size},
                    {"x": x + size, "y": y + size},
                ],
                "type": 3,
                "text": "",
                "orientation": 3,
                "radius": size,
                "width": 0,
                "color": [{"r": red, "g": green, "b": blue, "a": 255}],
                "class": "ETCH",
                "subclass": "TOP",
            }
            if filled:
                row["bgcolor"] = [{"r": red, "g": green, "b": blue, "a": 127}]
            return row

        etch_value = deepcopy(value)
        etch_value["design"]["comps"][-1:-1] = [
            etch_circle((0, 0), 2, filled=True),
            etch_circle((0, 0), 0.5, filled=False),
        ]
        self.assertTrue(accepts(etch_value, source=etch_source))
        changed_etch = deepcopy(etch_value)
        changed_etch["design"]["comps"][1]["bgcolor"][0]["a"] = 128
        self.assertFalse(accepts(changed_etch, source=etch_source))
        missing_void = deepcopy(etch_value)
        del missing_void["design"]["comps"][2]
        self.assertFalse(accepts(missing_void, source=etch_source))
        unsupported_etch = replace(
            etch,
            entities=(replace(body, filled=False), hole),
        )
        self.assertFalse(
            accepts(
                etch_value,
                source=replace(
                    decoded,
                    sources=replace(
                        decoded.sources,
                        artworks=(*decoded.sources.artworks, unsupported_etch),
                    ),
                ),
            )
        )
        for field, changed in (
            ("radius", 10001),
            ("width", 1),
            ("width", False),
            ("type", 2),
            ("orientation", 0),
            ("text", "authored"),
            ("class", "BOARD GEOMETRY"),
            ("subclass", "ASSEMBLY_TOP"),
            ("unknown", True),
            ("points", [{"x": 1, "y": 10000}, {"x": 20000, "y": 30000}]),
            ("color", [{"r": 99, "g": 139, "b": 58, "a": 254}]),
        ):
            with self.subTest(field=field):
                changed_value = deepcopy(value)
                changed_value["design"]["comps"][0][field] = changed
                self.assertFalse(accepts(changed_value))
        duplicate = deepcopy(value)
        duplicate["design"]["comps"].insert(0, deepcopy(value["design"]["comps"][0]))
        self.assertFalse(accepts(duplicate))
        missing_sentinel = deepcopy(value)
        missing_sentinel["design"]["comps"].pop()
        self.assertFalse(accepts(missing_sentinel))
        self.assertFalse(
            accepts(
                value,
                source=replace(
                    decoded,
                    sources=replace(
                        decoded.sources,
                        artworks=(
                            replace(
                                self.art,
                                entities=(
                                    replace(self.entity, geometry=Circle(Point(2, 2), Decimal(1))),
                                ),
                            ),
                        ),
                    ),
                ),
            )
        )

    def test_line_preview_matches_only_grid_exact_horizontal_and_sloped_segments(self):
        palette = layer_state.profile().palette
        observed = Observation(
            "root",
            ("SYMBOL", "PACKAGE"),
            (),
            (
                ("paramDesign", Fields(())),
                (
                    "paramLayerGroup:PACKAGE GEOMETRY/paramLayer:SILKSCREEN_TOP",
                    Fields(
                        (
                            ("color", 24),
                            ("name", "SILKSCREEN_TOP"),
                            ("objType", "paramLayer"),
                            ("parentName", "PACKAGE GEOMETRY"),
                        )
                    ),
                ),
            ),
            (),
            (
                (
                    "layer_palette",
                    (
                        palette.background,
                        palette.colors,
                        len(palette.colors),
                        layer_state.profile().patterns,
                    ),
                ),
            ),
        )
        entities = (
            Entity(
                EntityId("line:horizontal"),
                Kind.LINE,
                self.layer,
                Path((Line(Point(-2, 0), Point(2, 0)),)),
                Decimal("0.1"),
            ),
            Entity(
                EntityId("line:sloped"),
                Kind.LINE,
                self.layer,
                Path((Line(Point(2, 0), Point(3, 1)),)),
                Decimal("0.1"),
            ),
        )
        artwork = Artwork(self.layer, self.units, entities, self.layer)
        decoded = Decoded(
            replace(self.source, masters=(), padstacks=(), artworks=(artwork,)), (), ()
        )
        red, green, blue = palette.colors[23]

        def row(start, end, orientation):
            return {
                "points": [
                    {"x": start[0], "y": start[1]},
                    {"x": end[0], "y": end[1]},
                ],
                "type": 2,
                "text": "",
                "orientation": orientation,
                "radius": 0,
                "width": 0,
                "color": [{"r": red, "g": green, "b": blue, "a": 255}],
                "bgcolor": None,
                "class": "PACKAGE GEOMETRY",
                "subclass": "SILKSCREEN_TOP",
            }

        value = {
            "design": {
                "comps": [
                    row((-20000, 0), (20000, 0), 2),
                    row((20000, 0), (30000, 10000), 3),
                    {},
                ]
            },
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

        def accepts(candidate, source=decoded):
            return foreign_attachments.generated_preview(
                "_QuickViewJson", json.dumps(candidate).encode(), observed, source
            )

        self.assertTrue(accepts(value))
        quickview_text = (
            "MINX=-1|MINY=-1|MAXX=-1|MAXY=-1|BK_RED=0|BK_GRN=0|BK_BLU=0|"
            f"STRING=Name: {decoded.sources.name}\nType: Package\n\nUnits:         Millimeters\n"
            "Accuracy:   4\n\nPins: 0\n"
        )
        self.assertTrue(
            foreign_attachments.generated_preview(
                "_QuickViewText", quickview_text.encode(), observed, decoded
            )
        )
        self.assertFalse(
            foreign_attachments.generated_preview(
                "_QuickViewText",
                quickview_text.replace(decoded.sources.name, "uncharacterized").encode(),
                observed,
                decoded,
            )
        )
        too_deep = (
            b"[" * (foreign_attachments._MAX_QUICKVIEW_JSON_DEPTH + 1)
            + b"0"
            + b"]" * (foreign_attachments._MAX_QUICKVIEW_JSON_DEPTH + 1)
        )
        self.assertFalse(
            foreign_attachments.generated_preview("_QuickViewJson", too_deep, observed, decoded)
        )
        reversed_lines = deepcopy(value)
        for item in reversed_lines["design"]["comps"][:2]:
            item["points"].reverse()
        self.assertTrue(accepts(reversed_lines))
        changed = deepcopy(value)
        changed["design"]["comps"][0]["points"][0]["x"] += 1
        self.assertFalse(accepts(changed))
        changed = deepcopy(value)
        changed["design"]["comps"][1]["orientation"] = 2
        self.assertFalse(accepts(changed))
        changed = deepcopy(value)
        changed["design"]["comps"].insert(0, deepcopy(value["design"]["comps"][0]))
        self.assertFalse(accepts(changed))

        vertical = replace(
            artwork,
            entities=(
                replace(
                    entities[0],
                    geometry=Path((Line(Point(1, 0), Point(1, 1)),)),
                ),
            ),
        )
        vertical_source = replace(decoded.sources, artworks=(vertical,))
        vertical_value = deepcopy(value)
        vertical_value["design"]["comps"] = [row((10000, 0), (10000, 10000), 1), {}]
        self.assertTrue(accepts(vertical_value, replace(decoded, sources=vertical_source)))

    def test_generated_preview_matches_r0402_pin_and_text_owners(self):
        sources = replace(component_sources(), artworks=())
        decoded = Decoded(sources, (), ())
        profile = layer_state.profile()
        palette = profile.palette
        layers = (
            "PACKAGE GEOMETRY/PLACE_BOUND_TOP",
            "PIN/TOP",
            "REF DES/ASSEMBLY_TOP",
        )
        parameters = [("paramDesign", Fields(()))]
        for layer in layers:
            parent, child = layer.split("/")
            parameters.append(
                (
                    f"paramLayerGroup:{parent}/paramLayer:{child}",
                    Fields(
                        (
                            ("color", profile.style(layer).color),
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
                    (palette.background, palette.colors, len(palette.colors), profile.patterns),
                ),
            ),
        )
        pin_rgb = palette.colors[profile.style("PIN/TOP").color - 1]
        outline_rgb = palette.colors[profile.style("PACKAGE GEOMETRY/PLACE_BOUND_TOP").color - 1]
        text_rgb = palette.colors[profile.style("REF DES/ASSEMBLY_TOP").color - 1]

        def pin(number, left, right):
            return {
                "points": [{"x": left, "y": -3000}, {"x": right, "y": 3000}],
                "type": 1,
                "text": number,
                "orientation": 3,
                "radius": 0,
                "width": 0,
                "color": [
                    {
                        "r": outline_rgb[0],
                        "g": outline_rgb[1],
                        "b": outline_rgb[2],
                        "a": 255,
                    }
                ],
                "bgcolor": [{"r": pin_rgb[0], "g": pin_rgb[1], "b": pin_rgb[2], "a": 127}],
                "class": "PIN",
                "subclass": "TOP",
            }

        def text(points=None):
            return {
                "points": points or [{"x": 12000, "y": -10000}, {"x": 1690, "y": 2453}],
                "type": "text",
                "text": "REF*",
                "color": [{"r": text_rgb[0], "g": text_rgb[1], "b": text_rgb[2], "a": 255}],
                "bgcolor": None,
                "class": "REF DES",
                "subclass": "ASSEMBLY_TOP",
            }

        value = {
            "design": {"comps": [pin("1", -2500, -7500), pin("2", 7500, 2500), text(), {}]},
            "text": {
                "comps": [
                    {
                        "name": "plaineda_build",
                        "type": "Package",
                        "units": "Millimeters",
                        "accuracy": 4,
                        "pins": 2,
                    }
                ]
            },
        }

        def accepts(
            candidate,
            source=decoded,
            *,
            pin_outline_layers=("PACKAGE GEOMETRY/PLACE_BOUND_TOP",),
        ):
            return foreign_attachments.generated_preview(
                "_QuickViewJson",
                json.dumps(candidate).encode(),
                observed,
                source,
                pin_outline_layers=pin_outline_layers,
            )

        self.assertTrue(accepts(value))
        centered_refdes = replace(sources.texts[0], justify="CENTER")
        centered_source = replace(sources, texts=(centered_refdes,))
        self.assertTrue(accepts(value, replace(decoded, sources=centered_source)))
        right_justified_refdes = replace(sources.texts[0], justify="RIGHT")
        right_justified_source = replace(sources, texts=(right_justified_refdes,))
        self.assertFalse(accepts(value, replace(decoded, sources=right_justified_source)))
        regenerated = deepcopy(value)
        for row in regenerated["design"]["comps"]:
            if row.get("class") == "PIN":
                row["color"] = [{"r": pin_rgb[0], "g": pin_rgb[1], "b": pin_rgb[2], "a": 255}]
        self.assertTrue(accepts(regenerated, pin_outline_layers=("PIN/TOP",)))
        self.assertFalse(accepts(regenerated))
        self.assertTrue(
            accepts(
                regenerated,
                pin_outline_layers=("PACKAGE GEOMETRY/PLACE_BOUND_TOP", "PIN/TOP"),
            )
        )
        reordered = deepcopy(value)
        reordered["design"]["comps"][:3] = reversed(reordered["design"]["comps"][:3])
        self.assertTrue(accepts(reordered))

        # QuickView text points are regenerated glyph bounds, while the typed
        # source value, layer and color remain the observable owner facts.
        render_only_change = deepcopy(value)
        render_only_change["design"]["comps"][2]["points"] = [
            {"x": 9000, "y": -10000},
            {"x": 3260, "y": 4906},
        ]
        self.assertTrue(accepts(render_only_change))

        for changed in (
            {**pin("1", -2500, -7500), "text": "9"},
            {
                **pin("1", -2500, -7500),
                "color": [{"r": 1, "g": 2, "b": 3, "a": 255}],
            },
            {
                **pin("1", -2500, -7500),
                "bgcolor": [{"r": 1, "g": 2, "b": 3, "a": 127}],
            },
            {
                **pin("1", -2500, -7500),
                "points": [{"x": -2499, "y": -3000}, {"x": -7500, "y": 3000}],
            },
            {**text(), "text": "OTHER"},
            {**text(), "subclass": "SILKSCREEN_TOP"},
            {**text(), "color": [{"r": 0, "g": 151, "b": 183, "a": 254}]},
            {**text(), "points": [{"x": 1}, {"x": 2}]},
        ):
            candidate = deepcopy(value)
            candidate["design"]["comps"][0 if changed.get("type") == 1 else 2] = changed
            self.assertFalse(accepts(candidate))

        for mutation in ("missing", "duplicate"):
            candidate = deepcopy(value)
            if mutation == "missing":
                candidate["design"]["comps"].pop(1)
            else:
                candidate["design"]["comps"].insert(1, deepcopy(value["design"]["comps"][0]))
            self.assertFalse(accepts(candidate))

        unresolved = replace(
            sources,
            pins=(replace(sources.pins[0], padstack=PadstackRef("MISSING")), *sources.pins[1:]),
        )
        self.assertFalse(accepts(value, replace(decoded, sources=unresolved)))
        unsupported_rotation = replace(
            sources,
            pins=(replace(sources.pins[0], rotation=Decimal(90)), *sources.pins[1:]),
        )
        self.assertFalse(accepts(value, replace(decoded, sources=unsupported_rotation)))

        quickview_text = (
            "MINX=-1|MINY=-1|MAXX=-1|MAXY=-1|BK_RED=0|BK_GRN=0|BK_BLU=0|"
            "STRING=Name: result\nType: Package\n\nUnits:         Millimeters\n"
            "Accuracy:   4\n\nPins: 2\n"
        )
        self.assertTrue(
            foreign_attachments.generated_preview(
                "_QuickViewText", quickview_text.encode(), observed, decoded
            )
        )
        self.assertFalse(
            foreign_attachments.generated_preview(
                "_QuickViewText",
                quickview_text.replace("Name: result", "Name: unrelated").encode(),
                observed,
                decoded,
            )
        )


class QuickViewJsonBoundsTests(unittest.TestCase):
    def test_pin_preview_matches_characterized_smd_and_through_glyphs(self):
        source = component_sources()
        recipe = source.padstacks[0]
        top = next(pad for pad in recipe.pads if pad.selector == "TOP")
        profile = layer_state.profile()
        pin_style = profile.style("PIN/TOP")
        pin_color = pin_style.color
        outline_color = profile.style("PACKAGE GEOMETRY/PLACE_BOUND_TOP").color
        observed = Observation(
            "root",
            ("SYMBOL", "PACKAGE"),
            (),
            (
                ("paramDesign", Fields(())),
                (
                    "paramLayerGroup:PACKAGE GEOMETRY/paramLayer:PLACE_BOUND_TOP",
                    Fields(
                        (
                            ("color", outline_color),
                            ("name", "PLACE_BOUND_TOP"),
                            ("objType", "paramLayer"),
                            ("parentName", "PACKAGE GEOMETRY"),
                        )
                    ),
                ),
                (
                    "paramLayerGroup:PIN/paramLayer:TOP",
                    Fields(
                        (
                            ("color", pin_color),
                            ("name", "TOP"),
                            ("objType", "paramLayer"),
                            ("parentName", "PIN"),
                        )
                    ),
                ),
            ),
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

        def derive(*, usage, shape, width, height, drill=None, pad_offset=None):
            selected = replace(
                top,
                shape=shape,
                width=width,
                height=height,
                offset=top.offset if pad_offset is None else pad_offset,
            )
            pads = tuple(selected if pad is top else pad for pad in recipe.pads)
            selected_recipe = replace(
                recipe,
                usage=usage,
                drill=recipe.drill if drill is None else drill,
                pads=pads,
            )
            decoded_sources = replace(
                source,
                padstacks=(selected_recipe,),
                artworks=(),
                texts=(),
            )
            return foreign_attachments._pin_preview_rows(observed, Decoded(decoded_sources, (), ()))

        square_rows = derive(usage="SMD", shape="SQUARE", width=Decimal(".6"), height=Decimal(".6"))
        self.assertIsNotNone(square_rows)
        assert square_rows is not None
        self.assertEqual(len(square_rows), 2)
        self.assertEqual(square_rows[0].get("type"), 1)
        outline_rgb = profile.palette.colors[outline_color - 1]
        pin_rgb = profile.palette.colors[pin_color - 1]
        expected_outline = table(
            freeze({"r": outline_rgb[0], "g": outline_rgb[1], "b": outline_rgb[2], "a": 255})
        )
        expected_fill = table(freeze({"r": pin_rgb[0], "g": pin_rgb[1], "b": pin_rgb[2], "a": 127}))
        self.assertEqual(
            square_rows[0].get("color"),
            (expected_outline,),
        )
        self.assertEqual(
            square_rows[0].get("bgcolor"),
            (expected_fill,),
        )

        circle_rows = derive(usage="SMD", shape="CIRCLE", width=Decimal(".6"), height=Decimal(".6"))
        self.assertIsNotNone(circle_rows)
        assert circle_rows is not None
        self.assertEqual(circle_rows[0].get("type"), 3)
        self.assertEqual(circle_rows[0].get("radius"), 3000)

        drill = Drill(
            "CIRCLE_DRILL",
            Decimal(".4"),
            Decimal(".4"),
            "PLATED",
            Point(Decimal(0), Decimal(0)),
        )
        through_circle = derive(
            usage="THROUGH",
            shape="CIRCLE",
            width=Decimal(".8"),
            height=Decimal(".8"),
            drill=drill,
        )
        self.assertIsNotNone(through_circle)
        assert through_circle is not None
        self.assertEqual(through_circle[0].get("type"), 3)
        self.assertEqual(through_circle[0].get("radius"), 2000)

        through_square = derive(
            usage="THROUGH",
            shape="SQUARE",
            width=Decimal(".8"),
            height=Decimal(".8"),
            drill=drill,
        )
        self.assertIsNotNone(through_square)
        assert through_square is not None
        self.assertEqual(through_square[0].get("type"), 1)
        square_points = through_square[0].get("points")
        circle_points = through_circle[0].get("points")
        assert isinstance(square_points, tuple) and isinstance(circle_points, tuple)
        self.assertEqual(
            sorted(point.get("x") for point in square_points),
            sorted(point.get("x") for point in circle_points),
        )
        self.assertEqual(
            sorted(point.get("y") for point in square_points),
            sorted(point.get("y") for point in circle_points),
        )

        offset_drill = replace(drill, offset=Point(Decimal(".1"), Decimal(0)))
        self.assertIsNone(
            derive(
                usage="THROUGH",
                shape="SQUARE",
                width=Decimal(".8"),
                height=Decimal(".8"),
                drill=offset_drill,
            )
        )
        self.assertIsNone(
            derive(
                usage="THROUGH",
                shape="RECTANGLE",
                width=Decimal(".8"),
                height=Decimal(".7"),
                drill=drill,
            )
        )

    def test_generated_preview_matches_only_exact_native_rectangle_rows(self):
        layer = "PACKAGE GEOMETRY/ASSEMBLY_TOP"
        source = component_sources()
        rectangle = Entity(
            EntityId("rectangle:preview-test"),
            Kind.RECTANGLE,
            layer,
            Path(
                (
                    Line(Point(0, 0), Point(0, 2)),
                    Line(Point(0, 2), Point(3, 2)),
                    Line(Point(3, 2), Point(3, 0)),
                    Line(Point(3, 0), Point(0, 0)),
                ),
                closed=True,
            ),
        )
        artwork = Artwork(layer, source.units, (rectangle,), layer)
        source = replace(source, artworks=(artwork,), pins=(), texts=())
        decoded = Decoded(source, (), ())
        profile = layer_state.profile()
        style = profile.style(layer)
        palette = profile.palette
        observed = Observation(
            "root",
            ("SYMBOL", "PACKAGE"),
            (),
            (
                ("paramDesign", Fields(())),
                (
                    "paramLayerGroup:PACKAGE GEOMETRY/paramLayer:ASSEMBLY_TOP",
                    Fields(
                        (
                            ("color", style.color),
                            ("name", "ASSEMBLY_TOP"),
                            ("objType", "paramLayer"),
                            ("parentName", "PACKAGE GEOMETRY"),
                        )
                    ),
                ),
            ),
            (),
            (
                (
                    "layer_palette",
                    (palette.background, palette.colors, len(palette.colors), profile.patterns),
                ),
            ),
        )
        red, green, blue = palette.colors[style.color - 1]
        row = {
            "points": [{"x": 30000, "y": 0}, {"x": 0, "y": 20000}],
            "type": 1,
            "text": "",
            "orientation": 3,
            "radius": 1,
            "width": 0,
            "color": [{"r": red, "g": green, "b": blue, "a": 255}],
            "class": "PACKAGE GEOMETRY",
            "subclass": "ASSEMBLY_TOP",
        }
        value = {
            "design": {"comps": [row, {}]},
            "text": {
                "comps": [
                    {
                        "name": "input",
                        "type": "Package",
                        "units": "Millimeters",
                        "accuracy": 4,
                        "pins": 0,
                    }
                ]
            },
        }

        def accepts(candidate, source_value=decoded, native=observed):
            return foreign_attachments.generated_preview(
                "_QuickViewJson",
                json.dumps(candidate).encode(),
                native,
                source_value,
                design_name="input",
            )

        self.assertTrue(accepts(value))
        shape_native = replace(observed, design_type=("SYMBOL", "SHAPE"))
        self.assertTrue(accepts(value, native=shape_native))
        changed_family = deepcopy(value)
        changed_family["text"]["comps"][0]["type"] = "Shape"
        self.assertFalse(accepts(changed_family, native=shape_native))
        unknown_symbol_native = replace(observed, design_type=("SYMBOL", "MECHANICAL"))
        self.assertFalse(accepts(value, native=unknown_symbol_native))
        self.assertFalse(
            foreign_attachments.generated_preview(
                "_QuickViewJson", json.dumps(value).encode(), observed, decoded
            )
        )
        for mutation in ("point", "layer", "color", "orientation", "duplicate"):
            candidate = deepcopy(value)
            target = candidate["design"]["comps"][0]
            if mutation == "point":
                target["points"][0]["x"] += 1
            elif mutation == "layer":
                target["subclass"] = "SILKSCREEN_TOP"
            elif mutation == "color":
                target["color"][0]["r"] = (target["color"][0]["r"] + 1) % 256
            elif mutation == "orientation":
                target["orientation"] = 2
            else:
                candidate["design"]["comps"].insert(0, deepcopy(target))
            self.assertFalse(accepts(candidate), mutation)

        rotated = replace(
            rectangle,
            geometry=Path(
                (
                    Line(Point(0, 0), Point(1, 1)),
                    Line(Point(1, 1), Point(3, 0)),
                    Line(Point(3, 0), Point(2, -1)),
                    Line(Point(2, -1), Point(0, 0)),
                ),
                closed=True,
            ),
        )
        unsupported = replace(source, artworks=(replace(artwork, entities=(rotated,)),))
        self.assertFalse(accepts(value, Decoded(unsupported, (), ())))

    def test_json_parser_refuses_nesting_above_the_explicit_limit(self):
        depth = foreign_attachments._MAX_QUICKVIEW_JSON_DEPTH + 1
        payload = b"[" * depth + b"0" + b"]" * depth
        self.assertIsNone(foreign_attachments._quickview_json(payload))

    def test_json_parser_accepts_the_limit_and_ignores_delimiters_inside_strings(self):
        depth = foreign_attachments._MAX_QUICKVIEW_JSON_DEPTH
        nested = b"[" * depth + b"0" + b"]" * depth
        self.assertIsNotNone(foreign_attachments._quickview_json(nested))
        strings = json.dumps({"preview": '[{]}\\"' * 100}).encode("utf-8")
        self.assertIsNotNone(foreign_attachments._quickview_json(strings))

    def test_json_parser_rejects_payload_above_observation_transport_limit(self):
        payload = b" " * (foreign_attachments._MAX_QUICKVIEW_JSON_BYTES + 1)
        self.assertIsNone(foreign_attachments._quickview_json(payload))
