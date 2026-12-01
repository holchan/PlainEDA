"""Public READY43 controls; explicit checks also execute under optimized Python.

Run this file with --evidence DIR to retain actual subprocess CLI vectors and replies.
"""

import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from plaineda.cli import main
from plaineda.core.transactions import content_digest
from tests.support import temporary_directory
from tests.via_span_support import CONTROLS, FIXTURE, QUERY, hashes, prepare

ROOT = Path(__file__).resolve().parents[2]


def require(condition, message):
    if not condition:
        raise AssertionError(message)


class Capture:
    def __init__(self, directory=None):
        self.directory = directory
        self.commands = []

    def run(self, *arguments, machine=True):
        args = [str(arg) for arg in arguments] + (["--json"] if machine else [])
        vector = [sys.executable, *(["-O"] if sys.flags.optimize else []), "-m", "plaineda", *args]
        if self.directory is None:
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                status = main(args)
            stdout, stderr = out.getvalue(), err.getvalue()
        else:
            env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), PYTHONUTF8="1")
            process = subprocess.run(
                vector, cwd=ROOT, env=env, capture_output=True, encoding="utf-8", timeout=180
            )
            status, stdout, stderr = process.returncode, process.stdout, process.stderr
        entry = {
            "argv": vector,
            "cwd": str(ROOT),
            "status": status,
            "stdout": stdout,
            "stderr": stderr,
        }
        self.commands.append(entry)
        if self.directory is not None:
            number = len(self.commands)
            (self.directory / f"reply-{number:03}.json").write_text(
                json.dumps(entry, indent=2), encoding="utf-8"
            )
        require(status == 0, f"CLI failed: {vector}: {stderr or stdout}")
        return json.loads(stdout) if machine else stdout


def acceptance(root, capture):
    original = hashes(FIXTURE)
    results = []
    connected = None
    controls = [*CONTROLS, ("omitted-span", "2.7501", ("TOP",), "unverified")]
    for name, edge, layers, expected in controls:
        package, technology = prepare(root / name, edge, layers, omitted=name == "omitted-span")
        before = hashes(root / name)
        board = package / "board.toml"
        capture.run("validate", board, "--portable")
        graph = capture.run("graph", board)
        terminal = capture.run("board", "why", board, QUERY, machine=False)
        reply = capture.run("board", "why", board, QUERY)
        value = reply["value"]
        require(value["status"] == expected, f"{name}: coverage status")
        if name == "omitted-span":
            require(value["declared_span"] == {}, name)
            require(value["reason"] == "unresolved-span" and value.get("repair"), name)
            require(any(row["field"] == "routing.vias[index=0]" for row in reply["origins"]), name)
            require("unresolved-span" in terminal and "absent" not in terminal, name)
        else:
            require(value["declared_span"] == {"from_layer": "TOP", "to_layer": "BOTTOM"}, name)
            lands = {land["layer"]: land for land in value["required_lands"]}
            require(lands["TOP"]["status"] == "confirmed", f"{name}: TOP")
            require(lands["BOTTOM"]["status"] == expected, f"{name}: BOTTOM")
            require(lands["BOTTOM"]["extent"] == [2.45, 6.6, 3.05, 7.2], f"{name}: land extent")
            require("PRIMARY" in lands["BOTTOM"]["stackups"], f"{name}: PRIMARY")
            require(("FLEX" in lands["BOTTOM"]["stackups"]) == (name != "clear"), f"{name}: FLEX")
            for token in (
                '"from_layer":"TOP"',
                '"to_layer":"BOTTOM"',
                '"layer":"BOTTOM"',
                '"status":"' + expected + '"',
            ):
                require(token in terminal, f"{name}: terminal {token}")
        graph_inputs = {row["path"]: row["digest"] for row in graph["inputs"]}
        for origin in reply["origins"]:
            source = origin.get("source")
            if source:
                require(source in graph_inputs, f"{name}: origin outside captured graph")
                require(
                    content_digest(Path(source)) == graph_inputs[source],
                    f"{name}: source digest",
                )
        located = {(Path(o.get("source", "")).name, o["field"]) for o in reply["origins"]}
        required = {
            ("board.toml", "routing.vias[index=0].at"),
            ("through.toml", "pads[index=1]"),
            ("through.toml", "drill"),
        }
        if name != "omitted-span":
            required |= {
                ("board.toml", "routing.vias[index=0].from_layer"),
                ("board.toml", "routing.vias[index=0].to_layer"),
                ("technology.toml", "stackups[index=0].layers"),
            }
        if name not in ("clear", "omitted-span"):
            required |= {
                ("technology.toml", "zones[index=0].boundary"),
                ("technology.toml", "zones[index=0].stackup"),
                ("technology.toml", "stackups[index=1].layers"),
            }
        require(required <= located, f"{name}: exact provenance {required - located}")
        # These are actual inspect operations after the Board query.
        dc = capture.run("inspect", package / "dc.toml")
        network = capture.run("inspect", package / "study.toml")
        dc_path = dc["continuity"]["return_path"]
        net_path = network["continuity"]["return_path"]
        require(dc_path == net_path, f"{name}: DC/Network agreement")
        wanted = "connected" if expected == "confirmed" else "unverified"
        require(dc_path["status"] == wanted, f"{name}: return path")
        require(dc["continuity"]["supply_path"]["status"] == "connected", f"{name}: supply")
        if expected == "confirmed":
            if connected is None:
                connected = dc_path
            require(dc_path == connected, f"{name}: original connected path")
        else:
            reason = "unresolved-span" if name == "omitted-span" else "stackup-coverage-unverified"
            require(dc_path["reason"] == reason, f"{name}: reason")
        for filename in ("dc.toml", "study.toml"):
            explained = capture.run("why", package / filename, "continuity.return_path.status")
            require(explained["value"] == wanted, f"{name}: study why")
            study_origins = {
                (Path(o.get("source", "")).name, o["field"]) for o in explained["origins"]
            }
            require(
                required <= study_origins,
                f"{name}: study source provenance {required - study_origins}",
            )
        require(hashes(root / name) == before, f"{name}: original control bytes changed")
        results.append(
            {
                "name": name,
                "edge_mm": edge,
                "layers": layers,
                "coverage": expected,
                "return": wanted,
                "supply": "connected",
                "source_hashes": before,
                "technology": str(technology),
            }
        )
    require(hashes(FIXTURE) == original, "original fixture bytes changed")
    return {
        "controls": results,
        "command_count": len(capture.commands),
        "optimized": bool(sys.flags.optimize),
        "original_fixture_hashes": original,
    }


