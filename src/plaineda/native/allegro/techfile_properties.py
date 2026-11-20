"""Supplement observed STRING property ranges from Allegro's Techfile XML."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.transactions import content_digest
from plaineda.native.allegro.observation import Fields, NativeValue, Observation
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.session import session


@dataclass(frozen=True)
class TechfileDefinition:
    name: str
    storage: str
    value_type: str
    bounds: tuple[Decimal | None, Decimal | None] | None


def _local_name(tag: object) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _children(node: ET.Element, name: str) -> list[ET.Element]:
    return [child for child in node if _local_name(child.tag) == name]


def _decimal(value: str, *, name: str) -> Decimal:
    try:
        result = Decimal(value)
    except InvalidOperation as error:
        raise PlainEDAError(
            "INVALID_NATIVE_PROPERTY", "Techfile property range is not numeric.", name
        ) from error
    if not result.is_finite():
        raise PlainEDAError(
            "INVALID_NATIVE_PROPERTY", "Techfile property range is not finite.", name
        )
    return result


def parse_user_property_definitions(
    xml: bytes,
    *,
    names: tuple[str, ...] | None = None,
) -> dict[str, TechfileDefinition]:
    """Read named user definitions without treating XML as a complete inventory."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as error:
        raise PlainEDAError("INVALID_NATIVE_PROPERTY", "Malformed Techfile XML.") from error

    sections = [
        node
        for node in root.iter()
        if _local_name(node.tag) == "xml-userPropertyDefinitions"
        and node.attrib.get("Name") == "userPropertyDefinitions"
    ]
    if not sections:
        return {}
    if len(sections) != 1:
        raise PlainEDAError(
            "NATIVE_PROPERTY_TECHFILE_INCOMPLETE",
            "Techfile XML must contain exactly one user property definitions section.",
        )

    wanted = None if names is None else {name.casefold() for name in names}
    definitions: dict[str, TechfileDefinition] = {}
    for node in sections[0].iter():
        if _local_name(node.tag) != "attribute":
            continue
        name = node.attrib.get("Name", "")
        key = name.casefold()
        if wanted is not None and key not in wanted:
            continue
        if not name or key in definitions:
            raise PlainEDAError(
                "NATIVE_PROPERTY_TECHFILE_AMBIGUOUS",
                "Techfile XML has a missing or duplicate user property name.",
                name if name else "unnamed property",
            )
        values = _children(node, "value")
        if len(values) != 1:
            raise PlainEDAError(
                "NATIVE_PROPERTY_TECHFILE_INCOMPLETE",
                "Techfile property definition must contain exactly one value record.",
                name,
            )
        data = _children(values[0], "data")
        ranges = _children(values[0], "range")
        if len(data) != 1 or len(ranges) > 1:
            raise PlainEDAError(
                "NATIVE_PROPERTY_TECHFILE_INCOMPLETE",
                "Techfile property definition has an ambiguous data or range record.",
                name,
            )
        storage = data[0].attrib.get("Storage", "")
        value_type = data[0].attrib.get("Type", "")
        bounds: tuple[Decimal | None, Decimal | None] | None = None
        if ranges:
            lower = ranges[0].attrib.get("Min")
            upper = ranges[0].attrib.get("Max")
            bounds = (
                _decimal(lower, name=name) if lower is not None else None,
                _decimal(upper, name=name) if upper is not None else None,
            )
            if bounds[0] is not None and bounds[1] is not None and bounds[0] > bounds[1]:
                raise PlainEDAError(
                    "INVALID_NATIVE_PROPERTY", "Techfile property minimum exceeds maximum.", name
                )
        definitions[key] = TechfileDefinition(name, storage, value_type, bounds)
    return definitions


def _range(value: NativeValue, *, name: str) -> tuple[Decimal | None, Decimal | None] | None:
    if value is None or value == (None, None):
        return None
    if not isinstance(value, tuple) or len(value) != 2:
        raise PlainEDAError("INVALID_NATIVE_PROPERTY", "Native property range is malformed.", name)
    result: list[Decimal | None] = []
    for bound in value:
        if bound is None:
            result.append(None)
        elif isinstance(bound, bool) or not isinstance(bound, int | Decimal):
            raise PlainEDAError(
                "INVALID_NATIVE_PROPERTY", "Native property range is malformed.", name
            )
        else:
            number = Decimal(bound)
            if not number.is_finite():
                raise PlainEDAError(
                    "INVALID_NATIVE_PROPERTY", "Native property range is not finite.", name
                )
            result.append(number)
    return result[0], result[1]


