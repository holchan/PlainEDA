"""Exact offline EM-port contracts, guarded closure and source authoring controls."""

import itertools
import shutil
import tempfile
import unittest
from decimal import Decimal, localcontext
from fractions import Fraction
from pathlib import Path

from plaineda import application
from plaineda.core.composition import field_path
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, digest, dumps, freeze, load, loads, sequence, table
from plaineda.core.resolution import Resolver
from plaineda.core.source_reference import ReferenceRequest

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/analysis/em-ports"


class EmPortTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="EM port sources ")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        shutil.copytree(FIXTURE, self.root, dirs_exist_ok=True)
        self.path = self.root / "study.toml"
        self.geometry = self.root / "geometry/launch.toml"
        self.registry = application.registry()

    def loaded(self):
        return self.registry.load(self.path, application.Context(Resolver(())), portable=True)

    def change(self, path, field, value):
        parts = field.split(".")

        def replace(row, remaining):
            if len(remaining) == 1:
                return row.with_field(remaining[0], freeze(value))
            key = remaining[0]
            return row.with_field(key, replace(table(row.require(key)), remaining[1:]))

        path.write_text(dumps(replace(load(path), parts)), encoding="utf-8")

    def ports(self, value=None):
        return tuple(map(table, sequence((value or self.loaded()).display.require("ports"))))

    def row_change(self, index, field, value):
        doc = load(self.path)
        rows = list(sequence(doc.require("ports")))
        rows[index] = table(rows[index]).with_field(field, freeze(value))
        self.path.write_text(dumps(doc.with_field("ports", tuple(rows))), encoding="utf-8")

    def refusal(self, code, location):
        with self.assertRaises(PlainEDAError) as raised:
            self.loaded()
        self.assertEqual(raised.exception.diagnostic.code, code)
        self.assertEqual(raised.exception.diagnostic.location, f"{self.path}:{location}")
        self.assertTrue(raised.exception.diagnostic.remedy)

    def test_nominal_signed_line_and_blocked_output(self):
        value = self.loaded()
        first, second = self.ports(value)
        for port, x, impedance in ((first, 0, 50), (second, 10, 75)):
            self.assertEqual(table(port.require("line")).require("from_mm"), (x, 0, 0))
            self.assertEqual(table(port.require("line")).require("to_mm"), (x, 0, 1))
            self.assertEqual(table(port.require("surface")).require("area_mm2"), 2)
            self.assertEqual(table(port.require("reference_impedance")).require("value"), impedance)
        self.assertEqual(table(value.display.require("readiness")).require("status"), "blocked")
        self.assertEqual(table(value.display.require("output")).require("status"), "unavailable")
        self.assertEqual(len(value.snapshot.inputs), 2)
        self.assertTrue(
            any(
                e.relationship == "ref" and e.target == str(self.geometry)
                for e in value.snapshot.edges
            )
        )

    def test_polarity_and_port_order_are_semantic(self):
        original = digest(self.loaded().semantic)
        self.row_change(1, "positive", "REF")
        self.row_change(1, "reference", "SIG")
        second = self.ports()[1]
        self.assertEqual(table(second.require("line")).require("from_mm"), (10, 0, 1))
        self.assertEqual(table(second.require("line")).require("to_mm"), (10, 0, 0))
        self.assertNotEqual(digest(self.loaded().semantic), original)
        doc = load(self.path)
        doc = doc.with_field("ports", sequence(doc.require("ports"))[::-1])
        previous = digest(self.loaded().semantic)
        self.path.write_text(dumps(doc), encoding="utf-8")
        self.assertNotEqual(digest(self.loaded().semantic), previous)

    def test_guarded_inputs_and_relocation(self):
        original = self.loaded()
        moved = self.root / "moved"
        shutil.copytree(FIXTURE, moved)
        value = self.registry.load(
            moved / "study.toml", application.Context(Resolver(())), portable=True
        )
        self.assertEqual(digest(original.semantic), digest(value.semantic))
        for path in (self.path, self.geometry):
            raw = path.read_bytes()
            path.write_bytes(raw + b"\n# edit\n")
            with self.assertRaises(PlainEDAError):
                original.snapshot.verify()
            path.write_bytes(raw)
            original.snapshot.verify()

    def test_seam_boundary_miss_and_current_face_provenance(self):
        faces = sequence(
            table(table(load(self.geometry).require("sheets")).require("launch")).require("faces")
        )
        near, far = map(table, faces)
        left = near.with_field("max", (0, 0, 1000))
        right = near.with_field("min", (0, 0, 0))
        for order in ((left, right, far), (right, left, far)):
            self.change(self.geometry, "sheets.launch.faces", order)
            self.refusal("PORT_SURFACE_AMBIGUOUS", "ports[0].surface.at")
        self.row_change(0, "surface", {"sheet": "launch", "at": ["0 mm", "-0.5 mm", "500 um"]})
        value = self.loaded()
        self.assertEqual(table(self.ports(value)[0].require("surface")).require("area_mm2"), 1)
        origins = self.registry.explain(value, field_path("ports[name=input].line"))
        self.assertTrue(
            any(
                "faces[index=1]" in ".".join(o.field) and Path(o.source) == self.geometry
                for o in origins
            )
        )
        self.row_change(0, "surface", {"sheet": "launch", "at": ["0 mm", "-1 mm", "500 um"]})
        self.refusal("PORT_SURFACE_BOUNDARY", "ports[0].surface.at")
        self.row_change(0, "surface", {"sheet": "launch", "at": ["0.1 um", "-0.5 mm", "500 um"]})
        self.refusal("PORT_SURFACE_NOT_FOUND", "ports[0].surface.at")

    def test_all_axis_permutations_preserve_contacts(self):
        original = load(self.geometry)
        for axes in itertools.permutations(range(3)):
            with self.subTest(axes=axes):

                def box(value, axes=axes):
                    return Table(
                        tuple(
                            (k, tuple(sequence(v)[i] for i in axes))
                            for k, v in table(value).entries
                        )
                    )

                metals = table(original.require("conductors"))
                faces = sequence(
                    table(table(original.require("sheets")).require("launch")).require("faces")
                )
                self.change(
                    self.geometry,
                    "conductors",
                    Table(tuple((k, box(v)) for k, v in metals.entries)),
                )
                self.change(self.geometry, "sheets.launch.faces", tuple(map(box, faces)))
                for index, x in enumerate(("0 mm", "10 mm")):
                    at = (x, "0 mm", "500 um")
                    self.row_change(
                        index, "surface", {"sheet": "launch", "at": [at[i] for i in axes]}
                    )
                self.assertEqual(
                    table(self.ports()[0].require("line")).require("to_mm"),
                    tuple((0, 0, 1)[i] for i in axes),
                )

    def test_partial_area_adjacent_and_point_contacts_refuse(self):
        for lower, upper, code in (
            ([0, -1000, 999], [10000, 1000, 1200], "PORT_EDGE_CONTACT_REQUIRED"),
            ([0, -1000, 1000], [10000, 999, 1200], "PORT_EDGE_CONTACT_REQUIRED"),
            ([0, 1000, 1000], [10000, 2000, 1200], "PORT_EDGE_CONTACT_REQUIRED"),
            ([0, 1000, 0], [10000, 1500, 1000], "PORT_EDGES_NOT_OPPOSITE"),
        ):
            with self.subTest(code=code, lower=lower):
                self.change(self.geometry, "conductors.SIG", {"min": lower, "max": upper})
                self.refusal(
                    code, "ports[0].reference" if code.endswith("OPPOSITE") else "ports[0].positive"
                )

    def test_foreign_point_contact_and_port_surface_contact_refuse(self):
        self.change(
            self.geometry, "conductors.GUARD", {"min": [0, 1000, 1000], "max": [100, 1100, 1100]}
        )
        self.refusal("PORT_FOREIGN_METAL", "ports[0].surface")
        shutil.copyfile(FIXTURE / "geometry/launch.toml", self.geometry)
        self.row_change(1, "surface", {"sheet": "launch", "at": ["0 mm", "0 mm", "500 um"]})
        self.refusal("PORT_SURFACES_TOUCH", "ports[1].surface")

    def test_equivalent_units_and_low_decimal_precision(self):
        original = digest(self.loaded().semantic)
        self.row_change(0, "reference_impedance", "0.05 kohm")
        for at in (["0 in", "0 mil", "0.0005 in"], ["0 mm", "0 mm", "500 um"]):
            self.row_change(0, "surface", {"sheet": "launch", "at": at})
            with localcontext() as context:
                context.prec = 2
                self.assertEqual(digest(self.loaded().semantic), original)
        self.row_change(0, "surface", {"sheet": "launch", "at": ["0 ohm", "0 mm", "500 um"]})
        self.refusal("UNIT_DIMENSION_MISMATCH", "ports[0].surface.at[0]")

    def test_identity_unknown_fields_and_positive_impedance(self):
        for field, value, code in (
            ("name", "INPUT", "PORT_NAME_DUPLICATE"),
            ("reference", "ref", "CONDUCTOR_NOT_FOUND"),
            ("reference", "SIG", "PORT_CONDUCTORS_COINCIDENT"),
            ("reference_impedance", "0 ohm", "REFERENCE_IMPEDANCE_NOT_POSITIVE"),
        ):
            with self.subTest(field=field, value=value):
                shutil.copyfile(FIXTURE / "study.toml", self.path)
                self.row_change(1, field, value)
                self.refusal(code, "ports[1]." + field)
        shutil.copyfile(FIXTURE / "study.toml", self.path)
        self.row_change(0, "ignored", True)
        self.refusal("UNKNOWN_AUTHORED_FIELD", "ports[0].ignored")

    def test_quoted_natural_keys_have_authored_provenance(self):
        doc = load(self.geometry)
        metals = table(doc.require("conductors"))
        self.change(
            self.geometry,
            "conductors",
            metals.without("SIG").with_field("SIG.+", metals.require("SIG")),
        )
        for i in (0, 1):
            self.row_change(i, "positive", "SIG.+")
        value = self.loaded()
        origins = self.registry.explain(value, field_path("ports[name=input].line"))
        self.assertTrue(any('"SIG.+"' in ".".join(o.field) for o in origins))

    def test_reference_blanks_roundtrip_sparse_sources(self):
        from plaineda.analysis.em_reference import provide

        for kind in ("em-lumped-ports", "port-geometry"):
            contract = provide(ReferenceRequest(schema=kind))
            self.assertTrue(contract.require("types"))
        self.path.write_text(
            dumps(provide(ReferenceRequest(blank="em-lumped-ports"))), encoding="utf-8"
        )
        geometry = self.root / "geometry.toml"
        geometry.write_text(
            dumps(provide(ReferenceRequest(blank="port-geometry"))), encoding="utf-8"
        )
        raw = self.path.read_bytes(), geometry.read_bytes()
        self.assertEqual(len(self.ports()), 1)
        self.assertEqual(raw, (self.path.read_bytes(), geometry.read_bytes()))
        standalone = self.registry.load(geometry, application.Context(Resolver(())), portable=True)
        self.assertEqual(standalone.document.require("schema"), "plaineda/port-geometry/1")
        from plaineda.analysis.application import summary

        self.assertIn(("Kind", "port-geometry"), summary(standalone))
        serialized = dumps(load(geometry))
        self.assertEqual(dumps(loads(serialized)), serialized)

    def test_terminating_fraction_output_preserves_every_digit(self):
        from plaineda.analysis.port_geometry import decimal

        values = (
            Fraction(1, 2**100),
            Fraction(1, 5**100),
            Fraction(3, 2**200),
            Fraction(-1, 2**101),
        )
        with localcontext() as context:
            context.prec = 2
            for value in values:
                with self.subTest(value=value):
                    self.assertEqual(Fraction(decimal(value)), value)

    def test_inspection_preserves_long_decimal_bounds_and_area(self):
        tiny = Decimal((0, tuple(map(int, str(5**100))), -100))
        expected = Fraction(tiny) / 1000
        document = load(self.geometry)

        def narrow(value):
            row = table(value)
            low = list(sequence(row.require("min")))
            high = list(sequence(row.require("max")))
            low[1], high[1] = tiny.copy_negate(), tiny
            return row.with_field("min", tuple(low)).with_field("max", tuple(high))

        metals = table(document.require("conductors"))
        self.change(
            self.geometry,
            "conductors",
            Table(tuple((k, narrow(v) if k in {"SIG", "REF"} else v) for k, v in metals.entries)),
        )
        faces = sequence(
            table(table(document.require("sheets")).require("launch")).require("faces")
        )
        self.change(self.geometry, "sheets.launch.faces", tuple(map(narrow, faces)))
        with localcontext() as context:
            context.prec = 2
            surface = table(self.ports()[0].require("surface"))
        self.assertEqual(Fraction(sequence(surface.require("min_mm"))[1]), -expected)
        self.assertEqual(Fraction(sequence(surface.require("max_mm"))[1]), expected)
        self.assertEqual(Fraction(surface.require("area_mm2")), 2 * expected)
