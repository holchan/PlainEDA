"""Validate the pre-Board evidence artifact and its deterministic source identity."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import tomllib
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
ROOT_FILES = (
    ".editorconfig",
    ".gitattributes",
    ".gitignore",
    "AGENTS.md",
    "plaineda.py",
    "pyproject.toml",
    "README.adoc",
)
SOURCE_ROOTS = ("src", "tests", "tools", "docs", ".github")
IGNORED = {
    ".git",
    ".plaineda",
    ".venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".pyright",
    "build",
    "dist",
}
EVIDENCE = {"tools/catalog/pre_board_baseline.toml", "tools/catalog/pre_board_source.json"}
ALGORITHM = (
    "sha256(utf8(JSON(path-to-sha256 map; sorted keys; compact separators; ensure_ascii=true)))"
)


def fingerprint(files: dict[str, str]) -> str:
    return hashlib.sha256(
        json.dumps(files, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    ).hexdigest()


def source_files(root: Path) -> dict[str, str]:
    """Select project sources, contracts and resources; exclude generated/runtime state."""
    paths = [root / name for name in ROOT_FILES if (root / name).is_file()]
    for name in SOURCE_ROOTS:
        for directory, folders, names in os.walk(root / name, followlinks=False):
            base = Path(directory)
            folders[:] = sorted(
                name
                for name in folders
                if name not in IGNORED
                and not (base / name).is_symlink()
                and not (base / name).is_junction()
                and (base / name).relative_to(root).as_posix() != "docs/site"
            )
            paths.extend(
                base / name for name in sorted(names) if Path(name).suffix not in {".pyc", ".pyo"}
            )
    result = {}
    for path in sorted(paths):
        relative = path.relative_to(root).as_posix()
        if relative in EVIDENCE:
            continue
        if (
            path.is_symlink()
            or path.is_junction()
            or not path.resolve().is_relative_to(root.resolve())
        ):
            raise ValueError("Source manifest contains a linked or external file: " + relative)
        result[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def validate(root: Path, *, current_tree: bool = False) -> dict:
    baseline = tomllib.loads(
        (root / "tools/catalog/pre_board_baseline.toml").read_text(encoding="utf-8")
    )
    manifest = json.loads(
        (root / "tools/catalog/pre_board_source.json").read_text(encoding="utf-8")
    )
    if (
        baseline.get("schema") != "plaineda/pre-board-baseline/1"
        or baseline.get("state") != "frozen"
    ):
        raise ValueError("Expected a frozen pre-Board baseline")
    files = manifest.get("files")
    if (
        manifest.get("schema") != "plaineda/source-manifest/1"
        or manifest.get("algorithm") != ALGORITHM
        or not isinstance(files, dict)
        or not files
        or any(
            not isinstance(path, str)
            or not isinstance(sha, str)
            or not re.fullmatch(r"[0-9a-f]{64}", sha)
            for path, sha in files.items()
        )
    ):
        raise ValueError("Invalid frozen source manifest")
    if any(
        path.startswith("/")
        or "\\" in path
        or ":" in path
        or any(part in {".", ".."} for part in PurePosixPath(path).parts)
        for path in files
    ):
        raise ValueError("Source manifest paths must be portable and relative")
    if (
        not baseline.get("plaineda_version")
        or not baseline.get("date")
        or not baseline.get("python", {}).get("version")
        or baseline.get("python", {}).get("optimized_tests") is not True
    ):
        raise ValueError("Baseline runtime/version identity is incomplete")
    digest = fingerprint(files)
    if manifest.get("sha256") != digest or baseline.get("source_tree") != digest:
        raise ValueError("Baseline and source manifest identity differ")
    if current_tree and source_files(root) != files:
        raise ValueError("Current source tree differs from the certified snapshot")
    quality = baseline.get("quality", {})
    required = (
        "repo_check",
        "unit",
        "unit_optimized",
        "tooling",
        "ruff",
        "pyright",
        "installed_smoke",
    )
    if any(quality.get(name) != "PASS" for name in required):
        raise ValueError("A required quality gate is not PASS")
    counts = ("unit_count", "unit_optimized_count", "tooling_count")
    if any(type(quality.get(name)) is not int or quality[name] <= 0 for name in counts):
        raise ValueError("Missing quality test counts")
    if quality["unit_count"] != quality["unit_optimized_count"]:
        raise ValueError("Normal and optimized suites differ")
    for name in ("allegro", "capture_symbol", "capture_schematic", "max"):
        result = baseline.get(name, {})
        counts = tuple(result.get(key) for key in ("pass", "refused", "regression", "environment"))
        if (
            any(type(count) is not int or count < 0 for count in counts)
            or result.get("cases") != sum(counts)
            or result.get("regression") != 0
            or result.get("source_tree") != digest
            or not result.get("runtime")
        ):
            raise ValueError("Invalid classified native gate: " + name)
        if name != "max" and not re.fullmatch(r"[0-9a-f]{64}", result.get("corpus_manifest", "")):
            raise ValueError("Native corpus identity is missing: " + name)

    def portable(value):
        if isinstance(value, str) and re.match(r"^(?:[A-Za-z]:[\\/]|/)", value):
            raise ValueError("Public evidence contains an absolute path")
        if isinstance(value, dict):
            for child in value.values():
                portable(child)
        elif isinstance(value, list):
            for child in value:
                portable(child)

    portable(baseline)
    return baseline


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument(
        "--current-tree",
        action="store_true",
        help="Also require current sources to match the certified snapshot",
    )
    args = parser.parse_args()
    try:
        value = validate(args.root.resolve(), current_tree=args.current_tree)
    except (OSError, ValueError, TypeError) as error:
        print("FAIL: " + str(error))
        return 1
    print("PASS: frozen pre-Board evidence " + value["source_tree"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
