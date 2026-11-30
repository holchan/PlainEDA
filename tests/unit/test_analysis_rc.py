"""Literal source, polarity, refusal and pure deck-planning controls for passive RC."""

from __future__ import annotations

import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from decimal import Decimal, getcontext, localcontext
from pathlib import Path

from plaineda.analysis.application import descriptors, plan_deck, resolve_study
from plaineda.application import Context, Registry
from plaineda.board.application import descriptors as board_descriptors
from plaineda.cli import main
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import table
from plaineda.core.resolution import Resolver
from plaineda.footprint.application import descriptors as footprint_descriptors
from plaineda.schematic.application import descriptors as schematic_descriptors
from plaineda.symbol.application import descriptors as symbol_descriptors

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests" / "fixtures" / "analysis" / "rc"
REFERENCE_DECK = (
    b"Capacitor discharge\n"
    b"Rload out 0 1k\n"
    b"Cstore out 0 1n IC=1\n"
    b".OPTIONS NUMDGT=8\n"
    b".TRAN 50ns 5us 0 10ns SKIPBP\n"
    b".PRINT TRAN V(out,0)\n"
    b".END\n"
)


def source_registry() -> Registry:
    return Registry(
        (
            *footprint_descriptors(),
            *symbol_descriptors(),
            *schematic_descriptors(),
            *board_descriptors(),
            *descriptors(),
        )
    )


def context() -> Context:
    return Context(Resolver(()))


