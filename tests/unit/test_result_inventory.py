"""Saved-report inventory through the public terminal boundary."""

import json
from decimal import Decimal
from pathlib import Path

import pytest

from plaineda.analysis import csdf_readback, pspice_readback, touchstone_readback
from plaineda.cli import main
from plaineda.core.document import canonical_json

SAVED = Path(__file__).resolve().parents[1] / "fixtures/analysis"
AC = SAVED / "pspice-ac-print/sweep.out"
CSDF = SAVED / "csdf/osc-excerpt.csd"
NETWORK = b"# GHz S RI R 50\n1 0 0 .25 -.5 0 .125 0 0\n2 .1 .2 .3 .4 .5 .6 .7 .8\n"


def test_ac_inventory_counts_shared_axis_once_and_selects_printed_phase(capsys):
    assert main(["result", str(AC)]) == 0
    output = capsys.readouterr()
    report = pspice_readback.read(AC.read_bytes())
    assert output.err == ""
    assert f"AC Print profile: {report.identity.profile}" in output.out
    assert "401 stored frequencies, 10.00 to 1.000E+5 Hz" in output.out
    assert output.out.count("stored frequencies") == 1
    assert "  VP(OUT) [deg]\n" in output.out
    assert "--coordinates" in output.out
    assert main(["result", str(AC), "VP(OUT)", "--at", "1 kHz"]) == 0
    assert capsys.readouterr().out == "VP(OUT): -7.234E+01 deg at 1.000E+03 Hz\n"
    assert main(["result", str(AC), "VP(OUT)", "--at", "1001 Hz"]) == 1
    output = capsys.readouterr()
    assert output.out == "" and "frequency unavailable" in output.err


@pytest.mark.parametrize("labels", [b"!Port1::input\n!Port2::output\n", b""])
def test_touchstone_ordinals_labels_and_directional_order(capsys, tmp_path, labels):
    path = tmp_path / "network.s2p"
    path.write_bytes(labels + NETWORK)
    assert main(["result", str(path)]) == 0
    output = capsys.readouterr().out
    assert "2 stored frequencies, 1E+9 to 2E+9 Hz" in output
    assert "Common reference: 50 ohm" in output
    assert [line.strip() for line in output.splitlines() if "[1]" in line] == [
        f"{name} [1] (dimensionless; outgoing port {outgoing}, incident port {incident})"
        for name, outgoing, incident in (
            ("S11", 1, 1),
            ("S21", 2, 1),
            ("S12", 1, 2),
            ("S22", 2, 2),
        )
    ]
    ports = [line.strip() for line in output.splitlines() if line.startswith("  Port")]
    assert ports == (
        ["Port 1: Port1::input", "Port 2: Port2::output"]
        if labels else ["Port 1", "Port 2"]
    )
    assert "--coordinates" in output
    assert main(["result", str(path), "S21", "--at", "1 GHz", "--json"]) == 0
    sample = json.loads(capsys.readouterr().out)
    assert sample["value"] == [".25", "-.5"]
    assert (sample["outgoing_port"], sample["incident_port"]) == (2, 1)
    assert main(["result", str(path), "S12", "--at", "1 GHz"]) == 0
    assert "S12: 0 + (.125)j 1 at 1E+9 Hz" in capsys.readouterr().out


def test_csdf_channel_aliases_units_coverage_and_event_order(capsys):
    waveform = csdf_readback.read(CSDF.read_bytes())
    assert main(["result", str(CSDF)]) == 0
    output = capsys.readouterr().out
    assert "Analog: 6 records, 0E-10 to 0.000010000000000 s" in output
    assert "Digital: 7 records, 6 distinct times, 0E-10 to 0.000010000000000 s" in output
    channels = [line for line in output.splitlines() if line.startswith("  Column")]
    expected = [
        f"  Column {channel.index}: " + "; ".join(a.name for a in channel.aliases)
        + f" [{channel.unit if section.kind == 'analog' else 'digital updates; use --events'}]"
        for section in (waveform.analog, waveform.digital)
        for channel in section.channels
    ]
    assert channels == expected
    row = next(line for line in channels if "V(b);" in line)
    assert "V(R1:1)" in row and row.endswith("[V]")
    assert "  Column 23: W(R1) [W]" in output
    assert "--coordinates" in output
    assert main(["result", str(CSDF), "W(R1)", "--at", "0 s"]) == 0
    assert capsys.readouterr().out == "W(R1): 1.078E-02 W at 0 s\n"
    assert main(["result", str(CSDF), "--events", "--at", "46 ns"]) == 0
    output = capsys.readouterr().out.splitlines()
    records = waveform.events(Decimal("46e-9")).records
    assert len(output) == 3 and "2 records" in output[0]
    assert [int(line.split(":", 1)[0].split()[-1]) for line in output[1:]] == [
        record.line for record in records
    ]
    assert main(["result", str(CSDF), "W(R1)", "--at", "46 ns"]) == 1
    output = capsys.readouterr()
    assert output.out == "" and "analog time unavailable" in output.err


@pytest.mark.parametrize("kind", ["ac", "touchstone", "csdf"])
@pytest.mark.parametrize("machine", [False, True])
def test_inventory_captures_once_and_json_matches_public_reader(
    capsys, tmp_path, monkeypatch, kind, machine
):
    source, reader = {
        "ac": (AC.read_bytes(), pspice_readback.read),
        "touchstone": (NETWORK, touchstone_readback.read),
        "csdf": (CSDF.read_bytes(), csdf_readback.read),
    }[kind]
    path = tmp_path / "renamed.data"
    path.write_bytes(source)
    parsed = reader(source)
    inventory = parsed.inventory()
    expected = (
        canonical_json(inventory) if kind == "ac" else json.dumps(inventory)
    )
    original = Path.read_bytes
    visits = []

    def capture(target):
        raw = original(target)
        if target == path:
            visits.append(target)
            target.write_bytes(b"invalid replacement\n")
        return raw

    monkeypatch.setattr(Path, "read_bytes", capture)
    assert main(["result", str(path), *(["--json"] if machine else [])]) == 0
    output = capsys.readouterr()
    assert visits == [path] and output.err == ""
    if machine:
        assert json.loads(output.out) == json.loads(expected)
    else:
        assert "--coordinates" in output.out
        assert not output.out.startswith("{")


def test_truncated_csdf_terminator_refuses_without_partial_inventory(capsys, tmp_path):
    path = tmp_path / "broken.csd"
    path.write_bytes(CSDF.read_bytes().rstrip().removesuffix(b"#;"))
    assert main(["result", str(path)]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "digital section missing terminator" in output.err
    assert str(path) + ":line " in output.err


@pytest.mark.parametrize(
    "raw,message",
    [
        (NETWORK + b"3 0 0\n", "expected a frequency and four RI pairs"),
        (AC.read_bytes().replace(b"3.183E-03", b"bad-value"), "expected three"),
    ],
    ids=["touchstone", "ac"],
)
def test_invalid_late_frequency_record_prevents_inventory(capsys, tmp_path, raw, message):
    path = tmp_path / "broken.data"
    path.write_bytes(raw)
    assert main(["result", str(path)]) == 1
    output = capsys.readouterr()
    assert output.out == "" and message in output.err
