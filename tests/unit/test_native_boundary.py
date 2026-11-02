"""Reject corrupt observations and unsupported native publication plans."""

import contextlib
import io
import json
import shutil
import sys
import unittest
from dataclasses import replace
from decimal import Decimal
from decimal import Decimal as D
from pathlib import Path
from typing import cast
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.cli import command_interface, main
from plaineda.core.composition import Composition, Source, lookup, resolve
from plaineda.core.constraints import ConstraintRule, CSet, csets_document
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, freeze, load, table
from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Artwork, Cubic, Entity, Kind, Line, Point
from plaineda.footprint.artwork import Path as Curve
from plaineda.footprint.operations import create
from plaineda.footprint.package import read as read_footprint
from plaineda.native.allegro import metadata
from plaineda.native.allegro.build import build, plan
from plaineda.native.allegro.build import verify as verify_build
from plaineda.native.allegro.identities import IDENTITY_PROPERTY
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation, read
from plaineda.native.allegro.profile import BASE_FUNCTIONS, release, verify
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.skill import literal
from tests.fixtures.native_legacy_state import encode_legacy_state
from tests.support import temporary_directory

FRAME = """("plaineda/allegro-observation/1"
("type" "SYMBOL" "PACKAGE")
("root" "dbid:A")
("object" "dbid:A" ("objType" "design" "pins" (("foreign" "dbid:B"))) nil)
("object" "dbid:B" ("objType" "pin" "xy" (("decimal" "0.125") 0)) nil)
("parameter" "paramDesign" ("accuracy" 4 "units" "millimeters"))
("inventory" "attachments" nil)
("selected" nil)
("complete" t))
"""


