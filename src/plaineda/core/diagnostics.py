"""Describe failures consistently to people, scripts, and host extensions."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Diagnostic:
    """Identify a problem and the action that can resolve it."""

    code: str
    message: str
    location: str = ""
    remedy: str = ""


class PlainEDAError(ValueError):
    """Carry a structured diagnostic across an operation boundary."""

    def __init__(self, code: str, message: str, location: str = "", remedy: str = ""):
        self.diagnostic = Diagnostic(code, message, location, remedy)
        super().__init__(message)
