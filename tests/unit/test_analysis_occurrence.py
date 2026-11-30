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


def marked_global_fixture(root):
    shutil.copytree(FIXTURE, root, dirs_exist_ok=True)
    edit(
        root / "assembly/schematic.toml",
        'id = "supply", name = "VDD",',
        'id = "supply", name = "VDD", global = true, visible = true,',
    )
    edit(
        root / "assembly/resistor.toml",
        'id = "hi", name = "P", position = 0, start = [0, 2], hotspot = [0, 0]',
        'id = "hi", name = "VDD", position = 0, start = [15, 17], hotspot = [15, 19], '
        "global = true, visible = false, no_connect = true",
    )
    edit(
        root / "board-study.toml",
        'board = "assembly/board.toml"',
        'project = "assembly/project.toml"',
    )


class OccurrenceContactTests(unittest.TestCase):
    def test_marked_global_contacts_match_board_selection_and_retain_provenance(self):
        with temporary_directory() as root:
            marked_global_fixture(root)
            project = root / "assembly/project.toml"
            study = root / "study.toml"
            board_study = root / "board-study.toml"
            symbol = root / "assembly/resistor.toml"
            for marked in (True, False):
                with self.subTest(marked=marked):
                    if not marked:
                        edit(symbol, "no_connect = true", "no_connect = false")
                    captured = application.capture_project(
                        project, Resolver(()).source_graph(portable=True)
                    )
                    self.assertEqual(captured.report.require("components"), 3)
                    self.assertEqual(captured.report.require("nets"), 2)
                    for channel in ("X1", "X2"):
                        selected_path = ("top", channel, "channel", "R1")
                        matches = [
                            (net, pin)
                            for net in captured.connectivity.nets
                            for pin in net.pins
                            if pin.occurrence == selected_path and pin.pin == "hi"
                        ]
                        self.assertEqual(len(matches), 1)
                        net, terminal = matches[0]
                        self.assertIn("VDD", net.global_names)
                        self.assertEqual(terminal.number, "1")
                        self.assertTrue(terminal.global_)
                        self.assertEqual(terminal.no_connect, marked)
                        self.assertEqual(terminal in captured.connectivity.no_connect, marked)

                    value = load(study)
                    origins = application.registry().explain(value, ("sink", "positive"))
                    for source, field in (
                        (
                            root / "assembly/schematic.toml",
                            ("occurrence_overrides[index=1]", "reference"),
                        ),
                        (symbol, ("mappings[index=0]", "numbers[index=0]", "number")),
                        (root / "assembly/board.toml", ("logical", 'nets[name="VDD"]', "pins")),
                    ):
                        self.assertTrue(
                            any(o.source == str(source) and o.field == field for o in origins),
                            f"Missing {source}:{field} in {origins!r}",
                        )

                    for reverse in (False, True):
                        with self.subTest(reverse=reverse):
                            if reverse:
                                edit(
                                    study,
                                    'positive = "hi"\nnegative = "lo"',
                                    'positive = "lo"\nnegative = "hi"',
                                )
                                edit(
                                    board_study,
                                    'positive = "R201.1"\nnegative = "R201.2"',
                                    'positive = "R201.2"\nnegative = "R201.1"',
                                )
                            for selected in (study, board_study):
                                sink = table(load(selected).display.require("sink"))
                                expected = (("1", "VDD", "hi"), ("2", "GND", "lo"))
                                for side, (number, net_name, pin_id) in zip(
                                    ("positive", "negative"),
                                    reversed(expected) if reverse else expected,
                                    strict=True,
                                ):
                                    contact = table(sink.require(side))
                                    self.assertEqual(contact.require("contact"), f"R201.{number}")
                                    self.assertEqual(contact.require("refdes"), "R201")
                                    self.assertEqual(contact.require("pin"), number)
                                    self.assertEqual(contact.require("net"), net_name)
                                    if selected == study:
                                        self.assertEqual(contact.require("logical_pin"), pin_id)
                    edit(
                        study,
                        'positive = "lo"\nnegative = "hi"',
                        'positive = "hi"\nnegative = "lo"',
                    )
                    edit(
                        board_study,
                        'positive = "R201.2"\nnegative = "R201.1"',
                        'positive = "R201.1"\nnegative = "R201.2"',
                    )

    def test_ordinary_marked_pin_requires_flat_net_and_validated_board_membership(self):
        with temporary_directory() as root:
            marked_global_fixture(root)
            edit(root / "assembly/resistor.toml", "global = true", "global = false")
            board = root / "assembly/board.toml"
            members = 'pins = ["J1.1", "R101.1", "R201.1"]'
            edit(board, members, 'pins = ["J1.1"]')
            project = root / "assembly/project.toml"
            captured = application.capture_project(
                project, Resolver(()).source_graph(portable=True)
            )
            self.assertEqual(captured.report.require("nets"), 2)
            selected_path = ("top", "X2", "channel", "R1")
            self.assertTrue(
                any(
                    p.occurrence == selected_path and p.pin == "hi"
                    for p in captured.connectivity.no_connect
                )
            )
            self.assertFalse(
                any(
                    p.occurrence == selected_path and p.pin == "hi"
                    for n in captured.connectivity.nets
                    for p in n.pins
                )
            )
            study = root / "study.toml"
            for side in ("positive", "negative"):
                if side == "negative":
                    edit(
                        study,
                        'positive = "hi"\nnegative = "lo"',
                        'positive = "lo"\nnegative = "hi"',
                    )
                with self.subTest(side=side), self.assertRaises(PlainEDAError) as caught:
                    load(study)
                self.assertEqual(caught.exception.diagnostic.code, "CONTACT_NOT_CONNECTED")
                self.assertEqual(caught.exception.diagnostic.location, f"{study}:sink.{side}")
                self.assertTrue(caught.exception.diagnostic.remedy)

            edit(board, 'pins = ["J1.1"]', members)
            for selected in (project, study, root / "board-study.toml"):
                with self.subTest(selected=selected), self.assertRaises(PlainEDAError) as caught:
                    if selected == project:
                        application.validate_project(
                            project, application.Context(Resolver(())), portable=True
                        )
                    else:
                        load(selected)
                self.assertEqual(caught.exception.diagnostic.code, "PROJECT_CONNECTIVITY_MISMATCH")

    def test_marked_global_contacts_still_require_distinct_board_nets(self):
        with temporary_directory() as root:
            marked_global_fixture(root)
            edit(root / "assembly/resistor.toml", 'name = "VDD"', 'name = "GND"')
            edit(
                root / "assembly/schematic.toml",
                'id = "return", name = "GND", position = 1, start = [-2, 10]',
                'id = "return", name = "GND", position = 1, global = true, start = [-2, 10]',
            )
            board = root / "assembly/board.toml"
            edit(board, 'pins = ["J1.1", "R101.1", "R201.1"]', 'pins = ["J1.1"]')
            edit(
                board,
                'pins = ["J1.2", "R101.2", "R201.2"]',
                'pins = ["J1.2", "R101.1", "R101.2", "R201.1", "R201.2"]',
            )
            report = application.validate_project(
                root / "assembly/project.toml", application.Context(Resolver(())), portable=True
            )
            self.assertEqual(report.require("nets"), 2)
            for selected in (root / "study.toml", root / "board-study.toml"):
                with self.subTest(selected=selected), self.assertRaises(PlainEDAError) as caught:
                    load(selected)
                self.assertEqual(caught.exception.diagnostic.code, "SAME_NET_CONTACTS")
                self.assertEqual(caught.exception.diagnostic.location, f"{selected}:sink")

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
