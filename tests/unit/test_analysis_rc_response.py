"""Behavioral coverage for passive RC natural-response inspection."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal, Inexact, Rounded, localcontext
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

    def test_equivalent_component_spellings_preserve_values_literals_and_origins(self) -> None:
        padded = "1." + "0" * 64
        for resistor, capacitor, expected in (
            ("1k", "1n", "0.000001"),
            (padded + "k", padded + "n", "0.000001"),
            ("2" + padded[1:] + "k", padded + "n", "0.000002"),
        ):
            with self.subTest(resistor=resistor):
                deck = (
                    f"Capacitor discharge\nRload out 0 {resistor}\n"
                    f"Cstore out 0 {capacitor} IC=1\n.END\n"
                ).encode("ascii")
                temporary, root, loaded = self._load(deck=deck)
                self.addCleanup(temporary.cleanup)
                response = table(loaded.display.require("natural_response"))
                self.assertIsNone(response.get("time_constant_limitation"))
                time = table(response.require("time_constant"))
                self.assertEqual(time.require("value"), Decimal(expected))
                self.assertEqual(time.require("unit"), "s")
                rows = dict(summary(loaded))
                self.assertEqual(rows["Time constant"], expected + " s")
                self.assertEqual(rows["Initial voltage"], "V(out,0) = +1 V")
                circuit = table(loaded.display.require("circuit_semantics"))
                self.assertEqual(
                    table(circuit.require("resistor")).require("authored_value"), resistor
                )
                self.assertEqual(
                    table(circuit.require("capacitor")).require("authored_capacitance"), capacitor
                )
                reading = source_registry().read(
                    loaded, ("natural_response", "time_constant", "value")
                )
                self.assertEqual(
                    {
                        (origin.field, origin.source, origin.line)
                        for origin in reading.origins
                        if origin.category == "asset"
                    },
                    {
                        (("Rload", "value"), str(root / "discharge.cir"), 2),
                        (("Cstore", "value"), str(root / "discharge.cir"), 3),
                    },
                )
                why = subprocess.run(
                    [
                        sys.executable,
                        "-c",
                        "import sys; sys.path.insert(0, sys.argv.pop(1)); "
                        "from plaineda.cli import main; raise SystemExit(main())",
                        str(ROOT / "src"),
                        "why",
                        "transient.toml",
                        "natural_response.time_constant.value",
                    ],
                    cwd=root,
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=30,
                )
                self.assertEqual(why.returncode, 0, why.stderr)
                self.assertIn(f"natural_response.time_constant.value = {expected}", why.stdout)
                self.assertIn("discharge.cir:line 2 (Rload.value)", why.stdout)
                self.assertIn("discharge.cir:line 3 (Cstore.value)", why.stdout)
                self.assertEqual((root / "discharge.cir").read_bytes(), deck)

    def test_time_constant_bounds_use_the_reduced_exact_product(self) -> None:
        for last_resistor, last_capacitor, expected in (
            ("2", "5", Decimal("1." + "0" * 63 + "7" + "0" * 62 + "1")),
            ("1", "1", None),
        ):
            with self.subTest(last_resistor=last_resistor, last_capacitor=last_capacitor):
                resistor = "1." + "0" * 63 + last_resistor
                capacitor = "1." + "0" * 63 + last_capacitor
                deck = (
                    f"Precision boundary\nRload out 0 {resistor}\n"
                    f"Cstore out 0 {capacitor} IC=1\n.END\n"
                ).encode("ascii")
                temporary, _, loaded = self._load(deck=deck)
                self.addCleanup(temporary.cleanup)
                response = table(loaded.display.require("natural_response"))
                if expected is None:
                    self.assertIsNone(response.get("time_constant"))
                    self.assertEqual(
                        table(response.require("time_constant_limitation")).require("reason"),
                        "product-number-bounds",
                    )
                else:
                    self.assertIsNone(response.get("time_constant_limitation"))
                    value = table(response.require("time_constant")).require("value")
                    self.assertEqual(value, expected)
                    self.assertEqual(len(expected.as_tuple().digits), 128)
                self.assertEqual(
                    table(
                        table(response.require("voltages")[0]).require("initial_voltage")
                    ).require("value"),
                    Decimal("1"),
                )

    def test_padded_and_boundary_products_preserve_trapped_caller_context(self) -> None:
        padded = "1." + "0" * 64
        boundary = "1." + "0" * 63
        for resistor, capacitor in (
            (padded + "k", padded + "n"),
            (boundary + "2", boundary + "5"),
            (boundary + "1", boundary + "1"),
            ("1e100", "1e100"),
        ):
            deck = (
                f"Context independence\nRload out 0 {resistor}\n"
                f"Cstore out 0 {capacitor} IC=1\n.END\n"
            ).encode("ascii")
            temporary, root, baseline = self._load(deck=deck)
            self.addCleanup(temporary.cleanup)
            for flagged in (False, True):
                with (
                    self.subTest(resistor=resistor, capacitor=capacitor, flagged=flagged),
                    localcontext() as decimal_context,
                ):
                    decimal_context.prec = 3
                    decimal_context.traps[Inexact] = True
                    decimal_context.traps[Rounded] = True
                    decimal_context.clear_flags()
                    decimal_context.flags[Inexact] = flagged
                    decimal_context.flags[Rounded] = flagged
                    flags = dict(decimal_context.flags)
                    traps = dict(decimal_context.traps)
                    loaded = source_registry().load(
                        root / "transient.toml", context(), portable=True
                    )
                    self.assertEqual(
                        loaded.display.require("natural_response"),
                        baseline.display.require("natural_response"),
                    )
                    self.assertEqual(decimal_context.flags, flags)
                    self.assertEqual(decimal_context.traps, traps)
                    self.assertEqual(decimal_context.prec, 3)

    def test_vector_polarity_equal_operands_and_equilibrium_policy(self) -> None:
        manifest = (
            (FIXTURE / "transient.toml")
            .read_text(encoding="utf-8")
            .replace('["V(out,0)"]', '["V(out,0)", "V(0,out)", "V(out,out)"]')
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
        manifest = (
            (FIXTURE / "transient.toml")
            .read_text(encoding="utf-8")
            .replace('output_step = "50 ns"', 'output_step = "100 ns"')
        )
        deck = b"Exact response\nRload out 0 1.23456789k\nCstore out 0 9.87654321n IC=1\n.END\n"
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
            self.assertIn(
                ("inline", "save[index=0]"),
                {(origin.category, ".".join(origin.field)) for origin in voltage.origins},
            )
            self.assertIn(
                ("inline", "initial_state"),
                {(origin.category, ".".join(origin.field)) for origin in voltage.origins},
            )
            self.assertIn(
                ("asset", "Cstore.IC"),
                {(origin.category, ".".join(origin.field)) for origin in voltage.origins},
            )
        finally:
            temporary.cleanup()


if __name__ == "__main__":
    unittest.main()
