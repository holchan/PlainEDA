"""Public offline RC recovery, relocation, refusal and publication controls."""

from __future__ import annotations

import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from decimal import Decimal, localcontext
from pathlib import Path
from unittest.mock import patch

from plaineda.analysis import application
from plaineda.analysis.deck import recover_deck
from plaineda.application import BuildRequest, Context, ExtractRequest, registry
from plaineda.cli import main
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.resolution import Resolver
from plaineda.core.source_graph import SourceGraph
from plaineda.core.transactions import Publication

RAW = (
    b"Scope probe on a discharging storage capacitor\n"
    b"* Keep the two .PRINT statements in instrument lead order.\n"
    b".options numdgt=8\n"
    b"Rbleed Sense 0 2.5k\n"
    b".tran 125n 8u 0 25n skipbp\n"
    b"Cstore 0 SENSE 800p IC=-.75\n"
    b".print tran V(0,Sense)\n"
    b".print tran V(SENSE,0)\n"
    b".end\n"
    b"* Bench note retained with the circuit.\n"
)

REFUSALS = [
    (".options numdgt=8", ".options numdgt=4", 3, "expected one explicit NUMDGT=8"),
    (".options numdgt=8", ".options numdgt=8 RELTOL=.01", 3, "expected one explicit NUMDGT=8"),
    (
        ".options numdgt=8",
        ".options numdgt=8\n.options numdgt=8",
        4,
        "expected one explicit NUMDGT=8",
    ),
    (
        ".options numdgt=8",
        "* no explicit precision",
        9,
        "missing explicit .OPTIONS",
    ),
    (".tran 125n 8u 0 25n skipbp", "* timing omitted", 9, "missing explicit .TRAN"),
    (
        ".print tran V(0,Sense)\n.print tran V(SENSE,0)",
        "* no saved vectors",
        8,
        "missing explicit .PRINT TRAN",
    ),
    (" 0 25n", "", 5, "explicit print step, stop, no-print time and ceiling required"),
    (" 0 25n", " 1n 25n", 5, "nonzero no-print time"),
    (" 0 25n", " 0 10u", 5, "invalid transient intervals"),
    ("125n", "0", 5, "invalid transient intervals"),
    (" 25n", " {SCHEDULE(0,25n)}", 5, "unsupported time literal"),
    ("125n", "1e9999", 5, "time literal out of range"),
    ("skipbp", "skipbp\n.tran 125n 8u 0 25n", 6, "multiple transient analyses"),
    (
        ".print tran V(0,Sense)",
        ".print ac V(0,Sense)",
        7,
        "expected .PRINT TRAN and one signed voltage",
    ),
    ("V(0,Sense)", "V(Sense)", 7, "SAVE_VECTOR_INVALID"),
    ("V(0,Sense)", "V(0,Sense) V(SENSE,0)", 7, "SAVE_VECTOR_INVALID"),
    ("V(0,Sense)", "V(0,other)", 7, "SAVE_NODE_NOT_FOUND"),
    ("V(SENSE,0)", "v(0,sense)", 8, "DUPLICATE_SAVE_VECTOR"),
    (".end", ".end\n.print tran V(0,Sense)", 10, "directive after .END"),
    (".end", ".INC missing.net\n.end", 9, "external circuit dependency"),
    ("800p", "{Cmodel}", 6, "CIRCUIT_VALUE_INVALID"),
    ("Cstore 0 SENSE", "Cstore 0 other", None, "RC_TOPOLOGY_UNSUPPORTED"),
    (".end", ".PROBE64\n.end", 9, "UNSUPPORTED_CIRCUIT_DIRECTIVE"),
]


class AnalysisDeckTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="analysis deck ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.context = Context(Resolver(()))
        self.registry = registry()
        self.native = self.root / "acquisition.cir"
        self.native.write_bytes(RAW)

    def cli(self, *args: object) -> dict[str, object]:
        output = io.StringIO()
        with redirect_stdout(output):
            status = main(["--json", *map(str, args)])
        result = json.loads(output.getvalue(), parse_float=Decimal)
        self.assertEqual(status, 0, result)
        return result

    def extract(self) -> Path:
        return self.registry.extract(
            ExtractRequest(self.native, self.root / "recovered"), self.context
        ).path

    def test_public_relocation_edit_and_two_generations(self) -> None:
        for ending in (b"\n", b"\r\n", b"\r"):
            with self.subTest(ending=ending):
                self.native.write_bytes(RAW.replace(b"\n", ending))
                target = self.root / ending.hex()
                self.cli("extract", self.native, "--output", target)
                expected = b"".join(
                    line
                    for line in self.native.read_bytes().splitlines(keepends=True)
                    if not line.lower().startswith((b".options", b".tran", b".print"))
                )
                self.assertEqual((target / "circuit.cir").read_bytes(), expected)
                moved = self.root / (ending.hex() + " relocated")
                moved.mkdir()
                graph = self.cli("graph", target / "study.toml")
                self.assertEqual(len(graph["inputs"]), 2)
                for name in ("study.toml", "circuit.cir"):
                    shutil.copyfile(target / name, moved / name)
                shutil.rmtree(target)
                self.native.unlink()
                study = moved / "study.toml"
                self.cli("validate", "--portable", study)
                self.cli("inspect", study)
                first = moved / "first.cir"
                self.cli("build", study, "--output", first)
                second = moved / "second"
                self.cli("extract", first, "--output", second)
                self.cli("build", second / "study.toml", "--output", moved / "second.cir")
                self.assertEqual(first.read_bytes(), (moved / "second.cir").read_bytes())
                asset = moved / "circuit.cir"
                asset.write_bytes(asset.read_bytes().replace(b"2.5k", b"5k"))
                edited = moved / "edited.cir"
                self.cli("build", study, "--output", edited)
                self.assertIn(b"5k", edited.read_bytes())
                with self.assertRaises(PlainEDAError) as caught:
                    self.registry.build(BuildRequest(study, edited), self.context)
                self.assertEqual(caught.exception.diagnostic.code, "DESTINATION_EXISTS")

    def test_all_located_refusals_without_publication(self) -> None:
        for old, new, line, reason in REFUSALS:
            with self.subTest(reason=reason):
                raw = RAW.replace(old.encode(), new.encode())
                self.native.write_bytes(raw)
                with self.assertRaises(PlainEDAError) as caught:
                    self.extract()
                location = str(self.native) if line is None else f"{self.native}:line {line}"
                self.assertEqual(caught.exception.diagnostic.location, location)
                self.assertTrue(caught.exception.diagnostic.message)
                self.assertFalse((self.root / "recovered").exists())
                self.assertEqual(self.native.read_bytes(), raw)

    def test_invalid_text_is_located_before_extraction_publication(self) -> None:
        for ending in (b"\r\n", b"\r", b"\n"):
            for invalid in ("\u2028".encode(), b"\x00", b"\xff"):
                for line in (1, 2):
                    rows = RAW.splitlines()
                    rows[line - 1] = b"* Notes A" + invalid + b"* Notes B"
                    raw = ending.join(rows)
                    self.native.write_bytes(raw)
                    destination = self.root / "never"
                    output = io.StringIO()
                    with self.subTest(ending=ending, invalid=invalid, line=line):
                        with redirect_stdout(output):
                            status = main(
                                [
                                    "--json", "extract", str(self.native),
                                    "--output", str(destination),
                                ]
                            )
                        result = json.loads(output.getvalue())
                        self.assertEqual(status, 1, result)
                        self.assertEqual(result["error"], "CIRCUIT_DECK_INVALID")
                        self.assertEqual(result["location"], f"{self.native}:line {line}")
                        self.assertTrue(result["message"])
                        self.assertTrue(result["remedy"])
                        self.assertFalse(destination.exists())
                        self.assertEqual(self.native.read_bytes(), raw)

    def test_input_mutation_prevents_publication(self) -> None:
        study = self.extract()
        real_plan = application.plan_deck

        def changed(study):
            plan = real_plan(study)
            study.circuit_path.write_bytes(study.raw_circuit.replace(b"2.5k", b"5k"))
            return plan

        output = self.root / "never.cir"
        with (
            patch.object(application, "plan_deck", changed),
            self.assertRaises(PlainEDAError) as caught,
        ):
            self.registry.build(BuildRequest(study, output), self.context)
        self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
        self.assertFalse(output.exists())

    def test_acquisition_mutation_prevents_publication(self) -> None:
        real_recover = application.recover_deck

        def changed(raw, path):
            recovered = real_recover(raw, path)
            path.write_bytes(raw + b"* changed\n")
            return recovered

        with (
            patch.object(application, "recover_deck", changed),
            self.assertRaises(PlainEDAError) as caught,
        ):
            self.extract()
        self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
        self.assertFalse((self.root / "recovered").exists())

    def test_independent_staged_reread_refuses_tampering(self) -> None:
        original = Publication.commit

        def corrupt(publication, validate, **kwargs):
            if publication.staged.is_dir():
                asset = publication.staged / "circuit.cir"
                asset.write_bytes(asset.read_bytes().replace(b"2.5k", b"5k"))
            else:
                publication.staged.write_bytes(
                    publication.staged.read_bytes().replace(b"2.5k", b"5k")
                )
            return original(publication, validate, **kwargs)

        with patch.object(Publication, "commit", corrupt), self.assertRaises(PlainEDAError):
            self.extract()
        self.assertFalse((self.root / "recovered").exists())
        study = self.extract()
        output = self.root / "never.cir"
        with patch.object(Publication, "commit", corrupt), self.assertRaises(PlainEDAError):
            self.registry.build(BuildRequest(study, output), self.context)
        self.assertFalse(output.exists())

    def test_exact_time_scaling_and_unrepresented_text(self) -> None:
        literal = "1.23456789012345678901234567890123456789"
        raw = RAW.replace(b"125n", (literal + "N").encode())
        with localcontext() as context:
            context.prec = 6
            manifest, _ = recover_deck(raw, self.native)
        self.assertIn((literal + " ns").encode(), manifest)
        for raw in (RAW.replace(b"Sense 0", b"Sense\v0"), RAW.replace(b"2.5k", b"\xff")):
            with self.subTest(raw=raw), self.assertRaises(PlainEDAError):
                recover_deck(raw, self.native)

    def test_nominal_136_byte_roundtrip(self) -> None:
        raw = (
            b"Capacitor discharge\r\nRload out 0 1k\r\nCstore out 0 1n IC=1\r\n"
            b".OPTIONS NUMDGT=8\r\n.TRAN 50ns 5us 0 10ns SKIPBP\r\n"
            b".PRINT TRAN V(out,0)\r\n.END\r\n"
        )
        self.assertEqual(len(raw), 136)
        self.native.write_bytes(raw)
        study = self.extract()
        output = self.root / "nominal.cir"
        self.registry.build(BuildRequest(study, output), self.context)
        self.assertEqual(output.read_bytes(), raw)

    def test_other_analysis_kinds_keep_unsupported_build(self) -> None:
        fixtures = Path(__file__).resolve().parents[1] / "fixtures" / "analysis"
        for path in (
            fixtures / "board/studies/dc-drop.toml",
            fixtures / "board/studies/channel.toml",
            fixtures / "thermal-power-map/study.toml",
            fixtures / "em-ports/study.toml",
            fixtures / "board/studies/laminate.toml",
            fixtures / "em-ports/geometry/launch.toml",
        ):
            with self.subTest(path=path):
                output = self.root / "unsupported.cir"
                with self.assertRaises(PlainEDAError) as caught:
                    self.registry.build(BuildRequest(path, output), self.context)
                self.assertEqual(caught.exception.diagnostic.code, "OPERATION_UNSUPPORTED")
                self.assertFalse(output.exists())

    def test_acquisition_bytes_are_captured_once(self) -> None:
        original = SourceGraph.read_bytes
        captured = []

        def read(graph, path, **kwargs):
            if path.resolve() == self.native.resolve():
                captured.append(path)
            return original(graph, path, **kwargs)

        with patch.object(SourceGraph, "read_bytes", read):
            self.extract()
        self.assertEqual(captured, [self.native])

    def test_blanks_mixed_endings_device_order_and_no_final_newline(self) -> None:
        raw = (
            b"Title\r\n\n* comment\r"
            b".OPTIONS NUMDGT=8\n"
            b"Cstore 0 SENSE 800p IC=-.75\r\n"
            b"\nRbleed Sense 0 2.5k\r"
            b".TRAN 125n 8u 0 25n SKIPBP\r\n"
            b".PRINT TRAN V(0,Sense)\n.END"
        )
        expected = (
            b"Title\r\n\n* comment\rCstore 0 SENSE 800p IC=-.75\r\n\nRbleed Sense 0 2.5k\r.END"
        )
        self.native.write_bytes(raw)
        study = self.extract()
        self.assertEqual((study.parent / "circuit.cir").read_bytes(), expected)
        output = self.root / "mixed.cir"
        self.registry.build(BuildRequest(study, output), self.context)
        self.assertTrue(output.read_bytes().endswith(b".END"))

    def test_zero_print_start_normalizes_without_exponent_bounds(self) -> None:
        for literal in ("0e999999999", "0e-999999999"):
            with self.subTest(literal=literal):
                raw = RAW.replace(b" 0 25n", (" " + literal + " 25n").encode())
                manifest, _ = recover_deck(raw, self.native)
                self.assertIn(b'maximum_step = "25 ns"', manifest)

    def test_recovery_bounds_transient_operands_in_seconds_before_publication(self) -> None:
        raw = RAW.replace(b".tran 125n 8u 0 25n skipbp", b".TRAN 50ns 5us 0 10ns SKIPBP")
        for operand, literal in (
            (b"50ns", b"1e-100ps"),
            (b"5us", b"1e113ps"),
            (b"10ns", b"1e-100ps"),
            (b"10ns", b"1e-112s"),
            (b"10ns", (b"1" * 129) + b"e-100ps"),
        ):
            with self.subTest(operand=operand, literal=literal):
                self.native.write_bytes(raw.replace(operand, literal))
                with self.assertRaises(PlainEDAError) as caught:
                    self.extract()
                self.assertEqual(caught.exception.diagnostic.code, "CIRCUIT_DECK_INVALID")
                self.assertEqual(caught.exception.diagnostic.location, f"{self.native}:line 5")
                self.assertIn("out of range", caught.exception.diagnostic.message)
                self.assertFalse((self.root / "recovered").exists())

        for stop, expected in (("5us", "5e-6"), ("1e112ps", "1e100")):
            with self.subTest(stop=stop):
                self.native.write_bytes(
                    raw.replace(b"10ns", b"1e-88PS").replace(b"5us", stop.encode())
                )
                study = self.registry.extract(
                    ExtractRequest(self.native, self.root / stop), self.context
                ).path
                self.cli("validate", "--portable", study)
                graph = self.context.resolver.source_graph(portable=True)
                resolved = application.resolve_study(
                    self.context.resolver.select(study, graph), graph
                )
                self.assertEqual(resolved.maximum_step.value, Decimal("1e-100"))
                self.assertEqual(resolved.stop.value, Decimal(expected))
                self.assertIn('maximum_step = "1e-88 ps"', study.read_text())
                output = study.parent / "bounded.cir"
                self.registry.build(BuildRequest(study, output), self.context)
                self.assertIn(f".TRAN 50ns {stop} 0 1e-88ps SKIPBP".encode(), output.read_bytes())

    def test_source_vector_edge_whitespace_normalizes_on_first_build(self) -> None:
        study = self.extract()
        study.write_text(study.read_text().replace("V(0,Sense)", " \tV(0,Sense) \t"))
        # TOML string tabs are valid and belong to the authored vector spelling.
        output = self.root / "trimmed.cir"
        self.registry.build(BuildRequest(study, output), self.context)
        second = self.registry.extract(
            ExtractRequest(output, self.root / "second"), self.context
        ).path
        rebuilt = self.root / "rebuilt.cir"
        self.registry.build(BuildRequest(second, rebuilt), self.context)
        self.assertEqual(output.read_bytes(), rebuilt.read_bytes())
