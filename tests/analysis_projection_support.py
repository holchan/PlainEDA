"""Build axis variants of the authored return-projection coupon."""

import re
import shutil
from pathlib import Path

FIXTURE = Path(__file__).resolve().parent / "fixtures/analysis/board-return-projection"


def transpose_source(source):
    return re.sub(
        r"((?:start|end|to|at|origin|size|center)\s*=\s*)\[(-?[\d.]+),\s*(-?[\d.]+)\]",
        lambda match: f"{match[1]}[{match[3]}, {match[2]}]",
        source,
    )


def transpose_package(root):
    for filename in (
        "board.toml",
        "constraints.toml",
        "copper.toml",
        "technology.toml",
        "coupon/board.sources/drawing.toml",
        "shared.toml",
    ):
        path = root / filename
        if path.exists():
            source = transpose_source(path.read_text(encoding="utf-8"))
            if filename == "board.toml":
                source = source.replace("rotation = 90", "rotation = 0")
            path.write_text(source, encoding="utf-8")


def copy_projection(root, vertical=False):
    shutil.copytree(FIXTURE, root)
    if vertical:
        transpose_package(root)
    return root
