"""Logical pin selections follow one repeated channel through annotation changes."""

import json
import shutil
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from plaineda import application
from plaineda.analysis import occurrence
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import table
from plaineda.core.resolution import Resolver
from plaineda.core.source_graph import SourceGraph
from tests.support import temporary_directory

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/analysis/occurrence-contact"


def load(path):
    return application.registry().load(path, application.Context(Resolver(())), portable=True)


def edit(path, before, after):
    source = path.read_text(encoding="utf-8")
    if before not in source:
        raise ValueError(before)
    path.write_text(source.replace(before, after), encoding="utf-8")


def assert_signed_mapping_origins(test, study, source, expected_contacts):
    value = load(study)
    sink = table(value.display.require("sink"))
    registry = application.registry()
    for side, index, contact in (
        ("positive", 0, expected_contacts[0]),
        ("negative", 1, expected_contacts[1]),
    ):
        test.assertEqual(table(sink.require(side)).require("contact"), contact)
        origins = registry.explain(value, ("sink", side))
        test.assertTrue(
            any(
                origin.source == str(source)
                and origin.field[-3:] == ("mappings[index=0]", f"numbers[index={index}]", "number")
                for origin in origins
            ),
            f"{side} does not identify its authored Symbol mapping number: {origins!r}",
        )
    return value


def swap_instance_numbers(root, source):
    edit(
        source,
        'numbers = [{ position = 0, number = "1" }, { position = 1, number = "2" }]',
        'numbers = [{ position = 0, number = "2" }, { position = 1, number = "1" }]',
    )
    board = root / "assembly/board.toml"
    for refdes in ("R101", "R201"):
        edit(board, f'"{refdes}.1"', f'"{refdes}.swap"')
        edit(board, f'"{refdes}.2"', f'"{refdes}.1"')
        edit(board, f'"{refdes}.swap"', f'"{refdes}.2"')


