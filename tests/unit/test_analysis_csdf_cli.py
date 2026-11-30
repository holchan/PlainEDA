"""Public stored-waveform queries retain dimensions, record order and one capture."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from plaineda.cli import command_interface, main

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/analysis/csdf/osc-excerpt.csd"
RAW = FIXTURE.read_bytes()


@pytest.fixture
def report(tmp_path):
    path = tmp_path / "relocated waveform.data"
    path.write_bytes(RAW)
    return path


def invoke(capsys, report, *arguments, machine=True, before=True):
    flags = ["--json"] if machine else []
    tokens = ["result", str(report), *arguments]
    code = main([*flags, *tokens] if before else [*tokens, *flags])
    output = capsys.readouterr()
    return code, json.loads(output.out) if machine else output.out


@pytest.mark.parametrize("before", [False, True])
def test_stored_power_and_derived_voltage_keep_public_output(capsys, report, before):
    code, power = invoke(capsys, report, "W(R1)", "--at", "0 s", before=before)
    assert code == 0
    assert (power["value"], power["unit"], power["sampling"]) == (
        "1.078E-02",
        "W",
        "stored-csdf-analog",
    )
    assert power["column_token"] == "17"
    assert power["origin"] == {"line": 33, "column": 14}
    code, voltage = invoke(
        capsys, report, "--voltage", "R1:1", "R1:2", "--at-s", "292.5e-9", before=before
    )
    assert code == 0
    assert (voltage["value"], voltage["unit"], voltage["sampling"]) == ("-3.3915", "V", "derived")
    assert [operand["requested"] for operand in voltage["operands"]] == ["V(R1:1)", "V(R1:2)"]
    assert power["sha256"] == voltage["sha256"] == hashlib.sha256(RAW).hexdigest()


def test_csdf_query_units_scale_before_seconds_order_and_keep_stored_provenance(capsys, tmp_path):
    assert RAW.count(b"XEND='1.000E-05'") == 2
    assert RAW.count(b"#C 1.0000000000E-05") == 2
    raw = RAW.replace(b"XEND='1.000E-05'", b"XEND='1.000E88'")
    raw = raw.replace(b"#C 1.0000000000E-05", b"#C 1.0000000000E88")
    report = tmp_path / "wide-time waveform.csd"
    report.write_bytes(raw)

    results = []
    for arguments in (
        ("W(R1)", "--at", "1e100 ps"),
        ("W(R1)", "--at", "1e88 s"),
        ("W(R1)", "--at-s", "1e88"),
    ):
        code, result = invoke(capsys, report, *arguments)
        assert code == 0
        results.append(result)

    assert results[0] == results[1] == results[2]
    assert (results[0]["value"], results[0]["unit"]) == ("3.697E-03", "W")
    assert results[0]["time_token"] == "1.0000000000E88"
    assert results[0]["record_line"] == 60

    code, missing = invoke(capsys, report, "W(R1)", "--at", "2e100 ps")
    assert code == 1
    assert missing["error"] == "RESULT_TIME_UNAVAILABLE"
    assert "1.0000000000E88" in missing["message"]

    code, outside = invoke(capsys, report, "W(R1)", "--at", "1e112 ps")
    assert code == 1
    assert outside["error"] == "RESULT_TIME_UNAVAILABLE"


def test_digital_records_keep_duplicate_time_and_file_order(capsys, report):
    code, events = invoke(capsys, report, "--events", "--at", "46 ns")
    assert code == 0
    assert events["sampling"] == "stored-csdf-digital-updates"
    assert len(events["records"]) == 2
    words = [word for record in events["records"] for word in record["words"]]
    assert [word["column"] for word in words] == [3, 5]
    assert [word["token"] for word in words] == ["+361", "+361"]
    assert events["records"][0]["line"] < events["records"][1]["line"]


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        (("W(R1)", "--at", "0 s"), "W(R1): 1.078E-02 W at 0 s"),
        (("--voltage", "R1:1", "R1:2", "--at", "0 s"), "2.8434 V at 0 s (derived)"),
        (("--events", "--at", "46 ns"), "2 records"),
    ],
)
def test_human_queries_show_units_derived_basis_and_each_event(capsys, report, arguments, expected):
    code, output = invoke(capsys, report, *arguments, machine=False)
    assert code == 0
    assert expected in output
    if "--events" in arguments:
        assert output.count("=+361") == 2
        assert output.count("  line ") == 2


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        (("--at", "0 s"), "RESULT_QUERY_INVALID"),
        (("W(R1)",), "RESULT_QUERY_INVALID"),
        (("--events",), "RESULT_QUERY_INVALID"),
        (("W(R1)", "--events", "--at", "0 s"), "RESULT_QUERY_INVALID"),
        (("--voltage", "a", "b", "--events", "--at", "0 s"), "RESULT_QUERY_INVALID"),
        (("W(R1)", "--at", "0 s", "--at-s", "0"), "RESULT_QUERY_INVALID"),
        (("W(R1)", "--at-hz", "0"), "RESULT_QUERY_INVALID"),
        (("W(R1)", "--at", "46 ns"), "RESULT_TIME_UNAVAILABLE"),
        (("UNKNOWN", "--at", "0 s"), "RESULT_QUANTITY_UNAVAILABLE"),
        (("--voltage", "missing", "a", "--at", "0 s"), "RESULT_QUANTITY_UNAVAILABLE"),
        (("W(R1)", "--at", "NaN s"), "RESULT_TIME_UNAVAILABLE"),
    ],
)
def test_invalid_or_unstored_queries_refuse_with_report_location(
    capsys, report, arguments, expected
):
    code, result = invoke(capsys, report, *arguments)
    assert code == 1
    assert result["error"] == expected
    assert str(report) in result["location"]
    if arguments == ("W(R1)", "--at", "46 ns"):
        assert "3.2001517057E-08" in result["message"]
        assert "6.4003250837E-08" in result["message"]


@pytest.mark.parametrize("arguments", [("--events",), ("--at-s", "0"), ("--voltage", "a", "b")])
def test_time_and_event_selectors_do_not_change_frequency_formats(capsys, tmp_path, arguments):
    source = tmp_path / "network.s2p"
    source.write_bytes(b"# Hz S RI R 50\n1000 1 0 2 0 3 0 4 0\n")
    code, result = invoke(capsys, source, *arguments)
    assert code == 1
    assert result["error"] == "RESULT_QUERY_INVALID"
    assert "frequency" in result["remedy"]


@pytest.mark.parametrize(
    "arguments",
    [(), ("--coordinates",), ("W(R1)", "--at", "0 s"), ("--events", "--at", "46 ns")],
)
def test_inventory_and_queries_parse_one_captured_byte_snapshot(capsys, report, arguments):
    original = Path.read_bytes
    visits = []

    def capture(path):
        payload = original(path)
        if path.resolve() == report.resolve():
            visits.append(path)
            report.write_bytes(b"not a second valid report\n")
        return payload

    with patch.object(Path, "read_bytes", capture):
        code, result = invoke(capsys, report, *arguments)
    assert code == 0
    assert len(visits) == 1
    assert result["sha256"] == hashlib.sha256(RAW).hexdigest()
    assert report.read_bytes() != RAW


@pytest.mark.parametrize("arguments", [(), ("--coordinates",), ("W(R1)", "--at", "0 s")])
def test_late_incomplete_data_refuses_before_inventory_or_query(capsys, report, arguments):
    report.write_bytes(RAW.rsplit(b"#;", 1)[0] + b"#BROKEN\n")
    code, result = invoke(capsys, report, *arguments)
    assert code == 1
    assert result["error"] == "RESULT_CSDF_INVALID"
    assert str(report) + ":line " in result["location"]


@pytest.mark.parametrize("before", [False, True])
def test_all_retained_common_options_parse_in_both_positions(before):
    for option, value, field in (
        ("--json", None, "json"),
        ("--workspace", "workspace with spaces", "workspace"),
        ("--project", "preferences.toml", "project"),
        ("--library", "private=library with spaces", "library"),
    ):
        shared = [option, *([value] if value is not None else [])]
        tokens = ["result", "saved waveform.data", "W(R1)", "--at", "0 s"]
        parsed = command_interface().root.parse_args(
            [*shared, *tokens] if before else [*tokens, *shared]
        )
        assert getattr(parsed, field)
        assert parsed.command == "result"
        assert parsed.quantity == "W(R1)"
        assert parsed.at == "0 s"


@pytest.mark.parametrize("newline", [b"\n", b"\r\n", b"\r"])
def test_renamed_csdf_requires_a_complete_header_marker_with_each_line_ending(
    capsys, report, newline
):
    raw = RAW.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    raw = b" \t\n" + raw.replace(b"#H\n", b"#H \t\n", 1)
    raw = raw.replace(b"\n", newline)
    report.write_bytes(raw)
    code, inventory = invoke(capsys, report)
    assert code == 0
    assert inventory["sha256"] == hashlib.sha256(raw).hexdigest()
    assert [section["kind"] for section in inventory["sections"]] == ["analog", "digital"]


@pytest.mark.parametrize("compact", [False, True])
def test_header_prefix_preserves_existing_touchstone_acceptance_and_refusal(
    capsys, tmp_path, compact
):
    source = tmp_path / "network.data"
    header = b"#Hz S RI R 50\n" if compact else b"# Hz S RI R 50\n"
    source.write_bytes(header + b"1000000000 1 0 .25 -.5 0 .125 1 0\n")
    code, result = invoke(capsys, source, "S21", "--at", "1 GHz")
    if compact:
        assert code == 1
        assert result["error"] == "RESULT_TOUCHSTONE_INVALID"
    else:
        assert code == 0
        assert result["value"] == [".25", "-.5"]
        assert result["at_hz"] == "1000000000"


def test_relocated_source_package_runs_outside_checkout_with_low_decimal_precision(tmp_path):
    repository = Path(__file__).resolve().parents[2]
    package = tmp_path / "source package"
    shutil.copytree(
        repository / "src", package / "src", ignore=shutil.ignore_patterns("__pycache__")
    )
    report = package / "saved waveform.data"
    report.write_bytes(RAW)
    outside = tmp_path / "outside"
    outside.mkdir()
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(package / "src")
    flags = ["-B", *(["-O"] if sys.flags.optimize else [])]
    program = (
        "from decimal import getcontext, Inexact, Rounded; "
        "c=getcontext(); c.prec=2; c.traps[Inexact]=True; c.traps[Rounded]=True; "
        "from plaineda.cli import main; raise SystemExit(main())"
    )
    completed = subprocess.run(
        [
            sys.executable,
            *flags,
            "-c",
            program,
            "--json",
            "result",
            str(report),
            "--voltage",
            "R1:1",
            "R1:2",
            "--at",
            "292.5 ns",
        ],
        cwd=outside,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout)
    assert result["value"] == "-3.3915"
    assert result["sampling"] == "derived"
    assert result["sha256"] == hashlib.sha256(RAW).hexdigest()
    assert report.read_bytes() == RAW
