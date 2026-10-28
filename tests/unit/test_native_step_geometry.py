"""Exact boundary gates on an authored box and its public Native STEP export.

The box is 1.6 by0.8 by0.4mm at(1.25,-2.5,0.75), with intrinsic face color.
The two small text fixtures were authored for this test, not vendor models.
Corruptions change geometric meaning, topology, intrinsic styles or context;
none use a CAD import or compare only histograms, volume or bounding boxes.
"""

import hashlib
import re
import sys
import unittest
from dataclasses import FrozenInstanceError
from decimal import localcontext
from fractions import Fraction as Q
from pathlib import Path
from struct import pack, unpack
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.allegro import step_part21 as p21
from plaineda.native.allegro.step_geometry import _binary32_decimal15, compare

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "step-geometry"


def entity(raw, kind, change, occurrence=0):
    pattern = re.compile(rb"(?m)^(#\d+\s*=\s*" + kind.encode() + rb"\s*\()([\s\S]*?)(\);)")
    matches = list(pattern.finditer(raw))
    match = matches[occurrence]
    body = change(match[2].decode("ascii")).encode("ascii")
    return raw[: match.start(2)] + body + raw[match.end(2) :]


def record(raw, identifier):
    match = re.search(rb"(?m)^#" + str(identifier).encode() + rb"\s*=([\s\S]*?);", raw)
    if match is None:
        raise AssertionError("Fixture record not found")
    return match.group(1).decode("ascii")


def replace_record(raw, identifier, body):
    pattern = rb"(?m)^#" + str(identifier).encode() + rb"\s*=[\s\S]*?;"
    changed, count = re.subn(pattern, f"#{identifier}={body};".encode("ascii"), raw, count=1)
    if count != 1:
        raise AssertionError("Fixture record not replaced")
    return changed


def append(raw, body):
    result, count = re.subn(
        rb"\r?\nENDSEC;\r?\nEND-ISO-10303-21;",
        b"\n" + body.encode() + b"\nENDSEC;\nEND-ISO-10303-21;",
        raw,
    )
    if count != 1:
        raise AssertionError("Fixture DATA terminator not found")
    return result


def first_id(raw, kind):
    match = re.search(rb"(?m)^#(\d+)\s*=\s*" + kind.encode() + rb"\s*\(", raw)
    if match is None:
        raise AssertionError("Fixture type not found")
    return int(match[1])


def reference_ids(body):
    return tuple(int(value) for value in re.findall(r"#(\d+)", body))


def moved_point(raw, identifier, axis=0, amount=Q(1, 10**6)):
    body = record(raw, identifier)
    coordinates = re.search(r"\(([^()]*)\)\)$", body)
    if coordinates is None:
        raise AssertionError("Fixture point not found")
    values = coordinates[1].split(",")
    number = Q(values[axis]) + amount
    # Every mutation here terminates in decimal; preserve exact decimal text.
    values[axis] = str(float(number))
    changed = body[: coordinates.start(1)] + ",".join(values) + body[coordinates.end(1) :]
    return replace_record(raw, identifier, changed)


def with_layer(raw, name):
    if b"PRESENTATION_LAYER_ASSIGNMENT" in raw:
        return entity(
            raw, "PRESENTATION_LAYER_ASSIGNMENT", lambda body: re.sub(r"^'[^']*'", repr(name), body)
        )
    faces = re.findall(rb"(?m)^#(\d+)\s*=\s*ADVANCED_FACE", raw)
    members = ",".join("#" + face.decode() for face in faces)
    return append(raw, f"#9000=PRESENTATION_LAYER_ASSIGNMENT('{name}','',({members}));")


def layer_description(raw, description):
    return entity(
        raw,
        "PRESENTATION_LAYER_ASSIGNMENT",
        lambda body: re.sub(
            r"^('[^']*',)'[^']*'", lambda match: match[1] + repr(description), body
        ),
    )


def with_curve_style(raw):
    color = first_id(raw, "COLOUR_RGB")
    result = re.sub(
        rb"(PRESENTATION_STYLE_ASSIGNMENT\(\()#(\d+)(\)\))",
        rb"\g<1>#\g<2>,#9002\g<3>",
        raw,
    )
    return append(
        result,
        "#9001=DRAUGHTING_PRE_DEFINED_CURVE_FONT('continuous');\n"
        f"#9002=CURVE_STYLE('',#9001,POSITIVE_LENGTH_MEASURE(0.1),#{color});",
    )


class NativeStepGeometryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = (FIXTURES / "box-source.step").read_bytes()
        cls.native = (FIXTURES / "box-native.step").read_bytes()

    def rejected(self, source, persisted, *, native_profile=True):
        try:
            self.assertFalse(compare(source, persisted, native_profile=native_profile).equal)
        except PlainEDAError as error:
            self.assertEqual(error.diagnostic.code, "NATIVE_STEP_GEOMETRY_UNSUPPORTED")

    def test_real_source_to_native_has_exact_boundary_and_explicit_normalizations(self):
        result = compare(self.source, self.native, native_profile=True)
        self.assertTrue(result.equal)
        self.assertIn("exact-planar-LINE", result.method)
        self.assertEqual(result.source_sha256, hashlib.sha256(self.source).hexdigest())
        self.assertEqual(result.persisted_sha256, hashlib.sha256(self.native).hexdigest())
        fields = {item.scope for item in result.normalizations}
        self.assertTrue(
            {
                "step.asset",
                "step.intrinsic_RGB",
                "step.context.uncertainty_m",
                "step.document.provenance",
            }
            <= fields
        )
        self.rejected(self.source, self.native, native_profile=False)
        with localcontext() as context:
            context.prec = 3
            self.assertEqual(result, compare(self.source, self.native, native_profile=True))

    def test_exact_graph_preserves_aliasing_under_id_and_record_order_changes(self):
        renamed = re.sub(
            rb"#(\d+)", lambda match: b"#" + str(int(match[1]) * 7 + 100003).encode(), self.native
        ).replace(b"\r\n", b"\n")
        before, data = renamed.split(b"\nDATA;\n")
        rows, after = data.split(b"\nENDSEC;\nEND-ISO-10303-21;")
        reordered = (
            before
            + b"\nDATA;\n"
            + b"\n".join(reversed(rows.splitlines()))
            + b"\nENDSEC;\nEND-ISO-10303-21;"
            + after
        )
        self.assertTrue(compare(self.native, reordered).equal)
        changed = self.native.replace(b"plaineda-model-primary.step.stp", b"another.step")
        self.assertTrue(compare(self.native, changed).equal)

    def test_native_graph_default_layer_is_narrow_and_does_not_waive_membership(self):
        blank, default = with_layer(self.native, ""), with_layer(self.native, "1")
        self.assertTrue(compare(blank, default, native_profile=True).equal)
        self.rejected(blank, default, native_profile=False)
        self.rejected(blank, with_layer(self.native, "2"))
        deleted = entity(
            default, "PRESENTATION_LAYER_ASSIGNMENT", lambda body: re.sub(r",#\d+(?=\)$)", "", body)
        )
        self.rejected(blank, deleted)
        self.rejected(self.source, with_layer(self.native, "2"))
        self.rejected(
            blank.replace(b"Spatial InterOp 3D", b"Another writer"),
            default.replace(b"Spatial InterOp 3D", b"Another writer"),
        )

    def test_late_native_default_description_preserves_all_other_graph_fields(self):
        previous = with_layer(self.native, "1")
        current = layer_description(previous, "1")
        comparison = compare(previous, current, native_profile=True)
        self.assertTrue(comparison.equal)
        self.assertEqual(comparison.method, "exact-AP214-reference-graph-v1")
        self.assertEqual(
            [
                (item.source, item.persisted, item.method)
                for item in comparison.normalizations
                if item.scope == "step.presentation_layer.description"
            ],
            [("", "1", "observed-Cadence-empty-layer-description-default")],
        )
        self.assertNotEqual(comparison.source_sha256, comparison.persisted_sha256)
        self.rejected(previous, current, native_profile=False)
        self.rejected(current, previous)
        for description in ("authored description", "2", "1 "):
            with self.subTest(description=description):
                self.rejected(previous, layer_description(previous, description))
                self.rejected(layer_description(previous, description), current)
        for name in ("", "2", "authored layer", "1 "):
            with self.subTest(name=name):
                old = with_layer(previous, name)
                self.rejected(old, layer_description(old, "1"))
        self.rejected(with_layer(previous, ""), current)
        for name in ("", "1"):
            for description in ("authored description", "2", "1 "):
                with self.subTest(authored_target=(name, description)):
                    self.rejected(
                        self.source, layer_description(with_layer(self.native, name), description)
                    )
        self.rejected(self.source, layer_description(with_layer(self.native, ""), "1"))
        self.rejected(
            previous.replace(b"Spatial InterOp 3D", b"Another writer"),
            current.replace(b"Spatial InterOp 3D", b"Another writer"),
        )
        for mutation in (
            lambda body: re.sub(r",#\d+(?=\)$)", "", body),
            lambda body: re.sub(
                r"\((#[0-9#,]+)\)$",
                lambda match: "(" + ",".join(reversed(match[1].split(","))) + ")",
                body,
            ),
            lambda body: re.sub(
                r"\((#\d+),", lambda match: "(" + match[1] + "," + match[1] + ",", body
            ),
        ):
            changed = entity(current, "PRESENTATION_LAYER_ASSIGNMENT", mutation)
            self.assertNotEqual(current, changed)
            self.rejected(previous, changed)
        self.rejected(
            previous, entity(current, "PRODUCT", lambda body: "'changed'" + body[body.index(",") :])
        )

    def test_meaningful_boundary_and_orientation_mutations_refuse(self):
        edge = record(self.native, first_id(self.native, "EDGE_CURVE"))
        vertex = reference_ids(edge)[0]
        vertex_point = reference_ids(record(self.native, vertex))[0]
        plane = record(self.native, first_id(self.native, "PLANE"))
        placement = record(self.native, reference_ids(plane)[0])
        plane_point = reference_ids(placement)[0]
        line = record(self.native, first_id(self.native, "LINE"))
        line_point = reference_ids(line)[0]
        mutations = {
            "vertex moved": moved_point(self.native, vertex_point),
            "plane support moved with vertices unchanged": moved_point(
                self.native, plane_point, axis=0
            ),
            "line support moved with vertices unchanged": moved_point(
                self.native, line_point, axis=0
            ),
            "face sense": entity(
                self.native,
                "ADVANCED_FACE",
                lambda body: body[:-3] + (".T." if body.endswith(".F.") else ".F."),
            ),
            "face-bound sense": entity(
                self.native, "FACE_OUTER_BOUND", lambda body: body.replace(".T.", ".F.")
            ),
            "oriented edge": entity(
                self.native, "ORIENTED_EDGE", lambda body: body.replace(".T.", ".F.")
            ),
            "edge curve sense": entity(
                self.native, "EDGE_CURVE", lambda body: body.replace(".T.", ".F.")
            ),
            "missing edge": entity(
                self.native, "EDGE_LOOP", lambda body: re.sub(r",#\d+(?=\)$)", "", body)
            ),
            "missing face": entity(
                self.native, "CLOSED_SHELL", lambda body: re.sub(r",#\d+(?=\)$)", "", body)
            ),
            "duplicate face": entity(self.native, "CLOSED_SHELL", lambda body: body[:-1] + ",#30)"),
            "logical string is not an enumeration": entity(
                self.native, "ADVANCED_FACE", lambda body: body.replace(".F.", "'.F.'")
            ),
            "holes": entity(
                self.native, "ADVANCED_FACE", lambda body: body.replace("(#59)", "(#59,#59)")
            ),
        }
        for name, mutation in mutations.items():
            with self.subTest(name=name):
                self.assertTrue(mutation != self.native, name)
                self.rejected(self.source, mutation)
                self.rejected(self.native, mutation)

    def test_same_geometry_cannot_hide_edge_or_vertex_identity_splits(self):
        oriented_id = first_id(self.native, "ORIENTED_EDGE")
        oriented = record(self.native, oriented_id)
        edge_id = reference_ids(oriented)[0]
        split_edge = append(self.native, f"#9000={record(self.native, edge_id)};")
        split_edge = replace_record(
            split_edge, oriented_id, oriented.replace(f"#{edge_id}", "#9000")
        )
        edge = record(self.native, edge_id)
        vertex_id = reference_ids(edge)[0]
        split_vertex = append(self.native, f"#9000={record(self.native, vertex_id)};")
        split_vertex = replace_record(
            split_vertex, edge_id, edge.replace(f"#{vertex_id}", "#9000", 1)
        )
        for mutation in (split_edge, split_vertex):
            with self.subTest(kind=mutation[-120:]):
                self.rejected(self.source, mutation)
                self.rejected(self.native, mutation)

    def test_intrinsic_style_and_one_float32_ulp_are_not_tolerance_windows(self):
        color = record(self.native, first_id(self.native, "COLOUR_RGB"))
        first = Q(color.split(",")[1])
        bits = unpack("<I", pack("<f", float(first)))[0]
        next_color = format(unpack("<f", pack("<I", bits + 1))[0], ".15g")
        ulp = entity(
            self.native,
            "COLOUR_RGB",
            lambda body: re.sub(r"(?<=,)[^,]+", next_color, body, count=1),
        )
        self.rejected(self.source, ulp)
        self.rejected(self.native, ulp)
        curved = with_curve_style(self.native)
        self.assertTrue(compare(curved, curved).equal)
        for kind, change in (
            ("CURVE_STYLE", lambda body: body.replace("0.1)", "0.100001)")),
            (
                "DRAUGHTING_PRE_DEFINED_CURVE_FONT",
                lambda body: body.replace("continuous", "dashed"),
            ),
            ("SURFACE_STYLE_USAGE", lambda body: body.replace(".BOTH.", ".POSITIVE.")),
            ("COLOUR_RGB", lambda body: re.sub(r"(?<=,)[^,]+", "0.99", body, count=1)),
        ):
            with self.subTest(kind=kind):
                self.rejected(curved, entity(curved, kind, change))
        midpoint = Q("0.5000000298023223876953125")
        self.assertEqual(_binary32_decimal15(midpoint), Q(1, 2))
        self.assertEqual(_binary32_decimal15(midpoint - Q(1, 10**60)), Q(1, 2))
        self.assertEqual(_binary32_decimal15(midpoint + Q(1, 10**60)), Q(".500000059604645"))

    def test_units_uncertainty_frame_and_provenance_have_separate_authority(self):
        changes = {
            "1000x length unit": self.native.replace(
                b"SI_UNIT(.MILLI.,.METRE.)", b"SI_UNIT($,.METRE.)"
            ),
            "huge native uncertainty": self.native.replace(
                b"LENGTH_MEASURE(1.0E-06)", b"LENGTH_MEASURE(1000.)"
            ),
            "unknown producer": self.native.replace(b"Spatial InterOp 3D", b"Unknown producer"),
            "native product name": self.native.replace(b"PRODUCT('SOLID'", b"PRODUCT('tampered'"),
            "header organization": self.native.replace(b"(' '),(' ')", b"(' '),('changed')"),
        }
        for name, mutation in changes.items():
            with self.subTest(name=name):
                self.assertNotEqual(mutation, self.native)
                self.rejected(self.native, mutation)
                if name != "native product name":
                    self.rejected(self.source, mutation)
        bad_source = self.source.replace(b"LENGTH_MEASURE(1.E-07)", b"LENGTH_MEASURE(1000.)")
        self.rejected(bad_source, self.native)
        frame = record(self.native, first_id(self.native, "AXIS2_PLACEMENT_3D"))
        frame_point = reference_ids(frame)[0]
        self.rejected(self.source, moved_point(self.native, frame_point))

    def test_planar_pcurve_is_checked_in_three_dimensions(self):
        pcurve = record(self.source, first_id(self.source, "PCURVE"))
        definition = record(self.source, reference_ids(pcurve)[1])
        line = record(self.source, reference_ids(definition)[0])
        point = reference_ids(line)[0]
        changed = moved_point(self.source, point, axis=0, amount=Q(1, 10))
        self.rejected(moved_point(changed, point, axis=1, amount=Q(1, 10)), self.native)

    def test_unit_dimensions_and_context_are_validated_before_graph_equality(self):
        changes = {
            "dimension changed": entity(
                self.native, "DIMENSIONAL_EXPONENTS", lambda body: body.replace("1.0", "0.0", 1)
            ),
            "fractional dimension": entity(
                self.native,
                "DIMENSIONAL_EXPONENTS",
                lambda body: body.replace("1.0", "1.000001", 1),
            ),
            "wrong measure dimension": self.native.replace(
                b"LENGTH_MEASURE(1.0)", b"PLANE_ANGLE_MEASURE(1.0)"
            ),
            "unknown SI prefix": self.native.replace(b".MILLI.", b".MICRO."),
            "model context is2D": self.native.replace(
                b"GEOMETRIC_REPRESENTATION_CONTEXT(3)", b"GEOMETRIC_REPRESENTATION_CONTEXT(2)"
            ),
        }
        for name, mutation in changes.items():
            with self.subTest(name=name):
                self.assertTrue(mutation != self.native)
                self.rejected(self.source, mutation)
                with self.assertRaises(PlainEDAError):
                    compare(mutation, mutation, native_profile=True)
        fake_header = self.native.replace(b"'STEP AP214'", b"'uncharacterized serializer'")
        self.rejected(self.source, fake_header)

    def test_unknown_geometry_and_extra_model_geometry_refuse_even_self_comparison(self):
        for kind in (
            "CIRCLE",
            "CYLINDRICAL_SURFACE",
            "B_SPLINE_CURVE_WITH_KNOTS",
            "MAPPED_ITEM",
            "OPEN_SHELL",
        ):
            raw = append(self.native, f"#9000={kind}('',#44,1.);")
            with self.subTest(kind=kind), self.assertRaises(PlainEDAError):
                compare(raw, raw, native_profile=True)
        # A known geometric type cannot be hidden in an unrelated metadata field.
        hidden = append(self.native, "#9000=CARTESIAN_POINT('',(1.,2.,3.));")
        hidden = entity(hidden, "PRODUCT", lambda body: body.replace("'PART-SOLID-DESC'", "#9000"))
        with self.assertRaises(PlainEDAError):
            compare(hidden, hidden, native_profile=True)

    def test_malformed_header_cannot_hide_unvalidated_values_in_self_comparison(self):
        changes = (
            (b"FILE_DESCRIPTION(('STEP AP214'),'1')", b"FILE_DESCRIPTION(('STEP AP214'))"),
            (b"FILE_DESCRIPTION(('STEP AP214'),'1')", b"FILE_DESCRIPTION(('STEP AP214'),'1',#44)"),
            (b"FILE_DESCRIPTION(('STEP AP214'),'1')", b"FILE_DESCRIPTION((#44),'1')"),
            (b"FILE_DESCRIPTION(('STEP AP214'),'1')", b"FILE_DESCRIPTION((),'1')"),
            (b"FILE_DESCRIPTION(('STEP AP214'),'1')", b"FILE_DESCRIPTION(('STEP AP214'),$)"),
            (b"(' '),(' ')", b"(#44),(' ')"),
            (b"(' '),(' ')", b"(' '),(1)"),
            (b"(' '),(' ')", b"(),(' ')"),
            (b"'Spatial InterOp 3D'", b"UNSUPPORTED_GEOMETRY(#44)"),
            (b"'Spatial InterOp 3D',' ',' '", b"'Spatial InterOp 3D',#44,' '"),
            (b"'Spatial InterOp 3D',' ',' '", b"'Spatial InterOp 3D',' ',$"),
        )
        for old, new in changes:
            malformed = self.native.replace(old, new)
            with self.subTest(change=new):
                self.assertNotEqual(malformed, self.native)
                with self.assertRaises(PlainEDAError):
                    p21.read(malformed)
                with self.assertRaises(PlainEDAError):
                    compare(malformed, malformed, native_profile=True)

    def test_parser_complete_frame_types_and_budgets_refuse_untrusted_inputs(self):
        bad_inputs = (
            self.native[:-20],
            self.native + b"trailing",
            self.native.replace(b"DATA;", b"DATA; DATA;", 1),
            self.native.replace(b"ISO-10303-21;", b"ISO-10303-22;", 1),
            self.native.replace(b"'STEP AP214'", b"'\xff'"),
            append(self.native, "#9000=CARTESIAN_POINT('',(1E9999999,0.,0.));"),
            append(self.native, "#9999999999999999999=APPLICATION_CONTEXT('x');"),
            append(self.native, "#9000=APPLICATION_CONTEXT(#999999);"),
            append(self.native, "#9000=APPLICATION_CONTEXT(#9000);"),
            append(
                self.native, "#9000=APPLICATION_CONTEXT(#9001);\n#9001=APPLICATION_CONTEXT(#9000);"
            ),
            append(self.native, "#9000=APPLICATION_CONTEXT(" + "(" * 60 + "'x'" + ")" * 60 + ");"),
            self.native.replace(b"#30=ADVANCED_FACE", b"#32=ADVANCED_FACE", 1),
            b"x" * (p21.MAX_BYTES + 1),
        )
        for index, raw in enumerate(bad_inputs):
            with self.subTest(index=index), self.assertRaises(PlainEDAError):
                p21.read(raw)
        for name, value in (
            ("MAX_TOKENS", 10),
            ("MAX_ENTITIES", 10),
            ("MAX_REFERENCES", 10),
            ("MAX_REFERENCE_DEPTH", 3),
        ):
            with (
                self.subTest(budget=name),
                patch.object(p21, name, value),
                self.assertRaises(PlainEDAError),
            ):
                p21.read(self.native)

    def test_reader_is_immutable_and_strings_do_not_change_framing(self):
        quoted = self.native.replace(b"'PART-SOLID-DESC'", b"'quoted'' DATA;ENDSEC;#123'")
        document = p21.read(quoted)
        self.assertEqual(len(document.records), len(p21.read(self.native).records))
        self.rejected(self.native, quoted)
        self.assertIsInstance(document.records, tuple)
        with self.assertRaises(FrozenInstanceError):
            document.sha256 = "changed"


if __name__ == "__main__":
    unittest.main()
