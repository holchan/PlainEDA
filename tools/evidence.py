"""Verify a relocatable native evidence bundle without its original workspace.

Copy this file to a bundle as verify.py. The manifest binds classifications,
source fixed points and optional Board audit judges to completely hashed files.
It proves retained results and their integrity; it does not rerun licensed CAD.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

CLASSES = frozenset(
    {
        "gate-pass",
        "gate-fail",
        "investigation-fail",
        "characterization",
        "harness-fault",
        "protective-refusal",
    }
)
SCHEMA = "plaineda/evidence-bundle/1"


def ordinary(path: Path) -> None:
    if any(p.is_symlink() or p.is_junction() for p in (path, *path.parents)):
        raise ValueError("Evidence cannot traverse a link or junction")


def member(root: Path, name: object) -> Path:
    if not isinstance(name, str) or not name or "\\" in name or ":" in name:
        raise ValueError("Expected a bundle-relative POSIX path")
    if any(p in {"", ".", ".."} for p in name.split("/")):
        raise ValueError("Invalid bundle path")
    path = root.joinpath(*name.split("/"))
    ordinary(path)
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("Evidence path escapes the bundle")
    return path


def files(root: Path) -> dict[str, str]:
    ordinary(root)
    if not root.is_dir():
        raise ValueError("Evidence directory is absent")
    result = {}
    for directory, folders, names in os.walk(root, followlinks=False):
        base = Path(directory)
        for name in (*folders, *names):
            ordinary(base / name)
        for name in sorted(names):
            path = base / name
            with path.open("rb") as stream:
                result[path.relative_to(root).as_posix()] = hashlib.file_digest(
                    stream, "sha256"
                ).hexdigest()
    return result


def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def document(path: Path) -> dict:
    ordinary(path)
    value = json.loads(path.read_text(encoding="utf8"), object_pairs_hook=unique)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


def digest(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) is not None


def shape(value: object, required: set[str]) -> dict:
    if not isinstance(value, dict) or set(value) != required:
        raise ValueError("Unexpected evidence record fields")
    return value


def verify(root: Path) -> dict[str, object]:
    root = root.absolute()
    manifest = shape(
        document(root / "manifest.json"),
        {
            "schema",
            "starting_generation",
            "ending_generation",
            "profile",
            "runtime",
            "cases",
            "fixed_points",
            "judges",
            "hashes_sha256",
        },
    )
    if manifest["schema"] != SCHEMA or not all(
        digest(manifest[key])
        for key in ("starting_generation", "ending_generation", "hashes_sha256")
    ):
        raise ValueError("Invalid evidence schema or generation digest")
    if not isinstance(manifest["profile"], str) or not manifest["profile"]:
        raise ValueError("Missing profile")
    if not isinstance(manifest["runtime"], dict) or not manifest["runtime"]:
        raise ValueError("Missing runtime fingerprint")
    for key in ("cases", "fixed_points", "judges"):
        if not isinstance(manifest[key], list):
            raise ValueError("Evidence collections must be arrays")
    actual = files(root)
    if actual.get("hashes.json") != manifest["hashes_sha256"]:
        raise ValueError("Hash ledger changed")
    expected = document(root / "hashes.json")
    for name, sha in expected.items():
        member(root, name)
        if not digest(sha):
            raise ValueError("Invalid member digest")
    actual.pop("manifest.json")
    actual.pop("hashes.json")
    if actual != expected:
        raise ValueError("Retained files differ from the complete hash ledger")
    if not {"verify.py", "report.adoc"} <= expected.keys():
        raise ValueError("Bundle verifier or report is missing")

    ids, counts = set(), dict.fromkeys(sorted(CLASSES), 0)
    for case in manifest["cases"]:
        case = shape(case, {"id", "classification", "test_ids", "evidence"})
        if not isinstance(case["id"], str) or not case["id"] or case["id"] in ids:
            raise ValueError("Invalid or duplicate case identity")
        ids.add(case["id"])
        classification = case["classification"]
        if not isinstance(classification, str) or classification not in CLASSES:
            raise ValueError("Unclassified evidence result")
        counts[classification] += 1
        if (
            not isinstance(case["test_ids"], list)
            or not case["test_ids"]
            or not all(isinstance(i, str) and i for i in case["test_ids"])
        ):
            raise ValueError("Case must identify its exact tests")
        if not isinstance(case["evidence"], list) or not case["evidence"]:
            raise ValueError("Case evidence is absent")
        for name in case["evidence"]:
            member(root, name)
            if name not in expected:
                raise ValueError("Case references an unhashed member")
            if (
                classification == "gate-pass"
                and name.startswith("junit/")
                and name.endswith(".xml")
            ):
                report = ET.parse(member(root, name)).getroot()
                suites = [report] if report.tag == "testsuite" else list(report.iter("testsuite"))
                if not suites or any(
                    int(suite.get(field, "0")) != 0
                    for suite in suites
                    for field in ("failures", "errors")
                ):
                    raise ValueError("A claimed passing gate contains a failed JUnit suite")
                tests = list(report.iter("testcase"))
                actual_ids = {
                    ".".join(filter(None, (t.get("classname"), t.get("name")))) for t in tests
                }
                if not set(case["test_ids"]) <= actual_ids:
                    raise ValueError("Claimed test IDs are absent from the retained JUnit report")

    for pair in manifest["fixed_points"]:
        pair = shape(pair, {"first", "second"})
        first, second = member(root, pair["first"]), member(root, pair["second"])
        if first == second or not files(first) or files(first) != files(second):
            raise ValueError("Source fixed-point trees differ or are empty/identical locators")

    for judge in manifest["judges"]:
        judge = shape(judge, {"kind", "source", "left", "right", "equal"})
        if judge["kind"] != "board-audit" or type(judge["equal"]) is not bool:
            raise ValueError("Unknown evidence judge")
        source = member(root, judge["source"])
        left, right = member(root, judge["left"]), member(root, judge["right"])
        if not (source / "plaineda/native/allegro/board/audit.py").is_file():
            raise ValueError("The bound Board audit source is absent")
        program = (
            "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
            "from plaineda.native.allegro.observation import read; "
            "from plaineda.native.allegro.board.audit import differences; "
            "equal = not differences(read(Path(sys.argv[2])), read(Path(sys.argv[3]))); "
            "sys.exit(0 if equal == (sys.argv[4] == 'True') else 1)"
        )
        subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-c",
                program,
                str(source),
                str(left),
                str(right),
                str(judge["equal"]),
            ],
            check=True,
        )
    return {
        "profile": manifest["profile"],
        "files": len(expected),
        "cases": counts,
        "fixed_points": len(manifest["fixed_points"]),
        "judges": len(manifest["judges"]),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", nargs="?", type=Path, default=Path(__file__).resolve().parent)
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.bundle), indent=2))
    except (ValueError, OSError, ET.ParseError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Evidence verification failed: {exc}\n")


if __name__ == "__main__":
    main()
