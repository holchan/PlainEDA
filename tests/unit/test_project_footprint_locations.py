"""Public Project Footprint precedence, captured owners and multi-unit agreement."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from plaineda import application
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.source_graph import SourceGraph
from plaineda.project import validation
from tests.support import temporary_directory

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests/fixtures/analysis/occurrence-contact"


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def replace(path, before, after):
    text = path.read_text(encoding="utf-8")
    require(before in text, before)
    path.write_text(text.replace(before, after), encoding="utf-8")


def prepare(root, scope="symbol", *, paired=False, reorder=False, multi=None, board_b=False):
    shutil.copytree(FIXTURE, root, dirs_exist_ok=True)
    assembly = root / "assembly"
    board = assembly / "board.toml"
    text = board.read_text(encoding="utf-8")
    prefix, placement = text.split("[placement]", 1)
    placement, logical = placement.split("[logical]", 1)
    for name in ("r0402-inst", "r0402-occ", "r0402-alt"):
        shutil.copytree(root / "footprints/r0402", root / f"footprints/{name}")
        replace(root / f"footprints/{name}/footprint.toml", 'id = "r0402"', f'id = "{name}"')
        prefix += f'\n[[footprints]]\nid = "{name}"\nref = "../footprints/{name}/footprint.toml"\n'
    board.write_text(
        prefix + '\n[placement]\nfile = "placement.toml"\n[logical]' + logical, encoding="utf-8"
    )
    page = assembly / "channel.toml"
    schematic = assembly / "schematic.toml"
    symbol = assembly / "resistor.toml"
    expected = "resistor.toml:footprint"
    value = "r0402"
    if scope != "symbol":
        replace(
            page,
            'definition = "load"',
            'definition = "load", properties = { "PCB Footprint" = "r0402-inst" }',
        )
        expected = 'channel.toml:instances[index=0].properties."PCB Footprint"'
        value = "r0402-inst"
    if scope in ("occurrence", "aliases", "whitespace"):
        properties = (
            '"PCB Footprint" = "   "' if scope == "whitespace" else '"PCB Footprint" = "r0402-occ"'
        )
        if scope == "aliases":
            properties += ', footprint = "r0402-alt"'
        replace(
            schematic,
            'reference = "R201" }',
            f'reference = "R201", properties = {{ {properties} }} }}',
        )
        if scope != "whitespace":
            value = "r0402-occ"
            expected = 'schematic.toml:occurrence_overrides[index=1].properties."PCB Footprint"'
    if scope != "symbol":
        placement = placement.replace(
            'refdes = "R101", footprint = "r0402"', 'refdes = "R101", footprint = "r0402-inst"'
        )
    if multi is not None:
        symbol.write_text(
            'schema = "plaineda/symbol/1"\nid = "load"\nname = "Load"\n'
            + "\n".join(
                f'''[[units]]
schema = "plaineda/symbol-unit/1"
id = "{unit}"
pins = [{{ id = "{pin}", name = "{name}", position = 0, start = [0, {y}], hotspot = [0, {y}] }}]
[[mappings]]
unit = "{unit}"
designator = "{unit}"
numbers = [{{ position = 0, number = "{number}" }}]
'''
                for unit, pin, name, y, number in (("A", "hi", "P", 0, 1), ("B", "lo", "N", 10, 2))
            ),
            encoding="utf-8",
        )
        a, b = multi
        rows = [
            f'{{ reference = "R1", definition = "load", unit = "{u}", device = "{u}", '
            f'at = [0, 0], properties = {{ "PCB Footprint" = "{a if u == "A" else ""}" }} }}'
            for u in ("A", "B")
        ]
        if reorder:
            rows.reverse()
        page.write_text(
            'schema = "plaineda/schematic-page/1"\nid = "channel"\nname = "Channel"\n'
            "instances = ["
            + ",\n".join(rows)
            + "]\n"
            + "connections ="
            + page.read_text(encoding="utf-8").split("connections =", 1)[1],
            encoding="utf-8",
        )
        text = schematic.read_text(encoding="utf-8")
        start = text.index("occurrence_overrides = [")
        end = text.index("\n[[symbols]]", start)
        overrides = [
            f'{{ path = ["top", "X{x}", "channel", "R1.{u}"], reference = "R{x}01", '
            f'properties = {{ footprint = "{b if x == 2 and u == "B" else ""}" }} }}'
            for x in (1, 2)
            for u in ("A", "B")
        ]
        # X1 remains assigned even for the all-blank R201 control.
        overrides[0] = overrides[0].replace('footprint = ""', 'footprint = "r0402"')
        overrides[1] = overrides[1].replace('footprint = ""', 'footprint = "r0402"')
        if reorder:
            overrides.reverse()
        schematic.write_text(
            text[:start]
            + "occurrence_overrides = [\n"
            + ",\n".join(overrides)
            + "\n]\n"
            + text[end:],
            encoding="utf-8",
        )
        replace(root / "study.toml", 'occurrence = ["top", "X2", "channel", "R1"]\n', "")
        replace(root / "study.toml", 'positive = "hi"', 'positive = "R201.1"')
        replace(root / "study.toml", 'negative = "lo"', 'negative = "R201.2"')
        value = "r0402-alt" if board_b else "r0402"
    if paired or board_b:
        placement = placement.replace(
            'refdes = "R201", footprint = "r0402"', f'refdes = "R201", footprint = "{value}"'
        )
    elif scope == "symbol" and multi is None:
        placement = placement.replace(
            'refdes = "R201", footprint = "r0402"', 'refdes = "R201", footprint = "r0402-alt"'
        )
    if reorder:
        lines = placement.splitlines(keepends=True)
        indices = [i for i, line in enumerate(lines) if 'refdes = "R' in line]
        i, j = indices
        lines[i], lines[j] = lines[j], lines[i]
        placement = "".join(lines)
        if multi is None:
            lines = schematic.read_text(encoding="utf-8").splitlines(keepends=True)
            indices = [i for i, line in enumerate(lines) if 'path = ["top", "X' in line]
            i, j = indices
            lines[i], lines[j] = lines[j], lines[i]
            schematic.write_text("".join(lines), encoding="utf-8")
            expected = expected.replace("index=1", "index=0")
    (assembly / "placement.toml").write_text(placement.lstrip(), encoding="utf-8")
    return expected


def invoke(*args):
    command = [sys.executable]
    if sys.flags.optimize:
        command.append("-O")
    command += ["-m", "plaineda", *map(str, args)]
    environment = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    result = subprocess.run(
        command, cwd=ROOT, env=environment, capture_output=True, text=True, timeout=60
    )
    output = result.stdout + result.stderr
    evidence = os.environ.get("PLAINEDA_READY51_EVIDENCE")
    if evidence:
        key = hashlib.sha256(json.dumps(command).encode()).hexdigest()[:16]
        with (Path(evidence) / f"public-reply-{os.getpid()}-{key}.json").open(
            "w", encoding="utf-8"
        ) as stream:
            stream.write(
                json.dumps(
                    {
                        "command": command,
                        "cwd": str(ROOT),
                        "PYTHONPATH": environment["PYTHONPATH"],
                        "status": result.returncode,
                        "stdout": result.stdout,
                        "stderr": result.stderr,
                    }
                )
                + "\n"
            )
    return result.returncode, output


def exercise(root, code=None, fields=()):
    inputs = {p: p.read_bytes() for p in root.rglob("*.toml")}
    evidence = os.environ.get("PLAINEDA_READY51_EVIDENCE")
    if evidence:
        with (Path(evidence) / f"source-hashes-{os.getpid()}.jsonl").open(
            "a", encoding="utf-8"
        ) as stream:
            stream.write(
                json.dumps({str(p): hashlib.sha256(b).hexdigest() for p, b in inputs.items()})
                + "\n"
            )
    commands = [
        ("validate", root / f"assembly/{name}.toml", "--portable", "--json")
        for name in ("schematic", "board")
    ] + [
        (*command, *(("--json",) if json_mode else ()))
        for json_mode in (False, True)
        for command in (
            ("validate", root / "assembly/project.toml", "--portable"),
            ("why", root / "study.toml", "sink.positive"),
        )
    ]
    # Each command reads the same immutable scratch closure independently.
    with ThreadPoolExecutor(max_workers=len(commands)) as executor:
        results = tuple(executor.map(lambda command: invoke(*command), commands))
    for index, (command, (status, output)) in enumerate(zip(commands, results, strict=True)):
        if index < 2:
            require(status == 0, output)
            continue
        json_mode = "--json" in command
        require(status == (1 if code else 0), output)
        if code:
            if json_mode:
                reply = json.loads(output)
                require(reply["error"] == code, output)
                output = reply["remedy"]
            for field in fields:
                require(field in output, (field, output))
            if "Reconcile the Schematic" in fields:
                a = output.split('occurrence ["top","X2","channel","R1.A"]', 1)[1]
                b = output.split('occurrence ["top","X2","channel","R1.B"]', 1)[1]
                a, b = a.split("Schematic R201", 1)[0], b.split("Schematic R201", 1)[0]
                require('selection "r0402"' in a and "channel.toml:" in a, a)
                require('selection "r0402-alt"' in b and "schematic.toml:" in b, b)
        elif json_mode and command[0] == "why":
            require(json.loads(output)["value"]["contact"] == "R201.1", output)
    require(inputs == {p: p.read_bytes() for p in inputs}, "Commands changed authored bytes")


class ProjectFootprintLocationsTests(unittest.TestCase):
    def test_changed_captured_source_refuses_attribution(self):
        with temporary_directory() as root:
            prepare(root, "occurrence")
            original = validation.footprint_mismatch_remedy

            def change(*args, **kwargs):
                path = root / "assembly/schematic.toml"
                path.write_bytes(path.read_bytes() + b"\n# changed during attribution\n")
                return original(*args, **kwargs)

            with patch.object(validation, "footprint_mismatch_remedy", side_effect=change):
                try:
                    application.capture_project(root / "assembly/project.toml", SourceGraph())
                except PlainEDAError as error:
                    require(error.diagnostic.code == "INPUT_CHANGED", error.diagnostic)
                else:
                    raise AssertionError("Changed captured source must be refused")

    def test_repeated_channels_precedence_and_matching_controls(self):
        for scope in ("symbol", "instance", "occurrence", "aliases", "whitespace"):
            for paired in (False, True):
                with self.subTest(scope=scope, paired=paired), temporary_directory() as root:
                    expected = prepare(root, scope, paired=paired)
                    exercise(
                        root,
                        None if paired else "PROJECT_FOOTPRINT_MISMATCH",
                        ()
                        if paired
                        else (
                            expected,
                            'placement.toml:components[refdes="R201"].footprint',
                            '["top","X2","channel","R1"]',
                            "R201",
                        ),
                    )

    def test_reordered_occurrences_and_split_placement_propagate_to_dc(self):
        for paired in (False, True):
            with self.subTest(paired=paired), temporary_directory() as root:
                expected = prepare(root, "occurrence", paired=paired, reorder=True)
                exercise(
                    root,
                    None if paired else "PROJECT_FOOTPRINT_MISMATCH",
                    ()
                    if paired
                    else (
                        expected,
                        'placement.toml:components[refdes="R201"].footprint',
                        "r0402-occ",
                        "R201",
                    ),
                )

    def test_multi_unit_agreement_blank_and_conflicting_controls(self):
        cases = (("r0402", "r0402"), ("r0402", ""), ("", "r0402"), ("", ""), ("r0402", "r0402-alt"))
        for selections in cases:
            for reorder, board_b in ((False, False), (True, False), (True, True)):
                # Board matching B is meaningful only for a conflicting pair.
                if board_b and selections != cases[-1]:
                    continue
                with (
                    self.subTest(selections=selections, reorder=reorder, board_b=board_b),
                    temporary_directory() as root,
                ):
                    prepare(root, multi=selections, reorder=reorder, board_b=board_b)
                    code, fields = None, ()
                    if selections == ("", ""):
                        code = "PROJECT_FOOTPRINT_REQUIRED"
                    elif selections == cases[-1]:
                        code = "PROJECT_FOOTPRINT_MISMATCH"
                        fields = (
                            '["top","X2","channel","R1.A"]',
                            '["top","X2","channel","R1.B"]',
                            f"channel.toml:instances[index={1 if reorder else 0}]"
                            '.properties."PCB Footprint"',
                            f"schematic.toml:occurrence_overrides[index={0 if reorder else 3}]"
                            ".properties.footprint",
                            "r0402",
                            "r0402-alt",
                            "Reconcile the Schematic",
                        )
                    exercise(root, code, fields)