class PublicViaSpanCoverageTests(unittest.TestCase):
    def test_query_then_actual_dc_network_all_controls(self):
        with temporary_directory() as root:
            acceptance(root, Capture())

    def test_installed_routing_lesson_source_and_boundary_edits(self):
        guide = (ROOT / "docs/modules/ROOT/pages/user/examples.adoc").read_text(encoding="utf-8")
        lesson = guide.split("=== Check a via at a stackup boundary", 1)[1]
        body = lesson.split("[source,toml]\n----\n", 1)[1].split("\n----", 1)[0]
        with temporary_directory() as root:
            path = root / "via-board.toml"
            capture = Capture()
            for name, source, wanted in (
                ("touch", body, "unverified"),
                ("clear", body.replace("to=[2.45,", "to=[2.4499,"), "confirmed"),
                (
                    "two-layer",
                    body.replace('layers = ["TOP"]', 'layers = ["TOP", "BOTTOM"]'),
                    "confirmed",
                ),
                (
                    "omitted",
                    body.replace(', from_layer="TOP", to_layer="BOTTOM"', ""),
                    "unverified",
                ),
            ):
                path.write_text(source + "\n", encoding="utf-8")
                capture.run("validate", path, "--portable")
                result = capture.run("board", "why", path, QUERY)
                require(result["value"]["status"] == wanted, name)
                terminal = capture.run("board", "why", path, QUERY, machine=False)
                require(wanted in terminal, name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    args.evidence.mkdir(parents=True, exist_ok=True)
    capture = Capture(args.evidence)
    result = acceptance(args.evidence / "controls", capture)
    (args.evidence / "summary.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(
        f"READY43: {len(result['controls'])} controls, "
        f"{result['command_count']} CLI replies retained"
    )
