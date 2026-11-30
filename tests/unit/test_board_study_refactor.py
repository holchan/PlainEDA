"""Public Board net rename acceptance with exact literal and declaration controls."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

from tests.support import temporary_directory

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "docs/examples/analysis/specified-pin-current/board"
STUDY = """schema = "plaineda/analysis/1"
kind = "board-dc-drop"
board = "board/board.toml"
temperature = "20 degC"
# VCORE stays in this comment.
[source]
positive = "J1.P1"
negative = "J1.G1"
voltage = "1 V"
[sink]
component = "U1"
positive = { net = "VCORE", exclude = ["P3"] }
negative = { net = "GND" }
current = "1.00 A"
distribution = "equal-current-per-pin"
"""


def tree(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*.toml")}


def hashes(files):
    return {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}


class BoardStudyRefactorTests(unittest.TestCase):
    def record(self, name, value):
        evidence = os.environ.get("PLAINEDA_RENAME_EVIDENCE")
        if evidence:
            directory = Path(evidence) / self._testMethodName
            directory.mkdir(parents=True, exist_ok=True)
            (directory / name).write_text(json.dumps(value, indent=2), encoding="utf-8")

    def command(self, *args, success=True):
        vector = [
            sys.executable,
            *(["-O"] if sys.flags.optimize else []),
            "-m",
            "plaineda",
            "--json",
            *map(str, args),
        ]
        environment = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
        result = subprocess.run(
            vector, cwd=ROOT, env=environment, capture_output=True, text=True, timeout=90
        )
        self.record(
            f"command-{self.ordinal}.json",
            {
                "vector": vector,
                "environment": {"PYTHONPATH": environment["PYTHONPATH"]},
                "stdout": result.stdout,
                "stderr": result.stderr,
                "returncode": result.returncode,
            },
        )
        self.ordinal += 1
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def setup_copy(self, root):
        self.ordinal = 0
        shutil.copytree(FIXTURE, root / "board")
        self.assertEqual(tree(FIXTURE), tree(root / "board"))
        self.record(
            "original-copied-hashes.json",
            {
                "original": hashes(tree(FIXTURE)),
                "copied": hashes(tree(root / "board")),
            },
        )
        study = root / "study.toml"
        study.write_text(STUDY, encoding="utf-8")
        return root / "board/board.toml", study

    def test_preview_apply_both_polarities_and_why(self):
        with temporary_directory() as root:
            board, study = self.setup_copy(root)
            for old, new, side, row in (
                ("VCORE", "VDD_CORE", "positive", 1),
                ("GND", "RETURN", "negative", 0),
            ):
                before = tree(root)
                args = ("refactor", "rename", board, "board-net", old, new, "--within", study)
                preview = self.command(*args)
                self.assertEqual(
                    {c["field"] for c in preview["changes"]},
                    {f"nets.{row}.name", f"sink.{side}.net"},
                )
                self.assertEqual(tree(root), before)
                self.command(*args, "--apply")
                expected = dict(before)
                expected["study.toml"] = before["study.toml"].replace(
                    f'net = "{old}"'.encode(), f'net = "{new}"'.encode()
                )
                logical = str(Path("board/board.sources/logical.toml"))
                expected[logical] = before[logical].replace(
                    f'name = "{old}"'.encode(), f'name = "{new}"'.encode()
                )
                self.assertEqual(tree(root), expected)
                self.record(
                    f"{side}-before-after.json",
                    {
                        "before": hashes(before),
                        "after": hashes(tree(root)),
                    },
                )
                self.command("validate", board)
                self.command("validate", study)
                inspected = self.command("inspect", study)
                self.record(f"{side}-inspection.json", inspected)
                resolved = inspected["sink"]["resolved"]
                self.assertEqual(
                    resolved["positive"],
                    [
                        {"component": "U1", "pin": "P1", "net": "VDD_CORE"},
                        {"component": "U1", "pin": "P2", "net": "VDD_CORE"},
                    ],
                )
                self.assertEqual(resolved["positive_current_per_pin"]["divisor"], 2)
                self.assertEqual(resolved["negative_current_per_pin"]["divisor"], 2)
                self.assertEqual([c["pin"] for c in resolved["negative"]], ["G1", "G2"])
                self.assertEqual({c["net"] for c in resolved[side]}, {new})
                why = self.command("why", study, f"sink.resolved.{side}")
                self.assertTrue(
                    any(
                        origin["field"] == f"nets[name={new}].pins"
                        and Path(origin["source"]).name == "logical.toml"
                        for origin in why["origins"]
                    )
                )

    def test_forwarded_binding_independent_board_collision_and_omitted_consumer(self):
        with temporary_directory() as root:
            board, study = self.setup_copy(root)
            shutil.copytree(FIXTURE, root / "independent")
            independent_logical = root / "independent/board.sources/logical.toml"
            independent_logical.write_bytes(
                independent_logical.read_bytes().replace(b'name = "VIO"', b'name = "VDD_CORE"')
            )
            independent = root / "independent.toml"
            independent.write_text(
                STUDY.replace("board/board.toml", "independent/board.toml"), encoding="utf-8"
            )
            alias = root / "alias.toml"
            alias.write_text('ref = "forward.toml"\n', encoding="utf-8")
            (root / "forward.toml").write_text('file = "board/board.toml"\n', encoding="utf-8")
            study.write_text(STUDY.replace("board/board.toml", "alias.toml"), encoding="utf-8")
            before = tree(root)
            args = ("refactor", "rename", board, "board-net", "VCORE")
            refusal = self.command(*args, "VIO", "--within", study, success=False)
            self.assertIn("REFACTOR_KEY_COLLISION", json.dumps(refusal))
            self.assertEqual(tree(root), before)
            self.command(*args, "VDD_CORE", "--within", study, "--within", independent, "--apply")
            after = tree(root)
            for name in before:
                if name not in {"study.toml", str(Path("board/board.sources/logical.toml"))}:
                    self.assertEqual(after[name], before[name], name)
            self.command("validate", study)
            self.command("validate", independent)
            self.command(
                "refactor",
                "rename",
                board,
                "board-net",
                "VDD_CORE",
                "VCORE",
                "--within",
                study,
                "--apply",
            )
            omitted = study.read_bytes()
            self.command(*args, "VDD_CORE", "--apply")
            self.assertEqual(study.read_bytes(), omitted)
            stale = self.command("validate", study, success=False)
            self.assertIn("CONTACT_NET_UNKNOWN", json.dumps(stale))
            self.assertIn("sink.positive.net", json.dumps(stale))

    def test_ref_requires_explicit_owner_and_project_remains_refused(self):
        with temporary_directory() as root:
            board, study = self.setup_copy(root)
            original = board.read_bytes()
            board.write_bytes(
                original.replace(b"[logical]\r\nfile =", b"[logical]\r\nref =").replace(
                    b"[logical]\nfile =", b"[logical]\nref ="
                )
            )
            self.assertNotEqual(board.read_bytes(), original)
            before = tree(root)
            args = (
                "refactor",
                "rename",
                board,
                "board-net",
                "VCORE",
                "VDD_CORE",
                "--within",
                study,
            )
            refused = self.command(*args, success=False)
            self.assertIn("REFACTOR_SHARED_SOURCE", json.dumps(refused))
            self.assertEqual(tree(root), before)
            # A Board owns a File child even when that child is outside its folder.
            owner = root / "owner.toml"
            owner.write_bytes(original.replace(b"board.sources/", b"board/board.sources/"))
            self.command(*args, "--within", owner, "--apply")
            self.command("validate", study)
            study.write_text(
                STUDY.replace('board = "board/board.toml"', 'project = "missing-project.toml"'),
                encoding="utf-8",
            )
            refused = self.command(
                "refactor",
                "rename",
                board,
                "board-net",
                "VDD_CORE",
                "X",
                "--within",
                study,
                success=False,
            )
            self.assertIn("REFACTOR_SOURCE_UNSUPPORTED", json.dumps(refused))
