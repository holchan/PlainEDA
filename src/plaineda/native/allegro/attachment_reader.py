"""Read attachment evidence without assigning canonical ownership by its name."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, freeze, table
from plaineda.core.transactions import content_digest
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.skill import SkillValue, Symbol, parse_frame

MATERIALIZED_LIMIT = 64_000_000
TOTAL_LIMIT = 512_000_000


@dataclass(frozen=True)
class Attachment:
    name: str
    revision: int
    protected: bool
    native_size: int
    materialized_size: int | None
    materialized_sha256: str | None
    file: Path | None

    def document(self) -> Table:
        result = table(
            freeze(
                {
                    "name": self.name,
                    "revision": self.revision,
                    "protected": self.protected,
                    "native_size": self.native_size,
                    "materialization": "file" if self.file is not None else "unavailable",
                    "classification": "unclassified",
                }
            )
        )
        if self.file is not None:
            result = result.with_field("materialized_size", self.materialized_size)
            result = result.with_field("materialized_sha256", self.materialized_sha256)
        return result


def read(directory: Path) -> tuple[Attachment, ...]:
    """Validate complete metadata, confined file routes and bounded materialized bytes.

    Native size can describe compressed storage or include string termination.
    This evidence hashes the file representation exactly; it does not normalize
    a sentinel or claim that this representation equals canonical asset bytes.
    """
    with (directory / "attachments.sexp").open(encoding="utf-8") as stream:
        records = parse_frame(stream)
        if next(records, None) != "plaineda/attachment-observation/2":
            raise PlainEDAError("INVALID_ATTACHMENT_OBSERVATION", "Unknown attachment frame.")
        result: list[Attachment] = []
        names: set[str] = set()
        files: set[str] = set()
        complete = False
        total = 0
        for row in records:
            if complete:
                raise PlainEDAError("INVALID_ATTACHMENT_OBSERVATION", "Trailing attachment data.")
            if row == ("complete", Symbol("t")):
                complete = True
                continue
            if not isinstance(row, tuple) or len(row) != 3:
                raise PlainEDAError("INVALID_ATTACHMENT_OBSERVATION", "Invalid attachment record.")
            name, route, attributes = row
            if (
                not isinstance(name, str)
                or not name
                or name in names
                or route is not None
                and (
                    not isinstance(route, str)
                    or route in files
                    or not re.fullmatch(r"attachment-[0-9]{4,}\.bin", route)
                )
            ):
                raise PlainEDAError("INVALID_ATTACHMENT_OBSERVATION", "Invalid attachment route.")
            if not isinstance(attributes, tuple):
                raise PlainEDAError(
                    "INVALID_ATTACHMENT_OBSERVATION", "Missing attachment metadata."
                )
            fields: dict[str, SkillValue] = {}
            for pair in attributes:
                if (
                    not isinstance(pair, tuple)
                    or len(pair) != 2
                    or not isinstance(pair[0], str)
                    or pair[0] in fields
                ):
                    raise PlainEDAError("INVALID_ATTACHMENT_OBSERVATION", "Invalid metadata field.")
                fields[pair[0]] = pair[1]
            if (
                set(fields)
                != {
                    "objType",
                    "id",
                    "password",
                    "timeStamp",
                    "revision",
                    "dataFormat",
                    "data",
                    "size",
                }
                or fields["objType"] != "attachment"
                or fields["id"] != name
                or fields["data"] is not None
                or fields["dataFormat"] is not None
                or fields["password"] not in (None, Symbol("t"))
                or type(fields["revision"]) is not int
                or fields["revision"] < 0
                or type(fields["size"]) is not int
                or fields["size"] < 0
                or type(fields["timeStamp"]) is not int
            ):
                raise PlainEDAError("INVALID_ATTACHMENT_OBSERVATION", "Unclassified metadata.")
            revision, native_size = fields["revision"], fields["size"]
            assert isinstance(revision, int) and isinstance(native_size, int)
            if route is None:
                # Public attachment APIs can expose metadata while refusing
                # materialization. This is evidence of absence, never payload
                # equality or canonical ownership; preservation still decides.
                result.append(
                    Attachment(
                        name,
                        revision,
                        fields["password"] == Symbol("t"),
                        native_size,
                        None,
                        None,
                        None,
                    )
                )
                names.add(name)
                continue
            assert isinstance(route, str)
            path = directory / route
            if (
                path.is_symlink()
                or path.is_junction()
                or not path.resolve().is_relative_to(directory.resolve())
            ):
                raise PlainEDAError("INVALID_ATTACHMENT_OBSERVATION", "Attachment route escapes.")
            size = path.stat().st_size
            total += size
            if size > MATERIALIZED_LIMIT or total > TOTAL_LIMIT:
                raise PlainEDAError(
                    "ATTACHMENT_TOO_LARGE", "Materialized attachment exceeds budget."
                )
            digest = hashlib.sha256()
            with path.open("rb") as payload:
                for chunk in iter(lambda: payload.read(65_536), b""):
                    digest.update(chunk)
            if path.stat().st_size != size:
                raise PlainEDAError("INPUT_CHANGED", "Attachment changed during consultation.")
            result.append(
                Attachment(
                    name,
                    revision,
                    fields["password"] == Symbol("t"),
                    native_size,
                    size,
                    digest.hexdigest(),
                    path,
                )
            )
            names.add(name)
            files.add(route)
        if not complete:
            raise PlainEDAError("INVALID_ATTACHMENT_OBSERVATION", "Incomplete attachment frame.")
    return tuple(sorted(result, key=lambda item: item.name))


def capture(source: Path, directory: Path, runtime: Runtime) -> tuple[Attachment, ...]:
    fingerprint = content_digest(source)
    program = (Path(__file__).parent / "resources/attachments.il").read_text(encoding="utf-8")
    runtime.run(
        directory,
        program,
        source=source,
        required=(
            "axlGetAllAttachmentNames",
            "axlGetAttachment",
            "axlOSFileCopy",
        ),
    )
    result = read(directory)
    if content_digest(source) != fingerprint:
        raise PlainEDAError(
            "INPUT_CHANGED", "Native source changed during attachment consultation."
        )
    return result
