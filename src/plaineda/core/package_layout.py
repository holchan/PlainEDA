"""Deterministic storage for a file-root artifact and its declared owned children."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class PackageLayout:
    root: Path
    bundle: str

    @classmethod
    def source(cls, root: Path) -> PackageLayout:
        return cls(root, root.stem + ".sources")

    def child(self, kind: str) -> Path:
        return self.root.parent / self.bundle / kind
