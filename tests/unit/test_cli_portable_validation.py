"""Generic and domain validation share portability policy and source evidence."""

import io
import json
import shutil
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from plaineda.cli import main
from plaineda.core.document import dumps
from plaineda.core.library import Entry, Index
from tests.support import temporary_directory

EXAMPLES = Path(__file__).resolve().parents[2] / "docs/examples"
SOURCES = (
    ("footprint", "blank"),
    ("symbol", "dual-amplifier"),
    ("schematic", "two-channels"),
    ("board", "blank"),
)


def validate(domain, source, *, portable=False, library=None):
    arguments = [*([domain] if domain else []), "validate", str(source), "--json"]
    if portable:
        arguments.append("--portable")
    if library is not None:
        arguments.extend(("--library", f"parts={library}"))
    output, errors = io.StringIO(), io.StringIO()
    with redirect_stdout(output), redirect_stderr(errors):
        status = main(arguments)
    return status, json.loads(output.getvalue())


class PortableValidationTests(unittest.TestCase):
    def assert_valid_pair(self, domain, source, *, portable=False, library=None):
        generic_status, generic = validate("", source, portable=portable, library=library)
        domain_status, qualified = validate(domain, source, portable=portable, library=library)
        self.assertEqual(generic_status, 0, generic)
        self.assertEqual(domain_status, 0, qualified)
        self.assertTrue(generic["valid"])
        self.assertTrue(generic["inputs"])
        self.assertTrue(generic["snapshot_digest"])
        self.assertTrue(generic["semantic_digest"])
        self.assertEqual(generic, qualified)
        return generic

    def test_shipped_examples_match_with_absolute_root_paths(self):
        for domain, example in SOURCES:
            with self.subTest(domain=domain):
                manifest = (EXAMPLES / domain / example / f"{domain}.toml").resolve()
                self.assertTrue(manifest.is_absolute())
                ordinary = self.assert_valid_pair(domain, manifest)
                portable = self.assert_valid_pair(domain, manifest, portable=True)
                self.assertEqual(ordinary, portable)

    def test_absolute_shared_refs_refuse_and_relative_refs_restore_success(self):
        declarations = (
            (
                "footprint",
                "blank",
                'design = "footprint.sources/design.toml"',
                "footprint.sources/design.toml",
                'design = {{ ref = "{locator}" }}',
            ),
            (
                "symbol",
                "dual-amplifier",
                'file = "symbol.sources/units/A.toml"',
                "symbol.sources/units/A.toml",
                'ref = "{locator}"',
            ),
            (
                "schematic",
                "two-channels",
                'file = "schematic.sources/pages/Top.toml"',
                "schematic.sources/pages/Top.toml",
                'ref = "{locator}"',
            ),
        )
        with temporary_directory() as root:
            for domain, example, original, child, replacement in declarations:
                with self.subTest(domain=domain):
                    destination = root / domain
                    shutil.copytree(EXAMPLES / domain / example, destination)
                    manifest = destination / f"{domain}.toml"
                    authored = manifest.read_text(encoding="utf-8")
                    self.assertEqual(authored.count(original), 1)
                    absolute = (destination / child).resolve().as_posix()
                    manifest.write_text(
                        authored.replace(original, replacement.format(locator=absolute)),
                        encoding="utf-8",
                    )
                    ordinary = self.assert_valid_pair(domain, manifest)
                    diagnostics = []
                    for spelling in ("", domain):
                        status, diagnostic = validate(spelling, manifest, portable=True)
                        self.assertEqual(status, 1, diagnostic)
                        self.assertEqual(diagnostic["error"], "NONPORTABLE_REFERENCE")
                        self.assertTrue(diagnostic["location"])
                        diagnostics.append(diagnostic)
                    self.assertEqual(diagnostics[0], diagnostics[1])
                    self.assertEqual(diagnostics[0]["location"], absolute)
                    manifest.write_text(
                        authored.replace(original, replacement.format(locator=child)),
                        encoding="utf-8",
                    )
                    relative = self.assert_valid_pair(domain, manifest, portable=True)
                    self.assertEqual(ordinary["semantic_digest"], relative["semantic_digest"])

    def test_library_selector_retains_the_index_in_both_snapshots(self):
        with temporary_directory() as root:
            shutil.copytree(EXAMPLES / "footprint/blank", root / "package")
            index = root / "plaineda-library.toml"
            index.write_text(
                dumps(Index((Entry("footprint:blank", "package/footprint.toml"),)).document()),
                encoding="utf-8",
            )
            ordinary = self.assert_valid_pair("footprint", "footprint@parts:blank", library=root)
            portable = self.assert_valid_pair(
                "footprint", "footprint@parts:blank", portable=True, library=root
            )
            self.assertEqual(ordinary, portable)
            paths = {item["path"] for item in portable["inputs"]}
            self.assertIn(str(index.resolve()), paths)
            self.assertIn(str((root / "package/footprint.toml").resolve()), paths)

    def test_domain_filter_is_retained(self):
        symbol = EXAMPLES / "symbol/dual-amplifier/symbol.toml"
        for portable in (False, True):
            with self.subTest(portable=portable):
                status, diagnostic = validate("footprint", symbol, portable=portable)
                self.assertEqual(status, 1, diagnostic)
                self.assertEqual(diagnostic["error"], "SOURCE_DOMAIN_MISMATCH")

    def test_each_validation_help_describes_portability(self):
        for domain in ("", "footprint", "symbol", "schematic", "board"):
            with self.subTest(domain=domain):
                output = io.StringIO()
                with redirect_stdout(output), self.assertRaises(SystemExit) as caught:
                    main([*([domain] if domain else []), "validate", "--help"])
                self.assertEqual(caught.exception.code, 0)
                self.assertIn("--portable", output.getvalue())
                self.assertIn("Reject absolute source references", output.getvalue())
