"""Exercise the analysis descriptor through the existing source operations."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from plaineda.analysis.application import SCHEMA
from plaineda.analysis.application import descriptors as analysis_descriptors
from plaineda.application import Context, Registry
from plaineda.board.application import descriptors as board_descriptors
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import digest, sequence, table
from plaineda.core.resolution import Resolver
from plaineda.core.source_graph import Edge
from plaineda.core.source_reference import ReferenceRequest
from plaineda.core.transactions import bytes_digest
from plaineda.footprint.application import descriptors as footprint_descriptors
from plaineda.schematic.application import descriptors as schematic_descriptors
from plaineda.symbol.application import descriptors as symbol_descriptors

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests" / "fixtures" / "analysis" / "rc"


def source_registry() -> Registry:
    return Registry(
        (
            *footprint_descriptors(),
            *symbol_descriptors(),
            *schematic_descriptors(),
            *board_descriptors(),
            *analysis_descriptors(),
        )
    )


def context() -> Context:
    return Context(Resolver(()))


class AnalysisSourceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.application = source_registry()

    def test_descriptor_reference_and_blank_are_registered_in_an_isolated_registry(self) -> None:
        descriptor = self.application.descriptor("analysis")
        self.assertEqual(descriptor.sources[0].schema, SCHEMA)
        self.assertEqual(descriptor.domain, "analysis")
        self.assertIsNotNone(descriptor.build)
        self.assertIsNotNone(descriptor.extract)

        reference = self.application.reference(
            "analysis", ReferenceRequest(schema="circuit-transient")
        )
        self.assertEqual(reference.require("format"), "plaineda/source-reference/1")
        self.assertEqual(reference.require("schema"), SCHEMA)
        fields = tuple(table(row).require("name") for row in sequence(reference.require("fields")))
        self.assertEqual(fields, ("schema", "kind", "circuit", "initial_state", "time", "save"))
        blank = self.application.reference("analysis", ReferenceRequest(blank="circuit-transient"))
        self.assertEqual(blank.require("schema"), SCHEMA)
        self.assertEqual(blank.require("kind"), "circuit-transient")
        self.assertEqual(
            tuple(table(blank.require("time")).entries),
            (("maximum_step", "10 ns"), ("output_step", "50 ns"), ("stop", "5 us")),
        )

    def test_offline_inspection_provenance_asset_edge_and_digest(self) -> None:
        value = self.application.load(FIXTURE / "transient.toml", context(), portable=True)
        self.assertEqual(value.source_type, "analysis")
        self.assertEqual(value.document.require("kind"), "circuit-transient")
        inspected = value.display
        time = table(inspected.require("time"))
        self.assertEqual(table(time.require("stop")).require("value"), Decimal("0.000005"))
        self.assertEqual(table(time.require("stop")).require("unit"), "s")
        readiness = table(inspected.require("readiness"))
        self.assertEqual(readiness.require("status"), "blocked")
        issues = tuple(table(row) for row in sequence(readiness.require("issues")))
        self.assertEqual(issues[0].require("code"), "NATIVE_EXECUTION_UNQUALIFIED")
        self.assertTrue(str(issues[0].require("location")))
        self.assertTrue(str(issues[0].require("remedy")))
        circuit = table(inspected.require("circuit_semantics"))
        capacitor = table(circuit.require("capacitor"))
        self.assertEqual(capacitor.require("positive"), "out")
        self.assertEqual(capacitor.require("negative"), "0")
        self.assertEqual(table(capacitor.require("initial_voltage")).require("value"), 1)

        expected_asset = (FIXTURE / "discharge.cir").resolve()
        asset = next(row for row in value.snapshot.inputs if row.path == expected_asset)
        self.assertEqual(asset.digest, bytes_digest(expected_asset.read_bytes()))
        self.assertIn(Edge(str(value.path), str(expected_asset), "asset"), value.snapshot.edges)
        origins = self.application.explain(value, ("time", "maximum_step"))
        self.assertTrue(any(Path(origin.source).resolve() == value.path for origin in origins))

    def test_unrelated_cwd_path_spaces_and_relocation_preserve_semantics(self) -> None:
        with tempfile.TemporaryDirectory(prefix="analysis relocation ") as temporary:
            root = Path(temporary)
            original = root / "study package with spaces"
            moved = root / "relocated package with spaces"
            unrelated = root / "unrelated working directory"
            shutil.copytree(FIXTURE, original)
            shutil.copytree(FIXTURE, moved)
            unrelated.mkdir()
            previous = Path.cwd()
            try:
                os.chdir(unrelated)
                before = self.application.load(
                    original / "transient.toml", context(), portable=True
                )
                after = self.application.load(moved / "transient.toml", context(), portable=True)
            finally:
                os.chdir(previous)
        self.assertEqual(digest(before.semantic), digest(after.semantic))
        self.assertNotEqual(before.snapshot.digest, after.snapshot.digest)

    def test_semantic_diff_uses_parsed_circuit_values_and_ignores_comment_bytes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="analysis semantic ") as temporary:
            root = Path(temporary)
            original = root / "original"
            resistor_edit = root / "resistor edit"
            comment_edit = root / "comment edit"
            shutil.copytree(FIXTURE, original)
            shutil.copytree(FIXTURE, resistor_edit)
            shutil.copytree(FIXTURE, comment_edit)
            resistor_path = resistor_edit / "discharge.cir"
            resistor_path.write_bytes(resistor_path.read_bytes().replace(b"0 1k", b"0 2k"))
            comment_path = comment_edit / "discharge.cir"
            comment_path.write_bytes(comment_path.read_bytes().replace(b".END", b"* note\n.END"))

            base = self.application.load(original / "transient.toml", context(), portable=True)
            changed = self.application.load(
                resistor_edit / "transient.toml", context(), portable=True
            )
            noted = self.application.load(comment_edit / "transient.toml", context(), portable=True)
            base_asset = next(
                row for row in base.snapshot.inputs if row.path.name == "discharge.cir"
            )
            changed_asset = next(
                row for row in changed.snapshot.inputs if row.path.name == "discharge.cir"
            )
            noted_asset = next(
                row for row in noted.snapshot.inputs if row.path.name == "discharge.cir"
            )
            self.assertNotEqual(base_asset.digest, changed_asset.digest)
            self.assertNotEqual(digest(base.semantic), digest(changed.semantic))
            self.assertEqual(digest(base.semantic), digest(noted.semantic))
            self.assertNotEqual(base_asset.digest, noted_asset.digest)
            _, _, changes = self.application.diff(
                original / "transient.toml", resistor_edit / "transient.toml", context()
            )
            self.assertTrue(any(change.path.endswith("resistance.value") for change in changes))
            self.assertEqual(
                self.application.diff(
                    original / "transient.toml", comment_edit / "transient.toml", context()
                )[2],
                (),
            )

    def test_missing_asset_and_portable_absolute_asset_are_located(self) -> None:
        with tempfile.TemporaryDirectory(prefix="analysis invalid source ") as temporary:
            root = Path(temporary)
            shutil.copytree(FIXTURE, root / "missing")
            (root / "missing" / "discharge.cir").unlink()
            with self.assertRaises(PlainEDAError) as missing:
                self.application.load(root / "missing" / "transient.toml", context(), portable=True)
            self.assertEqual(missing.exception.diagnostic.code, "SOURCE_NOT_FOUND")
            self.assertIn("circuit", missing.exception.diagnostic.location)

            shutil.copytree(FIXTURE, root / "absolute")
            manifest = root / "absolute" / "transient.toml"
            source = manifest.read_text(encoding="utf-8")
            manifest.write_text(
                source.replace(
                    'circuit = "discharge.cir"',
                    f'circuit = "{(root / "absolute" / "discharge.cir").as_posix()}"',
                ),
                encoding="utf-8",
            )
            with self.assertRaises(PlainEDAError) as absolute:
                self.application.load(manifest, context(), portable=True)
            self.assertEqual(absolute.exception.diagnostic.code, "NONPORTABLE_REFERENCE")
            self.assertTrue(absolute.exception.diagnostic.location.endswith(":circuit"))

    def test_unknown_nested_fields_and_mismatched_kind_are_rejected_at_the_source(self) -> None:
        with tempfile.TemporaryDirectory(prefix="analysis field checks ") as temporary:
            root = Path(temporary)
            shutil.copytree(FIXTURE, root / "unknown-root")
            manifest = root / "unknown-root" / "transient.toml"
            manifest.write_text(
                manifest.read_text(encoding="utf-8").replace(
                    "[time]", "unexpected = true\n\n[time]", 1
                ),
                encoding="utf-8",
            )
            with self.assertRaises(PlainEDAError) as root_unknown:
                self.application.load(manifest, context(), portable=True)
            self.assertEqual(root_unknown.exception.diagnostic.code, "UNKNOWN_AUTHORED_FIELD")
            self.assertTrue(root_unknown.exception.diagnostic.location.endswith(":unexpected"))

            shutil.copytree(FIXTURE, root / "unknown")
            manifest = root / "unknown" / "transient.toml"
            manifest.write_text(
                manifest.read_text(encoding="utf-8").replace(
                    'output_step = "50 ns"', 'output_step = "50 ns"\nspeling = true'
                ),
                encoding="utf-8",
            )
            with self.assertRaises(PlainEDAError) as unknown:
                self.application.load(manifest, context(), portable=True)
            self.assertEqual(unknown.exception.diagnostic.code, "UNKNOWN_AUTHORED_FIELD")
            self.assertTrue(unknown.exception.diagnostic.location.endswith(":time.speling"))

            shutil.copytree(FIXTURE, root / "kind")
            manifest = root / "kind" / "transient.toml"
            manifest.write_text(
                manifest.read_text(encoding="utf-8").replace(
                    'kind = "circuit-transient"', 'kind = "unsupported-study"'
                ),
                encoding="utf-8",
            )
            with self.assertRaises(PlainEDAError) as wrong_kind:
                self.application.load(manifest, context(), portable=True)
            self.assertEqual(wrong_kind.exception.diagnostic.code, "UNSUPPORTED_ANALYSIS_KIND")
            self.assertTrue(wrong_kind.exception.diagnostic.location.endswith(":kind"))

    def test_parent_asset_and_shared_study_follow_declaring_source(self) -> None:
        with tempfile.TemporaryDirectory(prefix="analysis parent asset ") as temporary:
            root = Path(temporary)
            shutil.copytree(FIXTURE, root / "source")
            assets = root / "circuit data"
            assets.mkdir()
            circuit = assets / "discharge.cir"
            circuit.write_bytes((FIXTURE / "discharge.cir").read_bytes())
            manifest = root / "source/transient.toml"
            manifest.write_text(
                manifest.read_text(encoding="utf-8").replace(
                    '"discharge.cir"', '"../circuit data/discharge.cir"'
                ),
                encoding="utf-8",
            )
            direct = self.application.load(manifest, context(), portable=True)
            self.assertEqual(
                {item.path for item in direct.snapshot.inputs},
                {manifest.resolve(), circuit.resolve()},
            )
            entry = root / "entry.toml"
            entry.write_text('ref = "source/transient.toml"\n', encoding="utf-8")
            shared = self.application.load(entry, context(), portable=True)
            self.assertEqual(shared.semantic, direct.semantic)
            self.assertEqual(
                {item.path for item in shared.snapshot.inputs},
                {entry.resolve(), manifest.resolve(), circuit.resolve()},
            )


if __name__ == "__main__":
    unittest.main()
