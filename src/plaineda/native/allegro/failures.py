"""Carry deliberate native refusals without interpreting vendor log text as data."""

import re
from pathlib import Path

from plaineda.core.diagnostics import Diagnostic, PlainEDAError
from plaineda.native.allegro.skill import parse

FILENAME = "operation-error.sexp"
MAX_BYTES = 8192


def program() -> str:
    return """(defun pedaFail (code location message)
 (let ((port (outfile "operation-error.sexp")))
  (unless port (error "NATIVE_DIAGNOSTIC_WRITE_FAILED"))
  (fprintf port "(\\\"plaineda/native-error/1\\\" %L %L %L)\\n" code location message)
  (close port))
 (error "%s" message))
"""


def read(path: Path) -> Diagnostic | None:
    if not path.exists():
        return None
    if not path.is_file():
        raise PlainEDAError("INVALID_NATIVE_DIAGNOSTIC", "Native diagnostic is not a file.")
    with path.open("rb") as port:
        contents = port.read(MAX_BYTES + 1)
    if len(contents) > MAX_BYTES:
        raise PlainEDAError(
            "INVALID_NATIVE_DIAGNOSTIC", "Native diagnostic exceeds its frame limit."
        )
    try:
        value = parse(contents.decode("utf-8"))
    except (UnicodeError, PlainEDAError) as exc:
        raise PlainEDAError(
            "INVALID_NATIVE_DIAGNOSTIC", "Invalid native diagnostic expression."
        ) from exc
    if (
        not isinstance(value, tuple)
        or len(value) != 4
        or value[0] != "plaineda/native-error/1"
        or not all(isinstance(item, str) for item in value[1:])
    ):
        raise PlainEDAError(
            "INVALID_NATIVE_DIAGNOSTIC", "Unknown or incomplete native diagnostic frame."
        )
    code, location, message = value[1:]
    assert isinstance(code, str) and isinstance(location, str) and isinstance(message, str)
    if (
        not re.fullmatch(r"[A-Z][A-Z0-9_]{0,127}", code)
        or not message
        or len(message) > 4096
        or len(location) > 1024
        or any(
            ord(character) < 32 or ord(character) == 127
            for item in (location, message)
            for character in item
        )
    ):
        raise PlainEDAError("INVALID_NATIVE_DIAGNOSTIC", "Invalid native diagnostic fields.")
    return Diagnostic(code, message, location)
