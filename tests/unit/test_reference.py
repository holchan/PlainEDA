"""Blanks are usable independent sources and share the actual creation defaults."""

import contextlib
import io
import json
import unittest

from plaineda.cli import main
from plaineda.core.document import dumps, loads
from plaineda.core.values import Units
from plaineda.footprint.artwork import Artwork, artwork_data
from tests.support import temporary_directory


class ReferenceTests(unittest.TestCase):
    def test_footprint_blank_reference_omits_legacy_empty_source(self):
        from plaineda.footprint.package import DOMAINS
        from plaineda.footprint.schema import validate

        for section in DOMAINS:
            with self.subTest(section=section):
                status, result = self.invoke("reference", "footprint", "--blank", section)
                self.assertEqual(status, 0, result)
                document = loads(result)
                self.assertIsNone(document.get("source"))
                validate(document)

    def invoke(self, *arguments):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = main(list(arguments))
        return status, output.getvalue()

    def test_capture_blanks_validate_without_workspace_and_match_creation_defaults(self):
        with temporary_directory() as root:
            for domain, sections in (
                ("symbol", ("symbol", "unit")),
                ("schematic", ("schematic", "page")),
            ):
                for section in sections:
                    with self.subTest(section=section):
                        status, source = self.invoke("reference", domain, "--blank", section)
                        self.assertEqual(status, 0, source)
                        self.assertLess(len(source.splitlines()), 17)
                        blank = root / (section + ".toml")
                        blank.write_text(source, encoding="utf-8")
                        status, result = self.invoke("validate", str(blank), "--json")
                        self.assertEqual(status, 0, result)
                        self.assertTrue(json.loads(result)["valid"])
                        status, machine = self.invoke(
                            "reference", domain, "--blank", section, "--json"
                        )
                        self.assertEqual(status, 0, machine)
                        self.assertEqual(json.loads(machine)["schema"], loads(source).get("schema"))
                        if section != domain:
                            continue
                        created = root / (domain + "-created.toml")
                        status, result = self.invoke(
                            domain,
                            "new",
                            domain.capitalize(),
                            "--id",
                            domain,
                            "--output",
                            str(created),
                            "--json",
                        )
                        self.assertEqual(status, 0, result)
                        status, result = self.invoke("diff", str(blank), str(created), "--json")
                        self.assertEqual(status, 0, result)
                        self.assertTrue(json.loads(result)["equivalent"])

    def test_unit_build_explains_its_required_owner_without_launching_native(self):
        with temporary_directory() as root:
            status, source = self.invoke("reference", "symbol", "--blank", "unit")
            self.assertEqual(status, 0, source)
            path = root / "unit.toml"
            path.write_text(source, encoding="utf-8")
            status, result = self.invoke(
                "build", str(path), "--output", str(root / "wrong.olb"), "--json"
            )
            self.assertEqual(status, 1, result)
            self.assertEqual(json.loads(result)["error"], "OPERATION_UNSUPPORTED")
            self.assertIn("Symbol", json.loads(result)["remedy"])
            self.assertFalse((root / "wrong.olb").exists())

    def test_geometry_build_explains_its_layer_owner_without_launching_native(self):
        with temporary_directory() as root:
            path = root / "artwork.toml"
            path.write_text(
                dumps(artwork_data(Artwork("artwork", Units("mm", 4), ()))), encoding="utf-8"
            )
            status, result = self.invoke(
                "build", str(path), "--output", str(root / "wrong.dra"), "--json"
            )
            self.assertEqual(status, 1, result)
            self.assertEqual(json.loads(result)["error"], "OPERATION_UNSUPPORTED")
            self.assertIn("Footprint", json.loads(result)["remedy"])
            self.assertFalse((root / "wrong.dra").exists())

    def test_reference_reports_available_sections_and_rejects_wrong_domain(self):
        for domain, sections in (
            ("symbol", ["symbol", "unit"]),
            ("schematic", ["schematic", "page"]),
        ):
            status, result = self.invoke("reference", domain, "--json")
            self.assertEqual(status, 0, result)
            self.assertEqual(json.loads(result)["sections"], sections)
            self.assertFalse(json.loads(result)["schema_export"])
            status, result = self.invoke("reference", domain, "--blank", "design", "--json")
            self.assertEqual(status, 1, result)
            self.assertEqual(json.loads(result)["error"], "UNKNOWN_SECTION")
            status, result = self.invoke("reference", domain, "--schema", domain, "--json")
            self.assertEqual(status, 0, result)
            self.assertEqual(json.loads(result)["format"], "plaineda/source-reference/1")
