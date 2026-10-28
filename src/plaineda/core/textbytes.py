"""Readable UTF-8 text with explicit escapes for undecodable source octets."""

from plaineda.core.diagnostics import PlainEDAError


def content(value: bytes) -> tuple[str, str]:
    try:
        return value.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return escaped(value), "escaped-bytes"


def escaped(value: bytes) -> str:
    """Retain readable Unicode and ASCII; expose each undecodable byte explicitly."""
    return "".join(
        f"\\x{ord(char) - 0xDC00:02X}"
        if 0xDC80 <= ord(char) <= 0xDCFF
        else "\\\\"
        if char == "\\"
        else char
        for char in value.decode("utf-8", errors="surrogateescape")
    )


def octets(value: str, encoding: str = "utf-8") -> bytes:
    if encoding == "utf-8":
        return value.encode("utf-8")
    if encoding != "escaped-bytes":
        raise PlainEDAError("INVALID_TEXT_ENCODING", "Unknown text content encoding.")
    result = bytearray()
    index = 0
    while index < len(value):
        char = value[index]
        index += 1
        if char != "\\":
            result.extend(char.encode("utf-8"))
        elif index < len(value) and value[index] == "\\":
            result.append(92)
            index += 1
        elif index + 2 < len(value) and value[index] == "x":
            digits = value[index + 1 : index + 3]
            if any(digit not in "0123456789abcdefABCDEF" for digit in digits):
                raise PlainEDAError("INVALID_TEXT_ESCAPE", "Expected a two-digit byte escape.")
            result.append(int(digits, 16))
            index += 3
        else:
            raise PlainEDAError("INVALID_TEXT_ESCAPE", "Use \\xHH or \\\\ in escaped byte text.")
    return bytes(result)
