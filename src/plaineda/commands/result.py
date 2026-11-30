"""Query a captured offline report through the result command."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, cast

from plaineda.commands.parsing import CommandGroup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import canonical_json

if TYPE_CHECKING:
    from plaineda.analysis import csdf_readback, pspice_readback, touchstone_readback
    from plaineda.analysis.readback import CoordinateSeries


def parser(sub: CommandGroup) -> argparse.ArgumentParser:
    result = sub.add_parser("result", help="Read a saved offline analysis result")
    result.add_argument("report", type=Path)
    result.add_argument("quantity", nargs="?")
    result.add_argument("--at", dest="at")
    result.add_argument(
        "--line", help="Positive physical data line in an AC Print quantity's table"
    )
    result.add_argument("--at-hz", dest="at_hz", help=argparse.SUPPRESS)
    result.add_argument("--at-s", help="Exact stored time in seconds (CSDF only)")
    result.add_argument("--voltage", nargs=2, metavar=("POSITIVE", "NEGATIVE"))
    result.add_argument("--events", action="store_true", help="Stored CSDF digital updates")
    result.add_argument(
        "--input-impedance",
        type=int,
        metavar="PORT",
        help="Input impedance at a measured port; "
        "for two ports, terminate the other in --load-ohm or the file reference",
    )
    result.add_argument(
        "--load-ohm",
        metavar="R",
        help="Nonnegative resistive load in ohms (two-port impedance only)",
    )
    result.add_argument(
        "--coordinates", action="store_true", help="List exact stored coordinates and source lines"
    )
    return result


def _show_coordinates(series: tuple[CoordinateSeries, ...], raw: bytes, *, machine: bool) -> int:
    if machine:
        print(
            json.dumps(
                {"sha256": hashlib.sha256(raw).hexdigest(), "series": series},
                sort_keys=True,
                separators=(",", ":"),
            )
        )
    else:
        for group in series:
            quantities = ", ".join(group.get("quantities", ()))
            print(f"{group['kind']} {quantities}".rstrip() + f" (line {group['heading_line']})")
            for record in group["records"]:
                coordinate = record["token"] if group["kind"] == "ac-print" else record["value"]
                print(f"  {coordinate} {group['unit']}  (line {record['line']})")
    return 0


def _show_inventory(
    report: csdf_readback.Waveform | pspice_readback.Report | touchstone_readback.Network,
) -> int:
    from plaineda.analysis import csdf_readback, pspice_readback

    if isinstance(report, csdf_readback.Waveform):
        print("Transient CSDF")
        for section in (report.analog, report.digital):
            records = section.records
            coverage = f"{records[0].time} to {records[-1].time} s"
            detail = f"{len(records)} records"
            if section.kind == "digital":
                detail += f", {len({record.time for record in records})} distinct times"
            print(f"{section.kind.capitalize()}: {detail}, {coverage}")
            for channel in section.channels:
                aliases = "; ".join(alias.name for alias in channel.aliases)
                unit = channel.unit if section.kind == "analog" else "digital updates; use --events"
                print(f"  Column {channel.index}: {aliases} [{unit}]")
    elif isinstance(report, pspice_readback.Report):
        print_rows = report.tables[0].rows
        print(f"AC Print profile: {report.identity.profile}")
        print(
            f"Frequency: {len(print_rows)} stored frequencies, "
            f"{print_rows[0].frequency} to {print_rows[-1].frequency} Hz"
        )
        for page in report.tables:
            for name in page.columns:
                print(f"  {name} [{pspice_readback.UNITS[name[:2]]}]")
    else:
        rows = report.rows
        size = "one-port" if report.basis.ports == 1 else "two-port"
        print(f"Touchstone {size} S RI")
        print(
            f"Frequency: {len(rows)} stored frequencies, "
            f"{rows[0].frequency} to {rows[-1].frequency} Hz"
        )
        for ordinal in range(1, report.basis.ports + 1):
            label = f": {report.basis.labels[ordinal - 1]}" if report.basis.labels else ""
            print(f"  Port {ordinal}{label}")
        print(f"Common reference: {report.basis.reference} ohm")
        for name in report.quantities:
            print(f"  {name} [1] (dimensionless; outgoing port {name[1]}, incident port {name[2]})")
    print("Use --coordinates for exact stored query points.")
    return 0


def run(args: argparse.Namespace) -> int:
    from plaineda.analysis import csdf_readback, pspice_readback, touchstone_readback
    from plaineda.analysis.readback import ReportError, parse_frequency

    if args.load_ohm is not None and (
        args.input_impedance is None
        or args.quantity is not None
        or args.coordinates
        or args.events
        or args.voltage is not None
        or args.at_s is not None
        or args.line is not None
    ):
        raise PlainEDAError(
            "RESULT_QUERY_INVALID", "A load requires a two-port input-impedance frequency query."
        )
    if args.coordinates and (
        args.events
        or any(
            value is not None
            for value in (
                args.quantity,
                args.at,
                args.at_s,
                args.at_hz,
                args.voltage,
                args.input_impedance,
                args.line,
            )
        )
    ):
        raise PlainEDAError(
            "RESULT_QUERY_INVALID",
            "Coordinate listing requires the report alone.",
            str(args.report),
            "List coordinates first, then pass one stored coordinate to a sample or event query.",
        )
    try:
        raw = args.report.read_bytes()
        declared = re.fullmatch(r"\.s([0-9]+)p", args.report.suffix, re.IGNORECASE)
        declared_network = (
            touchstone_readback.read(raw, ports=int(declared[1])) if declared else None
        )
        csdf = declared_network is None and (
            args.report.suffix.lower() == ".csd"
            or re.match(rb"#H[ \t]*(?:\r|\n|$)", raw.lstrip()) is not None
        )
        if csdf:
            if args.line is not None:
                raise PlainEDAError(
                    "RESULT_QUERY_INVALID",
                    "Data-line selection requires one AC Print quantity.",
                    str(args.report),
                    "Use --line with an AC Print report and a saved quantity.",
                )
            if args.input_impedance is not None:
                raise PlainEDAError(
                    "RESULT_QUERY_INVALID",
                    "Input impedance requires Touchstone S RI data.",
                    str(args.report),
                    "Use a one-port or two-port Touchstone export.",
                )
            waveform = csdf_readback.read(raw)
            if args.coordinates:
                return _show_coordinates(waveform.coordinates(), raw, machine=args.json)
            selectors = sum((args.quantity is not None, args.voltage is not None, args.events))
            coordinates = sum((args.at is not None, args.at_s is not None))
            if (
                args.at_hz is not None
                or selectors > 1
                or coordinates > 1
                or bool(selectors) != bool(coordinates)
            ):
                raise PlainEDAError(
                    "RESULT_QUERY_INVALID",
                    "Select one CSDF query and one time, or inventory only.",
                    str(args.report),
                    "Use a stored alias, --voltage POS NEG or --events with --at '46 ns'.",
                )
            if not selectors:
                if not args.json:
                    return _show_inventory(waveform)
                result = waveform.inventory()
            else:
                seconds = csdf_readback.parse_time(
                    args.at_s if args.at_s is not None else args.at,
                    bare_seconds=args.at_s is not None,
                )
                if args.voltage is not None:
                    voltage = waveform.voltage(args.voltage[0], args.voltage[1], seconds)
                    result = voltage.document()
                    if not args.json:
                        print(
                            f"V({args.voltage[0]},{args.voltage[1]}): {voltage.value} V "
                            f"at {seconds} s (derived)"
                        )
                        return 0
                elif args.events:
                    events = waveform.events(seconds)
                    result = events.document()
                    if not args.json:
                        print(f"Digital updates at {seconds} s: {len(events.records)} records")
                        channels = waveform.digital.channels
                        for record in events.records:
                            words = ", ".join(
                                f"{channels[word.index - 1].aliases[0].name}={word.token}"
                                for word in record.words
                            )
                            print(f"  line {record.line}: {words}")
                        return 0
                else:
                    stored = waveform.query(cast(str, args.quantity), seconds)
                    result = stored.document()
                    if not args.json:
                        print(
                            f"{args.quantity}: {stored.value} {stored.channel.unit} at {seconds} s"
                        )
                        return 0
            print(json.dumps(result, sort_keys=True, separators=(",", ":")))
            return 0
        if args.at_s is not None or args.voltage is not None or args.events:
            raise PlainEDAError(
                "RESULT_QUERY_INVALID",
                "Time, voltage and event selectors require CSDF.",
                str(args.report),
                "Use frequency options for AC Print or Touchstone.",
            )
        touchstone = declared_network is not None or raw.lstrip().startswith((b"!", b"#", b"["))
        report = declared_network or (
            touchstone_readback.read(raw) if touchstone else pspice_readback.read(raw)
        )
        if args.line is not None:
            if (
                not isinstance(report, pspice_readback.Report)
                or args.quantity is None
                or args.input_impedance is not None
                or args.at is not None
                or args.at_hz is not None
                or re.fullmatch(r"[0-9]+", args.line) is None
                or not args.line.strip("0")
            ):
                raise PlainEDAError(
                    "RESULT_QUERY_INVALID",
                    "Supply one AC Print quantity and a positive integer data line alone.",
                    str(args.report),
                    "Use --coordinates, then QUANTITY --line N from that quantity's table.",
                )
            # A physical line cannot exceed the captured byte count; bound conversion too.
            digits = args.line.lstrip("0")
            line = int(digits) if len(digits) <= len(str(len(raw))) else len(raw) + 1
            selected = report.query_line(args.quantity, line)
            if args.json:
                print(canonical_json(selected.document()))
            else:
                print(
                    f"{selected.quantity}: {selected.value} {selected.unit} "
                    f"at {selected.at_hz} Hz (data line {selected.data_line})"
                )
            return 0
        if args.input_impedance is not None and (
            not touchstone or args.quantity is not None or args.input_impedance not in (1, 2)
        ):
            raise PlainEDAError(
                "RESULT_QUERY_INVALID",
                "Select input impedance alone on Touchstone S RI data.",
                str(args.report),
                "Use --input-impedance 1 or 2 with one frequency.",
            )
        if args.coordinates:
            return _show_coordinates(report.coordinates(), raw, machine=args.json)
        if args.quantity is None and args.input_impedance is None:
            if args.at is not None or args.at_hz is not None:
                raise PlainEDAError(
                    "RESULT_QUERY_INVALID",
                    "Supply a quantity with a frequency.",
                    str(args.report),
                    "Select a quantity from the report inventory.",
                )
            if not args.json:
                return _show_inventory(report)
            result = report.inventory()
        else:
            if (args.at is None) == (args.at_hz is None):
                raise PlainEDAError(
                    "RESULT_QUERY_INVALID",
                    "Supply exactly one frequency option.",
                    str(args.report),
                    "Use --at '1 kHz' with the saved quantity.",
                )
            hz = parse_frequency(
                args.at_hz if args.at_hz is not None else args.at,
                bare_hz=args.at_hz is not None,
                allow_zero=touchstone,
            )
            if args.input_impedance is not None and isinstance(report, touchstone_readback.Network):
                load = (
                    touchstone_readback.parse_load_ohm(args.load_ohm)
                    if args.load_ohm is not None
                    else None
                )
                impedance = report.input_impedance(args.input_impedance, hz, load_ohm=load)
                result = impedance.document()
                if not args.json:
                    assumption = (
                        f"port {3 - impedance.port} assumed terminated in "
                        f"{report.basis.reference} ohm"
                        if report.basis.ports == 2
                        else f"single connector; file reference {report.basis.reference} ohm"
                    )
                    if impedance.load_ohm is not None:
                        assumption = (
                            f"port {3 - impedance.port} terminated in {impedance.load_ohm} ohm; "
                            f"file reference {report.basis.reference} ohm"
                        )
                    print(
                        f"Input impedance port {impedance.port}: {impedance.value[0]} + "
                        f"({impedance.value[1]})j ohm at {impedance.operand.at_hz} Hz "
                        f"(derived; {assumption})"
                    )
                else:
                    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
                return 0
            if args.quantity is None:
                raise PlainEDAError(
                    "RESULT_QUERY_INVALID",
                    "Supply one result query.",
                    str(args.report),
                    "Select a stored quantity or input impedance.",
                )
            sample = report.query(args.quantity, hz)
            result = sample.document()
            if not args.json:
                value = (
                    f"{sample.value[0]} + ({sample.value[1]})j"
                    if isinstance(sample, touchstone_readback.Sample)
                    else sample.value
                )
                print(f"{sample.quantity}: {value} {sample.unit} at {sample.at_hz} Hz")
                return 0
        print(
            json.dumps(result, sort_keys=True, separators=(",", ":"))
            if isinstance(result, dict)
            else canonical_json(result)
        )
        return 0
    except ReportError as exc:
        diagnostic = exc.diagnostic
        raise PlainEDAError(
            diagnostic.code,
            diagnostic.message,
            f"{args.report}:line {exc.line}",
            diagnostic.remedy,
        ) from exc
    except OSError as exc:
        raise PlainEDAError(
            "RESULT_READ_FAILED",
            str(exc),
            str(args.report),
            "Provide a readable saved report file.",
        ) from exc
