"""Public Schematic pin explanations reuse the selected Symbol view and guarded closure."""

import hashlib
import json
import os
import subprocess
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from plaineda.application import Context, registry
from plaineda.core.composition import field_path, lookup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, load, table
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.core.source_graph import SourceGraph

ROOT = Path(__file__).resolve().parents[2]


def check(condition, message):
    # Acceptance controls must execute under python -O as well.
    if not condition:
        raise AssertionError(message)


def write(path, document):
    path.write_text(dumps(table(freeze(document))), encoding="utf-8")
    return path


def package(root, kind):
    root.mkdir(parents=True, exist_ok=True)
    unit = {
        "schema": "plaineda/symbol-unit/1",
        "id": "main",
        # Authored order differs from displayed position order.
        "pins": [
            {"id": "OUT", "name": "OUT", "position": 5, "start": [4, 0], "hotspot": [2, 0]},
            {"id": "IN", "name": "IN", "position": 0, "start": [-2, 0], "hotspot": [0, 0]},
        ],
    }
    declaration = unit
    if kind in {"owned-unit", "shared-unit", "forward", "private", "alternate"}:
        write(root / "normal.toml", unit)
        declaration = {"ref" if kind == "shared-unit" else "file": "normal.toml"}
    if kind == "alternate":
        alternate = deepcopy(unit)
        alternate["convert"] = True
        alternate["pins"][1]["start"] = [-7, 0]
        write(root / "alternate.toml", alternate)
        declaration["convert_file"] = "alternate.toml"
    symbol = {
        "schema": "plaineda/symbol/1",
        "id": "resistor",
        "name": "Resistor",
        "units": [declaration],
    }
    standalone = write(root / "symbol.toml", symbol)
    if kind == "inline":
        selected = symbol
    elif kind == "wrapped":
        selected = {"inline": symbol}
    elif kind == "private":
        selected = {"file": "symbol.toml"}
    elif kind == "forward":
        write(root / "forward.toml", {"ref": "symbol.toml"})
        selected = {"ref": "forward.toml"}
    else:
        selected = {"ref": "symbol.toml"}
    schematic = write(
        root / "schematic.toml",
        {
            "schema": "plaineda/schematic/1",
            "id": "design",
            "name": "Design",
            "pages": [{"schema": "plaineda/schematic-page/1", "id": "main", "name": "Main"}],
            "symbols": [selected],
        },
    )
    return schematic, standalone


