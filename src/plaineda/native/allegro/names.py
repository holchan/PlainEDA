"""Map a display name to a portable native library basename."""

from __future__ import annotations

import re
from dataclasses import dataclass
from hashlib import sha256
from unicodedata import normalize

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import CanonicalPath


@dataclass(frozen=True)
class NativeName:
    value: str

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", self.value):
            raise PlainEDAError(
                "INVALID_NATIVE_NAME",
                "Use 1–128 ASCII letters, digits, underscores or hyphens; "
                "start with a letter or digit.",
                self.value,
            )
        CanonicalPath(self.value + ".psm")

    @classmethod
    def from_display(cls, display: str) -> NativeName:
        ascii_name = normalize("NFKD", display).encode("ascii", "ignore").decode("ascii")
        slug = re.sub(r"[^A-Za-z0-9_-]+", "-", ascii_name).strip("-_").lower()
        if not slug:
            slug = "package-" + sha256(display.encode("utf-8")).hexdigest()[:12]
        if len(slug) > 128:
            slug = slug[:115] + "-" + sha256(display.encode("utf-8")).hexdigest()[:12]
        try:
            return cls(slug)
        except PlainEDAError:
            return cls("package-" + slug)
