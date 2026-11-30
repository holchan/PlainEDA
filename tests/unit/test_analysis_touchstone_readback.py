"""Public controls for bounded stored one-port and two-port results."""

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
ONE_PORT = b"! Port1::J1\n# MHz S RI R +7.5e1\n2.5 0 +0.5\n"


class TouchstoneResultTests(unittest.TestCase):
    def test_resistive_load_through_isolator_and_explicit_match(self):
        for reverse, loaded in (("1", "75"), ("0", "50")):
            raw = f"# GHz S RI R +5.0e1\n1 0 0 1 0 {reverse} 0 0 0\n".encode()
            self.path.write_bytes(raw)
            network = read(raw)
            for port in (1, 2):
                baseline = network.input_impedance(port, Decimal("1e9"))
                self.assertEqual(baseline.value, ("50", "0"))
                self.assertEqual(
                    baseline, network.input_impedance(port, Decimal("1e9"), load_ohm=None)
                )
                self.assertNotIn("load_ohm", baseline.document())
                for load, expected in ((75, loaded), (Decimal("+5.0e1"), "50")):
                    reading = network.input_impedance(port, Decimal("1e9"), load_ohm=load)
                    self.assertEqual(reading.value, (expected, "0"))
                    args = (
                        "--input-impedance",
                        str(port),
                        "--at",
                        "1 GHz",
                        "--load-ohm",
                        str(load),
                    )
                    status, document = self.invoke(*args)
                    self.assertEqual(status, 0, document)
                    self.assertEqual(document["value"], [expected, "0"])
                    self.assertEqual(document["load_ohm"], str(load))
                    self.assertEqual(document["terminated_port"], 3 - port)
                    self.assertEqual(document["reference_ohm"], "+5.0e1")
                    self.assertEqual(document["option_line"], 1)
                    self.assertEqual(document["operand"]["quantity"], f"S{port}{port}")
                    self.assertEqual("termination_operands" in document, load == 75)
                    if load != 75:
                        matched = reading.document()
                        matched.pop("load_ohm")
                        self.assertEqual(matched, baseline.document())
                    status, human = self.invoke(*args, human=True)
                    self.assertEqual(status, 0, human)
                    self.assertIn(f"{expected} + (0)j ohm", human)
                    self.assertIn(f"port {3 - port} terminated in {load} ohm", human)
                    self.assertIn("file reference +5.0e1 ohm", human)
            self.assertEqual(self.path.read_bytes(), raw)

    def test_short_exact_complex_load_provenance_and_context_independence(self):
        raw = b"# GHz S RI R 50\n1 0 0 +0.50 0 0 +0.5 -0.50 0\n"
        self.path.write_bytes(raw)
        expected = (
            (("30", "-40"), (False, False)),
            (
                (
                    "14.864864864864864864864864864864864864864864864865",
                    "-10.810810810810810810810810810810810810810810810811",
                ),
                (True, True),
            ),
        )
        for port, (values, flags) in enumerate(expected, 1):
            network = read(raw)
            reading = network.input_impedance(port, Decimal("1e9"), load_ohm=Decimal("0"))
            self.assertEqual(reading.value, values)
            self.assertEqual(reading.rounded, flags)
            with localcontext() as context:
                context.prec = 2
                context.Emin, context.Emax = -2, 2
                context.rounding = ROUND_UP
                context.traps[Inexact] = context.traps[Rounded] = True
                context.clear_flags()
                self.assertEqual(
                    read(raw).input_impedance(port, Decimal("1e9"), load_ohm=Decimal("0")),
                    reading,
                )
                status, document = self.invoke(
                    "--input-impedance", str(port), "--at", "1 GHz", "--load-ohm", "0"
                )
                self.assertEqual(status, 0, document)
                self.assertEqual(document["value"], list(values))
                self.assertEqual(document["rounded"], list(flags))
                self.assertFalse(any(context.flags.values()))
            samples = [document["operand"], *document["termination_operands"]]
            self.assertEqual(
                [s["quantity"] for s in document["termination_operands"]],
                [name for name in network.quantities if name != f"S{port}{port}"],
            )
            for index, name in enumerate(network.quantities):
                sample = next(s for s in samples if s["quantity"] == name)
                _, stored = self.invoke(name, "--at", "1 GHz")
                self.assertEqual(sample, stored)
                self.assertEqual(
                    sample["value"],
                    raw.decode().splitlines()[1].split()[1 + 2 * index : 3 + 2 * index],
                )
                self.assertEqual(
                    sample["origin"], {"data_line": 2, "columns": [2 + 2 * index, 3 + 2 * index]}
                )
            # With 75 ohms, G = i/22 and Zin = 4830/97 + (440/97)j.
            self.assertEqual(
                network.input_impedance(1, Decimal("1e9"), load_ohm=75).value,
                (
                    "49.793814432989690721649484536082474226804123711340",
                    "4.5360824742268041237113402061855670103092783505155",
                ),
            )

    def test_load_feedback_input_singularities_and_independent_ports(self):
        for row, reason, value in (
            ("1 0 0 1 0 0 0 -1 0", "singular termination feedback", None),
            ("1 0 0 0 0 0 0 -1 0", None, ("50", "0")),
            ("1 0 0 0 1 0 1 0 0", "input impedance is singular", None),
        ):
            raw = ("# GHz S RI R 50\n" + row + "\n").encode()
            self.path.write_bytes(raw)
            network = read(raw)
            if reason:
                with self.assertRaises(ReportError) as caught:
                    network.input_impedance(1, Decimal("1e9"), load_ohm=0)
                self.assertEqual(caught.exception.line, 2)
                self.assertEqual(caught.exception.diagnostic.code, "RESULT_QUANTITY_UNAVAILABLE")
                self.assertIn(reason, caught.exception.diagnostic.message)
                status, error = self.invoke(
                    "--input-impedance", "1", "--at", "1 GHz", "--load-ohm", "0"
                )
                self.assertEqual(status, 1, error)
                self.assertEqual(error["location"], f"{self.path}:line 2")
                self.assertIn(reason, error["message"])
                if "feedback" in reason:
                    self.assertIn("port 2 with load 0 ohm", error["message"])
            else:
                self.assertEqual(
                    network.input_impedance(1, Decimal("1e9"), load_ohm=0).value, value
                )
            for name in network.quantities:
                self.assertEqual(self.invoke(name, "--at", "1 GHz")[0], 0)
            self.assertEqual(self.path.read_bytes(), raw)

    def test_load_bounds_types_query_shapes_and_missing_frequency(self):
        network = read(RAW)
        for load in (
            -1,
            Decimal("NaN"),
            Decimal("sNaN"),
            Decimal("Infinity"),
            Decimal("1e100"),
            Decimal("1e-100"),
            Decimal("0e301"),
            Decimal("1." + "1" * 128),
            True,
            False,
            75.0,
            "75",
            10**5000,
        ):
            with self.subTest(load_type=type(load)), self.assertRaises(PlainEDAError) as caught:
                network.input_impedance(1, Decimal("1e9"), load_ohm=load)
            self.assertEqual(caught.exception.diagnostic.code, "RESULT_QUERY_INVALID")
        for load in (Decimal("1e-99"), Decimal("1e99"), 0, 75):
            self.assertIsNotNone(network.input_impedance(1, Decimal("1e9"), load_ohm=load))
        for token in (
            "-1",
            "NaN",
            "sNaN",
            "Inf",
            "1e100",
            "1e-100",
            "0e301",
            "1" * 129,
            "0" * 161,
            "75ohm",
            " 75",
            "1_0",
        ):
            status, error = self.invoke(
                "--input-impedance", "1", "--at", "1 GHz", f"--load-ohm={token}"
            )
            self.assertEqual(status, 1, error)
            self.assertEqual(error["error"], "RESULT_QUERY_INVALID")
        for args in (
            (),
            ("--coordinates",),
            ("S21", "--at", "1 GHz"),
            ("--input-impedance", "1", "--line", "3"),
        ):
            status, error = self.invoke(*args, "--load-ohm", "75")
            self.assertEqual(status, 1, error)
            self.assertEqual(error["error"], "RESULT_QUERY_INVALID")
        status, error = self.invoke("--input-impedance", "1", "--at", "1.1 GHz", "--load-ohm", "75")
        self.assertEqual(status, 1, error)
        self.assertEqual(error["error"], "RESULT_FREQUENCY_UNAVAILABLE")
        self.assertIn("1E+9, 1.25E+9", error["message"])
        for ports, raw in ((1, ONE_PORT),):
            with self.assertRaises(PlainEDAError) as caught:
                read(raw, ports=ports).input_impedance(1, Decimal("2500000"), load_ohm=75)
            self.assertEqual(caught.exception.diagnostic.code, "RESULT_QUERY_INVALID")
        fixtures = Path(__file__).resolve().parents[1] / "fixtures/analysis"
        paths = [
            self.root / "one.s1p",
            fixtures / "csdf/osc-excerpt.csd",
            fixtures / "pspice-ac-print/sweep.out",
        ]
        paths[0].write_bytes(ONE_PORT)
        for path in paths:
            self.path = path
            for args in ((), ("--coordinates",), ("--input-impedance", "1", "--at", "1 GHz")):
                status, error = self.invoke(*args, "--load-ohm", "75")
                self.assertEqual(status, 1, error)
                self.assertEqual(error["error"], "RESULT_QUERY_INVALID")

    def test_arbitrary_mismatch_metadata_and_loaded_component_range(self):
        network = read(RAW)
        for port in (1, 2):
            reading = network.input_impedance(port, Decimal("1e9"), load_ohm=Decimal("+7.50e1"))
            status, document = self.invoke(
                "--input-impedance", str(port), "--at", "1 GHz", "--load-ohm", "+7.50e1"
            )
            self.assertEqual(status, 0, document)
            self.assertEqual(document["load_ohm"], "75.0")
            self.assertEqual(document["value"], list(reading.value))
            others = [name for name in network.quantities if name != f"S{port}{port}"]
            self.assertEqual([s["quantity"] for s in document["termination_operands"]], others)
            for sample in [document["operand"], *document["termination_operands"]]:
                _, stored = self.invoke(sample["quantity"], "--at", "1 GHz")
                self.assertEqual(sample, stored)
        self.path.write_bytes(b"# Hz S RI R 1e99\n1 1 1e-99 0 0 0 0 0 0\n")
        status, error = self.invoke("--input-impedance", "1", "--at", "1 Hz", "--load-ohm", "75")
        self.assertEqual(status, 1, error)
        self.assertEqual(error["error"], "RESULT_QUANTITY_UNAVAILABLE")
        self.assertEqual(error["location"], f"{self.path}:line 2")
        self.assertIn("imaginary component", error["message"])
        self.assertIn("range", error["message"])

    def test_one_port_python_and_cli_preserve_measured_basis_and_impedance(self):
        self.path = self.root / "coupon.S1P"
        self.path.write_bytes(ONE_PORT)
        network = read(self.path.read_bytes(), ports=1)
        sample = network.query("S11", Decimal("2500000"))
        self.assertEqual(sample.value, ("0", "+0.5"))
        self.assertEqual(sample.document()["origin"], {"data_line": 3, "columns": (2, 3)})
        inventory = network.inventory()
        self.assertEqual(inventory["ports"], ("Port1::J1",))
        self.assertEqual(inventory["quantities"], {"S11": "1"})
        self.assertEqual(inventory["reference_ohm"], "+7.5e1")
        self.assertEqual(inventory["sha256"], hashlib.sha256(ONE_PORT).hexdigest())
        status, document = self.invoke("S11", "--at", "2.5 MHz")
        self.assertEqual(status, 0, document)
        self.assertEqual(document["value"], ["0", "+0.5"])
        self.assertEqual(document["origin"], {"data_line": 3, "columns": [2, 3]})
        self.assertEqual(document["frequency_token"], "2.5")
        self.assertEqual(Decimal(document["at_hz"]), Decimal("2500000"))
        self.assertEqual(document["outgoing_port"], 1)
        self.assertEqual(document["incident_port"], 1)
        status, saved_inventory = self.invoke()
        self.assertEqual(status, 0, saved_inventory)
        self.assertEqual(saved_inventory["quantities"], {"S11": "1"})
        self.assertEqual(saved_inventory["ports"], ["Port1::J1"])
        status, impedance = self.invoke("--input-impedance", "1", "--at", "2.5 MHz")
        self.assertEqual(status, 0, impedance)
        self.assertEqual(impedance["value"], ["45", "60"])
        self.assertEqual(impedance["rounded"], [False, False])
        self.assertEqual(impedance["selected_port"], 1)
        self.assertNotIn("terminated_port", impedance)
        self.assertEqual(impedance["operand"], document)
        self.assertEqual(impedance["ports"], ["Port1::J1"])
        self.assertEqual(impedance["reference_ohm"], "+7.5e1")
        self.assertEqual(network.input_impedance(1, Decimal("2500000")).value, ("45", "60"))
        status, coordinates = self.invoke("--coordinates")
        self.assertEqual(status, 0, coordinates)
        self.assertEqual(coordinates["series"][0]["quantities"], ["S11"])
        self.assertEqual(coordinates["series"][0]["records"], network.coordinates()[0]["records"])
        for args, expected in (
            ((), ("Touchstone one-port S RI", "Port 1: Port1::J1", "S11")),
            (("--coordinates",), ("S11", "2.5E+6 Hz")),
            (
                ("--input-impedance", "1", "--at", "2.5 MHz"),
                ("45 + (60)j ohm", "single connector", "+7.5e1 ohm"),
            ),
        ):
            status, human = self.invoke(*args, human=True)
            self.assertEqual(status, 0, human)
            for token in expected:
                self.assertIn(token, human)
            self.assertNotIn("port 2", human.lower())
        self.assertEqual(self.path.read_bytes(), ONE_PORT)

    def test_one_port_query_refusals_and_singular_impedance_preserve_raw_sample(self):
        self.path = self.root / "singular.s1p"
        raw = ONE_PORT + b"3 1 0\n"
        self.path.write_bytes(raw)
        network = read(self.path.read_bytes(), ports=1)
        for name in ("S21", "S12", "S22"):
            with self.subTest(name=name):
                with self.assertRaises(ReportError) as caught:
                    network.query(name, Decimal("2500000"))
                self.assertEqual(caught.exception.diagnostic.code, "RESULT_QUANTITY_UNAVAILABLE")
                status, error = self.invoke(name, "--at", "2.5 MHz")
                self.assertEqual(status, 1, error)
                self.assertEqual(error["error"], "RESULT_QUANTITY_UNAVAILABLE")
        for port in (2, 0, True, 1.0, "1"):
            with self.assertRaises(PlainEDAError) as caught:
                network.input_impedance(port, Decimal("2500000"))
            self.assertEqual(caught.exception.diagnostic.code, "RESULT_QUERY_INVALID")
        status, error = self.invoke("--input-impedance", "2", "--at", "2.5 MHz")
        self.assertEqual(status, 1, error)
        self.assertEqual(error["error"], "RESULT_QUERY_INVALID")
        status, sample = self.invoke("S11", "--at", "3 MHz")
        self.assertEqual(status, 0, sample)
        self.assertEqual(sample["value"], ["1", "0"])
        with self.assertRaises(ReportError) as caught:
            network.input_impedance(1, Decimal("3000000"))
        self.assertEqual(caught.exception.line, 4)
        status, error = self.invoke("--input-impedance", "1", "--at", "3 MHz")
        self.assertEqual(status, 1, error)
        self.assertEqual(error["error"], "RESULT_QUANTITY_UNAVAILABLE")
        self.assertEqual(error["location"], f"{self.path}:line 4")
        self.assertIn("singular", error["message"])

    def test_one_port_validates_labels_options_and_entire_snapshot(self):
        self.path = self.root / "coupon.s1p"
        for raw, line in (
            (ONE_PORT.replace(b"# MHz", b"! Port2::J2\n# MHz"), 2),
            (ONE_PORT.replace(b"0 +0.5", b"0 +0.5 0 0 0 0 0 0"), 3),
            (ONE_PORT + b"3 0\n", 4),
            (ONE_PORT + b"3 0 NaN\n", 4),
            (ONE_PORT + b"! Port1::late\n", 4),
            (ONE_PORT.replace(b"MHz", b"THz"), 2),
            (ONE_PORT.replace(b" S RI ", b" S MA "), 2),
            (ONE_PORT.replace(b"+7.5e1", b"0"), 2),
            (ONE_PORT.replace(b"+7.5e1", b"-75"), 2),
            (ONE_PORT.replace(b"# MHz S RI R +7.5e1", b"# S RI R 75"), 2),
            (b"! Port2::J2\n" + ONE_PORT, 1),
        ):
            with self.subTest(raw=raw):
                self.path.write_bytes(raw)
                with self.assertRaises(ReportError) as caught:
                    read(self.path.read_bytes(), ports=1)
                self.assertEqual(caught.exception.line, line)
                for args in ((), ("S11", "--at", "2.5 MHz"), ("--coordinates",)):
                    status, error = self.invoke(*args)
                    self.assertEqual(status, 1, error)
                    self.assertEqual(error["error"], "RESULT_TOUCHSTONE_INVALID")
                    self.assertEqual(error["location"], f"{self.path}:line {line}")
                self.assertEqual(self.path.read_bytes(), raw)
        self.path.write_bytes(ONE_PORT)
        self.assertEqual(self.invoke()[0], 0)
        self.path = self.root / "coupon.s2p"
        self.path.write_bytes(ONE_PORT.split(b"\n", 1)[1])
        status, error = self.invoke()
        self.assertEqual(status, 1, error)
        self.assertEqual(error["error"], "RESULT_TOUCHSTONE_INVALID")
        self.assertEqual(error["location"], f"{self.path}:line 2")

    def test_declared_port_count_precedes_content_and_cannot_truncate_four_ports(self):
        raw = b"# GHz S RI R 50\n1 0.1 0 0.2 0 0.3 0 0.5 0\n"
        queries = (
            (),
            ("S21", "--at", "1 GHz"),
            ("--input-impedance", "2", "--at", "1 GHz"),
            ("--coordinates",),
        )
        for suffix, count in ((".S4P", "4"), (".s12p", "12"), (".s0p", "0")):
            self.path = self.root / ("fixture" + suffix)
            self.path.write_bytes(raw)
            for args in queries:
                with self.subTest(suffix=suffix, args=args):
                    status, error = self.invoke(*args)
                    self.assertEqual(status, 1, error)
                    self.assertEqual(error["error"], "RESULT_TOUCHSTONE_INVALID")
                    self.assertIn(str(self.path), error["location"])
                    self.assertIn(count, error["message"])
                    self.assertIn("1", error["remedy"])
                    self.assertIn("2", error["remedy"])
            self.assertEqual(self.path.read_bytes(), raw)
        for suffix in (".s2p", ".data"):
            self.path = self.root / ("fixture" + suffix)
            self.path.write_bytes(raw)
            status, sample = self.invoke("S21", "--at", "1 GHz")
            self.assertEqual(status, 0, sample)
            self.assertEqual(sample["value"], ["0.2", "0"])
            status, impedance = self.invoke("--input-impedance", "2", "--at", "1 GHz")
            self.assertEqual(status, 0, impedance)
            self.assertEqual(impedance["value"], ["150", "0"])
            self.assertEqual(impedance["terminated_port"], 1)
        self.assertEqual(read(raw).query("S21", Decimal("1e9")).value, ("0.2", "0"))
        self.assertEqual(read(raw, ports=2), read(raw))
        for ports in (0, 3, 4, 12, -1, True, 1.0, "1", None):
            with self.subTest(ports=ports), self.assertRaises(ReportError) as caught:
                read(raw, ports=ports)
            self.assertEqual(caught.exception.diagnostic.code, "RESULT_TOUCHSTONE_INVALID")

    def test_declared_touchstone_suffix_overrides_csdf_detection(self):
        fixture = Path(__file__).resolve().parents[1] / "fixtures/analysis/csdf/osc-excerpt.csd"
        for suffix in (".s1p", ".S2P", ".data"):
            self.path = self.root / ("scope" + suffix)
            shutil.copyfile(fixture, self.path)
            status, result = self.invoke()
            if suffix == ".data":
                self.assertEqual(status, 0, result)
                status, human = self.invoke(human=True)
                self.assertEqual(status, 0, human)
                self.assertIn("Analog:", human)
                self.assertIn("Digital:", human)
            else:
                self.assertEqual(status, 1, result)
                self.assertEqual(result["error"], "RESULT_TOUCHSTONE_INVALID")
                self.assertEqual(result["location"], f"{self.path}:line 1")
            self.assertEqual(self.path.read_bytes(), fixture.read_bytes())

    def test_one_port_optional_label_units_and_line_endings_share_exact_readback(self):
        self.path = self.root / "connector.s01P"
        for unit, token in (
            (b"Hz", b"2500000"),
            (b"kHz", b"2500"),
            (b"MHz", b"2.5"),
            (b"GHz", b"0.0025"),
        ):
            for label in (b"", b"! Port1::J1\n"):
                for ending in (b"\n", b"\r\n", b"\r"):
                    with self.subTest(unit=unit, label=label, ending=ending):
                        raw = (
                            label + b"# " + unit + b" S RI R 75\n" + token + b" 0 +0.5\n"
                        ).replace(b"\n", ending)
                        self.path.write_bytes(raw)
                        with localcontext() as context:
                            context.prec = 2
                            context.Emin, context.Emax = -2, 2
                            context.rounding = ROUND_UP
                            context.traps[Inexact] = context.traps[Rounded] = True
                            context.clear_flags()
                            network = read(self.path.read_bytes(), ports=1)
                            status, impedance = self.invoke(
                                "--input-impedance", "1", "--at", "2.5 MHz"
                            )
                            self.assertEqual(status, 0, impedance)
                            self.assertEqual(impedance["value"], ["45", "60"])
                            self.assertEqual(impedance["rounded"], [False, False])
                            self.assertFalse(any(context.flags.values()))
                        self.assertEqual(
                            network.inventory()["ports"], ("Port1::J1",) if label else (None,)
                        )
                        self.assertEqual(
                            impedance["operand"]["origin"],
                            {"data_line": 3 if label else 2, "columns": [2, 3]},
                        )
                        self.assertEqual(impedance["sha256"], hashlib.sha256(raw).hexdigest())
                        self.assertEqual(self.path.read_bytes(), raw)
        self.path = self.root / "connector.data"
        self.path.write_bytes(ONE_PORT)
        status, error = self.invoke()
        self.assertEqual(status, 1, error)
        self.assertEqual(error["error"], "RESULT_TOUCHSTONE_INVALID")
        with self.assertRaises(ReportError):
            read(ONE_PORT)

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
