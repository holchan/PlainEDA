"""Public AC Print snapshot, exact lookup, layout and refusal controls."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import FrozenInstanceError
from decimal import ROUND_UP, Decimal, DefaultContext, Inexact, Rounded, localcontext
from itertools import combinations
from pathlib import Path
from unittest.mock import patch

from plaineda.analysis.pspice_readback import ReportError, parse_frequency, read, sweep_hz
from plaineda.cli import main
from plaineda.core.document import canonical_json

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "analysis" / "pspice-ac-print"
CURRENT = "1.000E+03   1.906E-03   1.766E+01"
VOLTAGE = "1.000E+03   3.033E-01  -7.234E+01"
HEADING = "VM(OUT)     VP(OUT)"
VALUES = {
    "VM(OUT)": ("3.033E-01", "V"),
    "VP(OUT)": ("-7.234E+01", "deg"),
    "IM(V_PRINT4)": ("1.906E-03", "A"),
    "IP(V_PRINT4)": ("1.766E+01", "deg"),
}


class ACPrintResultTests(unittest.TestCase):
    def test_frequency_bounds_apply_to_normalized_hz(self) -> None:
        for unit, shift in (("Hz", 0), ("kHz", 3), ("MHz", 6), ("GHz", 9)):
            for order in (-99, -97, 99):
                with self.subTest(unit=unit, order=order):
                    self.assertEqual(
                        parse_frequency(f"1e{order - shift} {unit}"), Decimal(f"1e{order}")
                    )
            for order in (-100, 100):
                with self.subTest(refused_unit=unit, order=order), self.assertRaises(ReportError):
                    parse_frequency(f"1e{order - shift} {unit}")
        self.assertEqual(sweep_hz("0." + "0" * 99 + "1k", 1), Decimal("1e-97"))
        endpoint = b"0." + b"0" * 96 + b"1"
        raw = self.single.replace(b"1.000E+03", b"1.000E-97").replace(
            b".AC DEC 1 1k 1k", b".AC DEC 1 " + endpoint + b" " + endpoint
        )
        self.path.write_bytes(raw)
        status, sample = self.invoke("VM(OUT)", "--at", "1e-100 kHz")
        self.assertEqual(status, 0, sample)
        self.assertEqual(sample["at_hz"], "1.000E-97")
        self.assertEqual(self.path.read_bytes(), raw)

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="saved AC report ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "renamed report.out"
        self.single = (FIXTURES / "single.out").read_bytes().replace(b"\r\n", b"\n")
        self.sweep = (FIXTURES / "sweep.out").read_bytes().replace(b"\r\n", b"\n")

    def invoke(self, *arguments: str, human: bool = False):
        stream = io.StringIO()
        with (
            patch.dict(sys.modules, {"plaineda.adapters": None, "plaineda.native": None}),
            redirect_stdout(stream),
        ):
            status = main([*([] if human else ["--json"]), "result", str(self.path), *arguments])
        output = stream.getvalue()
        return status, output if human else json.loads(output)

    def repeated(self, *, stop: str = "1000.7", count: int = 4) -> bytes:
        raw = self.single.replace(b".AC DEC 1 1k 1k", f".AC DEC 10000 1000 {stop}".encode())
        frequencies = ("1.000E+03", "1.000E+03", "1.000E+03", "1.001E+03")
        phases = ("-7.234E+01", "-7.100E+01", "-6.900E+01", "-6.800E+01")
        for original in (CURRENT, VOLTAGE):
            rows = []
            for i in range(count):
                tokens = original.split()
                tokens[0] = ("+" if original == VOLTAGE and i == 1 else "") + frequencies[i]
                if original == VOLTAGE:
                    tokens[2] = phases[i]
                rows.append("   ".join(tokens))
            raw = raw.replace(original.encode(), "\n".join(rows).encode())
        return raw

    def test_repeated_coordinates_and_quantity_specific_line_samples(self) -> None:
        raw = self.repeated()
        self.path.write_bytes(raw)
        report = read(self.path.read_bytes())
        status, inventory = self.invoke()
        self.assertEqual(status, 0, inventory)
        self.assertEqual(inventory["sweep"]["samples"], 4)
        status, coordinates = self.invoke("--coordinates")
        self.assertEqual(status, 0, coordinates)
        current, voltage = coordinates["series"]
        self.assertEqual([r["line"] for r in current["records"]], [94, 95, 96, 97])
        self.assertEqual([r["line"] for r in voltage["records"]], [114, 115, 116, 117])
        self.assertEqual(voltage["records"][1]["token"], "+1.000E+03")
        status, human = self.invoke("--coordinates", human=True)
        self.assertEqual(status, 0, human)
        self.assertIn("+1.000E+03 Hz  (line 115)", human)
        for name, lines in (("VP(OUT)", (114, 115, 116)), ("IM(V_PRINT4)", (94, 95, 96))):
            # Current readings coincide; frequency ambiguity still retains all rows.
            with self.subTest(name=name), self.assertRaises(ReportError) as caught:
                report.query(name, Decimal(1000))
            self.assertEqual(caught.exception.diagnostic.code, "RESULT_FREQUENCY_AMBIGUOUS")
            self.assertEqual(caught.exception.line, lines[0])
            status, error = self.invoke(name, "--at", "1 kHz")
            self.assertEqual(status, 1, error)
            self.assertEqual(error["error"], "RESULT_FREQUENCY_AMBIGUOUS")
            self.assertEqual(error["location"], f"{self.path}:line {lines[0]}")
            self.assertIn(", ".join(map(str, lines)), error["message"])
            self.assertIn("--line", error["remedy"])
            for line in lines:
                status, sample = self.invoke(name, "--line", str(line))
                self.assertEqual(status, 0, sample)
                self.assertEqual(
                    json.loads(canonical_json(report.query_line(name, line).document())), sample
                )
        selected = report.query_line("VP(OUT)", 115)
        self.assertEqual(
            (selected.value, selected.unit, selected.at_hz, selected.column),
            ("-7.100E+01", "deg", "+1.000E+03", 3),
        )
        self.assertEqual(
            (selected.request_line, selected.heading_line, selected.data_line), (43, 111, 115)
        )
        status, human = self.invoke("VP(OUT)", "--line", "115", human=True)
        self.assertEqual(status, 0, human)
        self.assertIn("data line 115", human)
        last = report.query("VP(OUT)", Decimal(1001))
        self.assertEqual(last, report.query_line("VP(OUT)", 117))
        status, by_hz = self.invoke("VP(OUT)", "--at", "1.001 kHz")
        self.assertEqual(status, 0, by_hz)
        status, by_line = self.invoke("VP(OUT)", "--line", "117")
        self.assertEqual(status, 0, by_line)
        self.assertEqual(by_hz, by_line)
        with self.assertRaises(ReportError) as caught:
            report.query("VP(OUT)", Decimal("1000.2"))
        self.assertEqual(caught.exception.diagnostic.code, "RESULT_FREQUENCY_UNAVAILABLE")
        status, error = self.invoke("VP(OUT)", "--at", "1000.2 Hz")
        self.assertEqual(status, 1, error)
        self.assertEqual(error["error"], "RESULT_FREQUENCY_UNAVAILABLE")
        self.assertIn("1.000E+03, 1.001E+03", error["message"])
        self.assertEqual(self.path.read_bytes(), raw)

    def test_repeated_grid_count_intervals_axes_and_complete_validation(self) -> None:
        valid = self.repeated(stop="1000.49", count=3)
        self.path.write_bytes(valid)
        self.assertEqual(len(read(valid).tables[0].rows), 3)
        status, sample = self.invoke("VP(OUT)", "--line", "115")
        self.assertEqual(status, 0, sample)
        short = self.repeated(stop="1000.49", count=2)
        directive = short[: short.index(b".AC DEC")].count(b"\n") + 1
        # Keep the first coordinate; move the second and third in both tables.
        invalid_grid = self.repeated().split(b"\n")
        for line in (95, 96, 115, 116):
            invalid_grid[line - 1] = invalid_grid[line - 1].replace(b"1.000E+03", b"1.001E+03")
        bad = b"\n".join(invalid_grid)
        unequal = self.repeated().replace(b"+1.000E+03", b"+1.001E+03")
        unequal_count = self.repeated().replace(b"+1.000E+03   3.033E-01   -7.100E+01\n", b"")
        for raw, line, fragment in (
            (short, directive, "row count"),
            (bad, 95, "DEC grid"),
            (unequal, 116, "nondecreasing"),
            (unequal_count, 111, "different frequency"),
            (self.repeated(stop="1000.49"), directive, "sweep endpoint"),
        ):
            self.refused(raw, fragment=fragment, line=line)
            status, error = self.invoke("VP(OUT)", "--line", "115")
            self.assertEqual(status, 1, error)
            self.assertEqual(error["error"], "RESULT_PRINT_INVALID")
            self.assertEqual(error["location"], f"{self.path}:line {line}")

    def count_refused(self, raw: bytes, *, line: int, fragment: str) -> None:
        self.refused(raw, fragment=fragment, line=line)
        for arguments in (
            ("--coordinates",),
            ("VP(OUT)", "--at", "1 kHz"),
            ("VP(OUT)", "--line", "111"),
        ):
            status, error = self.invoke(*arguments)
            self.assertEqual(status, 1, error)
            self.assertEqual(error["error"], "RESULT_PRINT_INVALID")
            self.assertEqual(error["location"], f"{self.path}:line {line}")
            self.assertIn(fragment, error["message"])
            self.assertEqual(self.path.read_bytes(), raw)

    def test_missing_nominal_rows_refuse_all_public_reads_at_directive(self) -> None:
        raw = self.single.replace(b".AC DEC 1 1k 1k", b".AC DEC 10000 1000 1000.49")
        self.count_refused(raw, line=25, fragment="another nominal point")
        complete = raw.replace(b"1000 1000.49", b"1000 1000")
        self.path.write_bytes(complete)
        sample = read(self.path.read_bytes()).query("VP(OUT)", Decimal(1000))
        self.assertEqual((sample.value, sample.data_line), ("-7.234E+01", 111))
        status, result = self.invoke("VP(OUT)", "--at", "1 kHz")
        self.assertEqual(status, 0, result)
        self.assertEqual((result["value"], result["origin"]["data_line"]), (sample.value, 111))
        self.assertEqual(self.path.read_bytes(), complete)

    def test_surplus_nominal_rows_locate_first_excess_and_stop_control(self) -> None:
        raw = self.single.replace(b".AC DEC 1 1k 1k", b".AC DEC 10000 1000.5 1000.5")
        for original in (CURRENT, VOLTAGE):
            second = original.replace("1.000E+03", "1.001E+03")
            if original == VOLTAGE:
                second = second.replace("-7.234E+01", "-6.000E+01")
            raw = raw.replace(original.encode(), (original + "\n" + second).encode())
        self.count_refused(raw, line=95, fragment="surplus")
        self.count_refused(self.repeated(stop="1000", count=3), line=95, fragment="surplus")
        complete = raw.replace(b"1000.5 1000.5", b"1000.5 1000.8")
        self.path.write_bytes(complete)
        report = read(self.path.read_bytes())
        sample = report.query("VP(OUT)", Decimal(1001))
        self.assertEqual((sample.value, sample.data_line), ("-6.000E+01", 113))
        self.assertEqual(sample, report.query_line("VP(OUT)", 113))
        status, result = self.invoke("VP(OUT)", "--at", "1.001 kHz")
        self.assertEqual(status, 0, result)
        self.assertEqual((result["value"], result["origin"]["data_line"]), (sample.value, 113))
        with self.assertRaises(ReportError) as caught:
            report.query("VP(OUT)", Decimal("1000.5"))
        self.assertEqual(caught.exception.diagnostic.code, "RESULT_FREQUENCY_UNAVAILABLE")
        status, error = self.invoke("VP(OUT)", "--at", "1000.5 Hz")
        self.assertEqual(status, 1, error)
        self.assertEqual(error["error"], "RESULT_FREQUENCY_UNAVAILABLE")
        self.assertIn("1.000E+03, 1.001E+03", error["message"])
        self.assertEqual(self.path.read_bytes(), complete)

    def test_exact_count_boundary_preserves_caller_context_and_flags(self) -> None:
        raw = self.single.replace(b".AC DEC 1 1k 1k", b".AC DEC 1 100 1000")
        for original in (CURRENT, VOLTAGE):
            raw = raw.replace(
                original.encode(),
                (original.replace("1.000E+03", "1.000E+02") + "\n" + original).encode(),
            )
        for hostile in (False, True):
            with self.subTest(hostile=hostile), localcontext() as context:
                if hostile:
                    context.prec = 2
                    context.traps[Inexact] = True
                    context.traps[Rounded] = True
                context.clear_flags()
                settings = (context.prec, context.rounding, context.traps.copy())
                self.path.write_bytes(raw)
                report = read(self.path.read_bytes())
                self.assertEqual(len(report.tables[0].rows), 2)
                self.assertEqual(report.query("VP(OUT)", Decimal(1000)).data_line, 113)
                status, result = self.invoke("VP(OUT)", "--at", "1 kHz")
                self.assertEqual(status, 0, result)
                near = raw.replace(b"100 1000", b"100 999.9999999999999999999999999999")
                self.count_refused(near, line=95, fragment="surplus")
                # Fractional nominal grid arithmetic also remains isolated from caller traps.
                repeated = read(self.repeated(stop="1000.49", count=3))
                self.assertEqual(repeated.query_line("VP(OUT)", 114).value, "-7.100E+01")
                self.assertEqual((context.prec, context.rounding, context.traps), settings)
                self.assertFalse(any(context.flags.values()))

    def test_line_selector_validation_and_format_restrictions(self) -> None:
        raw = self.repeated()
        self.path.write_bytes(raw)
        report = read(raw)
        for line in (0, -1, True, False, 1.5, "115", None, 94, 111, 118):
            with self.subTest(line=line), self.assertRaises(ReportError) as caught:
                report.query_line("VP(OUT)", line)
            self.assertEqual(caught.exception.diagnostic.code, "RESULT_QUERY_INVALID")
        for arguments in (
            ("--line", "115"),
            *(
                ("VP(OUT)", "--line", line)
                for line in ("0", "-1", "1.5", "True", "94", "111", "118", "9" * 5000)
            ),
            ("VP(OUT)", "--line", "115", "--at", "1 kHz"),
            ("VP(OUT)", "--line", "115", "--at-hz", "1000"),
            ("VP(OUT)", "--line", "115", "--at-s", "0"),
            ("VP(OUT)", "--line", "115", "--voltage", "a", "b"),
            ("VP(OUT)", "--line", "115", "--events"),
            ("VP(OUT)", "--line", "115", "--input-impedance", "1"),
            ("VP(OUT)", "--line", "115", "--coordinates"),
        ):
            with self.subTest(arguments=arguments):
                status, error = self.invoke(*arguments)
                self.assertEqual(status, 1, error)
                self.assertEqual(error["error"], "RESULT_QUERY_INVALID")
        with self.assertRaises(ReportError) as caught:
            report.query_line("VP(MISSING)", 115)
        self.assertEqual(caught.exception.diagnostic.code, "RESULT_QUANTITY_UNAVAILABLE")
        status, error = self.invoke("VP(MISSING)", "--line", "115")
        self.assertEqual(status, 1, error)
        self.assertEqual(error["error"], "RESULT_QUANTITY_UNAVAILABLE")
        self.assertEqual(self.path.read_bytes(), raw)
        export = self.root / "network.s2p"
        export.write_bytes(b"# GHz S RI R 50\n1 0 0 0.25 -0.5 0 0.125 0 0\n")
        for fixture, quantity in (
            (FIXTURES.parent / "csdf" / "osc-excerpt.csd", "W(R1)"),
            (export, "S21"),
        ):
            with self.subTest(fixture=fixture):
                shutil.copyfile(fixture, self.path)
                copied = self.path.read_bytes()
                status, error = self.invoke(quantity, "--line", "3")
                self.assertEqual(status, 1, error)
                self.assertEqual(error["error"], "RESULT_QUERY_INVALID")
                self.assertEqual(self.path.read_bytes(), copied)

    def refused(self, raw: bytes, *, fragment: str = "", line: int | None = None) -> None:
        with self.assertRaises(ReportError) as caught:
            read(raw)
        self.assertEqual(caught.exception.diagnostic.code, "RESULT_PRINT_INVALID")
        if line is not None:
            self.assertEqual(caught.exception.line, line)
        self.path.write_bytes(raw)
        status, data = self.invoke()
        self.assertEqual(status, 1, data)
        self.assertEqual(data["error"], "RESULT_PRINT_INVALID", data)
        self.assertIn(f"{self.path}:line ", data["location"])
        self.assertGreaterEqual(int(data["location"].rsplit(" ", 1)[1]), 1)
        if line is not None:
            self.assertEqual(data["location"], f"{self.path}:line {line}")
        self.assertIn(fragment, data["message"])
        self.assertTrue(data["remedy"])
        self.assertEqual(self.path.read_bytes(), raw)

    def test_frequency_rounding_intervals_preserve_exact_recorded_lookup(self) -> None:
        for hostile in (False, True):
            with self.subTest(hostile=hostile), localcontext() as context:
                if hostile:
                    context.prec = 2
                    context.Emin = -2
                    context.Emax = 2
                    context.rounding = ROUND_UP
                    context.traps[Inexact] = True
                    context.traps[Rounded] = True
                context.clear_flags()
                for hz, token, accepted in (
                    ("999.6", "1.000E+03", False),
                    ("999.6", "9.996E+02", True),
                    ("999.549", "9.996E+02", False),
                    ("999.55", "9.996E+02", True),
                    ("999.65", "9.996E+02", True),
                    ("999.651", "9.996E+02", False),
                    ("1000", "+1.000E+03", True),
                    ("999.949", "1.000E+03", False),
                    ("999.95", "1.000E+03", True),
                    ("999.96", "1.000E+03", True),
                    ("1000.5", "1.000E+03", True),
                    ("1000.501", "1.000E+03", False),
                ):
                    with self.subTest(hz=hz, token=token):
                        raw = self.single.replace(
                            b".AC DEC 1 1k 1k", f".AC DEC 1 {hz} {hz}".encode()
                        ).replace(b"1.000E+03", token.encode())
                        data_line = raw[: raw.index(token.encode())].count(b"\n") + 1
                        if not accepted:
                            self.refused(raw, fragment="DEC grid", line=data_line)
                            continue
                        report = read(raw)
                        sample = report.query("VP(OUT)", Decimal(token))
                        expected_line = raw[: raw.index(b"-7.234E+01")].count(b"\n") + 1
                        self.assertEqual(sample.value, "-7.234E+01")
                        self.assertEqual(sample.unit, "deg")
                        self.assertEqual(sample.at_hz, token)
                        self.assertEqual(sample.data_line, expected_line)
                        self.path.write_bytes(raw)
                        status, data = self.invoke("VP(OUT)", "--at", f"{token} Hz")
                        self.assertEqual(status, 0, data)
                        self.assertEqual(data["value"], sample.value)
                        self.assertEqual(data["at_hz"], token)
                        self.assertEqual(data["origin"]["data_line"], expected_line)
                        if hz == "999.96":
                            self.assertEqual(report.tables[0].rows[0].frequency, Decimal(1000))
                            with self.assertRaises(ReportError) as caught:
                                report.query("VP(OUT)", Decimal(hz))
                            self.assertEqual(
                                caught.exception.diagnostic.code, "RESULT_FREQUENCY_UNAVAILABLE"
                            )
                            status, data = self.invoke("VP(OUT)", "--at", f"{hz} Hz")
                            self.assertEqual(status, 1, data)
                            self.assertEqual(data["error"], "RESULT_FREQUENCY_UNAVAILABLE")
                        self.assertEqual(self.path.read_bytes(), raw)
                self.assertEqual(len(read(self.sweep).tables[0].rows), 401)
                self.path.write_bytes(self.sweep)
                status, data = self.invoke()
                self.assertEqual(status, 0, data)
                self.assertEqual(data["sweep"]["samples"], 401)
                self.assertFalse(any(context.flags.values()))

    def test_frequency_endpoint_and_both_table_spellings_are_validated(self) -> None:
        for hostile in (False, True):
            with self.subTest(hostile=hostile), localcontext() as context:
                if hostile:
                    context.prec = 2
                    context.rounding = ROUND_UP
                    context.traps[Inexact] = True
                    context.traps[Rounded] = True
                context.clear_flags()
                raw = self.single.replace(b".AC DEC 1 1k 1k", b".AC DEC 1 100 999.6")
                for row in (CURRENT, VOLTAGE):
                    raw = raw.replace(
                        row.encode(), (row.replace("1.000E+03", "1.000E+02") + "\n" + row).encode()
                    )
                directive_line = raw[: raw.index(b".AC DEC")].count(b"\n") + 1
                self.refused(raw, fragment="sweep endpoint", line=directive_line)
                valid = raw.replace(b"100 999.6", b"100 1000")
                self.assertEqual(len(read(valid).tables[0].rows), 2)
                self.path.write_bytes(valid)
                status, data = self.invoke("VP(OUT)", "--at", "1000 Hz")
                self.assertEqual(status, 0, data)
                self.assertEqual(data["value"], "-7.234E+01")
                for row in (CURRENT, VOLTAGE):
                    for token in ("0.100E+04", "0.010E+05"):
                        with self.subTest(row=row, token=token):
                            invalid = valid.replace(
                                row.encode(), row.replace("1.000E+03", token).encode()
                            )
                            line = invalid[: invalid.index(token.encode())].count(b"\n") + 1
                            self.refused(invalid, fragment="normalized", line=line)
                self.assertFalse(any(context.flags.values()))

    def test_inventory_and_four_literal_measurements_have_exact_schema_and_locations(self) -> None:
        self.path.write_bytes(self.sweep)
        status, inventory = self.invoke()
        self.assertEqual(status, 0, inventory)
        self.assertEqual(
            set(inventory),
            {
                "sha256",
                "profile",
                "backend",
                "printed_timestamp",
                "temperature_degC",
                "sweep",
                "quantities",
            },
        )
        self.assertEqual(inventory["sha256"], hashlib.sha256(self.sweep).hexdigest())
        self.assertEqual(inventory["profile"], "AC_ANALYSIS-AC_Octave")
        self.assertEqual(inventory["backend"], "PSpice Lite (October 2012)")
        self.assertEqual(inventory["printed_timestamp"], "08/26/14 12:44:47")
        self.assertEqual(inventory["temperature_degC"], "27.000")
        self.assertEqual(
            inventory["sweep"],
            {
                "directive": ".AC DEC 100 10 100k",
                "line": 25,
                "points_per_decade": 100,
                "start_hz": "10",
                "stop_hz": "100000",
                "samples": 401,
            },
        )
        self.assertEqual(inventory["quantities"], {k: v[1] for k, v in VALUES.items()})
        lines = self.sweep.decode("ascii").split("\n")
        for name, (value, unit) in VALUES.items():
            with self.subTest(quantity=name):
                status, data = self.invoke(name, "--at", "1 kHz")
                self.assertEqual(status, 0, data)
                self.assertEqual(
                    set(data),
                    set(inventory)
                    | {
                        "quantity",
                        "value",
                        "unit",
                        "at_hz",
                        "sampling",
                        "origin",
                    },
                )
                self.assertEqual({k: data[k] for k in inventory}, inventory)
                self.assertEqual(
                    (data["quantity"], data["value"], data["unit"]), (name, value, unit)
                )
                self.assertEqual(data["at_hz"], "1.000E+03")
                self.assertEqual(data["sampling"], "stored-ac-print")
                origin = data["origin"]
                self.assertEqual(
                    set(origin), {"request_line", "heading_line", "data_line", "column"}
                )
                self.assertIn(".PRINT", lines[origin["request_line"] - 1])
                self.assertIn(name, lines[origin["heading_line"] - 1])
                self.assertEqual(
                    lines[origin["data_line"] - 1].split()[origin["column"] - 1], value
                )
                self.assertEqual(origin["heading_line"], 508 if name.startswith("V") else 91)
                self.assertEqual(origin["data_line"], 711 if name.startswith("V") else 294)
        status, display = self.invoke("VP(OUT)", "--at", "1 kHz", human=True)
        self.assertEqual(status, 0)
        self.assertIn("VP(OUT): -7.234E+01 deg at 1.000E+03 Hz", display)
        self.assertEqual(self.path.read_bytes(), self.sweep)

    def test_report_refusals_exercise_product_cli_and_preserve_all_bytes(self) -> None:
        text = self.single.decode("ascii")
        edits = [
            (".AC DEC 1", ".AC OCT 1", "DEC sweep"),
            (".AC DEC 1", ".AC LIN 1", "DEC sweep"),
            (".END\n", ".TRAN 1n 1u\n.END\n", "unsupported directive"),
            (".PRINT        AC", ".PRINT        TRAN", "unsupported Print request"),
            (".AC DEC 1", ".AC DEC 1 1k 1k\n.AC DEC 1", ".AC directive"),
            (".END\n", ".STEP TEMP LIST 0 10\n.END\n", "unsupported directive"),
            (".END\n", ".ENDS\n", "circuit description"),
            ("VP([OUT])", "VP([IN])", "columns disagree"),
            ("VP([OUT])", "VP(OUT)", "unsupported Print operand"),
            (".END\n", ".NOISE V([OUT]) V_V1 1k\n.END\n", "sequence of pages"),
            (HEADING, "VP(OUT)     VM(OUT)", "columns disagree"),
            (HEADING, "VM(OUT) / VP(OUT)", "columns disagree"),
            ("+ VP([OUT])", "+ VM([OUT])", "distinct Print columns"),
            ("6E-03   1.766", "6E-03   NaN", "four-significant-digit"),
            ("3.033E-01  -7.234", "-3.033E-01  -7.234", "negative magnitude"),
            (CURRENT, CURRENT + "  0", "four-significant-digit"),
            (CURRENT, CURRENT + "\n" + CURRENT, "different frequency"),
            (VOLTAGE, VOLTAGE.replace("1.000E+03", "1.001E+03"), "different frequency"),
            ("1k 1k\n", "1k 10k\n", "sweep endpoint"),
            ("1k 1k\n", "2k 2k\n", "DEC grid"),
            (VOLTAGE, "", "empty AC table"),
            ("JOB CONCLUDED", "", "missing JOB CONCLUDED"),
            ("JOB CONCLUDED", "ERROR(ORPSIM): stopped\nJOB CONCLUDED", "solver failure"),
            ("Total job time (using Solver 1)   =         .02", "", "job statistics"),
            (".AC DEC 1", ".AC DEC 10001", "density"),
            ("1k 1k\n", "0 1k\n", "positive finite"),
            ("1k 1k\n", "2k 1k\n", "descending sweep"),
            ("1k 1k\n", "1e100 1e100\n", "unsupported sweep frequency"),
            ("1k 1k\n", "1" + "0" * 161 + " 1k\n", "out of range"),
            (CURRENT, CURRENT.replace("1.000E+03", "0.000E+00"), "positive"),
            ("\f\n", "x\f\n", "page break"),
        ]
        for old, new, reason in edits:
            with self.subTest(reason=reason):
                self.assertIn(old, text)
                self.refused(text.replace(old, new).encode("ascii"), fragment=reason)
        self.refused(b"", fragment="sequence of pages", line=1)
        self.refused(self.single.replace(b"R_R1", b"R_\xff1"), fragment="ASCII report", line=41)
        self.refused(self.single.replace(b"R_R1", b"R_\x001"), fragment="text control", line=41)
        self.refused(self.single.replace(b"R_R1", b"R_\r1"), fragment="text control", line=41)
        self.refused(b" " * (16 * 1024 * 1024 + 1), fragment="report size", line=1)
        self.refused(
            self.single.replace(CURRENT.encode(), ((CURRENT + "\n") * 100001).encode()),
            fragment="table size",
        )
        just_beyond_half_digit = "1000.5" + "0" * 120 + "1"
        self.refused(
            self.single.replace(
                b"1k 1k\n", f"{just_beyond_half_digit} {just_beyond_half_digit}\n".encode()
            ),
            fragment="DEC grid",
        )
        wide = self.sweep.decode("ascii")
        short = "\n".join(
            line for line in wide.split("\n") if not line.lstrip().startswith("1.023E+01 ")
        )
        self.assertEqual(wide.count("1.023E+01"), 2)
        self.refused(short.encode(), fragment="DEC grid")

    def test_solver_words_in_identifiers_and_comments_are_not_failures(self) -> None:
        renamed = self.sweep.replace(b"OUT", b"ERROR")
        self.path.write_bytes(renamed)
        status, inventory = self.invoke()
        self.assertEqual(status, 0, inventory)
        self.assertEqual(inventory["quantities"]["VP(ERROR)"], "deg")
        status, sample = self.invoke("VP(ERROR)", "--at", "1 kHz")
        self.assertEqual(status, 0, sample)
        self.assertEqual(
            (sample["value"], sample["unit"], sample["origin"]["data_line"]),
            ("-7.234E+01", "deg", 711),
        )
        status, unavailable = self.invoke("VP(OUT)", "--at", "1 kHz")
        self.assertEqual(status, 1, unavailable)
        self.assertEqual(unavailable["error"], "RESULT_QUANTITY_UNAVAILABLE")
        self.assertEqual(self.path.read_bytes(), renamed)

        for comment in (b"* ERROR amplifier measurements", b"* ERROR(ORPSIM): stopped"):
            with self.subTest(comment=comment):
                raw = self.sweep.replace(b"*Libraries:", comment, 1)
                self.path.write_bytes(raw)
                status, sample = self.invoke("VP(OUT)", "--at", "1 kHz")
                self.assertEqual(status, 0, sample)
                self.assertEqual(
                    (sample["value"], sample["unit"], sample["origin"]["data_line"]),
                    ("-7.234E+01", "deg", 711),
                )
                self.assertEqual(self.path.read_bytes(), raw)

    def test_standalone_solver_diagnostics_refuse_each_page_and_restore(self) -> None:
        def assert_failure(base: bytes, corrupted: bytes, record: bytes) -> None:
            expected_line = corrupted[: corrupted.find(record)].count(b"\n") + 1
            for args in ((), ("VP(OUT)", "--at", "1 kHz")):
                with self.subTest(record=record, args=args):
                    self.path.write_bytes(corrupted)
                    status, data = self.invoke(*args)
                    self.assertEqual(status, 1, data)
                    self.assertEqual(data["error"], "RESULT_PRINT_INVALID", data)
                    self.assertEqual(data["location"], f"{self.path}:line {expected_line}")
                    self.assertIn(record.decode("ascii"), data["message"])
                    self.assertEqual(self.path.read_bytes(), corrupted)

            restored = corrupted.replace(record + b"\n", b"", 1)
            self.assertEqual(restored, base)
            self.path.write_bytes(restored)
            status, sample = self.invoke("VP(OUT)", "--at", "1 kHz")
            self.assertEqual(status, 0, sample)
            self.assertEqual(sample["value"], "-7.234E+01")
            self.assertEqual(self.path.read_bytes(), restored)

        for record in (
            b"ERROR(ORPSIM): stopped",
            b"FATAL(ORPSIM): failed",
            b"ABORTED(ORPSIM): aborted",
            b"CONVERGENCE PROBLEM: no solution",
        ):
            with self.subTest(record=record):
                corrupted = self.sweep.replace(b"JOB CONCLUDED", record + b"\nJOB CONCLUDED", 1)
                assert_failure(self.sweep, corrupted, record)

        for record in (
            b"ERROR(ORPSIM): stopped",
            b"FATAL(ORPSIM): failed",
            b"ABORTED(ORPSIM): aborted",
            b"CONVERGENCE PROBLEM: no solution",
        ):
            with self.subTest(page="bias", record=record):
                corrupted = self.sweep.replace(b"(   IN)", record + b"\n(   IN)", 1)
                assert_failure(self.sweep, corrupted, record)

        record = b"ERROR(ORPSIM): stopped"
        circuit = self.sweep.replace(b".END\n", record + b"\n.END\n", 1)
        assert_failure(self.sweep, circuit, record)

    def test_foreign_missing_repeated_pages_and_temperature_fail(self) -> None:
        pages = [p for p in self.single.decode("ascii").split("\f") if p.strip()]
        current, voltage = pages[2:4]
        for before, after in [
            ("AC_ANALYSIS-AC1", "AC_ANALYSIS-AC2"),
            ("11:17:12", "11:17:13"),
            ("PSpice 16.6.0", "PSpice Lite"),
            ("27.000 DEG C", "37.000 DEG C"),
        ]:
            with self.subTest(after=after):
                raw = "\f".join([*pages[:2], current, voltage.replace(before, after), pages[-1]])
                self.refused(raw.encode(), fragment="temperature" if "DEG" in after else "foreign")
        for tables, fragment in [
            ([current, current, voltage], "repeated AC Print"),
            ([voltage, current], "after conclusion"),
            ([current], "sequence of pages"),
        ]:
            with self.subTest(fragment=fragment):
                self.refused(
                    "\f".join([*pages[:2], *tables, pages[-1]]).encode(), fragment=fragment
                )

    def test_qualified_reports_refuse_spliced_voltage_before_exposing_any_sample(self) -> None:
        profile = b'** Profile: "AC_ANALYSIS-AC1"'
        a = self.single.replace(profile, profile + b" [ project-A/AC1.sim ]")
        b = self.single.replace(profile, profile + b" [ project-B/AC1.sim ]").replace(
            b"3.033E-01", b"8.125E-01"
        )
        report_a = self.root / "A.out"
        report_b = self.root / "B.out"
        for path, raw, token in ((report_a, a, "3.033E-01"), (report_b, b, "8.125E-01")):
            path.write_bytes(raw)
            report = read(path.read_bytes())
            self.assertEqual(report.query("VM(OUT)", Decimal(1000)).value, token)
            self.path = path
            status, sample = self.invoke("VM(OUT)", "--at", "1 kHz")
            self.assertEqual(status, 0, sample)
            self.assertEqual(sample["value"], token)
            self.assertEqual(sample["unit"], "V")
            self.assertEqual(sample["sha256"], hashlib.sha256(raw).hexdigest())
            self.assertEqual(path.read_bytes(), raw)

        pages = a.split(b"\f")
        self.assertIn(HEADING.encode(), pages[3])
        pages[3] = b.split(b"\f")[3]
        mixed = b"\f".join(pages)
        conflict_line = mixed[: mixed.index(profile + b" [ project-B")].count(b"\n") + 1
        self.path = report_a
        for relocated in (False, True):
            with self.subTest(relocated=relocated):
                self.path.write_bytes(mixed)
                if relocated:
                    destination = self.root / "relocated" / "renamed.out"
                    destination.parent.mkdir()
                    shutil.move(self.path, destination)
                    self.path = destination
                self.refused(mixed, fragment="profile qualifier", line=conflict_line)
                for args in (
                    ("--coordinates",),
                    ("IM(V_PRINT4)", "--at", "1 kHz"),
                    ("VM(OUT)", "--at", "1 kHz"),
                ):
                    status, data = self.invoke(*args)
                    self.assertEqual(status, 1, data)
                    self.assertEqual(data["error"], "RESULT_PRINT_INVALID")
                    self.assertEqual(data["location"], f"{self.path}:line {conflict_line}")
                    self.assertIn("profile qualifier", data["message"])
                    self.assertNotIn("value", data)
                    self.assertNotIn("series", data)
                errors = io.StringIO()
                with redirect_stderr(errors):
                    status, display = self.invoke("IM(V_PRINT4)", "--at", "1 kHz", human=True)
                self.assertEqual(status, 1, errors.getvalue())
                self.assertEqual(display, "")
                self.assertIn(f"{self.path}:line {conflict_line}", errors.getvalue())
                self.assertIn("profile qualifier", errors.getvalue())
                self.assertEqual(self.path.read_bytes(), mixed)
                self.path.write_bytes(a)
                self.assertEqual(
                    read(self.path.read_bytes()).query("VM(OUT)", Decimal(1000)).value, "3.033E-01"
                )
                for name in ("VM(OUT)", "IM(V_PRINT4)"):
                    status, sample = self.invoke(name, "--at", "1 kHz")
                    self.assertEqual(status, 0, sample)
                    self.assertEqual(sample["value"], VALUES[name][0])
                self.assertEqual(self.path.read_bytes(), a)

    def test_sparse_page_ids_compare_first_supplied_value_through_job_statistics(self) -> None:
        profile = b'** Profile: "AC_ANALYSIS-AC1"'
        qualified = self.single.replace(profile, profile + b" [ project-A/AC1.sim ]")
        pages = qualified.split(b"\f")
        banner = pages[1].splitlines()[1]
        self.assertTrue(banner.startswith(b"**** "))
        pages[1] = pages[1].replace(banner, banner + b" ID# 101 *****", 1)
        pages[4] = pages[4].replace(banner, banner + b" ID# 102 *****", 1)
        raw = b"\f".join(pages)
        line = raw[: raw.index(banner + b" ID# 102")].count(b"\n") + 1
        self.refused(raw, fragment="ID#", line=line)
        status, error = self.invoke("VM(OUT)", "--at", "1 kHz")
        self.assertEqual(status, 1, error)
        self.assertEqual(error["error"], "RESULT_PRINT_INVALID")
        self.assertEqual(error["location"], f"{self.path}:line {line}")
        self.assertIn("ID#", error["message"])
        restored = raw.replace(b"ID# 102", b"ID# 101")
        self.path.write_bytes(restored)
        self.assertEqual(
            read(self.path.read_bytes()).query("VM(OUT)", Decimal(1000)).value, "3.033E-01"
        )
        status, sample = self.invoke("VM(OUT)", "--at", "1 kHz")
        self.assertEqual(status, 0, sample)
        self.assertEqual(sample["value"], "3.033E-01")
        self.assertEqual(self.path.read_bytes(), restored)

    def test_optional_identity_fields_preserve_printed_text_and_ignore_only_padding(self) -> None:
        def qualify(page: bytes, field: str, value: bytes) -> bytes:
            lines = page.split(b"\n")
            for i, row in enumerate(lines):
                if field == "ID#" and row.startswith(b"**** "):
                    lines[i] += b" ID# " + value + b" *****"
                    break
                if field == "profile qualifier" and b"** Profile:" in row:
                    lines[i] += b" [" + value + b"]"
                    break
            else:
                self.fail("missing page header")
            return b"\n".join(lines)

        for original in (self.single, self.sweep):
            pages = original.split(b"\f")
            populated = [i for i, page in enumerate(pages) if page.strip()]
            for field in ("ID#", "profile qualifier"):
                values = (
                    ((b"101", b"102"),)
                    if field == "ID#"
                    else (
                        (b" project A/AC1.sim ", b" project a/AC1.sim "),
                        (b" project A/AC1.sim ", b" project  A/AC1.sim "),
                        (b"", b"project A/AC1.sim"),
                    )
                )
                for earlier, later in combinations(populated, 2):
                    for first, different in values:
                        with self.subTest(
                            fixture=len(original),
                            field=field,
                            earlier=earlier,
                            later=later,
                            first=first,
                            different=different,
                        ):
                            changed = pages.copy()
                            changed[earlier] = qualify(changed[earlier], field, first)
                            changed[later] = qualify(changed[later], field, different)
                            raw = b"\f".join(changed)
                            prefix = b"\f".join(changed[:later]) + b"\f"
                            marker = b"**** " if field == "ID#" else b"** Profile:"
                            offset = len(prefix) + changed[later].index(marker)
                            line = raw[:offset].count(b"\n") + 1
                            self.refused(raw, fragment=field, line=line)
                            equal = first if field == "ID#" else b"   " + first.strip() + b"  "
                            changed[later] = qualify(pages[later], field, equal)
                            restored = b"\f".join(changed)
                            self.path.write_bytes(restored)
                            report = read(self.path.read_bytes())
                            self.assertEqual(
                                report.query("VM(OUT)", Decimal(1000)).value, "3.033E-01"
                            )
                            status, sample = self.invoke("VM(OUT)", "--at", "1 kHz")
                            self.assertEqual(status, 0, sample)
                            self.assertEqual(sample["value"], "3.033E-01")
                            self.assertEqual(self.path.read_bytes(), restored)
            self.path.write_bytes(original)
            report = read(self.path.read_bytes())
            self.assertEqual(report.query("VM(OUT)", Decimal(1000)).value, "3.033E-01")
            status, sample = self.invoke("VM(OUT)", "--at", "1 kHz")
            self.assertEqual(status, 0, sample)
            self.assertEqual(sample["value"], "3.033E-01")
            self.assertEqual(self.path.read_bytes(), original)

    def test_page_and_column_reordering_follow_echo_and_update_provenance(self) -> None:
        text = self.single.decode("ascii")
        pages = [p for p in text.split("\f") if p.strip()]
        current, voltage = pages[2:4]
        reordered = "\f".join(
            [
                *pages[:2],
                voltage.replace("JOB CONCLUDED", ""),
                current + "\nJOB CONCLUDED\n",
                pages[-1],
            ]
        )
        flipped = text.replace("+ VM([OUT])\n+ VP([OUT])", "+ VP([OUT])\n+ VM([OUT])")
        flipped = flipped.replace(HEADING, "VP(OUT)     VM(OUT)")
        flipped = flipped.replace(VOLTAGE, "1.000E+03  -7.234E+01   3.033E-01")
        for raw in (reordered.encode(), flipped.encode()):
            self.path.write_bytes(raw)
            for name, (value, unit) in VALUES.items():
                status, data = self.invoke(name, "--at", "1 kHz")
                self.assertEqual(status, 0, data)
                self.assertEqual((data["value"], data["unit"]), (value, unit))
                origin = data["origin"]
                line = raw.decode().split("\n")[origin["data_line"] - 1]
                self.assertEqual(line.split()[origin["column"] - 1], value)
                if raw == flipped.encode() and name == "VM(OUT)":
                    self.assertEqual(origin["column"], 3)
            self.assertEqual(self.path.read_bytes(), raw)

    def test_exact_printed_lookup_neighbors_and_query_refusals(self) -> None:
        self.path.write_bytes(self.sweep)
        for hz, neighbors in [
            ("1001 Hz", ["1.000E+03", "1.023E+03"]),
            ("1 Hz", ["1.000E+01"]),
            ("100001 Hz", ["1.000E+05"]),
            ("10.23292992280754 Hz", ["1.023E+01", "1.047E+01"]),
        ]:
            with self.subTest(hz=hz):
                status, data = self.invoke("VM(OUT)", "--at", hz)
                self.assertEqual(status, 1, data)
                self.assertEqual(data["error"], "RESULT_FREQUENCY_UNAVAILABLE")
                self.assertEqual(data["message"].split(": ")[-1], ", ".join(neighbors))
        status, data = self.invoke("VM(OUT)", "--at", "10.23 Hz")
        self.assertEqual(status, 0, data)
        self.assertEqual(data["at_hz"], "1.023E+01")
        for args, code in [
            (("VDB(OUT)", "--at", "1 kHz"), "RESULT_QUANTITY_UNAVAILABLE"),
            (("VM(OUT)",), "RESULT_QUERY_INVALID"),
            (("--at", "1 kHz"), "RESULT_QUERY_INVALID"),
            (("VM(OUT)", "--at", "1 kHz", "--at-hz", "1000"), "RESULT_QUERY_INVALID"),
        ]:
            status, data = self.invoke(*args)
            self.assertEqual(status, 1, data)
            self.assertEqual(data["error"], code)
            self.assertIn(str(self.path), data["location"])
            self.assertTrue(data["remedy"])
        self.assertEqual(self.path.read_bytes(), self.sweep)

    def test_units_finite_bounds_and_decimal_context_independence(self) -> None:
        self.path.write_bytes(self.sweep)
        reference = canonical_json(read(self.sweep).query("VM(OUT)", Decimal(1000)).document())
        with localcontext() as context:
            context.prec = 2
            context.Emin = -2
            context.Emax = 2
            context.rounding = ROUND_UP
            context.traps[Inexact] = True
            context.traps[Rounded] = True
            context.clear_flags()
            for frequency in ("1000 Hz", "1 kHz", "0.001 MHz", "0.000001 GHz"):
                status, data = self.invoke("VM(OUT)", "--at", frequency)
                self.assertEqual(status, 0, data)
                self.assertEqual(data["value"], "3.033E-01")
            self.assertEqual(
                canonical_json(read(self.sweep).query("VM(OUT)", Decimal(1000)).document()),
                reference,
            )
            self.assertEqual(
                parse_frequency("1.234567890123456789 kHz"), Decimal("1234.567890123456789")
            )
            self.assertFalse(any(context.flags.values()))
        defaults = DefaultContext.copy()
        try:
            DefaultContext.traps[Inexact] = True
            DefaultContext.traps[Rounded] = True
            self.assertEqual(
                canonical_json(read(self.sweep).query("VM(OUT)", Decimal(1000)).document()),
                reference,
            )
        finally:
            DefaultContext.traps = defaults.traps
        for frequency in (
            "NaN Hz",
            "sNaN Hz",
            "Infinity Hz",
            "0 Hz",
            "-1 Hz",
            "1 V",
            "1000",
            "1 khz",
            "1e100 Hz",
            "1e-100 Hz",
            "1e99 GHz",
            "1_000 Hz",
            "1\tkHz",
            "1" * 129 + " Hz",
            "1e999999999999999999999 Hz",
        ):
            with self.subTest(frequency=frequency):
                status, data = self.invoke("VM(OUT)", "--at", frequency)
                self.assertEqual(status, 1, data)
                self.assertEqual(data["error"], "RESULT_FREQUENCY_UNAVAILABLE")
        with localcontext() as context:
            context.clear_flags()
            with self.assertRaises(ReportError):
                parse_frequency("1e999999999999999999999 Hz")
            self.assertFalse(any(context.flags.values()))
        status, data = self.invoke("VM(OUT)", "--at-hz", "1000")
        self.assertEqual(status, 0, data)
        self.assertEqual(self.path.read_bytes(), self.sweep)

    def test_snapshot_immutability_hash_and_file_change_after_one_read(self) -> None:
        report = read(self.single)
        self.assertIsInstance(report.tables, tuple)
        self.assertIsInstance(report.tables[0].rows, tuple)
        for target, field, replacement in [
            (report, "raw", b""),
            (report.identity, "profile", "changed"),
            (report.sweep, "density", 20),
            (report.tables[0], "heading", 0),
            (report.tables[0].rows[0], "frequency", Decimal(1)),
        ]:
            with self.subTest(field=field), self.assertRaises(FrozenInstanceError):
                setattr(target, field, replacement)
        sample = report.query("VP(OUT)", Decimal(1000))
        with self.assertRaises(FrozenInstanceError):
            sample.value = "0"
        hash(report)
        hash(sample)
        self.path.write_bytes(self.single)
        original_read = Path.read_bytes
        calls = []

        def changed_after_read(path):
            raw = original_read(path)
            if path == self.path:
                calls.append(path)
                path.write_bytes(b"replaced concurrently")
            return raw

        with patch.object(Path, "read_bytes", changed_after_read):
            status, data = self.invoke("VP(OUT)", "--at", "1 kHz")
        self.assertEqual(status, 0, data)
        self.assertEqual(calls, [self.path])
        self.assertEqual(data["sha256"], hashlib.sha256(self.single).hexdigest())
        self.assertEqual(data["value"], "-7.234E+01")
        self.assertEqual(self.path.read_bytes(), b"replaced concurrently")
        self.assertEqual(report.raw, self.single)
        self.assertEqual(report.sha256, hashlib.sha256(self.single).hexdigest())
        self.assertEqual(sample.value, "-7.234E+01")

    def test_relocation_and_line_endings_retain_values_with_distinct_byte_hashes(self) -> None:
        self.path.write_bytes(self.sweep)
        _, original = self.invoke("VP(OUT)", "--at", "1 kHz")
        destination = self.root / "relocated folder" / "report data.out"
        destination.parent.mkdir()
        shutil.move(self.path, destination)
        self.path = destination
        status, relocated = self.invoke("VP(OUT)", "--at", "1 kHz")
        self.assertEqual(status, 0, relocated)
        self.assertEqual(relocated, original)
        crlf = self.sweep.replace(b"\n", b"\r\n")
        self.path.write_bytes(crlf)
        status, data = self.invoke("VP(OUT)", "--at", "1 kHz")
        self.assertEqual(status, 0, data)
        self.assertEqual(data.pop("sha256"), hashlib.sha256(crlf).hexdigest())
        self.assertNotEqual(original.pop("sha256"), hashlib.sha256(crlf).hexdigest())
        self.assertEqual(data, original)
        self.assertEqual(self.path.read_bytes(), crlf)

    def test_io_failure_and_domain_codes_do_not_depend_on_message_text(self) -> None:
        status, data = self.invoke()
        self.assertEqual(status, 1, data)
        self.assertEqual(data["error"], "RESULT_READ_FAILED")
        self.assertEqual(data["location"], str(self.path))
        error = ReportError(7, "quantity unavailable inside malformed report")
        self.assertEqual(error.diagnostic.code, "RESULT_PRINT_INVALID")
        explicit = ReportError(7, "arbitrary description", "RESULT_QUANTITY_UNAVAILABLE")
        self.assertEqual(explicit.diagnostic.code, "RESULT_QUANTITY_UNAVAILABLE")
