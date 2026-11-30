"""Machine descriptors, typed defaults and generated source reference share authority."""

import io
import json
import unittest
from contextlib import redirect_stdout

from plaineda.application import registry
from plaineda.board.contracts import CONTRACTS as BOARD_CONTRACTS
from plaineda.cli import command_interface, main
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import sequence, table
from plaineda.core.source_reference import ReferenceRequest, source_tag
from plaineda.footprint.schema import schemas
from plaineda.schematic.authoring import blank as schematic_blank
from plaineda.schematic.authoring import blank_page
from plaineda.schematic.contracts import CONTRACTS as SCHEMATIC_CONTRACTS
from plaineda.schematic.model import from_data as schematic_from_data
from plaineda.schematic.model import page_from_data
from plaineda.symbol.authoring import blank as symbol_blank
from plaineda.symbol.authoring import blank_unit
from plaineda.symbol.contracts import CONTRACTS as SYMBOL_CONTRACTS
from plaineda.symbol.contracts import SYMBOL
from plaineda.symbol.model import Role, from_data, unit_from_data


class SourceReferenceTests(unittest.TestCase):
    def test_every_registered_public_source_has_machine_structure(self):
        known = {tag for tag, _ in schemas()} | {
            contract.schema
            for contract in (*SYMBOL_CONTRACTS, *SCHEMATIC_CONTRACTS, *BOARD_CONTRACTS)
        }
        api = registry()
        for descriptor in api.descriptors:
            if descriptor.domain != "analysis":
                continue
            for source in descriptor.sources:
                with self.subTest(schema=source.schema):
                    reference = api.reference(descriptor.id, ReferenceRequest(schema=source.schema))
                    self.assertEqual(reference.require("format"), "plaineda/source-reference/1")
                    self.assertEqual(source_tag(reference), source.schema)
                    self.assertEqual(
                        reference.require("type_graph_format"), "plaineda/type-reference/1"
                    )
                    known.add(source_tag(reference))
        analysis = api.reference("analysis", ReferenceRequest(schema="circuit-transient"))
        self.assertEqual(source_tag(analysis), "plaineda/analysis/1")
        self.assertEqual(
            {table(field).require("name") for field in sequence(analysis.require("fields"))},
            {"schema", "kind", "circuit", "initial_state", "time", "save"},
        )
        geometry = api.reference("analysis", ReferenceRequest(schema="port-geometry"))
        self.assertEqual(
            {table(field).require("name") for field in sequence(geometry.require("fields"))},
            {"schema", "length_unit", "conductors", "sheets"},
        )
        for descriptor in registry().descriptors:
            for source in descriptor.sources:
                self.assertIn(source.schema, known, descriptor.id)

    def test_capture_contracts_cover_blanks_and_drive_decoders(self):
        sources = (
            (SYMBOL_CONTRACTS[0], symbol_blank(), from_data),
            (SYMBOL_CONTRACTS[1], blank_unit(), unit_from_data),
            (SCHEMATIC_CONTRACTS[0], schematic_blank(), schematic_from_data),
            (SCHEMATIC_CONTRACTS[1], blank_page(), page_from_data),
        )
        for contract, blank, decode in sources:
            with self.subTest(schema=contract.schema):
                contract.check_fields(blank)
                self.assertEqual(blank.require("schema"), contract.schema)
                expected = decode(blank)
                for field in contract.fields:
                    if field.required:
                        self.assertIsNotNone(blank.get(field.name))
                    if field.default is not None and not field.required:
                        self.assertEqual(
                            decode(blank.with_field(field.name, field.default)),
                            expected,
                            field.name,
                        )
                with self.assertRaises(PlainEDAError) as error:
                    decode(blank.with_field("unknown-contract-field", True))
                self.assertEqual(error.exception.diagnostic.code, "UNKNOWN_AUTHORED_FIELD")

    def test_enum_choices_use_the_actual_typed_enum(self):
        role = next(field for field in SYMBOL.fields if field.name == "role")
        self.assertIsNotNone(role.choices)
        self.assertEqual(role.choices(), tuple(str(value) for value in Role))
        with self.assertRaises(PlainEDAError):
            from_data(symbol_blank().with_field("role", "not-a-role"))

    def test_capture_cli_emits_each_contract_including_collection(self):
        for domain, contracts in (("symbol", SYMBOL_CONTRACTS), ("schematic", SCHEMATIC_CONTRACTS)):
            for contract in contracts:
                with (
                    self.subTest(section=contract.section),
                    redirect_stdout(io.StringIO()) as output,
                ):
                    status = main(["reference", domain, "--schema", contract.section])
                self.assertEqual(status, 0, output.getvalue())
                document = json.loads(output.getvalue())
                self.assertEqual(document["schema"], contract.schema)
                self.assertEqual(
                    {field["name"] for field in document["fields"]},
                    {field.name for field in contract.fields},
                )
                self.assertEqual(document["format"], "plaineda/source-reference/1")

    def test_internal_max_protocol_remains_parsable_without_normal_help_entries(self):
        interface = command_interface()
        artwork = next(parser for parser in interface.commands if parser.prog == "plaineda artwork")
        help_text = artwork.format_help()
        self.assertIn("scopes", help_text)
        for verb in ("open", "decode", "encode", "reconcile", "save", "validate", "reload"):
            self.assertNotIn("    " + verb, help_text)
            parser = next(p for p in interface.commands if p.prog == "plaineda artwork " + verb)
            self.assertTrue(parser.get_default("internal_transport"))
            self.assertIn("Internal Max transport", parser.description)
        parsed = interface.root.parse_args(
            ["artwork", "save", "session.json", "--witness", "edit.json"]
        )
        self.assertEqual(parsed.artwork_command, "save")
