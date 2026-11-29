"""Query a captured offline report through the result command."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

from plaineda.commands.parsing import CommandGroup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import canonical_json

if TYPE_CHECKING:
    from plaineda.analysis.readback import CoordinateSeries


def parser(sub: CommandGroup) -> argparse.ArgumentParser:
    result = sub.add_parser("result", help="Read a saved offline analysis result")
    result.add_argument("report", type=Path)
    result.add_argument("quantity", nargs="?")
    result.add_argument("--at", dest="at")
    result.add_argument("--at-hz", dest="at_hz", help=argparse.SUPPRESS)
    result.add_argument("--at-s", help="Exact stored time in seconds (CSDF only)")
    result.add_argument("--voltage", nargs=2, metavar=("POSITIVE", "NEGATIVE"))
    result.add_argument("--events", action="store_true", help="Stored CSDF digital updates")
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
                print(f"  {record['value']} {group['unit']}  (line {record['line']})")
    return 0


def run(args: argparse.Namespace) -> int:
    from plaineda.analysis import csdf_readback, pspice_readback, touchstone_readback
    from plaineda.analysis.readback import ReportError, parse_frequency

    if args.coordinates and (
        args.events
        or any(
            value is not None
            for value in (args.quantity, args.at, args.at_s, args.at_hz, args.voltage)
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
        csdf = (
            args.report.suffix.lower() == ".csd"
            or re.match(rb"#H[ \t]*(?:\r|\n|$)", raw.lstrip()) is not None
        )
        if csdf:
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
                    stored = waveform.query(args.quantity, seconds)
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
        touchstone = args.report.suffix.lower() == ".s2p" or raw.lstrip().startswith(
            (b"!", b"#", b"[")
        )
        report = touchstone_readback.read(raw) if touchstone else pspice_readback.read(raw)
        if args.coordinates:
            return _show_coordinates(report.coordinates(), raw, machine=args.json)
        if args.quantity is None:
            if args.at is not None or args.at_hz is not None:
                raise PlainEDAError(
                    "RESULT_QUERY_INVALID",
                    "Supply a quantity with a frequency.",
                    str(args.report),
                    "Select a quantity from the report inventory.",
                )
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
