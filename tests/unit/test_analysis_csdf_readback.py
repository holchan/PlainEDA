"""Offline stored CSDF controls independent of CLI registration and native execution."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import FrozenInstanceError
from decimal import ROUND_UP, Decimal, DefaultContext, Inexact, Rounded, localcontext
from io import StringIO
from pathlib import Path

from plaineda.analysis.csdf_readback import parse_time, read
from plaineda.analysis.readback import ReportError
from plaineda.cli import main

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/analysis/csdf/osc-excerpt.csd"
RAW = FIXTURE.read_bytes()
ZERO = Decimal("0")


class CsdfReadbackTests(unittest.TestCase):
    def test_numeric_section_headers_compare_exact_values_and_preserve_spelling(self):
        original = read(RAW)
        analog, digital = RAW.split(b"#;", 1)
        replacements = {
            "TEMPERATURE": "27",
            "XBEGIN": "-0",
            "XEND": "0.00001",
        }
        for name, token in replacements.items():
            field = original.digital.field(name)
            digital = digital.replace(
                f"{name}='{field.token}'".encode(), f"{name}='{token}'".encode(), 1
            )
        raw = analog + b"#;" + digital
        wave = read(raw)
        inventory = wave.inventory()
        lines = raw.decode("ascii").splitlines()
        for index, section in enumerate((wave.analog, wave.digital)):
            for name, token in replacements.items():
                field = section.field(name)
                self.assertEqual(
                    field.token, original.analog.field(name).token if index == 0 else token
                )
                self.assertEqual(
                    field.line,
                    original.digital.field(name).line
                    if index
                    else original.analog.field(name).line,
                )
                self.assertTrue(
                    lines[field.line - 1][field.column - 1 :].startswith(f"{name}='{field.token}'")
                )
                self.assertIn(
                    {
                        "name": name,
                        "token": field.token,
                        "line": field.line,
                        "column": field.column,
                    },
                    inventory["sections"][index]["header"],
                )
        self.assertEqual(wave.voltage("R1:1", "R1:2", ZERO).value, "2.8434")
        self.assertEqual(
            [
                (r.words[0].index, r.words[0].token)
                for r in wave.events(parse_time("46 ns")).records
            ],
            [(3, "+361"), (5, "+361")],
        )
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "quantities.csd"
            path.write_bytes(raw)
            for query in (
                [],
                ["--voltage", "R1:1", "R1:2", "--at", "0 s"],
                ["--events", "--at", "46 ns"],
            ):
                with self.subTest(query=query), redirect_stdout(StringIO()) as output:
                    self.assertEqual(main(["result", str(path), *query, "--json"]), 0)
                    result = json.loads(output.getvalue())
                    self.assertEqual(
                        result["sections"], json.loads(json.dumps(inventory["sections"]))
                    )
                    if "--voltage" in query:
                        self.assertEqual((result["value"], result["unit"]), ("2.8434", "V"))
                    if "--events" in query:
                        self.assertEqual(
                            [r["words"][0]["column"] for r in result["records"]], [3, 5]
                        )

    def test_numeric_section_mismatches_are_exact_and_locate_digital_headers(self):
        original = read(RAW)
        analog, digital = RAW.split(b"#;", 1)
        cases = (
            (
                "TEMPERATURE",
                digital.replace(b"TEMPERATURE='2.700E01'", b"TEMPERATURE='27.0000000000000001'", 1),
            ),
            (
                "XEND",
                digital.replace(b"XEND='1.000E-05'", b"XEND='0.00002'", 1).replace(
                    b"#C 1.0000000000E-05 26", b"#C 2.0000000000E-05 26", 1
                ),
            ),
        )
        with localcontext() as context:
            context.prec = 2
            context.rounding = ROUND_UP
            context.traps[Inexact] = True
            context.traps[Rounded] = True
            for name, changed in cases:
                with self.subTest(field=name), self.assertRaises(ReportError) as caught:
                    read(analog + b"#;" + changed)
                self.assertEqual(caught.exception.diagnostic.code, "RESULT_CSDF_INVALID")
                self.assertEqual(caught.exception.line, original.digital.field(name).line)
                self.assertEqual(caught.exception.diagnostic.message, f"section mismatch: {name}")
            self.assertFalse(any(context.flags.values()))

    def test_textual_section_identity_and_analog_endpoint_remain_required(self):
        original = read(RAW)
        analog, digital = RAW.split(b"#;", 1)
        for name, left, right in (
            ("TITLE", "osc-TRAN excerpt", "different"),
            ("SERIALNO", "007", "7"),
        ):
            if name == "TITLE":
                raw = (
                    analog
                    + b"#;"
                    + digital.replace(f"TITLE='{left}'".encode(), f"TITLE='{right}'".encode(), 1)
                )
                line = original.digital.field(name).line
            else:
                raw = analog.replace(b"SUBTITLE=''", f"SUBTITLE='' SERIALNO='{left}'".encode())
                raw += b"#;" + digital.replace(
                    b"SUBTITLE=''", f"SUBTITLE='' SERIALNO='{right}'".encode()
                )
                line = original.digital.field("SUBTITLE").line
            with self.subTest(field=name), self.assertRaises(ReportError) as caught:
                read(raw)
            self.assertEqual(caught.exception.diagnostic.code, "RESULT_CSDF_INVALID")
            self.assertEqual(caught.exception.line, line)
            self.assertEqual(caught.exception.diagnostic.message, f"section mismatch: {name}")
        incomplete = analog.rsplit(b"#C", 1)[0] + b"#;" + digital
        with self.assertRaises(ReportError) as caught:
            read(incomplete)
        self.assertEqual(caught.exception.diagnostic.code, "RESULT_CSDF_INVALID")
        self.assertEqual(caught.exception.line, original.analog.line)
        self.assertEqual(
            caught.exception.diagnostic.message, "analog section missing coverage endpoint"
        )

    def test_empty_title_and_unsupported_version_locate_their_own_field(self):
        waveform = read(RAW)
        for name, replacement in (("TITLE", ""), ("VERSION", "unsupported")):
            with self.subTest(field=name):
                field = waveform.analog.field(name)
                old = f"{name}='{field.token}'".encode("ascii")
                changed = RAW.replace(old, f"{name}='{replacement}'".encode("ascii"), 1)
                with self.assertRaises(ReportError) as caught:
                    read(changed)
                self.assertEqual(caught.exception.line, field.line)

    def test_inventory_preserves_section_aliases_headers_counts_and_digest(self):
        wave = read(RAW)
        inv = wave.inventory()
        self.assertEqual(inv["sha256"], hashlib.sha256(RAW).hexdigest())
        self.assertEqual(inv["writer"], "PSpice 16.2.0 (JUNE 2008)")
        self.assertEqual(inv["solver_samples"], "unknown")
        self.assertEqual(len(wave.analog.channels), 42)
        self.assertEqual(len(wave.digital.channels), 26)
        self.assertEqual(sum(len(c.aliases) for c in wave.analog.channels), 133)
        self.assertEqual(sum(len(c.aliases) for c in wave.digital.channels), 35)
        self.assertEqual(len(wave.analog.records), 6)
        self.assertEqual(len(wave.digital.records), 7)
        self.assertEqual(len({r.time for r in wave.digital.records}), 6)
        self.assertEqual(wave.analog.channel("v(B)"), wave.analog.channel("V(R1:1)"))
        self.assertEqual(wave.analog.channel("V(a)").index, 13)
        self.assertEqual(wave.analog.channel("V(b)").index, 14)
        self.assertEqual(wave.digital.channel("OUT").index, 21)
        self.assertNotIn("contacts", inv)
        self.assertNotIn("resistance", inv)
        self.assertIsInstance(json.dumps(inv), str)

    def test_stored_power_is_not_computed_and_signed_voltage_is_explicitly_derived(self):
        wave = read(RAW)
        for seconds, expected in (("0", "2.8434"), ("292.5e-9", "-3.3915"), ("1e-5", "-1.6653")):
            t = Decimal(seconds)
            with self.subTest(time=seconds):
                sample = wave.voltage("R1:1", "R1:2", t)
                self.assertEqual(sample.value, expected)
                self.assertEqual(Decimal(wave.voltage("a", "b", t).value), -Decimal(expected))
                doc = sample.document()
                self.assertEqual(doc["sampling"], "derived")
                self.assertEqual(doc["unit"], "V")
                self.assertEqual(doc["operands"][0]["requested"], "V(R1:1)")
                self.assertEqual(doc["operands"][1]["requested"], "V(R1:2)")
        self.assertEqual(wave.voltage("a", "0", ZERO).value, "0.1236")
        self.assertEqual(wave.voltage("0", "a", ZERO).value, "-0.1236")
        self.assertEqual(wave.voltage("0", "0", ZERO).value, "0")
        self.assertEqual(wave.voltage("a", "R1:2", ZERO).value, "0.0000")
        ground = wave.voltage("a", "0", ZERO).document()["operands"][1]
        self.assertEqual(
            ground, {"requested": "0", "token": "0", "basis": "SPICE ground", "unit": "V"}
        )
        stored = wave.query("W(R1)", ZERO).document()
        self.assertEqual(stored["value"], "1.078E-02")
        self.assertEqual(stored["sampling"], "stored-csdf-analog")
        self.assertEqual(stored["unit"], "W")
        self.assertEqual(stored["record_line"], 30)
        self.assertEqual(stored["origin"], {"line": 33, "column": 14})
        self.assertEqual(stored["column"], 23)
        self.assertEqual(stored["column_token"], "17")
        changed = read(RAW.replace(b"1.078E-02:17", b"9.999E-02:17", 1))
        self.assertEqual(changed.query("W(R1)", ZERO).value, "9.999E-02")
        self.assertEqual(changed.voltage("b", "a", ZERO).value, "2.8434")

    def test_changes_to_sign_alias_time_and_hex_columns_are_observable(self):
        for old, new, expected in (
            (b"2.967E00:e", b"-2.967E00:e", "-3.0906"),
            (b"1.236E-01:d 2.967E00:e", b"2.967E00:e 1.236E-01:d", "2.8434"),
            (b"1.236E-01:d 2.967E00:e", b"1.236E-01:e 2.967E00:d", "-2.8434"),
        ):
            with self.subTest(new=new):
                raw = RAW.replace(old, new, 1)
                wave = read(raw)
                self.assertEqual(wave.voltage("b", "a", ZERO).value, expected)
                self.assertEqual(wave.inventory()["sha256"], hashlib.sha256(raw).hexdigest())
        renamed = read(RAW.replace(b"'V(b)'", b"'V(renamed)'", 1))
        self.assertEqual(renamed.voltage("renamed", "a", ZERO).value, "2.8434")
        with self.assertRaises(ReportError):
            renamed.voltage("b", "a", ZERO)
        shifted = read(RAW.replace(b"3.2001517057E-08 42", b"3.3001517057E-08 42", 1))
        self.assertEqual(shifted.query("V(b)", Decimal("3.3001517057e-8")).value, "2.967E00")
        with self.assertRaises(ReportError):
            shifted.query("V(b)", Decimal("3.2001517057e-8"))

    def test_all_analog_words_and_aliases_retain_exact_token_and_location(self):
        wave = read(RAW)
        lines = RAW.decode("ascii").splitlines()
        for section in (wave.analog, wave.digital):
            for field in section.header:
                self.assertTrue(
                    lines[field.line - 1][field.column - 1 :].startswith(
                        f"{field.name}='{field.token}'"
                    )
                )
            for channel in section.channels:
                for alias in channel.aliases:
                    self.assertTrue(
                        lines[alias.line - 1][alias.column - 1 :].startswith(f"'{alias.name}'")
                    )
            for record in section.records:
                self.assertEqual(lines[record.line - 1].split()[1], record.time_token)
                for word in record.words:
                    self.assertTrue(
                        lines[word.line - 1][word.column - 1 :].startswith(
                            f"{word.token}:{word.column_token}"
                        )
                    )
                    self.assertEqual(int(word.column_token, 16), word.index)
                    if section.kind == "analog":
                        for alias in section.channels[word.index - 1].aliases:
                            sample = wave.query(alias.name, record.time)
                            self.assertEqual(sample.value, word.token)
                            self.assertEqual(sample.word, word)
        self.assertEqual(wave.query("W(R1)", ZERO).document()["time_token"], "0.0000000000E00")

    def test_duplicate_digital_times_transitions_and_word_order_are_not_collapsed(self):
        wave = read(RAW)
        events = wave.events(Decimal("46e-9"))
        self.assertEqual(
            [(r.line, r.words[0].index, r.words[0].token) for r in events.records],
            [(87, 3, "+361"), (89, 5, "+361")],
        )
        doc = events.document()
        self.assertEqual(doc["sampling"], "stored-csdf-digital-updates")
        self.assertEqual([r["words"][0]["column"] for r in doc["records"]], [3, 5])
        self.assertEqual(wave.events(Decimal("1.1827e-6")).records[0].words[0].token, "+36R")
        self.assertEqual(wave.events(Decimal("1.1857e-6")).records[0].words[0].token, "+36F")
        self.assertEqual(
            [w.index for w in wave.events(Decimal("1.1827e-6")).records[0].words], [21, 20]
        )
        repeated = RAW.replace(b"+361:5\n#C 1.182", b"+360:3\n#C 1.182", 1)
        records = read(repeated).events(Decimal("46e-9")).records
        self.assertEqual([r.words[0].token for r in records], ["+361", "+360"])
        self.assertEqual([r.words[0].index for r in records], [3, 3])

    def test_missing_exact_analog_coordinate_reports_original_neighbor_tokens(self):
        wave = read(RAW)
        cases = [
            (Decimal("46e-9"), "3.2001517057E-08, 6.4003250837E-08"),
            (Decimal("11e-6"), "1.0000000000E-05"),
        ]
        for seconds, expected in cases:
            with self.subTest(seconds=seconds), self.assertRaises(ReportError) as caught:
                wave.voltage("b", "a", seconds)
            self.assertEqual(caught.exception.diagnostic.code, "RESULT_TIME_UNAVAILABLE")
            self.assertTrue(caught.exception.diagnostic.message.endswith(expected))
        with self.assertRaises(ReportError) as caught:
            wave.events(Decimal("292.5e-9"))
        self.assertEqual(caught.exception.diagnostic.code, "RESULT_TIME_UNAVAILABLE")
        for seconds in (Decimal("NaN"), Decimal("sNaN"), Decimal("Infinity"), Decimal("-1")):
            with self.subTest(seconds=seconds), self.assertRaises(ReportError):
                wave.query("V(a)", seconds)
        with self.assertRaises(ReportError) as caught:
            wave.query("not stored", ZERO)
        self.assertEqual(caught.exception.diagnostic.code, "RESULT_QUANTITY_UNAVAILABLE")

    def test_malformed_unknown_ambiguous_and_incomplete_layouts_are_located(self):
        cases = [
            (b"COMPLEXVALUES='NO'", b"COMPLEXVALUES='YES'"),
            (b"ALLVALUES='NO'", b"ALLVALUES='YES'"),
            (b"VERSION='PSpice 16.2.0 (JUNE 2008)'", b"VERSION='other'"),
            (b"SOURCE='PSPICE'", b"SOURCE='PSPICE' SOURCE='PSPICE'"),
            (b"SUBTITLE=''", b"UNKNOWN='required semantics'"),
            (b"SUBTITLE=''", b"SUBTITLE='' UNKNOWN='required semantics'"),
            (b"NODES='42'", b"NODES='133'"),
            (b"NODES='42'", b"NODES='4097'"),
            (b"'V(R1:2)'", b"'v(R1:1)'"),
            (b";'V(R1:2)'", b" 'V(R1:2)'"),
            (b"'V(R1:2)'", b"'W(alias)'"),
            (b"'W(R1)'", b"'VALUE(R1)'"),
            (b"0.0000000000E00 42", b"0.0000000000E00 41"),
            (b"9.230E-01:1", b"9.230E-01:2"),
            (b"9.230E-01:1", b"9.230E-01:2b"),
            (b"9.230E-01:1", b"9.230E-01:1g"),
            (b"9.230E-01:1", b""),
            (b"9.230E-01:1", b"NaN:1"),
            (b"9.230E-01:1", b"1e99999:1"),
            (b"9.230E-01:1", b"1" * 129 + b":1"),
            (b"9.230E-01:1", b"1" * 161 + b":1"),
            (b"9.230E-01:1", b"1e100:1"),
            (b"3.2001517057E-08 42", b"0.0000000000E00 42"),
            (b"+36R:15", b"+369:15"),
            (b"4.6000000000E-08 1\n+361:5", b"4.5000000000E-08 1\n+361:5"),
            (b"3.4000000000E-08 1", b"3.4000000000E-08 2"),
            (b"TITLE='osc-TRAN excerpt'", b"TITLE='foreign'"),
            (b"1.0000000000E-05 42", b"9.9990000000E-06 42"),
            (b"#N", b"#X"),
            (b"#C 0.0000000000E00 42", b"#C bad 42"),
            (b"'V(X$c_AtoD1.3)'", b";'V(X$c_AtoD1.3)'"),
            (b"'W(C1)'", b"'W(C1)';"),
            (b"TEMPERATURE='2.700E01'", b"TEMPERATURE='bad'"),
            (b"FORMAT='0 VOLTSorAMPS;EFLOAT : NODEorBRANCH;NODE  '", b"FORMAT='unknown'"),
        ]
        for old, new in cases:
            with self.subTest(old=old, new=new):
                self.assertIn(old, RAW)
                raw = RAW.replace(old, new, 1)
                with self.assertRaises(ReportError) as caught:
                    read(raw)
                self.assertEqual(caught.exception.diagnostic.code, "RESULT_CSDF_INVALID")
                self.assertGreater(caught.exception.line, 0)
                self.assertTrue(caught.exception.diagnostic.remedy)
        for raw in (
            b"",
            RAW.rstrip().removesuffix(b"#;"),
            RAW + b"#H\n",
            RAW + b"\xff\n",
            RAW + b"\x00\n",
            RAW.split(b"#;", 1)[0],
            b"x" * (16 * 1024 * 1024 + 1),
        ):
            with self.subTest(tail=raw[-40:]), self.assertRaises(ReportError):
                read(raw)

    def test_provenance_is_stable_across_line_endings_and_file_relocation(self):
        wave = read(RAW)
        reference = wave.query("W(R1)", ZERO).document()
        for newline in (b"\n", b"\r\n", b"\r"):
            raw = RAW.replace(b"\r\n", b"\n").replace(b"\n", newline)
            changed = read(raw).query("W(R1)", ZERO).document()
            self.assertEqual(changed["sha256"], hashlib.sha256(raw).hexdigest())
            self.assertEqual(changed["origin"], reference["origin"])
            self.assertEqual(changed["record_line"], reference["record_line"])
            self.assertEqual(changed["value"], reference["value"])
        with tempfile.TemporaryDirectory(prefix="csdf stored bytes ") as temp:
            left, right = Path(temp) / "saved.csd", Path(temp) / "relocated waveform.txt"
            left.write_bytes(RAW)
            captured = read(left.read_bytes())
            left.write_bytes(RAW.replace(b"1.078E-02:17", b"1.000E-02:17", 1))
            right.write_bytes(RAW)
            self.assertEqual(captured.query("W(R1)", ZERO).document(), reference)
            self.assertEqual(read(right.read_bytes()).query("W(R1)", ZERO).document(), reference)
            self.assertEqual(right.read_bytes(), RAW)
            self.assertNotEqual(left.read_bytes(), RAW)

    def test_snapshot_and_nested_domain_values_are_immutable(self):
        raw = bytearray(RAW)
        wave = read(raw)
        raw[:] = b"changed after capture"
        self.assertEqual(wave.raw, RAW)
        self.assertEqual(wave.query("W(R1)", ZERO).value, "1.078E-02")
        with self.assertRaises(FrozenInstanceError):
            wave.analog.records[0].words[0].token = "changed"
        with self.assertRaises(FrozenInstanceError):
            wave.analog.channels[0].aliases[0].name = "changed"
        doc = wave.inventory()
        doc["sections"][0]["channels"][0]["aliases"] = ("changed",)
        self.assertEqual(
            wave.inventory()["sections"][0]["channels"][0]["aliases"][0], "V(X$c_AtoD1.3)"
        )

    def test_time_conversion_and_subtraction_ignore_caller_and_default_decimal_context(self):
        wave = read(RAW)
        wanted = wave.voltage("b", "a", Decimal("292.5e-9")).document()
        saved = DefaultContext.copy()
        try:
            DefaultContext.prec = 2
            DefaultContext.rounding = ROUND_UP
            DefaultContext.traps[Inexact] = True
            DefaultContext.traps[Rounded] = True
            with localcontext() as context:
                context.prec = 2
                context.rounding = ROUND_UP
                context.traps[Inexact] = True
                context.traps[Rounded] = True
                self.assertEqual(parse_time("292.5 ns"), Decimal("2.925e-7"))
                self.assertEqual(wave.voltage("b", "a", parse_time("292.5 ns")).document(), wanted)
                self.assertEqual(read(RAW).inventory(), wave.inventory())
                self.assertEqual(wave.events(parse_time("46 ns")).records[1].words[0].index, 5)
        finally:
            DefaultContext.prec = saved.prec
            DefaultContext.rounding = saved.rounding
            DefaultContext.traps = saved.traps.copy()

    def test_current_and_section_local_aliases_have_distinct_kinds_and_units(self):
        raw = RAW.replace(b"'W(R1)'", b"'I(R1)'", 1).replace(b"'reset'", b"'I(R1)'", 1)
        wave = read(raw)
        sample = wave.query("i(r1)", ZERO).document()
        self.assertEqual(
            (sample["unit"], sample["kind"], sample["value"]), ("A", "analog", "1.078E-02")
        )
        digital = wave.digital.channel("i(r1)")
        self.assertEqual((digital.index, digital.unit, digital.kind), (1, "logic", "digital"))

    def test_time_query_grammar_is_bounded_exact_and_case_sensitive(self):
        for token, expected in (
            ("0 s", "0"),
            ("46 ns", "46e-9"),
            ("1 ms", "0.001"),
            ("1  us", "0.000001"),
            ("1 ps", "1e-12"),
        ):
            self.assertEqual(parse_time(token), Decimal(expected))
        self.assertEqual(parse_time("46e-9", bare_seconds=True), Decimal("46e-9"))
        for token in (
            "46",
            "NaN s",
            "-1 s",
            "1 NS",
            "1\tns",
            "1e999 s",
            "1e-99 ps",
            "1" * 161 + " s",
            "1e-301 s",
            "1_0 s",
            "1 s ",
        ):
            with self.subTest(token=token), self.assertRaises(ReportError) as caught:
                parse_time(token)
            self.assertEqual(caught.exception.diagnostic.code, "RESULT_TIME_UNAVAILABLE")

    def test_time_decimal_order_is_checked_after_exact_unit_scaling(self):
        with localcontext() as context:
            context.prec = 2
            context.Emin = -2
            context.Emax = 2
            for signal in context.traps:
                context.traps[signal] = True

            self.assertEqual(parse_time("1e111 ps"), Decimal("1e99"))
            self.assertEqual(parse_time("1e-87 ps"), Decimal("1e-99"))
            self.assertFalse(any(context.flags.values()))

            for token in ("1e112 ps", "1e-88 ps"):
                with self.subTest(token=token), self.assertRaises(ReportError) as caught:
                    parse_time(token)
                self.assertEqual(caught.exception.diagnostic.code, "RESULT_TIME_UNAVAILABLE")
                self.assertFalse(any(context.flags.values()))

    def test_time_zero_and_written_literal_digit_limits_are_distinct(self):
        self.assertEqual(parse_time("0e300 ps"), Decimal("0"))
        for token in ("0e301 ps", "1." + "1" * 128 + " s"):
            with self.subTest(token=token), self.assertRaises(ReportError) as caught:
                parse_time(token)
            self.assertEqual(caught.exception.diagnostic.code, "RESULT_TIME_UNAVAILABLE")

        self.assertEqual(parse_time("1." + "1" * 127 + " s"), Decimal("1." + "1" * 127))

    def test_stored_analog_numeric_order_error_uses_the_word_source_line(self):
        malformed = RAW.replace(b"3.697E-03:17", b"1e100:17", 1)
        with self.assertRaises(ReportError) as caught:
            read(malformed)
        self.assertEqual(caught.exception.diagnostic.code, "RESULT_CSDF_INVALID")
        self.assertEqual(caught.exception.line, 63)

        accepted = read(RAW.replace(b"3.697E-03:17", b"1e99:17", 1))
        self.assertEqual(accepted.query("W(R1)", Decimal("1e-5")).value, "1e99")

    def test_diagnostics_locate_the_changed_record_word_header_and_control(self):
        for old, new, line in (
            (b"COMPLEXVALUES='NO'", b"COMPLEXVALUES='YES'", 7),
            (b"9.230E-01:1", b"bad:1", 31),
            (b"#C 3.2001517057E-08 42", b"#C 0.0000000000E00 42", 36),
            (b"+361:5\n#C 1.182", b"+369:5\n#C 1.182", 90),
        ):
            with self.subTest(old=old), self.assertRaises(ReportError) as caught:
                read(RAW.replace(old, new, 1))
            self.assertEqual(caught.exception.line, line)
        for raw in (b"#H\r\n\x00", b"#H\r\x00", b"#H\n\xff"):
            with self.subTest(raw=raw), self.assertRaises(ReportError) as caught:
                read(raw)
            self.assertEqual(caught.exception.line, 2)

    def test_exact_difference_spans_more_digits_than_the_input_or_caller_precision(self):
        raw = RAW.replace(b"1.236E-01:d 2.967E00:e", b"1e-99:d 1e99:e", 1)
        with localcontext() as context:
            context.prec = 2
            context.Emax = 2
            context.Emin = -2
            for signal in context.traps:
                context.traps[signal] = True
            wave = read(raw)
            self.assertEqual(wave.voltage("b", "a", ZERO).value, "9" * 99 + "." + "9" * 99)
            self.assertEqual(parse_time("292.5 ns"), Decimal("2.925e-7"))


if __name__ == "__main__":
    unittest.main()
