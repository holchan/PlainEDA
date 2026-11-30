"""Opt-in installed-extension tests in separate Max processes and owned scenes."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.document import freeze, sequence, table
from plaineda.core.values import EntityId, Units
from plaineda.footprint import artwork_io
from plaineda.footprint.artwork import Artwork, Circle, Entity, Kind, Point
from plaineda.footprint.artwork import Path as ArtworkPath
from plaineda.native.max.installation import install
from plaineda.native.max.projection import verify
from tests.native.max_batch import Runtime


class MaxWheelInstallationTests(unittest.TestCase):
    def test_installed_wheel_installs_editor_without_max_or_the_test_driver(self):
        with tempfile.TemporaryDirectory(prefix="plaineda-max-wheel-") as temporary:
            root = Path(temporary).resolve()
            environment = dict(os.environ)
            for name in ("PYTHONPATH", "PYTHONHOME", "PLAINEDA_NATIVE_TESTS"):
                environment.pop(name, None)
            empty_host = root / "empty-host"
            empty_host.mkdir()
            environment["PLAINEDA_MAX_ROOT"] = str(empty_host)
            checkout = root / "checkout"
            shutil.copytree(
                ROOT / "src", checkout / "src", ignore=shutil.ignore_patterns("__pycache__")
            )
            for name in ("pyproject.toml", "README.adoc"):
                shutil.copy2(ROOT / name, checkout / name)
            (checkout / "docs/site").mkdir(parents=True)

            def run(*command, cwd=root):
                return subprocess.run(
                    command, cwd=cwd, env=environment, capture_output=True, text=True, timeout=120
                )

            built = run(
                sys.executable,
                "-m",
                "hatchling",
                "build",
                "-t",
                "wheel",
                "-d",
                str(root / "dist"),
                cwd=checkout,
            )
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            (wheel,) = (root / "dist").glob("*.whl")
            with zipfile.ZipFile(wheel) as archive:
                names = set(archive.namelist())
            for name in ("plaineda_max.py", "plaineda_ui.py"):
                self.assertIn(f"plaineda/native/max/host/{name}", names)
            self.assertNotIn("plaineda/native/max/runtime.py", names)
            self.assertFalse(any(name.startswith("tests/") for name in names))
            self.assertFalse(any(name.endswith("/max_batch.py") for name in names))

            created = run(sys.executable, "-m", "venv", "--without-pip", str(root / "venv"))
            self.assertEqual(created.returncode, 0, created.stdout + created.stderr)
            scripts = root / "venv" / ("Scripts" if os.name == "nt" else "bin")
            python = scripts / ("python.exe" if os.name == "nt" else "python")
            installed = run(
                sys.executable,
                "-m",
                "pip",
                "--python",
                str(python),
                "install",
                "--no-index",
                "--no-deps",
                str(wheel),
            )
            self.assertEqual(installed.returncode, 0, installed.stdout + installed.stderr)
            located = run(str(python), "-I", "-c", "import plaineda; print(plaineda.__file__)")
            self.assertEqual(located.returncode, 0, located.stderr)
            self.assertTrue(Path(located.stdout.strip()).is_relative_to(root / "venv"))

            destination = root / "extension"
            cli = str(scripts / ("plaineda.exe" if os.name == "nt" else "plaineda"))
            command = (cli, "max", "install", "--directory", str(destination), "--json")
            result = run(*command)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            report = json.loads(result.stdout)
            self.assertIs(report["installed"], True)
            self.assertEqual(Path(report["directory"]), destination)
            for name in ("plaineda_max.py", "plaineda_ui.py", "startup.py"):
                self.assertTrue((destination / name).is_file())
            launcher = Path(report["startup"]).read_text(encoding="utf-8")
            self.assertIn(json.dumps((destination / "startup.py").as_posix()), launcher)
            configuration = json.loads((destination / "configuration.json").read_text())
            self.assertIsNone(configuration["entry"])
            before = {path.name: path.read_bytes() for path in destination.iterdir()}
            refused = run(*command)
            self.assertEqual(refused.returncode, 1, refused.stdout + refused.stderr)
            self.assertEqual(json.loads(refused.stdout)["error"], "DESTINATION_EXISTS")
            self.assertEqual(
                before, {path.name: path.read_bytes() for path in destination.iterdir()}
            )


@unittest.skipUnless(
    os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Enable isolated native tests to launch Max."
)
class MaxArtworkTests(unittest.TestCase):
    def assertProjected(self, source, actual):
        """Check the editor's declared approximation, independently of native lossless gates."""
        self.assertEqual((source.id, source.units), (actual.id, actual.units))
        # The public Artwork source deliberately omits private per-entity IDs.
        # Max assigns runtime IDs on import, so compare source semantics here;
        # separate repeated-export/reopen assertions cover identity stability.
        self.assertEqual(len({entity.id for entity in actual.entities}), len(actual.entities))
        for expected, observed in zip(source.entities, actual.entities, strict=True):
            verify(expected.geometry, observed.geometry, source.units, expected.id.value)
            self.assertEqual(observed.width, expected.width)
            self.assertEqual(
                observed.segment_widths,
                expected.segment_widths,
            )
            self.assertEqual(
                replace(
                    observed,
                    id=expected.id,
                    geometry=expected.geometry,
                    width=expected.width,
                    segment_widths=expected.segment_widths,
                ),
                expected,
            )

    def test_adopting_ordinary_instances_preserves_explicit_membership_and_shared_edits(self):
        root = ROOT / ".plaineda/max-tests" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Native Max instance evidence: {root}", flush=True)
        artwork_io.write(
            root / "blank.toml", Artwork("artwork:instance-membership", Units("mm", 4), ())
        )
        installation = install(
            root / "extension", root / "state", ROOT, startup=root / "startup/PlainEDA.ms"
        )
        runtime = Runtime.discover()
        for phase in ("adopt", "reopen"):
            result = runtime.run(
                root / phase,
                ROOT / "tests/native/max_instance_worker.py",
                table(freeze({"root": str(root), "phase": phase})),
                startup=installation.startup.parent,
            )
            self.assertTrue(result.get("complete"))
        one = artwork_io.read(root / "one-adopted.toml")
        two = artwork_io.read(root / "two-adopted.toml")
        self.assertEqual(len(one.entities), 1)
        self.assertEqual(len(two.entities), 2)
        self.assertEqual(two.entities[0], one.entities[0])
        self.assertEqual(len({entity.id for entity in two.entities}), 2)
        edited = artwork_io.read(root / "instances.toml")
        self.assertEqual(edited, artwork_io.read(root / "instances-repeated.toml"))
        self.assertEqual(edited, artwork_io.read(root / "instances-reopened.toml"))
        for entity in edited.entities:
            assert isinstance(entity.geometry, Circle)
            self.assertEqual(entity.geometry.radius, 3)

    def test_new_layer_scoped_adoption_uses_the_layer_as_its_document_key(self):
        root = ROOT / ".plaineda/max-tests" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Native Max layer-key evidence: {root}", flush=True)
        layer = "PACKAGE GEOMETRY/SILKSCREEN_TOP"
        installation = install(
            root / "extension", root / "state", ROOT, startup=root / "startup/PlainEDA.ms"
        )
        result = Runtime.discover().run(
            root / "layer-adopt",
            ROOT / "tests/native/max_worker.py",
            table(freeze({"root": str(root), "phase": "layer_adopt", "layer": layer})),
            startup=installation.startup.parent,
        )
        self.assertTrue(result.get("complete"))
        self.assertEqual(sequence(result.require("version"))[7], 2026)
        artwork = artwork_io.read(root / "layer-adopted.toml")
        self.assertEqual((artwork.id, artwork.layer), (layer, layer))
        written = (root / "layer-adopted.toml").read_text(encoding="utf-8")
        self.assertIn(f'layer = "{layer}"', written)
        self.assertNotIn('id = "artwork:', written)
        self.assertNotIn(f'id = "{layer}"', written)

    def test_undo_atomic_adoption_clone_parents_and_evaluated_modifier_stacks(self):
        root = ROOT / ".plaineda/max-tests" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Native Max editing evidence: {root}", flush=True)
        source = artwork_io.read(ROOT / "tests/fixtures/max/artwork.toml")
        parent = next(entity for entity in source.entities if entity.id.value == "art:circle")
        assert isinstance(parent.geometry, Circle)
        void = Entity(
            EntityId("art:void"),
            Kind.VOID,
            parent.layer,
            Circle(parent.geometry.center, Decimal("0.1")),
            parent=parent.id.value,
        )
        source = replace(source, entities=(*source.entities, void))
        artwork_io.write(root / "input.toml", source)
        canonical = artwork_io.read(root / "input.toml")
        remaining = list(canonical.entities)
        entity_ids = {}
        for original in source.entities:
            signature = (
                original.kind,
                original.layer,
                original.geometry,
                original.width,
                original.filled,
                original.net,
                original.properties,
                original.segment_widths,
            )
            matches = [
                emitted
                for emitted in remaining
                if (
                    emitted.kind,
                    emitted.layer,
                    emitted.geometry,
                    emitted.width,
                    emitted.filled,
                    emitted.net,
                    emitted.properties,
                    emitted.segment_widths,
                )
                == signature
            ]
            if len(matches) != 1:
                self.fail(f"Expected a unique identity-free fixture match for {original.id}.")
            emitted = matches[0]
            remaining.remove(emitted)
            entity_ids[original.id.value] = emitted.id.value
        self.assertEqual(remaining, [])
        installation = install(
            root / "extension", root / "state", ROOT, startup=root / "startup/PlainEDA.ms"
        )
        runtime = Runtime.discover()
        for phase in ("edit", "reopen"):
            result = runtime.run(
                root / phase,
                ROOT / "tests/native/max_edit_worker.py",
                table(freeze({"root": str(root), "phase": phase, "entity_ids": entity_ids})),
                startup=installation.startup.parent,
            )
            self.assertTrue(result.get("complete"))
        for name in ("imported", "redone", "adoption-undone"):
            self.assertProjected(canonical, artwork_io.read(root / (name + ".toml")))
        adopted = artwork_io.read(root / "adopted.toml")
        self.assertEqual(len(adopted.entities), len(source.entities) + 1)
        self.assertEqual(adopted, artwork_io.read(root / "adoption-redone.toml"))
        ownership = artwork_io.read(root / "ownership.toml")
        self.assertEqual(len(ownership.entities), len(adopted.entities) + 6)
        self.assertEqual(ownership, artwork_io.read(root / "ownership-repeated.toml"))
        self.assertEqual(ownership, artwork_io.read(root / "ownership-reopened.toml"))
        by_id = {entity.id.value: entity for entity in ownership.entities}
        self.assertEqual(len(by_id), len(ownership.entities))
        self.assertEqual(sum(entity.kind is Kind.VOID for entity in by_id.values()), 4)
        for entity in by_id.values():
            if entity.kind is Kind.VOID:
                owner = by_id[entity.parent]
                self.assertIsInstance(owner.geometry, Circle)
                assert isinstance(entity.geometry, Circle) and isinstance(owner.geometry, Circle)
                self.assertEqual(entity.geometry.center, owner.geometry.center)
        self.assertEqual(ownership, artwork_io.read(root / "stack-unchanged.toml"))
        edited = artwork_io.read(root / "stack-edited.toml")
        expected = next(
            entity for entity in ownership.entities if entity.id.value == entity_ids["art:cubic"]
        )
        actual = next(entity for entity in edited.entities if entity.id == expected.id)
        self.assertNotEqual(expected.geometry, actual.geometry)
        self.assertEqual(replace(actual, geometry=expected.geometry), expected)
        for previous, current in zip(ownership.entities, edited.entities, strict=True):
            if previous.id != expected.id:
                self.assertEqual(previous, current)
        assert isinstance(expected.geometry, ArtworkPath)
        assert isinstance(actual.geometry, ArtworkPath)
        self.assertEqual(
            actual.geometry.segments[0].start,
            Point(expected.geometry.segments[0].start.x + 3, expected.geometry.segments[0].start.y),
        )
        metadata_edit = artwork_io.read(root / "properties-edited.toml")
        for previous, current in zip(edited.entities, metadata_edit.entities, strict=True):
            if previous.id == expected.id:
                self.assertEqual(
                    current,
                    replace(previous, width=Decimal("0.23"), layer="PACKAGE GEOMETRY/ASSEMBLY_TOP"),
                )
            else:
                self.assertEqual(previous, current)

    def test_multiple_documents_empty_membership_and_selection_survive_scene_reopen(self):
        root = ROOT / ".plaineda/max-tests" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Native Max document evidence: {root}", flush=True)
        first = artwork_io.read(ROOT / "tests/fixtures/max/artwork.toml")
        second = Artwork("artwork:secondary", Units("mil", 2), first.entities)
        empty = Artwork("artwork:empty", Units("in", 4), ())
        for name, source in (("first", first), ("second", second), ("empty", empty)):
            artwork_io.write(root / (name + ".toml"), source)
        installation = install(
            root / "extension", root / "state", ROOT, startup=root / "startup/PlainEDA.ms"
        )
        runtime = Runtime.discover()
        for phase in ("multi", "multi_reopen"):
            result = runtime.run(
                root / phase,
                ROOT / "tests/native/max_worker.py",
                table(freeze({"root": str(root), "phase": phase})),
                startup=installation.startup.parent,
            )
            self.assertTrue(result.get("complete"))
        for name, source in (("first", first), ("second", second), ("empty", empty)):
            self.assertProjected(source, artwork_io.read(root / (name + "-exported.toml")))
            self.assertEqual(
                artwork_io.read(root / (name + "-exported.toml")),
                artwork_io.read(root / (name + "-reopened.toml")),
            )
        self.assertEqual((root / "protected.toml").read_bytes(), b"previous drawing")

    def test_installed_startup_projection_edits_copies_authorship_and_independent_reopen(self):
        root = ROOT / ".plaineda/max-tests" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Native Max evidence: {root}", flush=True)
        source = artwork_io.read(ROOT / "tests/fixtures/max/artwork.toml")
        artwork_io.write(root / "input.toml", source)
        blank = Artwork("artwork:empty-max-scene", source.units, ())
        artwork_io.write(root / "blank.toml", blank)
        installation = install(
            root / "extension", root / "state", ROOT, startup=root / "startup/PlainEDA.ms"
        )
        runtime = Runtime.discover()
        for phase in ("roundtrip", "reopen"):
            result = runtime.run(
                root / phase,
                ROOT / "tests/native/max_worker.py",
                table(freeze({"root": str(root), "phase": phase})),
                startup=installation.startup.parent,
            )
            self.assertTrue(result.get("complete"))
            self.assertEqual(sequence(result.require("version"))[7], 2026)
        self.assertProjected(source, artwork_io.read(root / "untouched.toml"))
        edited = artwork_io.read(root / "edited.toml")
        self.assertEqual(len(edited.entities), len(source.entities) + 1)
        self.assertEqual(edited, artwork_io.read(root / "repeated.toml"))
        authored = artwork_io.read(root / "authored.toml")
        self.assertEqual(len(authored.entities), len(edited.entities) + 1)
        self.assertEqual(authored, artwork_io.read(root / "reopened-edit.toml"))
        self.assertEqual(blank, artwork_io.read(root / "reopened-blank.toml"))

    def test_max_metadata_owners_survive_edit_export_and_independent_reopen(self):
        root = ROOT / ".plaineda/max-tests" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Native Max metadata evidence: {root}", flush=True)
        original = artwork_io.read(ROOT / "tests/fixtures/max/artwork.toml")
        entities = []
        for entity in original.entities:
            if entity.id.value == "art:circle":
                entity = replace(
                    entity,
                    properties=table(freeze({"owner": "circular", "rank": 3})),
                )
            elif entity.id.value == "art:rect":
                entity = replace(
                    entity,
                    properties=table(freeze({"owner": "outline", "rank": 7})),
                )
            elif entity.id.value == "art:arc-shape":
                entity = replace(
                    entity,
                    layer="ETCH/TOP",
                    width=Decimal("0.23456789123456789"),
                    net="GND",
                    properties=table(freeze({"owner": "copper", "rank": 11})),
                )
            entities.append(entity)
        source = replace(original, entities=tuple(entities))
        artwork_io.write(root / "input.toml", source)
        canonical = artwork_io.read(root / "input.toml")
        circle = next(entity for entity in canonical.entities if entity.kind is Kind.CIRCLE)
        installation = install(
            root / "extension", root / "state", ROOT, startup=root / "startup/PlainEDA.ms"
        )
        runtime = Runtime.discover()
        for phase in ("metadata_roundtrip", "metadata_reopen"):
            result = runtime.run(
                root / phase,
                ROOT / "tests/native/max_worker.py",
                table(
                    freeze(
                        {
                            "root": str(root),
                            "phase": phase,
                            "circle_id": circle.id.value,
                        }
                    )
                ),
                startup=installation.startup.parent,
            )
            self.assertTrue(result.get("complete"))

        untouched = artwork_io.read(root / "metadata-untouched.toml")
        self.assertProjected(canonical, untouched)
        copper = next(entity for entity in untouched.entities if entity.kind is Kind.SHAPE)
        self.assertEqual(
            (copper.layer, copper.width, copper.net),
            ("ETCH/TOP", Decimal("0.23456789123456789"), "GND"),
        )
        self.assertEqual(copper.properties, table(freeze({"owner": "copper", "rank": 11})))

        edited = artwork_io.read(root / "metadata-edited.toml")
        expected_circle = replace(
            circle,
            width=Decimal("0.2700000000123456789"),
            layer="PACKAGE GEOMETRY/ASSEMBLY_TOP",
            net="SIG_CHANGED",
        )
        expected = tuple(
            expected_circle if entity.id == circle.id else entity for entity in canonical.entities
        )
        self.assertProjected(replace(canonical, entities=expected), edited)
        self.assertEqual(edited, artwork_io.read(root / "metadata-reopened.toml"))
