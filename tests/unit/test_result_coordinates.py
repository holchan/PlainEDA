"""Public discovery of stored frequency and time coordinates."""

import hashlib
import json
from decimal import Decimal
from pathlib import Path

import pytest

from plaineda.cli import main

SAVED = Path(__file__).resolve().parents[1] / "fixtures/analysis"


def result(capsys, report, *query):
    code = main(["result", str(report), *query, "--json"])
    return code, json.loads(capsys.readouterr().out)


def test_print_table_retains_rounded_frequency_and_two_physical_rows(capsys):
    report = SAVED / "pspice-ac-print/sweep.out"
    code, doc = result(capsys, report, "--coordinates")
    assert code == 0
    current, voltage = doc["series"]
    assert current["quantities"] == ["IM(V_PRINT4)", "IP(V_PRINT4)"]
    assert voltage["quantities"] == ["VM(OUT)", "VP(OUT)"]
    for group in (current, voltage):
        point = group["records"][1]
        assert point["token"] == "1.023E+01"
        assert Decimal(point["value"]) == Decimal("10.23")
        code, value = result(capsys, report, group["quantities"][0], "--at", point["value"] + " Hz")
        assert code == 0
        assert value["origin"]["data_line"] == point["line"]
    assert current["records"][1]["line"] < voltage["records"][1]["line"]


def test_touchstone_signed_zero_and_exact_ghz_to_hz(capsys, tmp_path):
    report = tmp_path / "renamed network.dat"
    raw = b"# GHz S RI R 50\n-0.00 0 0 1 0 0 0 1 0\n1.0000000000000000000001 0 0 .5 0 0 0 0 0\n"
    report.write_bytes(raw)
    code, doc = result(capsys, report, "--coordinates")
    assert code == 0 and doc["sha256"] == hashlib.sha256(raw).hexdigest()
    (group,) = doc["series"]
    zero, positive = group["records"]
    assert zero == {"value": "0", "line": 2, "token": "-0.00"}
    assert Decimal(positive["value"]) == Decimal("1000000000.0000000000001")
    for row, real in ((zero, "1"), (positive, ".5")):
        code, sample = result(capsys, report, "S21", "--at", row["value"] + " " + group["unit"])
        assert code == 0 and sample["value"] == [real, "0"]


def test_csdf_listing_matches_each_digital_update_and_its_section(capsys):
    report = SAVED / "csdf/osc-excerpt.csd"
    code, doc = result(capsys, report, "--coordinates")
    assert code == 0
    analog, digital = doc["series"]
    assert (analog["kind"], digital["kind"]) == ("csdf-analog", "csdf-digital")
    time = Decimal("46e-9")
    assert all(Decimal(r["value"]) != time for r in analog["records"])
    updates = [r["line"] for r in digital["records"] if Decimal(r["value"]) == time]
    code, events = result(capsys, report, "--events", "--at", "46 ns")
    assert code == 0 and len(updates) == 2
    assert updates == [r["line"] for r in events["records"]]


@pytest.mark.parametrize(
    "query",
    [
        ["S21"],
        ["--at", "0 Hz"],
        ["--at-s", "0"],
        ["--at-hz", "0"],
        ["--events"],
        ["--voltage", "a", "b"],
    ],
)
def test_coordinate_listing_refuses_mixed_query_before_read(capsys, tmp_path, query):
    report = tmp_path / "absent.s2p"
    code, error = result(capsys, report, "--coordinates", *query)
    assert code == 1 and error["error"] == "RESULT_QUERY_INVALID"
    assert error["location"] == str(report)


@pytest.mark.parametrize("format", ["ac-print", "touchstone"])
def test_coordinate_listing_uses_one_captured_payload(capsys, tmp_path, monkeypatch, format):
    raw = (
        (SAVED / "pspice-ac-print/sweep.out").read_bytes()
        if format == "ac-print"
        else b"# Hz S RI R 50\n1 0 0 1 0 0 0 0 0\n"
    )
    report = tmp_path / "saved.data"
    report.write_bytes(raw)
    original = Path.read_bytes
    visits = []

    def capture(path):
        data = original(path)
        if path == report:
            visits.append(path)
            report.write_bytes(b"invalid replacement\n")
        return data

    monkeypatch.setattr(Path, "read_bytes", capture)
    code, listing = result(capsys, report, "--coordinates")
    assert code == 0 and visits == [report]
    assert listing["sha256"] == hashlib.sha256(raw).hexdigest()
    assert listing["series"][0]["kind"] == format


def test_coordinate_human_rows_follow_report_order_and_one_based_lines(capsys, tmp_path):
    report = tmp_path / "saved.data"
    report.write_bytes(
        b"! directional sample\n# MHz S RI R 50\n0 0 0 1 0 0 0 0 0\n.0000025 0 0 .5 0 0 0 0 0\n"
    )
    assert main(["result", str(report), "--coordinates"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "touchstone S11, S21, S12, S22 (line 2)",
        "  0 Hz  (line 3)",
        "  2.5 Hz  (line 4)",
    ]
