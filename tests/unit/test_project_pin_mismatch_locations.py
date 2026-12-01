"""Repair addresses follow the captured owners of differing Project members."""

import json
import shutil
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from plaineda import application
from plaineda.cli import main
from plaineda.core.composition import lookup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.resolution import Resolver
from plaineda.core.source_graph import SourceGraph
from tests.support import temporary_directory

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/analysis/occurrence-contact"
OCCURRENCE = ("top", "X2", "channel", "R1")


def edit(path, before, after):
    value = path.read_text(encoding="utf-8")
    if before not in value:
        raise ValueError(before)
    path.write_text(value.replace(before, after), encoding="utf-8")


def prepare(root, *, schematic_swap=False, board_swap=False, reorder=False):
    shutil.copytree(FIXTURE, root, dirs_exist_ok=True)
    schematic = root / "assembly/schematic.toml"
    board = root / "assembly/board.toml"
    if schematic_swap:
        edit(
            schematic,
            'reference = "R201" }',
            'reference = "R201", pins = ['
            '{ pin = "hi", number = "2" }, { pin = "lo", number = "1" }] }',
        )
    if board_swap:
        edit(board, '"R201.1"', '"R201.swap"')
        edit(board, '"R201.2"', '"R201.1"')
        edit(board, '"R201.swap"', '"R201.2"')
    text = board.read_text(encoding="utf-8")
    prefix, logical = text.split("[logical]", 1)
    board.write_text(prefix + '[logical]\nfile = "logical.toml"\n', encoding="utf-8")
    logical_path = root / "assembly/logical.toml"
    logical_path.write_text(logical.lstrip(), encoding="utf-8")
    if reorder:
        rows = schematic.read_text(encoding="utf-8").splitlines(keepends=True)
        indices = [i for i, row in enumerate(rows) if 'path = ["top", "X' in row]
        a, b = indices
        rows[a], rows[b] = rows[b], rows[a]
        schematic.write_text("".join(rows), encoding="utf-8")
        rows = logical_path.read_text(encoding="utf-8").splitlines(keepends=True)
        indices = [i for i, row in enumerate(rows) if 'name = "' in row]
        a, b = indices
        rows[a], rows[b] = rows[b], rows[a]
        logical_path.write_text("".join(rows), encoding="utf-8")
    return root / "assembly/project.toml"


def remedy(root, graph=None):
    graph = graph if graph is not None else SourceGraph()
    try:
        application.capture_project(root / "assembly/project.toml", graph)
    except PlainEDAError as error:
        if error.diagnostic.code != "PROJECT_CONNECTIVITY_MISMATCH":
            raise
        return error.diagnostic, error.diagnostic.remedy
    raise AssertionError("Expected a mismatched Project")


