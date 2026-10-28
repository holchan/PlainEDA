"""Material tables retain exact coefficients and complete model distinctions."""

import sys
import unittest
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, load
from plaineda.core.values import Units
from plaineda.footprint.materials import Library, Material, Model, convert_material_units
from plaineda.native.allegro import materials
from tests.support import temporary_directory


class MaterialTests(unittest.TestCase):
    def test_sparse_profile_delta_add_override_and_tombstone(self):
        defaults = materials.defaults()
        added = Material("NEW", (), (Model("metal", ((D(20), D(60000000)),)),))
        changed = Material("FR-4", (), (Model("dielectric", ((D(1), D(4), D("0.01")),)),))
        state = Library((added, changed), ("AIR",))
        complete = state.apply(defaults)
        self.assertEqual(complete.delta(defaults), state)
        self.assertEqual(defaults.delta(defaults), Library())
        self.assertEqual(Library.read(state.document()), state)
        with self.assertRaises(PlainEDAError):
            Library((), ("MISSING",)).apply(defaults)
        with self.assertRaises(PlainEDAError):
            materials.defaults("unknown")

    def test_exact_text_and_native_codec_roundtrip(self):
        state = Library(
            (
                Material(
                    "Author & material",
                    ("Used",),
                    (
                        Model("cte", ((D(25), D("0.0000222")),), reference_temperature=D(20)),
                        Model("dielectric", ((D(1000), D("4.25"), D("0.0125")),)),
                        Model("tension", ((D(0),),), enabled=False),
                    ),
                    D("0.8125"),
                    "mm",
                ),
            )
        )
        payload = materials.write(state)
        self.assertEqual(materials.read(payload), state)
        self.assertEqual(materials.write(materials.read(payload)), payload)
        with temporary_directory() as directory:
            file = directory / "materials.toml"
            file.write_text(dumps(state.document()), encoding="utf-8")
            self.assertEqual(Library.read(load(file)), state)

    def test_declared_material_thickness_units_convert_without_touching_model_data(self):
        state = Library(
            (Material("Copper", (), (Model("metal", ((D(1), D(2)),)),), D(1), "mil"),)
        )
        converted, report = convert_material_units(
            state, Units("mm", 4), source_accuracy=3
        )
        material = converted.materials[0]
        self.assertEqual(material.thickness, D("0.0254"))
        self.assertEqual(material.thickness_unit, "mm")
        self.assertEqual(material.models, state.materials[0].models)
        self.assertEqual(report[0].difference_mm, D(0))

    def test_material_grid_loss_refuses_without_field_evidence(self):
        state = Library((Material("Foil", (), (), D("0.0007"), "mil"),))
        with self.assertRaises(PlainEDAError) as caught:
            convert_material_units(state, Units("mm", 4), source_accuracy=3)
        self.assertEqual(caught.exception.diagnostic.code, "UNCHARACTERIZED_QUANTIZATION")

    def test_unknown_unsafe_and_duplicate_semantics_fail(self):
        for payload in (
            b'<!DOCTYPE xml><Cadence_Material_Lib Version="1.050"/>',
            b'<Cadence_Material_Lib Version="1.050"><Unknown/></Cadence_Material_Lib>',
            b'<Cadence_Material_Lib Version="1.050"><Material name="X">'
            b"<Other>1</Other></Material></Cadence_Material_Lib>",
        ):
            with self.assertRaises(PlainEDAError):
                materials.read(payload)
        with self.assertRaises(PlainEDAError):
            Library((Material("A", (), ()), Material("a", (), ())))
        with self.assertRaises(PlainEDAError):
            Model("dielectric", ((D(1), D(2)),))
        with self.assertRaises(PlainEDAError):
            Model("tension", ((D(0),),))
        with self.assertRaises(PlainEDAError):
            Model("thermal", ((D(0), D(0), D(0), D(0), D(0), D("NaN")),))
