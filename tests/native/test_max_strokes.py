"""Installed Max controls preserve and edit actual canonical path strokes."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path as FilePath
from uuid import uuid4

ROOT = FilePath(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.document import freeze, table
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Artwork, Entity, Kind, Line, Path, Point
from plaineda.footprint.artwork_io import read, write
from plaineda.native.max.installation import install
from plaineda.native.max.runtime import Runtime


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Max runtime test.")
class MaxStrokeTests(unittest.TestCase):
    def test_noop_dialog_edit_common_width_rollback_and_scene_reopen(self):
        root = ROOT / ".plaineda/max-tests" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Native Max stroke evidence: {root}", flush=True)
        entity = Entity(
            EntityId("entity:strokes"),
            Kind.LINE,
            "PACKAGE GEOMETRY/ASSEMBLY_TOP",
            Path(
                (
                    Line(Point(D(0), D(0)), Point(D(2), D(0))),
                    Line(Point(D(2), D(0)), Point(D(2), D(3))),
                )
            ),
            D("0.2"),
            segment_widths=(D("0.2"), D(0)),
        )
        original = Artwork(
            entity.layer, Units("mm", 4), (entity,), layer=entity.layer
        )
        write(root / "original.toml", original)
        installation = install(
            root / "extension", root / "state", ROOT, startup=root / "startup/PlainEDA.ms"
        )
        runtime = Runtime.discover()
        for phase in ("edit", "reopen"):
            result = runtime.run(
                root / phase,
                ROOT / "tests/native/max_stroke_worker.py",
                table(freeze({"root": str(root), "phase": phase})),
                startup=installation.startup.parent,
            )
            self.assertTrue(result.get("complete"))
        self.assertEqual(read(root / "noop.toml"), original)
        edited = replace(
            original,
            entities=(replace(entity, width=D("0.4"), segment_widths=(D("0.4"), D("0.6"))),),
        )
        for filename in ("edited.toml", "restored-strokes.toml", "reopened.toml"):
            self.assertEqual(read(root / filename), edited)
        common = replace(original, entities=(replace(entity, width=D("0.5"), segment_widths=()),))
        self.assertEqual(read(root / "common-width.toml"), common)