class ProjectPinMismatchLocationsTests(unittest.TestCase):
    def test_public_cli_validation_and_study_report_the_repair_addresses(self):
        def invoke(*arguments):
            output, errors = StringIO(), StringIO()
            with redirect_stdout(output), redirect_stderr(errors):
                status = main(
                    [*map(str, arguments)], checkout=Path(__file__).resolve().parents[2]
                )
            return status, output.getvalue(), errors.getvalue()

        with temporary_directory() as root:
            project = prepare(root, schematic_swap=True)
            before = {p: p.read_bytes() for p in root.rglob("*.toml")}
            expected = (
                "occurrence_overrides[index=1].pins[index=1].number",
                "nets[index=1].pins[index=2]",
            )
            for args in (
                ("validate", project, "--portable", "--json"),
                ("why", root / "study.toml", "sink.positive", "--json"),
            ):
                status, output, errors = invoke(*args)
                self.assertEqual(status, 1)
                reply = json.loads(output or errors)
                self.assertEqual(reply["error"], "PROJECT_CONNECTIVITY_MISMATCH")
                self.assertEqual(reply["location"], "GND")
                for field in expected:
                    self.assertIn(field, reply["remedy"])
            status, output, errors = invoke("validate", project, "--portable")
            self.assertEqual(status, 1)
            for field in expected:
                self.assertIn(field, output + errors)
            self.assertEqual(before, {p: p.read_bytes() for p in before})

    def test_occurrence_numbers_and_owned_split_members_follow_reordered_rows(self):
        for reorder in (False, True):
            with self.subTest(reorder=reorder), temporary_directory() as root:
                prepare(root, schematic_swap=True, reorder=reorder)
                before = {p: p.read_bytes() for p in root.rglob("*.toml")}
                diagnostic, hint = remedy(root)
                self.assertEqual(diagnostic.location, "GND")
                self.assertIn("schematic=['J1.2', 'R101.2', 'R201.1']", diagnostic.message)
                self.assertIn("board=['J1.2', 'R101.2', 'R201.2']", diagnostic.message)
                self.assertIn('logical pin "lo"', hint)
                self.assertIn('["top","X2","channel","R1"]', hint)
                self.assertIn("Schematic R201.1", hint)
                self.assertIn("Board R201.2", hint)
                self.assertIn(
                    f"{root / 'assembly/schematic.toml'}:"
                    f"occurrence_overrides[index={0 if reorder else 1}].pins[index=1].number",
                    hint,
                )
                self.assertIn(
                    f"{root / 'assembly/logical.toml'}:"
                    f"nets[index={0 if reorder else 1}].pins[index=2]",
                    hint,
                )
                self.assertEqual(before, {p: p.read_bytes() for p in before})

    def test_board_only_swap_locates_selected_mapping_after_number_row_reorder(self):
        with temporary_directory() as root:
            prepare(root, board_swap=True, reorder=True)
            symbol = root / "assembly/resistor.toml"
            edit(
                symbol,
                '{ position = 0, number = "1" }, { position = 1, number = "2" }',
                '{ position = 1, number = "2" }, { position = 0, number = "1" }',
            )
            _, hint = remedy(root)
            self.assertIn("Schematic R201.2", hint)
            self.assertIn("Board R201.1", hint)
            self.assertIn(f"{symbol}:mappings[index=0].numbers[index=0].number", hint)
            self.assertIn(
                f"{root / 'assembly/logical.toml'}:nets[index=0].pins[index=2]",
                hint,
            )

    def test_instance_override_supplies_number_when_occurrence_omits_it(self):
        with temporary_directory() as root:
            prepare(root)
            channel = root / "assembly/channel.toml"
            edit(
                channel,
                'definition = "load"',
                'definition = "load", pins = ['
                '{ pin = "hi", number = "2" }, { pin = "lo", number = "1" }]',
            )
            schematic = root / "assembly/schematic.toml"
            edit(
                schematic,
                'reference = "R201" }',
                'reference = "R201", pins = [{ pin = "lo", name = "N" }] }',
            )
            _, hint = remedy(root)
            self.assertIn(f"{channel}:instances[index=0].pins[index=1].number", hint)
            self.assertNotIn("occurrence_overrides[index=1].pins", hint)

    def test_selected_device_attributes_only_its_mapping(self):
        with temporary_directory() as root:
            prepare(root)
            symbol = root / "assembly/resistor.toml"
            edit(
                symbol,
                '[[mappings]]\nunit = "main"',
                '[[mappings]]\nunit = "main"\ndesignator = "first"',
            )
            with symbol.open("a", encoding="utf-8") as stream:
                stream.write(
                    '\n[[mappings]]\nunit = "main"\ndesignator = "selected"\n'
                    'numbers = [{ position = 0, number = "2" }, '
                    '{ position = 1, number = "1" }]\n'
                )
            edit(
                root / "assembly/channel.toml",
                'definition = "load"',
                'definition = "load", device = "selected"',
            )
            edit(root / "assembly/schematic.toml", '"channel", "R1"', '"channel", "R1.selected"')
            _, hint = remedy(root)
            self.assertIn(f"{symbol}:mappings[index=1].numbers[index=1].number", hint)
            self.assertNotIn("mappings[index=0]", hint)

    def test_explicit_equal_occurrence_number_still_owns_the_assignment(self):
        with temporary_directory() as root:
            prepare(root, board_swap=True)
            schematic = root / "assembly/schematic.toml"
            edit(
                schematic,
                'reference = "R201" }',
                'reference = "R201", pins = [{ pin = "lo", number = "2" }] }',
            )
            _, hint = remedy(root)
            self.assertIn(
                f"{schematic}:occurrence_overrides[index=1].pins[index=0].number",
                hint,
            )
            self.assertNotIn("resistor.toml:", hint)

    def test_missing_schematic_address_retains_mismatch_and_verified_board_address(self):
        with temporary_directory() as root:
            prepare(root, schematic_swap=True)
            with patch("plaineda.project.validation.number_origins", return_value=()):
                diagnostic, hint = remedy(root)
            self.assertEqual(diagnostic.code, "PROJECT_CONNECTIVITY_MISMATCH")
            self.assertIn("either declaration may be intentional", hint)
            self.assertNotIn("Schematic R201.1", hint)
            self.assertIn(f"{root / 'assembly/logical.toml'}:nets[index=1].pins[index=2]", hint)

    def test_changed_captured_input_is_refused_instead_of_reported_as_a_location(self):
        from plaineda.schematic.terminal_provenance import number_origins

        with temporary_directory() as root:
            prepare(root, schematic_swap=True)

            def change(*args):
                result = number_origins(*args)
                schematic = root / "assembly/schematic.toml"
                schematic.write_bytes(schematic.read_bytes() + b"\n# changed during attribution\n")
                return result

            with (
                patch("plaineda.project.validation.number_origins", side_effect=change),
                self.assertRaises(PlainEDAError) as caught,
            ):
                remedy(root)
            self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")

    def test_paired_swap_preserves_validation_and_changes_selected_study_contact(self):
        for swapped, expected in ((False, "R201.1"), (True, "R201.2")):
            with self.subTest(swapped=swapped), temporary_directory() as root:
                project = prepare(root, schematic_swap=swapped, board_swap=swapped)
                before = {p: p.read_bytes() for p in root.rglob("*.toml")}
                result = application.capture_project(project, SourceGraph())
                self.assertTrue(result.report.require("valid"))
                loaded = application.registry().load(
                    root / "study.toml", application.Context(Resolver(())), portable=True
                )
                self.assertEqual(lookup(loaded.display, ("sink", "positive", "contact")), expected)
                self.assertEqual(before, {p: p.read_bytes() for p in before})
