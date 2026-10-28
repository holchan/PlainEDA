"""Validate the local OPS queue, revision checkpoint, and impact-based gates."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import platform
import sys
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Mapping, Sequence
from uuid import uuid4

from run_unit_tests import fingerprint

ROOT = Path(__file__).resolve().parents[1]
LEGACY_STATE_PATH = ROOT / ".plaineda/ops-execution-state.json"
CONTROL_STATE_ENV = "PLAINEDA_OPS_STATE"
TASK_STATES = {"READY", "ACTIVE", "WAIT_NATIVE", "BLOCKED", "REVIEW", "DONE"}
TASK_KINDS = {
    "DEFECT",
    "MIGRATION",
    "REQUIRED_FEATURE",
    "NATIVE_CHARACTERIZATION",
    "HARNESS",
    "DOCUMENTATION",
    "CERTIFICATION",
    "RECONCILIATION",
}
PRIORITIES = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}

IMPACT_GATES: dict[str, dict[str, list[str]]] = {
    "documentation": {
        "L0": ["python tools/repo.py check", "python tools/repo.py docs", "inspect rendered pages"],
        "L1": [],
        "L2": [],
        "release": ["integrate documentation evidence with the release candidate"],
    },
    "parser-schema": {
        "L0": ["affected parser/schema unit tests", "text roundtrip and migration tests"],
        "L1": [],
        "L2": ["consumer-family regression"],
        "release": ["native regression when the change affects native semantics"],
    },
    "native-reader-writer": {
        "L0": ["affected unit tests and static checks"],
        "L1": ["smallest causal native case, independent reopen, positive and negative oracle"],
        "L2": ["dependent owner-family regression"],
        "release": ["frozen full native gate and source-only generation two where required"],
    },
    "identity-ownership-comparator": {
        "L0": ["matcher, ownership, multiplicity, and adversarial unit tests"],
        "L1": ["smallest causal native case with independent reopen"],
        "L2": ["cross-family identity and ownership regression"],
        "release": ["frozen full native gate, duplicate and owner-swap adversaries"],
    },
    "units-accuracy": {
        "L0": ["field, owner, quantity, grid, and boundary tests"],
        "L1": ["native profile and unit that exercises the changed field"],
        "L2": ["all affected owners and unit profiles"],
        "release": ["frozen full native gate, including loss and refusal cases"],
    },
    "max-extension": {
        "L0": ["affected unit tests and static checks"],
        "L1": ["host-specific Max edit-session cases"],
        "L2": ["Max extension regression"],
        "release": ["complete promoted Max cycle on its configured host"],
    },
    "capture": {
        "L0": ["affected unit tests and static checks"],
        "L1": ["opt-in Capture case on the configured host"],
        "L2": ["affected Capture family regression"],
        "release": ["Capture opt-in suite and required corpus"],
    },
    "harness": {
        "L0": ["deterministic runner contract tests"],
        "L1": ["representative runner smoke with retained raw logs"],
        "L2": ["existing suite through the runner"],
        "release": ["frozen release regression; keep the prior invocation available"],
    },
}


def sha256_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _ordinary_file(path: Path) -> bool:
    is_junction = getattr(Path, "is_junction", lambda item: False)
    return path.is_file() and not path.is_symlink() and not is_junction(path)


def environment_fingerprint() -> tuple[dict[str, str], str]:
    environment = {
        "python_implementation": sys.implementation.name,
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "machine": platform.machine(),
    }
    payload = json.dumps(environment, sort_keys=True, separators=(",", ":"))
    return environment, hashlib.sha256(payload.encode("utf-8")).hexdigest()


def revision_fingerprints(root: Path, product_spec: str, operations_spec: str) -> dict[str, Any]:
    """Fingerprint code, tests, operational tools, docs, specs, and environment."""
    values = {
        "source": fingerprint((root / "src", root / "plaineda.py")),
        "tests": fingerprint((root / "tests",)),
        "harness": fingerprint((root / "tools", root / "pyproject.toml")),
        "documentation": fingerprint(
            (
                root / "README.adoc",
                root / "docs/CONTRIBUTING.adoc",
                root / "docs/modules/ROOT/nav.adoc",
                root / "docs/modules/ROOT/pages",
                root / "docs/modules/ROOT/examples",
            )
        ),
        "product_spec": product_spec,
        "operations_spec": operations_spec,
    }
    environment, environment_hash = environment_fingerprint()
    values["environment"] = environment_hash
    values["revision"] = hashlib.sha256(
        json.dumps(values, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    values["environment_details"] = environment
    return values


def checkpoint_status(checkpoint: dict[str, Any], current_revision: str) -> str:
    return "CURRENT" if checkpoint.get("revision_id") == current_revision else "STALE"


def _string_items(task: dict[str, Any], key: str) -> list[str]:
    value = task.get(key)
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return value
    return []


def load_authorities(
    spec_index_path: Path, operations_matrix_path: Path
) -> tuple[set[str], set[str], set[str]]:
    index = json.loads(spec_index_path.read_text(encoding="utf-8"))
    product_ids = {str(row["id"]) for row in index["product_acceptance"]}
    valid_wps = {
        str(wp)
        for row in index["product_acceptance"]
        for wp in row.get("execution_work_packages", [])
    }
    with operations_matrix_path.open(encoding="utf-8-sig", newline="") as stream:
        operations_ids = {str(row["id"]) for row in csv.DictReader(stream)}
    return product_ids, operations_ids, valid_wps


def validate_state(
    state: dict[str, Any],
    *,
    product_ids: set[str],
    operations_ids: set[str],
    valid_wps: set[str],
) -> list[str]:
    errors: list[str] = []
    if state.get("schema") != "plaineda/ops-execution-state/1":
        errors.append("Unsupported execution-state schema.")
    if state.get("acceptance_statuses_changed") is not False:
        errors.append("Operational execution must not promote product acceptance statuses.")
    authority_refs = state.get("authority_refs")
    if not isinstance(authority_refs, list) or not authority_refs or any(
        not isinstance(reference, str) or not reference for reference in authority_refs
    ):
        errors.append("Authority references must point to source sections without copying them.")
    tasks = state.get("tasks")
    evidence = state.get("evidence")
    if not isinstance(tasks, list) or not isinstance(evidence, dict):
        return [*errors, "State must contain a task list and evidence registry."]

    work_ids: set[str] = set()
    active = [task for task in tasks if isinstance(task, dict) and task.get("state") == "ACTIVE"]
    waiting_native = [
        task for task in tasks if isinstance(task, dict) and task.get("state") == "WAIT_NATIVE"
    ]
    mutation_active = [task for task in active if task.get("lane") == "mutation"]
    independent_active = [task for task in active if task.get("lane") == "independent_pure"]
    if len(mutation_active) > 1:
        errors.append("More than one shared-contract mutation lane is ACTIVE.")
    if len(independent_active) > 1:
        errors.append("More than one independent pure lane is ACTIVE.")
    for mutation in mutation_active:
        mutation_owners = set(_string_items(mutation, "owner_groups"))
        for independent in independent_active:
            if mutation_owners & set(_string_items(independent, "owner_groups")):
                errors.append("The independent active lane overlaps the mutation owner.")
    for waiting in waiting_native:
        waiting_owners = set(_string_items(waiting, "owner_groups"))
        for active_task in active:
            if waiting_owners & set(_string_items(active_task, "owner_groups")):
                errors.append("An active lane overlaps an owner frozen for a native run.")

    known_acceptance_ids = product_ids | operations_ids
    for task in tasks:
        if not isinstance(task, dict):
            errors.append("Every task record must be an object.")
            continue
        work_id = str(task.get("work_id", ""))
        if not work_id or work_id in work_ids:
            errors.append(f"Missing or duplicate work_id: {work_id!r}.")
        work_ids.add(work_id)
        if task.get("state") not in TASK_STATES:
            errors.append(f"{work_id}: invalid task state.")
        if task.get("kind") not in TASK_KINDS:
            errors.append(f"{work_id}: invalid task kind.")
        if task.get("priority") not in PRIORITIES:
            errors.append(f"{work_id}: invalid priority.")
        if task.get("lane") not in {"mutation", "independent_pure"}:
            errors.append(f"{work_id}: invalid execution lane.")
        for field in ("owner_groups", "work_packages", "acceptance_ids", "evidence_ids"):
            values = task.get(field)
            if not isinstance(values, list) or any(not isinstance(item, str) for item in values):
                errors.append(f"{work_id}: {field} must be a list of strings.")
        owner_groups = _string_items(task, "owner_groups")
        work_packages = _string_items(task, "work_packages")
        acceptance_ids = _string_items(task, "acceptance_ids")
        evidence_ids = _string_items(task, "evidence_ids")
        if not owner_groups:
            errors.append(f"{work_id}: at least one semantic owner group is required.")
        if not work_packages:
            errors.append(
                f"{work_id}: declare product work packages or an explicit scoped mapping."
            )
        if not acceptance_ids:
            errors.append(f"{work_id}: at least one acceptance ID is required.")
        unknown_acceptance = set(acceptance_ids) - known_acceptance_ids
        if unknown_acceptance:
            errors.append(f"{work_id}: unknown acceptance IDs {sorted(unknown_acceptance)}.")
        unknown_wps = set(work_packages) - valid_wps
        if unknown_wps:
            errors.append(f"{work_id}: unknown work packages {sorted(unknown_wps)}.")
        if (
            not task.get("owner_oracle")
            or not task.get("exit_condition")
            or not task.get("next_action")
        ):
            errors.append(f"{work_id}: owner oracle, exit condition, and next action are required.")

        missing_evidence = set(evidence_ids) - set(evidence)
        if missing_evidence:
            errors.append(f"{work_id}: missing evidence records {sorted(missing_evidence)}.")
        if task.get("state") == "DONE" and not evidence_ids:
            errors.append(f"{work_id}: DONE requires at least one evidence_id.")
        if task.get("state") == "DONE" and not any(
            isinstance(evidence.get(evidence_id), dict)
            and work_id in evidence[evidence_id].get("supports_work_ids", [])
            and evidence[evidence_id].get("task_completion") == "PASS"
            for evidence_id in evidence_ids
        ):
            errors.append(f"{work_id}: DONE requires evidence qualified for its exit oracle.")
        if task.get("state") == "BLOCKED":
            blocker = task.get("blocker")
            if not isinstance(blocker, dict) or not all(
                blocker.get(field) for field in ("cause", "unlock_condition")
            ) or not evidence_ids:
                errors.append(f"{work_id}: BLOCKED requires cause, unlock condition, and evidence.")

    for task in tasks:
        if not isinstance(task, dict):
            continue
        unknown_dependencies = set(_string_items(task, "depends_on")) - work_ids
        if unknown_dependencies:
            errors.append(
                f"{task.get('work_id', '<unknown>')}: unknown dependencies "
                f"{sorted(unknown_dependencies)}."
            )

    checkpoint = state.get("checkpoint")
    active_task = next(
        (task for task in tasks if task.get("work_id") == checkpoint.get("active_work_id")),
        None,
    ) if isinstance(checkpoint, dict) else None
    if active_task is None or active_task.get("state") not in {"ACTIVE", "WAIT_NATIVE", "REVIEW"}:
        errors.append("Checkpoint must identify a task in the queue.")
    elif (
        not checkpoint.get("revision_id")
        or not checkpoint.get("next_command")
        or not checkpoint.get("next_step_reason")
        or not isinstance(checkpoint.get("fingerprints"), dict)
    ):
        errors.append("Checkpoint must bind hashes, a reason, and a concrete next command.")
    elif not {
        "source",
        "tests",
        "harness",
        "product_spec",
        "operations_spec",
        "environment",
        "revision",
    } <= set(checkpoint["fingerprints"]):
        errors.append("Checkpoint is missing a required revision or authority fingerprint.")
    return errors


def evidence_errors(state: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    evidence = state.get("evidence", {})
    referenced = {
        evidence_id
        for task in state.get("tasks", [])
        if isinstance(task, dict)
        for evidence_id in _string_items(task, "evidence_ids")
    }
    for evidence_id in sorted(referenced):
        record = evidence.get(evidence_id)
        if not isinstance(record, dict):
            errors.append(f"Missing evidence record: {evidence_id}.")
            continue
        path = Path(str(record.get("path", "")))
        expected = str(record.get("sha256", ""))
        if not _ordinary_file(path):
            errors.append(f"Evidence file is missing or linked: {evidence_id}.")
        elif len(expected) != 64 or sha256_file(path) != expected:
            errors.append(f"Evidence hash mismatch: {evidence_id}.")
        if not record.get("revision_id") or not record.get("kind"):
            errors.append(f"Evidence record lacks revision or kind: {evidence_id}.")
    return errors


def next_ready_task(tasks: list[dict[str, Any]]) -> dict[str, Any] | None:
    active = [task for task in tasks if task.get("state") == "ACTIVE"]
    active_mutation = next((task for task in active if task.get("lane") == "mutation"), None)
    active_independent = next(
        (task for task in active if task.get("lane") == "independent_pure"), None
    )
    frozen_owners = {
        owner
        for task in tasks
        if task.get("state") == "WAIT_NATIVE"
        for owner in task.get("owner_groups", [])
    }
    completed = {task.get("work_id") for task in tasks if task.get("state") == "DONE"}
    candidates = [task for task in tasks if task.get("state") == "READY"]
    candidates.sort(
        key=lambda task: (
            PRIORITIES.get(task.get("priority"), 99),
            str(task.get("work_id", "")),
        )
    )
    for task in candidates:
        if not set(_string_items(task, "depends_on")) <= completed:
            continue
        task_owners = set(_string_items(task, "owner_groups"))
        if frozen_owners & task_owners:
            continue
        if task.get("lane") == "mutation" and active_mutation is not None:
            continue
        if task.get("lane") == "independent_pure" and active_independent is not None:
            continue
        if (
            active_mutation
            and task.get("lane") == "independent_pure"
            and task_owners & set(_string_items(active_mutation, "owner_groups"))
        ):
            continue
        if (
            active_independent
            and task.get("lane") == "mutation"
            and task_owners & set(_string_items(active_independent, "owner_groups"))
        ):
            continue
        return task
    return None


def impact_plan(impact: str, *, release_candidate: bool = False) -> dict[str, Any]:
    if impact not in IMPACT_GATES:
        raise ValueError(f"Unknown impact category {impact!r}; select a known category explicitly.")
    gates = IMPACT_GATES[impact]
    native_regression_units = (
        _native_regression_units() if impact == "units-accuracy" else []
    )
    return {
        "impact": impact,
        "required_before_close": {level: list(gates[level]) for level in ("L0", "L1", "L2")},
        "additional_release_gates": list(gates["release"]) if release_candidate else [],
        "release_candidate": release_candidate,
        "native_regression_units": native_regression_units,
    }


def _native_regression_units() -> list[str]:
    """Select the characterized Allegro unit profiles declared by the implementation catalog."""
    catalog = tomllib.loads(
        (ROOT / "tools/catalog/implementation.toml").read_text(encoding="utf-8")
    )
    raw = catalog.get("execution", {}).get("allegro", {}).get("native_regression_units")
    if (
        not isinstance(raw, list)
        or not raw
        or any(not isinstance(unit, str) or not unit.strip() for unit in raw)
    ):
        raise ValueError("The implementation catalog must declare native regression units.")
    units = [unit for unit in raw if isinstance(unit, str)]
    if len(units) != len(set(units)):
        raise ValueError("The implementation catalog declares duplicate native regression units.")
    return units


def atomic_write_state(path: Path, state: dict[str, Any]) -> None:
    parent = path.parent
    is_junction = getattr(Path, "is_junction", lambda item: False)
    if (
        parent.is_symlink()
        or is_junction(parent)
        or (path.exists() and (path.is_symlink() or is_junction(path)))
    ):
        raise ValueError("Refusing to write execution state through a linked path.")
    parent.mkdir(parents=True, exist_ok=True)
    staged = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with staged.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(state, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


def _load_state(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _absolute_path(path: Path) -> Path:
    """Return a normalized absolute path without resolving links used by write guards."""
    return Path(os.path.abspath(os.fspath(path.expanduser())))


def resolve_state_path(
    explicit: Path | None,
    *,
    environ: Mapping[str, str] | None = None,
    legacy_path: Path | None = None,
) -> tuple[Path, str]:
    """Resolve OPS state in explicit, external-Control, then legacy order."""
    if explicit is not None:
        return _absolute_path(explicit), "explicit"
    values = os.environ if environ is None else environ
    if CONTROL_STATE_ENV in values:
        configured = values[CONTROL_STATE_ENV]
        if not configured.strip():
            raise ValueError(f"{CONTROL_STATE_ENV} is configured but empty.")
        configured_path = Path(configured).expanduser()
        if not configured_path.is_absolute():
            raise ValueError(f"{CONTROL_STATE_ENV} must be an absolute path to the state file.")
        return _absolute_path(configured_path), "control"
    return _absolute_path(legacy_path or LEGACY_STATE_PATH), "legacy"


def _state_report(
    state: dict[str, Any], *, verify_evidence_hashes: bool
) -> tuple[list[str], str | None]:
    """Validate queue and authority state without changing the source document."""
    errors: list[str] = []
    authority = state.get("authority")
    if not isinstance(authority, dict):
        return ["State must contain an authority object."], None

    required_authority = (
        "spec_index_path",
        "operations_matrix_path",
        "spec_index_sha256",
        "operations_matrix_sha256",
        "product_spec_sha256",
        "operations_spec_sha256",
    )
    missing = [key for key in required_authority if not authority.get(key)]
    if missing:
        return [f"Authority is missing required fields: {missing}."], None

    index_path = Path(str(authority["spec_index_path"]))
    operations_path = Path(str(authority["operations_matrix_path"]))
    if not _ordinary_file(index_path):
        errors.append("Specification index is missing or linked.")
    if not _ordinary_file(operations_path):
        errors.append("Operations matrix is missing or linked.")
    if errors:
        return errors, None

    try:
        index = json.loads(index_path.read_text(encoding="utf-8"))
        product_ids, operations_ids, valid_wps = load_authorities(index_path, operations_path)
    except (OSError, UnicodeError, json.JSONDecodeError, KeyError, TypeError, csv.Error) as exc:
        return [f"Authority files cannot be read or parsed: {exc}"], None

    errors.extend(
        validate_state(
            state,
            product_ids=product_ids,
            operations_ids=operations_ids,
            valid_wps=valid_wps,
        )
    )
    try:
        if sha256_file(index_path) != authority["spec_index_sha256"]:
            errors.append("Specification index fingerprint changed.")
        if sha256_file(operations_path) != authority["operations_matrix_sha256"]:
            errors.append("Operations matrix fingerprint changed.")
    except OSError as exc:
        return [*errors, f"Authority files cannot be fingerprinted: {exc}"], None
    try:
        specifications = index["specifications"]
        product_spec_hash = specifications["product"]["sha256"]
        operations_spec_hash = specifications["operations"]["sha256"]
    except (KeyError, TypeError) as exc:
        return [*errors, f"Specification index is missing authority metadata: {exc}"], None
    if (
        authority["product_spec_sha256"] != product_spec_hash
        or authority["operations_spec_sha256"] != operations_spec_hash
    ):
        errors.append("The local state does not match the indexed specification authorities.")
    for name, archive_hash in (
        ("product", authority["product_spec_sha256"]),
        ("operations", authority["operations_spec_sha256"]),
    ):
        try:
            archive = Path(str(specifications[name]["archive"]))
        except (KeyError, TypeError) as exc:
            errors.append(f"{name.title()} specification archive is not indexed: {exc}")
            continue
        try:
            archive_matches = _ordinary_file(archive) and sha256_file(archive) == archive_hash
        except OSError:
            archive_matches = False
        if not archive_matches:
            errors.append(f"{name.title()} specification archive is missing or changed.")
    try:
        indexed_operations_ids = {str(row["id"]) for row in index["operations_acceptance"]}
    except (KeyError, TypeError) as exc:
        errors.append(f"Specification index is missing operations acceptance rows: {exc}")
    else:
        if operations_ids != indexed_operations_ids:
            errors.append("Operations acceptance IDs differ from the extracted matrix.")
    if verify_evidence_hashes:
        errors.extend(evidence_errors(state))

    try:
        current = revision_fingerprints(
            ROOT, str(authority["product_spec_sha256"]), str(authority["operations_spec_sha256"])
        )
    except (OSError, ValueError, KeyError, TypeError) as exc:
        errors.append(f"Current implementation revision cannot be fingerprinted: {exc}")
        return errors, None
    return errors, current["revision"]


def _load_and_validate_state(
    path: Path, *, verify_evidence_hashes: bool
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Return a read-only validation report for the selected state destination."""
    report: dict[str, Any] = {
        "state_path": str(path),
        "queue": "INVALID",
        "checkpoint": "UNKNOWN",
        "active_work_id": None,
        "revision_id": None,
        "errors": [],
        "acceptance_statuses_changed": False,
    }
    if not _ordinary_file(path):
        report["errors"] = ["Execution state is missing or linked; no fallback was attempted."]
        return None, report
    try:
        state = _load_state(path)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        report["errors"] = [f"Execution state cannot be read or parsed: {exc}"]
        return None, report
    if not isinstance(state, dict):
        report["errors"] = ["Execution state must contain a JSON object."]
        return None, report

    errors, current_revision = _state_report(
        state, verify_evidence_hashes=verify_evidence_hashes
    )
    checkpoint = state.get("checkpoint")
    if isinstance(checkpoint, dict):
        report["active_work_id"] = checkpoint.get("active_work_id")
    report["queue"] = "INVALID" if errors else "VALID"
    report["revision_id"] = current_revision
    report["checkpoint"] = (
        checkpoint_status(checkpoint, current_revision)
        if current_revision is not None and isinstance(checkpoint, dict)
        else "UNKNOWN"
    )
    report["errors"] = errors
    return state, report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    validate = commands.add_parser(
        "validate", help="Validate queue, authority, evidence, and checkpoint"
    )
    validate.add_argument("--state", type=Path)
    validate.add_argument("--skip-evidence-hashes", action="store_true")
    checkpoint = commands.add_parser(
        "checkpoint", help="Atomically update the resumable checkpoint"
    )
    checkpoint.add_argument("--state", type=Path)
    checkpoint.add_argument("--active-work-id", required=True)
    checkpoint.add_argument("--next-command", required=True)
    checkpoint.add_argument("--reason", required=True)
    checkpoint.add_argument("--last-evidence", action="append", default=[])
    gates = commands.add_parser("gates", help="Select conservative gates for a change impact")
    gates.add_argument("--impact", required=True, choices=sorted(IMPACT_GATES))
    gates.add_argument("--release-candidate", action="store_true")
    next_task = commands.add_parser("next", help="Select the highest-priority ready task")
    next_task.add_argument("--state", type=Path)
    args = parser.parse_args(argv)

    if args.command == "gates":
        print(
            json.dumps(
                impact_plan(args.impact, release_candidate=args.release_candidate), indent=2
            )
        )
        return 0
    try:
        state_path, state_source = resolve_state_path(args.state)
    except ValueError as exc:
        print(
            json.dumps(
                {
                    "queue": "INVALID",
                    "state_path": None,
                    "errors": [str(exc)],
                    "acceptance_statuses_changed": False,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1
    state, report = _load_and_validate_state(
        state_path,
        verify_evidence_hashes=(
            not (args.command == "validate" and args.skip_evidence_hashes)
        ),
    )
    report["state_source"] = state_source
    if state is None or report["queue"] != "VALID":
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1
    if args.command == "next":
        selected = next_ready_task(state["tasks"])
        report["task"] = selected
        if selected is None:
            report["message"] = "No ready task fits the active lanes."
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if selected else 1
    if args.command == "checkpoint":
        active_task = next(
            (task for task in state["tasks"] if task.get("work_id") == args.active_work_id), None
        )
        if active_task is None or active_task.get("state") not in {
            "ACTIVE",
            "WAIT_NATIVE",
            "REVIEW",
        }:
            report["errors"] = [
                "--active-work-id must name an ACTIVE, WAIT_NATIVE, or REVIEW task"
            ]
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 1
        authority = state["authority"]
        current = revision_fingerprints(
            ROOT, authority["product_spec_sha256"], authority["operations_spec_sha256"]
        )
        state["checkpoint"] = {
            "active_work_id": args.active_work_id,
            "revision_id": current["revision"],
            "fingerprints": {
                key: value
                for key, value in current.items()
                if key != "environment_details"
            },
            "environment": current["environment_details"],
            "updated_at": datetime.now(UTC).isoformat(),
            "last_evidence_ids": args.last_evidence,
            "next_command": args.next_command,
            "next_step_reason": args.reason,
        }
        atomic_write_state(state_path, state)
        print(
            json.dumps(
                {
                    "state_path": str(state_path),
                    "state_source": state_source,
                    "checkpoint": "CURRENT",
                    "revision_id": current["revision"],
                },
                indent=2,
            )
        )
        return 0
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["checkpoint"] == "CURRENT" else 2


if __name__ == "__main__":
    raise SystemExit(main())