class NativeBoundaryTests(unittest.TestCase):
    def setUp(self):
        temporary = temporary_directory()
        self.root = temporary.__enter__()
        self.addCleanup(temporary.__exit__, None, None, None)

    def record(self, contents):
        path = self.root / "observation.sexp"
        path.write_text(contents, encoding="utf-8")
        return read(path)

    def test_framed_observation_preserves_exact_numbers_and_foreign_relations(self):
        observed = self.record(FRAME)
        self.assertEqual(observed.object("dbid:B").attributes.get("xy"), (Decimal("0.125"), 0))
        self.assertEqual(observed.object("dbid:A").attributes.get("pins"), (Foreign("dbid:B"),))
        self.assertEqual(observed.inventory, (("attachments", None),))

    def test_incomplete_duplicate_and_unframed_records_fail(self):
        invalid = (
            FRAME.replace('("complete" t)', ""),
            FRAME.replace('("complete" t)', '("complete" t) ("inventory" "late" nil)'),
            FRAME.replace('"objType" "pin"', '"objType" "pin" "objType" "via"'),
            FRAME.replace('("decimal" "0.125")', '("decimal" "NaN")'),
            FRAME.replace('("parameter"', "(parameter"),
            FRAME.replace('("root" "dbid:A")', '("root" "dbid:MISSING")'),
        )
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(PlainEDAError):
                self.record(value)

    def test_runtime_profile_requires_the_exact_release_and_full_callable_set(self):
        path = self.root / "runtime.sexp"
        functions = tuple((name, True) for name in BASE_FUNCTIONS)
        source = literal(("plaineda/allegro-runtime/1", release(), functions))
        # Literal emits executable list constructors; native observations are data.
        source = source.replace("(list ", "(")
        path.write_text(source, encoding="utf-8")
        self.assertEqual(verify(path), release())
        for changed in (
            source.replace(release(), "25.1-2025 S011"),
            source.replace(" t)", " nil)", 1),
        ):
            path.write_text(changed, encoding="utf-8")
            with self.assertRaises(PlainEDAError):
                verify(path)
        self.assertEqual(literal(True), "t")
        self.assertEqual(literal(False), "nil")

    def test_authored_off_grid_build_refuses_before_mutating_source_or_publication(self):
        source = self.root / "off-grid-source"
        shutil.copytree(ROOT / "docs/examples/footprint/blank", source)
        manifest_path = source / "footprint.toml"
        manifest = load(manifest_path)
        domains = table(manifest.require("domains"))
        constraints = csets_document(
            (CSet("POWER", "physical", (ConstraintRule("width_min", D("0.20001")),)),)
        )
        declaration = table(freeze({"inline": constraints}))
        manifest_path.write_text(
            dumps(manifest.with_field("domains", domains.with_field("constraints", declaration))),
            encoding="utf-8",
        )
        footprint = read_footprint(source)
        source_before = content_digest(footprint.root)
        destination = self.root / "existing.dra"
        destination.write_bytes(b"previous published artifact")
        state = self.root / "build-state"
        runtime = Mock()

        with self.assertRaises(PlainEDAError) as caught:
            build(
                footprint,
                destination,
                state,
                cast(Runtime, runtime),
                replace=True,
            )

        self.assertEqual(caught.exception.diagnostic.code, "VALUE_OFF_GRID")
        self.assertEqual(content_digest(footprint.root), source_before)
        self.assertEqual(destination.read_bytes(), b"previous published artifact")
        self.assertFalse(state.exists())
        self.assertEqual(runtime.method_calls, [])

    def test_native_plan_refuses_off_grid_values_and_unimplemented_sections(self):
        footprint = create(self.root / "package", "Example", self.root / "state")
        path = footprint.root / "artwork.toml"
        artwork = Artwork("artwork", footprint.units, ())
        entity = Entity(
            EntityId("art:test"),
            Kind.LINE,
            "PACKAGE GEOMETRY/ASSEMBLY_TOP",
            Curve((Line(Point(Decimal("0.00001"), Decimal(0)), Point(Decimal(1), Decimal(1))),)),
        )
        changed = replace(footprint, artworks=((path, replace(artwork, entities=(entity,))),))
        with self.assertRaisesRegex(PlainEDAError, "outside the selected grid"):
            plan(changed)
        parameters = next(section for section in footprint.sections if section.name == "parameters")
        changed = replace(
            footprint,
            sections=tuple(
                replace(
                    section,
                    document=parameters.document.with_field(
                        "display", Table((("highlight_color", 3),))
                    ),
                )
                if section is parameters
                else section
                for section in footprint.sections
            ),
        )
        with self.assertRaisesRegex(PlainEDAError, "Highlight color"):
            plan(changed)

    def test_new_build_compiles_curves_and_refuses_an_unprovable_budget(self):
        footprint = create(self.root / "curves", "Curves", self.root / "state")
        artwork_path = footprint.root / "artwork.toml"
        artwork = Artwork("artwork", footprint.units, ())
        source = Entity(
            EntityId("art:cubic"),
            Kind.LINE,
            "PACKAGE GEOMETRY/ASSEMBLY_TOP",
            Curve(
                (
                    Cubic(
                        Point(D(0), D(0)),
                        Point(D(1), D(2)),
                        Point(D(2), D(2)),
                        Point(D(3), D(0)),
                    ),
                )
            ),
        )
        footprint = replace(
            footprint, artworks=((artwork_path, replace(artwork, entities=(source,))),)
        )

        program = plan(footprint, D("0.001"))
        self.assertIn("axlPathLine", program)
        self.assertNotIn("PLAINEDA_EXACT_CURVES_V1", program)
        with self.assertRaises(PlainEDAError) as caught:
            plan(footprint, D("0.00001"))
        self.assertEqual(caught.exception.diagnostic.code, "CURVE_TOLERANCE_BELOW_GRID")

    def test_declared_profile_is_enforced_before_execution_or_publication(self):
        footprint = create(self.root / "package", "Profile", self.root / "state")
        self.assertIsInstance(plan(footprint), str)
        destination = self.root / "edited.dra"
        destination.write_bytes(b"unextracted user edits")
        for identifier in ("25.1-2025-s011", "definitely-not-a-profile"):
            changed = replace(
                footprint,
                manifest=footprint.manifest.with_field(
                    "requires",
                    table(footprint.manifest.require("requires")).with_field(
                        "allegro_profile", identifier
                    ),
                ),
            )
            runtime = Mock()
            with self.subTest(profile=identifier), self.assertRaises(PlainEDAError) as caught:
                build(changed, destination, self.root / "build-state", runtime, replace=True)
            self.assertEqual(caught.exception.diagnostic.code, "PROFILE_NOT_FOUND")
            self.assertEqual(destination.read_bytes(), b"unextracted user edits")
            self.assertFalse((self.root / "build-state").exists())
            self.assertEqual(runtime.method_calls, [])

    def test_stable_entity_filters_keep_identity_and_missing_selector_never_matches_a_table(self):
        source = table(freeze({"pins": [{"id": "pin:a", "x": 1, "y": 2}, {"id": "pin:b", "x": 9}]}))
        output = resolve(
            Composition((Source("base", include=(("pins[pin:a]", "x"),)),)),
            Table(),
            lambda _: source,
        ).document
        self.assertEqual(output, table(freeze({"pins": [{"id": "pin:a", "x": 1}]})))
        self.assertIsNone(lookup(table(freeze({"pins": {"x": 1}})), ("pins[pin:a]",)))

    def test_workspace_json_never_mixes_human_output(self):
        target = self.root / "workspace"
        for args in (
            ["init", str(target), "--json"],
            ["--workspace", str(target), "status", "--json"],
            ["--workspace", str(target), "--json"],
        ):
            stream = io.StringIO()
            with contextlib.redirect_stdout(stream):
                self.assertEqual(main(args), 0)
            self.assertIsInstance(json.loads(stream.getvalue()), dict)

    def test_every_advertised_canonical_unit_can_create_a_package(self):
        for unit in ("mm", "mil", "in", "um"):
            footprint = create(self.root / unit, unit, self.root / "state", units=Units(unit, 4))
            self.assertEqual(footprint.units.name, unit)

    def test_repeated_library_options_are_preserved_across_command_levels(self):
        parser = command_interface().root
        args = parser.parse_args(
            [
                "--library",
                "one=a",
                "footprint",
                "--library=two=b",
                "inspect",
                "x",
                "--library",
                "three=c",
                "--json",
            ]
        )
        self.assertEqual(args.library, ["one=a", "two=b", "three=c"])
        self.assertTrue(args.json)
        self.assertEqual(parser.parse_args(["footprint", "inspect", "x"]).library, [])

    def test_persistence_judge_rejects_changed_geometry_width_layer_identity_and_extra_state(self):
        footprint = create(self.root / "package", "Judge", self.root / "state")
        path = footprint.root / "artwork.toml"
        artwork = Artwork("artwork", footprint.units, ())
        entity = Entity(
            EntityId("art:test"),
            Kind.LINE,
            "PACKAGE GEOMETRY/ASSEMBLY_TOP",
            Curve((Line(Point(D(0), D(0)), Point(D(1), D(1))),)),
            D("0.1"),
        )
        footprint = replace(footprint, artworks=((path, replace(artwork, entities=(entity,))),))
        program = plan(footprint)
        self.assertNotIn(IDENTITY_PROPERTY, program)
        self.assertNotIn("PLAINEDA_STATE_V1", program)

        def fields(**values):
            return Fields(tuple(sorted(values.items())))

        root = NativeObject(
            "root",
            fields(
                objType="design",
                pins=None,
                padstacks=None,
                symdefs=None,
                nets=None,
                text=None,
                ecsets=None,
                groups=None,
                components=None,
            ),
            None,
        )
        line = NativeObject(
            "line",
            fields(
                objType="line",
                layer=entity.layer,
                startEnd=((D(0), D(0)), (D(1), D(1))),
                width=D("0.1"),
                parent=None,
            ),
            None,
        )
        observed = Observation(
            "root",
            ("SYMBOL", "PACKAGE"),
            (root, line),
            (
                (
                    "paramDesign",
                    fields(
                        units="millimeters",
                        accuracy=4,
                        DBUperUU=10000,
                        bBox=((D(-10), D(-10)), (D(10), D(10))),
                    ),
                ),
            ),
            (Foreign("line"),),
            (("text_style_owners", ()),),
        )
        verify_build(footprint, observed)
        legacy_state = encode_legacy_state(
            metadata.Frame(metadata.Catalog.from_footprint(footprint), Table())
        )
        with self.assertRaisesRegex(PlainEDAError, "retired PLAINEDA_STATE_V1"):
            verify_build(
                footprint,
                replace(
                    observed,
                    inventory=(("plaineda_state", legacy_state), ("text_style_owners", ())),
                ),
            )
        drc = NativeObject("drc", fields(objType="drc", parent=Foreign("root")), None)
        with_drc = replace(
            observed,
            objects=(
                replace(
                    root,
                    attributes=fields(
                        **dict(root.attributes.entries) | {"drcs": (Foreign("drc"),)}
                    ),
                ),
                line,
                drc,
            ),
            selected=(Foreign("line"), Foreign("drc")),
        )
        verify_build(footprint, with_drc)
        with self.assertRaises(PlainEDAError):
            verify_build(footprint, replace(with_drc, objects=(root, line, drc)))
        mutations = (
            replace(line, attributes=fields(**dict(line.attributes.entries) | {"width": D("0.2")})),
            replace(
                line, attributes=fields(**dict(line.attributes.entries) | {"layer": "ETCH/TOP"})
            ),
            replace(
                line,
                attributes=fields(
                    **dict(line.attributes.entries) | {"startEnd": ((D(0), D(0)), (D(2), D(1)))}
                ),
            ),
            replace(line, properties=((IDENTITY_PROPERTY, "art:test"),)),
        )
        for changed in mutations:
            with self.subTest(changed=changed), self.assertRaises(PlainEDAError):
                verify_build(footprint, replace(observed, objects=(root, changed)))
        with self.assertRaises(PlainEDAError):
            verify_build(
                footprint,
                replace(observed, objects=(root, line, replace(line, locator="duplicate"))),
            )
        with self.assertRaises(PlainEDAError):
            verify_build(
                footprint,
                replace(
                    observed,
                    objects=(
                        replace(
                            root,
                            attributes=fields(
                                **dict(root.attributes.entries) | {"pins": (Foreign("line"),)}
                            ),
                        ),
                        line,
                    ),
                ),
            )


if __name__ == "__main__":
    unittest.main()