class OccurrenceContactTests(unittest.TestCase):
    def test_project_requires_effective_footprint_for_project_and_analysis(self):
        with temporary_directory() as root:
            shutil.copytree(FIXTURE, root, dirs_exist_ok=True)
            assembly = root / "assembly"
            schematic = assembly / "schematic.toml"
            edit(assembly / "resistor.toml", 'footprint = "r0402"\n', "")

            # Standalone Schematic validation remains independent of Project agreement.
            application.registry().load(
                schematic, application.Context(Resolver(())), portable=True
            )

            project = assembly / "project.toml"
            study = root / "study.toml"
            for selected in (project, study):
                with self.subTest(selected=selected), self.assertRaises(PlainEDAError) as caught:
                    if selected == project:
                        application.validate_project(
                            project, application.Context(Resolver(())), portable=True
                        )
                    else:
                        load(study)
                self.assertEqual(
                    caught.exception.diagnostic.code, "PROJECT_FOOTPRINT_REQUIRED"
                )
                self.assertIn("Board placement uses 'r0402'", caught.exception.diagnostic.message)

            edit(
                assembly / "resistor.toml",
                'schema = "plaineda/symbol/1"\n',
                'schema = "plaineda/symbol/1"\nfootprint = ""\n',
            )
            with self.assertRaises(PlainEDAError) as caught:
                application.validate_project(
                    project, application.Context(Resolver(())), portable=True
                )
            self.assertEqual(caught.exception.diagnostic.code, "PROJECT_FOOTPRINT_REQUIRED")
            edit(assembly / "resistor.toml", 'footprint = ""\n', "")

            edit(
                schematic,
                '{ path = ["top", "X1", "channel", "R1"], reference = "R101" }',
                '{ path = ["top", "X1", "channel", "R1"], reference = "R101", '
                'properties = { "PCB Footprint" = "r0402" } }',
            )
            with self.assertRaises(PlainEDAError) as caught:
                application.validate_project(
                    project, application.Context(Resolver(())), portable=True
                )
            diagnostic = caught.exception.diagnostic
            self.assertEqual(diagnostic.code, "PROJECT_FOOTPRINT_REQUIRED")
            self.assertTrue(diagnostic.location.endswith("channel.toml:instances[index=0]"))
            self.assertIn("Component R201", diagnostic.message)
            self.assertIn('["top","X2","channel","R1"]', diagnostic.message)
            self.assertIn("'r0402'", diagnostic.message)
            with self.assertRaises(PlainEDAError) as caught:
                load(study)
            self.assertEqual(caught.exception.diagnostic.code, "PROJECT_FOOTPRINT_REQUIRED")
            self.assertEqual(caught.exception.diagnostic.location, diagnostic.location)

            edit(
                assembly / "channel.toml",
                'instances = [{ reference = "R1", definition = "load", '
                'unit = "main", at = [0, 0] }]',
                'instances = [{ reference = "R1", definition = "load", unit = "main", '
                'at = [0, 0], properties = { "PCB Footprint" = "r0402" } }]',
            )
            report = application.validate_project(
                project, application.Context(Resolver(())), portable=True
            )
            self.assertEqual(report.require("components"), 3)
            self.assertEqual(report.require("nets"), 2)
            load(study)

            edit(
                schematic,
                '{ path = ["top", "X2", "channel", "R1"], reference = "R201" }',
                '{ path = ["top", "X2", "channel", "R1"], reference = "R201", '
                'properties = { footprint = "r0603" } }',
            )
            with self.assertRaises(PlainEDAError) as caught:
                application.validate_project(
                    project, application.Context(Resolver(())), portable=True
                )
            self.assertEqual(caught.exception.diagnostic.code, "PROJECT_FOOTPRINT_MISMATCH")

    def test_control_characters_are_invalid_occurrence_elements(self):
        for element in ("R1\n", "R1\t", "R1\x00", "R1\x7f"):
            with self.subTest(element=element), temporary_directory() as root:
                shutil.copytree(FIXTURE, root, dirs_exist_ok=True)
                study = root / "study.toml"
                edit(
                    study,
                    'occurrence = ["top", "X2", "channel", "R1"]',
                    "occurrence = " + json.dumps(["top", "X2", "channel", element]),
                )
                with self.assertRaises(PlainEDAError) as caught:
                    load(study)
                self.assertEqual(caught.exception.diagnostic.code, "CONTACT_OCCURRENCE_INVALID")
                self.assertEqual(caught.exception.diagnostic.location, f"{study}:sink.occurrence")
                self.assertTrue(caught.exception.diagnostic.remedy)

    def test_capture_consumes_each_source_only_once(self):
        consumed = Counter()
        original = SourceGraph.read_bytes

        def read(graph, path, **kwargs):
            consumed[path.resolve()] += 1
            return original(graph, path, **kwargs)

        with patch.object(SourceGraph, "read_bytes", read):
            value = load(FIXTURE / "study.toml")
        self.assertEqual(set(consumed), {item.path for item in value.snapshot.inputs})
        self.assertEqual(set(consumed.values()), {1})

    def test_nested_device_paths_and_number_precedence(self):
        from tests.unit.test_project_nested_physical_ownership import (
            CHILD_ONE,
            CHILD_TWO,
            NESTED_ONE,
            NESTED_TWO,
            _board,
            _schematic,
            _write_project,
        )

        with temporary_directory() as root:
            _write_project(root, _schematic(), _board(root))
            for path, positive, negative, logical in (
                (CHILD_ONE, "U1.1", "U1.2", ("a", "b")),
                (CHILD_TWO, "U2.2", "U2.1", ("a", "b")),
                (NESTED_ONE, "U3.1", "U3.2", ("x", "y")),
                (NESTED_TWO, "U4.2", "U4.1", ("x", "y")),
            ):
                with self.subTest(path=path):
                    study = root / "study.toml"
                    study.write_text(
                        'schema = "plaineda/analysis/1"\nkind = "board-dc-drop"\n'
                        'project = "project.toml"\ntemperature = "25 degC"\n'
                        '[source]\npositive = "U1.1"\nnegative = "U1.2"\nvoltage = "1 V"\n'
                        f"[sink]\noccurrence = {json.dumps(path)}\n"
                        f'positive = "{logical[0]}"\nnegative = "{logical[1]}"\n'
                        'current = "100 mA"\n',
                        encoding="utf-8",
                    )
                    value = load(study)
                    sink = table(value.display.require("sink"))
                    self.assertEqual(table(sink.require("positive")).require("contact"), positive)
                    self.assertEqual(table(sink.require("negative")).require("contact"), negative)
                    origins = application.registry().explain(value, ("sink", "positive"))
                    self.assertTrue(any(o.field[-1:] == ("number",) for o in origins))

    def test_legal_shared_number_and_excluded_mapping(self):
        for excluded in (False, True):
            with self.subTest(excluded=excluded), temporary_directory() as root:
                shutil.copytree(FIXTURE, root, dirs_exist_ok=True)
                symbol = root / "assembly/resistor.toml"
                edit(
                    symbol,
                    '  { id = "hi",',
                    '  { id = "alias", name = "Alias", position = 2, '
                    'start = [0, 2], hotspot = [0, 0] },\n  { id = "hi",',
                )
                edit(
                    symbol,
                    "numbers = [{ position = 0,",
                    ("excluded = [2]\n" if excluded else "")
                    + 'numbers = [{ position = 2, number = "1" }, { position = 0,',
                )
                study = root / "study.toml"
                edit(study, 'positive = "hi"', 'positive = "alias"')
                if excluded:
                    with self.assertRaises(PlainEDAError) as caught:
                        load(study)
                    self.assertEqual(caught.exception.diagnostic.code, "CONTACT_NOT_CONNECTED")
                    self.assertEqual(caught.exception.diagnostic.location, f"{study}:sink.positive")
                else:
                    value = load(study)
                    sink = table(value.display.require("sink"))
                    self.assertEqual(table(sink.require("positive")).require("contact"), "R201.1")
                    origins = application.registry().explain(value, ("sink", "positive"))
                    self.assertTrue(
                        any(o.field[-2:] == ("numbers[index=0]", "number") for o in origins)
                    )

    def test_selected_view_and_device_mapping(self):
        from tests.fixtures.board_connections import connected_component_board
        from tests.unit.test_project_cross_domain import write_project
        from tests.unit.test_project_unnumbered import _schematic

        with temporary_directory() as root:
            write_project(
                root, _schematic(owner="excluded"), connected_component_board(root / "fixture")
            )
            study = root / "study.toml"
            study.write_text(
                'schema = "plaineda/analysis/1"\nkind = "board-dc-drop"\n'
                'project = "project.toml"\ntemperature = "25 degC"\n'
                '[source]\npositive = "R1.1"\nnegative = "R1.2"\nvoltage = "1 V"\n'
                '[sink]\noccurrence = ["main", "R1.E"]\n'
                'positive = "a"\nnegative = "b"\ncurrent = "100 mA"\n',
                encoding="utf-8",
            )
            value = load(study)
            sink = table(value.display.require("sink"))
            self.assertEqual(table(sink.require("positive")).require("contact"), "R1.1")
            self.assertEqual(table(sink.require("negative")).require("contact"), "R1.2")
            edit(study, 'positive = "a"', 'positive = "decoy"')
            with self.assertRaises(PlainEDAError) as caught:
                load(study)
            self.assertEqual(caught.exception.diagnostic.code, "CONTACT_PIN_UNKNOWN")
            self.assertEqual(caught.exception.diagnostic.location, f"{study}:sink.positive")

    def test_signed_contacts_and_polarity_reversal(self):
        with temporary_directory() as root:
            shutil.copytree(FIXTURE, root, dirs_exist_ok=True)
            study = root / "study.toml"
            first = load(study)
            sink = table(first.display.require("sink"))
            self.assertEqual(sink.require("occurrence"), ("top", "X2", "channel", "R1"))
            self.assertEqual(table(sink.require("positive")).require("contact"), "R201.1")
            edit(study, 'positive = "hi"', 'positive = "lo"')
            edit(study, 'negative = "lo"', 'negative = "hi"')
            sink = table(load(study).display.require("sink"))
            self.assertEqual(table(sink.require("positive")).require("contact"), "R201.2")
            self.assertEqual(table(sink.require("negative")).require("contact"), "R201.1")

    def test_instance_symbol_relationships_retain_mapping_provenance_after_reload(self):
        def remove_root_symbol(root):
            edit(
                root / "assembly/schematic.toml",
                '[[symbols]]\nref = "resistor.toml"\n\n',
                "",
            )

        def make_ref(root):
            remove_root_symbol(root)
            edit(
                root / "assembly/channel.toml",
                'definition = "load"',
                'definition = { ref = "resistor.toml" }',
            )
            return root / "assembly/resistor.toml"

        def make_file_with_nested_unit_compose(root):
            source = make_ref(root)
            channel = root / "assembly/channel.toml"
            edit(channel, 'ref = "resistor.toml"', 'file = "resistor.toml"')
            symbol_text = source.read_text(encoding="utf-8")
            start = symbol_text.index("[[units]]")
            end = symbol_text.index("[[mappings]]")
            unit = symbol_text[start:end].removeprefix("[[units]]\n").strip()
            source.write_text(
                symbol_text[:start]
                + '[[units]]\ncompose = [{ source = "unit.toml" }]\n\n'
                + symbol_text[end:],
                encoding="utf-8",
            )
            assembly = root / "assembly"
            (assembly / "unit-base.toml").write_text(unit + "\n", encoding="utf-8")
            (assembly / "unit.toml").write_text(
                'compose = [{ source = "unit-base.toml" }]\n', encoding="utf-8"
            )
            return source

        def make_inline(root):
            remove_root_symbol(root)
            channel = root / "assembly/channel.toml"
            channel.write_text(
                """schema = "plaineda/schematic-page/1"
id = "channel"
name = "Channel"
connections = [
  { role = "port", name = "VDD", definition = "port", at = [0, 0] },
  { role = "port", name = "GND", definition = "port", at = [0, 10] },
]

[[instances]]
reference = "R1"
unit = "main"
at = [0, 0]

[instances.definition.inline]
schema = "plaineda/symbol/1"
id = "load"
name = "Load resistor"
footprint = "r0402"

[[instances.definition.inline.units]]
schema = "plaineda/symbol-unit/1"
id = "main"
pins = [
  { id = "hi", name = "P", position = 0, start = [0, 2], hotspot = [0, 0] },
  { id = "lo", name = "N", position = 1, start = [0, 8], hotspot = [0, 10] },
]

[[instances.definition.inline.mappings]]
unit = "main"
numbers = [{ position = 0, number = "1" }, { position = 1, number = "2" }]
""",
                encoding="utf-8",
            )
            return channel

        for label, prepare in (
            ("ref", make_ref),
            ("file-with-nested-unit-compose", make_file_with_nested_unit_compose),
            ("inline-symbol", make_inline),
        ):
            with self.subTest(definition=label), temporary_directory() as root:
                shutil.copytree(FIXTURE, root, dirs_exist_ok=True)
                mapping_source = prepare(root)
                study = root / "study.toml"
                assert_signed_mapping_origins(self, study, mapping_source, ("R201.1", "R201.2"))

                swap_instance_numbers(root, mapping_source)
                assert_signed_mapping_origins(self, study, mapping_source, ("R201.2", "R201.1"))

    def test_string_key_mapping_provenance_keeps_root_and_page_declarations(self):
        for scope in ("root", "page"):
            with self.subTest(scope=scope), temporary_directory() as root:
                shutil.copytree(FIXTURE, root, dirs_exist_ok=True)
                if scope == "page":
                    edit(
                        root / "assembly/schematic.toml",
                        '[[symbols]]\nref = "resistor.toml"\n\n',
                        "",
                    )
                    edit(
                        root / "assembly/channel.toml",
                        "connections = [",
                        'symbols = [{ ref = "resistor.toml" }]\nconnections = [',
                    )
                mapping_source = root / "assembly/resistor.toml"
                study = root / "study.toml"
                assert_signed_mapping_origins(self, study, mapping_source, ("R201.1", "R201.2"))

                swap_instance_numbers(root, mapping_source)
                assert_signed_mapping_origins(self, study, mapping_source, ("R201.2", "R201.1"))

    def test_annotation_and_instance_number_override(self):
        with temporary_directory() as root:
            shutil.copytree(FIXTURE, root, dirs_exist_ok=True)
            study = root / "study.toml"
            first = load(study)
            schematic = root / "assembly/schematic.toml"
            edit(schematic, '"R101"', '"TEMP"')
            edit(schematic, '"R201"', '"R101"')
            edit(schematic, '"TEMP"', '"R201"')
            changed = load(study)
            self.assertNotEqual(first.semantic, changed.semantic)
            self.assertEqual(
                table(table(changed.display.require("sink")).require("positive")).require(
                    "contact"
                ),
                "R101.1",
            )
            channel = root / "assembly/channel.toml"
            edit(
                channel,
                'definition = "load"',
                'definition = "load", pins = ['
                '{ pin = "hi", number = "2" }, '
                '{ pin = "lo", number = "1" }]',
            )
            board = root / "assembly/board.toml"
            for ref in ("R101", "R201"):
                edit(board, f'"{ref}.1"', f'"{ref}.TEMP"')
                edit(board, f'"{ref}.2"', f'"{ref}.1"')
                edit(board, f'"{ref}.TEMP"', f'"{ref}.2"')
            changed = load(study)
            self.assertEqual(
                table(table(changed.display.require("sink")).require("positive")).require(
                    "contact"
                ),
                "R101.2",
            )
            origins = application.registry().explain(changed, ("sink", "positive"))
            self.assertTrue(
                any(o.source == str(channel) and o.field[-1:] == ("number",) for o in origins)
            )

    def test_snapshot_rejects_project_change_between_capture_and_selection(self):
        with temporary_directory() as root:
            shutil.copytree(FIXTURE, root, dirs_exist_ok=True)
            original = occurrence.capture_project

            def change(path, graph):
                result = original(path, graph)
                path.write_bytes(path.read_bytes() + b"\n# concurrent edit\n")
                return result

            with (
                patch.object(occurrence, "capture_project", change),
                self.assertRaises(PlainEDAError) as caught,
            ):
                load(root / "study.toml")
            self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")

    def test_unconnected_or_bus_pin_cannot_be_selected(self):
        for before, after in (
            ('id = "hi", name = "P"', 'id = "hi", name = "P", no_connect = true'),
            ('id = "hi", name = "P"', 'id = "hi", name = "P[0:1]", bus = true'),
        ):
            with self.subTest(after=after), temporary_directory() as root:
                shutil.copytree(FIXTURE, root, dirs_exist_ok=True)
                edit(root / "assembly/resistor.toml", before, after)
                with self.assertRaises(PlainEDAError):
                    load(root / "study.toml")

    def test_complete_closure_relocates_and_remains_guarded(self):
        first = load(FIXTURE / "study.toml")
        with temporary_directory() as root:
            shutil.copytree(FIXTURE, root, dirs_exist_ok=True)
            relocated = load(root / "study.toml")
            self.assertEqual(first.semantic, relocated.semantic)
            self.assertEqual(len(relocated.snapshot.inputs), 17)
            for relative in (
                "study.toml",
                "assembly/project.toml",
                "assembly/schematic.toml",
                "assembly/resistor.toml",
                "assembly/board.toml",
            ):
                path = root / relative
                original = path.read_bytes()
                path.write_bytes(original + b"\n# changed\n")
                with self.assertRaises(PlainEDAError) as caught:
                    relocated.snapshot.verify()
                self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
                path.write_bytes(original)
            relocated.snapshot.verify()