class AnalysisRCTests(unittest.TestCase):
    def setUp(self) -> None:
        self.application = source_registry()

    def cli(self, *args: object, status: int = 0) -> dict[str, object]:
        output = io.StringIO()
        with redirect_stdout(output):
            actual = main(["--json", *map(str, args)])
        result = json.loads(output.getvalue())
        self.assertEqual(actual, status, result)
        return result

    def test_invalid_comment_text_is_refused_at_the_asset_physical_line(self) -> None:
        for ending in (b"\r\n", b"\r", b"\n"):
            for invalid, code in (
                ("\u2028".encode(), "CIRCUIT_DECK_INVALID"),
                (b"\x00", "CIRCUIT_DECK_INVALID"),
                (b"\xff", "CIRCUIT_ENCODING_UNSUPPORTED"),
            ):
                deck = ending.join(
                    (
                        b"Capacitor discharge",
                        b"* Notes A" + invalid + b"* Notes B",
                        b"Rload out 0 1k",
                        b"Cstore out 0 1n IC=1",
                        b".END",
                    )
                )
                temporary, root = self._case(deck=deck)
                self.addCleanup(temporary.cleanup)
                study = root / "transient.toml"
                destination = root / "never.cir"
                for args in (
                    ("validate", "--portable", study),
                    ("why", study, "circuit_semantics.resistor.resistance.value"),
                    ("build", study, "--output", destination),
                ):
                    with self.subTest(ending=ending, invalid=invalid, command=args[0]):
                        result = self.cli(*args, status=1)
                        self.assertEqual(result["error"], code)
                        self.assertEqual(result["location"], f"{root / 'discharge.cir'}:line 2")
                        self.assertTrue(result["message"])
                        self.assertTrue(result["remedy"])
                        self.assertFalse(destination.exists())
                        self.assertEqual((root / "discharge.cir").read_bytes(), deck)

    def test_controls_are_refused_in_titles_and_comments(self) -> None:
        controls = (*range(9), 11, 12, *range(14, 32), *range(127, 160), 0x2028, 0x2029)
        for control in controls:
            for prefix, line in ((b"Title", 1), (b"Title\r\n* comment", 2)):
                with self.subTest(control=control, line=line):
                    self._rejected(
                        deck=(
                            prefix + chr(control).encode()
                            + b"\nR1 out 0 1k\nC1 out 0 1n IC=1\n.END"
                        ),
                        code="CIRCUIT_DECK_INVALID",
                        location=f"discharge.cir:line {line}",
                    )

    def test_printable_utf8_mixed_lines_keep_origins_and_roundtrip_bytes(self) -> None:
        deck = (
            b"Capacitor discharge\r\n"
            + "* bench note: 1 \u00b5F\r".encode()
            + b"Rload out 0 1k\nCstore out 0 1n IC=1\r\n.END"
        )
        temporary, root = self._case(deck=deck)
        self.addCleanup(temporary.cleanup)
        study = root / "transient.toml"
        self.cli("validate", "--portable", study)
        for field, line in (("resistor.resistance", 3), ("capacitor.capacitance", 4)):
            output = io.StringIO()
            with redirect_stdout(output):
                status = main(["why", str(study), f"circuit_semantics.{field}.value"])
            self.assertEqual(status, 0, output.getvalue())
            self.assertIn(f"{root / 'discharge.cir'}:line {line}", output.getvalue())
        first = root / "first.cir"
        self.cli("build", study, "--output", first)
        expected = deck.replace(
            b".END",
            b".OPTIONS NUMDGT=8\n.TRAN 50ns 5us 0 10ns SKIPBP\n"
            b".PRINT TRAN V(out,0)\n.END",
        )
        self.assertEqual(first.read_bytes(), expected)
        recovered = root / "recovered"
        self.cli("extract", first, "--output", recovered)
        self.assertEqual((recovered / "circuit.cir").read_bytes(), deck)
        second = root / "second.cir"
        self.cli("build", recovered / "study.toml", "--output", second)
        self.assertEqual(second.read_bytes(), first.read_bytes())
        self.assertEqual((root / "discharge.cir").read_bytes(), deck)

    def _case(
        self, *, manifest: str | None = None, deck: bytes | None = None
    ) -> tuple[tempfile.TemporaryDirectory[str], Path]:
        temporary = tempfile.TemporaryDirectory(prefix="analysis rc source ")
        root = Path(temporary.name) / "study with spaces"
        shutil.copytree(FIXTURE, root)
        if manifest is not None:
            (root / "transient.toml").write_text(manifest, encoding="utf-8")
        if deck is not None:
            (root / "discharge.cir").write_bytes(deck)
        return temporary, root

    def _rejected(
        self,
        *,
        manifest: str | None = None,
        deck: bytes | None = None,
        code: str,
        location: str,
    ) -> None:
        temporary, root = self._case(manifest=manifest, deck=deck)
        try:
            with self.assertRaises(PlainEDAError) as raised:
                self.application.load(root / "transient.toml", context(), portable=True)
            self.assertEqual(raised.exception.diagnostic.code, code)
            self.assertIn(location, raised.exception.diagnostic.location)
            self.assertTrue(
                raised.exception.diagnostic.remedy or raised.exception.diagnostic.message
            )
        finally:
            temporary.cleanup()

    def test_exact_si_values_and_literal_planner_oracle(self) -> None:
        decimal_context = getcontext()
        decimal_context.clear_flags()
        graph = context().resolver.source_graph(portable=True)
        path = context().resolver.select(FIXTURE / "transient.toml", graph)
        study = resolve_study(path, graph)
        self.assertEqual(study.stop.value, Decimal("0.000005"))
        self.assertEqual(study.maximum_step.value, Decimal("0.000000010"))
        self.assertEqual(study.output_step.value, Decimal("0.000000050"))
        self.assertEqual(study.circuit.resistor.resistance.value, Decimal("1000"))
        self.assertEqual(study.circuit.capacitor.capacitance.value, Decimal("1e-9"))
        self.assertEqual(study.circuit.capacitor.initial_voltage.value, Decimal("1"))
        self.assertEqual(study.circuit.resistor_line, 2)
        self.assertEqual(study.circuit.capacitor_line, 3)
        self.assertEqual(study.circuit, replace(study.circuit, resistor_line=4, capacitor_line=2))
        self.assertFalse(any(decimal_context.flags.values()))

        plan = plan_deck(study)
        self.assertEqual(
            plan.directives,
            (
                ".OPTIONS NUMDGT=8",
                ".TRAN 50ns 5us 0 10ns SKIPBP",
                ".PRINT TRAN V(out,0)",
            ),
        )
        self.assertEqual(plan.deck, REFERENCE_DECK)
        self.assertEqual(study.raw_circuit, (FIXTURE / "discharge.cir").read_bytes())

    def test_equilibrium_plan_omits_skipbp_and_keeps_the_original_circuit(self) -> None:
        manifest = (
            (FIXTURE / "transient.toml")
            .read_text(encoding="utf-8")
            .replace('initial_state = "device-initial-conditions"', 'initial_state = "equilibrium"')
        )
        temporary, root = self._case(manifest=manifest)
        try:
            graph = context().resolver.source_graph(portable=True)
            path = context().resolver.select(root / "transient.toml", graph)
            study = resolve_study(path, graph)
            plan = plan_deck(study)
            self.assertEqual(plan.directives[1], ".TRAN 50ns 5us 0 10ns")
            self.assertNotIn(b"SKIPBP", plan.deck)
            self.assertEqual(plan.deck.split(b".OPTIONS")[0], study.raw_circuit.split(b".END")[0])
            self.assertTrue(plan.deck.endswith(b".END\n"))
            self.assertEqual((root / "discharge.cir").read_bytes(), study.raw_circuit)
        finally:
            temporary.cleanup()

    def test_time_range_uses_canonical_seconds_and_preserves_deck_tokens(self) -> None:
        base = (FIXTURE / "transient.toml").read_text(encoding="utf-8")
        for field, original, literal, expected in (
            ("maximum_step", "10 ns", "1e-88 ps", "1e-100"),
            ("maximum_step", "10 ns", "1e-100 s", "1e-100"),
            ("stop", "5 us", "1e103 ps", "1e91"),
            ("stop", "5 us", "1e91 s", "1e91"),
            ("stop", "5 us", "1e112 ps", "1e100"),
        ):
            with self.subTest(field=field, literal=literal):
                temporary, root = self._case(manifest=base.replace(original, literal))
                self.addCleanup(temporary.cleanup)
                study_path = root / "transient.toml"
                self.cli("validate", "--portable", study_path)
                resolver = context().resolver
                graph = resolver.source_graph(portable=True)
                study = resolve_study(resolver.select(study_path, graph), graph)
                quantity = study.maximum_step if field == "maximum_step" else study.stop
                self.assertEqual(quantity.value, Decimal(expected))
                output = root / "scaled.cir"
                self.cli("build", study_path, "--output", output)
                self.assertIn(literal.replace(" ", "").encode(), output.read_bytes())

        for field, original, literal, code in (
            ("maximum_step", "10 ns", "1e-100 ps", "QUANTITY_OUT_OF_RANGE"),
            ("maximum_step", "10 ns", "1e-112 s", "QUANTITY_OUT_OF_RANGE"),
            ("stop", "5 us", "1e113 ps", "QUANTITY_OUT_OF_RANGE"),
            ("maximum_step", "10 ns", "0e-112 s", "INTERVAL_NOT_POSITIVE"),
            ("maximum_step", "10 ns", "-1e-88 ps", "INTERVAL_NOT_POSITIVE"),
            ("maximum_step", "10 ns", "1e-88 PS", "UNKNOWN_UNIT"),
        ):
            with self.subTest(field=field, literal=literal):
                temporary, root = self._case(manifest=base.replace(original, literal))
                self.addCleanup(temporary.cleanup)
                result = self.cli("validate", "--portable", root / "transient.toml", status=1)
                self.assertEqual(result["error"], code)
                self.assertEqual(result["location"], f"{root / 'transient.toml'}:time.{field}")

    def test_quantity_coefficient_limit_is_exact_at_low_decimal_precision(self) -> None:
        base = (FIXTURE / "transient.toml").read_text(encoding="utf-8")
        literal = "1." + "23456789" * 15 + "2345678"
        self.assertEqual(len(literal.replace(".", "")), 128)
        temporary, root = self._case(manifest=base.replace("5 us", literal + " us"))
        self.addCleanup(temporary.cleanup)
        with localcontext() as decimal_context:
            decimal_context.prec = 3
            decimal_context.clear_flags()
            self.cli("validate", "--portable", root / "transient.toml")
            resolver = context().resolver
            graph = resolver.source_graph(portable=True)
            study = resolve_study(resolver.select(root / "transient.toml", graph), graph)
            self.assertEqual(study.stop.value.as_tuple(), Decimal(literal + "e-6").as_tuple())
            self.assertFalse(any(decimal_context.flags.values()))
        self._rejected(
            manifest=base.replace("5 us", literal + "9 s"),
            code="QUANTITY_OUT_OF_RANGE",
            location="time.stop",
        )

    def test_passive_scalars_are_bounded_after_spice_scaling(self) -> None:
        for token, expected in (
            ("1e-101k", "1e-98"),
            ("1e-98", "1e-98"),
            ("1e104mil", "2.54e99"),
            ("1e-103k", "1e-100"),
            ("1e97k", "1e100"),
        ):
            with self.subTest(token=token):
                deck = f"RC scaling\nRload out 0 {token}\nCstore out 0 1 IC=0e-150\n.END\n"
                temporary, root = self._case(deck=deck.encode())
                self.addCleanup(temporary.cleanup)
                with localcontext() as decimal_context:
                    decimal_context.prec = 2
                    decimal_context.clear_flags()
                    inspected = self.application.load(
                        root / "transient.toml", context(), portable=True
                    )
                    circuit = table(inspected.display.require("circuit_semantics"))
                    resistor = table(circuit.require("resistor"))
                    capacitor = table(circuit.require("capacitor"))
                    self.assertEqual(
                        table(resistor.require("resistance")).require("value"), Decimal(expected)
                    )
                    self.assertEqual(
                        table(capacitor.require("initial_voltage")).require("value"), Decimal(0)
                    )
                    self.assertFalse(any(decimal_context.flags.values()))
                output = root / "literal.cir"
                self.cli("build", root / "transient.toml", "--output", output)
                self.assertIn(f"Rload out 0 {token}".encode(), output.read_bytes())
                self.assertIn(b"IC=0e-150", output.read_bytes())

        for resistor, capacitor, code, line in (
            ("1e-104k", "1 IC=0", "CIRCUIT_VALUE_OUT_OF_RANGE", 2),
            ("0e-150", "1 IC=0", "CIRCUIT_VALUE_NOT_POSITIVE", 2),
            ("1", "1e-86f IC=0", "CIRCUIT_VALUE_OUT_OF_RANGE", 3),
            ("1", "1 IC=1e-104k", "CIRCUIT_VALUE_OUT_OF_RANGE", 3),
            ("1" * 129, "1 IC=0", "CIRCUIT_VALUE_OUT_OF_RANGE", 2),
        ):
            with self.subTest(resistor=resistor, capacitor=capacitor):
                self._rejected(
                    deck=(
                        f"RC scaling\nRload out 0 {resistor}\nCstore out 0 {capacitor}\n.END\n"
                    ).encode(),
                    code=code,
                    location=f"discharge.cir:line {line}",
                )

    def test_capacitor_and_ic_literals_use_the_same_exact_scaling(self) -> None:
        deck = b"RC scaling\nRload out 0 1\nCstore out 0 1e-101k IC=-1e104mil\n.END\n"
        temporary, root = self._case(deck=deck)
        self.addCleanup(temporary.cleanup)
        with localcontext() as decimal_context:
            decimal_context.prec = 2
            decimal_context.clear_flags()
            inspected = self.application.load(root / "transient.toml", context(), portable=True)
            circuit = table(inspected.display.require("circuit_semantics"))
            capacitor = table(circuit.require("capacitor"))
            self.assertEqual(
                table(capacitor.require("capacitance")).require("value"), Decimal("1e-98")
            )
            self.assertEqual(
                table(capacitor.require("initial_voltage")).require("value"), Decimal("-2.54e99")
            )
            self.assertFalse(any(decimal_context.flags.values()))
        output = root / "capacitor.cir"
        self.cli("build", root / "transient.toml", "--output", output)
        self.assertIn(b"Cstore out 0 1e-101k IC=-1e104mil", output.read_bytes())

    def test_plan_inserts_before_end_and_preserves_trailing_comments_and_line_endings(self) -> None:
        for ending in (b"\n", b"\r\n", b"\r"):
            deck = ending.join(
                (
                    b"RC trailing comments",
                    b"R1 out 0 1k",
                    b"C1 out 0 1n IC=1",
                    b".END",
                    b"* trailing comment",
                    b"",
                    b"",
                )
            )
            temporary, root = self._case(deck=deck)
            try:
                resolver = context().resolver
                graph = resolver.source_graph(portable=True)
                study = resolve_study(resolver.select(root / "transient.toml", graph), graph)
                plan = plan_deck(study)
                inserted = ending.join(item.encode("ascii") for item in plan.directives) + ending
                with self.subTest(ending=ending):
                    self.assertEqual(plan.deck, deck.replace(b".END", inserted + b".END"))
                    self.assertEqual((root / "discharge.cir").read_bytes(), deck)
            finally:
                temporary.cleanup()

    def test_suffixes_signed_vectors_and_capacitor_polarity_are_preserved(self) -> None:
        manifest = (
            (FIXTURE / "transient.toml")
            .read_text(encoding="utf-8")
            .replace('["V(out,0)"]', '["V(0,out)"]')
        )
        deck = b"Polarity control\nrLOAD OUT 0 2K\ncStore 0 out 1N IC=-2m\n.END\n"
        temporary, root = self._case(manifest=manifest, deck=deck)
        try:
            value = self.application.load(root / "transient.toml", context(), portable=True)
            circuit = value.display.require("circuit_semantics")
            capacitor = table(table(circuit).require("capacitor"))
            self.assertEqual(capacitor.require("positive"), "0")
            self.assertEqual(capacitor.require("negative"), "out")
            self.assertEqual(
                table(capacitor.require("initial_voltage")).require("value"), Decimal("-0.002")
            )
            resistor = table(table(circuit).require("resistor"))
            self.assertEqual(
                table(resistor.require("resistance")).require("value"), Decimal("2000")
            )
            resolver = context().resolver
            graph = resolver.source_graph()
            path = resolver.select(root / "transient.toml", graph)
            study = resolve_study(path, graph)
            self.assertEqual(study.circuit.capacitor.initial_voltage.value, Decimal("-0.002"))
            plan = plan_deck(study)
            self.assertEqual(plan.directives[-1], ".PRINT TRAN V(0,out)")
        finally:
            temporary.cleanup()

    def test_quantity_and_vector_validation_refuses_unbounded_or_ambiguous_authorship(self) -> None:
        base = (FIXTURE / "transient.toml").read_text(encoding="utf-8")
        cases = (
            (
                base.replace('maximum_step = "10 ns"', 'maximum_step = "10 GHz"'),
                "UNIT_DIMENSION_MISMATCH",
                "time.maximum_step",
            ),
            (
                base.replace('maximum_step = "10 ns"', "maximum_step = 10"),
                "UNIT_REQUIRED",
                "time.maximum_step",
            ),
            (
                base.replace('maximum_step = "10 ns"', 'maximum_step = "NaN ns"'),
                "NONFINITE_QUANTITY",
                "time.maximum_step",
            ),
            (
                base.replace('maximum_step = "10 ns"', 'maximum_step = "0 ns"'),
                "INTERVAL_NOT_POSITIVE",
                "time.maximum_step",
            ),
            (
                base.replace('maximum_step = "10 ns"', 'maximum_step = "10 us"'),
                "INTERVAL_EXCEEDS_STOP",
                "time.maximum_step",
            ),
            (
                base.replace('output_step = "50 ns"', 'output_step = "6 us"'),
                "INTERVAL_EXCEEDS_STOP",
                "time.output_step",
            ),
            (
                base.replace('save = ["V(out,0)"]', 'save = ["V(out,0)", "v(OUT,0)"]'),
                "DUPLICATE_SAVE_VECTOR",
                "save[1]",
            ),
            (
                base.replace('save = ["V(out,0)"]', 'save = ["V(missing,0)"]'),
                "SAVE_NODE_NOT_FOUND",
                "save[0]",
            ),
        )
        for manifest, code, location in cases:
            with self.subTest(code=code, location=location):
                self._rejected(manifest=manifest, code=code, location=location)

    def test_circuit_topology_directive_dependency_and_device_refusals_are_located(self) -> None:
        cases = (
            (b".TRAN 1ns 1us\n.END", "COMPETING_ANALYSIS_DIRECTIVE", "line 2"),
            (b".PRINT TRAN V(out,0)\n.END", "COMPETING_ANALYSIS_DIRECTIVE", "line 2"),
            (b".INCLUDE missing.lib\n.END", "UNSUPPORTED_CIRCUIT_DEPENDENCY", "line 2"),
            (b".LIB missing.lib\n.END", "UNSUPPORTED_CIRCUIT_DEPENDENCY", "line 2"),
            (b"L1 out 0 1mH\n.END", "UNSUPPORTED_CIRCUIT_DEVICE", "line 2"),
            (
                b"Rload out 0 {R}\nCstore out 0 1n IC=1\n.END",
                "CIRCUIT_VALUE_INVALID",
                "line 2",
            ),
            (
                b"Rload out 0 1k\nCstore other 0 1n IC=1\n.END",
                "RC_TOPOLOGY_UNSUPPORTED",
                "discharge.cir",
            ),
            (
                b"Rload out 0 1k\nCstore out 0 1n\n.END",
                "CIRCUIT_DEVICE_SYNTAX",
                "line 3",
            ),
        )
        original = (FIXTURE / "discharge.cir").read_bytes()
        for statements, code, location in cases:
            deck = b"RC refusal\n" + statements + b"\n"
            with self.subTest(code=code, deck=deck):
                self._rejected(deck=deck, code=code, location=location)
        self.assertEqual((FIXTURE / "discharge.cir").read_bytes(), original)

    def test_saved_vector_cannot_introduce_another_print_line(self) -> None:
        original = (FIXTURE / "transient.toml").read_text(encoding="utf-8")
        for vector in (
            "V(out,\n0)",
            "V(out,\r0)",
            "V(out,\u20030)",
            "\u2003V(out,0)",
            "V(out,0)\n.PRINT TRAN V(0,out)",
        ):
            temporary, root = self._case(
                manifest=original.replace('["V(out,0)"]', json.dumps([vector]))
            )
            try:
                with self.subTest(vector=vector), self.assertRaises(PlainEDAError) as error:
                    self.application.load(root / "transient.toml", context(), portable=True)
                self.assertIn(
                    error.exception.diagnostic.code, {"SAVE_VECTOR_INVALID", "CIRCUIT_NODE_INVALID"}
                )
                self.assertTrue(error.exception.diagnostic.location.endswith(":save[0]"))
            finally:
                temporary.cleanup()


if __name__ == "__main__":
    unittest.main()
