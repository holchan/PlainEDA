"""Protect repository validation and generated-reference behavior."""

import contextlib
import io
import shlex
import sys
import tomllib
import unittest
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import generate_reference
import repo
from check_site import Page
from generate_reference import generate, rendered_outputs
from jsonschema import Draft202012Validator
from repo import source_files
from validate_examples import load, schemas, semantic_errors, validate

from plaineda.cli import command_interface
from plaineda.core.workspace import initialize_workspace
from plaineda.schematic.engine import load as load_schematic
from plaineda.symbol.engine import load_collection
from tests.support import temporary_directory


def catalog_document(support: str = "") -> str:
    return (
        'schema = "plaineda/implementation-support/3"\n\n'
        "[execution.allegro]\n"
        'implementation = "partial"\n'
        'build_artwork_kinds = []\n'
        'build_domains = []\n'
        'canonical_extraction = false\n'
        'limitations = ["Host required"]\n'
        'max_host_verified = false\n'
        'native_regression_units = []\n'
        'profile = "test"\n\n'
        "[[support]]\n"
        'operation = "example"\n'
        'scope = "scope"\n'
        'profile = "profile"\n'
        'limitation = "limitation"\n'
        f"{support}"
    )


class RepositoryTests(unittest.TestCase):
    """Exercise failures that would make source examples or documentation misleading."""

    def test_complete_examples(self):
        self.assertEqual(validate(), [])

    def test_power_map_example_requires_a_checked_study(self):
        with temporary_directory() as root:
            target = root / "docs/examples/unbound.toml"
            target.parent.mkdir(parents=True)
            target.write_text('schema = "plaineda/power-map/1"\n', encoding="utf-8")
            with patch("validate_examples.ROOT", root):
                self.assertEqual(
                    validate(canonical=False),
                    [f"Power map has no checked study owner: {target.relative_to(root)}"],
                )

    def test_catalog_accepts_only_the_migrated_catalog_in_a_fresh_directory(self):
        with temporary_directory() as root:
            catalog = root / "tools/catalog/implementation.toml"
            catalog.parent.mkdir(parents=True)
            contents = (ROOT / "tools/catalog/implementation.toml").read_text(encoding="utf-8")
            catalog.write_text(contents, encoding="utf-8")
            self.assertEqual(repo.check_catalog(root), [])
            for replacement in ("", 'implementation = "invalid"\n'):
                with self.subTest(replacement=replacement):
                    catalog.write_text(
                        contents.replace('implementation = "partial"\n', replacement),
                        encoding="utf-8",
                    )
                    self.assertTrue(any(
                        "execution.allegro.implementation" in error
                        for error in repo.check_catalog(root)
                    ))

    def test_catalog_support_rows_and_nearby_refusals(self):
        feature = (
            '[[support]]\noperation = "board-class-class-spacing-owner"\n'
            'feature = "board.class-class-spacing"\n'
        )
        execution = (
            '[[support]]\noperation = "footprint-dra-build"\n'
            'scope = "Footprint"\nprofile = "Allegro"\nexecution = "allegro"\n'
        )
        contents = catalog_document(feature + execution)
        cases = (
            (contents, ()),
            ("unexpected = true\n" + contents, ("top-level",)),
            (contents.replace("board.class-class-spacing", "board.class-class-spacin"),
             ("board-class-class-spacing-owner", "board.class-class-spacin")),
            (contents.replace('execution = "allegro"', 'execution = "allegor"'),
             ("footprint-dra-build", "allegor")),
            (contents + feature, ("duplicate", "board-class-class-spacing-owner")),
            (contents.replace('feature = "board.class-class-spacing"',
                              'feature = "board.class-class-spacing"\nscope = "mixed"'),
             ("board-class-class-spacing-owner", "must declare")),
            (contents.replace('limitations = ["Host required"]', 'limitations = []'),
             ("footprint-dra-build", "limitations")),
        )
        with temporary_directory() as root:
            catalog = root / "tools/catalog/implementation.toml"
            catalog.parent.mkdir(parents=True)
            for document, expected in cases:
                with self.subTest(expected=expected):
                    catalog.write_text(document, encoding="utf-8")
                    errors = repo.check_catalog(root)
                    if not expected:
                        self.assertEqual(errors, [])
                    else:
                        self.assertTrue(errors)
                        for fragment in expected:
                            self.assertIn(fragment, "\n".join(errors))

    def test_catalog_fixture_generation_resolves_all_three_support_rows(self):
        from plaineda.board.capabilities import Feature
        from plaineda.native.allegro.board.port import PROFILE

        document = catalog_document(
            '[[support]]\noperation = "footprint-dra-build"\n'
            'scope = "Footprint scope"\nprofile = "Fixture runtime"\nexecution = "allegro"\n'
            '[[support]]\noperation = "board-class-class-spacing-owner"\n'
            'feature = "board.class-class-spacing"\n'
        )
        catalog = tomllib.loads(document)
        read = generate_reference.read
        with patch.object(generate_reference, "read", side_effect=lambda name: (
            catalog if name == "tools/catalog/implementation.toml" else read(name)
        )):
            outputs = rendered_outputs()
        page = outputs["../developer/implementation-status.adoc"]
        self.assertIn("|`example`\n|scope\n|profile\n|limitation", page)
        self.assertIn(
            "|`footprint-dra-build`\n|Footprint scope\n|Fixture runtime\n|Host required", page
        )
        self.assertIn(
            "|[[board-class-class-spacing-owner]]`board-class-class-spacing-owner`\n"
            f"|{generate_reference.cell(PROFILE.gate(Feature.CLASS_CLASS_SPACING).reason)}\n"
            f"|{generate_reference.cell(PROFILE.name)}\n|", page,
        )
        positions = [page.index(value) for value in (
            "|`example`", "|`footprint-dra-build`", "|[[board-class-class-spacing-owner]]",
        )]
        self.assertEqual(positions, sorted(positions))

    def test_operation_catalog_preserves_generated_support_and_feature_anchor(self):
        from plaineda.board.capabilities import Feature
        from plaineda.native.allegro.board.port import PROFILE

        outputs = rendered_outputs()
        support_key = "../../../../../src/plaineda/native/allegro/support.toml"
        page_key = "../developer/implementation-status.adoc"
        for key in (support_key, page_key):
            self.assertEqual(
                outputs[key], (generate_reference.PAGES / key).read_text(encoding="utf-8")
            )
        page = outputs[page_key]
        self.assertIn(
            "|[[board-class-class-spacing-owner]]`board-class-class-spacing-owner`\n"
            f"|{generate_reference.cell(PROFILE.gate(Feature.CLASS_CLASS_SPACING).reason)}\n"
            f"|{generate_reference.cell(PROFILE.name)}\n|", page,
        )
        read = generate_reference.read
        catalog = read("tools/catalog/implementation.toml")
        catalog["execution"]["allegro"]["implementation"] = "available"
        with patch.object(generate_reference, "read", side_effect=lambda name: (
            catalog if name == "tools/catalog/implementation.toml" else read(name)
        )):
            changed = rendered_outputs()
        expected = tomllib.loads(outputs[support_key])
        expected["implementation"] = "available"
        self.assertEqual(tomllib.loads(changed[support_key]), expected)
        self.assertEqual(changed[page_key], page)

    def test_result_help_is_retained_and_generated_verbatim(self):
        interface = command_interface()
        commands = [parser for parser in interface.commands if parser.prog == "plaineda result"]
        self.assertEqual(len(commands), 1)
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream), self.assertRaises(SystemExit) as exit:
            interface.root.parse_args(["result", "--help"])
        self.assertEqual(exit.exception.code, 0)
        help_text = stream.getvalue()
        self.assertEqual(help_text, commands[0].format_help())
        for option in ("--at", "--json", "--workspace", "--library"):
            self.assertIn(option, help_text)
        self.assertNotIn("--at-hz", help_text)
        reference = rendered_outputs()["cli.adoc"]
        section = reference.split("\n== result\n", 1)[1].split("\n== ", 1)[0]
        self.assertEqual(section.strip(), f"[source,text]\n----\n{help_text.rstrip()}\n----")
        self.assertEqual(reference.count("\n== result\n"), 1)
        self.assertIn("result", interface.root.format_help())

    def test_result_common_flags_and_hidden_frequency_alias_parse(self):
        parser = command_interface().root
        flags = ["--json", "--workspace", "workspace path", "--library", "parts=library path"]
        query = ["result", "saved network.s2p", "S21", "--at", "1 GHz"]
        for arguments in (flags + query, query + flags):
            with self.subTest(arguments=arguments):
                args = parser.parse_args(arguments)
                self.assertTrue(args.json)
                self.assertEqual(args.workspace, Path("workspace path"))
                self.assertEqual(args.library, ["parts=library path"])
                self.assertEqual(args.report, Path("saved network.s2p"))
                self.assertEqual(args.quantity, "S21")
                self.assertEqual(args.at, "1 GHz")
                self.assertIsNone(args.at_hz)
        args = parser.parse_args(["result", "network.s2p", "S21", "--at-hz", "1e9"])
        self.assertEqual(args.at_hz, "1e9")
        self.assertIsNone(args.at)

    def test_documented_invocations_use_the_actual_parser(self):
        parser = command_interface().root
        count = 0
        paths = [ROOT / "README.adoc", *(ROOT / "docs/modules/ROOT/pages").rglob("*.adoc")]
        for path in paths:
            for line in path.read_text(encoding="utf-8").splitlines():
                command = line.strip()
                if command.startswith("python plaineda.py "):
                    command = command.removeprefix("python plaineda.py ")
                elif command.startswith("plaineda "):
                    command = command.removeprefix("plaineda ")
                else:
                    continue
                count += 1
                with (
                    self.subTest(file=path.relative_to(ROOT), command=command),
                    contextlib.redirect_stderr(io.StringIO()),
                ):
                    parser.parse_args(shlex.split(command))
        self.assertGreater(count, 30)

    def test_capture_examples_resolve_declared_children_and_standalone_page(self):
        collection = load_collection(ROOT / "docs/examples/symbol/collection.toml")
        self.assertEqual(tuple(value.name for value in collection.value.symbols), ("BlankSymbol",))
        self.assertEqual(len(collection.snapshot.inputs), 2)
        schematic = load_schematic(ROOT / "docs/examples/schematic/blank/schematic.toml")
        self.assertEqual(len(schematic.snapshot.inputs), 1)
        page = load_schematic(ROOT / "docs/examples/schematic/page.toml")
        self.assertEqual(page.value.pages, schematic.value.pages)
        self.assertEqual(len(page.snapshot.inputs), 1)

    def test_absolute_source_is_not_rejected_as_a_repository_path(self):
        self.assertEqual(semantic_errors({"compose": [{"source": "C:/shared/source.toml"}]}), [])

    def test_generated_reference_has_no_drift(self):
        self.assertEqual(generate(check_only=True), [])

    def test_shared_type_references_do_not_emit_invalid_asciidoc_anchors(self):
        generated = rendered_outputs()["source-format.adoc"]
        self.assertNotIn("[[type-plaineda/", generated)
        self.assertNotIn("<<type-plaineda/", generated)
        self.assertTrue("Schema: `plaineda/footprint/1`." in generated)

    def test_reference_generation_is_deterministic(self):
        self.assertEqual(rendered_outputs(), rendered_outputs())

    def test_engine_build_sources_are_not_generated_output(self):
        with temporary_directory() as root:
            source = root / "src/plaineda/footprint/build/engine.py"
            generated = root / "build/output.toml"
            user = root / "workspace/project/user.toml"
            authored = root / "docs/examples/fixture.json"
            for path in (source, generated, user, authored):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("{}" if path == authored else "", encoding="utf-8")
            workspace, created = initialize_workspace(root / "included" / "bench")
            self.assertTrue(created)
            invalid = workspace.root / workspace.paths.design / "invalid.json"
            invalid.write_text("{", encoding="utf-8")
            with patch.object(repo, "ROOT", root):
                self.assertEqual(source_files(), [authored, source])

    def test_unknown_manifest_field_is_rejected(self):
        data = load(ROOT / "docs/examples/footprint/blank/footprint.toml")
        data["source_dra"] = "hidden.dra"
        validator = Draft202012Validator(schemas()[data["schema"]])
        self.assertTrue(list(validator.iter_errors(data)))

    def test_two_composition_actions_are_rejected(self):
        data = {
            "schema": "plaineda/composition/1",
            "domain": "parameters",
            "compose": [
                {"source": "", "set": {"display.highlight_color": 2}},
            ],
        }
        validator = Draft202012Validator(schemas()[data["schema"]])
        self.assertTrue(list(validator.iter_errors(data)))

    def test_explicit_false_is_not_a_missing_parameter(self):
        data = {"compose": [{"set": {"display.enabled": False}}]}
        self.assertEqual(semantic_errors(data), [])
        self.assertIs(data["compose"][0]["set"]["display.enabled"], False)

    def test_false_native_boolean_property_is_rejected(self):
        data = {
            "schema": "plaineda/footprint-properties/1",
            "definitions": [
                {
                    "name": "FIXED",
                    "data_type": "BOOLEAN",
                    "objects": ["designs"],
                    "hidden": False,
                }
            ],
            "assignments": [{"target": "design", "property": "FIXED", "value": False}],
        }
        self.assertTrue(semantic_errors(data))

    def test_reversed_extents_are_rejected(self):
        data = {"extents": {"min_x": 2, "max_x": 1, "min_y": 0, "max_y": 1}}
        self.assertTrue(semantic_errors(data))

    def test_duplicate_entity_id_is_rejected(self):
        self.assertTrue(semantic_errors({"pins": [{"id": "pin:1"}, {"id": "pin:1"}]}))

    def test_decimal_examples_are_exact(self):
        data = load(ROOT / "docs/examples/footprint/smd-pair/footprint.sources/pins.toml")
        self.assertEqual(data["pins"][0]["x"], Decimal("-0.95"))
        self.assertIsInstance(data["pins"][0]["x"], Decimal)

    def test_required_pin_number_is_not_optional(self):
        data = deepcopy(load(ROOT / "docs/examples/footprint/smd-pair/footprint.sources/pins.toml"))
        del data["pins"][0]["number"]
        validator = Draft202012Validator(schemas()[data["schema"]])
        self.assertTrue(list(validator.iter_errors(data)))

    def test_circle_recipe_requires_diameter(self):
        data = deepcopy(
            load(
                ROOT
                / "docs/examples/footprint/smd-pair/footprint.sources/padstacks/SMD_1_0x1_2.toml"
            )
        )
        data["pads"][0]["shape"] = "CIRCLE"
        validator = Draft202012Validator(schemas()[data["schema"]])
        self.assertTrue(list(validator.iter_errors(data)))

    def test_pad_recipe_rejects_dimensions_from_another_variant(self):
        data = deepcopy(
            load(
                ROOT
                / "docs/examples/footprint/smd-pair/footprint.sources/padstacks/SMD_1_0x1_2.toml"
            )
        )
        data["pads"][0].update(shape="CIRCLE", diameter=Decimal("1.0"))
        validator = Draft202012Validator(schemas()[data["schema"]])
        self.assertTrue(list(validator.iter_errors(data)))

    def test_no_drill_rejects_hidden_drill_parameters(self):
        data = deepcopy(
            load(
                ROOT
                / "docs/examples/footprint/smd-pair/footprint.sources/padstacks/SMD_1_0x1_2.toml"
            )
        )
        data["drill"]["diameter"] = Decimal("0.5")
        validator = Draft202012Validator(schemas()[data["schema"]])
        self.assertTrue(list(validator.iter_errors(data)))

    def test_integer_property_rejects_boolean(self):
        data = {
            "schema": "plaineda/footprint-properties/1",
            "definitions": [
                {
                    "name": "COUNT",
                    "data_type": "INTEGER",
                    "objects": ["designs"],
                    "hidden": False,
                }
            ],
            "assignments": [{"target": "design", "property": "COUNT", "value": True}],
        }
        self.assertTrue(semantic_errors(data))

    def test_property_value_respects_its_range(self):
        data = {
            "schema": "plaineda/footprint-properties/1",
            "definitions": [
                {
                    "name": "COUNT",
                    "data_type": "INTEGER",
                    "objects": ["designs"],
                    "hidden": False,
                    "maximum": 5,
                }
            ],
            "assignments": [{"target": "design", "property": "COUNT", "value": 6}],
        }
        self.assertTrue(semantic_errors(data))

    def test_html_check_finds_duplicate_anchors(self):
        page = Page()
        page.feed('<h1>Title</h1><h2 id="same">One</h2><h2 id="same">Two</h2>')
        self.assertEqual(page.duplicates, {"same"})

    def test_html_check_collects_redirects_and_assets(self):
        page = Page()
        page.feed('<meta http-equiv="refresh" content="0;url=page.html">')
        page.feed('<link rel="stylesheet" href="site.css"><script src="site.js"></script>')
        self.assertEqual(page.links, ["page.html", "site.css", "site.js"])


if __name__ == "__main__":
    unittest.main()
