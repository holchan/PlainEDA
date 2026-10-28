"""Attest the characterized runtime before an operation can touch semantic content."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import load, text
from plaineda.native.allegro.skill import Symbol, literal, parse, string

BASE_FUNCTIONS = (
    "axlDBGetDesign",
    "axlDesignType",
    "axlGetParam",
    "axlSaveDesign",
    "axlKillDesign",
)


@lru_cache(maxsize=1)
def release() -> str:
    return text(
        load(Path(__file__).parent / "profiles/footprint-25.1.toml").get("characterized_release")
    )


def require(identifier: str) -> None:
    """Resolve the artifact's declared contract before any native execution."""
    selected = text(load(Path(__file__).parent / "profiles/footprint-25.1.toml").get("id"))
    if identifier != selected:
        raise PlainEDAError(
            "PROFILE_NOT_FOUND",
            "The requested Allegro capability profile is not available.",
            identifier,
            f"Use an adapter supplying {identifier!r}, or select {selected!r} after review.",
        )


def prelude(required: tuple[str, ...] = BASE_FUNCTIONS) -> str:
    functions = literal(tuple(Symbol(name) for name in required))
    return f"""(setq pedaRuntimeVersion (axlVersion 'fullVersion))
(setq pedaRuntimeFunctions nil)
(foreach pedaRuntimeFunction {functions}
 (setq pedaRuntimeFunctions
  (cons (list (get_pname pedaRuntimeFunction) (isCallable pedaRuntimeFunction))
        pedaRuntimeFunctions)))
(setq pedaRuntimeOutput (outfile "runtime.sexp"))
(fprintf pedaRuntimeOutput "(\\\"plaineda/allegro-runtime/1\\\" %L %L)\\n"
         pedaRuntimeVersion (reverse pedaRuntimeFunctions))
(close pedaRuntimeOutput)
(unless (equal pedaRuntimeVersion {string(release())})
 (error "CAPABILITY_PROFILE_MISMATCH: runtime release"))
(foreach pedaRuntimeFunction pedaRuntimeFunctions
 (unless (cadr pedaRuntimeFunction)
  (error "CAPABILITY_PROFILE_MISMATCH: missing function %L" (car pedaRuntimeFunction))))
"""


def verify(path: Path, required: tuple[str, ...] = BASE_FUNCTIONS) -> str:
    if not path.is_file():
        raise PlainEDAError(
            "NATIVE_ATTESTATION_MISSING",
            "The native runtime did not attest its identity.",
            str(path.parent),
        )
    data = parse(path.read_text(encoding="utf-8"))
    if (
        not isinstance(data, tuple)
        or len(data) != 3
        or data[0] != "plaineda/allegro-runtime/1"
        or data[1] != release()
    ):
        raise PlainEDAError(
            "CAPABILITY_PROFILE_MISMATCH",
            "The active runtime differs from the characterized release.",
        )
    functions = data[2]
    if not isinstance(functions, tuple) or functions != tuple(
        (name, Symbol("t")) for name in required
    ):
        raise PlainEDAError(
            "CAPABILITY_PROFILE_MISMATCH", "The runtime callable fingerprint differs."
        )
    return release()
