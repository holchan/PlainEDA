"""Public STEP mappings, attachment-only neutral export and cache generation."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, replace
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.transactions import bytes_digest, content_digest
from plaineda.core.values import CanonicalPath, EntityId, Units, decimal_text
from plaineda.footprint.package import Asset, Footprint
from plaineda.footprint.step import Model, Step
from plaineda.native.allegro.assets import Resource
from plaineda.native.allegro.geometry_comparator import Normalization
from plaineda.native.allegro.numbers import grid
from plaineda.native.allegro.observation import Fields, Foreign, NativeValue, Observation
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.session import session
from plaineda.native.allegro.skill import string

FIELDS = frozenset(
    {
        "objType",
        "rotation_z",
        "rotation_y",
        "rotation_x",
        "offset_z",
        "offset_y",
        "offset_x",
        "color",
        "type",
        "step_name",
    }
)


def mappings(raw: NativeValue, units: Units) -> tuple[Model, ...]:
    """Decode native mapping facts without substituting a disk file or private cache."""
    if not isinstance(raw, tuple) or len(raw) != 3:
        raise PlainEDAError("NATIVE_STEP_UNCLASSIFIED", "STEP mapping inventory is incomplete.")
    names, primary, alternative = raw
    if names is None:
        if primary is not None or alternative is not None:
            raise PlainEDAError(
                "NATIVE_STEP_UNCLASSIFIED", "STEP association membership disagrees."
            )
        return ()
    if (
        not isinstance(names, tuple)
        or not names
        or len(set(names)) != len(names)
        or any(name not in {"primary", "alt"} for name in names)
    ):
        raise PlainEDAError(
            "NATIVE_STEP_UNCLASSIFIED", "STEP association labels are unknown or duplicated."
        )
    result: list[Model] = []
    for name, value in (("primary", primary), ("alt", alternative)):
        if name not in names:
            if value is not None:
                raise PlainEDAError(
                    "NATIVE_STEP_UNCLASSIFIED", "An undeclared STEP mapping is present."
                )
            continue
        if not isinstance(value, tuple) or not value or value[0] is not None:
            raise PlainEDAError(
                "NATIVE_STEP_UNCLASSIFIED", "STEP mapping must be a framed native property list."
            )
        fields = dict(Fields.from_native(value[1:]).entries)
        if (
            frozenset(fields) != FIELDS
            or fields.get("objType") != "step"
            or fields.get("type") != name
            or not isinstance(file := fields.get("step_name"), str)
        ):
            raise PlainEDAError(
                "NATIVE_STEP_UNCLASSIFIED", "STEP mapping contains unmodeled state."
            )
        offset = tuple(grid(fields["offset_" + axis], units) for axis in ("x", "y", "z"))
        rotation = tuple(
            grid(fields["rotation_" + axis], Units("mm", 4)) for axis in ("x", "y", "z")
        )
        color = fields["color"]
        if color == -1:
            color = None
        if color is not None and type(color) is not int:
            raise PlainEDAError(
                "NATIVE_STEP_UNCLASSIFIED", "STEP color is not an indexed native color."
            )
        result.append(
            Model(
                EntityId("model:" + name),
                file,
                name,
                (offset[0], offset[1], offset[2]),
                (rotation[0], rotation[1], rotation[2]),
                color,
            )
        )
    return tuple(result)


def inventory(observed: Observation, units: Units) -> Step:
    """Read root associations and refuse unmodeled named-master ownership."""
    inventory = dict(observed.inventory)
    if "step_mappings" not in inventory:
        return Step()
    values = mappings(inventory["step_mappings"], units)
    owned = inventory.get("symdef_step_mappings")
    if owned is not None:
        if not isinstance(owned, tuple):
            raise PlainEDAError(
                "NATIVE_STEP_UNCLASSIFIED", "Named-master STEP inventory is invalid."
            )
        seen: set[str] = set()
        for row in owned:
            if (
                not isinstance(row, tuple)
                or len(row) != 2
                or not isinstance(row[0], Foreign)
                or row[0].representation in seen
            ):
                raise PlainEDAError(
                    "NATIVE_STEP_UNCLASSIFIED", "Named-master STEP inventory is incomplete."
                )
            seen.add(row[0].representation)
            if mappings(row[1], units):
                raise PlainEDAError(
                    "NATIVE_CAPABILITY_UNAVAILABLE",
                    "Named-master STEP associations need a canonical owner.",
                    row[0].representation,
                )
    return Step(values)


def require_unmapped(observed: Observation, units: Units) -> None:
    """Require explicit asset acquisition before decoding a mapped symbol."""
    state = inventory(observed, units)
    if state.models:
        raise PlainEDAError(
            "NATIVE_CAPABILITY_UNAVAILABLE",
            "Mapped STEP needs public neutral-file acquisition and independent "
            "complete geometry comparison; mapping or cache presence is insufficient.",
            state.models[0].file,
        )


def filename(mapping: str) -> str:
    if mapping not in {"primary", "alt"}:
        raise PlainEDAError("INVALID_STEP_MAPPING", "Unknown native STEP association label.")
    return "plaineda-model-" + mapping + ".step"


def resources(footprint: Footprint) -> tuple[Resource, ...]:
    """Admit only independently resolved, fingerprinted neutral assets."""
    assets = {asset.id: asset for asset in footprint.assets}
    result: list[Resource] = []
    for model in Step.read(footprint.section("step")).models:
        asset = assets[model.id.value]
        payload = asset.path.read_bytes()
        if hashlib.sha256(payload).hexdigest() != asset.sha256:
            raise PlainEDAError(
                "INPUT_CHANGED", "STEP asset changed before staging.", str(asset.path)
            )
        result.append(
            Resource(
                CanonicalPath(filename(model.mapping)), asset.path.resolve(), bytes_digest(payload)
            )
        )
    return tuple(result)


def plan(state: Step, units: Units) -> list[str]:
    """Set authored association placement; the supported updater derives caches."""
    lines: list[str] = []
    for model in state.models:
        fields: list[str] = []
        for prefix, values, scale in (
            ("offset", model.offset, units),
            ("rotation", model.rotation, Units("mm", 4)),
        ):
            for axis, value in zip(("x", "y", "z"), values, strict=True):
                if grid(value, scale) != value:
                    raise PlainEDAError(
                        "NATIVE_STEP_PRECISION_UNSUPPORTED", "STEP placement is off grid."
                    )
                fields.extend((prefix + "_" + axis, decimal_text(value)))
        if model.color is not None:
            fields.extend(("color", str(model.color)))
        lines.append(
            f"(unless (axlStepSet '{model.mapping} nil {string(filename(model.mapping))} "
            f'\'({" ".join(fields)})) (error "STEP_MAPPING_FAILED"))'
        )
    return lines


@dataclass(frozen=True)
class Recovered:
    state: Step
    assets: tuple[Asset, ...]


def bind(
    observed: Observation,
    units: Units,
    recovered: Recovered | None,
    aliases: tuple[tuple[str, EntityId], ...] = (),
) -> Recovered:
    """Join explicit recovered bytes to live mapping facts, never to cached values."""
    native = inventory(observed, units)
    if recovered is None:
        require_unmapped(observed, units)
        return Recovered(Step(), ())
    by_label = dict(aliases)
    expected = tuple(
        (
            by_label.get(model.mapping, model.id),
            model.mapping,
            model.offset,
            model.rotation,
            model.color,
        )
        for model in native.models
    )
    actual = tuple(
        (model.id, model.mapping, model.offset, model.rotation, model.color)
        for model in recovered.state.models
    )
    if expected != actual:
        raise PlainEDAError(
            "NATIVE_STEP_MAPPING_MISMATCH",
            "Recovered STEP ownership or placement differs from live mapping.",
        )
    assets = {asset.id: asset for asset in recovered.assets}
    if len(assets) != len(recovered.assets) or set(assets) != {
        model.id.value for model in recovered.state.models
    }:
        raise PlainEDAError(
            "NATIVE_STEP_ASSET_MISMATCH", "Recovered STEP asset membership differs."
        )
    for model in recovered.state.models:
        asset = assets[model.id.value]
        if (
            model.file != str(asset.path)
            or hashlib.sha256(asset.path.read_bytes()).hexdigest() != asset.sha256
        ):
            raise PlainEDAError(
                "INPUT_CHANGED", "Recovered STEP bytes or locator changed.", model.id.value
            )
    return recovered


def verify_mapping(expected: Step, observed: Observation, units: Units) -> None:
    native = inventory(observed, units)
    wanted = tuple(
        (model.mapping, model.offset, model.rotation, model.color, filename(model.mapping))
        for model in expected.models
    )
    actual = tuple(
        (model.mapping, model.offset, model.rotation, model.color, model.file)
        for model in native.models
    )
    if wanted != actual:
        raise PlainEDAError(
            "NATIVE_STEP_MAPPING_MISMATCH",
            "Reopened STEP association placement, label or color differs.",
        )


@dataclass(frozen=True)
class Verified:
    source: Step
    assets: tuple[Asset, ...]
    persisted: Step
    persisted_assets: tuple[Asset, ...]
    normalizations: tuple[Normalization, ...]


def verify_assets(
    source: Step,
    assets: tuple[Asset, ...],
    persisted: Step,
    persisted_assets: tuple[Asset, ...],
) -> Verified:
    """Compare physical geometry independently of association placement and bytes."""
    wanted = tuple(
        (model.id, model.mapping, model.offset, model.rotation, model.color)
        for model in source.models
    )
    actual = tuple(
        (model.id, model.mapping, model.offset, model.rotation, model.color)
        for model in persisted.models
    )
    if wanted != actual:
        raise PlainEDAError(
            "NATIVE_STEP_MAPPING_MISMATCH", "STEP identity, label, placement or color differs."
        )
    old = {asset.id: asset for asset in assets}
    new = {asset.id: asset for asset in persisted_assets}
    ids = {model.id.value for model in source.models}
    if (
        set(old) != ids
        or set(new) != ids
        or len(old) != len(assets)
        or len(new) != len(persisted_assets)
    ):
        raise PlainEDAError(
            "NATIVE_STEP_ASSET_MISMATCH", "STEP comparison requires exactly one asset per model."
        )
    notes: list[Normalization] = []
    for model in source.models:
        from plaineda.native.allegro.step_geometry import compare

        before, after = old[model.id.value], new[model.id.value]
        old_bytes, new_bytes = before.path.read_bytes(), after.path.read_bytes()
        if (
            hashlib.sha256(old_bytes).hexdigest() != before.sha256
            or hashlib.sha256(new_bytes).hexdigest() != after.sha256
        ):
            raise PlainEDAError("INPUT_CHANGED", "STEP comparison bytes changed.", model.id.value)
        comparison = compare(old_bytes, new_bytes, native_profile=True)
        if not comparison.equal:
            raise PlainEDAError(
                "NATIVE_STEP_GEOMETRY_MISMATCH",
                comparison.reason or "STEP geometry differs.",
                model.id.value,
            )
        if before.sha256 != after.sha256:
            notes.append(
                Normalization(
                    model.id.value,
                    before.sha256,
                    after.sha256,
                    None,
                    "step.asset_serialization",
                    comparison.method,
                )
            )
        notes.extend(
            Normalization(
                model.id.value,
                note.source,
                note.persisted,
                None,
                note.scope if note.scope.startswith("step.") else "step." + note.scope,
                note.method,
            )
            for note in comparison.normalizations
            if note.scope != "step.asset"
        )
        if (
            hashlib.sha256(before.path.read_bytes()).hexdigest() != before.sha256
            or hashlib.sha256(after.path.read_bytes()).hexdigest() != after.sha256
        ):
            raise PlainEDAError(
                "INPUT_CHANGED", "STEP assets changed during comparison.", model.id.value
            )
    return Verified(source, assets, persisted, persisted_assets, tuple(notes))


def recover(
    source: Path,
    directory: Path,
    runtime: Runtime,
    observed: Observation,
    units: Units,
    aliases: tuple[tuple[str, EntityId], ...] = (),
) -> Recovered:
    """Export embedded model geometry through the public attachment-only route.

    The runtime receives only the DRA. It cannot prefer a same-named disk model.
    The recovered neutral bytes are explicit assets; protected cache locators
    are never interpreted as bytes or retained as canonical geometry.
    """
    state = inventory(observed, units)
    by_label = dict(aliases)
    if (
        len(by_label) != len(aliases)
        or len(set(by_label.values())) != len(aliases)
        or not set(by_label) <= {model.mapping for model in state.models}
    ):
        raise PlainEDAError("NATIVE_STEP_IDENTITY_MISMATCH", "STEP identity membership differs.")
    if not state.models:
        return Recovered(Step(), ())
    expected: dict[str, str] = {}
    for model in state.models:
        # The public command derives an output basename from each model name.
        # Refuse path-like names before giving them to a native file writer.
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_. -]{0,200}\.(?:step|stp)", model.file, re.I):
            raise PlainEDAError(
                "NATIVE_STEP_NAME_UNSUPPORTED",
                "STEP model name is not a portable leaf.",
                model.file,
            )
        CanonicalPath(model.file)
        exported = model.file + ".stp"
        folded = exported.casefold()
        if folded in expected and expected[folded] != exported:
            raise PlainEDAError("NATIVE_STEP_ASSET_COLLISION", "STEP export names collide.")
        expected[folded] = exported
    declared = dict(observed.inventory).get("attachments")
    if not isinstance(declared, tuple) or any(not isinstance(item, str) for item in declared):
        raise PlainEDAError("NATIVE_STEP_UNCLASSIFIED", "Attachment inventory is incomplete.")
    attachments = {item for item in declared if isinstance(item, str)}
    for model in state.models:
        if "3D:" + model.file + "/ACIS" not in attachments:
            raise PlainEDAError(
                "NATIVE_STEP_CACHE_MISSING",
                "STEP association has no complete embedded model.",
                model.file,
            )
    fingerprint = content_digest(source)
    command = '3d_model_export model format=stp dir="." method=attachment_only'
    runtime.run(
        directory,
        f'(unless (axlShell {string(command)}) (error "STEP_EXPORT_FAILED"))\n',
        source=source,
        required=("axlShell",),
    )
    actual = {
        path.name.casefold(): path
        for path in directory.iterdir()
        if path.suffix.casefold() in {".step", ".stp"}
    }
    if set(actual) != set(expected):
        raise PlainEDAError(
            "NATIVE_STEP_EXPORT_INCOMPLETE",
            "Public STEP export membership differs.",
            str(directory),
        )
    models: list[Model] = []
    assets: list[Asset] = []
    for model in state.models:
        path = actual[(model.file + ".stp").casefold()]
        if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 64_000_000:
            raise PlainEDAError(
                "NATIVE_STEP_EXPORT_INVALID",
                "Public STEP export is missing or exceeds its budget.",
                str(path),
            )
        identity = by_label.get(model.mapping, model.id)
        models.append(replace(model, id=identity, file=str(path.resolve())))
        assets.append(
            Asset(identity.value, path.resolve(), hashlib.sha256(path.read_bytes()).hexdigest())
        )
    if content_digest(source) != fingerprint:
        raise PlainEDAError("INPUT_CHANGED", "Native source changed during public STEP export.")
    return Recovered(Step(tuple(models)), tuple(assets))


def update(source: Path, directory: Path, runtime: Runtime, assets: tuple[Resource, ...]) -> Path:
    """Regenerate the embedded 3D model with the vendor's supported symbol updater."""
    if not assets:
        return source
    executable = runtime.root / "tools/bin/sym_3d_update.exe"
    if not executable.is_file():
        raise PlainEDAError(
            "NATIVE_CAPABILITY_UNAVAILABLE", "The public STEP updater is unavailable."
        )
    fingerprint = content_digest(source)
    tool_digest = hashlib.sha256(executable.read_bytes()).hexdigest()
    directory.mkdir(parents=True, exist_ok=False)
    with (
        session(runtime.root, runtime.timeout, runtime.lease),
        tempfile.TemporaryDirectory(
            prefix="plaineda-step-", ignore_cleanup_errors=True
        ) as temporary,
    ):
        native = Path(temporary) / "run"
        native.mkdir()
        shutil.copy2(source, native / "result.dra")
        for resource in assets:
            if content_digest(resource.source) != resource.digest:
                raise PlainEDAError(
                    "INPUT_CHANGED", "STEP staging asset changed.", str(resource.source)
                )
            shutil.copy2(resource.source, native / resource.name.value)
            if content_digest(native / resource.name.value) != resource.digest:
                raise PlainEDAError("INPUT_CHANGED", "STEP staging asset changed while copying.")
        result: int | None = None
        try:
            with (native / "stdout.log").open("wb") as stdout:
                process = subprocess.Popen(
                    [str(executable), "-f", "result.dra", "-s", str(native), "-o"],
                    cwd=native,
                    env=runtime.environment(native),
                    stdout=stdout,
                    stderr=subprocess.STDOUT,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                )
                (native / "process.json").write_text(
                    json.dumps({"pid": process.pid, "tool_sha256": tool_digest}), encoding="utf-8"
                )
                started = time.monotonic()
                try:
                    result = runtime.wait(process)
                except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
                    if os.name == "nt":
                        subprocess.run(
                            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                            capture_output=True,
                            timeout=15,
                            check=False,
                        )
                    else:
                        process.kill()
                    process.wait(timeout=15)
                    if isinstance(exc, KeyboardInterrupt):
                        raise
                    raise PlainEDAError(
                        "NATIVE_TIMEOUT", "STEP updater exceeded its time limit.", str(directory)
                    ) from exc
        finally:
            shutil.copytree(native, directory, dirs_exist_ok=True)
    log = (directory / "stdout.log").read_text(encoding="utf-8", errors="replace")
    counts = tuple(
        re.search(r"Number of " + label + r" symbols:\s*([0-9]+)", log)
        for label in ("updated", "failed", "skipped")
    )
    (directory / "execution.json").write_text(
        json.dumps(
            {
                "returncode": result,
                "seconds": time.monotonic() - started,
                "source_digest": fingerprint,
                "tool_sha256": tool_digest,
                "symbols": {
                    label: int(match[1]) if match else None
                    for label, match in zip(("updated", "failed", "skipped"), counts, strict=True)
                },
                "resources": {resource.name.value: resource.digest for resource in assets},
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    if (
        result != 0
        or any(match is None for match in counts)
        or tuple(int(match[1]) for match in counts if match) != (1, 0, 0)
        or "sym_3d_update_complete." not in log
    ):
        raise PlainEDAError(
            "NATIVE_STEP_UPDATE_FAILED",
            "The public STEP updater did not confirm complete materialization.",
            str(directory),
        )
    if (
        content_digest(source) != fingerprint
        or hashlib.sha256(executable.read_bytes()).hexdigest() != tool_digest
    ):
        raise PlainEDAError("INPUT_CHANGED", "STEP updater inputs changed.")
    return directory / "result.dra"
