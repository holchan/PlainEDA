"""Validate the local OPS queue, revision checkpoint, and impact-based gates."""

from __future__ import annotations

import argparse
import contextlib
import csv
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import tomllib
from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, cast
from uuid import uuid4

from run_unit_tests import fingerprint

ROOT = Path(__file__).resolve().parents[1]
GIT_EXECUTABLE = shutil.which("git") or "git"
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
ACCEPTANCE_DECISION_IDS = {
    "TX1-001",
    "TX1-003",
    "TX1-004",
    "REL1-011",
    "REL1-012",
    "REL1-014",
}
ADDITIONAL_ACCEPTANCE_DECISION_IDS = {"REL1-013"}
REL1_018_ACCEPTANCE_DECISION_IDS = {"REL1-018"}
INT1_002_ACCEPTANCE_DECISION_IDS = {"INT1-002"}
INT1_005_ACCEPTANCE_DECISION_IDS = {"INT1-005"}
INT1_004_ACCEPTANCE_DECISION_IDS = {"INT1-004"}
ADJUDICABLE_ACCEPTANCE_IDS = (
    ACCEPTANCE_DECISION_IDS
    | ADDITIONAL_ACCEPTANCE_DECISION_IDS
    | REL1_018_ACCEPTANCE_DECISION_IDS
    | INT1_002_ACCEPTANCE_DECISION_IDS
    | INT1_005_ACCEPTANCE_DECISION_IDS
    | INT1_004_ACCEPTANCE_DECISION_IDS
)
ACCEPTANCE_DECISION_STATUSES = {"PASS"}
ACCEPTANCE_APPROVAL_MARKER = "AUTORIZAÇÃO — Adjudicação normativa dos seis critérios V1"
ACCEPTANCE_APPROVAL_EVIDENCE_ID = "EVID-USER-AUTH-SIX-CRITERIA-2026-11-02"
REL1_013_APPROVAL_MARKER = "## AUTORIZAÇÃO A — Adjudicar REL1-013"
REL1_013_APPROVAL_EVIDENCE_ID = "EVID-USER-AUTH-REL1-013-2026-11-02"
REL1_018_APPROVAL_MARKER = "### 1. AUTORIZAÇÃO — Adjudicação normativa de REL1-018"
REL1_018_APPROVAL_EVIDENCE_ID = "EVID-USER-AUTH-REL1-018-PASS-2026-11-02"
INT1_002_APPROVAL_MARKER = "## AUTORIZAÇÃO ESPECÍFICA — Extensão do adjudicador para INT1-002"
INT1_002_APPROVAL_EVIDENCE_ID = "EVID-USER-AUTH-INT1-002-ADJUDICATOR-2026-11-02"
INT1_005_APPROVAL_MARKER = "## AUTORIZAÇÃO — Avaliação e possível adjudicação de INT1-005"
INT1_005_CHAT_TRANSCRIPT_PREFIX = (
    "[TRANSCRIÇÃO LITERAL DO TRECHO DE AUTORIZAÇÃO DO USUÁRIO RECEBIDO NO CHAT EM "
    "2026-11-03; NÃO É UM ANEXO ORIGINAL.]"
)
INT1_005_APPROVAL_EVIDENCE_ID = "EVID-USER-AUTH-INT1-005-PASS-2026-11-03"
INT1_004_APPROVAL_MARKER = (
    "## AUTORIZAÇÃO — Adjudicação de INT1-004 e reconciliação de aplicabilidade"
)
INT1_004_APPROVAL_EVIDENCE_ID = "EVID-USER-AUTH-INT1-004-PASS-2026-11-03"
ACCEPTANCE_APPROVAL_IDS_BY_SCOPE = {
    frozenset(ACCEPTANCE_DECISION_IDS): ACCEPTANCE_APPROVAL_EVIDENCE_ID,
    frozenset(ADDITIONAL_ACCEPTANCE_DECISION_IDS): REL1_013_APPROVAL_EVIDENCE_ID,
    frozenset(REL1_018_ACCEPTANCE_DECISION_IDS): REL1_018_APPROVAL_EVIDENCE_ID,
    frozenset(INT1_002_ACCEPTANCE_DECISION_IDS): INT1_002_APPROVAL_EVIDENCE_ID,
    frozenset(INT1_005_ACCEPTANCE_DECISION_IDS): INT1_005_APPROVAL_EVIDENCE_ID,
    frozenset(INT1_004_ACCEPTANCE_DECISION_IDS): INT1_004_APPROVAL_EVIDENCE_ID,
}
APPLICABILITY_REVALIDATION_EVIDENCE_ID = "EVID-USER-AUTH-APPLICABILITY-REVALIDATION-2026-11-02"
TASK155_APPLICABILITY_EVIDENCE_ID = "EVID-USER-AUTH-TASK155-APPLICABILITY-2026-11-04"
TASK155_APPLICABILITY_CRITERIA = frozenset(
    {
        "TX1-001",
        "TX1-003",
        "TX1-004",
        "REL1-011",
        "REL1-012",
        "REL1-013",
        "REL1-014",
        "REL1-018",
        "INT1-002",
        "INT1-004",
        "INT1-005",
    }
)
TASK168_APPLICABILITY_EVIDENCE_ID = "EVID-USER-AUTH-TASK168-WP5-APPLICABILITY-2026-11-08"
TASK168_APPLICABILITY_CRITERIA = frozenset(
    {
        "TX1-001",
        "TX1-003",
        "TX1-004",
        "REL1-011",
        "REL1-012",
        "REL1-013",
        "REL1-014",
        "REL1-018",
        "INT1-002",
        "INT1-004",
        "INT1-005",
    }
)
APPLICABILITY_REVALIDATION_AUTHORIZATIONS: dict[str, dict[str, Any]] = {
    APPLICABILITY_REVALIDATION_EVIDENCE_ID: {
        "criteria": frozenset({"REL1-011", "REL1-012", "REL1-013", "REL1-014"}),
        "supports_work_ids": ["OPS-TASK-0137"],
        "required_phrases": (
            "APROVO uma intervenção delimitada no mecanismo existente de aplicabilidade",
            "A autorização desta mensagem abrange a análise e a revalidação de aplicabilidade de:",
            "Não substitua a revisão original da decisão nem reescreva seus hashes.",
        ),
        "scope_marker": "### 4. Revalide especificamente as quatro decisões regionais",
    },
    TASK155_APPLICABILITY_EVIDENCE_ID: {
        "criteria": TASK155_APPLICABILITY_CRITERIA,
        "supports_work_ids": ["OPS-TASK-0155"],
        "required_phrases": (
            "# AUTORIZAÇÃO — Task155: reconciliação de aplicabilidade V1 após migração "
            "de identidades",
            "AUTORIZO uma Task delimitada de reconciliação das onze decisões V1 históricas "
            "contra o Product HEAD atual",
            "Para cada decisão suficientemente sustentada, autorizo registrar um evento "
            "`APPLICABLE`",
            "Não registre novo PASS para um critério que já possui decisão histórica PASS.",
            "Não reescreva os eventos originais.",
        ),
        "scope_marker": None,
    },
    TASK168_APPLICABILITY_EVIDENCE_ID: {
        "criteria": TASK168_APPLICABILITY_CRITERIA,
        "supports_work_ids": ["OPS-TASK-0168"],
        "required_phrases": (
            "# AUTORIZAÇÃO — TASK168: MARCO MAIOR DE BOARD, INTEGRAÇÃO NATIVA E QUALIFICAÇÃO V1",
            "### WP5-A — Aplicabilidade",
            "Determinar:",
            "Não revalidar simplesmente porque existe um PASS histórico.",
            "Se a infraestrutura de dependências estiver invalidando critérios não "
            "relacionados por "
            "mudanças irrelevantes, autorizo uma correção mínima e formalmente rastreável, com "
            "testes positivos e negativos que demonstrem que mudanças semanticamente relevantes "
            "continuam invalidando a evidência.",
        ),
        "scope_marker": None,
    },
}
APPLICABILITY_REVALIDATION_CRITERIA = frozenset().union(
    *(config["criteria"] for config in APPLICABILITY_REVALIDATION_AUTHORIZATIONS.values())
)
APPLICABILITY_REVIEW_RESULTS = {"APPLICABLE", "NOT_APPLICABLE"}
APPLICABILITY_WATCH_POLICIES = {
    "full-diff-v1",
    "oracle-dependencies-v1",
}
APPLICABILITY_CHANGE_ASSESSMENTS = {
    "ORACLE_EQUIVALENT",
    "OUTSIDE_ORACLE",
    "ORACLE_CHANGED",
    "UNRESOLVED",
}
# These paths implement acceptance bookkeeping or generated status reporting. Their
# changes do not alter the product behavior witnessed by criterion-specific evidence.
ACCEPTANCE_NON_BEHAVIORAL_PATHS = frozenset(
    {
        "tools/execution_state.py",
        "tests/tooling/test_execution_state.py",
        "tools/implementation_evidence.py",
        "tests/tooling/test_implementation_evidence.py",
        "tools/repo.py",
        "tests/tooling/test_repository.py",
        "tools/catalog/implementation.toml",
        "docs/modules/ROOT/pages/developer/implementation-status.adoc",
    }
)
_STATE_LOCK_GUARD = threading.Lock()
_STATE_THREAD_LOCKS: dict[str, threading.RLock] = {}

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
    if not root.is_dir():
        raise NotADirectoryError(f"Product root is not a directory: {root}")
    values = {
        "source": fingerprint((root / "src", root / "plaineda.py"), root=root),
        "tests": fingerprint((root / "tests",), root=root),
        "harness": fingerprint((root / "tools", root / "pyproject.toml"), root=root),
        "documentation": fingerprint(
            (
                root / "README.adoc",
                root / "docs/CONTRIBUTING.adoc",
                root / "docs/modules/ROOT/nav.adoc",
                root / "docs/modules/ROOT/pages",
                root / "docs/modules/ROOT/examples",
            ),
            root=root,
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
    acceptance_decisions = state.get("acceptance_decisions", [])
    if not isinstance(acceptance_decisions, list):
        errors.append("Acceptance decisions must be an append-only list in the OPS ledger.")
        acceptance_decisions = []
    if state.get("acceptance_statuses_changed") is not bool(acceptance_decisions):
        errors.append(
            "Acceptance status-change guard must match the presence of adjudication events."
        )
    authority_refs = state.get("authority_refs")
    if (
        not isinstance(authority_refs, list)
        or not authority_refs
        or any(not isinstance(reference, str) or not reference for reference in authority_refs)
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
            if (
                not isinstance(blocker, dict)
                or not all(blocker.get(field) for field in ("cause", "unlock_condition"))
                or not evidence_ids
            ):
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
    active_task = (
        next(
            (task for task in tasks if task.get("work_id") == checkpoint.get("active_work_id")),
            None,
        )
        if isinstance(checkpoint, dict)
        else None
    )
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


def impact_plan(
    impact: str, *, release_candidate: bool = False, product_root: Path | None = None
) -> dict[str, Any]:
    if impact not in IMPACT_GATES:
        raise ValueError(f"Unknown impact category {impact!r}; select a known category explicitly.")
    gates = IMPACT_GATES[impact]
    native_regression_units = (
        _native_regression_units(product_root or ROOT) if impact == "units-accuracy" else []
    )
    return {
        "impact": impact,
        "required_before_close": {level: list(gates[level]) for level in ("L0", "L1", "L2")},
        "additional_release_gates": list(gates["release"]) if release_candidate else [],
        "release_candidate": release_candidate,
        "native_regression_units": native_regression_units,
    }


def _native_regression_units(product_root: Path) -> list[str]:
    """Select the characterized Allegro unit profiles declared by the implementation catalog."""
    catalog = tomllib.loads(
        (product_root / "tools/catalog/implementation.toml").read_text(encoding="utf-8")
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


def _canonical_json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )


def _digest_json(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value)).hexdigest()


def _decision_identity(event: dict[str, Any]) -> str:
    volatile = {
        "decision_id",
        "decision_sha256",
        "state_sha256_before",
        "decided_at",
        "sequence",
        "previous_decision_sha256",
    }
    return (
        f"ADJ-{_digest_json({key: value for key, value in event.items() if key not in volatile})}"
    )


def product_head(root: Path | None = None) -> str:
    """Return the committed Product revision used to bind an adjudication."""
    root = root or ROOT
    result = subprocess.run(
        [GIT_EXECUTABLE, "-C", str(root), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    head = result.stdout.strip()
    if not re.fullmatch(r"[0-9a-f]{40,64}", head):
        raise ValueError("Product HEAD is not a valid Git object ID.")
    return head


def product_worktree_clean(root: Path | None = None) -> bool:
    """Require an adjudication to identify committed Product content exactly."""
    result = subprocess.run(
        [
            GIT_EXECUTABLE,
            "-C",
            str(root or ROOT),
            "status",
            "--porcelain=v1",
            "--untracked-files=normal",
        ],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return not result.stdout.strip()


def _product_commit_is_ancestor(ancestor: str, descendant: str, root: Path) -> bool:
    if ancestor == descendant:
        return True
    if not re.fullmatch(r"[0-9a-f]{40,64}", ancestor) or not re.fullmatch(
        r"[0-9a-f]{40,64}", descendant
    ):
        return False
    result = subprocess.run(
        [GIT_EXECUTABLE, "-C", str(root), "merge-base", "--is-ancestor", ancestor, descendant],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    return result.returncode == 0


def _product_paths_unchanged(
    ancestor: str, descendant: str, paths: Sequence[str], root: Path
) -> bool:
    if not paths:
        return False
    if ancestor == descendant:
        return True
    try:
        result = subprocess.run(
            [
                GIT_EXECUTABLE,
                "-C",
                str(root),
                "diff",
                "--quiet",
                ancestor,
                descendant,
                "--",
                *paths,
            ],
            capture_output=True,
            check=False,
        )
    except OSError:
        return False
    return result.returncode == 0


def _safe_product_relative_path(path: str) -> bool:
    normalized = path.replace("\\", "/")
    relative = PurePosixPath(normalized)
    return (
        normalized == path
        and not relative.is_absolute()
        and bool(relative.parts)
        and ".." not in relative.parts
        and "." not in relative.parts
    )


def _product_diff_snapshot(
    base_head: str, review_head: str, root: Path
) -> tuple[bytes, list[dict[str, Any]]]:
    """Return the exact full diff and complete file-level coverage for two commits."""
    if not _product_commit_is_ancestor(base_head, review_head, root):
        raise ValueError("The reviewed Product revision must descend from the accepted revision.")
    raw_names = subprocess.run(
        [
            GIT_EXECUTABLE,
            "-C",
            str(root),
            "diff",
            "--name-status",
            "-z",
            "--no-renames",
            base_head,
            review_head,
            "--",
        ],
        capture_output=True,
        check=False,
    )
    if raw_names.returncode != 0:
        raise ValueError("The complete Product diff could not be enumerated.")
    tokens = raw_names.stdout.split(b"\0")
    if tokens and tokens[-1] == b"":
        tokens.pop()
    if len(tokens) % 2:
        raise ValueError("The Product diff has an ambiguous name-status encoding.")
    changed_paths: list[tuple[str, str]] = []
    for index in range(0, len(tokens), 2):
        try:
            status = tokens[index].decode("ascii")
            path = tokens[index + 1].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("The Product diff contains a path that is not valid UTF-8.") from exc
        if status not in {"A", "M", "D", "T"} or not _safe_product_relative_path(path):
            raise ValueError(
                f"The Product diff contains an unsupported or unsafe change: {status} {path}."
            )
        changed_paths.append((status, path))
    blob_hashes = _product_blob_sha256_many(
        ((commit, path) for _, path in changed_paths for commit in (base_head, review_head)),
        root,
    )
    changed = [
        {
            "path": path,
            "change_type": status,
            "base_sha256": blob_hashes[(base_head, path)],
            "review_sha256": blob_hashes[(review_head, path)],
        }
        for status, path in changed_paths
    ]
    diff = subprocess.run(
        [
            GIT_EXECUTABLE,
            "-C",
            str(root),
            "diff",
            "--binary",
            "--full-index",
            "--no-renames",
            base_head,
            review_head,
            "--",
        ],
        capture_output=True,
        check=False,
    )
    if diff.returncode != 0:
        raise ValueError("The full Product diff could not be captured.")
    if not changed or not diff.stdout:
        raise ValueError("Applicability revalidation requires a non-empty, complete Product diff.")
    return diff.stdout, changed


def _product_blob_sha256(commit: str, path: str, root: Path) -> str | None:
    return _product_blob_sha256_many(((commit, path),), root)[(commit, path)]


def _product_blob_sha256_many(
    commit_paths: Iterable[tuple[str, str]],
    root: Path,
) -> dict[tuple[str, str], str | None]:
    """Hash immutable Git blobs in one process, returning None for absent or non-blob paths."""
    unique_pairs = list(dict.fromkeys(commit_paths))
    if not unique_pairs:
        return {}

    # The cat-file batch protocol is line-delimited. Preserve support for unusual Git paths
    # containing line breaks by resolving those one at a time through argv instead.
    batch_pairs = [pair for pair in unique_pairs if not any(char.isspace() for char in pair[1])]
    batch_pair_set = set(batch_pairs)
    results: dict[tuple[str, str], str | None] = {
        pair: _product_blob_sha256_unusual_path(pair[0], pair[1], root)
        for pair in unique_pairs
        if pair not in batch_pair_set
    }
    if not batch_pairs:
        return results

    request = "".join(f"{commit}:{path}\n" for commit, path in batch_pairs).encode("utf-8")
    batch = subprocess.run(
        [GIT_EXECUTABLE, "-C", str(root), "cat-file", "--batch"],
        input=request,
        capture_output=True,
        check=False,
    )
    if batch.returncode != 0:
        return {**results, **dict.fromkeys(batch_pairs, None)}

    output = batch.stdout
    offset = 0
    for pair in batch_pairs:
        header_end = output.find(b"\n", offset)
        if header_end < 0:
            raise ValueError("Git returned a truncated Product object batch response.")
        header_line = output[offset:header_end]
        offset = header_end + 1
        if header_line.endswith(b" missing"):
            results[pair] = None
            continue
        header = header_line.split()
        if len(header) != 3:
            raise ValueError("Git returned an invalid Product object batch response.")
        try:
            object_type = header[1]
            object_size = int(header[2])
        except ValueError as exc:
            raise ValueError("Git returned an invalid Product object batch response.") from exc
        object_end = offset + object_size
        if (
            object_size < 0
            or object_end >= len(output)
            or output[object_end : object_end + 1] != b"\n"
        ):
            raise ValueError("Git returned a truncated Product object batch response.")
        object_bytes = output[offset:object_end]
        results[pair] = hashlib.sha256(object_bytes).hexdigest() if object_type == b"blob" else None
        offset = object_end + 1
    if offset != len(output):
        raise ValueError("Git returned trailing data in a Product object batch response.")
    return results


def _product_blob_sha256_unusual_path(commit: str, path: str, root: Path) -> str | None:
    object_type = subprocess.run(
        [GIT_EXECUTABLE, "-C", str(root), "cat-file", "-t", f"{commit}:{path}"],
        capture_output=True,
        check=False,
    )
    if object_type.returncode != 0 or object_type.stdout.strip() != b"blob":
        return None
    content = subprocess.run(
        [GIT_EXECUTABLE, "-C", str(root), "show", f"{commit}:{path}"],
        capture_output=True,
        check=False,
    )
    if content.returncode != 0:
        return None
    return hashlib.sha256(content.stdout).hexdigest()


def _control_vault_blob_path(state_path: Path, digest: str) -> Path:
    return state_path.parent / "vault" / "sha256" / digest[:2] / f"{digest}.blob"


def _persist_control_blob(state_path: Path, data: bytes) -> tuple[Path, str]:
    digest = hashlib.sha256(data).hexdigest()
    blob_path = _control_vault_blob_path(state_path, digest)
    is_junction = getattr(Path, "is_junction", lambda item: False)
    for parent in (
        state_path.parent,
        state_path.parent / "vault",
        state_path.parent / "vault" / "sha256",
        blob_path.parent,
    ):
        if parent.is_symlink() or is_junction(parent):
            raise ValueError(
                "Refusing to store applicability evidence through a linked Vault path."
            )
    blob_path.parent.mkdir(parents=True, exist_ok=True)
    if blob_path.exists():
        if not _ordinary_file(blob_path) or sha256_file(blob_path) != digest:
            raise ValueError("The content-addressed Vault object exists with different bytes.")
        return blob_path, digest
    staged = blob_path.with_name(f".{blob_path.name}.{uuid4().hex}.tmp")
    try:
        with staged.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(staged, blob_path)
    finally:
        staged.unlink(missing_ok=True)
    return blob_path, digest


def _applicability_review_identity(event: dict[str, Any]) -> str:
    volatile = {
        "review_id",
        "review_sha256",
        "sequence",
        "previous_review_sha256",
        "reviewed_at",
        "state_sha256_before",
    }
    identity = {key: value for key, value in event.items() if key not in volatile}
    return f"APR-{_digest_json(identity)}"


def _registered_evidence_snapshot(
    state: dict[str, Any], evidence_id: str, *, role: str, observation: str
) -> dict[str, str]:
    registry = state.get("evidence", {})
    record = registry.get(evidence_id) if isinstance(registry, dict) else None
    if not isinstance(record, dict):
        raise ValueError(f"Applicability evidence is not registered: {evidence_id}.")
    path = Path(str(record.get("path", "")))
    digest = str(record.get("sha256", ""))
    if (
        not _ordinary_file(path)
        or not re.fullmatch(r"[0-9a-f]{64}", digest)
        or sha256_file(path) != digest
    ):
        raise ValueError(
            f"Applicability evidence is missing or has a hash mismatch: {evidence_id}."
        )
    if role not in {"positive", "negative", "review", "bundle"} or not observation.strip():
        raise ValueError(
            f"Applicability evidence has an invalid role or observation: {evidence_id}."
        )
    if not record.get("revision_id") or not record.get("kind"):
        raise ValueError(f"Applicability evidence lacks revision or kind: {evidence_id}.")
    return {
        "evidence_id": evidence_id,
        "path": str(path),
        "sha256": digest,
        "revision_id": str(record["revision_id"]),
        "kind": str(record["kind"]),
        "role": role,
        "observation": observation.strip(),
    }


def _validate_applicability_authorization(
    state: dict[str, Any],
    criterion_id: str,
    approval_file: Path | None = None,
    authorization_evidence_id: str = APPLICABILITY_REVALIDATION_EVIDENCE_ID,
) -> tuple[dict[str, Any], Path]:
    evidence = state.get("evidence", {})
    authorization_scope = APPLICABILITY_REVALIDATION_AUTHORIZATIONS.get(authorization_evidence_id)
    record = evidence.get(authorization_evidence_id) if isinstance(evidence, dict) else None
    if not isinstance(record, dict):
        raise ValueError("The approved applicability authorization is not registered in OPS.")
    if not isinstance(authorization_scope, dict):
        raise ValueError("The applicability authorization ID is not explicitly supported.")
    authorized = record.get("authorized_criteria")
    authorized_criteria = authorization_scope["criteria"]
    if (
        record.get("kind") != "USER_AUTHORIZATION"
        or record.get("authorized_actions") != ["REVALIDATE_APPLICABILITY"]
        or record.get("authorized_verdicts") != []
        or not isinstance(authorized, list)
        or len(authorized) != len(set(authorized))
        or set(authorized) != authorized_criteria
        or record.get("supports_work_ids") != authorization_scope["supports_work_ids"]
        or criterion_id not in authorized
    ):
        raise ValueError("The registered authorization does not permit this criterion or action.")
    path = Path(str(record.get("path", "")))
    if approval_file is not None and _absolute_path(approval_file) != _absolute_path(path):
        raise ValueError("The supplied authorization file differs from the registered source.")
    digest = str(record.get("sha256", ""))
    if not _ordinary_file(path) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("The registered applicability authorization is missing or invalid.")
    if sha256_file(path) != digest:
        raise ValueError(
            "The registered applicability authorization hash does not match its bytes."
        )
    try:
        text = _decode_approval_text(path.read_bytes())
    except (OSError, UnicodeError) as exc:
        raise ValueError("The registered applicability authorization cannot be read.") from exc
    required = authorization_scope["required_phrases"]
    if any(phrase not in text for phrase in required):
        raise ValueError(
            "The authorization source does not contain the approved revalidation scope."
        )
    marker = authorization_scope.get("scope_marker")
    if isinstance(marker, str):
        if marker not in text:
            raise ValueError("The source authorization has no distinct approved scope section.")
        scoped_section = text.split(marker, 1)[1].split("### ", 1)[0]
        scoped = set(re.findall(r"\b(?:TX1|REL1|INT1)-\d{3}\b", scoped_section))
        if scoped != authorized_criteria:
            raise ValueError("The source authorization does not match its exact criterion scope.")
    return record, path


def _review_evidence_snapshots(
    state: dict[str, Any], decision: dict[str, Any], payload: dict[str, Any]
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    reused: list[dict[str, str]] = []
    for item in decision.get("evidence", []):
        if not isinstance(item, dict):
            raise ValueError("Original decision contains malformed evidence.")
        evidence_id = str(item.get("evidence_id", ""))
        snapshot = _registered_evidence_snapshot(
            state,
            evidence_id,
            role=str(item.get("role", "")),
            observation=str(item.get("observation", "")),
        )
        for field in ("path", "sha256", "revision_id", "kind"):
            if snapshot[field] != item.get(field):
                raise ValueError(f"Original decision evidence changed: {evidence_id}.")
        reused.append(snapshot)
    raw = payload.get("evidence")
    if not isinstance(raw, list) or not raw:
        raise ValueError("The review must cite current review or test evidence.")
    additional: list[dict[str, str]] = []
    seen = {item["evidence_id"] for item in reused}
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("Each current applicability evidence reference must be an object.")
        evidence_id = str(item.get("evidence_id", ""))
        if evidence_id in seen:
            raise ValueError(f"Duplicate applicability evidence reference: {evidence_id}.")
        seen.add(evidence_id)
        additional.append(
            _registered_evidence_snapshot(
                state,
                evidence_id,
                role=str(item.get("role", "")),
                observation=str(item.get("observation", "")),
            )
        )
    if not any(item["role"] in {"review", "bundle"} for item in additional):
        raise ValueError("At least one new review or bundle evidence reference is required.")
    return reused, additional


def _applicability_watch_map(
    reviewed_changes: Sequence[dict[str, Any]],
    dependencies: Sequence[dict[str, Any]],
    policy: str,
) -> dict[str, str | None]:
    """Build the future watch set from reviewed Product paths and declared dependencies.

    Historical reviews without an explicit policy retain the original full-diff behavior.
    New oracle-scoped reviews watch paths whose changed contents were reviewed as
    oracle-equivalent plus the criterion-specific dependency inventory; paths explicitly
    assessed outside the oracle are not promoted into future dependencies.
    """
    if policy not in APPLICABILITY_WATCH_POLICIES:
        raise ValueError(f"Unknown applicability future-watch policy: {policy}.")
    watch: dict[str, str | None] = {}
    for item in reviewed_changes:
        path = str(item.get("path", ""))
        if path in ACCEPTANCE_NON_BEHAVIORAL_PATHS:
            continue
        if policy == "full-diff-v1" or item.get("assessment") == "ORACLE_EQUIVALENT":
            watch[path] = item.get("review_sha256")
    watch.update(
        {
            str(item["path"]): str(item["sha256"])
            for item in dependencies
            if isinstance(item, dict) and item.get("path") and item.get("sha256")
        }
    )
    return watch


def acceptance_applies_to_product_revision(
    event: dict[str, Any],
    target_head: str,
    root: Path = ROOT,
    applicability_reviews: Sequence[dict[str, Any]] = (),
) -> bool:
    """Preserve a result on unchanged paths or an explicitly reviewed descendant."""
    product_revision = event.get("product_revision")
    applicability = event.get("applicability")
    if not isinstance(product_revision, dict) or not isinstance(applicability, dict):
        return False
    accepted_head = str(product_revision.get("head", ""))
    if not _product_commit_is_ancestor(accepted_head, target_head, root):
        return False
    reviewed_paths = applicability.get("paths_reviewed")
    if not isinstance(reviewed_paths, list) or not reviewed_paths:
        return False
    behavior_paths: list[str] = []
    for item in reviewed_paths:
        if not isinstance(item, dict):
            return False
        path = item.get("path")
        expected_hash = item.get("sha256")
        if not isinstance(path, str) or not re.fullmatch(r"[0-9a-f]{64}", str(expected_hash)):
            return False
        normalized = path.replace("\\", "/")
        if normalized in ACCEPTANCE_NON_BEHAVIORAL_PATHS:
            continue
        relative = PurePosixPath(normalized)
        if relative.is_absolute() or not relative.parts or ".." in relative.parts:
            return False
        behavior_paths.append(normalized)
    if _product_paths_unchanged(accepted_head, target_head, behavior_paths, root):
        return True

    decision_id = event.get("decision_id")
    decision_sha256 = event.get("decision_sha256")
    candidates = [
        review
        for review in applicability_reviews
        if isinstance(review, dict)
        and review.get("decision_id") == decision_id
        and review.get("decision_sha256") == decision_sha256
        and isinstance(review.get("product_revision"), dict)
        and _product_commit_is_ancestor(
            str(review["product_revision"].get("head", "")), target_head, root
        )
    ]
    if not candidates:
        return False
    latest = max(candidates, key=lambda item: int(item.get("sequence", 0)))
    if latest.get("result") != "APPLICABLE":
        return False
    watched = latest.get("watch_paths")
    if not isinstance(watched, list) or not watched:
        return False
    paths: list[str] = []
    for item in watched:
        if not isinstance(item, dict):
            return False
        path = item.get("path")
        digest = item.get("sha256")
        if not isinstance(path, str) or (
            digest is not None
            and (not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest))
        ):
            return False
        if not _safe_product_relative_path(path):
            return False
        paths.append(path)
    review_head = str(latest["product_revision"].get("head", ""))
    return _product_paths_unchanged(review_head, target_head, paths, root)


def acceptance_qualified_count(
    decisions: Sequence[dict[str, Any]],
    target_head: str,
    root: Path = ROOT,
    *,
    require_clean: bool = False,
    applicability_reviews: Sequence[dict[str, Any]] = (),
) -> int:
    if require_clean:
        try:
            if not product_worktree_clean(root):
                return 0
        except (OSError, subprocess.CalledProcessError, ValueError):
            return 0
    return sum(
        1
        for event in decisions
        if event.get("verdict") == "PASS"
        and acceptance_applies_to_product_revision(event, target_head, root, applicability_reviews)
    )


@contextlib.contextmanager
def state_write_lock(path: Path) -> Iterator[None]:
    """Serialize official state transitions across threads and processes."""
    normalized = os.path.normcase(os.fspath(_absolute_path(path)))
    key = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    with _STATE_LOCK_GUARD:
        thread_lock = _STATE_THREAD_LOCKS.setdefault(key, threading.RLock())
    lock_path = Path(tempfile.gettempdir()) / f"plaineda-ops-state-{key}.lock"
    with thread_lock, lock_path.open("a+b") as stream:
        if os.fstat(stream.fileno()).st_size == 0:
            stream.write(b"\0")
            stream.flush()
        stream.seek(0)
        locked = False
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
                locked = True
            else:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
                locked = True
            yield
        finally:
            if locked:
                if os.name == "nt":
                    import msvcrt

                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _load_normative_amendments(
    index: dict[str, Any],
) -> list[tuple[dict[str, Any], str]]:
    """Load and validate owner amendments indexed by the existing Control authority."""
    references = index.get("normative_amendments", [])
    if not isinstance(references, list):
        raise ValueError("Normative amendments must be a list of indexed references.")
    loaded: list[tuple[dict[str, Any], str]] = []
    seen: set[str] = set()
    for reference in references:
        if not isinstance(reference, dict):
            raise ValueError("Every normative amendment reference must be an object.")
        amendment_id = str(reference.get("amendment_id", ""))
        path = Path(str(reference.get("path", "")))
        expected_hash = reference.get("sha256")
        if (
            not amendment_id
            or amendment_id in seen
            or not isinstance(expected_hash, str)
            or not re.fullmatch(r"[0-9a-f]{64}", expected_hash)
            or not _ordinary_file(path)
        ):
            raise ValueError("Normative amendment reference is missing, duplicated, or linked.")
        seen.add(amendment_id)
        if sha256_file(path) != expected_hash:
            raise ValueError(f"Normative amendment fingerprint changed: {amendment_id}.")
        try:
            amendment = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"Normative amendment cannot be read: {amendment_id}.") from exc
        specification = index.get("specifications", {}).get("product", {})
        if (
            not isinstance(amendment, dict)
            or amendment.get("schema") != "plaineda/v1-specification-amendment/1"
            or amendment.get("amendment_id") != amendment_id
            or amendment.get("contract_id") != "PlainEDA SPEC V1 AUDITADO 2026-10-26"
            or amendment.get("source_product_spec_sha256") != specification.get("sha256")
        ):
            raise ValueError(
                f"Normative amendment authority differs from its index: {amendment_id}."
            )
        owner = amendment.get("owner_decision")
        if not isinstance(owner, dict):
            raise ValueError(f"Normative amendment lacks its owner decision: {amendment_id}.")
        owner_path = Path(str(owner.get("path", "")))
        owner_hash = owner.get("sha256")
        if (
            not isinstance(owner_hash, str)
            or not re.fullmatch(r"[0-9a-f]{64}", owner_hash)
            or not _ordinary_file(owner_path)
            or sha256_file(owner_path) != owner_hash
        ):
            raise ValueError(
                f"Normative amendment owner decision is missing or changed: {amendment_id}."
            )
        overrides = amendment.get("criterion_overrides")
        affected = reference.get("affected_criteria")
        if (
            not isinstance(overrides, dict)
            or not isinstance(affected, list)
            or not all(isinstance(item, str) and item for item in affected)
            or len(affected) != len(set(affected))
            or set(affected) != set(overrides)
        ):
            raise ValueError(
                f"Normative amendment criterion scope is inconsistent: {amendment_id}."
            )
        source_matrix = amendment.get("source_matrix")
        if not isinstance(source_matrix, dict):
            raise ValueError(f"Normative amendment lacks its source matrix: {amendment_id}.")
        matrix_path = Path(str(source_matrix.get("path", "")))
        matrix_hash = source_matrix.get("sha256")
        indexed_matrix_hash = index.get("matrix_sha256", {}).get(matrix_path.name)
        if (
            not isinstance(matrix_hash, str)
            or not re.fullmatch(r"[0-9a-f]{64}", matrix_hash)
            or matrix_hash != indexed_matrix_hash
            or not _ordinary_file(matrix_path)
            or sha256_file(matrix_path) != matrix_hash
        ):
            raise ValueError(f"Normative amendment source matrix changed: {amendment_id}.")
        try:
            matrix_text = matrix_path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            matrix_text = matrix_path.read_text(encoding="cp1252")
        matrix_rows = list(csv.DictReader(matrix_text.splitlines()))
        for criterion_id, override in overrides.items():
            if not isinstance(criterion_id, str) or not isinstance(override, dict):
                raise ValueError(f"Normative amendment override is malformed: {amendment_id}.")
            indexed_rows = [
                row for row in index.get("product_acceptance", []) if row.get("id") == criterion_id
            ]
            if (
                len(indexed_rows) != 1
                or Path(str(indexed_rows[0].get("source_file", ""))) != matrix_path
            ):
                raise ValueError(
                    f"Normative amendment matrix does not own {criterion_id}: {amendment_id}."
                )
            source_matches = [row for row in matrix_rows if row.get("id") == criterion_id]
            if len(source_matches) != 1:
                raise ValueError(
                    f"Normative amendment source row is missing or duplicated: {criterion_id}."
                )
            source_row = override.get("source_row")
            effective_row = override.get("effective_row")
            original = source_matches[0]
            required_fields = {"acceptance", "oracle", "initial_status"}
            if (
                not isinstance(source_row, dict)
                or not isinstance(effective_row, dict)
                or set(source_row) != required_fields
                or set(effective_row) != required_fields
                or any(source_row.get(key) != original.get(key) for key in required_fields)
                or effective_row.get("initial_status") != original.get("initial_status")
                or not all(
                    isinstance(effective_row.get(key), str) and effective_row[key].strip()
                    for key in ("acceptance", "oracle")
                )
            ):
                raise ValueError(f"Normative amendment does not narrowly match {criterion_id}.")
        loaded.append((amendment, expected_hash))
    return loaded


def _load_acceptance_row(
    index: dict[str, Any], criterion_id: str
) -> tuple[dict[str, str], str, str | None]:
    indexed_rows = [
        row for row in index.get("product_acceptance", []) if row.get("id") == criterion_id
    ]
    if len(indexed_rows) != 1:
        raise ValueError(f"Acceptance ID {criterion_id} is missing or duplicated in the index.")
    source_path = Path(str(indexed_rows[0].get("source_file", "")))
    if not _ordinary_file(source_path):
        raise ValueError(f"Acceptance matrix for {criterion_id} is missing or linked.")
    matrix_hash = sha256_file(source_path)
    expected_hash = index.get("matrix_sha256", {}).get(source_path.name)
    if not isinstance(expected_hash, str) or matrix_hash != expected_hash:
        raise ValueError(f"Acceptance matrix fingerprint changed for {criterion_id}.")
    try:
        content = source_path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        content = source_path.read_text(encoding="cp1252")
    rows = list(csv.DictReader(content.splitlines()))
    matches = [row for row in rows if row.get("id") == criterion_id]
    if len(matches) != 1:
        raise ValueError(f"Acceptance row for {criterion_id} is missing or duplicated.")
    effective = dict(matches[0])
    applied_hash: str | None = None
    for amendment, amendment_hash in _load_normative_amendments(index):
        override = amendment["criterion_overrides"].get(criterion_id)
        if override is None:
            continue
        if applied_hash is not None:
            raise ValueError(f"Multiple active amendments override {criterion_id}.")
        effective_row = override["effective_row"]
        effective["acceptance"] = effective_row["acceptance"]
        effective["oracle"] = effective_row["oracle"]
        applied_hash = amendment_hash
    return effective, matrix_hash, applied_hash


def _is_adjudicable_acceptance_id(criterion_id: str, index: dict[str, Any]) -> bool:
    """Recognize approved families and normative ID1 rows without granting a PASS."""
    if criterion_id in ADJUDICABLE_ACCEPTANCE_IDS:
        return True
    if not re.fullmatch(r"ID1-\d{3}", criterion_id):
        return False
    try:
        _load_acceptance_row(index, criterion_id)
    except (OSError, ValueError, csv.Error):
        return False
    return True


def _parse_approved_ids(text: str) -> set[str]:
    if ACCEPTANCE_APPROVAL_MARKER in text:
        if "Aprovo expressamente os pareceres técnicos favoráveis" not in text:
            raise ValueError(
                "The approval evidence does not contain an express approval statement."
            )
        if "esta mensagem constitui minha aprovação explícita" not in text:
            raise ValueError("The approval evidence does not authorize PASS transitions.")
        found = set(re.findall(r"\b(?:TX1|REL1)-\d{3}\b", text))
        if found != ACCEPTANCE_DECISION_IDS:
            raise ValueError(
                "The approval evidence does not match the exact authorized criterion set."
            )
        return found

    if REL1_013_APPROVAL_MARKER in text:
        authorized_section = text.split(REL1_013_APPROVAL_MARKER, 1)[1]
        authorized_section = authorized_section.split("## AUTORIZAÇÃO B —", 1)[0]
        required_phrases = (
            "Autorizo a avaliação formal individual de `REL1-013`",
            "esta mensagem constitui minha autorização explícita para registrar PASS de `REL1-013`",
        )
        if any(phrase not in authorized_section for phrase in required_phrases):
            raise ValueError("The REL1-013 approval does not explicitly authorize its PASS.")
        found = set(re.findall(r"\b(?:TX1|REL1)-\d{3}\b", authorized_section))
        if found != ADDITIONAL_ACCEPTANCE_DECISION_IDS:
            raise ValueError("The REL1-013 approval section has an unexpected criterion scope.")
        return found

    if REL1_018_APPROVAL_MARKER in text:
        authorized_section = text.split(REL1_018_APPROVAL_MARKER, 1)[1]
        authorized_section = authorized_section.split("### 2. RECUPERAR OS GATES", 1)[0]
        required_phrases = (
            "Autorizo a avaliação formal de `REL1-018`",
            "autorizo expressamente registrar PASS individual para REL1-018",
        )
        if any(phrase not in authorized_section for phrase in required_phrases):
            raise ValueError("The REL1-018 approval does not explicitly authorize its PASS.")
        found = set(re.findall(r"\b(?:TX1|REL1)-\d{3}\b", authorized_section))
        if found != REL1_018_ACCEPTANCE_DECISION_IDS:
            raise ValueError("The REL1-018 approval section has an unexpected criterion scope.")
        return found

    if INT1_002_APPROVAL_MARKER in text:
        approved_document = text.split(INT1_002_APPROVAL_MARKER, 1)[1]
        extension_section = approved_document.split("### 2. Extensão mínima", 1)[0]
        adjudication_sections = approved_document.split("### 4. Adjudicação de INT1-002", 1)
        if len(adjudication_sections) != 2:
            raise ValueError("The INT1-002 approval does not authorize its exact bounded scope.")
        adjudication_section = adjudication_sections[1].split("### 5. Preserve a Task139", 1)[0]
        extension_phrases = (
            "Esta aprovação é específica desse acceptance ID e da evidência da Task138.",
            "Não autoriza liberar outros critérios, remover verificações normativas ou "
            "registrar PASS automaticamente.",
            "APROVO a alteração mínima da fronteira de IDs permitidos no adjudicador existente "
            "para possibilitar a adjudicação individual de `INT1-002`.",
        )
        pass_phrase = (
            "Se todas as condições estiverem satisfeitas, autorizo registrar PASS individual "
            "para `INT1-002`, limitado ao perfil demonstrado."
        )
        if any(phrase not in extension_section for phrase in extension_phrases) or (
            pass_phrase not in adjudication_section
        ):
            raise ValueError("The INT1-002 approval does not authorize its exact bounded scope.")
        criterion_pattern = r"\b(?:TX1|REL1|INT1)-\d{3}\b"
        extension_ids = set(re.findall(criterion_pattern, extension_section))
        adjudication_ids = set(re.findall(criterion_pattern, adjudication_section))
        if (
            extension_ids != INT1_002_ACCEPTANCE_DECISION_IDS
            or adjudication_ids != INT1_002_ACCEPTANCE_DECISION_IDS
        ):
            raise ValueError("The INT1-002 approval section has an unexpected criterion scope.")
        return extension_ids

    if INT1_005_APPROVAL_MARKER in text:
        transcript_suffix = text[len(INT1_005_CHAT_TRANSCRIPT_PREFIX) :]
        if not text.startswith(INT1_005_CHAT_TRANSCRIPT_PREFIX) or not transcript_suffix.startswith(
            ("\n", "\r\n")
        ):
            raise ValueError(
                "The INT1-005 chat authorization must retain its transcription provenance."
            )
        approved_document = text.split(INT1_005_APPROVAL_MARKER, 1)[1]
        authorization_sections = approved_document.split("### 2. Autorização normativa", 1)
        if len(authorization_sections) != 2:
            raise ValueError("The INT1-005 approval does not authorize its exact bounded scope.")
        authorization_section = authorization_sections[1].split("### 3. Proteção do Control", 1)[0]
        extension_phrase = (
            "Se o adjudicador não reconhecer o ID, autorizo propor e implementar somente a "
            "extensão delimitada necessária para reconhecer `INT1-005`, preservando a exigência "
            "de autorização específica e todos os controles de integridade."
        )
        pass_phrase = (
            "Se todas as obrigações e condições normativas estiverem satisfeitas, autorizo "
            "expressamente registrar PASS individual para `INT1-005`, limitado ao comportamento "
            "demonstrado, pelo adjudicador oficial."
        )
        if (
            extension_phrase not in authorization_section
            or pass_phrase not in authorization_section
        ):
            raise ValueError("The INT1-005 approval does not authorize its exact bounded scope.")
        criterion_pattern = r"\b(?:TX1|REL1|INT1)-\d{3}\b"
        authorized_ids = set(re.findall(criterion_pattern, authorization_section))
        if authorized_ids != INT1_005_ACCEPTANCE_DECISION_IDS:
            raise ValueError("The INT1-005 approval section has an unexpected criterion scope.")
        return authorized_ids

    if INT1_004_APPROVAL_MARKER in text:
        approved_document = text.split(INT1_004_APPROVAL_MARKER, 1)[1]
        adjudication_sections = approved_document.split("### 2. Quatro decisões regionais", 1)
        if len(adjudication_sections) != 2:
            raise ValueError("The INT1-004 approval does not authorize its exact bounded scope.")
        adjudication_section = adjudication_sections[0]
        required_phrases = (
            "Autorizo a adjudicação individual de `INT1-004`, condicionada à satisfação integral "
            "de seu oráculo.",
            "Se as execuções nativas concluídas satisfizerem integralmente o oráculo de "
            "`INT1-004` e as condições normativas permitirem utilizar essa evidência, autorizo "
            "registrar **PASS individual**, limitado à Board e ao perfil Allegro 25.1 S010 "
            "demonstrados.",
            "Caso o ID não esteja habilitado, autorizo propor a extensão mínima e específica, "
            "com revisão e testes de segurança.",
        )
        if any(phrase not in adjudication_section for phrase in required_phrases):
            raise ValueError("The INT1-004 approval does not authorize its exact bounded scope.")
        criterion_pattern = r"\b(?:TX1|REL1|INT1)-\d{3}\b"
        authorized_ids = set(re.findall(criterion_pattern, adjudication_section))
        if authorized_ids != INT1_004_ACCEPTANCE_DECISION_IDS:
            raise ValueError("The INT1-004 approval section has an unexpected criterion scope.")
        return authorized_ids

    raise ValueError("The approval evidence is not a recognized criterion-specific authorization.")


def _decode_approval_text(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252")


def _approval_evidence_id(authorized_ids: set[str]) -> str:
    evidence_id = ACCEPTANCE_APPROVAL_IDS_BY_SCOPE.get(frozenset(authorized_ids))
    if evidence_id is None:
        raise ValueError("The approval evidence does not match an exact authorized criterion set.")
    return evidence_id


def _acceptance_evidence_snapshot(
    state: dict[str, Any], payload: dict[str, Any]
) -> list[dict[str, str]]:
    raw_evidence = payload.get("evidence")
    if not isinstance(raw_evidence, list) or not raw_evidence:
        raise ValueError("A decision must cite immutable evidence references.")
    evidence = state.get("evidence", {})
    snapshots: list[dict[str, str]] = []
    seen: set[str] = set()
    roles: set[str] = set()
    for item in raw_evidence:
        if not isinstance(item, dict):
            raise ValueError("Each acceptance evidence reference must be an object.")
        evidence_id = str(item.get("evidence_id", ""))
        role = str(item.get("role", ""))
        observation = str(item.get("observation", "")).strip()
        if not evidence_id or evidence_id in seen:
            raise ValueError("Acceptance evidence IDs must be present and unique.")
        seen.add(evidence_id)
        record = evidence.get(evidence_id)
        if not isinstance(record, dict):
            raise ValueError(f"Acceptance evidence is not registered: {evidence_id}.")
        path = Path(str(record.get("path", "")))
        expected_hash = str(record.get("sha256", ""))
        if not _ordinary_file(path) or len(expected_hash) != 64:
            raise ValueError(f"Acceptance evidence is missing or invalid: {evidence_id}.")
        if sha256_file(path) != expected_hash:
            raise ValueError(f"Acceptance evidence hash mismatch: {evidence_id}.")
        if role not in {"positive", "negative", "review", "bundle"} or not observation:
            raise ValueError(
                f"Acceptance evidence has an invalid role or observation: {evidence_id}."
            )
        if not record.get("revision_id") or not record.get("kind"):
            raise ValueError(f"Acceptance evidence lacks its revision or kind: {evidence_id}.")
        roles.add(role)
        snapshots.append(
            {
                "evidence_id": evidence_id,
                "path": str(path),
                "sha256": expected_hash,
                "revision_id": str(record["revision_id"]),
                "kind": str(record["kind"]),
                "role": role,
                "observation": observation,
            }
        )
    if not {"positive", "negative", "review"} <= roles:
        raise ValueError(
            "Acceptance needs positive, negative, and current-revision review evidence."
        )
    return snapshots


def _approval_record(
    state_path: Path, approval_file: Path, state: dict[str, Any]
) -> tuple[str, dict[str, Any], str]:
    if not _ordinary_file(approval_file):
        raise ValueError("User approval file is missing or linked.")
    approval_bytes = approval_file.read_bytes()
    approval_hash = hashlib.sha256(approval_bytes).hexdigest()
    approval_text = _decode_approval_text(approval_bytes)
    authorized_ids = _parse_approved_ids(approval_text)
    approval_evidence_id = _approval_evidence_id(authorized_ids)
    blob_dir = state_path.parent / "vault" / "sha256" / approval_hash[:2]
    blob_path = blob_dir / f"{approval_hash}.blob"
    record = {
        "binding_note": (
            "Literal excerpt transcribed from the user's 2026-11-03 chat authorization; not an "
            "original attachment. Exact scope parsed and checked by the official adjudication "
            "command."
            if authorized_ids == INT1_005_ACCEPTANCE_DECISION_IDS
            else "Original user authorization attachment; scope parsed and checked by "
            "the official adjudication command."
        ),
        "kind": "USER_AUTHORIZATION",
        "path": str(blob_path),
        "revision_id": f"user-authorization:{approval_hash}",
        "sha256": approval_hash,
        "supports_work_ids": [],
        "task_completion": "SUPPORT_ONLY",
        "authorized_criteria": sorted(authorized_ids),
        "authorized_verdicts": ["PASS"],
    }
    existing = state.get("evidence", {}).get(approval_evidence_id)
    if existing is not None and existing != record:
        raise ValueError("The registered user authorization evidence conflicts with this approval.")
    return approval_hash, record, approval_evidence_id


def _persist_approval_blob(state_path: Path, approval_file: Path, expected_hash: str) -> Path:
    approval_bytes = approval_file.read_bytes()
    if hashlib.sha256(approval_bytes).hexdigest() != expected_hash:
        raise ValueError("User approval source changed during the transition.")
    blob_dir = state_path.parent / "vault" / "sha256" / expected_hash[:2]
    for parent in (
        state_path.parent,
        state_path.parent / "vault",
        state_path.parent / "vault" / "sha256",
        blob_dir,
    ):
        is_junction = getattr(Path, "is_junction", lambda item: False)
        if parent.is_symlink() or is_junction(parent):
            raise ValueError("Refusing to store user approval through a linked Vault path.")
    blob_dir.mkdir(parents=True, exist_ok=True)
    blob_path = blob_dir / f"{expected_hash}.blob"
    if blob_path.exists():
        if not _ordinary_file(blob_path) or sha256_file(blob_path) != expected_hash:
            raise ValueError(
                "The content-addressed approval object already exists with wrong bytes."
            )
        return blob_path
    staged = blob_path.with_name(f".{blob_path.name}.{uuid4().hex}.tmp")
    try:
        with staged.open("xb") as stream:
            stream.write(approval_bytes)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(staged, blob_path)
    finally:
        staged.unlink(missing_ok=True)
    return blob_path


def _make_acceptance_event(
    state: dict[str, Any],
    payload: dict[str, Any],
    *,
    index: dict[str, Any],
    approval_record: dict[str, Any],
    approval_hash: str,
    before_hash: str,
    current_revision: str,
    current_head: str,
) -> dict[str, Any]:
    criterion_id = str(payload.get("criterion_id", ""))
    if not _is_adjudicable_acceptance_id(criterion_id, index):
        raise ValueError("This authorization does not permit a different acceptance ID.")
    if payload.get("verdict") not in ACCEPTANCE_DECISION_STATUSES:
        raise ValueError(
            "This authorization permits PASS only after the criterion oracle is satisfied."
        )
    row, matrix_hash, amendment_hash = _load_acceptance_row(index, criterion_id)
    if row.get("initial_status") != "NOT_RUN":
        raise ValueError(
            "Only an original NOT_RUN acceptance can be adjudicated by this transition."
        )
    if str(payload.get("contract_id", "")) != "PlainEDA SPEC V1 AUDITADO 2026-10-26":
        raise ValueError("The decision must name the exact audited V1 contract edition.")
    if payload.get("contract_sha256") != state["authority"]["product_spec_sha256"]:
        raise ValueError(
            "The decision contract fingerprint does not match the adopted Product SPEC."
        )
    if payload.get("matrix_sha256") != matrix_hash:
        raise ValueError(
            "The decision matrix fingerprint does not match the adopted acceptance matrix."
        )
    if payload.get("normative_amendment_sha256") != amendment_hash:
        raise ValueError("The decision does not bind the effective normative amendment.")
    if payload.get("acceptance") != row.get("acceptance") or payload.get("oracle") != row.get(
        "oracle"
    ):
        raise ValueError("The decision obligation or oracle differs from the normative matrix row.")
    if payload.get("profile") != "Allegro 25.1 S010":
        raise ValueError("The approved scope is limited to Allegro 25.1 S010.")
    if payload.get("product_head") != current_head:
        raise ValueError("The decision Product HEAD is incompatible with the current checkout.")
    if payload.get("product_revision_id") != current_revision:
        raise ValueError(
            "The decision Product revision fingerprint is incompatible with the current checkout."
        )
    if not product_worktree_clean():
        raise ValueError(
            "Product worktree must be clean so the decision binds a committed revision."
        )
    if payload.get("applicability", {}).get("current_product_head") != current_head:
        raise ValueError("The applicability review is not bound to current Product HEAD.")
    changed_paths = payload.get("applicability", {}).get("paths_reviewed")
    if (
        not isinstance(changed_paths, list)
        or not changed_paths
        or any(
            not isinstance(item, dict) or not item.get("path") or not item.get("sha256")
            for item in changed_paths
        )
    ):
        raise ValueError(
            "The current-revision applicability review must list affected Product paths."
        )
    for item in changed_paths:
        path_text = str(item["path"])
        path = (ROOT / path_text).resolve()
        if not _ordinary_file(path) or not re.fullmatch(r"[0-9a-f]{64}", str(item["sha256"])):
            raise ValueError(f"Applicability path is missing or invalid: {path_text}.")
        if sha256_file(path) != item["sha256"]:
            raise ValueError(f"Applicability path changed after review: {path_text}.")
    scope = str(payload.get("scope", "")).strip()
    limitations = str(payload.get("limitations", "")).strip()
    reason = str(payload.get("reason", "")).strip()
    if not scope or not limitations or not reason:
        raise ValueError("Scope, limitations, and adjudication reason are required.")
    if (
        approval_record.get("sha256") != approval_hash
        or criterion_id not in approval_record["authorized_criteria"]
    ):
        raise ValueError("The user authorization evidence does not cover this criterion.")
    evidence = _acceptance_evidence_snapshot(state, payload)
    evidence_revisions = {item["revision_id"] for item in evidence}
    basis_revisions = payload.get("applicability", {}).get("evidence_revision_ids")
    if not isinstance(basis_revisions, list) or not set(basis_revisions) <= evidence_revisions:
        raise ValueError(
            "The applicability review must cite evidence revisions recorded in the evidence set."
        )
    prior_events = state.get("acceptance_decisions", [])
    sequence = len(prior_events) + 1
    previous_digest = str(prior_events[-1].get("decision_sha256", "")) if prior_events else "0" * 64
    event_core = {
        "sequence": sequence,
        "criterion_id": criterion_id,
        "contract_id": "PlainEDA SPEC V1 AUDITADO 2026-10-26",
        "contract_sha256": state["authority"]["product_spec_sha256"],
        "matrix_sha256": matrix_hash,
        "normative_amendment_sha256": amendment_hash,
        "acceptance": row["acceptance"],
        "oracle": row["oracle"],
        "previous_status": "NOT_RUN",
        "verdict": "PASS",
        "scope": scope,
        "profile": "Allegro 25.1 S010",
        "product_revision": {
            "head": current_head,
            "revision_id": current_revision,
        },
        "product_worktree_clean": True,
        "applicability": payload["applicability"],
        "evidence": evidence,
        "oracle_results": payload.get("oracle_results"),
        "limitations": limitations,
        "reason": reason,
        "approval_evidence_id": _approval_evidence_id(
            set(approval_record.get("authorized_criteria", []))
        ),
        "approval_sha256": approval_hash,
        "state_sha256_before": before_hash,
        "previous_decision_sha256": previous_digest,
        "decided_at": datetime.now(UTC).isoformat(),
    }
    results = event_core["oracle_results"]
    if not isinstance(results, dict) or not all(
        isinstance(results.get(key), str) and results[key].strip()
        for key in ("positive", "negative")
    ):
        raise ValueError("Positive and applicable negative oracle results are both required.")
    event_core["decision_id"] = _decision_identity(event_core)
    event_core["decision_sha256"] = _digest_json(event_core)
    return event_core


def _validate_acceptance_decisions(
    state: dict[str, Any],
    *,
    index: dict[str, Any],
    current_revision: str,
    current_head: str,
    product_root: Path,
) -> list[str]:
    errors: list[str] = []
    decisions = state.get("acceptance_decisions", [])
    if not isinstance(decisions, list):
        return ["Acceptance decisions must be an append-only list."]
    if state.get("acceptance_statuses_changed") is not bool(decisions):
        errors.append("Acceptance change guard does not match adjudication history.")
    seen_ids: set[str] = set()
    seen_criteria: set[str] = set()
    prior_digest = "0" * 64
    new_passes = 0
    evidence_registry = state.get("evidence", {})
    for sequence, event in enumerate(decisions, start=1):
        if not isinstance(event, dict):
            errors.append("Every acceptance decision must be an object.")
            continue
        decision_id = str(event.get("decision_id", ""))
        criterion_id = str(event.get("criterion_id", ""))
        if not decision_id or decision_id in seen_ids:
            errors.append("Acceptance decision IDs must be present and unique.")
        seen_ids.add(decision_id)
        if decision_id != _decision_identity(event):
            errors.append(f"Acceptance decision identity hash mismatch: {decision_id}.")
        if not _is_adjudicable_acceptance_id(criterion_id, index) or criterion_id in seen_criteria:
            errors.append(f"Acceptance decision is unauthorized or duplicated: {criterion_id}.")
        seen_criteria.add(criterion_id)
        if (
            event.get("sequence") != sequence
            or event.get("previous_decision_sha256") != prior_digest
        ):
            errors.append(f"Acceptance decision chain is invalid at sequence {sequence}.")
        event_without_hash = {
            key: value for key, value in event.items() if key != "decision_sha256"
        }
        expected_event_hash = _digest_json(event_without_hash)
        if event.get("decision_sha256") != expected_event_hash:
            errors.append(f"Acceptance decision integrity hash mismatch: {decision_id}.")
        prior_digest = str(event.get("decision_sha256", ""))
        try:
            row, matrix_hash, amendment_hash = _load_acceptance_row(index, criterion_id)
        except (OSError, ValueError, csv.Error) as exc:
            errors.append(f"Acceptance authority row invalid for {criterion_id}: {exc}")
            continue
        if (
            event.get("contract_id") != "PlainEDA SPEC V1 AUDITADO 2026-10-26"
            or event.get("contract_sha256") != state.get("authority", {}).get("product_spec_sha256")
            or event.get("matrix_sha256") != matrix_hash
            or event.get("normative_amendment_sha256") != amendment_hash
            or event.get("acceptance") != row.get("acceptance")
            or event.get("oracle") != row.get("oracle")
        ):
            errors.append(f"Acceptance decision does not match its normative row: {criterion_id}.")
        if row.get("initial_status") != "NOT_RUN":
            errors.append(
                "Acceptance decision does not start from the matrix's NOT_RUN state: "
                f"{criterion_id}."
            )
        if event.get("previous_status") != "NOT_RUN" or event.get("verdict") != "PASS":
            errors.append(f"Unauthorized acceptance status transition for {criterion_id}.")
        if event.get("profile") != "Allegro 25.1 S010":
            errors.append(f"Unsupported profile in acceptance decision: {criterion_id}.")
        if event.get("product_worktree_clean") is not True:
            errors.append(f"Product revision was not proven clean when accepted: {criterion_id}.")
        revision = event.get("product_revision")
        if (
            not isinstance(revision, dict)
            or not revision.get("head")
            or not revision.get("revision_id")
        ):
            errors.append(f"Product revision binding is missing for {criterion_id}.")
        elif not isinstance(event.get("applicability"), dict) or (
            event["applicability"].get("current_product_head") != revision.get("head")
            or event["applicability"].get("current_revision_id") != revision.get("revision_id")
        ):
            errors.append(
                "Applicability review is not bound to the accepted Product revision: "
                f"{criterion_id}."
            )
        new_passes += 1
        approval_id = str(event.get("approval_evidence_id", ""))
        approval = evidence_registry.get(approval_id)
        if (
            approval_id not in ACCEPTANCE_APPROVAL_IDS_BY_SCOPE.values()
            or not isinstance(approval, dict)
            or approval.get("kind") != "USER_AUTHORIZATION"
            or approval.get("sha256") != event.get("approval_sha256")
            or criterion_id not in approval.get("authorized_criteria", [])
            or approval_id
            != ACCEPTANCE_APPROVAL_IDS_BY_SCOPE.get(
                frozenset(approval.get("authorized_criteria", []))
            )
            or "PASS" not in approval.get("authorized_verdicts", [])
        ):
            errors.append(f"User authorization does not cover {criterion_id}.")
        elif not _ordinary_file(Path(str(approval.get("path", "")))) or sha256_file(
            Path(str(approval["path"]))
        ) != approval.get("sha256"):
            errors.append(f"User authorization evidence is missing or changed for {criterion_id}.")
        else:
            try:
                approval_text = _decode_approval_text(Path(str(approval["path"])).read_bytes())
                authorized_ids = _parse_approved_ids(approval_text)
                if (
                    authorized_ids != set(approval.get("authorized_criteria", []))
                    or _approval_evidence_id(authorized_ids) != approval_id
                ):
                    errors.append(
                        "Registered approval scope differs from its preserved source text."
                    )
            except (OSError, UnicodeError, ValueError) as exc:
                errors.append(f"User approval source cannot be verified: {exc}")
        evidence_items = event.get("evidence")
        role_set: set[str] = set()
        if not isinstance(evidence_items, list) or not evidence_items:
            errors.append(f"Acceptance evidence is missing for {criterion_id}.")
        else:
            for item in evidence_items:
                if not isinstance(item, dict):
                    errors.append(f"Malformed evidence reference for {criterion_id}.")
                    continue
                evidence_id = str(item.get("evidence_id", ""))
                registered = evidence_registry.get(evidence_id)
                if not isinstance(registered, dict):
                    errors.append(f"Unregistered evidence {evidence_id} for {criterion_id}.")
                    continue
                evidence_path = Path(str(item.get("path", "")))
                if (
                    item.get("path") != registered.get("path")
                    or item.get("sha256") != registered.get("sha256")
                    or item.get("revision_id") != registered.get("revision_id")
                    or item.get("kind") != registered.get("kind")
                    or not _ordinary_file(evidence_path)
                    or sha256_file(evidence_path) != item.get("sha256")
                ):
                    errors.append(
                        f"Evidence reference is missing, changed, or rebound: {evidence_id}."
                    )
                if item.get("role") not in {"positive", "negative", "review", "bundle"}:
                    errors.append(f"Invalid evidence role for {criterion_id}: {evidence_id}.")
                role_set.add(str(item.get("role", "")))
                if not isinstance(item.get("observation"), str) or not item["observation"].strip():
                    errors.append(
                        f"Evidence observation is missing for {criterion_id}: {evidence_id}."
                    )
        if not {"positive", "negative", "review"} <= role_set:
            errors.append(
                f"Positive, negative, and revision-review evidence are required for {criterion_id}."
            )
        if not isinstance(event.get("limitations"), str) or not event["limitations"].strip():
            errors.append(f"Scope limitations are required for {criterion_id}.")
        if not isinstance(event.get("reason"), str) or not event["reason"].strip():
            errors.append(f"Adjudication reason is required for {criterion_id}.")
        applicability = event.get("applicability")
        if not isinstance(applicability, dict):
            errors.append(f"Product applicability review is missing for {criterion_id}.")
        else:
            reviewed_paths = applicability.get("paths_reviewed")
            if not isinstance(reviewed_paths, list) or not reviewed_paths:
                errors.append(f"Product paths are not recorded for {criterion_id}.")
            else:
                for item in reviewed_paths:
                    if (
                        not isinstance(item, dict)
                        or not isinstance(item.get("path"), str)
                        or not item["path"].strip()
                        or not re.fullmatch(r"[0-9a-f]{64}", str(item.get("sha256", "")))
                    ):
                        errors.append(f"Malformed current Product path review for {criterion_id}.")
                        break
        if event.get("state_sha256_before") is None or not re.fullmatch(
            r"[0-9a-f]{64}", str(event.get("state_sha256_before", ""))
        ):
            errors.append(f"Prior state fingerprint is missing for {criterion_id}.")
    errors.extend(
        _validate_acceptance_applicability_reviews(
            state, current_head=current_head, product_root=product_root
        )
    )
    snapshot = state.get("acceptance_snapshot")
    if not isinstance(snapshot, dict):
        errors.append("Acceptance summary snapshot is missing or malformed.")
    else:
        if snapshot.get("new_product_passes") != new_passes:
            errors.append("Acceptance summary count does not match individual decisions.")
        snapshot_head = snapshot.get("assessed_product_head")
        snapshot_qualified = acceptance_qualified_count(
            decisions,
            str(snapshot_head),
            product_root,
            applicability_reviews=state.get("acceptance_applicability_reviews", []),
        )
        if snapshot.get("current_revision_qualified") != snapshot_qualified:
            errors.append("Current-revision qualified count does not match individual decisions.")
        if snapshot.get("release_state") != "RELEASE_HOLD":
            errors.append("Acceptance adjudication must preserve RELEASE_HOLD.")
    return errors


def _validate_acceptance_applicability_reviews(
    state: dict[str, Any], *, current_head: str, product_root: Path
) -> list[str]:
    """Validate the append-only applicability chain and its source objects."""
    errors: list[str] = []
    raw_reviews = state.get("acceptance_applicability_reviews", [])
    if not isinstance(raw_reviews, list):
        return ["Acceptance applicability reviews must be an append-only list."]
    decisions = state.get("acceptance_decisions", [])
    by_id = {str(item.get("decision_id", "")): item for item in decisions if isinstance(item, dict)}
    evidence_registry = state.get("evidence", {})
    seen_review_ids: set[str] = set()
    seen_pairs: set[tuple[str, str]] = set()
    prior_digest = "0" * 64
    latest_by_decision: dict[str, dict[str, Any]] = {}
    for sequence, event in enumerate(raw_reviews, start=1):
        if not isinstance(event, dict):
            errors.append("Every applicability review must be an object.")
            continue
        review_id = str(event.get("review_id", ""))
        decision_id = str(event.get("decision_id", ""))
        decision = by_id.get(decision_id)
        review_head = (
            str(event.get("product_revision", {}).get("head", ""))
            if isinstance(event.get("product_revision"), dict)
            else ""
        )
        if (
            not review_id
            or review_id in seen_review_ids
            or review_id != _applicability_review_identity(event)
        ):
            errors.append(
                f"Applicability review identity is missing, duplicated, or invalid: {review_id}."
            )
        seen_review_ids.add(review_id)
        pair = (decision_id, review_head)
        if pair in seen_pairs:
            errors.append(
                f"Conflicting applicability reviews exist for {decision_id} at {review_head}."
            )
        seen_pairs.add(pair)
        if event.get("sequence") != sequence or event.get("previous_review_sha256") != prior_digest:
            errors.append(f"Applicability review chain is invalid at sequence {sequence}.")
        event_without_hash = {key: value for key, value in event.items() if key != "review_sha256"}
        expected_hash = _digest_json(event_without_hash)
        if event.get("review_sha256") != expected_hash:
            errors.append(f"Applicability review integrity hash mismatch: {review_id}.")
        prior_digest = str(event.get("review_sha256", ""))
        if not isinstance(decision, dict):
            errors.append(f"Applicability review refers to an absent decision: {decision_id}.")
            continue
        criterion_id = str(decision.get("criterion_id", ""))
        accepted_revision = decision.get("product_revision")
        review_revision = event.get("product_revision")
        if criterion_id not in APPLICABILITY_REVALIDATION_CRITERIA:
            errors.append(
                f"Applicability revalidation is outside its authorized scope: {criterion_id}."
            )
        if (
            event.get("decision_sha256") != decision.get("decision_sha256")
            or event.get("criterion_id") != criterion_id
            or event.get("original_product_revision") != accepted_revision
            or not isinstance(accepted_revision, dict)
            or not isinstance(review_revision, dict)
            or not re.fullmatch(r"[0-9a-f]{40,64}", str(review_revision.get("head", "")))
            or not isinstance(review_revision.get("revision_id"), str)
            or not review_revision.get("revision_id")
            or event.get("oracle") != decision.get("oracle")
            or event.get("result") not in APPLICABILITY_REVIEW_RESULTS
        ):
            errors.append(
                "Applicability review is not immutably bound to its original decision: "
                f"{review_id}."
            )
            continue
        base_head = str(accepted_revision.get("head", ""))
        if not _product_commit_is_ancestor(base_head, str(review_revision["head"]), product_root):
            errors.append(f"Applicability review Product history is divergent: {review_id}.")
            continue
        prior_for_decision = latest_by_decision.get(decision_id)
        expected_supersedes = prior_for_decision.get("review_id") if prior_for_decision else None
        if event.get("supersedes_review_id") != expected_supersedes:
            errors.append(f"Applicability review does not name the previous review: {review_id}.")
        if prior_for_decision is not None:
            prior_head = str(prior_for_decision.get("product_revision", {}).get("head", ""))
            if not _product_commit_is_ancestor(
                prior_head, str(review_revision["head"]), product_root
            ):
                errors.append(f"Applicability review sequence diverges for {decision_id}.")
        latest_by_decision[decision_id] = event

        authorization_evidence_id = str(
            event.get("authorization", {}).get("evidence_id", "")
            if isinstance(event.get("authorization"), dict)
            else ""
        )
        try:
            authorization, _ = _validate_applicability_authorization(
                state,
                criterion_id,
                authorization_evidence_id=authorization_evidence_id,
            )
        except (OSError, ValueError) as exc:
            errors.append(f"Applicability review authorization is invalid: {exc}")
        else:
            expected_authorization = {
                "evidence_id": authorization_evidence_id,
                "sha256": authorization.get("sha256"),
                "authorized_action": "REVALIDATE_APPLICABILITY",
                "authorized_verdicts": [],
            }
            if event.get("authorization") != expected_authorization:
                errors.append(
                    f"Applicability review authorization binding is invalid: {review_id}."
                )

        diff = event.get("diff")
        if not isinstance(diff, dict):
            errors.append(f"Applicability review lacks a complete diff reference: {review_id}.")
            continue
        try:
            actual_diff, actual_changes = _product_diff_snapshot(
                base_head, str(review_revision["head"]), product_root
            )
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            errors.append(f"Applicability review diff cannot be reconstructed: {exc}")
            continue
        diff_record = evidence_registry.get(str(diff.get("evidence_id", "")))
        if (
            diff.get("base_head") != base_head
            or diff.get("review_head") != review_revision.get("head")
            or diff.get("changed_paths") != actual_changes
            or not isinstance(diff_record, dict)
            or diff.get("path") != diff_record.get("path")
            or diff.get("sha256") != diff_record.get("sha256")
            or hashlib.sha256(actual_diff).hexdigest() != diff.get("sha256")
            or not _ordinary_file(Path(str(diff.get("path", ""))))
            or Path(str(diff.get("path", ""))).read_bytes() != actual_diff
        ):
            errors.append(
                "Applicability review diff is missing, altered, or incompletely covered: "
                f"{review_id}."
            )
        changed = event.get("reviewed_changes")
        changed_paths_in_event = (
            [item.get("path") for item in changed if isinstance(item, dict)]
            if isinstance(changed, list)
            else []
        )
        if not isinstance(changed, list) or changed_paths_in_event != [
            item["path"] for item in actual_changes
        ]:
            errors.append(f"Applicability review does not cover every changed path: {review_id}.")
        else:
            allowed_for_result = {"ORACLE_EQUIVALENT", "OUTSIDE_ORACLE"}
            classifications: set[str] = set()
            for derived, reviewed in zip(actual_changes, changed, strict=True):
                if any(
                    reviewed.get(key) != derived.get(key)
                    for key in ("path", "change_type", "base_sha256", "review_sha256")
                ):
                    errors.append(f"Applicability review path hashes differ from Git: {review_id}.")
                classification = reviewed.get("assessment")
                classifications.add(str(classification))
                if classification not in APPLICABILITY_CHANGE_ASSESSMENTS:
                    errors.append(
                        f"Applicability review has an unknown change assessment: {review_id}."
                    )
                if (
                    not isinstance(reviewed.get("symbols"), list)
                    or not reviewed["symbols"]
                    or any(
                        not isinstance(symbol, str) or not symbol.strip()
                        for symbol in reviewed["symbols"]
                    )
                    or not isinstance(reviewed.get("finding"), str)
                    or not reviewed["finding"].strip()
                    or not isinstance(reviewed.get("oracle_impact"), str)
                    or not reviewed["oracle_impact"].strip()
                ):
                    errors.append(f"Applicability review lacks symbol-level findings: {review_id}.")
            if event.get("result") == "APPLICABLE" and not classifications <= allowed_for_result:
                errors.append(
                    f"An unresolved or changed oracle cannot be marked applicable: {review_id}."
                )
            if event.get("result") == "NOT_APPLICABLE" and not classifications & {
                "ORACLE_CHANGED",
                "UNRESOLVED",
            }:
                errors.append(
                    f"A not-applicable result requires a changed or unresolved oracle: {review_id}."
                )

        review_event = cast(dict[str, Any], event)
        dependency_rows_value = review_event.get("dependencies")
        if not isinstance(dependency_rows_value, list):
            errors.append(f"Applicability review dependency inventory is malformed: {review_id}.")
            dependency_rows: list[Any] = []
        else:
            dependency_rows = cast(list[Any], dependency_rows_value)
        dependency_hash_pairs: list[tuple[str, str]] = []
        for dependency in dependency_rows:
            if not isinstance(dependency, dict):
                continue
            dependency_record = cast(dict[str, Any], dependency)
            path = dependency_record.get("path")
            if isinstance(path, str) and _safe_product_relative_path(path):
                dependency_hash_pairs.append((base_head, path))
                if isinstance(dependency_record.get("sha256"), str):
                    dependency_hash_pairs.append((review_head, path))
        review_input_for_hashes: Any = review_event.get("review_input")
        if isinstance(review_input_for_hashes, dict):
            review_input_for_hashes = cast(dict[str, Any], review_input_for_hashes)
            source_dependencies_value = review_input_for_hashes.get("dependencies")
            if isinstance(source_dependencies_value, list):
                source_dependencies = cast(list[Any], source_dependencies_value)
                for dependency in source_dependencies:
                    if isinstance(dependency, dict):
                        dependency_record = cast(dict[str, Any], dependency)
                    else:
                        continue
                    dependency_path = dependency_record.get("path")
                    if isinstance(dependency_path, str) and _safe_product_relative_path(
                        dependency_path
                    ):
                        path = dependency_record["path"]
                        dependency_hash_pairs.extend(((base_head, path), (review_head, path)))
        dependency_hashes = _product_blob_sha256_many(dependency_hash_pairs, product_root)
        dependency_paths: set[str] = set()
        for dependency in dependency_rows:
            if not isinstance(dependency, dict):
                errors.append(f"Applicability review contains a malformed dependency: {review_id}.")
                continue
            path = dependency.get("path")
            digest = dependency.get("sha256")
            base_digest = (
                dependency_hashes.get((base_head, path))
                if isinstance(path, str) and _safe_product_relative_path(path)
                else None
            )
            changed_paths = {item["path"] for item in actual_changes}
            expected_assessment = (
                "AFFECTED_AND_COVERED"
                if isinstance(path, str) and path in changed_paths
                else "UNCHANGED"
            )
            if (
                not isinstance(path, str)
                or not _safe_product_relative_path(path)
                or path in dependency_paths
                or not isinstance(digest, str)
                or dependency_hashes.get((review_head, path)) != digest
                or not isinstance(dependency.get("symbols"), list)
                or not dependency["symbols"]
                or not isinstance(dependency.get("purpose"), str)
                or not dependency["purpose"].strip()
                or not isinstance(dependency.get("oracle_impact"), str)
                or not dependency["oracle_impact"].strip()
                or dependency.get("base_sha256") != base_digest
                or dependency.get("assessment") != expected_assessment
                or (expected_assessment == "UNCHANGED" and base_digest != digest)
            ):
                errors.append(
                    "Applicability review dependency is missing, changed, or incomplete: "
                    f"{review_id}."
                )
                continue
            dependency_paths.add(path)
        review_input_for_watch = event.get("review_input")
        watch_policy = (
            str(review_input_for_watch.get("future_watch_policy", "full-diff-v1"))
            if isinstance(review_input_for_watch, dict)
            else "full-diff-v1"
        )
        try:
            expected_watch = _applicability_watch_map(
                changed,
                dependency_rows,
                watch_policy,
            )
        except ValueError as exc:
            errors.append(f"Applicability review future-watch policy is invalid: {exc}")
            expected_watch = {}
        expected_watch_rows = [
            {"path": path, "sha256": digest} for path, digest in sorted(expected_watch.items())
        ]
        if event.get("watch_paths") != expected_watch_rows:
            errors.append(f"Applicability review future-watch set is incomplete: {review_id}.")
        if not isinstance(event.get("summary"), str) or not event["summary"].strip():
            errors.append(f"Applicability review summary is missing: {review_id}.")
        if not isinstance(event.get("oracle_impact"), str) or not event["oracle_impact"].strip():
            errors.append(f"Applicability review oracle impact is missing: {review_id}.")
        if (
            not isinstance(event.get("dependency_analysis"), str)
            or not event["dependency_analysis"].strip()
        ):
            errors.append(f"Applicability review dependency analysis is missing: {review_id}.")

        review_record = event.get("review_record")
        if not isinstance(review_record, dict):
            errors.append(f"Applicability review source record is missing: {review_id}.")
        else:
            registered = evidence_registry.get(str(review_record.get("evidence_id", "")))
            path = Path(str(review_record.get("path", "")))
            try:
                source_payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError):
                source_payload = None
            if (
                not isinstance(registered, dict)
                or review_record.get("path") != registered.get("path")
                or review_record.get("sha256") != registered.get("sha256")
                or not _ordinary_file(path)
                or sha256_file(path) != review_record.get("sha256")
                or source_payload != event.get("review_input")
            ):
                errors.append(
                    f"Applicability review source record is missing or altered: {review_id}."
                )
        evidence_items = event.get("evidence")
        review_input = event.get("review_input")
        if not isinstance(review_input, dict):
            errors.append(f"Applicability review source payload is malformed: {review_id}.")
            review_input = {}
        if (
            event.get("result") != review_input.get("result")
            or event.get("summary") != str(review_input.get("summary", "")).strip()
            or event.get("oracle_impact") != str(review_input.get("oracle_impact", "")).strip()
            or event.get("dependency_analysis")
            != str(review_input.get("dependency_analysis", "")).strip()
            or event.get("reviewer") != str(review_input.get("reviewer", "Codex Task137"))
            or review_input.get("authorization_evidence_id") != authorization_evidence_id
        ):
            errors.append(
                "Applicability review summary or authorization differs from its source: "
                f"{review_id}."
            )
        if not isinstance(evidence_items, list) or not evidence_items:
            errors.append(f"Applicability review evidence is missing: {review_id}.")
        else:
            evidence_ids: set[str] = set()
            for item in evidence_items:
                if not isinstance(item, dict):
                    errors.append(
                        f"Applicability review evidence reference is malformed: {review_id}."
                    )
                    continue
                evidence_id = str(item.get("evidence_id", ""))
                registered = evidence_registry.get(evidence_id)
                path = Path(str(item.get("path", "")))
                if (
                    evidence_id in evidence_ids
                    or not isinstance(registered, dict)
                    or any(
                        item.get(key) != registered.get(key)
                        for key in ("path", "sha256", "revision_id", "kind")
                    )
                    or not _ordinary_file(path)
                    or sha256_file(path) != item.get("sha256")
                ):
                    errors.append(
                        f"Applicability review evidence is missing or altered: {evidence_id}."
                    )
                evidence_ids.add(evidence_id)
            original_ids = {
                str(item.get("evidence_id", ""))
                for item in decision.get("evidence", [])
                if isinstance(item, dict)
            }
            if not original_ids <= evidence_ids:
                errors.append(
                    f"Applicability review dropped original evidence references: {review_id}."
                )
            current_ids = {
                str(item.get("evidence_id", ""))
                for item in review_input.get("evidence", [])
                if isinstance(item, dict)
            }
            expected_ids = (
                original_ids
                | current_ids
                | {
                    str(diff.get("evidence_id", "")),
                    str(review_record.get("evidence_id", ""))
                    if isinstance(review_record, dict)
                    else "",
                }
            )
            if evidence_ids != expected_ids:
                errors.append(
                    f"Applicability review evidence set differs from its source: {review_id}."
                )
        if event.get("state_sha256_before") is None or not re.fullmatch(
            r"[0-9a-f]{64}", str(event.get("state_sha256_before", ""))
        ):
            errors.append(
                f"Applicability review lacks its pre-write state fingerprint: {review_id}."
            )
        expected_reused = [
            {
                key: value
                for key, value in item.items()
                if key
                in {
                    "evidence_id",
                    "path",
                    "sha256",
                    "revision_id",
                    "kind",
                    "role",
                    "observation",
                }
            }
            for item in decision.get("evidence", [])
            if isinstance(item, dict)
        ]
        if event.get("reused_evidence") != expected_reused:
            errors.append(
                f"Applicability review altered or omitted reused historical evidence: {review_id}."
            )
        if event.get("reviewed_changes") and isinstance(review_input.get("reviewed_changes"), list):
            submitted_by_path = {
                item.get("path"): item
                for item in review_input["reviewed_changes"]
                if isinstance(item, dict)
            }
            expected_reviewed_changes = []
            for derived in actual_changes:
                submitted = submitted_by_path.get(derived["path"], {})
                expected_reviewed_changes.append(
                    {
                        **derived,
                        "assessment": submitted.get("assessment"),
                        "symbols": [str(item).strip() for item in submitted.get("symbols", [])]
                        if isinstance(submitted.get("symbols"), list)
                        else [],
                        "finding": str(submitted.get("finding", "")).strip(),
                        "oracle_impact": str(submitted.get("oracle_impact", "")).strip(),
                    }
                )
            if event.get("reviewed_changes") != expected_reviewed_changes:
                errors.append(
                    f"Applicability changed-path review differs from its source input: {review_id}."
                )
        if isinstance(review_input.get("dependencies"), list):
            submitted_dependencies = {
                item.get("path"): item
                for item in review_input["dependencies"]
                if isinstance(item, dict)
            }
            expected_dependencies = []
            for path, submitted in sorted(submitted_dependencies.items()):
                if not isinstance(path, str):
                    continue
                expected_dependencies.append(
                    {
                        "path": path,
                        "base_sha256": dependency_hashes.get((base_head, path)),
                        "sha256": dependency_hashes.get((review_head, path)),
                        "symbols": [str(item).strip() for item in submitted.get("symbols", [])]
                        if isinstance(submitted.get("symbols"), list)
                        else [],
                        "purpose": str(submitted.get("purpose", "")).strip(),
                        "assessment": submitted.get("assessment"),
                        "oracle_impact": str(submitted.get("oracle_impact", "")).strip(),
                    }
                )
            if event.get("dependencies") != expected_dependencies:
                errors.append(
                    f"Applicability dependency review differs from its source input: {review_id}."
                )

    return errors


def _make_applicability_review_event(
    state: dict[str, Any],
    payload: dict[str, Any],
    *,
    review_file_bytes: bytes,
    state_path: Path,
    before_hash: str,
    current_head: str,
    current_revision: str,
) -> tuple[dict[str, Any], bytes, bytes, dict[str, dict[str, Any]]]:
    required = {
        "decision_id",
        "result",
        "summary",
        "oracle_impact",
        "dependency_analysis",
        "reviewed_changes",
        "dependencies",
        "evidence",
        "authorization_evidence_id",
    }
    optional = {"reviewer", "future_watch_policy"}
    if set(payload) - (required | optional) or not required <= set(payload):
        raise ValueError("Review input has missing or unsupported fields.")
    watch_policy = str(payload.get("future_watch_policy", "full-diff-v1"))
    if watch_policy not in APPLICABILITY_WATCH_POLICIES:
        raise ValueError("Review input has an unsupported future-watch policy.")
    decision_id = str(payload.get("decision_id", ""))
    decision = next(
        (
            item
            for item in state.get("acceptance_decisions", [])
            if isinstance(item, dict) and item.get("decision_id") == decision_id
        ),
        None,
    )
    if not isinstance(decision, dict) or decision.get("verdict") != "PASS":
        raise ValueError("Applicability revalidation requires an existing immutable PASS decision.")
    criterion_id = str(decision.get("criterion_id", ""))
    if criterion_id not in APPLICABILITY_REVALIDATION_CRITERIA:
        raise ValueError(
            "The authorization does not permit applicability review of this criterion."
        )
    authorization_evidence_id = str(payload.get("authorization_evidence_id", ""))
    authorization_scope = APPLICABILITY_REVALIDATION_AUTHORIZATIONS.get(authorization_evidence_id)
    if not isinstance(authorization_scope, dict):
        raise ValueError("Review input does not cite an explicitly registered authorization.")
    authorization, _ = _validate_applicability_authorization(
        state,
        criterion_id,
        authorization_evidence_id=authorization_evidence_id,
    )
    accepted = decision.get("product_revision")
    if not isinstance(accepted, dict):
        raise ValueError("Original acceptance has no Product revision binding.")
    base_head = str(accepted.get("head", ""))
    diff_bytes, derived_changes = _product_diff_snapshot(base_head, current_head, ROOT)
    if not isinstance(payload.get("summary"), str) or not payload["summary"].strip():
        raise ValueError("A concise applicability review summary is required.")
    if not isinstance(payload.get("oracle_impact"), str) or not payload["oracle_impact"].strip():
        raise ValueError("The criterion oracle impact must be explicitly analyzed.")
    if (
        not isinstance(payload.get("dependency_analysis"), str)
        or not payload["dependency_analysis"].strip()
    ):
        raise ValueError("The dependency review must explicitly state its coverage and limits.")
    result = str(payload.get("result", ""))
    if result not in APPLICABILITY_REVIEW_RESULTS:
        raise ValueError(
            "Applicability result must be APPLICABLE or NOT_APPLICABLE; PASS is forbidden."
        )

    raw_changes = payload.get("reviewed_changes")
    if not isinstance(raw_changes, list):
        raise ValueError("Every changed Product path must have an explicit review entry.")
    by_path: dict[str, dict[str, Any]] = {}
    for item in raw_changes:
        if not isinstance(item, dict):
            raise ValueError("Each changed-path review must be an object.")
        path = item.get("path")
        if not isinstance(path, str) or path in by_path:
            raise ValueError("Changed-path reviews must use unique exact Product paths.")
        if item.get("assessment") not in APPLICABILITY_CHANGE_ASSESSMENTS:
            raise ValueError(f"Unknown change assessment for {path}.")
        symbols = item.get("symbols")
        if (
            not isinstance(symbols, list)
            or not symbols
            or any(not isinstance(symbol, str) or not symbol.strip() for symbol in symbols)
        ):
            raise ValueError(f"Changed path {path} must name the symbols or constructs examined.")
        for field in ("finding", "oracle_impact"):
            if not isinstance(item.get(field), str) or not item[field].strip():
                raise ValueError(f"Changed path {path} is missing {field}.")
        by_path[path] = item
    derived_paths = {item["path"] for item in derived_changes}
    if set(by_path) != derived_paths:
        missing = sorted(derived_paths - set(by_path))
        extra = sorted(set(by_path) - derived_paths)
        raise ValueError(
            "Changed-path review coverage is incomplete or ambiguous; "
            f"missing={missing}, extra={extra}."
        )
    reviewed_changes: list[dict[str, Any]] = []
    for derived in derived_changes:
        submitted = by_path[derived["path"]]
        reviewed_changes.append(
            {
                **derived,
                "assessment": submitted["assessment"],
                "symbols": [str(item).strip() for item in submitted["symbols"]],
                "finding": str(submitted["finding"]).strip(),
                "oracle_impact": str(submitted["oracle_impact"]).strip(),
            }
        )
    classifications = {str(item["assessment"]) for item in reviewed_changes}
    if result == "APPLICABLE" and not classifications <= {"ORACLE_EQUIVALENT", "OUTSIDE_ORACLE"}:
        raise ValueError("An unresolved or changed oracle cannot be revalidated as applicable.")
    if result == "NOT_APPLICABLE" and not classifications & {"ORACLE_CHANGED", "UNRESOLVED"}:
        raise ValueError("NOT_APPLICABLE requires a changed or unresolved oracle finding.")

    raw_dependencies = payload.get("dependencies")
    if not isinstance(raw_dependencies, list):
        raise ValueError("The review must include a dependency inventory, even when empty.")
    changed_by_path = {item["path"]: item for item in derived_changes}
    dependency_rows: list[dict[str, Any]] = []
    dependency_paths: set[str] = set()
    for item in raw_dependencies:
        if not isinstance(item, dict):
            raise ValueError("Each dependency review must be an object.")
        path = item.get("path")
        if (
            not isinstance(path, str)
            or not _safe_product_relative_path(path)
            or path in dependency_paths
        ):
            raise ValueError("Dependency paths must be unique safe Product-relative paths.")
        dependency_paths.add(path)
        symbols = item.get("symbols")
        if (
            not isinstance(symbols, list)
            or not symbols
            or any(not isinstance(symbol, str) or not symbol.strip() for symbol in symbols)
        ):
            raise ValueError(f"Dependency {path} must name the symbols or constructs examined.")
        for field in ("purpose", "oracle_impact", "assessment"):
            if not isinstance(item.get(field), str) or not item[field].strip():
                raise ValueError(f"Dependency {path} is missing {field}.")
        review_hash = _product_blob_sha256(current_head, path, ROOT)
        if review_hash is None:
            raise ValueError(
                f"Declared dependency is absent at the reviewed Product revision: {path}."
            )
        base_hash = _product_blob_sha256(base_head, path, ROOT)
        assessment = item["assessment"]
        if path in changed_by_path:
            if assessment != "AFFECTED_AND_COVERED":
                raise ValueError(
                    f"Changed dependency {path} must be covered by its path-level review."
                )
        elif assessment != "UNCHANGED" or base_hash != review_hash:
            raise ValueError(f"Unchanged dependency claim does not match Git for {path}.")
        dependency_rows.append(
            {
                "path": path,
                "base_sha256": base_hash,
                "sha256": review_hash,
                "symbols": [str(symbol).strip() for symbol in symbols],
                "purpose": str(item["purpose"]).strip(),
                "assessment": assessment,
                "oracle_impact": str(item["oracle_impact"]).strip(),
            }
        )
    dependency_rows.sort(key=lambda item: item["path"])

    reused_evidence, additional_evidence = _review_evidence_snapshots(state, decision, payload)
    review_input = json.loads(review_file_bytes.decode("utf-8"))
    if review_input != payload:
        raise ValueError("Review file bytes changed while being read.")
    diff_path = _control_vault_blob_path(state_path, hashlib.sha256(diff_bytes).hexdigest())
    diff_hash = hashlib.sha256(diff_bytes).hexdigest()
    review_hash = hashlib.sha256(review_file_bytes).hexdigest()
    diff_evidence_id = f"EVID-OPS-APP-DIFF-{criterion_id}-{current_head[:12]}-{diff_hash[:12]}"
    review_evidence_id = (
        f"EVID-OPS-APP-REVIEW-{criterion_id}-{current_head[:12]}-{review_hash[:12]}"
    )
    diff_record = {
        "binding_note": (
            f"Complete binary Git diff from {base_head} to {current_head} "
            f"for {criterion_id} applicability review."
        ),
        "kind": "PRODUCT_APPLICABILITY_DIFF",
        "path": str(diff_path),
        "revision_id": current_revision,
        "sha256": diff_hash,
        "supports_work_ids": authorization_scope["supports_work_ids"],
        "task_completion": "SUPPORT_ONLY",
    }
    review_record_path = _control_vault_blob_path(state_path, review_hash)
    review_record = {
        "binding_note": f"Exact human applicability review input for {criterion_id}.",
        "kind": "PRODUCT_APPLICABILITY_REVIEW_INPUT",
        "path": str(review_record_path),
        "revision_id": current_revision,
        "sha256": review_hash,
        "supports_work_ids": authorization_scope["supports_work_ids"],
        "task_completion": "SUPPORT_ONLY",
    }
    registry = state.get("evidence", {})
    if not isinstance(registry, dict):
        raise ValueError("OPS evidence registry is malformed.")
    for evidence_id, record in (
        (diff_evidence_id, diff_record),
        (review_evidence_id, review_record),
    ):
        existing = registry.get(evidence_id)
        if existing is not None and existing != record:
            raise ValueError(f"Content-addressed applicability evidence conflicts: {evidence_id}.")

    evidence = [*reused_evidence, *additional_evidence]
    evidence.extend(
        [
            {
                "evidence_id": diff_evidence_id,
                "path": str(diff_path),
                "sha256": diff_hash,
                "revision_id": current_revision,
                "kind": diff_record["kind"],
                "role": "review",
                "observation": (
                    "Exact full binary diff from the original accepted Product revision "
                    "to the reviewed revision."
                ),
            },
            {
                "evidence_id": review_evidence_id,
                "path": str(review_record_path),
                "sha256": review_hash,
                "revision_id": current_revision,
                "kind": review_record["kind"],
                "role": "review",
                "observation": (
                    "Exact source input containing the criterion-specific path, symbol, "
                    "dependency, and oracle review."
                ),
            },
        ]
    )
    changes_for_watch = _applicability_watch_map(
        reviewed_changes,
        dependency_rows,
        watch_policy,
    )
    watch_paths = [
        {"path": path, "sha256": digest} for path, digest in sorted(changes_for_watch.items())
    ]
    latest = next(
        (
            item
            for item in reversed(state.get("acceptance_applicability_reviews", []))
            if isinstance(item, dict) and item.get("decision_id") == decision_id
        ),
        None,
    )
    same_head = next(
        (
            item
            for item in state.get("acceptance_applicability_reviews", [])
            if isinstance(item, dict)
            and item.get("decision_id") == decision_id
            and isinstance(item.get("product_revision"), dict)
            and item["product_revision"].get("head") == current_head
        ),
        None,
    )
    event: dict[str, Any] = {
        "decision_id": decision_id,
        "decision_sha256": decision["decision_sha256"],
        "criterion_id": criterion_id,
        "original_product_revision": dict(accepted),
        "product_revision": {"head": current_head, "revision_id": current_revision},
        "oracle": decision["oracle"],
        "result": result,
        "summary": payload["summary"].strip(),
        "oracle_impact": payload["oracle_impact"].strip(),
        "dependency_analysis": payload["dependency_analysis"].strip(),
        "reviewed_changes": reviewed_changes,
        "dependencies": dependency_rows,
        "watch_paths": watch_paths,
        "reused_evidence": reused_evidence,
        "evidence": evidence,
        "authorization": {
            "evidence_id": authorization_evidence_id,
            "sha256": authorization["sha256"],
            "authorized_action": "REVALIDATE_APPLICABILITY",
            "authorized_verdicts": [],
        },
        "diff": {
            "base_head": base_head,
            "review_head": current_head,
            "evidence_id": diff_evidence_id,
            "path": str(diff_path),
            "sha256": diff_hash,
            "changed_paths": derived_changes,
        },
        "review_record": {
            "evidence_id": review_evidence_id,
            "path": str(review_record_path),
            "sha256": review_hash,
        },
        "review_input": payload,
        "reviewer": str(payload.get("reviewer", "Codex Task137")),
        "supersedes_review_id": (
            same_head.get("supersedes_review_id")
            if same_head is not None
            else (latest.get("review_id") if latest is not None else None)
        ),
        "state_sha256_before": before_hash,
        "reviewed_at": datetime.now(UTC).isoformat(),
    }
    event["review_id"] = _applicability_review_identity(event)
    return (
        event,
        diff_bytes,
        review_file_bytes,
        {
            diff_evidence_id: diff_record,
            review_evidence_id: review_record,
        },
    )


def revalidate_acceptance_applicability(
    state_path: Path,
    payload: dict[str, Any],
    *,
    review_file: Path,
    approval_file: Path,
    expected_state_sha256: str,
) -> dict[str, Any]:
    """Append one authorized applicability review without changing acceptance history."""
    state_path = _absolute_path(state_path)
    review_file = _absolute_path(review_file)
    approval_file = _absolute_path(approval_file)
    with state_write_lock(state_path):
        if not _ordinary_file(state_path):
            raise ValueError("Execution state is missing or linked; no fallback was attempted.")
        before_hash = sha256_file(state_path)
        state, report = _load_and_validate_state(state_path, verify_evidence_hashes=True)
        if state is None or report["queue"] != "VALID":
            raise ValueError(
                f"OPS state must be valid before applicability review: {report['errors']}."
            )
        if not _ordinary_file(review_file) or not _ordinary_file(approval_file):
            raise ValueError("Review and authorization files must be existing ordinary files.")
        review_file_bytes = review_file.read_bytes()
        try:
            parsed_payload = json.loads(review_file_bytes.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError("Review file must contain one valid UTF-8 JSON object.") from exc
        if not isinstance(parsed_payload, dict) or parsed_payload != payload:
            raise ValueError("In-memory review payload differs from the preserved review file.")
        current_head = product_head()
        if not product_worktree_clean():
            raise ValueError(
                "Product worktree must be clean so the review binds committed content."
            )
        authority = state["authority"]
        current = revision_fingerprints(
            ROOT, authority["product_spec_sha256"], authority["operations_spec_sha256"]
        )
        event, diff_bytes, review_bytes, new_records = _make_applicability_review_event(
            state,
            payload,
            review_file_bytes=review_file_bytes,
            state_path=state_path,
            before_hash=before_hash,
            current_head=current_head,
            current_revision=current["revision"],
        )
        existing_reviews = state.get("acceptance_applicability_reviews", [])
        same_head = next(
            (
                item
                for item in existing_reviews
                if isinstance(item, dict)
                and item.get("decision_id") == event["decision_id"]
                and isinstance(item.get("product_revision"), dict)
                and item["product_revision"].get("head") == current_head
            ),
            None,
        )
        if same_head is not None:
            if same_head.get("review_id") == event["review_id"]:
                return {
                    "state_path": str(state_path),
                    "decision_id": event["decision_id"],
                    "criterion_id": event["criterion_id"],
                    "review_id": event["review_id"],
                    "result": event["result"],
                    "idempotent_replay": True,
                    "state_sha256": before_hash,
                }
            raise ValueError(
                "An incompatible applicability review already exists for this decision "
                "and Product HEAD."
            )
        if expected_state_sha256 != before_hash:
            raise ValueError(
                "Concurrent OPS state change detected; expected state fingerprint is stale."
            )
        authorization_record, _ = _validate_applicability_authorization(
            state,
            event["criterion_id"],
            approval_file,
            authorization_evidence_id=event["authorization"]["evidence_id"],
        )
        if event["authorization"]["sha256"] != authorization_record["sha256"]:
            raise ValueError("The authorization changed during applicability review.")
        diff_path, diff_hash = _persist_control_blob(state_path, diff_bytes)
        review_path, review_hash = _persist_control_blob(state_path, review_bytes)
        for record in new_records.values():
            record_path = Path(str(record["path"]))
            expected_path = diff_path if record["sha256"] == diff_hash else review_path
            if record_path != expected_path or sha256_file(record_path) != record["sha256"]:
                raise ValueError("A content-addressed applicability object changed before commit.")
        if product_head() != current_head or not product_worktree_clean():
            raise ValueError("Product HEAD or cleanliness changed during applicability review.")
        current_again = revision_fingerprints(
            ROOT, authority["product_spec_sha256"], authority["operations_spec_sha256"]
        )
        if current_again["revision"] != current["revision"]:
            raise ValueError("Product revision fingerprint changed during applicability review.")
        if sha256_file(state_path) != before_hash:
            raise ValueError("Concurrent OPS state change detected before applicability write.")
        registry = state.setdefault("evidence", {})
        registry.update(new_records)
        event["sequence"] = len(existing_reviews) + 1
        event["previous_review_sha256"] = (
            str(existing_reviews[-1].get("review_sha256", "")) if existing_reviews else "0" * 64
        )
        event["review_sha256"] = _digest_json(event)
        state.setdefault("acceptance_applicability_reviews", []).append(event)
        snapshot = state.get("acceptance_snapshot")
        if not isinstance(snapshot, dict) or snapshot.get("release_state") != "RELEASE_HOLD":
            raise ValueError(
                "Applicability review must preserve the existing RELEASE_HOLD snapshot."
            )
        decisions = state.get("acceptance_decisions", [])
        snapshot["new_product_passes"] = len(decisions)
        snapshot["current_revision_qualified"] = acceptance_qualified_count(
            decisions,
            current_head,
            ROOT,
            require_clean=True,
            applicability_reviews=state["acceptance_applicability_reviews"],
        )
        snapshot["assessed_product_head"] = current_head
        snapshot["assessed_product_revision_id"] = current["revision"]
        state["updated_at"] = datetime.now(UTC).isoformat()
        _, post_report = _load_and_validate_state_from_object(
            state_path, state, verify_evidence_hashes=True
        )
        if post_report["queue"] != "VALID":
            raise ValueError(
                f"Applicability transition failed validation: {post_report['errors']}."
            )
        atomic_write_state(state_path, state)
        stored_hash = sha256_file(state_path)
        persisted, persisted_report = _load_and_validate_state(
            state_path, verify_evidence_hashes=True
        )
        if persisted is None or persisted_report["queue"] != "VALID":
            raise ValueError(
                "Persisted applicability transition failed validation: "
                f"{persisted_report['errors']}."
            )
        return {
            "state_path": str(state_path),
            "decision_id": event["decision_id"],
            "criterion_id": event["criterion_id"],
            "review_id": event["review_id"],
            "result": event["result"],
            "idempotent_replay": False,
            "state_sha256": stored_hash,
            "current_revision_qualified": snapshot["current_revision_qualified"],
        }


def adjudicate_acceptance(
    state_path: Path,
    payload: dict[str, Any],
    *,
    expected_state_sha256: str,
    approval_file: Path,
) -> dict[str, Any]:
    """Apply one authorized criterion decision through the single OPS ledger."""
    state_path = _absolute_path(state_path)
    with state_write_lock(state_path):
        if not _ordinary_file(state_path):
            raise ValueError("Execution state is missing or linked; no fallback was attempted.")
        before_hash = sha256_file(state_path)
        state, report = _load_and_validate_state(state_path, verify_evidence_hashes=True)
        if state is None or report["queue"] != "VALID":
            raise ValueError(f"OPS state must be valid before acceptance: {report['errors']}.")
        approval_hash, approval_record, approval_evidence_id = _approval_record(
            state_path, approval_file, state
        )
        current_head = product_head()
        authority = state["authority"]
        current = revision_fingerprints(
            ROOT, authority["product_spec_sha256"], authority["operations_spec_sha256"]
        )
        index = json.loads(Path(authority["spec_index_path"]).read_text(encoding="utf-8"))
        existing = state.get("acceptance_decisions", [])
        candidate = _make_acceptance_event(
            state,
            payload,
            index=index,
            approval_record=approval_record,
            approval_hash=approval_hash,
            before_hash=before_hash,
            current_revision=current["revision"],
            current_head=current_head,
        )
        match = next(
            (event for event in existing if event.get("decision_id") == candidate["decision_id"]),
            None,
        )
        if match is not None:
            comparable = {
                key: value
                for key, value in candidate.items()
                if key
                not in {
                    "state_sha256_before",
                    "decided_at",
                    "sequence",
                    "previous_decision_sha256",
                    "decision_sha256",
                }
            }
            old_comparable = {
                key: value
                for key, value in match.items()
                if key
                not in {
                    "state_sha256_before",
                    "decided_at",
                    "sequence",
                    "previous_decision_sha256",
                    "decision_sha256",
                }
            }
            if comparable != old_comparable:
                raise ValueError("Idempotency key already exists with different decision content.")
            return {
                "state_path": str(state_path),
                "decision_id": match["decision_id"],
                "criterion_id": match["criterion_id"],
                "status": match["verdict"],
                "idempotent_replay": True,
                "state_sha256": before_hash,
            }
        if expected_state_sha256 != before_hash:
            raise ValueError(
                "Concurrent OPS state change detected; expected state fingerprint is stale."
            )
        if any(
            event.get("criterion_id") == candidate["criterion_id"]
            for event in existing
            if isinstance(event, dict)
        ):
            raise ValueError(f"Acceptance ID {candidate['criterion_id']} already has a decision.")
        approval_blob = _persist_approval_blob(state_path, approval_file, approval_hash)
        approval_record["path"] = str(approval_blob)
        if state.get("evidence", {}).get(approval_evidence_id) not in (None, approval_record):
            raise ValueError("The existing approval evidence record differs from this source file.")
        evidence_registry = state.setdefault("evidence", {})
        registered_approval = evidence_registry.get(approval_evidence_id)
        if registered_approval is not None and registered_approval != approval_record:
            raise ValueError(
                "The existing approval evidence record differs from the supplied source."
            )
        evidence_registry[approval_evidence_id] = approval_record
        state.setdefault("acceptance_decisions", []).append(candidate)
        state["acceptance_statuses_changed"] = True
        state["acceptance_snapshot"]["new_product_passes"] = len(state["acceptance_decisions"])
        state["acceptance_snapshot"]["current_revision_qualified"] = acceptance_qualified_count(
            state["acceptance_decisions"],
            current_head,
            ROOT,
            require_clean=True,
            applicability_reviews=state.get("acceptance_applicability_reviews", []),
        )
        state["acceptance_snapshot"]["assessed_product_head"] = current_head
        state["acceptance_snapshot"]["assessed_product_revision_id"] = current["revision"]
        state["updated_at"] = datetime.now(UTC).isoformat()
        _, post_report = _load_and_validate_state_from_object(
            state_path, state, verify_evidence_hashes=True
        )
        if post_report["queue"] != "VALID":
            raise ValueError(f"Acceptance transition failed validation: {post_report['errors']}.")
        atomic_write_state(state_path, state)
        stored_hash = sha256_file(state_path)
        persisted, persisted_report = _load_and_validate_state(
            state_path, verify_evidence_hashes=True
        )
        if persisted is None or persisted_report["queue"] != "VALID":
            raise ValueError(
                f"Persisted acceptance transition failed validation: {persisted_report['errors']}."
            )
        return {
            "state_path": str(state_path),
            "decision_id": candidate["decision_id"],
            "criterion_id": candidate["criterion_id"],
            "status": candidate["verdict"],
            "idempotent_replay": False,
            "state_sha256": stored_hash,
            "current_revision_qualified": state["acceptance_snapshot"][
                "current_revision_qualified"
            ],
        }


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
    state: dict[str, Any], *, verify_evidence_hashes: bool, product_root: Path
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

    try:
        amendments = _load_normative_amendments(index)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        errors.append(f"Normative amendment authority is invalid: {exc}")
        amendments = []
    indexed_amendments = [
        {"amendment_id": amendment["amendment_id"], "sha256": digest}
        for amendment, digest in amendments
    ]
    if authority.get("normative_amendments", []) != indexed_amendments:
        errors.append("Active normative amendments differ from the Control OPS authority record.")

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
            product_root,
            str(authority["product_spec_sha256"]),
            str(authority["operations_spec_sha256"]),
        )
    except (OSError, ValueError, KeyError, TypeError) as exc:
        errors.append(f"Current implementation revision cannot be fingerprinted: {exc}")
        return errors, None
    if state.get("acceptance_decisions") or state.get("acceptance_applicability_reviews"):
        try:
            current_head = product_head(product_root)
        except (OSError, subprocess.CalledProcessError, ValueError) as exc:
            errors.append(f"Product HEAD cannot be identified for acceptance validation: {exc}")
        else:
            errors.extend(
                _validate_acceptance_decisions(
                    state,
                    index=index,
                    current_revision=current["revision"],
                    current_head=current_head,
                    product_root=product_root,
                )
            )
    return errors, current["revision"]


def _load_and_validate_state_from_object(
    state_path: Path, state: dict[str, Any], *, verify_evidence_hashes: bool
) -> tuple[dict[str, Any], dict[str, Any]]:
    errors, current_revision = _state_report(
        state, verify_evidence_hashes=verify_evidence_hashes, product_root=ROOT
    )
    report = {
        "state_path": str(state_path),
        "queue": "INVALID" if errors else "VALID",
        "checkpoint": "UNKNOWN",
        "active_work_id": None,
        "revision_id": current_revision,
        "errors": errors,
        "acceptance_statuses_changed": bool(state.get("acceptance_decisions")),
    }
    checkpoint = state.get("checkpoint")
    if isinstance(checkpoint, dict):
        report["active_work_id"] = checkpoint.get("active_work_id")
        if current_revision:
            report["checkpoint"] = checkpoint_status(checkpoint, current_revision)
    return state, report


def _load_and_validate_state(
    path: Path, *, verify_evidence_hashes: bool, product_root: Path | None = None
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

    product_root = product_root or ROOT
    errors, current_revision = _state_report(
        state, verify_evidence_hashes=verify_evidence_hashes, product_root=product_root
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
    report["acceptance_statuses_changed"] = bool(state.get("acceptance_decisions"))
    if isinstance(state.get("acceptance_snapshot"), dict):
        report["acceptance_snapshot"] = state["acceptance_snapshot"]
    decisions = state.get("acceptance_decisions", [])
    if isinstance(decisions, list) and decisions and current_revision is not None:
        try:
            current_head = product_head(product_root)
        except (OSError, subprocess.CalledProcessError, ValueError):
            current_head = None
        report["current_revision_qualified"] = acceptance_qualified_count(
            [event for event in decisions if isinstance(event, dict)],
            current_head or "",
            product_root,
            require_clean=True,
            applicability_reviews=state.get("acceptance_applicability_reviews", []),
        )
        report["acceptance_assessment_stale"] = (
            state.get("acceptance_snapshot", {}).get("assessed_product_head") != current_head
            or state.get("acceptance_snapshot", {}).get("assessed_product_revision_id")
            != current_revision
        )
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
    adjudicate = commands.add_parser(
        "adjudicate", help="Record one authorized criterion decision in the OPS ledger"
    )
    adjudicate.add_argument("--state", type=Path)
    adjudicate.add_argument("--decision-file", type=Path, required=True)
    adjudicate.add_argument("--expected-state-sha256", required=True)
    adjudicate.add_argument("--approval-file", type=Path, required=True)
    revalidate = commands.add_parser(
        "revalidate-applicability",
        help="Append one authorized criterion-specific applicability review",
    )
    revalidate.add_argument("--state", type=Path)
    revalidate.add_argument("--review-file", type=Path, required=True)
    revalidate.add_argument("--expected-state-sha256", required=True)
    revalidate.add_argument("--approval-file", type=Path, required=True)
    gates = commands.add_parser("gates", help="Select conservative gates for a change impact")
    gates.add_argument("--impact", required=True, choices=sorted(IMPACT_GATES))
    gates.add_argument("--release-candidate", action="store_true")
    next_task = commands.add_parser("next", help="Select the highest-priority ready task")
    next_task.add_argument("--state", type=Path)
    args = parser.parse_args(argv)

    if args.command == "gates":
        print(
            json.dumps(impact_plan(args.impact, release_candidate=args.release_candidate), indent=2)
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
    if args.command == "adjudicate":
        try:
            payload = json.loads(args.decision_file.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("Decision file must contain one JSON object.")
            result = adjudicate_acceptance(
                state_path,
                payload,
                expected_state_sha256=args.expected_state_sha256,
                approval_file=args.approval_file,
            )
            result["state_source"] = state_source
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError, KeyError) as exc:
            print(
                json.dumps(
                    {
                        "state_path": str(state_path),
                        "state_source": state_source,
                        "queue": "UNCHANGED",
                        "acceptance_statuses_changed": False,
                        "errors": [str(exc)],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 1
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.command == "revalidate-applicability":
        try:
            payload = json.loads(args.review_file.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("Review file must contain one JSON object.")
            result = revalidate_acceptance_applicability(
                state_path,
                payload,
                review_file=args.review_file,
                expected_state_sha256=args.expected_state_sha256,
                approval_file=args.approval_file,
            )
            result["state_source"] = state_source
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError, KeyError) as exc:
            print(
                json.dumps(
                    {
                        "state_path": str(state_path),
                        "state_source": state_source,
                        "queue": "UNCHANGED",
                        "acceptance_statuses_changed": False,
                        "errors": [str(exc)],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 1
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.command == "checkpoint":
        with state_write_lock(state_path):
            state, report = _load_and_validate_state(state_path, verify_evidence_hashes=True)
            report["state_source"] = state_source
            if state is None or report["queue"] != "VALID":
                print(json.dumps(report, ensure_ascii=False, indent=2))
                return 1
            active_task = next(
                (task for task in state["tasks"] if task.get("work_id") == args.active_work_id),
                None,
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
            current_head = product_head()
            state["checkpoint"] = {
                "active_work_id": args.active_work_id,
                "revision_id": current["revision"],
                "fingerprints": {
                    key: value for key, value in current.items() if key != "environment_details"
                },
                "environment": current["environment_details"],
                "updated_at": datetime.now(UTC).isoformat(),
                "last_evidence_ids": args.last_evidence,
                "next_command": args.next_command,
                "next_step_reason": args.reason,
            }
            snapshot = state.get("acceptance_snapshot")
            if isinstance(snapshot, dict):
                decisions = state.get("acceptance_decisions", [])
                snapshot["new_product_passes"] = len(decisions)
                snapshot["current_revision_qualified"] = acceptance_qualified_count(
                    decisions,
                    current_head,
                    ROOT,
                    require_clean=True,
                    applicability_reviews=state.get("acceptance_applicability_reviews", []),
                )
                snapshot["assessed_product_head"] = current_head
                snapshot["assessed_product_revision_id"] = current["revision"]
            state["updated_at"] = datetime.now(UTC).isoformat()
            _, post_report = _load_and_validate_state_from_object(
                state_path, state, verify_evidence_hashes=True
            )
            if post_report["queue"] != "VALID":
                print(json.dumps(post_report, ensure_ascii=False, indent=2))
                return 1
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
    state, report = _load_and_validate_state(
        state_path,
        verify_evidence_hashes=(not (args.command == "validate" and args.skip_evidence_hashes)),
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
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["checkpoint"] == "CURRENT" else 2


if __name__ == "__main__":
    raise SystemExit(main())
