"""Behavioral coverage for passive RC natural-response inspection."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from decimal import Decimal, Inexact, localcontext
from pathlib import Path

from plaineda.analysis.application import descriptors, summary
from plaineda.application import Context, Registry
from plaineda.core.document import table
from plaineda.core.resolution import Resolver

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests" / "fixtures" / "analysis" / "rc"


def source_registry() -> Registry:
    return Registry(descriptors())


def context() -> Context:
    return Context(Resolver(()))


class AnalysisRCResponseTests(unittest.TestCase):
    def _case(self, *, manifest: str | None = None, deck: bytes | None = None):
        temporary = tempfile.TemporaryDirectory(prefix="analysis rc response ")
        root = Path(temporary.name) / "study"
        shutil.copytree(FIXTURE, root)
        if manifest is not None:
            (root / "transient.toml").write_text(manifest, encoding="utf-8")
        if deck is not None:
            (root / "discharge.cir").write_bytes(deck)
        return temporary, root

    def _load(self, *, manifest: str | None = None, deck: bytes | None = None):
        temporary, root = self._case(manifest=manifest, deck=deck)
        loaded = source_registry().load(root / "transient.toml", context(), portable=True)
        return temporary, root, loaded

    def test_inspection_reports_exact_time_constant_and_signed_save_voltage(self) -> None:
        temporary, _, loaded = self._load()
        try:
            response = table(loaded.display.require("natural_response"))
            self.assertEqual(response.require("model"), "ideal-parallel-rc")
            self.assertEqual(
                table(response.require("time_constant")).require("value"), Decimal("0.000001")
            )
            voltage = table(response.require("voltages")[0])
            self.assertEqual(voltage.require("expression"), "V(out,0)")
            self.assertEqual(
                table(voltage.require("initial_voltage")).require("value"), Decimal("1")
            )
            rows = dict(summary(loaded))
            self.assertEqual(rows["Time constant"], "0.000001 s")
            self.assertEqual(rows["Initial voltage"], "V(out,0) = +1 V")
        finally:
            temporary.cleanup()

    def test_resistance_change_doubles_time_constant_without_changing_initial_voltage(self) -> None:
        deck = b"Capacitor discharge\nRload out 0 2k\nCstore out 0 1n IC=1\n.END\n"
        temporary, _, loaded = self._load(deck=deck)
        try:
            response = table(loaded.display.require("natural_response"))
            self.assertEqual(
                table(response.require("time_constant")).require("value"), Decimal("0.000002")
            )
            self.assertEqual(
                table(table(response.require("voltages")[0]).require("initial_voltage")).require(
                    "value"
                ),
                Decimal("1"),
            )
        finally:
            temporary.cleanup()

    def test_vector_polarity_equal_operands_and_equilibrium_policy(self) -> None:
        manifest = (FIXTURE / "transient.toml").read_text(encoding="utf-8").replace(
            '["V(out,0)"]', '["V(out,0)", "V(0,out)", "V(out,out)"]'
        )
        deck = b"Polarity control\nRload out 0 2k\nCstore 0 out 1n IC=-2m\n.END\n"
        temporary, root, loaded = self._load(manifest=manifest, deck=deck)
        try:
            response = table(loaded.display.require("natural_response"))
            values = tuple(
                table(table(row).require("initial_voltage")).require("value")
                for row in response.require("voltages")
            )
            self.assertEqual(values, (Decimal("0.002"), Decimal("-0.002"), Decimal("0")))

            equilibrium = manifest.replace(
                'initial_state = "device-initial-conditions"', 'initial_state = "equilibrium"'
            )
            (root / "transient.toml").write_text(equilibrium, encoding="utf-8")
            reloaded = source_registry().load(root / "transient.toml", context(), portable=True)
            response = table(reloaded.display.require("natural_response"))
            values = tuple(
                table(table(row).require("initial_voltage")).require("value")
                for row in response.require("voltages")
            )
            self.assertEqual(values, (Decimal("0"), Decimal("0"), Decimal("0")))
            circuit = table(reloaded.display.require("circuit_semantics"))
            self.assertEqual(
                table(table(circuit.require("capacitor")).require("initial_voltage")).require(
                    "value"
                ),
                Decimal("-0.002"),
            )
        finally:
            temporary.cleanup()

    def test_exact_arithmetic_ignores_precision_and_output_step(self) -> None:
        manifest = (FIXTURE / "transient.toml").read_text(encoding="utf-8").replace(
            'output_step = "50 ns"', 'output_step = "100 ns"'
        )
        deck = (
            b"Exact response\nRload out 0 1.23456789k\n"
            b"Cstore out 0 9.87654321n IC=1\n.END\n"
        )
        with localcontext() as decimal_context:
            decimal_context.prec = 6
            decimal_context.traps[Inexact] = True
            temporary, _, loaded = self._load(manifest=manifest, deck=deck)
            try:
                response = table(loaded.display.require("natural_response"))
                self.assertEqual(
                    table(response.require("time_constant")).require("value"),
                    Decimal("0.0000121932631112635269"),
                )
            finally:
                temporary.cleanup()

    def test_time_constant_limitation_keeps_initial_voltage(self) -> None:
        deck = b"Large response\nRload out 0 1e100\nCstore out 0 1e100 IC=1\n.END\n"
        temporary, _, loaded = self._load(deck=deck)
        try:
            response = table(loaded.display.require("natural_response"))
            self.assertIsNone(response.get("time_constant"))
            self.assertEqual(
                table(response.require("time_constant_limitation")).require("reason"),
                "product-number-bounds",
            )
            voltage = table(response.require("voltages")[0])
            self.assertEqual(
                table(voltage.require("initial_voltage")).require("value"), Decimal("1")
            )
        finally:
            temporary.cleanup()

    def test_why_natural_response_reuses_study_and_circuit_origins(self) -> None:
        temporary, _, loaded = self._load()
        try:
            registry = source_registry()
            time = registry.read(loaded, ("natural_response", "time_constant", "value"))
            self.assertEqual(
                {(origin.category, ".".join(origin.field)) for origin in time.origins},
                {
                    ("inline", "circuit"),
                    ("asset", "Rload.value"),
                    ("asset", "Cstore.value"),
                },
            )
            voltage = registry.read(
                loaded,
                ("natural_response", "voltages[index=0]", "initial_voltage", "value"),
            )
            self.assertIn(("inline", "save[index=0]"), {
                (origin.category, ".".join(origin.field)) for origin in voltage.origins
            })
            self.assertIn(("inline", "initial_state"), {
                (origin.category, ".".join(origin.field)) for origin in voltage.origins
            })
            self.assertIn(("asset", "Cstore.IC"), {
                (origin.category, ".".join(origin.field)) for origin in voltage.origins
            })
        finally:
            temporary.cleanup()


if __name__ == "__main__":
    unittest.main()
