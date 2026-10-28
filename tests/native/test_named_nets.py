"""Named net topology and all CSet assignment owners survive isolated native rebuilds."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path as FilePath
from uuid import uuid4

ROOT = FilePath(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import freeze, table
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Artwork, Circle, Entity, Kind, Line, Path, Point
from plaineda.footprint.constraints import Assignment, Constraints, Definition, Value
from plaineda.footprint.contacts import Drill, Pad, Padstack, PadstackRef, Pin, PinText
from plaineda.footprint.electrical import Electrical, Net
from plaineda.footprint.properties import (
    Assignment as PropertyAssignment,
)
from plaineda.footprint.properties import (
    Definition as PropertyDefinition,
)
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.build import build
from plaineda.native.allegro.identities import entity_identity
from plaineda.native.allegro.metadata import read as read_metadata
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import verify
from plaineda.native.allegro.source_reader import read
from tests.fixtures.pad_masters import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeNamedNetTests(unittest.TestCase):
    def test_named_shape_connected_cline_and_four_cset_assignments_two_generations(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Named Footprint net evidence: {root}", flush=True)
        zero = Point(D(0), D(0))
        recipe = Padstack(
            EntityId("padstack:pin"),
            "NAMED_PIN",
            "THROUGH_PIN",
            Drill("CIRCLE_DRILL", D("0.5"), D("0.5"), "PLATED", zero),
            tuple(Pad(layer, "REGULAR", "CIRCLE", D(1), D(1), zero) for layer in ("BOTTOM", "TOP")),
        )
        pin = Pin(
            EntityId("pin:one"),
            0,
            "NUMBERED",
            "1",
            "",
            PadstackRef(recipe.name),
            Point(D(-6), D(-6)),
            D(0),
            False,
            PinText(1, zero, D(0), False, "CENTER"),
        )
        net = Net(EntityId("net:supply"), "AUTH_SUPPLY")
        state = Electrical((net,))
        path = Entity(
            EntityId("entity:cline"),
            Kind.CLINE,
            "ETCH/TOP",
            Path((Line(zero, Point(D(4), D(0))),)),
            D("0.1"),
            net=net.name,
        )
        shape = Entity(
            EntityId("entity:shape"),
            Kind.SHAPE,
            "ETCH/TOP",
            Circle(zero, D(1)),
            filled=True,
            net=net.name,
        )
        definitions = (
            Definition(
                EntityId("constraint:electrical"),
                "Electrical",
                "AUTH_ELECTRICAL",
                (Value("Minimum_Line_Width", D("0.2")),),
            ),
            Definition(
                EntityId("constraint:physical"),
                "Physical",
                "AUTH_PHYSICAL",
                (Value("width_min", D("0.15"), "TOP"),),
            ),
            Definition(
                EntityId("constraint:spacing"),
                "Spacing",
                "AUTH_SPACING",
                (Value("line_line", D("0.25"), "TOP"),),
            ),
            Definition(
                EntityId("constraint:same-net"),
                "SameNet",
                "AUTH_SAME_NET",
                (Value("line_line", D("0.05"), "TOP"),),
            ),
        )
        constraints = Constraints(
            definitions,
            tuple(Assignment(net.id.value, definition.id) for definition in definitions),
        )
        authored = replace(
            sources(),
            masters=(),
            padstacks=(recipe,),
            pins=(pin,),
            artworks=(
                Artwork("ETCH/TOP", sources().units, (shape, path), "ETCH/TOP"),
            ),
            electrical=state,
            constraints=constraints,
        )
        runtime = Runtime.discover(timeout=120)
        first = build(
            authored.write(root / "sources", root / "state"),
            root / "first.dra",
            root / "state",
            runtime,
        )
        actual = read(
            observe(first.output, root / "first-independent", runtime), authored.id, authored.name
        ).sources
        # A sparse authored source deliberately omits the runtime's deterministic
        # stackup, text blocks and editing defaults. Compare its explicit net,
        # geometry and assignment intent; the complete observed snapshot below
        # must then converge without excluding any structured state.
        self.assertEqual(actual.electrical, authored.electrical)
        self.assertEqual(actual.constraints, authored.constraints)
        self.assertEqual(actual.artworks, authored.artworks)
        self.assertEqual(actual.pins, authored.pins)
        self.assertEqual(first.geometry_normalizations, ())
        second = build(
            actual.write(root / "relocated/sources", root / "state"),
            root / "second.dra",
            root / "state",
            runtime,
        )
        after = read(
            observe(second.output, root / "second-independent", runtime), authored.id, authored.name
        ).sources
        self.assertEqual(verify(actual, after), ())

    def test_duplicate_equal_shape_net_ownership_without_private_identity_two_generations(self):
        root = ROOT / ".plaineda/native-tests/duplicate-shape-net-owners" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Duplicate Artwork net-owner evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=120)
        units = Units("mm", 4)
        base = Sources.empty(
            EntityId("footprint:duplicate-net-owners"), "Duplicate net owners", units
        )
        design = base.design.with_field(
            "extents",
            table(freeze({"min_x": -10, "min_y": -10, "max_x": 10, "max_y": 10})),
        )
        left = Entity(
            EntityId("shape:left-net"),
            Kind.SHAPE,
            "ETCH/TOP",
            Circle(Point(D(0), D(0)), D(2)),
            filled=True,
            net="NET_A",
        )
        right = Entity(
            EntityId("shape:right-net"),
            Kind.SHAPE,
            "ETCH/TOP",
            Circle(Point(D(0), D(0)), D(2)),
            filled=True,
            net="NET_B",
        )
        artwork = Artwork("ETCH/TOP", units, (left, right), "ETCH/TOP")
        authored = replace(
            base,
            design=design,
            definitions=(
                PropertyDefinition("PEDA_NET_OWNER", "STRING", ("shapes",), False, "", None, None),
            ),
            assignments=(
                PropertyAssignment(left.id.value, "PEDA_NET_OWNER", "A"),
                PropertyAssignment(right.id.value, "PEDA_NET_OWNER", "B"),
            ),
            electrical=Electrical(
                (Net(EntityId("net:a"), "NET_A"), Net(EntityId("net:b"), "NET_B"))
            ),
            artworks=(artwork,),
        )

        def assert_marker_free(observation):
            shapes = tuple(
                item
                for item in observation.objects
                if item.attributes.get("objType") == "shape"
                and item.attributes.get("layer") == "ETCH/TOP"
            )
            self.assertEqual(len(shapes), 2)
            self.assertTrue(all(not entity_identity(item) for item in shapes))
            self.assertIsNone(read_metadata(observation))
            inventory = dict(observation.inventory)
            self.assertIsNone(inventory.get("plaineda_state"))
            self.assertIsNone(inventory.get("plaineda_state_parts"))
            self.assertIsNone(inventory.get("exact_curves"))
            definitions = inventory.get("property_definitions", ())
            names = {
                str(dict(zip(row[::2], row[1::2], strict=True)).get("name", "")).upper()
                for row in definitions
                if isinstance(row, tuple) and len(row) % 2 == 0
            }
            self.assertNotIn("PLAINEDA_ENTITY_ID", names)

        def shape_dbids(observation):
            return {
                item.locator
                for item in observation.objects
                if item.attributes.get("objType") == "shape"
                and item.attributes.get("layer") == "ETCH/TOP"
            }

        def assert_no_synthetic_occurrence_ids(package):
            sources = tuple(package.root.rglob("*.toml"))
            self.assertTrue(sources)
            payload = "\n".join(item.read_text(encoding="utf-8") for item in sources)
            self.assertNotRegex(
                payload,
                r"entity:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
            )
            self.assertNotRegex(payload, r'id\s*=\s*"artwork:[0-9a-f]{24}"')

        first_package = authored.write(root / "authored", root / "state")
        first = build(first_package, root / "first.dra", root / "state", runtime)
        first_observation = observe(first.output, root / "first-independent", runtime)
        assert_marker_free(first_observation)
        first_sources = read(first_observation, authored.id, authored.name).sources
        first_artwork = next(item for item in first_sources.artworks if item.layer == "ETCH/TOP")
        first_owner_nets = {
            dict(entity.properties.entries)["PEDA_NET_OWNER"]: entity.net
            for entity in first_artwork.entities
        }
        self.assertEqual(first_owner_nets, {"A": "NET_A", "B": "NET_B"})

        swapped_entities = tuple(
            replace(entity, net="NET_B" if entity.net == "NET_A" else "NET_A")
            for entity in first_artwork.entities
        )
        swapped = replace(
            first_sources,
            artworks=(replace(first_artwork, entities=swapped_entities),),
        )
        with self.assertRaises(PlainEDAError):
            verify(first_sources, swapped)

        second_package = first_sources.write(root / "generation-two/sources", root / "state")
        second = build(
            second_package,
            root / "generation-two/result.dra",
            root / "state",
            runtime,
        )
        second_observation = observe(
            second.output, root / "generation-two/independent", runtime
        )
        assert_marker_free(second_observation)
        first_shape_dbids, second_shape_dbids = (
            shape_dbids(first_observation),
            shape_dbids(second_observation),
        )
        self.assertEqual(len(first_shape_dbids), 2)
        self.assertEqual(len(second_shape_dbids), 2)
        self.assertTrue(all(item.startswith("dbid:") for item in first_shape_dbids))
        self.assertTrue(all(item.startswith("dbid:") for item in second_shape_dbids))
        self.assertTrue(first_shape_dbids.isdisjoint(second_shape_dbids))
        assert_no_synthetic_occurrence_ids(second_package)
        second_sources = read(
            second_observation, authored.id, authored.name
        ).sources
        self.assertEqual(verify(first_sources, second_sources), ())
        second_artwork = next(item for item in second_sources.artworks if item.layer == "ETCH/TOP")
        second_owner_nets = {
            dict(entity.properties.entries)["PEDA_NET_OWNER"]: entity.net
            for entity in second_artwork.entities
        }
        self.assertEqual(second_owner_nets, {"A": "NET_A", "B": "NET_B"})

