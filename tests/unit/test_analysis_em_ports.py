"""Exact offline EM-port contracts, guarded closure and source authoring controls."""

import itertools
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from decimal import Decimal, Inexact, InvalidOperation, Overflow, Rounded, localcontext
from fractions import Fraction
from io import StringIO
from pathlib import Path

from plaineda import application
from plaineda.cli import main
from plaineda.core.composition import field_part, field_path, lookup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import (
    Table,
    canonical_json,
    digest,
    dumps,
    freeze,
    load,
    loads,
    sequence,
    table,
)
from plaineda.core.provenance import Provenance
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

    def study_copy(self, name):
        root = self.root / name
        root.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(FIXTURE, root)
        return root / "study.toml", root / "geometry/launch.toml"

    def json_diff(self, left, right):
        output = StringIO()
        with redirect_stdout(output):
            status = main(["--json", "diff", str(left), str(right)])
        return status, json.loads(output.getvalue(), parse_float=Decimal)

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

    def test_study_diff_includes_full_geometry_and_reverses_bounds(self):
        left, _ = self.study_copy("guard-before")
        right, right_geometry = self.study_copy("guard-after")
        self.change(
            right_geometry,
            "conductors.GUARD",
            {"min": [0, 1750, 400], "max": [10000, 2000, 600]},
        )

        status, result = self.json_diff(left, right)
        self.assertEqual(status, 2)
        self.assertFalse(result["equivalent"])
        changes = result["changes"]
        self.assertEqual(
            [change["path"] for change in changes],
            ["geometry.conductors.GUARD.max[1]", "geometry.conductors.GUARD.min[1]"],
        )
        by_path = {change["path"]: change for change in changes}
        self.assertEqual(
            (
                by_path["geometry.conductors.GUARD.min[1]"]["before"],
                by_path["geometry.conductors.GUARD.min[1]"]["after"],
            ),
            (Decimal("1.25"), Decimal("1.75")),
        )
        self.assertEqual(
            (
                by_path["geometry.conductors.GUARD.max[1]"]["before"],
                by_path["geometry.conductors.GUARD.max[1]"]["after"],
            ),
            (Decimal("1.5"), Decimal("2")),
        )

        reverse_status, reverse = self.json_diff(right, left)
        self.assertEqual(reverse_status, 2)
        self.assertEqual(
            [(c["path"], c["before"], c["after"]) for c in reverse["changes"]],
            [(c["path"], c["after"], c["before"]) for c in changes],
        )

    def test_study_diff_detects_conductor_thickness_and_unselected_faces(self):
        left, _ = self.study_copy("thickness-before")
        right, right_geometry = self.study_copy("thickness-after")
        self.change(
            right_geometry,
            "conductors.SIG",
            {"min": [0, -1000, 1000], "max": [10000, 1000, 1400]},
        )
        status, result = self.json_diff(left, right)
        self.assertEqual(status, 2)
        self.assertEqual(
            [(c["path"], c["before"], c["after"]) for c in result["changes"]],
            [("geometry.conductors.SIG.max[2]", Decimal("1.2"), Decimal("1.4"))],
        )
        original = self.registry.load(left, application.Context(Resolver(())), portable=True)
        thicker = self.registry.load(right, application.Context(Resolver(())), portable=True)
        self.assertEqual(original.display.require("ports"), thicker.display.require("ports"))

        face_before, _ = self.study_copy("face-before")
        face_after, face_geometry = self.study_copy("face-after")
        document = load(face_geometry)
        sheets = table(document.require("sheets"))
        launch = table(sheets.require("launch"))
        faces = sequence(launch.require("faces"))
        extra = freeze({"min": [5000, -1000, 0], "max": [5000, 1000, 1000]})
        face_geometry.write_text(
            dumps(
                document.with_field(
                    "sheets",
                    sheets.with_field("launch", launch.with_field("faces", (*faces, extra))),
                )
            ),
            encoding="utf-8",
        )
        status, result = self.json_diff(face_before, face_after)
        self.assertEqual(status, 2)
        self.assertTrue(
            any(change["path"] == "geometry.sheets.launch.faces[2]" for change in result["changes"])
        )
        inspected = self.registry.load(
            face_after, application.Context(Resolver(())), portable=True
        ).display
        self.assertEqual(len(sequence(inspected.require("ports"))), 2)
        self.assertIsNone(inspected.get("geometry"))

    def test_relocated_unit_and_face_order_equivalence_keeps_current_why_row(self):
        original, _ = self.study_copy("study-original")
        relocated, geometry_path = self.study_copy("relocated/deep/study")
        document = load(geometry_path)
        conductors = table(document.require("conductors"))
        sheets = table(document.require("sheets"))

        def millimeters(value):
            row = table(value)
            return row.with_field(
                "min", tuple(Decimal(v) / 1000 for v in sequence(row.require("min")))
            ).with_field("max", tuple(Decimal(v) / 1000 for v in sequence(row.require("max"))))

        converted_conductors = Table(
            tuple((name, millimeters(value)) for name, value in conductors.entries)
        )
        converted_sheets = Table(
            tuple(
                (
                    name,
                    table(sheet).with_field(
                        "faces",
                        tuple(
                            millimeters(face)
                            for face in sequence(table(sheet).require("faces"))[::-1]
                        ),
                    ),
                )
                for name, sheet in sheets.entries
            )
        )
        geometry_path.write_text(
            dumps(
                document.with_field("length_unit", "mm")
                .with_field("conductors", converted_conductors)
                .with_field("sheets", converted_sheets)
            ),
            encoding="utf-8",
        )
        study_document = load(relocated)
        ports = list(sequence(study_document.require("ports")))
        ports[0] = table(ports[0]).with_field(
            "surface", freeze({"sheet": "launch", "at": ["0 mm", "0.25 mm", "0.5 mm"]})
        )
        relocated.write_text(
            dumps(study_document.with_field("ports", tuple(ports))), encoding="utf-8"
        )

        status, result = self.json_diff(original, relocated)
        self.assertEqual(status, 0)
        self.assertEqual(result, {"equivalent": True, "changes": []})
        output = StringIO()
        with redirect_stdout(output):
            why_status = main(["--json", "why", str(relocated), "ports[name=input].line"])
        self.assertEqual(why_status, 0, output.getvalue())
        why = json.loads(output.getvalue())
        self.assertTrue(
            any(
                origin["source"] == str(geometry_path) and "faces[index=1]" in origin["field"]
                for origin in why["origins"]
            ),
            why,
        )

        reversed_study = load(relocated)
        ports = list(sequence(reversed_study.require("ports")))
        ports[0] = table(ports[0]).with_field("positive", "REF").with_field("reference", "SIG")
        relocated.write_text(
            dumps(reversed_study.with_field("ports", tuple(ports))), encoding="utf-8"
        )
        status, result = self.json_diff(original, relocated)
        self.assertEqual(status, 2)
        changes = {change["path"]: change for change in result["changes"]}
        self.assertEqual(
            set(changes),
            {
                "ports[0].line.from_mm[2]",
                "ports[0].line.to_mm[2]",
                "ports[0].positive",
                "ports[0].reference",
            },
        )
        self.assertEqual(
            (changes["ports[0].positive"]["before"], changes["ports[0].positive"]["after"]),
            ("SIG", "REF"),
        )
        self.assertEqual(
            (
                changes["ports[0].line.from_mm[2]"]["before"],
                changes["ports[0].line.from_mm[2]"]["after"],
            ),
            (0, 1),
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

    def test_equivalent_selectors_trace_only_selected_face_and_terminal(self):
        value = self.loaded()
        selectors = ("name=input", "index=0", "facts=" + canonical_json(self.ports(value)[0]))
        face_origins = (
            Provenance("inline", str(self.path), field_path("geometry.ref")),
            *(
                Provenance("inline", str(self.path), field_path("ports[index=0]." + field))
                for field in ("surface.sheet", "surface.at")
            ),
            *(
                Provenance("shared-ref", str(self.geometry), field_path(field))
                for field in (
                    "length_unit",
                    'sheets."launch".faces[index=0].min',
                    'sheets."launch".faces[index=0].max',
                )
            ),
        )

        def terminal(role, conductor):
            return (
                Provenance("inline", str(self.path), field_path("ports[index=0]." + role)),
                *(
                    Provenance(
                        "shared-ref",
                        str(self.geometry),
                        field_path(f'conductors."{conductor}".{k}'),
                    )
                    for k in ("min", "max")
                ),
            )

        reference, positive = terminal("reference", "REF"), terminal("positive", "SIG")
        for field, expected_value, expected_origins in (
            ("surface.area_mm2", 2, face_origins),
            ("surface.min_mm", (0, -1, 0), face_origins),
            ("surface.max_mm", (0, 1, 1), face_origins),
            ("line.from_mm", (0, 0, 0), (*face_origins, *reference)),
            ("line.to_mm", (0, 0, 1), (*face_origins, *positive)),
            (
                "line",
                freeze({"from_mm": (0, 0, 0), "to_mm": (0, 0, 1)}),
                (*face_origins, *reference, *positive),
            ),
        ):
            for selector in selectors:
                with self.subTest(field=field, selector=selector):
                    path = field_path(f"ports[{selector}].{field}")
                    reading = self.registry.read(value, path)
                    self.assertEqual(reading.value, expected_value)
                    self.assertEqual(reading.origins, expected_origins)

    def test_forwarded_geometry_uses_provider_and_current_face_row(self):
        original = self.loaded()
        facts = "facts=" + canonical_json(self.ports(original)[0])
        geometry = load(self.geometry)
        faces = sequence(
            table(table(geometry.require("sheets")).require("launch")).require("faces")
        )
        self.change(self.geometry, "sheets.launch.faces", faces[::-1])
        provider = self.geometry.with_name("actual.toml")
        self.geometry.rename(provider)
        self.geometry.write_text('ref = "actual.toml"\n', encoding="utf-8")
        value = self.loaded()
        self.assertEqual(digest(value.semantic), digest(original.semantic))
        self.assertEqual(value.display.require("geometry_source"), str(provider))
        self.assertEqual(
            table(value.document.require("geometry")).require("ref"), "geometry/launch.toml"
        )
        self.assertEqual(
            {Path(item.path) for item in value.snapshot.inputs},
            {self.path, self.geometry, provider},
        )
        for owner, target in ((self.path, self.geometry), (self.geometry, provider)):
            self.assertTrue(
                any(
                    edge.owner == str(owner)
                    and edge.target == str(target)
                    and edge.relationship == "ref"
                    for edge in value.snapshot.edges
                )
            )
        for field in ("surface.area_mm2", "line.from_mm", "line.to_mm"):
            expected = self.registry.explain(value, field_path(f"ports[name=input].{field}"))
            for selector in ("index=0", facts):
                self.assertEqual(
                    self.registry.explain(value, field_path(f"ports[{selector}].{field}")), expected
                )
            geometry_origins = tuple(o for o in expected if o.category == "shared-ref")
            self.assertTrue(geometry_origins)
            self.assertEqual({o.source for o in geometry_origins}, {str(provider)})
            self.assertEqual(
                tuple(o.field for o in geometry_origins if o.field[0] == "sheets"),
                tuple(field_path(f'sheets."launch".faces[index=1].{k}') for k in ("min", "max")),
            )
        self.change(provider, "sheets.launch.faces", (faces[0], faces[0], faces[1]))
        with self.assertRaises(PlainEDAError) as raised:
            self.loaded()
        self.assertEqual(raised.exception.diagnostic.code, "PORT_SURFACE_AMBIGUOUS")
        self.assertIn(f"{provider}:sheets.launch.faces[1]", raised.exception.diagnostic.message)

    def test_quoted_fields_preserve_readings_and_public_why_origins(self):
        value = self.loaded()
        for bare, variants in (
            ("line.from_mm", ('"line".from_mm', 'line."from_mm"', '"line"."from_mm"')),
            ("line.to_mm", ('"line".to_mm', 'line."to_mm"', '"line"."to_mm"')),
            ("surface.area_mm2", ('"surface".area_mm2', '"surface"."area_mm2"')),
        ):
            expected = self.registry.read(value, field_path(f"ports[name=input].{bare}"))
            for suffix in (bare, *variants):
                query = f'"ports"[name="input"].{suffix}'
                with self.subTest(query=query):
                    reading = self.registry.read(value, field_path(query))
                    self.assertEqual(reading.value, expected.value)
                    self.assertEqual(reading.origins, expected.origins)
                    with redirect_stdout(StringIO()) as output:
                        status = main(["--json", "why", str(self.path), query])
                    self.assertEqual(status, 0, output.getvalue())
                    why = json.loads(output.getvalue(), parse_float=Decimal)
                    self.assertEqual(freeze(why["value"]), expected.value)
                    self.assertEqual(
                        tuple((o["source"], o["field"]) for o in why["origins"]),
                        tuple((o.source, ".".join(o.field)) for o in expected.origins),
                    )
        for suffix in ('"line"."missing"', '"surface"[index=0].area_mm2'):
            with self.subTest(suffix=suffix), self.assertRaises(PlainEDAError) as raised:
                self.registry.read(value, field_path(f"ports[name=input].{suffix}"))
            self.assertEqual(raised.exception.diagnostic.code, "FIELD_NOT_FOUND")

    def rename_geometry_keys(self, sheet, conductor):
        document = load(self.geometry)
        metals = table(document.require("conductors"))
        sheets = table(document.require("sheets"))
        document = document.with_field(
            "conductors", metals.without("SIG").with_field(conductor, metals.require("SIG"))
        ).with_field("sheets", sheets.without("launch").with_field(sheet, sheets.require("launch")))
        self.geometry.write_text(dumps(document), encoding="utf-8")
        for index in (0, 1):
            self.row_change(index, "positive", conductor)
            surface = table(
                table(sequence(load(self.path).require("ports"))[index]).require("surface")
            )
            self.row_change(index, "surface", surface.with_field("sheet", sheet))

    def test_non_bmp_and_literal_names_resolve_origins_at_forwarded_owner(self):
        sheet, conductor = "launch.\U00010400", "3V3[+]"
        self.rename_geometry_keys(sheet, conductor)
        provider = self.geometry.with_name("provider.toml")
        self.geometry.rename(provider)
        self.geometry.write_text('ref = "provider.toml"\n', encoding="utf-8")
        value = self.loaded()
        source = load(provider)
        faces = sequence(table(table(source.require("sheets")).require(sheet)).require("faces"))
        for index, name in enumerate(("input", "output")):
            port = self.ports(value)[index]
            self.assertEqual(port.require("positive"), conductor)
            self.assertEqual(table(port.require("surface")).require("sheet"), sheet)
            for suffix, point, terminal in (
                ('"line"."from_mm"', (index * 10, 0, 0), "REF"),
                ('"line"."to_mm"', (index * 10, 0, 1), conductor),
                ('"surface".area_mm2', 2, None),
            ):
                reading = self.registry.read(value, field_path(f"ports[name={name}].{suffix}"))
                self.assertEqual(reading.value, point)
                geometry_origins = tuple(o for o in reading.origins if o.category == "shared-ref")
                self.assertEqual(len(geometry_origins), 3 if terminal is None else 5)
                for origin in geometry_origins:
                    self.assertEqual(origin.source, str(provider))
                    actual = lookup(source, origin.field)
                    if origin.field[0] == "sheets":
                        self.assertEqual(field_part(origin.field[1]), (sheet, ""))
                        self.assertEqual(origin.field[2], f"faces[index={index}]")
                        self.assertEqual(actual, table(faces[index]).require(origin.field[-1]))
                    elif origin.field[0] == "conductors":
                        self.assertEqual(field_part(origin.field[1]), (terminal, ""))
                        metal = table(table(source.require("conductors")).require(terminal))
                        self.assertEqual(actual, metal.require(origin.field[-1]))
                    else:
                        self.assertEqual(actual, "um")

    def test_literal_geometry_diagnostics_keep_source_rows_and_owner(self):
        sheet, conductor = "launch.\U00010400", "PWR.1[+]"
        self.rename_geometry_keys(sheet, conductor)
        original = load(self.geometry)
        metals = table(original.require("conductors"))
        broken = metals.with_field(conductor, table(metals.require(conductor)).without("max"))
        self.geometry.write_text(dumps(original.with_field("conductors", broken)), encoding="utf-8")
        with self.assertRaises(PlainEDAError) as raised:
            self.registry.load(self.geometry, application.Context(Resolver(())), portable=True)
        self.assertEqual(raised.exception.diagnostic.code, "MISSING_FIELD")
        self.assertEqual(
            raised.exception.diagnostic.location, f'{self.geometry}:conductors."PWR.1[+]".max'
        )
        sheets = table(original.require("sheets"))
        selected = table(sheets.require(sheet))
        faces = sequence(selected.require("faces"))
        duplicated = selected.with_field("faces", (faces[0], faces[0], faces[1]))
        provider = self.geometry.with_name("provider.toml")
        provider.write_text(
            dumps(original.with_field("sheets", sheets.with_field(sheet, duplicated))),
            encoding="utf-8",
        )
        self.geometry.write_text('ref = "provider.toml"\n', encoding="utf-8")
        with self.assertRaises(PlainEDAError) as raised:
            self.loaded()
        diagnostic = raised.exception.diagnostic
        self.assertEqual(diagnostic.code, "PORT_SURFACE_AMBIGUOUS")
        self.assertEqual(diagnostic.location, f"{self.path}:ports[0].surface.at")
        for index in (0, 1):
            related = f'{provider}:sheets."{sheet}".faces[{index}]'
            self.assertIn(related, diagnostic.message)
            self.assertIn(related, diagnostic.remedy)

        broken_metal = table(metals.require(conductor)).with_field("min", (1, -1000, 1000))
        provider.write_text(
            dumps(original.with_field("conductors", metals.with_field(conductor, broken_metal))),
            encoding="utf-8",
        )
        with self.assertRaises(PlainEDAError) as raised:
            self.loaded()
        diagnostic = raised.exception.diagnostic
        self.assertEqual(diagnostic.code, "PORT_EDGE_CONTACT_REQUIRED")
        self.assertEqual(diagnostic.location, f"{self.path}:ports[0].positive")
        self.assertIn(f'{provider}:conductors."{conductor}"', diagnostic.message)

    def test_polarity_edit_updates_origins_and_refuses_stale_facts(self):
        original = self.loaded()
        old_path = field_path("ports[facts=" + canonical_json(self.ports(original)[0]) + "].line")
        original_origins = {
            field: self.registry.explain(original, field_path(f"ports[name=input].line.{field}"))
            for field in ("from_mm", "to_mm")
        }
        self.row_change(0, "positive", "REF")
        self.row_change(0, "reference", "SIG")
        value = self.loaded()
        for field, point, conductor, previous in (
            ("from_mm", (0, 0, 1), "SIG", "to_mm"),
            ("to_mm", (0, 0, 0), "REF", "from_mm"),
        ):
            path = field_path(f"ports[name=input].line.{field}")
            reading = self.registry.read(value, path)
            self.assertEqual(reading.value, point)
            origins = reading.origins
            self.assertEqual(
                tuple(o for o in origins if o.field[0] == "conductors"),
                tuple(o for o in original_origins[previous] if o.field[0] == "conductors"),
            )
            self.assertEqual(
                tuple(o.field for o in origins if o.field[0] == "conductors"),
                tuple(field_path(f'conductors."{conductor}".{k}') for k in ("min", "max")),
            )
        with self.assertRaises(PlainEDAError) as raised:
            self.registry.read(value, old_path)
        self.assertEqual(raised.exception.diagnostic.code, "FIELD_NOT_FOUND")
        with self.assertRaises(PlainEDAError) as raised:
            self.registry.explain(value, old_path)
        self.assertEqual(raised.exception.diagnostic.code, "FIELD_NOT_FOUND")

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

    def assert_context_independent_reads(self):
        paths = (self.geometry, self.path)
        expected = tuple(
            self.registry.load(path, application.Context(Resolver(())), portable=True)
            for path in paths
        )
        expected_digests = tuple(digest(value.semantic) for value in expected)
        for preset_flag in (False, True):
            with self.subTest(preset_flag=preset_flag), localcontext() as context:
                context.prec = 3
                context.Emax = 0
                context.Emin = -2
                for signal in (Overflow, Inexact, Rounded):
                    context.traps[signal] = True
                context.clear_flags()
                context.flags[InvalidOperation] = preset_flag
                before = context.copy()
                for path, baseline, expected_digest in zip(
                    paths, expected, expected_digests, strict=True
                ):
                    actual = self.registry.load(
                        path, application.Context(Resolver(())), portable=True
                    )
                    self.assertEqual(digest(actual.semantic), expected_digest)
                    self.assertEqual(actual.display, baseline.display)
                    self.assertEqual(context.flags, before.flags)
                    self.assertEqual(context.traps, before.traps)
                    self.assertEqual(
                        (context.prec, context.Emax, context.Emin),
                        (before.prec, before.Emax, before.Emin),
                    )
        return expected

    def test_registry_exact_dimensions_ignore_decimal_context(self):
        geometry, study = self.assert_context_independent_reads()
        signal = table(table(geometry.display.require("conductors")).require("SIG"))
        self.assertEqual(signal.require("max"), (10, 1, Decimal("1.2")))
        output = self.ports(study)[1]
        self.assertEqual(table(output.require("surface")).require("min_mm"), (10, -1, 0))
        self.assertEqual(table(output.require("surface")).require("max_mm"), (10, 1, 1))
        self.assertEqual(table(output.require("surface")).require("area_mm2"), 2)
        self.assertEqual(table(output.require("line")).require("from_mm"), (10, 0, 0))
        self.assertEqual(table(output.require("line")).require("to_mm"), (10, 0, 1))

    def test_translated_midpoints_and_reversed_polarity_are_context_independent(self):
        original = load(self.geometry)

        def translate(value):
            row = table(value)
            for key in ("min", "max"):
                point = list(sequence(row.require(key)))
                point[1] = Decimal(point[1]) + Decimal("0.5")
                row = row.with_field(key, tuple(point))
            return row

        conductors = table(original.require("conductors"))
        self.change(
            self.geometry,
            "conductors",
            Table(tuple((name, translate(box)) for name, box in conductors.entries)),
        )
        sheets = table(original.require("sheets"))
        for name, sheet in sheets.entries:
            faces = sequence(table(sheet).require("faces"))
            self.change(self.geometry, f"sheets.{name}.faces", tuple(map(translate, faces)))
        for index, x in enumerate(("0 mm", "10 mm")):
            self.row_change(
                index, "surface", {"sheet": "launch", "at": [x, "0.5 um", "500 um"]}
            )
        _, study = self.assert_context_independent_reads()
        for port, x in zip(self.ports(study), (0, 10), strict=True):
            self.assertEqual(table(port.require("surface")).require("area_mm2"), 2)
            line = table(port.require("line"))
            self.assertEqual(line.require("from_mm"), (x, Decimal("0.0005"), 0))
            self.assertEqual(line.require("to_mm"), (x, Decimal("0.0005"), 1))
        self.row_change(1, "positive", "REF")
        self.row_change(1, "reference", "SIG")
        _, reversed_study = self.assert_context_independent_reads()
        self.assertNotEqual(digest(reversed_study.semantic), digest(study.semantic))
        line = table(self.ports(reversed_study)[1].require("line"))
        self.assertEqual(line.require("from_mm"), (10, Decimal("0.0005"), 1))
        self.assertEqual(line.require("to_mm"), (10, Decimal("0.0005"), 0))

    def test_standalone_face_order_is_physical_but_inspection_is_authored(self):
        original, _ = self.assert_context_independent_reads()
        sheets = table(original.display.require("sheets"))
        original_faces = sequence(table(sheets.require("launch")).require("faces"))
        raw = load(self.geometry)
        faces = sequence(table(table(raw.require("sheets")).require("launch")).require("faces"))
        self.change(self.geometry, "sheets.launch.faces", faces[::-1])
        reordered, _ = self.assert_context_independent_reads()
        self.assertEqual(digest(reordered.semantic), digest(original.semantic))
        display_sheets = table(reordered.display.require("sheets"))
        self.assertEqual(
            table(display_sheets.require("launch")).require("faces"), original_faces[::-1]
        )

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
        sheet = 'launch.[]"'
        self.change(
            self.geometry,
            "conductors",
            metals.without("SIG").with_field("SIG.+", metals.require("SIG")),
        )
        sheets = table(doc.require("sheets"))
        self.change(
            self.geometry,
            "sheets",
            sheets.without("launch").with_field(sheet, sheets.require("launch")),
        )
        for i in (0, 1):
            self.row_change(i, "positive", "SIG.+")
            surface = table(table(sequence(load(self.path).require("ports"))[i]).require("surface"))
            self.row_change(
                i,
                "surface",
                surface.with_field("sheet", sheet),
            )
        value = self.loaded()
        origins = self.registry.explain(value, field_path("ports[name=input].line"))
        for field in (
            'conductors."SIG.+".min',
            'conductors."SIG.+".max',
            f"sheets.{canonical_json(sheet)}.faces[index=0].min",
            f"sheets.{canonical_json(sheet)}.faces[index=0].max",
        ):
            self.assertIn(Provenance("shared-ref", str(self.geometry), field_path(field)), origins)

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
        from plaineda.core.values import decimal_from_fraction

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
                    self.assertEqual(Fraction(decimal_from_fraction(value)), value)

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
