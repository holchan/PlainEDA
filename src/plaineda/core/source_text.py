"""Patch changed string values while preserving every other authored TOML character."""

from uuid import uuid4

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, equal, loads


def _replace(text: str, edits: list[tuple[int, int, str]]) -> str:
    parts: list[str] = []
    cursor = 0
    for start, end, replacement in sorted(edits):
        parts.extend((text[cursor:start], replacement))
        cursor = end
    parts.append(text[cursor:])
    return "".join(parts)


def _strings(text: str) -> tuple[tuple[int, int], ...]:
    """Locate value literals only. tomllib remains the authority for TOML grammar.

    A second parse with distinct string markers supplies exact semantic paths,
    including dotted keys, inline tables and arrays of tables. This scanner only
    recognizes string/comment boundaries; it never interprets TOML values.
    """
    result: list[tuple[int, int]] = []
    index, depth = 0, 0
    statement, header = True, False
    while index < len(text):
        char = text[index]
        if char == "#":
            end = text.find("\n", index)
            index = len(text) if end < 0 else end
            continue
        if char == "\n":
            if not depth:
                statement, header = True, False
            index += 1
            continue
        if char in " \t\r":
            index += 1
            continue
        if char == "[" and statement and not depth:
            header = True
        statement = False
        if char in "\"'":
            start = index
            triple = text.startswith(char * 3, index)
            index += 3 if triple else 1
            while index < len(text):
                if char == '"' and text[index] == "\\":
                    index += 2
                    continue
                if triple and text.startswith(char * 3, index):
                    while index < len(text) and text[index] == char:
                        index += 1
                    break
                if not triple and text[index] == char:
                    index += 1
                    break
                index += 1
            following = index
            while following < len(text) and text[following] in " \t":
                following += 1
            key = following < len(text) and text[following] in "=."
            if not header and not key:
                result.append((start, index))
            continue
        if not header:
            if char in "[{":
                depth += 1
            elif char in "]}":
                depth -= 1
        index += 1
    return tuple(result)


def patch_strings(text: str, before: Table, after: Table) -> str:
    """Change only existing string leaves; normalization and structural edits refuse."""
    if not equal(loads(text), before):
        raise PlainEDAError("INPUT_CHANGED", "The source text differs from the resolved document.")
    if equal(before, after):
        return text
    spans = _strings(text)
    prefix = "plaineda_text_" + uuid4().hex + "_"
    while prefix in text:
        prefix = "plaineda_text_" + uuid4().hex + "_"
    markers = {prefix + str(index): span for index, span in enumerate(spans)}
    tagged = _replace(
        text, [(start, end, '"' + marker + '"') for marker, (start, end) in markers.items()]
    )
    positioned = loads(tagged)
    edits: list[tuple[int, int, str]] = []

    def visit(old: Value, new: Value, marked: Value) -> None:
        if equal(old, new):
            return
        if isinstance(old, Table) and isinstance(new, Table) and isinstance(marked, Table):
            if tuple(key for key, _ in old.entries) != tuple(key for key, _ in new.entries):
                raise PlainEDAError(
                    "CLONE_STRUCTURE_CHANGED", "Cloning cannot add or remove fields."
                )
            for key, child in old.entries:
                visit(child, new.require(key), marked.require(key))
            return
        if isinstance(old, tuple) and isinstance(new, tuple) and isinstance(marked, tuple):
            if len(old) != len(new) or len(old) != len(marked):
                raise PlainEDAError("CLONE_STRUCTURE_CHANGED", "Cloning cannot reorganize arrays.")
            for left, right, position in zip(old, new, marked, strict=True):
                visit(left, right, position)
            return
        if not isinstance(old, str) or not isinstance(new, str) or not isinstance(marked, str):
            raise PlainEDAError(
                "CLONE_STRUCTURE_CHANGED", "Cloning changes only identity and locators."
            )
        span = markers.get(marked)
        if span is None:
            raise PlainEDAError("SOURCE_TEXT_POSITION", "A changed string has no source position.")
        import json

        # Changed strings use a valid basic literal. Unchanged spelling, including
        # literal/multiline strings, escapes and exact numeric spelling, is retained.
        edits.append((*span, json.dumps(new, ensure_ascii=False).replace("\x7f", "\\u007f")))

    visit(before, after, positioned)
    output = _replace(text, edits)
    if not equal(loads(output), after):
        raise PlainEDAError("SOURCE_TEXT_MISMATCH", "Text edits do not match the planned clone.")
    return output