class PinOrigins(unittest.TestCase):
    def setUp(self):
        import tempfile

        evidence = os.environ.get("PLAINEDA_PIN_ORIGIN_EVIDENCE")
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(evidence) / self._testMethodName if evidence else Path(self.temporary.name)
        self.root.mkdir(parents=True, exist_ok=True)
        self.records = []
        self.addCleanup(self.save)

    def save(self):
        (self.root / "replies.json").write_text(
            json.dumps(self.records, indent=2), encoding="utf-8"
        )

    def cli(self, arguments):
        vector = [
            sys.executable,
            *([] if __debug__ else ["-O"]),
            str(ROOT / "plaineda.py"),
            "--_run",
            *map(str, arguments),
        ]
        reply = subprocess.run(vector, cwd=ROOT, capture_output=True, text=True, timeout=45)
        record = {
            "vector": vector,
            "status": reply.returncode,
            "stdout": reply.stdout,
            "stderr": reply.stderr,
        }
        self.records.append(record)
        check(reply.returncode == 0, record)
        return reply.stdout, record

    def why(self, path, query):
        graph_text, graph_record = self.cli(["graph", path, "--json"])
        graph = json.loads(graph_text)
        pins = {row["path"]: row["digest"] for row in graph["inputs"]}
        hashes = {name: hashlib.sha256(Path(name).read_bytes()).hexdigest() for name in pins}
        for name, pin in pins.items():
            raw = Path(name).read_bytes()
            framed = bytes(8) + len(raw).to_bytes(8, "big") + raw
            check(hashlib.sha256(framed).hexdigest() == pin, (name, pin))
        graph_record["raw_sha256"] = hashes
        text, record = self.cli(["why", path, query, "--json"])
        record.update(graph=graph, raw_sha256=hashes)
        result = json.loads(text)
        terminal, record = self.cli(["why", path, query])
        record.update(graph=graph, raw_sha256=hashes)
        check(
            hashes == {name: hashlib.sha256(Path(name).read_bytes()).hexdigest() for name in pins},
            "CLI changed inputs",
        )
        final = result["origins"][-1]
        check(query in terminal, terminal)
        if final["category"] == "default/derived":
            check("Deterministic model default or derived value" in terminal, terminal)
        else:
            check(final["source"] in terminal and final["field"] in terminal, terminal)
            literal = lookup(load(Path(final["source"])), field_path(final["field"]))
            check(list(literal) == result["value"], (literal, result))
            # The existing terminal renderer summarizes a point as "2 items".
            # Its scalar coordinate reads expose the actual values without a renderer change.
            for index, coordinate in enumerate(result["value"]):
                scalar, scalar_record = self.cli(["why", path, f"{query}[index={index}]"])
                scalar_record.update(graph=graph, raw_sha256=hashes)
                check(f" = {coordinate}\n" in scalar, scalar)
                check(final["source"] in scalar and final["field"] in scalar, scalar)
        return result, terminal

    def readings(self, schematic, standalone, view="normal", expected=None):
        expected = [-2, 0] if expected is None else expected
        results = []
        for indexed in (False, True):
            tail = (
                f"units[index=0].views[index={int(view == 'convert')}].pins[index=0]"
                if indexed
                else f"units[id=main].views[name={view}].pins[id=IN]"
            )
            prefix = "symbols[index=0]." if indexed else "symbols[id=resistor]."
            sch, terminal = self.why(schematic, prefix + tail + ".start")
            sym, _ = self.why(standalone, tail + ".start")
            check(sch["value"] == sym["value"] == expected, (sch, sym))
            check(sch["origins"][-1]["category"] != "default/derived", sch)
            check(sch["origins"][-1]["field"].endswith('pins[id="IN"].start'), sch)
            if Path(sch["origins"][-1]["source"]) != schematic:
                check(sch["origins"][-1] == sym["origins"][-1], (sch, sym))
            results.append((sch, terminal))
        check(results[0][0]["origins"] == results[1][0]["origins"], results)
        return results[0]

    def test_normal_relationships_and_selectors(self):
        for kind in ("inline", "wrapped", "owned-unit", "shared-unit", "forward", "private"):
            with self.subTest(kind=kind):
                schematic, standalone = package(self.root / kind, kind)
                result, terminal = self.readings(schematic, standalone)
                origins = result["origins"]
                if kind in {"owned-unit", "shared-unit", "forward"}:
                    check(origins[0]["category"] == "shared-ref", origins)
                    check("Shared reference" in terminal, terminal)
                if kind == "private":
                    check(origins[0]["category"] == "owned-file", origins)
                    check("Authored in owned file" in terminal, terminal)

    def test_alternate_edit_and_omitted_clock(self):
        schematic, standalone = package(self.root / "alternate", "alternate")
        self.readings(schematic, standalone)
        result, _ = self.readings(schematic, standalone, "convert", [-7, 0])
        check(Path(result["origins"][-1]["source"]).name == "alternate.toml", result)
        selected = registry()
        captured = selected.load(schematic, Context(EMPTY_RESOLVER))
        graph = captured.graph
        with patch.object(SourceGraph, "__init__", side_effect=AssertionError("Graph reopened")):
            reading = selected.read(
                captured,
                field_path(
                    "symbols[id=resistor].units[id=main].views[name=convert].pins[id=IN].start"
                ),
            )
        check(captured.graph is graph and reading.value == (-7, 0), reading)
        before = {item.path: item.path.read_bytes() for item in captured.snapshot.inputs}
        alternate = schematic.parent / "alternate.toml"
        alternate.write_text(alternate.read_text().replace("-7", "-3"), encoding="utf-8")
        check([path for path in before if path.read_bytes() != before[path]] == [alternate], before)
        self.readings(schematic, standalone, "convert", [-3, 0])
        self.readings(schematic, standalone)
        graph_text, graph_record = self.cli(["graph", schematic, "--json"])
        graph = json.loads(graph_text)
        hashes = {
            row["path"]: hashlib.sha256(Path(row["path"]).read_bytes()).hexdigest()
            for row in graph["inputs"]
        }
        graph_record["raw_sha256"] = hashes
        _, validation = self.cli(["validate", schematic, "--portable", "--json"])
        validation.update(graph=graph, raw_sha256=hashes)
        for path, prefix in ((schematic, "symbols[id=resistor]."), (standalone, "")):
            for view in ("normal", "convert"):
                result, _ = self.why(
                    path, prefix + f"units[id=main].views[name={view}].pins[id=IN].clock"
                )
                check(result["value"] is False, result)
                check(result["origins"][-1]["category"] == "default/derived", result)
        try:
            selected.read(
                captured,
                field_path(
                    "symbols[id=resistor].units[id=main].views[name=convert].pins[id=IN].start"
                ),
            )
        except PlainEDAError as error:
            check(error.diagnostic.code == "INPUT_CHANGED", error)
        else:
            raise AssertionError("Stale captured Schematic was accepted")


if __name__ == "__main__":
    unittest.main()
