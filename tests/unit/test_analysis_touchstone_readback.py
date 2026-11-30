"""Public controls for bounded stored two-port results."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import FrozenInstanceError
from decimal import ROUND_UP, Decimal, DefaultContext, Inexact, Rounded, localcontext
from pathlib import Path
from unittest.mock import patch

from plaineda.analysis.readback import ReportError
from plaineda.analysis.touchstone_readback import read
from plaineda.cli import main
from plaineda.core.diagnostics import PlainEDAError

RAW = (
    b"! directional control\n# GHz S RI R +5.0e1\n"
    b"1 0.1 -0.2 0.25 -0.5 0 0.125 -0.3 0.4\n"
    b"1.25 0 0 1 0 0 1 0 0\n"
)


class TouchstoneResultTests(unittest.TestCase):
    def test_input_impedance_diagonals_provenance_and_termination(self):
        raw = b"# GHz S RI R +5.0e1\n1 0 +0.5 0.25 -0.50 0 0.125 -0.5 0\n"
        repeating = "16.666666666666666666666666666666666666666666666667"
        for labels in (b"", b"!Port1::launch\n!Port2::load\n"):
            for off_diagonal in (b"0.25 -0.50 0 0.125", b"-2 3 4 -5"):
                data = labels + raw.replace(b"0.25 -0.50 0 0.125", off_diagonal)
                self.path.write_bytes(data)
                network = read(data)
                for port, expected, flags, columns in (
                    (1, ("30", "40"), (False, False), [2, 3]),
                    (2, (repeating, "0"), (True, False), [8, 9]),
                ):
                    with self.subTest(labels=labels, port=port, off_diagonal=off_diagonal):
                        reading = network.input_impedance(port, Decimal("1e9"))
                        self.assertEqual(reading.value, expected)
                        self.assertEqual(reading.rounded, flags)
                        status, document = self.invoke(
                            "--input-impedance", str(port), "--at", "1 GHz"
                        )
                        self.assertEqual(status, 0, document)
                        self.assertEqual(document["value"], list(expected))
                        self.assertEqual(document["rounded"], list(flags))
                        self.assertEqual(document["selected_port"], port)
                        self.assertEqual(document["terminated_port"], 3 - port)
                        self.assertEqual(document["reference_ohm"], "+5.0e1")
                        self.assertEqual(document["option_line"], 1 + labels.count(b"\n"))
                        self.assertEqual(document["sha256"], hashlib.sha256(data).hexdigest())
                        self.assertEqual(document["sampling"], "derived")
                        self.assertEqual(document["unit"], "ohm")
                        self.assertEqual(document["at_hz"], "1E+9")
                        self.assertEqual(document["phasor_time_convention"], "unspecified")
                        _, stored = self.invoke(f"S{port}{port}", "--at", "1 GHz")
                        self.assertEqual(document["operand"], stored)
                        self.assertEqual(document["operand"]["origin"]["columns"], columns)
                        with localcontext() as context:
                            context.prec = 2
                            context.Emin, context.Emax = -2, 2
                            context.rounding = ROUND_UP
                            context.traps[Inexact] = context.traps[Rounded] = True
                            context.clear_flags()
                            self.assertEqual(network.input_impedance(port, Decimal("1e9")), reading)
                            self.assertFalse(any(context.flags.values()))
                self.assertEqual(self.path.read_bytes(), data)
        self.assertEqual(
            read(raw.replace(b"+5.0e1", b"75")).input_impedance(1, Decimal("1e9")).value,
            ("45", "60"),
        )
        status, human = self.invoke("--input-impedance", "1", "--at", "1 GHz", human=True)
        self.assertEqual(status, 0, human)
        self.assertIn("port 2 assumed terminated in +5.0e1 ohm", human)
        self.assertIn("30 + (40)j ohm", human)

    def test_input_impedance_extremes_and_located_refusals(self):
        raw = b"# Hz S RI R 50\n" + b"".join(
            f"{index} {gamma} 0 0 0 0 0 0 0\n".encode()
            for index, gamma in enumerate(("0", "-1", "1", "0.9999", "2"))
        )
        network = read(raw)
        for hz, expected in ((0, "50"), (1, "0"), (3, "999950"), (4, "-150")):
            self.assertEqual(network.input_impedance(1, Decimal(hz)).value, (expected, "0"))
        with self.assertRaises(ReportError) as caught:
            network.input_impedance(1, Decimal(2))
        self.assertEqual(caught.exception.line, 4)
        self.assertEqual(caught.exception.diagnostic.code, "RESULT_QUANTITY_UNAVAILABLE")
        self.assertIn("singular", caught.exception.diagnostic.message)
        self.assertEqual(network.query("S11", Decimal(2)).value, ("1", "0"))
        for port in (0, 3, True, "1"):
            with self.assertRaises(PlainEDAError) as caught:
                network.input_impedance(port, Decimal(0))
            self.assertEqual(caught.exception.diagnostic.code, "RESULT_QUERY_INVALID")
        self.path.write_bytes(raw)
        _, error = self.invoke("--input-impedance", "1", "--at", "2.5 Hz")
        self.assertEqual(error["error"], "RESULT_FREQUENCY_UNAVAILABLE")
        self.assertIn("2, 3", error["message"])
        extreme = b"# Hz S RI R 1e99\n1 1 1e-99 0 0 0 0 0 0\n"
        self.path.write_bytes(extreme)
        status, stored = self.invoke("S11", "--at", "1 Hz")
        self.assertEqual(status, 0, stored)
        self.assertEqual(stored["value"], ["1", "1e-99"])
        status, error = self.invoke("--input-impedance", "1", "--at", "1 Hz")
        self.assertEqual(status, 1, error)
        self.assertEqual(error["error"], "RESULT_QUANTITY_UNAVAILABLE")
        self.assertEqual(error["location"], f"{self.path}:line 2")
        self.assertIn("imaginary component", error["message"])
        self.assertIn("range", error["message"])
        self.path.write_bytes(extreme + b"2 0 0\n")
        _, error = self.invoke("--input-impedance", "1", "--at", "1 Hz")
        self.assertEqual(error["error"], "RESULT_TOUCHSTONE_INVALID")
        self.assertEqual(error["location"], f"{self.path}:line 3")

    def test_input_impedance_cli_rejects_conflicting_queries_and_other_formats(self):
        for args in (
            ("S11", "--input-impedance", "1", "--at", "1 GHz"),
            ("--input-impedance", "1"),
            ("--input-impedance", "3", "--at", "1 GHz"),
            ("--input-impedance", "1", "--at", "1 GHz", "--at-hz", "1e9"),
            ("--input-impedance", "1", "--coordinates"),
            ("--input-impedance", "1", "--voltage", "a", "b", "--at", "1 GHz"),
        ):
            status, error = self.invoke(*args)
            self.assertEqual(status, 1, error)
            self.assertEqual(error["error"], "RESULT_QUERY_INVALID")
        fixtures = Path(__file__).resolve().parents[1] / "fixtures" / "analysis"
        for fixture in (fixtures / "csdf" / "osc-excerpt.csd", fixtures / "pspice-ac-print"):
            if fixture.is_dir():
                fixture = next(fixture.rglob("*.out"))
            self.path = fixture
            status, error = self.invoke("--input-impedance", "1", "--at", "1 GHz")
            self.assertEqual(status, 1, error)
            self.assertEqual(error["error"], "RESULT_QUERY_INVALID")

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="two port result ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "network.s2p"
        self.path.write_bytes(RAW)

    def invoke(self, *args, human=False):
        stream = io.StringIO()
        with redirect_stdout(stream):
            status = main([*([] if human else ["--json"]), "result", str(self.path), *args])
        return status, stream.getvalue() if human else json.loads(stream.getvalue())

    def test_inventory_and_nonreciprocal_matrix_preserve_basis_tokens_and_columns(self):
        status, inv = self.invoke()
        self.assertEqual(status, 0, inv)
        self.assertEqual(
            inv,
            {
                "sha256": hashlib.sha256(RAW).hexdigest(),
                "quantities": dict.fromkeys(("S11", "S21", "S12", "S22"), "1"),
                "ports": [None, None],
                "reference_ohm": "+5.0e1",
                "frequency_unit": "GHZ",
                "samples": 2,
                "option_line": 2,
                "matrix_axes": ["outgoing", "incident"],
                "phasor_time_convention": "unspecified",
                "solver_samples": "unknown",
            },
        )
        for entry, pair, columns in (
            ("S11", ["0.1", "-0.2"], [2, 3]),
            ("S21", ["0.25", "-0.5"], [4, 5]),
            ("S12", ["0", "0.125"], [6, 7]),
            ("S22", ["-0.3", "0.4"], [8, 9]),
        ):
            with self.subTest(entry=entry):
                status, sample = self.invoke(entry, "--at", "1 GHz")
                self.assertEqual(status, 0, sample)
                self.assertEqual({key: sample[key] for key in inv}, inv)
                self.assertEqual(sample["value"], pair)
                self.assertEqual(sample["unit"], "1")
                self.assertEqual(sample["encoding"], "real-imaginary")
                self.assertEqual(sample["frequency_token"], "1")
                self.assertEqual(sample["at_hz"], "1E+9")
                self.assertEqual(sample["sampling"], "stored-export")
                self.assertEqual(sample["outgoing_port"], int(entry[1]))
                self.assertEqual(sample["incident_port"], int(entry[2]))
                self.assertEqual(sample["origin"], {"data_line": 3, "columns": columns})
                self.assertEqual(
                    [RAW.splitlines()[2].split()[c - 1].decode() for c in columns], pair
                )
        status, human = self.invoke("S21", "--at", "1 GHz", human=True)
        self.assertEqual(status, 0, human)
        for token in ("S21", "0.25", "-0.5", "j"):
            self.assertIn(token, human)
        self.assertEqual(self.path.read_bytes(), RAW)

    def test_labels_are_display_only_and_matrix_transpose_is_observable(self):
        labeled = b"!Port1::net1\n!Port2::net1\n" + RAW
        self.path.write_bytes(labeled)
        status, original = self.invoke("S21", "--at", "1 GHz")
        self.assertEqual(status, 0, original)
        self.assertEqual(original["ports"], ["Port1::net1", "Port2::net1"])
        self.assertEqual(original["origin"], {"data_line": 5, "columns": [4, 5]})
        self.assertEqual(original["phasor_time_convention"], "unspecified")
        self.assertEqual(original["solver_samples"], "unknown")
        transposed = labeled.replace(b"0.25 -0.5 0 0.125", b"0 0.125 0.25 -0.5")
        self.path.write_bytes(transposed)
        _, changed = self.invoke("S21", "--at", "1 GHz")
        self.assertEqual(changed["value"], ["0", "0.125"])
        self.assertNotEqual(changed["sha256"], original["sha256"])
        self.assertNotIn("contacts", changed)
        self.assertNotIn("terminals", changed)

    def test_all_rows_and_late_basis_are_validated_before_serving_any_sample(self):
        cases = [
            (RAW.replace(b"# GHz S RI R +5.0e1", b""), 3),
            (RAW.replace(b"RI", b"MA"), 2),
            (RAW.replace(b" S ", b" Y "), 2),
            (RAW.replace(b"GHz", b"THz"), 2),
            (RAW.replace(b"+5.0e1", b"0"), 2),
            (RAW.replace(b"+5.0e1", b"-50"), 2),
            (RAW.replace(b"+5.0e1", b"50 75"), 2),
            (RAW + b"# Hz S RI R 50\n", 5),
            (RAW + b"2 0 0\n", 5),
            (RAW + b"1.25 0 0 0 0 0 0 0 0\n", 5),
            (RAW + b"0 0 0 0 0 0 0 0 0\n", 5),
            (RAW.replace(b"1.25", b"-1.25"), 4),
            (RAW.replace(b"0.125", b"NaN"), 3),
            (RAW.replace(b"0.125", b"Infinity"), 3),
            (RAW.replace(b"0.125", b"1_0"), 3),
            (RAW.replace(b"0.125", b"1e999999999"), 3),
            (RAW.replace(b"0.125", b"1" * 129), 3),
            (RAW.replace(b"0.125", b"1" * 161), 3),
            (RAW + b"! Port Impedance 50 0 75 0\n", 5),
            (RAW + b"! Gamma 0 0\n", 5),
            (RAW + b"! mixed-mode data\n", 5),
            (RAW + b"[Two-Port Data Order] 12_21\n", 5),
            (b"!TouchstoneFormatFlag = 2\n" + RAW, 1),
            (b"!TouchstoneFormatFlag = 1\n!TouchstoneFormatFlag = 1\n" + RAW, 2),
            (b"!Port1::input\n" + RAW, 3),
            (b"!Port2::output\n" + RAW, 1),
            (RAW + b"!Port1::late\n", 5),
            (RAW + b"! opaque \xff\n", 5),
            (RAW + b"! opaque \x00\n", 5),
            (b"# Hz S RI R 50\n", 1),
            (b"", 1),
        ]
        for raw, line in cases:
            with self.subTest(raw=raw[-80:]):
                self.path.write_bytes(raw)
                status, error = self.invoke("S21", "--at", "1 GHz")
                self.assertEqual(status, 1, error)
                self.assertEqual(error["error"], "RESULT_TOUCHSTONE_INVALID")
                self.assertEqual(error["location"], f"{self.path}:line {line}")
                self.assertTrue(error["remedy"])
                self.assertEqual(self.path.read_bytes(), raw)

    def test_neighbors_missing_quantities_and_cli_argument_refusals(self):
        for at, neighbors in (("1.1 GHz", "1E+9, 1.25E+9"), ("0 Hz", "1E+9"), ("2 GHz", "1.25E+9")):
            status, error = self.invoke("S21", "--at", at)
            self.assertEqual(status, 1, error)
            self.assertEqual(error["error"], "RESULT_FREQUENCY_UNAVAILABLE")
            self.assertTrue(error["message"].endswith(neighbors), error)
        for args, code in (
            (("S31", "--at", "1 GHz"), "RESULT_QUANTITY_UNAVAILABLE"),
            (("s21", "--at", "1 GHz"), "RESULT_QUANTITY_UNAVAILABLE"),
            (("S21",), "RESULT_QUERY_INVALID"),
            (("--at", "1 GHz"), "RESULT_QUERY_INVALID"),
            (("S21", "--at", "1 GHz", "--at-hz", "1e9"), "RESULT_QUERY_INVALID"),
            (("S21", "--at", "NaN Hz"), "RESULT_FREQUENCY_UNAVAILABLE"),
            (("S21", "--at", "-1 Hz"), "RESULT_FREQUENCY_UNAVAILABLE"),
            (("S21", "--at", "1e100 Hz"), "RESULT_FREQUENCY_UNAVAILABLE"),
        ):
            status, error = self.invoke(*args)
            self.assertEqual(status, 1, error)
            self.assertEqual(error["error"], code)
            self.assertIn(str(self.path), error["location"])

    def test_exact_units_zero_and_decimal_context_independence(self):
        precise = RAW.replace(b"1 0.1", b"1.00000000000000000000000000001 0.1")
        self.path.write_bytes(precise)
        with localcontext() as context:
            context.prec = 2
            context.Emin, context.Emax = -2, 2
            context.rounding = ROUND_UP
            context.traps[Inexact] = context.traps[Rounded] = True
            context.clear_flags()
            for at in (
                "1.00000000000000000000000000001 GHz",
                "1000.00000000000000000000000001 MHz",
                "1000000.00000000000000000000001 kHz",
                "1000000000.00000000000000000001 Hz",
            ):
                status, sample = self.invoke("S21", "--at", at)
                self.assertEqual(status, 0, sample)
                self.assertEqual(
                    Decimal(sample["at_hz"]), Decimal("1000000000.00000000000000000001")
                )
            self.assertFalse(any(context.flags.values()))
        for unit, freq in (
            (b"Hz", b"1000000000"),
            (b"kHz", b"1000000"),
            (b"MHz", b"1000"),
            (b"GHz", b"1"),
        ):
            self.path.write_bytes(
                b"# " + unit + b" S RI R 50\n" + freq + b" 0 0 0.25 -0.5 0 0.125 0 0\n"
            )
            status, sample = self.invoke("S21", "--at-hz", "1e9")
            self.assertEqual(status, 0, sample)
            self.assertEqual(sample["value"], ["0.25", "-0.5"])
        self.path.write_bytes(b"# Hz S RI R 50\n0 0 0 0 0 0 0 0 0\n")
        status, sample = self.invoke("S21", "--at", "0 Hz")
        self.assertEqual(status, 0, sample)
        self.assertEqual(sample["frequency_token"], "0")
        defaults = DefaultContext.copy()
        try:
            DefaultContext.traps[Inexact] = DefaultContext.traps[Rounded] = True
            self.assertEqual(
                read(precise).query("S21", Decimal("1000000000.00000000000000000001")).value,
                ("0.25", "-0.5"),
            )
        finally:
            DefaultContext.traps = defaults.traps

    def test_snapshot_frozen_values_file_replacement_and_relocation(self):
        network = read(RAW)
        sample = network.query("S21", Decimal("1e9"))
        for target, field, value in (
            (network, "raw", b""),
            (network.basis, "reference", "75"),
            (network.rows[0], "tokens", ()),
            (sample, "quantity", "S12"),
        ):
            with self.assertRaises(FrozenInstanceError):
                setattr(target, field, value)
        hash(network)
        hash(sample)
        calls = []
        original = Path.read_bytes

        def replace_after_capture(path):
            raw = original(path)
            if path == self.path:
                calls.append(path)
                path.write_bytes(b"changed after capture")
            return raw

        with patch.object(Path, "read_bytes", replace_after_capture):
            status, saved = self.invoke("S21", "--at", "1 GHz")
        self.assertEqual(status, 0, saved)
        self.assertEqual(calls, [self.path])
        self.assertEqual(saved["sha256"], hashlib.sha256(RAW).hexdigest())
        self.assertEqual(saved["value"], ["0.25", "-0.5"])
        self.assertEqual(self.path.read_bytes(), b"changed after capture")
        self.path.write_bytes(RAW)
        relocated = self.root / "relocated files" / "renamed export.data"
        relocated.parent.mkdir()
        shutil.move(self.path, relocated)
        self.path = relocated
        _, moved = self.invoke("S21", "--at", "1 GHz")
        self.assertEqual(moved, saved)
        for ending in (b"\r\n", b"\r"):
            raw = RAW.replace(b"\n", ending)
            self.path.write_bytes(raw)
            status, moved = self.invoke("S21", "--at", "1 GHz")
            self.assertEqual(status, 0, moved)
            self.assertEqual(moved.pop("sha256"), hashlib.sha256(raw).hexdigest())
            self.assertEqual(moved, {k: v for k, v in saved.items() if k != "sha256"})
            self.assertEqual(self.path.read_bytes(), raw)

    def test_bounds_controls_and_read_failure_are_explicit(self):
        for raw in (
            b" " * (16 * 1024 * 1024 + 1),
            RAW + b"! hidden\x0bcontrol\n",
            RAW + b"! hidden\x0ccontrol\n",
            RAW + b"! hidden\x7fcontrol\n",
        ):
            self.path.write_bytes(raw)
            status, error = self.invoke()
            self.assertEqual(status, 1, error)
            self.assertEqual(error["error"], "RESULT_TOUCHSTONE_INVALID")
        self.path.unlink()
        status, error = self.invoke()
        self.assertEqual(status, 1, error)
        self.assertEqual(error["error"], "RESULT_READ_FAILED")

    def test_matrix_limit_refuses_the_complete_overflowing_snapshot(self):
        raw = b"# Hz S RI R 50\n" + b"".join(
            f"{i} 0 0 0 0 0 0 0 0\n".encode() for i in range(100001)
        )
        self.path.write_bytes(raw)
        status, error = self.invoke("S21", "--at", "0 Hz")
        self.assertEqual(status, 1, error)
        self.assertEqual(error["error"], "RESULT_TOUCHSTONE_INVALID")
        self.assertIn("maximum 100000", error["message"])
        self.assertEqual(error["location"], f"{self.path}:line 100002")
        self.assertEqual(self.path.read_bytes(), raw)