def supplement_string_ranges(
    observation: Observation,
    definitions: dict[str, TechfileDefinition],
    *,
    required_names: tuple[str, ...] = (),
) -> Observation:
    """Add XML ranges only to observed names, requiring explicitly authored ranges."""
    inventory = dict(observation.inventory)
    records = inventory.get("property_definitions")
    if not isinstance(records, tuple):
        raise PlainEDAError(
            "NATIVE_PROPERTY_INVENTORY_MISSING", "Property definitions are not observable."
        )

    updated: list[NativeValue] = []
    changed = False
    required_folded = {name.casefold() for name in required_names}
    for row in records:
        if row is None:
            updated.append(row)
            continue
        fields = Fields.from_native(row)
        if fields.get("dataType") != "STRING":
            updated.append(row)
            continue
        name_value = fields.get("name")
        if not isinstance(name_value, str) or not name_value:
            raise PlainEDAError("INVALID_NATIVE_PROPERTY", "STRING property has no name.")
        native = definitions.get(name_value.casefold())
        required = name_value.casefold() in required_folded
        if native is None and not required:
            updated.append(row)
            continue
        if (
            native is None
            or native.name != name_value
            or native.storage.casefold() != "string"
            or native.value_type.casefold() != "scalar"
        ):
            raise PlainEDAError(
                "NATIVE_PROPERTY_DEFINITION_MISMATCH",
                "Techfile XML does not identify the observed STRING definition.",
                name_value,
            )
        native_range = native.bounds
        skill_range = _range(fields.get("range"), name=name_value)
        if skill_range is not None and skill_range != native_range:
            raise PlainEDAError(
                "NATIVE_PROPERTY_DEFINITION_MISMATCH",
                "Techfile XML and Allegro's property API disagree on the STRING range.",
                name_value,
            )
        if native_range is not None and skill_range is None:
            entries = dict(fields.entries)
            entries["range"] = native_range
            updated.append(tuple(item for pair in sorted(entries.items()) for item in pair))
            changed = True
        else:
            updated.append(row)

    observed_names: set[str] = set()
    for row in records:
        if row is None:
            continue
        fields = Fields.from_native(row)
        name = fields.get("name")
        if fields.get("dataType") == "STRING" and isinstance(name, str):
            observed_names.add(name.casefold())
    missing_required = [
        name
        for name in required_names
        if name.casefold() not in observed_names or name.casefold() not in definitions
    ]
    if missing_required:
        raise PlainEDAError(
            "NATIVE_PROPERTY_DEFINITION_MISMATCH",
            "An authored STRING range is missing from native observation or Techfile XML.",
            missing_required[0],
        )
    if not changed:
        return observation
    return replace(
        observation,
        inventory=tuple(
            (name, tuple(updated) if name == "property_definitions" else value)
            for name, value in observation.inventory
        ),
    )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def observe_string_ranges(
    source: Path,
    directory: Path,
    runtime: Runtime,
    observation: Observation,
    *,
    required_names: tuple[str, ...] = (),
) -> Observation:
    """Export a private DRA copy and supplement its already-observed STRING ranges."""
    records = dict(observation.inventory).get("property_definitions")
    if not isinstance(records, tuple):
        raise PlainEDAError(
            "NATIVE_PROPERTY_INVENTORY_MISSING", "Property definitions are not observable."
        )
    property_user = dict(observation.inventory).get("property_user")
    if property_user is None:
        user_names: tuple[str, ...] = ()
    elif isinstance(property_user, tuple):
        normalized_user_names: list[str] = []
        for name in property_user:
            if not isinstance(name, str):
                raise PlainEDAError(
                    "NATIVE_PROPERTY_INVENTORY_MISSING", "User property names are not observable."
                )
            normalized_user_names.append(name)
        user_names = tuple(normalized_user_names)
    else:
        raise PlainEDAError(
            "NATIVE_PROPERTY_INVENTORY_MISSING", "User property names are not observable."
        )
    user_keys = {name.casefold() for name in user_names}

    def is_user_string(row: NativeValue) -> bool:
        if row is None:
            return False
        fields = Fields.from_native(row)
        name = fields.get("name")
        return (
            fields.get("dataType") == "STRING"
            and isinstance(name, str)
            and name.casefold() in user_keys
        )

    has_candidate = any(is_user_string(row) for row in records)
    if not has_candidate and not required_names:
        return observation
    if source.suffix.casefold() != ".dra" or not source.is_file():
        raise PlainEDAError(
            "NATIVE_SOURCE_NOT_FOUND",
            "A Footprint Techfile observation requires a DRA.",
            str(source),
        )
    if source.is_symlink() or source.is_junction():
        raise PlainEDAError(
            "NATIVE_SOURCE_LINK", "A Techfile observation cannot follow a linked DRA.", str(source)
        )

    source_digest = content_digest(source)
    directory.mkdir(parents=True, exist_ok=False)
    if directory.is_symlink() or directory.is_junction():
        raise PlainEDAError("NATIVE_TEMP_PATH", "Techfile evidence path cannot be a link.")
    evidence_root = directory.resolve(strict=True)
    temp_root = Path(tempfile.gettempdir()).resolve(strict=True)
    scratch = Path(tempfile.mkdtemp(prefix="plaineda-techfile-", dir=temp_root)).resolve(
        strict=True
    )
    try:
        if scratch.parent != temp_root or scratch.is_symlink() or scratch.is_junction():
            raise PlainEDAError("NATIVE_TEMP_PATH", "Invalid Techfile temporary directory.")
        copied = scratch / source.name
        shutil.copy2(source, copied)
        if content_digest(source) != source_digest or content_digest(copied) != source_digest:
            raise PlainEDAError("INPUT_CHANGED", "The DRA changed before Techfile export.")
        target = scratch / "technology.tcf"
        executable = runtime.root / "tools" / "bin" / "techfile.exe"
        if not executable.is_file():
            raise PlainEDAError(
                "NATIVE_TECHFILE_UNAVAILABLE", "Cadence Techfile export utility is unavailable."
            )
        environment = runtime.environment(scratch)
        command = [str(executable), "-w", str(copied), str(target)]
        with session(runtime.root, runtime.timeout, runtime.lease):
            try:
                result = subprocess.run(
                    command,
                    cwd=scratch,
                    env=environment,
                    capture_output=True,
                    text=True,
                    timeout=runtime.timeout,
                    check=False,
                )
            except subprocess.TimeoutExpired as error:
                raise PlainEDAError(
                    "NATIVE_TECHFILE_TIMEOUT", "Cadence Techfile export timed out.", str(source)
                ) from error
        if content_digest(source) != source_digest:
            raise PlainEDAError("INPUT_CHANGED", "Techfile export changed the input DRA.")
        if not target.is_file() or result.returncode != 0:
            diagnostic = {
                "command": command,
                "returncode": result.returncode,
                "stdout": result.stdout,
                "stderr": result.stderr,
                "source_sha256": source_digest,
                "target_exists": target.is_file(),
            }
            (evidence_root / "techfile-export.json").write_text(
                json.dumps(diagnostic, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            raise PlainEDAError(
                "NATIVE_TECHFILE_EXPORT_FAILED",
                "Cadence could not export the Techfile for the observed STRING property.",
                str(evidence_root),
            )
        shutil.copy2(target, evidence_root / "technology.tcf")
        log = scratch / "techfile.log"
        if log.is_file():
            shutil.copy2(log, evidence_root / "techfile.log")
        xml = target.read_bytes()
        export_record = {
            "command": command,
            "returncode": result.returncode,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "source_sha256": source_digest,
            "copy_sha256": _sha256(copied),
            "techfile_sha256": _sha256(target),
            "techfile_log_sha256": _sha256(log) if log.is_file() else None,
            "enumeration_policy": (
                "supplements observed STRING names only; XML-only entries are not imported"
            ),
        }
        (evidence_root / "techfile-export.json").write_text(
            json.dumps(export_record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        target_names = list(required_names)
        for row in records:
            if row is None:
                continue
            fields = Fields.from_native(row)
            if fields.get("dataType") != "STRING":
                continue
            name = fields.get("name")
            if not isinstance(name, str) or not name:
                raise PlainEDAError("INVALID_NATIVE_PROPERTY", "STRING property has no name.")
            if name.casefold() in user_keys:
                target_names.append(name)
        definitions = parse_user_property_definitions(
            xml,
            names=tuple(dict.fromkeys(target_names)),
        )
        return supplement_string_ranges(
            observation,
            definitions,
            required_names=required_names,
        )
    finally:
        try:
            resolved = scratch.resolve(strict=True)
        except OSError:
            resolved = None
        if (
            resolved is not None
            and resolved.parent == temp_root
            and resolved.name.startswith("plaineda-techfile-")
            and not resolved.is_symlink()
            and not resolved.is_junction()
        ):
            shutil.rmtree(resolved, ignore_errors=True)
