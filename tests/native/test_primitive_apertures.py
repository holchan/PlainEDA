"""Primitive pad figures retain independent FLASH references through public extraction."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
NATIVE_ROOT = Path(os.environ.get("PLAINEDA_NATIVE_TEST_ROOT", ROOT / ".plaineda/native-tests"))
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId
from plaineda.footprint.contacts import (
    CornerFigure,
    DonutFigure,
    NamedFigure,
    Pad,
    PlainFigure,
    PolygonFigure,
)
from plaineda.footprint.package import read
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.build import build
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.extraction import extract
from plaineda.native.allegro.observation import Observation, observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import verify
from plaineda.native.allegro.source_reader import read as decode
from tests.fixtures.pad_masters import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro runtime test.")
class PrimitiveApertureTests(unittest.TestCase):
    def _assert_raw_apertures(self, observation: Observation) -> None:
        recipes = related(
            observation.object(observation.root).attributes.get("padstacks"), observation
        )
        expected = {
            "AP_ROUNDED_RECTANGLE": ("ROUNDED_RECTANGLE", D(".5"), ("UR", "LL"), D(0), 0),
            "AP_CHAMFERED_RECTANGLE": ("CHAMFERED_RECTANGLE", D(".6"), ("UL", "LR"), D(0), 0),
            "AP_DONUT": ("DONUT", D(0), (), D(3), 0),
            "AP_N_SIDED_POLY": ("N_SIDED_POLY", D(0), (), D(0), 10),
            "AP_RECTANGLE": ("RECTANGLE", D(0), (), D(0), 0),
        }
        self.assertEqual({recipe.attributes.get("name") for recipe in recipes}, set(expected))
        self.assertEqual(len(recipes), len(expected))
        for recipe in recipes:
            fields = recipe.attributes
            shape, radius, corners, inside, sides = expected[str(fields.get("name"))]
            pads = related(fields.get("pads"), observation)
            aperture = [pad for pad in pads if pad.attributes.get("layer") == "PIN/FILMMASKBOTTOM"]
            self.assertEqual(len(aperture), 1)
            raw = aperture[0].attributes
            self.assertEqual(raw.get("figureName"), shape)
            self.assertEqual(raw.get("flash"), "PDM_FLASH")
            self.assertLess(abs(D(str(raw.get("radius"))) - radius), D(".00005"))
            self.assertEqual(set(str(raw.get("corners") or "").split("-")) - {""}, set(corners))
            self.assertEqual(D(str(raw.get("inside"))), inside)
            self.assertEqual(raw.get("sides"), sides)
            self.assertEqual(tuple(D(str(value)) for value in raw.get("offset")), (D(0), D(0)))
            half_height = D("3.5") if corners else D(4)
            bounds = tuple(tuple(D(str(value)) for value in point) for point in raw.get("bBox"))
            self.assertEqual(bounds, ((D(-4), -half_height), (D(4), half_height)))

    def test_public_modes_and_relocated_source_only_generations(self):
        root = NATIVE_ROOT / str(uuid4())
        print(f"Primitive aperture evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=180)
        base = sources()
        bootstrap = replace(base, masters=(), padstacks=())
        seed_package = bootstrap.write(root / "bootstrap-source", root / "bootstrap-state")
        seed = build(seed_package, root / "bootstrap.dra", root / "bootstrap-state", runtime)
        complete = decode(
            observe(seed.output, root / "bootstrap-independent", runtime),
            EntityId("footprint:result"),
            "result",
        ).sources
        flash, prototype = base.masters[1], base.padstacks[0]
        variants = (
            ("ROUNDED_RECTANGLE", D(7), CornerFigure(D(".5"), ("UR", "LL"))),
            ("CHAMFERED_RECTANGLE", D(7), CornerFigure(D(".6"), ("UL", "LR"))),
            ("DONUT", D(8), DonutFigure(D(3))),
            ("N_SIDED_POLY", D(8), PolygonFigure(10)),
            ("RECTANGLE", D(8), PlainFigure()),
        )
        value = replace(
            complete,
            masters=(flash,),
            padstacks=tuple(
                replace(
                    prototype,
                    id=EntityId("padstack:" + shape),
                    name="AP_" + shape,
                    pads=(
                        Pad("TOP", "REGULAR", "CIRCLE", D(3), D(3), prototype.drill.offset),
                        Pad(
                            "FILMMASKBOTTOM",
                            "MASK",
                            shape,
                            D(8),
                            height,
                            prototype.drill.offset,
                            detail,
                            flash.name,
                        ),
                        Pad(
                            "FILMMASKTOP",
                            "MASK",
                            "FLASH",
                            D(6),
                            D(6),
                            prototype.drill.offset,
                            NamedFigure(flash.name),
                        ),
                    ),
                )
                for shape, height, detail in variants
            ),
        )
        first = root / "g1"
        package = value.write(first / "source", first / "state")
        expected = Sources.resolved(package)
        source_guard = content_digest(package.root)
        native = build(package, first / "result.dra", first / "state", runtime)
        native_guard = content_digest(native.output)
        observed = observe(native.output, first / "independent", runtime)
        self._assert_raw_apertures(observed)
        actual = decode(observed, value.id, value.name).sources
        self.assertEqual(verify(expected, actual), ())
        self.assertEqual(content_digest(package.root), source_guard)
        published = []
        for mode in ("normal", "debug"):
            result = extract(
                native.output,
                first / ("public-" + mode),
                first / ("state-" + mode),
                runtime,
                mode=mode,
                artifact_tier="full",
            )
            public = Sources.resolved(result)
            self.assertEqual(verify(actual, public), ())
            published.append(public)
            self.assertEqual(content_digest(native.output), native_guard)
            self.assertEqual(content_digest(package.root), source_guard)
        self.assertEqual(verify(*published), ())
        relocated = published[0].write(root / "relocated/source", root / "relocated/state")
        relocated_guard = content_digest(relocated.root)
        self.assertTrue(relocated.inputs)
        self.assertTrue(all(path.suffix == ".toml" for path, _ in relocated.inputs))
        fixed = Sources.resolved(read(relocated.root)).write(root / "fixed", root / "fixed-state")
        self.assertEqual(content_digest(fixed.root), relocated_guard)
        first.rename(root / "retired-g1")
        seed_package.root.rename(root / "retired-bootstrap-source")
        seed.output.rename(root / "retired-bootstrap.dra")
        self.assertFalse(first.exists())
        second = root / "g2"
        value = Sources.resolved(read(relocated.root))
        package = value.write(second / "source", second / "state")
        native = build(package, second / "result.dra", second / "state", runtime)
        observed = observe(native.output, second / "independent", runtime)
        self._assert_raw_apertures(observed)
        actual = decode(observed, value.id, value.name).sources
        self.assertEqual(verify(value, actual), ())
        self.assertEqual(content_digest(relocated.root), relocated_guard)
