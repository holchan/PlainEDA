"""Structural differences for documents already normalized by their domain."""

from dataclasses import dataclass

from plaineda.core.document import Table, Value, equal, format_key


@dataclass(frozen=True)
class Change:
    path: str
    before: Value | None
    after: Value | None
    before_field: str | None = None
    after_field: str | None = None

    def document(self) -> Table:
        fields: list[tuple[str, Value]] = [
            ("path", self.path),
            ("before_present", self.before is not None),
            ("after_present", self.after is not None),
        ]
        if self.before is not None:
            fields.append(("before", self.before))
        if self.after is not None:
            fields.append(("after", self.after))
        if self.before_field is not None:
            fields.append(("before_field", self.before_field))
        if self.after_field is not None:
            fields.append(("after_field", self.after_field))
        return Table(tuple(sorted(fields)))


def compare(left: Value | None, right: Value | None, path: str = "") -> tuple[Change, ...]:
    """Report exact differences, preserving false, zero, deletion, and entity multiplicity."""
    if equal(left, right):
        return ()
    if isinstance(left, Table) and isinstance(right, Table):
        keys = sorted({key for key, _ in left.entries} | {key for key, _ in right.entries})
        return tuple(
            change
            for key in keys
            for change in compare(
                left.get(key),
                right.get(key),
                f"{path}.{format_key(key)}" if path else format_key(key),
            )
        )
    if isinstance(left, tuple) and isinstance(right, tuple):
        return tuple(
            change
            for index in range(max(len(left), len(right)))
            for change in compare(
                left[index] if index < len(left) else None,
                right[index] if index < len(right) else None,
                f"{path}[{index}]",
            )
        )
    return (Change(path, left, right),)
