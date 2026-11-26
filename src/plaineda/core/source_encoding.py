"""Small source-writing helpers; domains choose which defaults may be omitted."""

import hashlib
import re

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, equal


def omit(document: Table, **defaults: Value) -> Table:
    """Remove only explicitly approved defaults, preserving false versus numeric zero."""
    return Table(
        tuple(
            (key, value)
            for key, value in document.entries
            if key not in defaults or not equal(value, defaults[key])
        )
    )


def filenames(
    entries: tuple[tuple[str, str], ...], *, reserved: tuple[str, ...] = ()
) -> dict[str, str]:
    """Use readable names; escape unsafe/colliding names without ordinal rename churn."""
    labels: dict[str, list[str]] = {}
    candidates: dict[str, str] = {}
    for identity, name in entries:
        label = re.sub(r"[^A-Za-z0-9_.-]", "-", name).strip(".-")[:80] or "source"
        candidates[identity] = label
        labels.setdefault(label.casefold(), []).append(identity)
    result: dict[str, str] = {}
    occupied = {name.casefold() for name in reserved}
    for identity, name in entries:
        label = candidates[identity]
        windows_reserved = bool(
            re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(?:\..*)?", label)
        )
        if (
            label != name
            or len(labels[label.casefold()]) > 1
            or windows_reserved
            or (label + ".toml").casefold() in occupied
        ):
            if windows_reserved:
                label = "source-" + label
            label += "-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:12]
        result[identity] = label + ".toml"
    if (
        len(result) != len(entries)
        or len({name.casefold() for name in result.values()}) != len(result)
        or occupied.intersection(name.casefold() for name in result.values())
    ):
        raise PlainEDAError(
            "SOURCE_FILENAME_COLLISION", "Source names cannot be stored unambiguously."
        )
    return result
