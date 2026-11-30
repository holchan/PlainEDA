"""Public Footprint builds preserve void clearance before native publication."""

import contextlib
import io
import json
import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.cli import main
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Artwork, Circle, Entity, Kind, Line, Point
from plaineda.footprint.artwork import Path as Boundary
from plaineda.footprint.sources import Sources
from plaineda.footprint.text import Text
from plaineda.native.allegro import artwork_reader
from plaineda.native.allegro import library as native_library
from plaineda.native.allegro import observation as native_observation
from plaineda.native.allegro.artwork_relationships import relation
from plaineda.native.allegro.assets import Resource
from plaineda.native.allegro.build import build
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import artwork as compare_artwork
from plaineda.native.allegro.source_reader import read as decode
from tests.fixtures.padstack_names import sources as pin_sources


def artwork(
    *,
    owner_x="1",
    owner_radius="0.5",
    hole_x="0.749975",
    hole_y="0",
    radius="0.24997499999999997",
    second_x=None,
    left_edge=None,
):
    geometry = Circle(Point(D(owner_x), D(0)), D(owner_radius))
    if left_edge is not None:
        points = tuple(
            Point(D(x), D(y))
            for x, y in ((left_edge, "-0.5"), ("1.5", "-0.5"), ("1.5", "0.5"), (left_edge, "0.5"))
        )
        geometry = Boundary(tuple(Line(points[i], points[(i + 1) % 4]) for i in range(4)), True)
    owner = Entity(None, Kind.SHAPE, "ETCH/TOP", geometry, filled=True)
    hole = Entity(
        None, Kind.VOID, owner.layer, Circle(Point(D(hole_x), D(hole_y)), D(radius)), owner=owner
    )
    children = (hole,)
    if second_x is not None:
        children += (replace(hole, geometry=Circle(Point(D(second_x), D(0)), D("0.25"))),)
    return Artwork(owner.layer, Units("mm", 4), (owner, *children), owner.layer)


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro gate.")
class FootprintVoidReadbackTests(unittest.TestCase):
    def test_rectangle_void_paired_controls_pending_native_acceptance(self):
        """Pending: independently reopen the explicit rectangle and SHAPE controls."""
        points = tuple(Point(D(x), D(y)) for x, y in ((0, 0), (2, 0), (2, 2), (0, 2)))
        boundary = Boundary(tuple(Line(points[i], points[(i + 1) % 4]) for i in range(4)), True)
        rectangle = Entity(None, Kind.RECTANGLE, "ETCH/TOP", boundary, filled=True)
        shape = replace(rectangle, kind=Kind.SHAPE)
        destination = self.root / "rectangle-control.dra"
        for name, owner, hole in (
            ("rectangle-without-void", rectangle, False),
            ("shape-with-void", shape, True),
        ):
            children = (
                (
                    Entity(
                        None,
                        Kind.VOID,
                        owner.layer,
                        Circle(Point(D(1), D(1)), D("0.25")),
                        owner=owner,
                    ),
                )
                if hole
                else ()
            )
            art = Artwork(owner.layer, self.complete.units, (owner, *children), owner.layer)
            package = self.package(name, art)
            status, response = self.command(package, destination, *(("--replace",) if hole else ()))
            self.assertEqual(status, 0, response)
            observed = observe(destination, self.root / (name + "-reopen"), self.runtime)
            snapshot = artwork_reader.read(observed, self.complete.units, self.complete.id)
            actual = next(item for item in snapshot.documents if item.layer == owner.layer)
            actual_owner = next(item for item in actual.entities if item.owner is None)
            self.assertIs(actual_owner.kind, owner.kind)
            self.assertTrue(actual_owner.filled)
            self.assertEqual(compare_artwork(art, actual), ())
            actual_holes = tuple(item for item in actual.entities if item.owner is actual_owner)
            self.assertEqual(len(actual.entities), 1 + int(hole))
            self.assertEqual(len(actual_holes), int(hole))
            if hole:
                self.assertEqual(actual_holes[0].geometry, children[0].geometry)
            previous = sha256(destination.read_bytes()).hexdigest()
            bad_hole = Entity(
                None,
                Kind.VOID,
                rectangle.layer,
                Circle(Point(D(1), D(1)), D("0.25")),
                owner=rectangle,
            )
            refused = self.package(
                name + "-refusal",
                Artwork(
                    rectangle.layer, self.complete.units, (rectangle, bad_hole), rectangle.layer
                ),
            )
            status, response = self.command(refused, destination, "--replace")
            self.assertNotEqual(status, 0, response)
            self.assertIn("NATIVE_CAPABILITY_UNAVAILABLE", json.dumps(response))
            self.assertEqual(previous, sha256(destination.read_bytes()).hexdigest())

    @classmethod
    def setUpClass(cls):
        cls.root = Path(os.environ["PLAINEDA_NATIVE_TEST_ROOT"]) / "void-readback"
        cls.root.mkdir()
        print(f"Void readback evidence: {cls.root}", flush=True)
        cls.runtime = Runtime.discover(timeout=180)
        seed = Sources.empty(EntityId("void-readback"), "Void readback", Units("mm", 4))
        package = seed.write(cls.root / "bootstrap-source", cls.root / "bootstrap-state")
        result = build(
            package, cls.root / "bootstrap.dra", cls.root / "bootstrap-state", cls.runtime
        )
        cls.complete = decode(
            observe(result.output, cls.root / "bootstrap-reopen", cls.runtime), seed.id, seed.name
        ).sources
        cls.evidence = []

    def package(self, name, art, *, pins=False):
        value = replace(self.complete, artworks=(art,))
        if pins:
            pin_base = pin_sources()
            # Give the library an authored placement boundary; automatic
            # placement-bound synthesis has its own independent native gate.
            points = tuple(Point(D(x), D(y)) for x, y in ((-5, -6), (3, -6), (3, 4), (-5, 4)))
            bound = Entity(
                None,
                Kind.RECTANGLE,
                "PACKAGE GEOMETRY/PLACE_BOUND_TOP",
                Boundary(tuple(Line(points[i], points[(i + 1) % 4]) for i in range(4)), True),
                filled=True,
            )
            value = replace(
                value,
                artworks=(art, Artwork(bound.layer, value.units, (bound,), bound.layer)),
                padstacks=(pin_base.padstacks[0],),
                texts=(
                    Text(
                        EntityId("text:reference"),
                        0,
                        "REF*",
                        Point(D(0), D(-5)),
                        D(0),
                        False,
                        "REF DES/ASSEMBLY_TOP",
                        value.text_blocks[0].id,
                    ),
                ),
                pins=tuple(
                    replace(
                        pin_base.pins[0],
                        id=EntityId(f"pin:{i}"),
                        index=i,
                        kind="NUMBERED",
                        number=str(i + 1),
                        position=Point(D(-3), D(i * 2)),
                    )
                    for i in range(2)
                ),
            )
        return value.write(self.root / name, self.root / (name + "-state"))

    def command(self, package, destination, *options):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            status = main(
                [
                    "build",
                    str(package.manifest_path),
                    "--output",
                    str(destination),
                    "--timeout",
                    "180",
                    "--json",
                    *options,
                ]
            )
        text = output.getvalue()
        print(text, flush=True)
        return status, json.loads(text)

    def readings(self, source, name):
        observation = observe(source, self.root / (name + "-independent"), self.runtime)
        snapshot = artwork_reader.read(observation, Units("mm", 4), self.complete.id)
        art = next(art for art in snapshot.documents if art.layer == "ETCH/TOP")
        owner = next(entity for entity in art.entities if entity.kind is Kind.SHAPE)
        holes = tuple(entity for entity in art.entities if entity.owner is owner)
        readings = {
            "case": name,
            "radii": [
                str(entity.geometry.radius)
                for entity in (owner, *holes)
                if isinstance(entity.geometry, Circle)
            ],
            "owner_relations": [relation(owner.geometry, hole.geometry) for hole in holes],
            "sibling_relations": [
                relation(a.geometry, b.geometry)
                for i, a in enumerate(holes)
                for b in holes[i + 1 :]
            ],
        }
        self.evidence.append(readings)
        (self.root / "readings.json").write_text(
            json.dumps(self.evidence, indent=2), encoding="utf-8"
        )
        return readings

    def test_public_dra_matrix(self):
        cases = (
            ("opening", {}, True),
            ("opening-clear", {"owner_x": "0.9999"}, False),
            ("inside-tangent", {"hole_x": "0.75", "radius": "0.24999999999999997"}, True),
            ("crossing-tangent", {"hole_x": "0.75", "radius": "0.25000000000000006"}, True),
            ("exact-tangent", {"hole_x": "0.75", "radius": "0.25"}, False),
            (
                "owner-tangent",
                {
                    "owner_x": "0",
                    "owner_radius": "1.5000000000000002",
                    "hole_x": "0.75",
                    "hole_y": "1",
                    "radius": "0.25",
                },
                True,
            ),
            (
                "owner-clear",
                {
                    "owner_x": "0",
                    "owner_radius": "1.5001000000000002",
                    "hole_x": "0.75",
                    "hole_y": "1",
                    "radius": "0.25",
                },
                False,
            ),
            ("line-crossing", {"left_edge": "0.5"}, True),
            ("line-clear", {"left_edge": "0.4999"}, False),
            ("siblings-crossing", {"owner_x": "0", "owner_radius": "2", "second_x": "0.25"}, True),
            ("siblings-clear", {"owner_x": "0", "owner_radius": "2", "second_x": "0.2499"}, False),
        )
        for name, options, refused in cases:
            with self.subTest(case=name):
                package = self.package(name, artwork(**options))
                case_root = self.root / (name + "-output")
                case_root.mkdir()
                destination = case_root / "result.dra"
                status, response = self.command(package, destination)
                if refused:
                    self.assertNotEqual(status, 0, response)
                    self.assertIn("NATIVE_VOID_MISMATCH", json.dumps(response))
                    self.assertFalse(destination.exists())
                    candidates = list(case_root.rglob("native/result.dra"))
                    self.assertEqual(len(candidates), 1, candidates)
                    self.readings(candidates[0], name)
                else:
                    self.assertEqual(status, 0, response)
                    self.assertTrue(destination.is_file())
                    self.readings(destination, name)
                    if name != "exact-tangent":
                        self.assertIn("CANONICALIZED_EQUIVALENT", json.dumps(response))

    def test_library_replace_and_compiled_only_comparison_boundary(self):
        clear = self.package("library-clear", artwork(owner_x="0.9999"), pins=True)
        crossing = self.package("library-crossing", artwork(), pins=True)
        destination = self.root / "library"
        status, response = self.command(clear, destination, "--native-name", "clearance")
        self.assertEqual(status, 0, response)
        for key in ("geometry_normalizations", "compiled_geometry_normalizations"):
            records = response[key]
            self.assertTrue(records, response)
            self.assertEqual(D(str(records[0]["source"])), D("0.24997499999999997"))
            self.assertEqual(D(str(records[0]["persisted"])), D("0.24997500000000009"))
            self.assertIn("bound", records[0])

        def digests():
            return {
                p.name: sha256(p.read_bytes()).hexdigest()
                for p in destination.iterdir()
                if p.is_file()
            }

        before = digests()
        self.assertTrue({".dra", ".psm", ".pad"} <= {Path(name).suffix for name in before})
        status, response = self.command(
            crossing, destination, "--native-name", "clearance", "--replace"
        )
        self.assertNotEqual(status, 0, response)
        self.assertIn("NATIVE_VOID_MISMATCH", json.dumps(response))
        self.assertEqual(before, digests())
        self.readings(destination / "clearance.dra", "library-after-refusal")
        # Independently reload the preserved PSM/PAD bytes into a fresh Board.
        observer, functions = native_observation.program()
        load_directory = self.root / "preserved-library-load"
        self.runtime.run(
            load_directory,
            '(axlDBChangeDesignUnits "millimeters" 4 nil)\n'
            "(unless (axlDBChangeDesignExtents (list (list -100 -100) (list 100 100))) "
            '(error "PRESERVED_LIBRARY_EXTENTS_FAILED"))\n'
            '(unless (axlDBCreateSymbol (list "clearance" "PACKAGE") (list 0 0)) '
            '(error "PRESERVED_LIBRARY_LOAD_FAILED"))\n' + observer,
            new_name="preserved_library",
            new_kind="BOARD",
            resources=tuple(
                Resource.read(destination / name)
                for name in before
                if Path(name).suffix in {".psm", ".pad"}
            ),
            required=(
                *functions,
                "axlDBChangeDesignUnits",
                "axlDBChangeDesignExtents",
                "axlDBCreateSymbol",
            ),
        )
        compiled = native_observation.read(load_directory / "observation.sexp")
        view, _ = native_library.definition_view(compiled)
        definition = next(
            item
            for item in compiled.objects
            if dict(item.attributes.entries).get("type") == "PACKAGE"
        )
        snapshot = artwork_reader.read(view, clear.units, clear.id, owner=definition)
        art = next(art for art in snapshot.documents if art.layer == "ETCH/TOP")
        body = next(entity for entity in art.entities if entity.kind is Kind.SHAPE)
        hole = next(entity for entity in art.entities if entity.kind is Kind.VOID)
        self.assertEqual(relation(body.geometry, hole.geometry), "left contains right")
        self.assertEqual(body.geometry, Circle(Point(D("0.9999"), D(0)), D("0.5")))
        self.assertEqual(
            hole.geometry, Circle(Point(D("0.749975"), D(0)), D("0.24997500000000009"))
        )
        self.assertEqual(before, digests())

        tangent = self.package("compiled-only", artwork(hole_x="0.75", radius="0.25"), pins=True)
        original_read = artwork_reader.read
        injected = []

        def changed_compiled_read(*args, **kwargs):
            snapshot = original_read(*args, **kwargs)
            if kwargs.get("owner") is None:
                return snapshot
            documents = []
            for art in snapshot.documents:
                entities = tuple(
                    replace(
                        entity, geometry=replace(entity.geometry, radius=D("0.25000000000000006"))
                    )
                    if entity.kind is Kind.VOID and isinstance(entity.geometry, Circle)
                    else entity
                    for entity in art.entities
                )
                documents.append(replace(art, entities=entities))
            injected.append(True)
            return replace(snapshot, documents=tuple(documents))

        with patch.object(artwork_reader, "read", side_effect=changed_compiled_read):
            status, response = self.command(
                tangent, destination, "--native-name", "clearance", "--replace"
            )
        self.assertTrue(injected)
        self.assertNotEqual(status, 0, response)
        self.assertIn("NATIVE_VOID_MISMATCH", json.dumps(response))
        self.assertEqual(before, digests())
        (self.root / "library-digests.json").write_text(
            json.dumps(before, indent=2), encoding="utf-8"
        )
