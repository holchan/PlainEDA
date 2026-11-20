"""STEP mapping boundaries retain native placement and refuse unknown ownership."""

import hashlib
import sys
import unittest
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.transactions import bytes_digest
from plaineda.core.values import EntityId, Units
from plaineda.footprint.package import Asset, Footprint, Section
from plaineda.footprint.step import Model, Step
from plaineda.native.allegro import step
from plaineda.native.allegro.observation import Foreign, Observation
from plaineda.native.allegro.runtime import Runtime
from tests.support import temporary_directory


class NativeStepTests(unittest.TestCase):
    def mapping(self, label="primary"):
        return (
            None,
            "objType",
            "step",
            "rotation_x",
            D(10),
            "rotation_y",
            D(20),
            "rotation_z",
            D(30),
            "offset_x",
            D(".1"),
            "offset_y",
            D("-.2"),
            "offset_z",
            D(".3"),
            "color",
            0,
            "type",
            label,
            "step_name",
            "body.step",
        )

    def test_native_mapping_retains_labels_transform_and_zero_color(self):
        models = step.mappings(
            (("primary", "alt"), self.mapping(), self.mapping("alt")), Units("mm", 4)
        )
        self.assertEqual({model.mapping for model in models}, {"primary", "alt"})
        for model in models:
            self.assertEqual(model.offset, (D(".1"), D("-.2"), D(".3")))
            self.assertEqual(model.rotation, (D(10), D(20), D(30)))
            self.assertEqual(model.color, 0)
        self.assertEqual(step.mappings((None, None, None), Units("mm", 4)), ())

    def test_incomplete_unknown_and_master_owned_mappings_refuse(self):
        for raw in (
            None,
            (None, self.mapping(), None),
            (("secondary",), self.mapping(), None),
            (("primary",), self.mapping() + ("unmodeled", 1), None),
            (("primary",), self.mapping("alt"), None),
            (("primary", "primary"), self.mapping(), None),
        ):
            with self.subTest(raw=raw), self.assertRaises(PlainEDAError):
                step.mappings(raw, Units("mm", 4))
        observed = Observation(
            "root",
            ("SYMBOL", "PACKAGE"),
            (),
            (),
            (),
            (
                ("step_mappings", (None, None, None)),
                (
                    "symdef_step_mappings",
                    ((Foreign("master"), (("primary",), self.mapping(), None)),),
                ),
            ),
        )
        with self.assertRaises(PlainEDAError) as caught:
            step.inventory(observed, Units("mm", 4))
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_CAPABILITY_UNAVAILABLE")

    def test_native_plan_uses_resolved_resources_and_refuses_subgrid_placement(self):
        model = Model(EntityId("model:authored"), "C:/original/private/body.step", "alt", color=0)
        code = "\n".join(step.plan(Step((model,)), Units("mm", 4)))
        self.assertIn("plaineda-model-alt.step", code)
        self.assertIn("color 0", code)
        self.assertNotIn("private", code)
        subgrid = Model(model.id, model.file, model.mapping, (D(".00001"), D(0), D(0)))
        with self.assertRaises(PlainEDAError):
            step.plan(Step((subgrid,)), Units("mm", 4))

    def test_export_refuses_unsafe_names_and_missing_embedded_model_before_launch(self):
        runtime = Runtime(Path("unavailable-vendor"), "Unused_Product")
        for filename in ("../body.step", "C:/body.step", "CON.step", "body.step"):
            mapping = self.mapping()[:-1] + (filename,)
            observed = Observation(
                "root",
                ("SYMBOL", "PACKAGE"),
                (),
                (),
                (),
                (("step_mappings", (("primary",), mapping, None)), ("attachments", ())),
            )
            with self.subTest(filename=filename), self.assertRaises(PlainEDAError):
                step.recover(Path("missing.dra"), Path("unused"), runtime, observed, Units("mm", 4))

    def test_resource_fingerprint_binds_declared_bytes_during_an_aba_change(self):
        with temporary_directory() as root:
            path = (root / "body.step").resolve()
            original, changed = b"declared neutral asset", b"different neutral asset"
            path.write_bytes(original)
            model = Model(EntityId("model:body"), str(path), "primary")
            package = Footprint(
                root,
                EntityId("footprint:aba"),
                "ABA",
                Table(),
                (Section("step", Step((model,)).document(), None),),
                (),
                (),
                (Asset(model.id.value, path, hashlib.sha256(original).hexdigest()),),
                (),
            )
            actual_open = Path.open
            reads = 0

            def changing_open(selected, mode="r", *args, **kwargs):
                nonlocal reads
                if selected == path and mode == "rb":
                    reads += 1
                    if reads == 2:
                        path.write_bytes(changed)
                    elif reads == 3:
                        path.write_bytes(original)
                return actual_open(selected, mode, *args, **kwargs)

            try:
                with patch.object(Path, "open", changing_open):
                    resources = step.resources(package)
                self.assertEqual(resources[0].digest, bytes_digest(original))
                self.assertNotEqual(resources[0].digest, bytes_digest(changed))
            finally:
                path.write_bytes(original)

    def test_unset_step_color_minus_one_normalizes_to_zero(self):
        raw = (
            ("primary",),
            (
                None,
                "objType",
                "step",
                "step_name",
                "battery.step",
                "type",
                "primary",
                "color",
                -1,
                "offset_x",
                D("0"),
                "offset_y",
                D("0"),
                "offset_z",
                D("0"),
                "rotation_x",
                D("0"),
                "rotation_y",
                D("0"),
                "rotation_z",
                D("0"),
            ),
            None,
        )
        models = step.mappings(raw, Units("mm", 4))
        self.assertEqual(len(models), 1)
        self.assertEqual(models[0].color, 0)
