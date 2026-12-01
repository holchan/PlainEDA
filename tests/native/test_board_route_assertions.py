"""Bounded authored endpoint assertions and native-only source-isolated replay."""

import json
import os
import subprocess
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from plaineda.board import engine, source
from plaineda.board.comparison import compare
from plaineda.board.route_assertions import physical, verified_board
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.transactions import content_digest
from plaineda.native.allegro.board import connections, route_assertions
from plaineda.native.allegro.board.observation import observe
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.observation import Fields, Foreign
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.board_route_assertions import ROOT, asserted_board
from tests.native import test_board_connections as connection_tests
from tests.native.test_board import retire


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeRouteAssertionTests(unittest.TestCase):
    def command(self, root, *arguments):
        command = [sys.executable, "-m", "plaineda", "--json", *map(str, arguments)]
        result = subprocess.run(
            command,
            cwd=ROOT,
            env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
            capture_output=True,
            text=True,
            timeout=900,
        )
        root.mkdir(parents=True, exist_ok=True)
        with (root / "commands.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(
                json.dumps(
                    {
                        "command": command,
                        "exit": result.returncode,
                        "stdout": result.stdout,
                        "stderr": result.stderr,
                    }
                )
                + "\n"
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_asserted_controls_reverse_and_native_only_rebuild(self):
        root = Path(os.environ["PLAINEDA_NATIVE_TEST_ROOT"]) / "route-assertions" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Route assertion evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        (root / "selected-runtime.json").write_text(
            json.dumps(
                {
                    "root": str(runtime.root),
                    "product": runtime.product,
                    "release": runtime.release,
                    "profile": port.profile.name,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        for case, pin, via, reverse in (
            ("both", True, True, False),
            ("unasserted", False, False, False),
            ("reversed", True, True, True),
        ):
            with self.subTest(case=case):
                directory = root / case
                board = asserted_board(pin, via, reverse)
                manifest = source.write_source(board, directory / "authored/board.toml")
                before = content_digest(manifest.parent)
                self.command(directory, "validate", "--portable", manifest)
                self.command(directory, "inspect", manifest)
                first = directory / "first.brd"
                self.command(
                    directory, "board", "build", manifest, "--output", first, "--timeout", "240"
                )
                first_guard = content_digest(first)
                reopened = port.observe_reopened(first, directory / "explicit-reopen")
                self.assertEqual(reopened.unknowns, ())
                self.assertEqual(compare(board, verified_board(board, reopened)), ())
                self.assertEqual(len(reopened.route_contacts), 2)
                raw = observe(first, directory / "branch-reopen", runtime)
                connection_tests.NativeBoardConnectionTests.check_connected_native_branch(self, raw)
                self.assertEqual(content_digest(manifest.parent), before)
                self.assertEqual(source.load(manifest).value.routing.routes, board.routing.routes)
                if case == "both":
                    self.missing_participant(directory, board, manifest, port)
                    # Extract with only a BRD in the selected input directory. Retire
                    # all authored files and prior observation state before replay.
                    retire(directory, manifest.parent, "retired-authored")
                    self.command(
                        directory,
                        "board",
                        "extract",
                        first,
                        "--output",
                        directory / "extracted",
                        "--timeout",
                        "240",
                        "--artifacts",
                        "full",
                    )
                    extracted = directory / "extracted/board.toml"
                    decoded = source.load(extracted).value
                    self.assertEqual(
                        compare(
                            replace(
                                board,
                                routing=replace(
                                    board.routing,
                                    routes=tuple(physical(route) for route in board.routing.routes),
                                ),
                            ),
                            decoded,
                        ),
                        (),
                    )
                    snapshot = content_digest(extracted.parent)
                    retire(directory, first, "retired-first.brd")
                    second = engine.build(
                        extracted, directory / "second.brd", directory / "g2-state", port
                    )
                    second_reopen = port.observe_reopened(second, directory / "g2-reopen")
                    self.assertEqual(second_reopen.unknowns, ())
                    self.assertEqual(compare(decoded, second_reopen.board), ())
                    self.assertEqual(len(second_reopen.route_contacts), 2)
                    connection_tests.NativeBoardConnectionTests.check_connected_native_branch(
                        self, observe(second, directory / "g2-branch", runtime)
                    )
                    self.assertEqual(content_digest(extracted.parent), snapshot)
                    self.assertEqual(content_digest(directory / "retired-first.brd"), first_guard)
                    self.assertEqual(content_digest(directory / "retired-authored"), before)
                    self.assertEqual(
                        source.load(directory / "retired-authored/board.toml").value.routing.routes,
                        board.routing.routes,
                    )
                else:
                    self.assertEqual(content_digest(first), first_guard)
                print(f"Route assertion case passed: {case}", flush=True)

    def missing_participant(self, directory, board, manifest, port):
        reader = route_assertions.read

        def without_asserted_pin(decoded, raw):
            removed = connections.pins(raw)["R1.1"]
            branch = removed.attributes.get("branch")
            self.assertIsInstance(branch, Foreign)
            objects = tuple(
                replace(
                    item,
                    attributes=Fields(
                        tuple(
                            (
                                name,
                                tuple(
                                    child for child in value if child != Foreign(removed.locator)
                                ),
                            )
                            if name == "children"
                            else (name, value)
                            for name, value in item.attributes.entries
                        )
                    ),
                )
                if item.locator == branch.representation
                else item
                for item in raw.objects
            )
            (directory / "missing-participant.json").write_text(
                json.dumps(
                    {
                        "fault": "withhold asserted pin from reopened branch children",
                        "pin": removed.locator,
                        "branch": branch.representation,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            return reader(decoded, replace(raw, objects=objects))

        destination = directory / "causal.brd"
        with (
            patch.object(route_assertions, "read", side_effect=without_asserted_pin),
            self.assertRaises(PlainEDAError) as caught,
        ):
            engine.build(manifest, destination, directory / "causal-state", port)
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_NATIVE_ROUTE_ASSERTION_UNPROVED")
        self.assertEqual(caught.exception.diagnostic.location, "routing.routes[index=0].start_pin")
        self.assertFalse(destination.exists())
        (directory / "missing-participant-result.json").write_text(
            json.dumps(
                {
                    "code": caught.exception.diagnostic.code,
                    "location": caught.exception.diagnostic.location,
                    "published": destination.exists(),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
