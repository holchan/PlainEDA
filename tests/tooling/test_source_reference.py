"""Generated reference refuses incomplete public source metadata."""

import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "src"))

from generate_reference import schema_reference

from plaineda.application import Registry, SourceType, registry
from plaineda.core.diagnostics import PlainEDAError
from plaineda.symbol.contracts import CONTRACTS, SYMBOL


class SourceReferenceGenerationTests(unittest.TestCase):
    def test_unknown_public_schema_fails_reference_generation(self):
        fake = replace(registry().descriptors[0], sources=(SourceType("test/no-structure/1"),))
        with (
            patch("plaineda.application.registry", return_value=Registry((fake,))),
            self.assertRaisesRegex(ValueError, "Missing machine source structure"),
        ):
            schema_reference()

    def test_blank_fields_missing_from_contract_fail_generation(self):
        broken = replace(
            SYMBOL, fields=tuple(field for field in SYMBOL.fields if field.name != "name")
        )
        contracts = tuple(broken if contract is SYMBOL else contract for contract in CONTRACTS)
        with (
            patch("plaineda.symbol.contracts.CONTRACTS", contracts),
            self.assertRaises(PlainEDAError) as error,
        ):
            schema_reference()
        self.assertEqual(error.exception.diagnostic.code, "UNKNOWN_AUTHORED_FIELD")
