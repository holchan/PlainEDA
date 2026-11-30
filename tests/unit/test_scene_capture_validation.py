"""Public Scene and Capture defaults refuse invalid authored state before projection."""

import hashlib
import shutil
import sys
import unittest
import xml.etree.ElementTree as ET
from decimal import getcontext
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.application import capture_bindings
from plaineda.capture.defaults import effective
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, loads, sequence, table
from plaineda.native.capture.symbols import read_defaults, write_defaults
from plaineda.schematic.engine import load as load_schematic
from plaineda.schematic.engine import load_page
from plaineda.schematic.engine import write_source as write_schematic
from plaineda.symbol.engine import load as load_symbol
from plaineda.symbol.engine import load_collection, semantic_state, write_collection
from plaineda.symbol.model import Font, Library, font_from_data

SCHEMATIC = """schema = "plaineda/schematic/1"
id = "demo"
name = "Demo"
"""
PAGE = """[[pages]]
schema = "plaineda/schematic-page/1"
id = "main"
name = "Main"
"""
COLLECTION = """schema = "plaineda/collection/1"
domain = "symbol"
symbols = []
"""
VALID_DEFAULTS = """[defaults]
drawn_primitive = false
placed_primitive = true
[defaults.page]
PinToPin = 0
BorderDisplayed = 0
[[defaults.fonts]]
index = 0
style = { italic = true }
[[defaults.fonts]]
index = 23
style = {}
[[defaults.field_mappings]]
index = 1
value = ""
[[defaults.field_mappings]]
index = 8
value = "Part Reference"
"""


class SceneCaptureValidationTests(unittest.TestCase):
    def setUp(self):
        getcontext().clear_flags()

    def test_public_loaders_reject_literal_invalid_defaults_at_owner_and_field(self):
        cases = (
            ("[defaults.page]\nMadeUp = 1", "UNKNOWN_AUTHORED_FIELD", "page", "MadeUp"),
            ('[defaults.page]\nPinToPin = "wide"', "EXPECTED_INTEGER", "page.PinToPin", ""),
            (
                '[defaults]\ndrawn_primitive = "false"',
                "EXPECTED_BOOLEAN",
                "drawn_primitive",
                "",
            ),
            ("[defaults]\nplaced_primitive = 1", "EXPECTED_BOOLEAN", "placed_primitive", ""),
            (
                "[[defaults.field_mappings]]\nindex = 1\nvalue = 123",
                "EXPECTED_TEXT",
                "field_mappings[0].value",
                "",
            ),
            (
                "[[defaults.fonts]]\nindex = 0\nstyle = { review_typo = true }",
                "UNKNOWN_AUTHORED_FIELD",
                "fonts[0].style",
                "review_typo",
            ),
            (
                "[[defaults.fonts]]\nindex = 23\nstyle = { height = true }",
                "EXPECTED_INTEGER",
                "fonts[0].style",
                "",
            ),
            (
                '[[defaults.fonts]]\nindex = 0\nstyle = { italic = "false" }',
                "EXPECTED_BOOLEAN",
                "fonts[0].style",
                "",
            ),
            (
                "[defaults.page]\npin_spacing = 100",
                "UNKNOWN_AUTHORED_FIELD",
                "page",
                "pin_spacing",
            ),
        )
        with TemporaryDirectory() as directory:
            path = Path(directory) / "source.toml"
            for domain, prefix, suffix, loader in (
                ("schematic", SCHEMATIC, PAGE, load_schematic),
                ("symbol", COLLECTION, "", load_collection),
            ):
                for settings, code, location, message in cases:
                    with self.subTest(domain=domain, settings=settings):
                        path.write_text(prefix + settings + "\n" + suffix, encoding="utf-8")
                        before = path.read_bytes()
                        with self.assertRaises(PlainEDAError) as caught:
                            loader(path)
                        diagnostic = caught.exception.diagnostic
                        self.assertEqual(diagnostic.code, code)
                        self.assertEqual(
                            diagnostic.location, f"{path.resolve()}: {domain}.defaults.{location}"
                        )
                        self.assertIn(message, diagnostic.message)
                        self.assertEqual(path.read_bytes(), before)

    def test_each_scene_is_checked_before_projection(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "schematic.toml"
            for index in (0, 1):
                scenes = ['[[scenes]]\nname = "main"\npages = ["main"]'] * 2
                scenes[index] = '[[scenes]]\nname = "child"\npages = []\nreview_typo = true'
                path.write_text(SCHEMATIC + PAGE + "\n".join(scenes), encoding="utf-8")
                with self.subTest(index=index), self.assertRaises(PlainEDAError) as caught:
                    load_schematic(path)
                self.assertEqual(caught.exception.diagnostic.code, "UNKNOWN_AUTHORED_FIELD")
                self.assertEqual(
                    caught.exception.diagnostic.location, f"{path.resolve()}: scenes[{index}]"
                )
                self.assertIn("review_typo", caught.exception.diagnostic.message)

    def test_invalid_scene_page_identifies_its_authored_index(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "schematic.toml"
            path.write_text(
                SCHEMATIC + PAGE + '[[scenes]]\nname = "main"\npages = ["main", 42]\n',
                encoding="utf-8",
            )
            with self.assertRaises(PlainEDAError) as caught:
                load_schematic(path)
            self.assertEqual(caught.exception.diagnostic.code, "EXPECTED_TEXT")
            self.assertEqual(
                caught.exception.diagnostic.location, f"{path.resolve()}: scenes[0].pages[1]"
            )

    def test_shared_default_consumers_refuse_invalid_values_before_xml_mutation(self):
        cases = (
            "[defaults.page]\nMadeUp = 1",
            '[defaults.page]\nPinToPin = "wide"',
            '[defaults]\ndrawn_primitive = "false"',
            "[[defaults.field_mappings]]\nindex = 8\nvalue = 0",
            "[[defaults.fonts]]\nindex = 23\nstyle = { review_typo = true }",
        )
        for settings in cases:
            defaults = table(loads(settings).require("defaults"))
            with self.subTest(settings=settings), self.assertRaises(PlainEDAError):
                semantic_state(
                    Library((), defaults), projection=capture_bindings().symbol_projection
                )
            for domain in ("symbol", "schematic"):
                with self.subTest(domain=domain, settings=settings):
                    root = ET.Element("Root")
                    with self.assertRaises(PlainEDAError):
                        write_defaults(root, defaults, domain)
                    self.assertEqual(list(root), [])

    def test_all_collection_page_fields_require_integers_including_boolean_refusal(self):
        keys = (
            "ANSIGridRefs",
            "BorderDisplayed",
            "BorderPrinted",
            "GridRefDisplayed",
            "GridRefPrinted",
            "HorizontalLabelCount",
            "HorizontalLabelIsAscending",
            "HorizontalLabelIsChar",
            "HorizontalLabelWidth",
            "IsMetric",
            "PinToPin",
            "TitleBlockDisplayed",
            "TitleBlockPrinted",
            "VerticalLabelCount",
            "VerticalLabelIsAscending",
            "VerticalLabelIsChar",
            "VerticalLabelWidth",
        )
        with TemporaryDirectory() as directory:
            path = Path(directory) / "source.toml"
            for domain, prefix, suffix, loader in (
                ("schematic", SCHEMATIC, PAGE, load_schematic),
                ("symbol", COLLECTION, "", load_collection),
            ):
                for key in keys:
                    for value in ('"wide"', "true", "0.0"):
                        with self.subTest(domain=domain, key=key, value=value):
                            path.write_text(
                                prefix + f"[defaults.page]\n{key} = {value}\n" + suffix,
                                encoding="utf-8",
                            )
                            with self.assertRaises(PlainEDAError) as caught:
                                loader(path)
                            self.assertEqual(caught.exception.diagnostic.code, "EXPECTED_INTEGER")
                            self.assertEqual(
                                caught.exception.diagnostic.location,
                                f"{path.resolve()}: {domain}.defaults.page.{key}",
                            )
                    path.write_text(
                        prefix + f"[defaults.page]\n{key} = 0\n" + suffix, encoding="utf-8"
                    )
                    self.assertEqual(table(loader(path).value.defaults.require("page")).get(key), 0)

    def test_omitted_and_explicit_booleans_and_partial_fonts_keep_existing_semantics(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "source.toml"
            for domain, prefix, suffix, loader in (
                ("schematic", SCHEMATIC, PAGE, load_schematic),
                ("symbol", COLLECTION, "", load_collection),
            ):
                path.write_text(prefix + suffix, encoding="utf-8")
                observed = loader(path)
                self.assertEqual(observed.value.defaults, Table())
                self.assertEqual(
                    effective(observed.value.defaults, domain).get("drawn_primitive"), False
                )
                self.assertEqual(
                    effective(observed.value.defaults, domain).get("placed_primitive"),
                    domain == "schematic",
                )
                for drawn in ("true", "false"):
                    for placed in ("true", "false"):
                        path.write_text(
                            prefix + f"[defaults]\ndrawn_primitive = {drawn}\n"
                            f"placed_primitive = {placed}\n" + suffix,
                            encoding="utf-8",
                        )
                        observed = loader(path)
                        self.assertEqual(
                            observed.value.defaults.get("drawn_primitive"), drawn == "true"
                        )
                        self.assertEqual(
                            observed.value.defaults.get("placed_primitive"), placed == "true"
                        )
                path.write_text(prefix + VALID_DEFAULTS + suffix, encoding="utf-8")
                defaults = loader(path).value.defaults
                self.assertEqual(defaults, table(loads(VALID_DEFAULTS).require("defaults")))
                styles = sequence(defaults.require("fonts"))
                self.assertEqual(
                    font_from_data(table(table(styles[0]).require("style"))), Font(italic=True)
                )
                self.assertEqual(font_from_data(table(table(styles[1]).require("style"))), Font())
                root = ET.Element("Root")
                write_defaults(root, defaults, domain)
                node = root.find("DefaultValues")
                if node is None:
                    self.fail("Missing DefaultValues")
                fonts = node.findall("DefaultFont/Defn")
                self.assertEqual([int(node.attrib["index"]) for node in fonts], list(range(24)))
                self.assertEqual(fonts[0].attrib["height"], "-10")
                self.assertEqual(fonts[23].attrib["height"], "-10")
                self.assertEqual(fonts[1].attrib["height"], "8")
                observed = effective(read_defaults(node, domain), domain)
                observed_fonts = sequence(observed.require("fonts"))
                self.assertEqual(
                    font_from_data(table(table(observed_fonts[0]).require("style"))),
                    Font(italic=True),
                )
                self.assertEqual(
                    font_from_data(table(table(observed_fonts[23]).require("style"))), Font()
                )
                self.assertEqual(table(observed.require("page")).get("PinToPin"), 0)

    def test_page_settings_vocabulary_stays_distinct_for_standalone_and_schematic(self):
        settings = 'settings = { pin_spacing = 0, paper_size = "", font = { italic = true } }\n'
        with TemporaryDirectory() as directory:
            path = Path(directory) / "source.toml"
            for standalone in (False, True):
                content = PAGE.removeprefix("[[pages]]\n") if standalone else SCHEMATIC + PAGE
                path.write_text(content + settings, encoding="utf-8")
                observed = (
                    load_page(path).value if standalone else load_schematic(path).value.pages[0]
                )
                self.assertEqual(observed.settings, table(loads(settings).require("settings")))
                for invalid in ("PinToPin = 0", "MadeUp = 1"):
                    path.write_text(content + f"settings = {{ {invalid} }}\n", encoding="utf-8")
                    with self.assertRaises(PlainEDAError) as caught:
                        (load_page if standalone else load_schematic)(path)
                    self.assertEqual(caught.exception.diagnostic.code, "UNKNOWN_AUTHORED_FIELD")

    def test_source_only_relocation_fixed_point_and_input_digests(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for domain, prefix, suffix, loader, writer in (
                ("schematic", SCHEMATIC, PAGE, load_schematic, write_schematic),
                ("symbol", COLLECTION, "", load_collection, write_collection),
            ):
                for larger in (False, True):
                    with self.subTest(domain=domain, larger=larger):
                        source = root / f"{domain}-{larger}.toml"
                        children = suffix
                        if larger and domain == "schematic":
                            children += PAGE.replace('"main"', '"second"').replace(
                                '"Main"', '"Second"'
                            )
                        elif larger:
                            children = """[[symbols]]
schema = "plaineda/symbol/1"
id = "R"
name = "R"
[[symbols.units]]
schema = "plaineda/symbol-unit/1"
id = "main"
"""
                        header = prefix.replace("symbols = []\n", "") if larger else prefix
                        source.write_text(header + VALID_DEFAULTS + children, encoding="utf-8")
                        before = hashlib.sha256(source.read_bytes()).hexdigest()
                        original = loader(source)
                        output = root / f"{domain}-{larger}-first" / "source.toml"
                        writer(original.value, output)
                        canonical = loader(output)
                        files = {
                            p.relative_to(output.parent): p.read_bytes()
                            for p in output.parent.rglob("*")
                            if p.is_file()
                        }
                        relocated = root / f"{domain}-{larger}-relocated"
                        shutil.copytree(output.parent, relocated)
                        rebuilt = loader(relocated / output.name)
                        self.assertEqual(rebuilt.semantic_digest, canonical.semantic_digest)
                        self.assertEqual(rebuilt.value, original.value)
                        self.assertEqual(
                            sorted(item.digest for item in rebuilt.snapshot.inputs),
                            sorted(item.digest for item in canonical.snapshot.inputs),
                        )
                        writer(rebuilt.value, relocated / output.name)
                        self.assertEqual(
                            {
                                p.relative_to(relocated): p.read_bytes()
                                for p in relocated.rglob("*")
                                if p.is_file()
                            },
                            files,
                        )
                        original.snapshot.verify()
                        canonical.snapshot.verify()
                        rebuilt.snapshot.verify()
                        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), before)

    def test_standalone_symbol_remains_valid_without_collection_defaults(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "symbol.toml"
            path.write_text(
                'schema = "plaineda/symbol/1"\nid = "R"\nname = "R"\n'
                '[[units]]\nschema = "plaineda/symbol-unit/1"\nid = "main"\n',
                encoding="utf-8",
            )
            self.assertEqual(load_symbol(path).value, load_collection(path).value.symbols[0])


if __name__ == "__main__":
    unittest.main()
