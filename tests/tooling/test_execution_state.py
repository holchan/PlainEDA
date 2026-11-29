"""The OPS queue keeps task lifecycle, evidence, and acceptance state separate."""

import contextlib
import csv
import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import tomllib
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import execution_state  # noqa: E402
from execution_state import (  # noqa: E402
    adjudicate_acceptance,
    atomic_write_state,
    checkpoint_status,
    evidence_errors,
    impact_plan,
    next_ready_task,
    resolve_state_path,
    revalidate_acceptance_applicability,
    sha256_file,
    validate_state,
)

from tests.support import temporary_directory


def state_fixture() -> dict:
    return {
        "schema": "plaineda/ops-execution-state/1",
        "acceptance_statuses_changed": False,
        "authority_refs": ["Product Master §10", "OPS-V1.0 §§2, 6, 7, 10"],
        "evidence": {
            "evidence-a": {
                "path": "C:/evidence.json",
                "sha256": "a" * 64,
                "revision_id": "revision-a",
                "kind": "focused-test",
                "supports_work_ids": ["OPS-TASK-0001"],
                "task_completion": "PASS",
            }
        },
        "tasks": [
            {
                "work_id": "OPS-TASK-0001",
                "state": "DONE",
                "kind": "DEFECT",
                "priority": "P0",
                "lane": "mutation",
                "owner_groups": ["identity"],
                "work_packages": ["V1/WP-08"],
                "acceptance_ids": ["ID1-001"],
                "evidence_ids": ["evidence-a"],
                "owner_oracle": "independent owner matcher",
                "exit_condition": "focused tests pass",
                "next_action": "run native oracle",
            },
            {
                "work_id": "OPS-TASK-0002",
                "state": "ACTIVE",
                "kind": "HARNESS",
                "priority": "P0",
                "lane": "mutation",
                "owner_groups": ["execution-state"],
                "work_packages": ["V1/WP-16"],
                "acceptance_ids": ["OPS-A-007"],
                "evidence_ids": [],
                "owner_oracle": "queue validator",
                "exit_condition": "queue and checkpoint validate",
                "next_action": "finish queue tests",
            },
        ],
        "checkpoint": {
            "active_work_id": "OPS-TASK-0002",
            "revision_id": "revision-a",
            "next_command": "run",
            "next_step_reason": "finish the active task",
            "fingerprints": {
                "source": "a",
                "tests": "b",
                "harness": "c",
                "product_spec": "d",
                "operations_spec": "e",
                "environment": "f",
                "revision": "revision-a",
            },
        },
    }


def runnable_state_fixture(root: Path) -> dict:
    product_archive = root / "product-spec.zip"
    operations_archive = root / "operations-spec.zip"
    product_archive.write_bytes(b"product authority")
    operations_archive.write_bytes(b"operations authority")
    operations_matrix = root / "operations.csv"
    with operations_matrix.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["id"])
        writer.writeheader()
        writer.writerow({"id": "OPS-A-007"})
    index_path = root / "index.json"
    index = {
        "product_acceptance": [{"id": "ID1-001", "execution_work_packages": ["WP-08"]}],
        "operations_acceptance": [{"id": "OPS-A-007"}],
        "specifications": {
            "product": {
                "archive": str(product_archive),
                "sha256": sha256_file(product_archive),
            },
            "operations": {
                "archive": str(operations_archive),
                "sha256": sha256_file(operations_archive),
            },
        },
    }
    index_path.write_text(json.dumps(index), encoding="utf-8")
    active_id = "OPS-TASK-ACTIVE"
    return {
        "schema": "plaineda/ops-execution-state/1",
        "acceptance_statuses_changed": False,
        "authority_refs": ["isolated test authority"],
        "authority": {
            "spec_index_path": str(index_path),
            "spec_index_sha256": sha256_file(index_path),
            "operations_matrix_path": str(operations_matrix),
            "operations_matrix_sha256": sha256_file(operations_matrix),
            "product_spec_sha256": index["specifications"]["product"]["sha256"],
            "operations_spec_sha256": index["specifications"]["operations"]["sha256"],
        },
        "evidence": {},
        "tasks": [
            {
                "work_id": active_id,
                "state": "ACTIVE",
                "kind": "HARNESS",
                "priority": "P0",
                "lane": "mutation",
                "owner_groups": ["runner"],
                "work_packages": ["WP-08"],
                "acceptance_ids": ["ID1-001"],
                "evidence_ids": [],
                "owner_oracle": "isolated runner fixture",
                "exit_condition": "runner resolves one selected state path",
                "next_action": "finish fixture verification",
            },
            {
                "work_id": "OPS-TASK-READY",
                "state": "READY",
                "kind": "HARNESS",
                "priority": "P1",
                "lane": "independent_pure",
                "owner_groups": ["isolated"],
                "work_packages": ["WP-08"],
                "acceptance_ids": ["OPS-A-007"],
                "evidence_ids": [],
                "owner_oracle": "isolated runner fixture",
                "exit_condition": "ready task is selected",
                "next_action": "finish fixture verification",
            },
        ],
        "checkpoint": {
            "active_work_id": active_id,
            "revision_id": "stale-fixture-revision",
            "next_command": "fixture",
            "next_step_reason": "exercise the state resolver",
            "fingerprints": {
                "source": "a",
                "tests": "b",
                "harness": "c",
                "product_spec": index["specifications"]["product"]["sha256"],
                "operations_spec": index["specifications"]["operations"]["sha256"],
                "environment": "d",
                "revision": "stale-fixture-revision",
            },
        },
    }


def acceptance_fixture(
    root: Path,
    *,
    additional_criteria: tuple[tuple[str, str, str, str], ...] = (),
) -> tuple[Path, dict, Path, Path, Path, list[dict[str, str]]]:
    control = root / "control"
    control.mkdir(parents=True)
    product_archive = root / "product-spec.zip"
    operations_archive = root / "operations-spec.zip"
    product_archive.write_bytes(b"audited Product SPEC fixture")
    operations_archive.write_bytes(b"OPS master fixture")
    matrix_path = root / "03_NEW_ACCEPTANCE_MATRIX.csv"
    rows = [
        ("TX1-001", "WP-10", "Font Style nomeada preserva atributos demonstrados", "style reopen"),
        (
            "TX1-003",
            "WP-10",
            "Font Style e Text Block fornecidos juntos produzem effective style observado",
            "native both refs",
        ),
        ("TX1-004", "WP-10", "Bold italic underline preservados", "style attribute readback"),
        (
            "REL1-011",
            "WP-05,WP-06,WP-16",
            "Region dona de geometria e membros observados após reopen",
            "reopened region child properties",
        ),
        (
            "REL1-012",
            "WP-05,WP-06,WP-16",
            "Region-Class é relação nativa distinta da região e da classe global",
            "native relation reopen",
        ),
        (
            "REL1-013",
            "WP-05,WP-06,WP-16",
            "Region Class-Class é simétrica no escopo regional",
            "pair orientation native fixture",
        ),
        (
            "REL1-018",
            "WP-05,WP-06,WP-16",
            "Regra Region dentro/fora tem teste espacial e refresh",
            "inside/outside native calculation",
        ),
        (
            "REL1-014",
            "WP-05,WP-06,WP-16",
            "Class-Class global não se confunde com par regional",
            "scoped relation oracle",
        ),
        ("TX1-002", "WP-10", "Fixture criterion left untouched", "fixture oracle"),
        (
            "INT1-002",
            "WP-16,WP-17",
            "BRD mínima source-only build relocável com constraints suportadas",
            "Windows fixture",
        ),
        (
            "INT1-005",
            "WP-16,WP-17",
            "Comparador do builder não altera observação do leitor",
            "independent source test",
        ),
    ]
    rows.extend(additional_criteria)
    with matrix_path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            ["id", "work_packages", "environment", "acceptance", "oracle", "initial_status"]
        )
        for criterion_id, work_packages, acceptance, oracle in rows:
            writer.writerow(
                [criterion_id, work_packages, "pure+native", acceptance, oracle, "NOT_RUN"]
            )
    matrix_hash = sha256_file(matrix_path)
    product_rows = [
        {
            "id": criterion_id,
            "source_file": str(matrix_path),
            "execution_work_packages": [f"V1/{part}" for part in work_packages.split(",")],
            "namespace": "V1",
            "reported_status": "NOT_RUN",
        }
        for criterion_id, work_packages, _, _ in rows
    ]
    operations_matrix = root / "operations.csv"
    with operations_matrix.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["id"])
        writer.writeheader()
        writer.writerow({"id": "OPS-A-007"})
    index = {
        "product_acceptance": product_rows,
        "operations_acceptance": [{"id": "OPS-A-007"}],
        "matrix_sha256": {matrix_path.name: matrix_hash},
        "specifications": {
            "product": {"archive": str(product_archive), "sha256": sha256_file(product_archive)},
            "operations": {
                "archive": str(operations_archive),
                "sha256": sha256_file(operations_archive),
            },
        },
    }
    index_path = root / "index.json"
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    revision = "revision-fixture"
    evidence: dict[str, dict] = {}
    evidence_items: list[dict[str, str]] = []
    for suffix, role, observation in (
        ("positive", "positive", "Native positive observation and source-only reopen passed."),
        ("negative", "negative", "Applicable invalid-source case refused before native work."),
        ("review", "review", "Current Product code paths were compared to the evidence revision."),
        ("bundle", "bundle", "The immutable verification bundle and manifest were checked."),
    ):
        evidence_id = f"EVID-TEST-{suffix.upper()}"
        evidence_path = root / f"{suffix}.evidence"
        evidence_path.write_text(f"fixture evidence: {suffix}\n", encoding="utf-8")
        evidence_hash = sha256_file(evidence_path)
        evidence[evidence_id] = {
            "path": str(evidence_path),
            "sha256": evidence_hash,
            "revision_id": revision,
            "kind": f"FIXTURE_{suffix.upper()}",
            "supports_work_ids": [],
        }
        evidence_items.append(
            {"evidence_id": evidence_id, "role": role, "observation": observation}
        )
    task_active = {
        "work_id": "OPS-TASK-ACTIVE",
        "state": "ACTIVE",
        "kind": "HARNESS",
        "priority": "P0",
        "lane": "mutation",
        "owner_groups": ["execution-state"],
        "work_packages": ["V1/WP-10"],
        "acceptance_ids": ["TX1-001"],
        "evidence_ids": [],
        "owner_oracle": "fixture oracle",
        "exit_condition": "state transition works",
        "next_action": "complete isolated test",
    }
    state = {
        "schema": "plaineda/ops-execution-state/1",
        "acceptance_statuses_changed": False,
        "authority_refs": ["fixture Product SPEC", "fixture OPS master"],
        "authority": {
            "spec_index_path": str(index_path),
            "spec_index_sha256": sha256_file(index_path),
            "operations_matrix_path": str(operations_matrix),
            "operations_matrix_sha256": sha256_file(operations_matrix),
            "product_spec_sha256": index["specifications"]["product"]["sha256"],
            "operations_spec_sha256": index["specifications"]["operations"]["sha256"],
        },
        "acceptance_snapshot": {
            "current_revision_qualified": 0,
            "new_product_passes": 0,
            "historical_status_counts": {"BLOCKED": 1, "FAIL": 2, "NOT_RUN": 201, "PASS": 34},
            "ops_acceptance": "All 69 OPS-A criteria remain NOT_RUN.",
            "release_state": "RELEASE_HOLD",
            "original_product_ids": 238,
            "v1_ids": 159,
            "legacy_ids": 79,
        },
        "evidence": evidence,
        "tasks": [task_active],
        "checkpoint": {
            "active_work_id": task_active["work_id"],
            "revision_id": revision,
            "next_command": "fixture",
            "next_step_reason": "exercise isolated decision path",
            "fingerprints": {
                "source": "a",
                "tests": "b",
                "harness": "c",
                "product_spec": "d",
                "operations_spec": "e",
                "environment": "f",
                "revision": revision,
            },
        },
    }
    state_path = control / "ops-execution-state.json"
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    approval_file = root / "approval.txt"
    approval_file.write_text(
        "## AUTORIZAÇÃO — Adjudicação normativa dos seis critérios V1\n"
        "Aprovo expressamente os pareceres técnicos favoráveis para "
        "`TX1-001`, `TX1-003`, `TX1-004`, `REL1-011`, `REL1-012` e `REL1-014`.\n"
        "Se o oráculo completo estiver satisfeito, esta mensagem constitui minha "
        "aprovação explícita "
        "para registrar seu PASS por meio da transição autoritativa.\n",
        encoding="utf-8",
    )
    applicability_path = root / "reviewed.py"
    applicability_path.write_text("# reviewed path\n", encoding="utf-8")
    evidence_items[-1]["observation"] = "The immutable bundle and manifest were verified."
    return state_path, state, approval_file, matrix_path, applicability_path, evidence_items


def acceptance_payload(
    state: dict,
    matrix_path: Path,
    applicability_path: Path,
    evidence: list[dict[str, str]],
    *,
    criterion_id: str = "TX1-001",
    product_head: str = "a" * 40,
    product_revision_id: str = "revision-fixture",
) -> dict:
    with matrix_path.open(encoding="utf-8", newline="") as stream:
        row = next(item for item in csv.DictReader(stream) if item["id"] == criterion_id)
    source_hash = sha256_file(matrix_path)
    source_rows = state["authority"]["spec_index_path"]
    index = json.loads(Path(source_rows).read_text(encoding="utf-8"))
    contract_hash = index["specifications"]["product"]["sha256"]
    return {
        "criterion_id": criterion_id,
        "verdict": "PASS",
        "contract_id": "PlainEDA SPEC V1 AUDITADO 2026-10-26",
        "contract_sha256": contract_hash,
        "matrix_sha256": source_hash,
        "acceptance": row["acceptance"],
        "oracle": row["oracle"],
        "profile": "Allegro 25.1 S010",
        "product_head": product_head,
        "product_revision_id": product_revision_id,
        "applicability": {
            "current_product_head": product_head,
            "current_revision_id": product_revision_id,
            "evidence_revision_ids": ["revision-fixture"],
            "finding": "Affected native source and test paths remain applicable.",
            "paths_reviewed": [
                {"path": applicability_path.name, "sha256": sha256_file(applicability_path)}
            ],
        },
        "scope": "Single criterion positive and negative oracle on the characterized fixture.",
        "limitations": "Fixture does not generalize beyond its declared profile.",
        "reason": "The complete criterion-specific oracle is supported by the cited evidence.",
        "oracle_results": {
            "positive": "PASS: native reopen and source-only roundtrip facts matched.",
            "negative": "PASS: invalid source was refused before native mutation.",
        },
        "evidence": evidence,
    }


def int1_002_approval_text(*, mention_other_id_after_scope: bool = True) -> str:
    trailing = "INT1-005 is outside this authorization.\n" if mention_other_id_after_scope else ""
    return (
        "## AUTORIZAÇÃO ESPECÍFICA — Extensão do adjudicador para INT1-002\n"
        "Esta aprovação é específica desse acceptance ID e da evidência da Task138.\n"
        "Não autoriza liberar outros critérios, remover verificações normativas ou "
        "registrar PASS automaticamente.\n"
        "APROVO a alteração mínima da fronteira de IDs permitidos no adjudicador existente "
        "para possibilitar a adjudicação individual de `INT1-002`.\n"
        "### 2. Extensão mínima\n"
        "A extensão fica limitada ao critério autorizado.\n"
        "### 3. Testes de segurança\n"
        "Execute as verificações isoladas sem CAD.\n"
        "### 4. Adjudicação de INT1-002\n"
        "Se todas as condições estiverem satisfeitas, autorizo registrar PASS individual "
        "para `INT1-002`, limitado ao perfil demonstrado.\n"
        "### 5. Preserve a Task139\n" + trailing
    )


def int1_004_approval_text(
    *, include_pass: bool = True, include_extension: bool = True, extra_id: str = ""
) -> str:
    pass_authorization = (
        "Se as execuções nativas concluídas satisfizerem integralmente o oráculo de `INT1-004` "
        "e as condições normativas permitirem utilizar essa evidência, autorizo registrar "
        "**PASS individual**, limitado à Board e ao perfil Allegro 25.1 S010 demonstrados.\n"
        if include_pass
        else "A decisão fica condicionada a revisão posterior.\n"
    )
    extension_authorization = (
        "Caso o ID não esteja habilitado, autorizo propor a extensão mínima e específica, "
        "com revisão e testes de segurança.\n"
        if include_extension
        else "O adjudicador permanece como está.\n"
    )
    additional = f"Autorização também menciona `{extra_id}`.\n" if extra_id else ""
    return (
        "## AUTORIZAÇÃO — Adjudicação de INT1-004 e reconciliação de aplicabilidade\n"
        "### 1. Adjudicação de INT1-004\n"
        "Autorizo a adjudicação individual de `INT1-004`, condicionada à satisfação integral "
        "de seu oráculo.\n"
        + pass_authorization
        + extension_authorization
        + additional
        + "### 2. Quatro decisões regionais\n"
        "A reavaliação autorizada abrange `REL1-011`, `REL1-012`, `REL1-013` e `REL1-014`.\n"
    )


def int1_005_approval_text(
    *, include_pass: bool = True, extra_id: str = "", include_transcript_label: bool = True
) -> str:
    transcript = (
        execution_state.INT1_005_CHAT_TRANSCRIPT_PREFIX + "\n" if include_transcript_label else ""
    )
    pass_authorization = (
        "Se todas as obrigações e condições normativas estiverem satisfeitas, autorizo "
        "expressamente registrar PASS individual para `INT1-005`, limitado ao comportamento "
        "demonstrado, pelo adjudicador oficial.\n"
        if include_pass
        else "A avaliação continua sem autorização de PASS.\n"
    )
    additional = f"Não autorizo o critério `{extra_id}`.\n" if extra_id else ""
    return (
        transcript + "## AUTORIZAÇÃO — Avaliação e possível adjudicação de INT1-005\n"
        "### 1. Avaliação técnica\n"
        "Confronte a prova independente com a obrigação completa.\n"
        "### 2. Autorização normativa\n"
        + pass_authorization
        + "Se o adjudicador não reconhecer o ID, autorizo propor e implementar somente a "
        "extensão delimitada necessária para reconhecer `INT1-005`, preservando a exigência "
        "de autorização específica e todos os controles de integridade.\n"
        + additional
        + "### 3. Proteção do Control\n"
        "Preserve a matriz e as decisões anteriores.\n"
    )


def run_state_command(
    arguments: list[str], environment: dict[str, str] | None = None
) -> tuple[int, dict]:
    output = io.StringIO()
    with patch.dict(os.environ, environment or {}, clear=True), contextlib.redirect_stdout(output):
        code = execution_state.main(arguments)
    return code, json.loads(output.getvalue())


def _git(root: Path, *arguments: str) -> str:
    result = subprocess.run(
        [execution_state.GIT_EXECUTABLE, "-C", str(root), *arguments],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    git_dir = root / ".git"
    if git_dir.is_dir():
        for path in git_dir.rglob("*"):
            if path.is_file():
                path.chmod(path.stat().st_mode | stat.S_IWRITE)
    return result.stdout.strip()


def _applicability_fixture(
    root: Path,
    *,
    seven_decisions: bool = False,
    additional_criteria: tuple[tuple[str, str, str, str], ...] = (),
) -> dict:
    control = root / "control-fixture"
    state_path, state, pass_approval, matrix, _, evidence = acceptance_fixture(
        control, additional_criteria=additional_criteria
    )
    product = root / "product-fixture"
    product.mkdir()
    reviewed = product / "port.py"
    reviewed.write_text("REGION_SUPPORT = 'baseline'\n", encoding="utf-8")
    dependency = product / "src" / "region.py"
    dependency.parent.mkdir(parents=True)
    dependency.write_text("class Region: pass\n", encoding="utf-8")
    development_tool = product / "tools" / "execution_state.py"
    development_tool.parent.mkdir(parents=True)
    development_tool.write_text("# baseline development-control tool\n", encoding="utf-8")
    _git(product, "init", "--quiet")
    _git(product, "config", "user.email", "fixture@example.invalid")
    _git(product, "config", "user.name", "Fixture")
    _git(product, "add", "--", "port.py", "src/region.py", "tools/execution_state.py")
    _git(product, "commit", "--quiet", "-m", "accepted baseline")
    base_head = _git(product, "rev-parse", "HEAD")

    def revision(root_path: Path, product_spec: str, operations_spec: str) -> dict:
        return {
            "revision": f"fixture-{_git(root_path, 'rev-parse', 'HEAD')}",
            "environment_details": {},
        }

    def adjudicate(criterion: str, approval: Path) -> None:
        current_head = _git(product, "rev-parse", "HEAD")
        payload = acceptance_payload(
            state,
            matrix,
            reviewed,
            evidence,
            criterion_id=criterion,
            product_head=current_head,
            product_revision_id=f"fixture-{current_head}",
        )
        with (
            patch.object(execution_state, "ROOT", product),
            patch.object(execution_state, "revision_fingerprints", side_effect=revision),
        ):
            adjudicate_acceptance(
                state_path,
                payload,
                expected_state_sha256=sha256_file(state_path),
                approval_file=approval,
            )

    if seven_decisions:
        for criterion in (
            "TX1-001",
            "TX1-003",
            "TX1-004",
            "REL1-011",
            "REL1-012",
            "REL1-014",
        ):
            adjudicate(criterion, pass_approval)
        rel13_approval = control / "rel13-approval.txt"
        rel13_approval.write_text(
            "## AUTORIZAÇÃO A — Adjudicar REL1-013\n"
            "Autorizo a avaliação formal individual de `REL1-013`.\n"
            "Se o oráculo completo estiver satisfeito, esta mensagem constitui minha "
            "autorização explícita para registrar PASS de `REL1-013`.\n",
            encoding="utf-8",
        )
        adjudicate("REL1-013", rel13_approval)
    else:
        adjudicate("REL1-011", pass_approval)

    auth_text = (
        "APROVO uma intervenção delimitada no mecanismo existente de aplicabilidade.\n"
        "### 4. Revalide especificamente as quatro decisões regionais\n"
        "A autorização desta mensagem abrange a análise e a revalidação de "
        "aplicabilidade de:\n"
        "`REL1-011`, `REL1-012`, `REL1-013` e `REL1-014`.\n"
        "### 5. Prove o mecanismo\n"
        "Não substitua a revisão original da decisão nem reescreva seus hashes.\n"
    )
    auth_bytes = auth_text.encode("utf-8")
    auth_path, auth_hash = execution_state._persist_control_blob(state_path, auth_bytes)
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["evidence"][execution_state.APPLICABILITY_REVALIDATION_EVIDENCE_ID] = {
        "authorized_actions": ["REVALIDATE_APPLICABILITY"],
        "authorized_criteria": ["REL1-011", "REL1-012", "REL1-013", "REL1-014"],
        "authorized_verdicts": [],
        "binding_note": "Fixture authorization restricted to applicability.",
        "kind": "USER_AUTHORIZATION",
        "path": str(auth_path),
        "revision_id": f"user-authorization:{auth_hash}",
        "sha256": auth_hash,
        "supports_work_ids": ["OPS-TASK-0137"],
        "task_completion": "SUPPORT_ONLY",
    }
    current_review_evidence = control / "current-review.evidence"
    current_review_evidence.write_text("review against exact fixture diff\n", encoding="utf-8")
    state["evidence"]["EVID-TEST-APP-CURRENT"] = {
        "path": str(current_review_evidence),
        "sha256": sha256_file(current_review_evidence),
        "revision_id": "fixture-current-review",
        "kind": "FIXTURE_APPLICABILITY_REVIEW",
        "supports_work_ids": [],
    }
    atomic_write_state(state_path, state)
    original_decisions = json.loads(state_path.read_text(encoding="utf-8"))["acceptance_decisions"]

    reviewed.write_text("REGION_SUPPORT = 'reviewed display value'\n", encoding="utf-8")
    development_tool.write_text("# reviewed development-control tool\n", encoding="utf-8")
    _git(product, "add", "--", "port.py", "tools/execution_state.py")
    _git(product, "commit", "--quiet", "-m", "change reviewed capability label")
    current_head = _git(product, "rev-parse", "HEAD")
    state = json.loads(state_path.read_text(encoding="utf-8"))
    decision = next(
        item for item in state["acceptance_decisions"] if item["criterion_id"] == "REL1-011"
    )
    return {
        "state_path": state_path,
        "state": state,
        "original_decisions": original_decisions,
        "product": product,
        "base_head": base_head,
        "current_head": current_head,
        "reviewed": reviewed,
        "dependency": dependency,
        "development_tool": development_tool,
        "approval": auth_path,
        "matrix": matrix,
        "decision": decision,
        "review_evidence_id": "EVID-TEST-APP-CURRENT",
        "revision": revision,
    }


def _task155_applicability_fixture(root: Path) -> dict:
    fixture = _applicability_fixture(
        root,
        seven_decisions=True,
        additional_criteria=(
            (
                "INT1-004",
                "WP-16,WP-17",
                "Normal and debug extraction produce semantically equal canonical source",
                "semantic source equality",
            ),
        ),
    )
    authorization_text = (
        "# AUTORIZAÇÃO — Task155: reconciliação de aplicabilidade V1 após migração "
        "de identidades\n"
        "AUTORIZO uma Task delimitada de reconciliação das onze decisões V1 históricas "
        "contra o Product HEAD atual.\n"
        "Para cada decisão suficientemente sustentada, autorizo registrar um evento "
        "`APPLICABLE`.\n"
        "Não registre novo PASS para um critério que já possui decisão histórica PASS.\n"
        "Não reescreva os eventos originais.\n"
    )
    authorization_bytes = authorization_text.encode("utf-8")
    authorization_path, authorization_hash = execution_state._persist_control_blob(
        fixture["state_path"], authorization_bytes
    )
    state = json.loads(fixture["state_path"].read_text(encoding="utf-8"))
    authorization_id = execution_state.TASK155_APPLICABILITY_EVIDENCE_ID
    state["evidence"][authorization_id] = {
        "authorized_actions": ["REVALIDATE_APPLICABILITY"],
        "authorized_criteria": sorted(execution_state.TASK155_APPLICABILITY_CRITERIA),
        "authorized_verdicts": [],
        "binding_note": "Task155 fixture authorization is limited to applicability review.",
        "kind": "USER_AUTHORIZATION",
        "path": str(authorization_path),
        "revision_id": f"user-authorization:{authorization_hash}",
        "sha256": authorization_hash,
        "supports_work_ids": ["OPS-TASK-0155"],
        "task_completion": "SUPPORT_ONLY",
    }
    state["tasks"].append(
        {
            "work_id": "OPS-TASK-0155",
            "state": "READY",
            "kind": "RECONCILIATION",
            "priority": "P1",
            "lane": "independent_pure",
            "owner_groups": ["acceptance-control"],
            "work_packages": ["V1/WP-16"],
            "acceptance_ids": sorted(execution_state.TASK155_APPLICABILITY_CRITERIA),
            "evidence_ids": [authorization_id],
            "owner_oracle": "Per-decision applicability review against exact Product diffs.",
            "exit_condition": (
                "All eleven historical decisions have a supported applicability result."
            ),
            "next_action": "Review the next authorized historical decision.",
        }
    )
    atomic_write_state(fixture["state_path"], state)
    fixture["approval"] = authorization_path
    fixture["authorization_id"] = authorization_id
    fixture["decision"] = next(
        item for item in state["acceptance_decisions"] if item["criterion_id"] == "TX1-001"
    )
    fixture["state"] = state
    fixture["original_decisions"] = json.loads(json.dumps(state["acceptance_decisions"]))
    return fixture


def _applicability_review_input(
    fixture: dict,
    *,
    result: str = "APPLICABLE",
    change_assessment: str = "OUTSIDE_ORACLE",
    include_all_paths: bool = True,
    future_watch_policy: str = "full-diff-v1",
) -> dict:
    _, changes = execution_state._product_diff_snapshot(
        fixture["base_head"], fixture["current_head"], fixture["product"]
    )
    reviewed_changes = []
    for item in changes:
        tool_path = item["path"] in execution_state.ACCEPTANCE_NON_BEHAVIORAL_PATHS
        reviewed_changes.append(
            {
                "path": item["path"],
                "assessment": "OUTSIDE_ORACLE" if tool_path else change_assessment,
                "symbols": ["revalidation control path"]
                if tool_path
                else ["SUPPORTED[Feature.REGIONS]"],
                "finding": (
                    "Internal acceptance bookkeeping changed; it does not run in Board "
                    "construction or Region ownership."
                )
                if tool_path
                else "The changed value affects the displayed capability text only.",
                "oracle_impact": (
                    "No Region owner, relation, geometry, readback, or native call changed."
                ),
            }
        )
    if not include_all_paths:
        reviewed_changes = reviewed_changes[:-1]
    dep_hash = execution_state._product_blob_sha256(
        fixture["current_head"], "src/region.py", fixture["product"]
    )
    dependency_changed = "src/region.py" in {item["path"] for item in changes}
    return {
        "decision_id": fixture["decision"]["decision_id"],
        "result": result,
        "summary": "The full change set was compared with the original Region oracle.",
        "oracle_impact": (
            "The reviewed changes do not alter the Region or Class relation facts "
            "required by this criterion."
        )
        if result == "APPLICABLE"
        else "The changed Region owner behavior alters a fact required by the criterion oracle.",
        "dependency_analysis": (
            "The Region model dependency is unchanged at the reviewed Product revision; "
            "all changed paths are individually classified."
        ),
        "reviewed_changes": reviewed_changes,
        "dependencies": [
            {
                "path": "src/region.py",
                "symbols": ["Region"],
                "purpose": "Typed Region owner model referenced by the native adapter.",
                "assessment": "AFFECTED_AND_COVERED" if dependency_changed else "UNCHANGED",
                "oracle_impact": (
                    "The changed dependency is included in the full path-level diff review."
                    if dependency_changed
                    else (
                        f"Blob SHA-256 at reviewed HEAD is {dep_hash}; "
                        "unchanged from accepted revision."
                    )
                ),
            }
        ],
        "evidence": [
            {
                "evidence_id": fixture["review_evidence_id"],
                "role": "review",
                "observation": (
                    "The criterion-specific review was performed against the exact derived diff."
                ),
            }
        ],
        "authorization_evidence_id": fixture.get(
            "authorization_id", execution_state.APPLICABILITY_REVALIDATION_EVIDENCE_ID
        ),
        "reviewer": "fixture reviewer",
        "future_watch_policy": future_watch_policy,
    }


def _execute_applicability_review(fixture: dict, payload: dict) -> dict:
    review_file = fixture["state_path"].parent / "review-input.json"
    review_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    with (
        patch.object(execution_state, "ROOT", fixture["product"]),
        patch.object(execution_state, "revision_fingerprints", side_effect=fixture["revision"]),
    ):
        return revalidate_acceptance_applicability(
            fixture["state_path"],
            payload,
            review_file=review_file,
            approval_file=fixture["approval"],
            expected_state_sha256=sha256_file(fixture["state_path"]),
        )


class ExecutionStateTests(unittest.TestCase):
    def test_product_blob_batch_matches_git_show_and_refuses_non_blobs(self):
        with temporary_directory() as root:
            product = root / "product"
            product.mkdir()
            (product / "nested").mkdir()
            (product / "binary.dat").write_bytes(b"\x00base\r\n")
            (product / "same content.txt").write_bytes(b"same bytes")
            (product / "nested" / "child.txt").write_text("child", encoding="utf-8")
            _git(product, "init", "--quiet")
            _git(product, "config", "user.email", "fixture@example.invalid")
            _git(product, "config", "user.name", "Fixture")
            _git(product, "add", "--", "binary.dat", "same content.txt", "nested/child.txt")
            _git(product, "commit", "--quiet", "-m", "first revision")
            base_head = _git(product, "rev-parse", "HEAD")

            (product / "binary.dat").write_bytes(b"\x00reviewed\x00")
            (product / "same-content.txt").write_bytes(b"same bytes")
            link_blob = (
                subprocess.run(
                    [
                        execution_state.GIT_EXECUTABLE,
                        "-C",
                        str(product),
                        "hash-object",
                        "-w",
                        "--stdin",
                    ],
                    input=b"binary.dat",
                    capture_output=True,
                    check=True,
                )
                .stdout.decode("ascii")
                .strip()
            )
            _git(
                product,
                "update-index",
                "--add",
                "--cacheinfo",
                f"120000,{link_blob},link-to-binary",
            )
            _git(
                product,
                "update-index",
                "--add",
                "--cacheinfo",
                f"160000,{base_head},git-submodule",
            )
            _git(product, "add", "--", "binary.dat", "same-content.txt")
            _git(product, "commit", "--quiet", "-m", "review revision")
            review_head = _git(product, "rev-parse", "HEAD")
            (product / "binary.dat").write_bytes(b"working tree only")

            pairs = [
                (base_head, "binary.dat"),
                (review_head, "binary.dat"),
                (review_head, "same-content.txt"),
                (review_head, "same content.txt"),
                (review_head, "link-to-binary"),
                (review_head, "git-submodule"),
                (review_head, "nested"),
                (review_head, "missing.dat"),
                (review_head, "binary.dat"),
            ]
            first = execution_state._product_blob_sha256_many(pairs, product)
            second = execution_state._product_blob_sha256_many(pairs, product)
            self.assertEqual(first, second)
            self.assertNotEqual(
                first[(base_head, "binary.dat")], first[(review_head, "binary.dat")]
            )
            self.assertEqual(
                first[(review_head, "same-content.txt")],
                first[(review_head, "same content.txt")],
            )
            self.assertEqual(
                first[(review_head, "link-to-binary")],
                hashlib.sha256(b"binary.dat").hexdigest(),
            )
            self.assertEqual(
                first[(review_head, "binary.dat")],
                hashlib.sha256(b"\x00reviewed\x00").hexdigest(),
            )
            self.assertEqual(
                execution_state._product_blob_sha256(review_head, "binary.dat", product),
                first[(review_head, "binary.dat")],
            )
            self.assertIsNone(first[(review_head, "nested")])
            self.assertIsNone(first[(review_head, "git-submodule")])
            self.assertIsNone(first[(review_head, "missing.dat")])

            for commit, path in dict.fromkeys(pairs):
                if path in {"nested", "git-submodule"}:
                    self.assertIsNone(first[(commit, path)])
                    continue
                shown = subprocess.run(
                    [
                        execution_state.GIT_EXECUTABLE,
                        "-C",
                        str(product),
                        "show",
                        f"{commit}:{path}",
                    ],
                    capture_output=True,
                    check=False,
                )
                expected = (
                    hashlib.sha256(shown.stdout).hexdigest() if shown.returncode == 0 else None
                )
                self.assertEqual(first[(commit, path)], expected, (commit, path))

    def test_product_diff_snapshot_is_idempotent_without_mutating_control_state(self):
        with temporary_directory() as root:
            fixture = _applicability_fixture(root)
            state_before = fixture["state_path"].read_bytes()
            run_git = execution_state.subprocess.run
            batch_reads = []

            def record_batch_reads(command, *args, **kwargs):
                if isinstance(command, (list, tuple)) and "cat-file" in command:
                    batch_reads.append(command)
                return run_git(command, *args, **kwargs)

            with patch.object(execution_state.subprocess, "run", side_effect=record_batch_reads):
                first = execution_state._product_diff_snapshot(
                    fixture["base_head"], fixture["current_head"], fixture["product"]
                )
                second = execution_state._product_diff_snapshot(
                    fixture["base_head"], fixture["current_head"], fixture["product"]
                )

            self.assertEqual(first, second)
            self.assertEqual(len(batch_reads), 2)
            self.assertEqual(fixture["state_path"].read_bytes(), state_before)

    def validate(self, state: dict) -> list[str]:
        return validate_state(
            state,
            product_ids={"ID1-001", "CS1-028"},
            operations_ids={"OPS-A-007", "OPS-A-011"},
            valid_wps={"V1/WP-08", "V1/WP-16", "V1/WP-17"},
        )

    def test_capability_evidence_gate_paths_are_narrowly_nonbehavioral(self):
        expected = {
            "tools/implementation_evidence.py",
            "tests/tooling/test_implementation_evidence.py",
            "tools/repo.py",
            "tests/tooling/test_repository.py",
        }
        self.assertTrue(expected <= execution_state.ACCEPTANCE_NON_BEHAVIORAL_PATHS)
        self.assertFalse(any(path.startswith("src/") for path in expected))

    def test_valid_state_separates_task_done_from_product_acceptance(self):
        self.assertEqual(self.validate(state_fixture()), [])

    def test_rejects_unknown_acceptance_and_work_package(self):
        state = state_fixture()
        state["tasks"][0]["acceptance_ids"] = ["ID1-999"]
        state["tasks"][0]["work_packages"] = ["WP-08"]
        errors = self.validate(state)
        self.assertTrue(any("unknown acceptance IDs" in error for error in errors))
        self.assertTrue(any("unknown work packages" in error for error in errors))

    def test_done_requires_evidence_and_blocked_requires_reopen_condition(self):
        done = state_fixture()
        done["tasks"][0]["evidence_ids"] = []
        self.assertTrue(any("DONE requires" in error for error in self.validate(done)))
        blocked = state_fixture()
        blocked["tasks"][0].update(state="BLOCKED", blocker={"cause": "license unavailable"})
        self.assertTrue(any("BLOCKED requires" in error for error in self.validate(blocked)))

    def test_done_requires_evidence_qualified_for_that_task(self):
        state = state_fixture()
        state["evidence"]["evidence-a"]["task_completion"] = "SUPPORT_ONLY"
        self.assertTrue(
            any("qualified for its exit oracle" in error for error in self.validate(state))
        )

    def test_execution_state_cannot_promote_product_acceptance(self):
        state = state_fixture()
        state["acceptance_statuses_changed"] = True
        self.assertTrue(any("guard must match" in error for error in self.validate(state)))

    def test_serializes_shared_mutation_and_allows_one_disjoint_pure_lane(self):
        state = state_fixture()
        base = dict(state["tasks"][0])
        state["tasks"] = [
            {**base, "work_id": "OPS-TASK-0001", "state": "ACTIVE"},
            {
                **base,
                "work_id": "OPS-TASK-0002",
                "state": "ACTIVE",
                "owner_groups": ["board-writer"],
            },
        ]
        self.assertTrue(
            any("More than one shared-contract" in error for error in self.validate(state))
        )
        state["tasks"][1].update(lane="independent_pure", owner_groups=["docs-only"])
        self.assertEqual(self.validate(state), [])
        state["tasks"][1]["owner_groups"] = ["identity"]
        self.assertTrue(
            any("overlaps the mutation owner" in error for error in self.validate(state))
        )

    def test_p0_identity_task_precedes_ready_feature(self):
        tasks = [
            {
                "work_id": "OPS-TASK-0008",
                "state": "READY",
                "priority": "P2",
                "lane": "mutation",
                "owner_groups": ["new-feature"],
            },
            {
                "work_id": "OPS-TASK-0005",
                "state": "READY",
                "priority": "P0",
                "lane": "mutation",
                "owner_groups": ["identity"],
            },
        ]
        self.assertEqual(next_ready_task(tasks)["work_id"], "OPS-TASK-0005")

    def test_dependency_keeps_shared_cset_after_identity_closure(self):
        tasks = [
            {
                "work_id": "OPS-TASK-0005",
                "state": "READY",
                "priority": "P0",
                "lane": "mutation",
                "owner_groups": ["identity"],
            },
            {
                "work_id": "OPS-TASK-0006",
                "state": "READY",
                "priority": "P0",
                "lane": "mutation",
                "owner_groups": ["shared-cset"],
                "depends_on": ["OPS-TASK-0005"],
            },
        ]
        self.assertEqual(next_ready_task(tasks)["work_id"], "OPS-TASK-0005")
        tasks[0]["state"] = "DONE"
        self.assertEqual(next_ready_task(tasks)["work_id"], "OPS-TASK-0006")

    def test_waiting_native_task_releases_lane_but_independent_owner_must_be_disjoint(self):
        tasks = [
            {
                "work_id": "OPS-TASK-0001",
                "state": "WAIT_NATIVE",
                "lane": "mutation",
                "owner_groups": ["identity"],
            },
            {
                "work_id": "OPS-TASK-0002",
                "state": "READY",
                "priority": "P1",
                "lane": "independent_pure",
                "owner_groups": ["docs"],
            },
        ]
        self.assertEqual(next_ready_task(tasks)["work_id"], "OPS-TASK-0002")
        tasks[1]["owner_groups"] = ["identity"]
        self.assertIsNone(next_ready_task(tasks))

    def test_identity_impact_requires_adversarial_l0_l1_l2_and_release_l3(self):
        plan = impact_plan("identity-ownership-comparator", release_candidate=True)
        self.assertTrue(any("adversarial" in item for item in plan["required_before_close"]["L0"]))
        self.assertTrue(plan["required_before_close"]["L1"])
        self.assertTrue(plan["required_before_close"]["L2"])
        self.assertTrue(plan["additional_release_gates"])

    def test_units_accuracy_impact_selects_catalog_regression_units(self):
        catalog = tomllib.loads(
            (ROOT / "tools/catalog/implementation.toml").read_text(encoding="utf-8")
        )
        expected = catalog["execution"]["allegro"]["native_regression_units"]
        plan = impact_plan("units-accuracy", release_candidate=True)
        self.assertEqual(plan["native_regression_units"], expected)
        self.assertEqual(len(plan["native_regression_units"]), 4)
        self.assertEqual(len(set(plan["native_regression_units"])), 4)
        self.assertTrue(plan["required_before_close"]["L1"])
        self.assertTrue(plan["required_before_close"]["L2"])
        self.assertEqual(impact_plan("documentation")["native_regression_units"], [])

    def test_docs_impact_does_not_launch_native_gate_and_unknown_fails_closed(self):
        plan = impact_plan("documentation", release_candidate=True)
        self.assertFalse(plan["required_before_close"]["L1"])
        self.assertFalse(plan["required_before_close"]["L2"])
        with self.assertRaises(ValueError):
            impact_plan("unclassified-change")

    def test_every_impact_category_has_l0_and_release_selection(self):
        expected = {
            "documentation",
            "parser-schema",
            "native-reader-writer",
            "identity-ownership-comparator",
            "units-accuracy",
            "max-extension",
            "capture",
            "harness",
        }
        from execution_state import IMPACT_GATES

        self.assertEqual(set(IMPACT_GATES), expected)
        for category in expected:
            plan = impact_plan(category, release_candidate=True)
            self.assertTrue(plan["required_before_close"]["L0"], category)
            self.assertTrue(plan["additional_release_gates"], category)

    def test_external_queue_read_uses_selected_product_files_and_unit_order(self):
        with temporary_directory() as root:
            state = runnable_state_fixture(root)
            product = root / "other checkout"
            catalog = product / "tools/catalog/implementation.toml"
            catalog.parent.mkdir(parents=True)
            catalog.write_text(
                "[execution.allegro]\nnative_regression_units = ['in', 'mm']\n",
                encoding="utf-8",
            )
            source = product / "src/length.py"
            source.parent.mkdir()
            source.write_bytes(b"length = 1\n")
            authority = state["authority"]
            revision = execution_state.revision_fingerprints(
                product, authority["product_spec_sha256"], authority["operations_spec_sha256"]
            )
            state["checkpoint"].update(revision_id=revision["revision"], fingerprints=revision)
            path = root / "state.json"
            path.write_text(json.dumps(state), encoding="utf-8")
            saved = path.read_bytes()

            def report():
                return execution_state._load_and_validate_state(
                    path, verify_evidence_hashes=True, product_root=product
                )[1]

            current = report()
            self.assertEqual((current["queue"], current["checkpoint"]), ("VALID", "CURRENT"))
            plan = impact_plan("units-accuracy", product_root=product)
            self.assertEqual(plan["native_regression_units"], ["in", "mm"])
            source.write_bytes(b"length = 2\n")
            stale = report()
            self.assertEqual((stale["queue"], stale["checkpoint"]), ("VALID", "STALE"))
            self.assertEqual(path.read_bytes(), saved)

    def test_checkpoint_is_invalidated_by_revision_change(self):
        checkpoint = {"revision_id": "revision-a"}
        self.assertEqual(checkpoint_status(checkpoint, "revision-a"), "CURRENT")
        self.assertEqual(checkpoint_status(checkpoint, "revision-b"), "STALE")

    def test_evidence_hash_mismatch_is_reported_without_modifying_the_file(self):
        with temporary_directory() as root:
            path = root / "evidence.json"
            path.write_text("original evidence", encoding="utf-8")
            state = state_fixture()
            state["evidence"]["evidence-a"]["path"] = str(path)
            errors = evidence_errors(state)
            self.assertTrue(any("hash mismatch" in error for error in errors))
            self.assertEqual(path.read_text(encoding="utf-8"), "original evidence")

    def test_checkpoint_state_publication_is_atomic_and_roundtrips(self):
        with temporary_directory() as root:
            path = root / "state.json"
            state = state_fixture()
            atomic_write_state(path, state)
            self.assertEqual(__import__("json").loads(path.read_text(encoding="utf-8")), state)
            self.assertEqual(list(root.glob("*.tmp")), [])

    def test_state_resolution_precedence_and_legacy_fallback(self):
        explicit = Path("explicit-state.json")
        control = Path.cwd() / "control-state.json"
        legacy = Path("legacy-state.json")
        self.assertEqual(
            resolve_state_path(
                explicit,
                environ={"PLAINEDA_OPS_STATE": str(control)},
                legacy_path=legacy,
            ),
            (explicit.absolute(), "explicit"),
        )
        self.assertEqual(
            resolve_state_path(
                None,
                environ={"PLAINEDA_OPS_STATE": str(control)},
                legacy_path=legacy,
            ),
            (control.absolute(), "control"),
        )
        self.assertEqual(
            resolve_state_path(None, environ={}, legacy_path=legacy),
            (legacy.absolute(), "legacy"),
        )
        with self.assertRaisesRegex(ValueError, "configured but empty"):
            resolve_state_path(None, environ={"PLAINEDA_OPS_STATE": " "}, legacy_path=legacy)
        with self.assertRaisesRegex(ValueError, "must be an absolute path"):
            resolve_state_path(
                None, environ={"PLAINEDA_OPS_STATE": "control/state.json"}, legacy_path=legacy
            )

    def test_all_state_commands_use_configured_control_and_explicit_override(self):
        with temporary_directory() as root:
            control_dir = root / "control"
            legacy_dir = root / "legacy"
            control_dir.mkdir()
            legacy_dir.mkdir()
            control = control_dir / "state.json"
            legacy = legacy_dir / "state.json"
            atomic_write_state(control, runnable_state_fixture(control_dir))
            atomic_write_state(legacy, runnable_state_fixture(legacy_dir))

            code, control_report = run_state_command(
                ["validate"], {"PLAINEDA_OPS_STATE": str(control)}
            )
            self.assertEqual(code, 2, control_report)
            self.assertEqual(control_report["queue"], "VALID")
            self.assertEqual(control_report["state_path"], str(control.absolute()))
            self.assertEqual(control_report["state_source"], "control")

            code, next_report = run_state_command(["next"], {"PLAINEDA_OPS_STATE": str(control)})
            self.assertEqual(code, 0, next_report)
            self.assertEqual(next_report["state_path"], str(control.absolute()))
            self.assertEqual(next_report["task"]["work_id"], "OPS-TASK-READY")

            code, explicit_report = run_state_command(
                ["validate", "--state", str(legacy)], {"PLAINEDA_OPS_STATE": str(control)}
            )
            self.assertEqual(code, 2, explicit_report)
            self.assertEqual(explicit_report["state_path"], str(legacy.absolute()))
            self.assertEqual(explicit_report["state_source"], "explicit")

            legacy_before = sha256_file(legacy)
            code, write_report = run_state_command(
                [
                    "checkpoint",
                    "--active-work-id",
                    "OPS-TASK-ACTIVE",
                    "--next-command",
                    "fixture next",
                    "--reason",
                    "verify the configured write destination",
                ],
                {"PLAINEDA_OPS_STATE": str(control)},
            )
            self.assertEqual(code, 0, write_report)
            self.assertEqual(write_report["state_path"], str(control.absolute()))
            self.assertEqual(write_report["state_source"], "control")
            self.assertEqual(sha256_file(legacy), legacy_before)
            saved = json.loads(control.read_text(encoding="utf-8"))
            self.assertEqual(saved["checkpoint"]["next_command"], "fixture next")
            self.assertEqual(
                saved["checkpoint"]["next_step_reason"],
                "verify the configured write destination",
            )

    def test_checkpoint_validates_once_under_lock_and_recovers_stale_checkpoint(self):
        with temporary_directory() as root:
            state_path = root / "control" / "state.json"
            state_path.parent.mkdir()
            atomic_write_state(state_path, runnable_state_fixture(state_path.parent))
            before = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(before["checkpoint"]["revision_id"], "stale-fixture-revision")

            with patch.object(
                execution_state,
                "_load_and_validate_state",
                wraps=execution_state._load_and_validate_state,
            ) as load_state:
                code, report = run_state_command(
                    [
                        "checkpoint",
                        "--active-work-id",
                        "OPS-TASK-ACTIVE",
                        "--next-command",
                        "resume fixture",
                        "--reason",
                        "replace the stale checkpoint with the current Product revision",
                    ],
                    {"PLAINEDA_OPS_STATE": str(state_path)},
                )

            self.assertEqual(code, 0, report)
            self.assertEqual(report["checkpoint"], "CURRENT")
            self.assertEqual(report["state_path"], str(state_path.absolute()))
            self.assertEqual(report["state_source"], "control")
            self.assertEqual(load_state.call_count, 1)
            saved = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["checkpoint"]["revision_id"], report["revision_id"])
            self.assertNotEqual(saved["checkpoint"]["revision_id"], "stale-fixture-revision")

    def test_checkpoint_rejects_invalid_control_without_mutation_or_fallback(self):
        with temporary_directory() as root:
            invalid = root / "invalid-control.json"
            invalid.write_text("{not json", encoding="utf-8")
            invalid_before = sha256_file(invalid)

            legacy = root / "legacy-state.json"
            atomic_write_state(legacy, runnable_state_fixture(root))
            legacy_before = sha256_file(legacy)

            code, report = run_state_command(
                [
                    "checkpoint",
                    "--active-work-id",
                    "OPS-TASK-ACTIVE",
                    "--next-command",
                    "must not run",
                    "--reason",
                    "an invalid configured Control must fail closed",
                ],
                {"PLAINEDA_OPS_STATE": str(invalid)},
            )

            self.assertEqual(code, 1)
            self.assertEqual(report["state_path"], str(invalid.absolute()))
            self.assertEqual(report["state_source"], "control")
            self.assertIn("cannot be read or parsed", report["errors"][0])
            self.assertEqual(sha256_file(invalid), invalid_before)
            self.assertEqual(sha256_file(legacy), legacy_before)

    def test_checkpoint_rejects_unknown_active_task_without_state_mutation(self):
        with temporary_directory() as root:
            control_dir = root / "control"
            control_dir.mkdir()
            state_path = control_dir / "state.json"
            atomic_write_state(state_path, runnable_state_fixture(control_dir))
            before = sha256_file(state_path)

            code, report = run_state_command(
                [
                    "checkpoint",
                    "--active-work-id",
                    "OPS-TASK-NOT-ACTIVE",
                    "--next-command",
                    "must not publish",
                    "--reason",
                    "only a current ACTIVE, WAIT_NATIVE, or REVIEW task can be checkpointed",
                ],
                {"PLAINEDA_OPS_STATE": str(state_path)},
            )

            self.assertEqual(code, 1)
            self.assertIn("--active-work-id must name", report["errors"][0])
            self.assertEqual(sha256_file(state_path), before)

    def test_configured_missing_or_invalid_control_fails_without_legacy_fallback(self):
        with temporary_directory() as root:
            legacy_dir = root / "legacy"
            legacy_dir.mkdir()
            legacy = legacy_dir / "state.json"
            atomic_write_state(legacy, runnable_state_fixture(legacy_dir))
            legacy_before = sha256_file(legacy)

            missing = root / "missing-control.json"
            code, missing_report = run_state_command(
                ["validate"], {"PLAINEDA_OPS_STATE": str(missing)}
            )
            self.assertEqual(code, 1)
            self.assertEqual(missing_report["state_path"], str(missing.absolute()))
            self.assertIn("no fallback", missing_report["errors"][0])
            self.assertFalse(missing.exists())

            invalid = root / "invalid-control.json"
            invalid.write_text("{not json", encoding="utf-8")
            code, invalid_report = run_state_command(["next"], {"PLAINEDA_OPS_STATE": str(invalid)})
            self.assertEqual(code, 1)
            self.assertEqual(invalid_report["state_path"], str(invalid.absolute()))
            self.assertIn("cannot be read or parsed", invalid_report["errors"][0])

            invalid_state = root / "invalid-state.json"
            invalid_state.write_text(json.dumps({"schema": "wrong"}), encoding="utf-8")
            code, semantic_report = run_state_command(
                ["validate"], {"PLAINEDA_OPS_STATE": str(invalid_state)}
            )
            self.assertEqual(code, 1)
            self.assertEqual(semantic_report["state_path"], str(invalid_state.absolute()))
            self.assertIn("authority object", semantic_report["errors"][0])
            self.assertEqual(sha256_file(legacy), legacy_before)

    def test_unconfigured_fallback_reads_legacy(self):
        with temporary_directory() as root:
            legacy_dir = root / "legacy"
            legacy_dir.mkdir()
            legacy = legacy_dir / "state.json"
            atomic_write_state(legacy, runnable_state_fixture(legacy_dir))
            with patch.object(execution_state, "LEGACY_STATE_PATH", legacy):
                code, report = run_state_command(["next"])
            self.assertEqual(code, 0, report)
            self.assertEqual(report["state_source"], "legacy")
            self.assertEqual(report["state_path"], str(legacy.absolute()))

    def test_missing_unconfigured_legacy_state_does_not_create_checkout_state(self):
        with temporary_directory() as root:
            absent_legacy = root / "checkout" / ".plaineda" / "ops-execution-state.json"
            with patch.object(execution_state, "LEGACY_STATE_PATH", absent_legacy):
                code, report = run_state_command(["next"])
            self.assertEqual(code, 1)
            self.assertEqual(report["state_source"], "legacy")
            self.assertEqual(report["state_path"], str(absent_legacy.absolute()))
            self.assertFalse(absent_legacy.parent.exists())

    def test_official_adjudication_records_one_authorized_criterion_and_preserves_others(self):
        with temporary_directory() as root:
            state_path, original, approval, matrix, applicable_path, evidence = acceptance_fixture(
                root
            )
            payload = acceptance_payload(original, matrix, applicable_path, evidence)
            decision_path = root / "decision.json"
            decision_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            before_hash = sha256_file(state_path)
            original_history = original["acceptance_snapshot"]["historical_status_counts"].copy()
            head = "a" * 40
            fingerprints = {"revision": "revision-fixture", "environment_details": {}}
            with (
                patch.object(execution_state, "ROOT", root),
                patch.object(execution_state, "product_head", return_value=head),
                patch.object(execution_state, "product_worktree_clean", return_value=True),
                patch.object(execution_state, "revision_fingerprints", return_value=fingerprints),
                patch("sys.stdout", new_callable=io.StringIO) as output,
            ):
                code = execution_state.main(
                    [
                        "adjudicate",
                        "--state",
                        str(state_path),
                        "--decision-file",
                        str(decision_path),
                        "--expected-state-sha256",
                        before_hash,
                        "--approval-file",
                        str(approval),
                    ]
                )
            self.assertEqual(code, 0, output.getvalue())
            saved = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(len(saved["acceptance_decisions"]), 1)
            self.assertEqual(saved["acceptance_decisions"][0]["criterion_id"], "TX1-001")
            self.assertEqual(saved["acceptance_decisions"][0]["previous_status"], "NOT_RUN")
            self.assertEqual(saved["acceptance_decisions"][0]["verdict"], "PASS")
            self.assertTrue(saved["acceptance_statuses_changed"])
            self.assertEqual(saved["acceptance_snapshot"]["current_revision_qualified"], 1)
            self.assertEqual(saved["acceptance_snapshot"]["new_product_passes"], 1)
            self.assertEqual(
                saved["acceptance_snapshot"]["historical_status_counts"], original_history
            )
            self.assertEqual(saved["acceptance_snapshot"]["release_state"], "RELEASE_HOLD")
            other_ids = {"TX1-003", "TX1-004", "REL1-011", "REL1-012", "REL1-014", "TX1-002"}
            self.assertFalse(
                other_ids & {event["criterion_id"] for event in saved["acceptance_decisions"]}
            )
            approval_id = execution_state.ACCEPTANCE_APPROVAL_EVIDENCE_ID
            approval_record = saved["evidence"][approval_id]
            self.assertEqual(approval_record["sha256"], sha256_file(Path(approval_record["path"])))
            self.assertEqual(
                approval_record["authorized_criteria"],
                sorted(execution_state.ACCEPTANCE_DECISION_IDS),
            )
            with (
                patch.object(execution_state, "ROOT", root),
                patch.object(execution_state, "product_head", return_value=head),
                patch.object(execution_state, "product_worktree_clean", return_value=True),
                patch.object(execution_state, "revision_fingerprints", return_value=fingerprints),
            ):
                _, report = execution_state._load_and_validate_state(
                    state_path, verify_evidence_hashes=True
                )
            self.assertEqual(report["queue"], "VALID", report["errors"])

    def test_rel1_013_authorization_is_scoped_and_kept_separate_from_rel1_018(self):
        with temporary_directory() as root:
            state_path, original, _, matrix, applicable_path, evidence = acceptance_fixture(root)
            approval = root / "rel1-013-approval.txt"
            approval.write_text(
                "## AUTORIZAÇÃO A — Adjudicar REL1-013\n"
                "Autorizo a avaliação formal individual de `REL1-013`.\n"
                "Se o oráculo completo estiver satisfeito, esta mensagem constitui minha "
                "autorização explícita para registrar PASS de `REL1-013`.\n"
                "## AUTORIZAÇÃO B — Intake REL1-018\n"
                "Aprovo criar e executar uma Task para `REL1-018`.\n",
                encoding="utf-8",
            )
            self.assertEqual(
                execution_state._parse_approved_ids(approval.read_text(encoding="utf-8")),
                {"REL1-013"},
            )
            payload = acceptance_payload(
                original,
                matrix,
                applicable_path,
                evidence,
                criterion_id="REL1-013",
            )
            head = "a" * 40
            fingerprints = {"revision": "revision-fixture", "environment_details": {}}
            before_hash = sha256_file(state_path)
            with (
                patch.object(execution_state, "ROOT", root),
                patch.object(execution_state, "product_head", return_value=head),
                patch.object(execution_state, "product_worktree_clean", return_value=True),
                patch.object(execution_state, "revision_fingerprints", return_value=fingerprints),
            ):
                result = adjudicate_acceptance(
                    state_path,
                    payload,
                    expected_state_sha256=before_hash,
                    approval_file=approval,
                )
            saved = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(result["criterion_id"], "REL1-013")
            self.assertEqual(result["status"], "PASS")
            self.assertEqual(
                saved["acceptance_decisions"][0]["approval_evidence_id"],
                execution_state.REL1_013_APPROVAL_EVIDENCE_ID,
            )
            self.assertEqual(
                saved["evidence"][execution_state.REL1_013_APPROVAL_EVIDENCE_ID][
                    "authorized_criteria"
                ],
                ["REL1-013"],
            )
            decided_ids = {item["criterion_id"] for item in saved["acceptance_decisions"]}
            self.assertNotIn("REL1-018", decided_ids)

            forbidden = acceptance_payload(
                original,
                matrix,
                applicable_path,
                evidence,
                criterion_id="REL1-018",
            )
            with (
                patch.object(execution_state, "ROOT", root),
                patch.object(execution_state, "product_head", return_value=head),
                patch.object(execution_state, "product_worktree_clean", return_value=True),
                patch.object(execution_state, "revision_fingerprints", return_value=fingerprints),
                self.assertRaisesRegex(ValueError, "does not cover this criterion"),
            ):
                adjudicate_acceptance(
                    state_path,
                    forbidden,
                    expected_state_sha256=sha256_file(state_path),
                    approval_file=approval,
                )

    def test_rel1_018_pass_authorization_is_exact_and_uses_official_adjudication(self):
        with temporary_directory() as root:
            state_path, original, _, matrix, applicable_path, evidence = acceptance_fixture(root)
            approval = root / "rel1-018-pass-approval.txt"
            approval.write_text(
                "### 1. AUTORIZAÇÃO — Adjudicação normativa de REL1-018\n"
                "Autorizo a avaliação formal de `REL1-018`, utilizando o mecanismo individual.\n"
                "Se o oráculo completo estiver demonstrado, autorizo expressamente registrar "
                "PASS individual "
                "para REL1-018 dentro do perfil comprovado.\n",
                encoding="utf-8",
            )
            payload = acceptance_payload(
                original,
                matrix,
                applicable_path,
                evidence,
                criterion_id="REL1-018",
            )
            decision_path = root / "rel1-018-decision.json"
            decision_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            before_hash = sha256_file(state_path)
            head = "a" * 40
            fingerprints = {"revision": "revision-fixture", "environment_details": {}}
            with (
                patch.object(execution_state, "ROOT", root),
                patch.object(execution_state, "product_head", return_value=head),
                patch.object(execution_state, "product_worktree_clean", return_value=True),
                patch.object(execution_state, "revision_fingerprints", return_value=fingerprints),
                patch("sys.stdout", new_callable=io.StringIO) as output,
            ):
                code = execution_state.main(
                    [
                        "adjudicate",
                        "--state",
                        str(state_path),
                        "--decision-file",
                        str(decision_path),
                        "--expected-state-sha256",
                        before_hash,
                        "--approval-file",
                        str(approval),
                    ]
                )
            self.assertEqual(code, 0, output.getvalue())
            saved = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(len(saved["acceptance_decisions"]), 1)
            decision = saved["acceptance_decisions"][0]
            self.assertEqual(decision["criterion_id"], "REL1-018")
            self.assertEqual(decision["verdict"], "PASS")
            self.assertEqual(
                decision["approval_evidence_id"],
                execution_state.REL1_018_APPROVAL_EVIDENCE_ID,
            )
            authorization = saved["evidence"][execution_state.REL1_018_APPROVAL_EVIDENCE_ID]
            self.assertEqual(authorization["authorized_criteria"], ["REL1-018"])
            self.assertEqual(authorization["authorized_verdicts"], ["PASS"])
            self.assertEqual(saved["acceptance_snapshot"]["release_state"], "RELEASE_HOLD")

            unauthorized = approval.read_text(encoding="utf-8").replace(
                "PASS individual para REL1-018", "PASS individual para REL1-018 e TX1-001"
            )
            with self.assertRaisesRegex(ValueError, "unexpected criterion scope"):
                execution_state._parse_approved_ids(unauthorized)

    def test_int1_002_authorization_is_exact_and_excludes_other_ids(self):
        approval = int1_002_approval_text()
        self.assertEqual(
            execution_state._parse_approved_ids(approval),
            {"INT1-002"},
        )
        self.assertEqual(
            execution_state._approval_evidence_id({"INT1-002"}),
            execution_state.INT1_002_APPROVAL_EVIDENCE_ID,
        )

        in_scope_extra_id = approval.replace(
            "limitado ao perfil demonstrado.",
            "limitado ao perfil demonstrado. INT1-005",
            1,
        )
        with self.assertRaisesRegex(ValueError, "unexpected criterion scope"):
            execution_state._parse_approved_ids(in_scope_extra_id)

        without_conditional_pass = approval.replace(
            "Se todas as condições estiverem satisfeitas, autorizo registrar PASS individual "
            "para `INT1-002`, limitado ao perfil demonstrado.\n",
            "A decisão permanece NOT_RUN.\n",
        )
        with self.assertRaisesRegex(ValueError, "exact bounded scope"):
            execution_state._parse_approved_ids(without_conditional_pass)

        with self.assertRaisesRegex(ValueError, "exact authorized criterion set"):
            execution_state._approval_evidence_id({"INT1-002", "INT1-005"})

    def test_int1_005_chat_authorization_is_exact_and_keeps_its_provenance(self):
        approval = int1_005_approval_text()
        self.assertEqual(execution_state._parse_approved_ids(approval), {"INT1-005"})
        self.assertEqual(
            execution_state._approval_evidence_id({"INT1-005"}),
            execution_state.INT1_005_APPROVAL_EVIDENCE_ID,
        )

        without_pass = int1_005_approval_text(include_pass=False)
        with self.assertRaisesRegex(ValueError, "exact bounded scope"):
            execution_state._parse_approved_ids(without_pass)

        with_other_id = int1_005_approval_text(extra_id="INT1-002")
        with self.assertRaisesRegex(ValueError, "unexpected criterion scope"):
            execution_state._parse_approved_ids(with_other_id)

        without_transcript_label = int1_005_approval_text(include_transcript_label=False)
        with self.assertRaisesRegex(ValueError, "transcription provenance"):
            execution_state._parse_approved_ids(without_transcript_label)

        with self.assertRaisesRegex(ValueError, "exact authorized criterion set"):
            execution_state._approval_evidence_id({"INT1-005", "INT1-002"})

    def test_int1_004_authorization_is_conditional_and_scoped_to_its_section(self):
        approval = int1_004_approval_text()
        self.assertEqual(execution_state._parse_approved_ids(approval), {"INT1-004"})
        self.assertEqual(
            execution_state._approval_evidence_id({"INT1-004"}),
            execution_state.INT1_004_APPROVAL_EVIDENCE_ID,
        )

        without_pass = int1_004_approval_text(include_pass=False)
        with self.assertRaisesRegex(ValueError, "exact bounded scope"):
            execution_state._parse_approved_ids(without_pass)

        without_extension = int1_004_approval_text(include_extension=False)
        with self.assertRaisesRegex(ValueError, "exact bounded scope"):
            execution_state._parse_approved_ids(without_extension)

        with_other_id = int1_004_approval_text(extra_id="INT1-005")
        with self.assertRaisesRegex(ValueError, "unexpected criterion scope"):
            execution_state._parse_approved_ids(with_other_id)

        with self.assertRaisesRegex(ValueError, "exact authorized criterion set"):
            execution_state._approval_evidence_id({"INT1-004", "INT1-005"})

    def test_int1_004_official_adjudication_preserves_prior_events_and_release_hold(self):
        extra = (
            (
                "INT1-004",
                "WP-16,WP-17",
                "Source canonical de normal e debug coincide para mesmo estado",
                "semantic source equality",
            ),
        )
        with temporary_directory() as root:
            state_path, original, prior_approval, matrix, applicable_path, evidence = (
                acceptance_fixture(root, additional_criteria=extra)
            )
            approval = root / "int1-004-authorization.txt"
            approval.write_text(int1_004_approval_text(), encoding="utf-8")
            head = "a" * 40
            fingerprints = {"revision": "revision-fixture", "environment_details": {}}
            with (
                patch.object(execution_state, "ROOT", root),
                patch.object(execution_state, "product_head", return_value=head),
                patch.object(execution_state, "product_worktree_clean", return_value=True),
                patch.object(execution_state, "revision_fingerprints", return_value=fingerprints),
            ):
                prior_payload = acceptance_payload(
                    original, matrix, applicable_path, evidence, criterion_id="TX1-001"
                )
                adjudicate_acceptance(
                    state_path,
                    prior_payload,
                    expected_state_sha256=sha256_file(state_path),
                    approval_file=prior_approval,
                )
                before = json.loads(state_path.read_text(encoding="utf-8"))
                prior_event = json.loads(json.dumps(before["acceptance_decisions"][0]))
                payload = acceptance_payload(
                    before, matrix, applicable_path, evidence, criterion_id="INT1-004"
                )
                decision_file = root / "int1-004-decision.json"
                decision_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                before_hash = sha256_file(state_path)
                with patch("sys.stdout", new_callable=io.StringIO) as output:
                    code = execution_state.main(
                        [
                            "adjudicate",
                            "--state",
                            str(state_path),
                            "--decision-file",
                            str(decision_file),
                            "--expected-state-sha256",
                            before_hash,
                            "--approval-file",
                            str(approval),
                        ]
                    )
                self.assertEqual(code, 0, output.getvalue())
                saved = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertEqual(
                    [item["criterion_id"] for item in saved["acceptance_decisions"]],
                    ["TX1-001", "INT1-004"],
                )
                self.assertEqual(saved["acceptance_decisions"][0], prior_event)
                self.assertEqual(saved["acceptance_decisions"][1]["verdict"], "PASS")
                self.assertEqual(
                    saved["acceptance_decisions"][1]["approval_evidence_id"],
                    execution_state.INT1_004_APPROVAL_EVIDENCE_ID,
                )
                authorization = saved["evidence"][execution_state.INT1_004_APPROVAL_EVIDENCE_ID]
                self.assertEqual(authorization["authorized_criteria"], ["INT1-004"])
                self.assertEqual(authorization["authorized_verdicts"], ["PASS"])
                self.assertEqual(saved["acceptance_snapshot"]["release_state"], "RELEASE_HOLD")
                self.assertEqual(saved["acceptance_snapshot"]["current_revision_qualified"], 2)

                unchanged_hash = sha256_file(state_path)
                replay = adjudicate_acceptance(
                    state_path,
                    payload,
                    expected_state_sha256=before_hash,
                    approval_file=approval,
                )
                self.assertTrue(replay["idempotent_replay"])
                self.assertEqual(sha256_file(state_path), unchanged_hash)

    def test_int1_005_official_adjudication_preserves_prior_events_and_guards(self):
        with temporary_directory() as root:
            state_path, original, prior_approval, matrix, applicable_path, evidence = (
                acceptance_fixture(root)
            )
            approval = root / "int1-005-chat-authorization-transcript.txt"
            approval.write_text(int1_005_approval_text(), encoding="utf-8")
            head = "a" * 40
            fingerprints = {"revision": "revision-fixture", "environment_details": {}}
            with (
                patch.object(execution_state, "ROOT", root),
                patch.object(execution_state, "product_head", return_value=head),
                patch.object(execution_state, "product_worktree_clean", return_value=True),
                patch.object(execution_state, "revision_fingerprints", return_value=fingerprints),
            ):
                prior_payload = acceptance_payload(
                    original, matrix, applicable_path, evidence, criterion_id="TX1-001"
                )
                adjudicate_acceptance(
                    state_path,
                    prior_payload,
                    expected_state_sha256=sha256_file(state_path),
                    approval_file=prior_approval,
                )

                before = json.loads(state_path.read_text(encoding="utf-8"))
                before_hash = sha256_file(state_path)
                prior_event = json.loads(json.dumps(before["acceptance_decisions"][0]))
                payload = acceptance_payload(
                    before, matrix, applicable_path, evidence, criterion_id="INT1-005"
                )
                decision_file = root / "int1-005-decision.json"
                decision_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                with patch("sys.stdout", new_callable=io.StringIO) as output:
                    code = execution_state.main(
                        [
                            "adjudicate",
                            "--state",
                            str(state_path),
                            "--decision-file",
                            str(decision_file),
                            "--expected-state-sha256",
                            before_hash,
                            "--approval-file",
                            str(approval),
                        ]
                    )
                self.assertEqual(code, 0, output.getvalue())
                saved = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertEqual(
                    [item["criterion_id"] for item in saved["acceptance_decisions"]],
                    ["TX1-001", "INT1-005"],
                )
                self.assertEqual(saved["acceptance_decisions"][0], prior_event)
                self.assertEqual(saved["acceptance_decisions"][1]["verdict"], "PASS")
                self.assertEqual(
                    saved["acceptance_decisions"][1]["approval_evidence_id"],
                    execution_state.INT1_005_APPROVAL_EVIDENCE_ID,
                )
                authorization = saved["evidence"][execution_state.INT1_005_APPROVAL_EVIDENCE_ID]
                self.assertEqual(authorization["authorized_criteria"], ["INT1-005"])
                self.assertEqual(authorization["authorized_verdicts"], ["PASS"])
                self.assertIn("not an original attachment", authorization["binding_note"])
                self.assertEqual(saved["acceptance_snapshot"]["release_state"], "RELEASE_HOLD")
                self.assertEqual(saved["acceptance_snapshot"]["current_revision_qualified"], 2)

                unchanged_hash = sha256_file(state_path)
                replay = adjudicate_acceptance(
                    state_path,
                    payload,
                    expected_state_sha256=before_hash,
                    approval_file=approval,
                )
                self.assertTrue(replay["idempotent_replay"])
                self.assertEqual(sha256_file(state_path), unchanged_hash)

                forbidden = acceptance_payload(
                    saved, matrix, applicable_path, evidence, criterion_id="INT1-002"
                )
                with self.assertRaisesRegex(ValueError, "does not cover this criterion"):
                    adjudicate_acceptance(
                        state_path,
                        forbidden,
                        expected_state_sha256=unchanged_hash,
                        approval_file=approval,
                    )

    def test_int1_002_official_adjudication_preserves_previous_decisions_and_guards(self):
        with temporary_directory() as root:
            state_path, original, prior_approval, matrix, applicable_path, evidence = (
                acceptance_fixture(root)
            )
            approval = root / "int1-002-authorization.txt"
            approval.write_text(int1_002_approval_text(), encoding="utf-8")
            head = "a" * 40
            fingerprints = {"revision": "revision-fixture", "environment_details": {}}
            with (
                patch.object(execution_state, "ROOT", root),
                patch.object(execution_state, "product_head", return_value=head),
                patch.object(execution_state, "product_worktree_clean", return_value=True),
                patch.object(execution_state, "revision_fingerprints", return_value=fingerprints),
            ):
                prior_payload = acceptance_payload(
                    original, matrix, applicable_path, evidence, criterion_id="TX1-001"
                )
                adjudicate_acceptance(
                    state_path,
                    prior_payload,
                    expected_state_sha256=sha256_file(state_path),
                    approval_file=prior_approval,
                )

                before = json.loads(state_path.read_text(encoding="utf-8"))
                before_hash = sha256_file(state_path)
                prior_event = json.loads(json.dumps(before["acceptance_decisions"][0]))
                original_history = before["acceptance_snapshot"]["historical_status_counts"].copy()
                matrix_hash = sha256_file(matrix)
                payload = acceptance_payload(
                    before, matrix, applicable_path, evidence, criterion_id="INT1-002"
                )
                decision_file = root / "int1-002-decision.json"
                decision_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                with patch("sys.stdout", new_callable=io.StringIO) as output:
                    code = execution_state.main(
                        [
                            "adjudicate",
                            "--state",
                            str(state_path),
                            "--decision-file",
                            str(decision_file),
                            "--expected-state-sha256",
                            before_hash,
                            "--approval-file",
                            str(approval),
                        ]
                    )
                self.assertEqual(code, 0, output.getvalue())
                saved = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertEqual(
                    [item["criterion_id"] for item in saved["acceptance_decisions"]],
                    ["TX1-001", "INT1-002"],
                )
                self.assertEqual(saved["acceptance_decisions"][0], prior_event)
                self.assertEqual(saved["acceptance_decisions"][1]["verdict"], "PASS")
                self.assertEqual(
                    saved["acceptance_decisions"][1]["approval_evidence_id"],
                    execution_state.INT1_002_APPROVAL_EVIDENCE_ID,
                )
                auth_record = saved["evidence"][execution_state.INT1_002_APPROVAL_EVIDENCE_ID]
                self.assertEqual(auth_record["authorized_criteria"], ["INT1-002"])
                self.assertEqual(auth_record["authorized_verdicts"], ["PASS"])
                self.assertEqual(
                    saved["acceptance_snapshot"]["historical_status_counts"], original_history
                )
                self.assertEqual(saved["acceptance_snapshot"]["release_state"], "RELEASE_HOLD")
                self.assertEqual(saved["acceptance_snapshot"]["current_revision_qualified"], 2)
                self.assertEqual(sha256_file(matrix), matrix_hash)

                unchanged_hash = sha256_file(state_path)
                replay = adjudicate_acceptance(
                    state_path,
                    payload,
                    expected_state_sha256=before_hash,
                    approval_file=approval,
                )
                self.assertTrue(replay["idempotent_replay"])
                self.assertEqual(sha256_file(state_path), unchanged_hash)

                forbidden_payload = acceptance_payload(
                    saved, matrix, applicable_path, evidence, criterion_id="INT1-005"
                )
                with self.assertRaisesRegex(ValueError, "does not cover this criterion"):
                    adjudicate_acceptance(
                        state_path,
                        forbidden_payload,
                        expected_state_sha256=unchanged_hash,
                        approval_file=approval,
                    )

    def test_int1_002_rejects_incomplete_or_untrusted_evidence_and_revision(self):
        with temporary_directory() as root:
            state_path, original, _, matrix, applicable_path, evidence = acceptance_fixture(root)
            approval = root / "int1-002-authorization.txt"
            approval.write_text(int1_002_approval_text(), encoding="utf-8")
            head = "a" * 40
            fingerprints = {"revision": "revision-fixture", "environment_details": {}}
            base_payload = acceptance_payload(
                original, matrix, applicable_path, evidence, criterion_id="INT1-002"
            )
            before_hash = sha256_file(state_path)

            def reject(
                payload: dict,
                pattern: str,
                *,
                clean: bool = True,
                authorization_path: Path | None = None,
            ) -> None:
                with (
                    patch.object(execution_state, "ROOT", root),
                    patch.object(execution_state, "product_head", return_value=head),
                    patch.object(execution_state, "product_worktree_clean", return_value=clean),
                    patch.object(
                        execution_state, "revision_fingerprints", return_value=fingerprints
                    ),
                    self.assertRaisesRegex(ValueError, pattern),
                ):
                    adjudicate_acceptance(
                        state_path,
                        payload,
                        expected_state_sha256=before_hash,
                        approval_file=authorization_path or approval,
                    )
                self.assertEqual(sha256_file(state_path), before_hash)

            missing = json.loads(json.dumps(base_payload))
            missing["evidence"][0]["evidence_id"] = "EVIDENCE-ABSENT"
            reject(missing, "not registered")

            tampered = json.loads(json.dumps(base_payload))
            positive_id = tampered["evidence"][0]["evidence_id"]
            positive_path = Path(original["evidence"][positive_id]["path"])
            positive_bytes = positive_path.read_bytes()
            positive_path.write_bytes(b"tampered evidence\n")
            try:
                reject(tampered, "hash mismatch")
            finally:
                positive_path.write_bytes(positive_bytes)

            incompatible = json.loads(json.dumps(base_payload))
            incompatible["product_revision_id"] = "older-product-revision"
            reject(incompatible, "incompatible with the current checkout")
            reject(base_payload, "must be clean", clean=False)

            wrong_authorization = root / "rel1-018-authorization.txt"
            wrong_authorization.write_text(
                "### 1. AUTORIZAÇÃO — Adjudicação normativa de REL1-018\n"
                "Autorizo a avaliação formal de `REL1-018`, utilizando o mecanismo individual.\n"
                "Se o oráculo completo estiver demonstrado, autorizo expressamente registrar "
                "PASS individual para REL1-018 dentro do perfil comprovado.\n",
                encoding="utf-8",
            )
            reject(
                base_payload,
                "does not cover this criterion",
                authorization_path=wrong_authorization,
            )

            incomplete = json.loads(json.dumps(base_payload))
            incomplete["oracle_results"].pop("negative")
            reject(incomplete, "Positive and applicable negative oracle results")
            self.assertFalse((state_path.parent / "vault").exists())

    def test_int1_002_concurrent_distinct_writers_reject_the_stale_transition(self):
        with temporary_directory() as root:
            state_path, original, _, matrix, applicable_path, evidence = acceptance_fixture(root)
            approval = root / "int1-002-authorization.txt"
            approval.write_text(int1_002_approval_text(), encoding="utf-8")
            payload_a = acceptance_payload(
                original, matrix, applicable_path, evidence, criterion_id="INT1-002"
            )
            payload_b = json.loads(json.dumps(payload_a))
            payload_b["reason"] = "A competing writer supplied a different adjudication record."
            expected_hash = sha256_file(state_path)
            head = "a" * 40
            fingerprints = {"revision": "revision-fixture", "environment_details": {}}

            def submit(payload: dict) -> dict | str:
                try:
                    return adjudicate_acceptance(
                        state_path,
                        payload,
                        expected_state_sha256=expected_hash,
                        approval_file=approval,
                    )
                except ValueError as exc:
                    return str(exc)

            with (
                patch.object(execution_state, "ROOT", root),
                patch.object(execution_state, "product_head", return_value=head),
                patch.object(execution_state, "product_worktree_clean", return_value=True),
                patch.object(execution_state, "revision_fingerprints", return_value=fingerprints),
                ThreadPoolExecutor(max_workers=2) as executor,
            ):
                outcomes = list(executor.map(submit, [payload_a, payload_b]))

            successes = [item for item in outcomes if isinstance(item, dict)]
            failures = [item for item in outcomes if isinstance(item, str)]
            self.assertEqual(len(successes), 1, outcomes)
            self.assertEqual(len(failures), 1, outcomes)
            self.assertIn("Concurrent OPS state change detected", failures[0])
            saved = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(len(saved["acceptance_decisions"]), 1)
            self.assertEqual(saved["acceptance_decisions"][0]["criterion_id"], "INT1-002")
            self.assertEqual(saved["acceptance_snapshot"]["release_state"], "RELEASE_HOLD")

    def test_acceptance_remains_current_on_descendant_only_for_unchanged_reviewed_behavior(self):
        with temporary_directory() as root:
            behavior_path = root / "behavior.py"
            behavior_path.write_text("observed behavior\n", encoding="utf-8")
            behavior_hash = sha256_file(behavior_path)
            event = {
                "verdict": "PASS",
                "product_revision": {"head": "a" * 40},
                "applicability": {
                    "paths_reviewed": [
                        {"path": "tools/execution_state.py", "sha256": "0" * 64},
                        {"path": "behavior.py", "sha256": behavior_hash},
                    ]
                },
            }
            descendant = "b" * 40
            with (
                patch.object(execution_state, "_product_commit_is_ancestor", return_value=True),
                patch.object(
                    execution_state, "_product_paths_unchanged", return_value=True
                ) as path_check,
            ):
                self.assertTrue(
                    execution_state.acceptance_applies_to_product_revision(event, descendant, root)
                )
                self.assertEqual(
                    execution_state.acceptance_qualified_count([event], descendant, root), 1
                )
                self.assertEqual(path_check.call_count, 2)
                self.assertEqual(path_check.call_args.args[2], ["behavior.py"])

            with (
                patch.object(execution_state, "_product_commit_is_ancestor", return_value=True),
                patch.object(
                    execution_state,
                    "_product_paths_unchanged",
                    return_value=False,
                ),
            ):
                self.assertFalse(
                    execution_state.acceptance_applies_to_product_revision(event, descendant, root)
                )
                self.assertEqual(
                    execution_state.acceptance_qualified_count([event], descendant, root), 0
                )

            with (
                patch.object(execution_state, "_product_commit_is_ancestor", return_value=False),
            ):
                self.assertFalse(
                    execution_state.acceptance_applies_to_product_revision(event, descendant, root)
                )

    def test_applicability_review_is_append_only_idempotent_and_preserves_all_seven_decisions(self):
        with temporary_directory() as root:
            fixture = _applicability_fixture(root, seven_decisions=True)
            before = json.loads(fixture["state_path"].read_text(encoding="utf-8"))
            original_history = before["acceptance_decisions"]
            original_counts = before["acceptance_snapshot"]["historical_status_counts"].copy()
            payload = _applicability_review_input(fixture)
            first = _execute_applicability_review(fixture, payload)
            self.assertEqual(first["result"], "APPLICABLE")
            self.assertFalse(first["idempotent_replay"])
            after_first_hash = sha256_file(fixture["state_path"])
            replay = _execute_applicability_review(fixture, payload)
            self.assertTrue(replay["idempotent_replay"])
            self.assertEqual(replay["review_id"], first["review_id"])
            self.assertEqual(sha256_file(fixture["state_path"]), after_first_hash)

            saved = json.loads(fixture["state_path"].read_text(encoding="utf-8"))
            self.assertEqual(saved["acceptance_decisions"], original_history)
            self.assertEqual(len(saved["acceptance_decisions"]), 7)
            self.assertEqual(
                saved["acceptance_snapshot"]["historical_status_counts"], original_counts
            )
            self.assertEqual(saved["acceptance_snapshot"]["new_product_passes"], 7)
            self.assertEqual(saved["acceptance_snapshot"]["current_revision_qualified"], 1)
            self.assertEqual(saved["acceptance_snapshot"]["release_state"], "RELEASE_HOLD")
            self.assertEqual(len(saved["acceptance_applicability_reviews"]), 1)
            self.assertEqual(saved["acceptance_applicability_reviews"][0]["result"], "APPLICABLE")
            self.assertEqual(
                saved["acceptance_applicability_reviews"][0]["authorization"][
                    "authorized_verdicts"
                ],
                [],
            )

            fixture["development_tool"].write_text(
                "# later internal bookkeeping change\n", encoding="utf-8"
            )
            _git(fixture["product"], "add", "--", "tools/execution_state.py")
            _git(fixture["product"], "commit", "--quiet", "-m", "later internal tooling change")
            region_event = next(
                item for item in saved["acceptance_decisions"] if item["criterion_id"] == "REL1-011"
            )
            with patch.object(execution_state, "ROOT", fixture["product"]):
                self.assertTrue(
                    execution_state.acceptance_applies_to_product_revision(
                        region_event,
                        _git(fixture["product"], "rev-parse", "HEAD"),
                        fixture["product"],
                        saved["acceptance_applicability_reviews"],
                    )
                )

            unrelated = fixture["product"] / "unrelated.py"
            unrelated.write_text("UNRELATED = True\n", encoding="utf-8")
            _git(fixture["product"], "add", "--", "unrelated.py")
            _git(fixture["product"], "commit", "--quiet", "-m", "unrelated descendant change")
            with patch.object(execution_state, "ROOT", fixture["product"]):
                self.assertTrue(
                    execution_state.acceptance_applies_to_product_revision(
                        region_event,
                        _git(fixture["product"], "rev-parse", "HEAD"),
                        fixture["product"],
                        saved["acceptance_applicability_reviews"],
                    )
                )
            fixture["dependency"].write_text("class Region: changed\n", encoding="utf-8")
            _git(fixture["product"], "add", "--", "src/region.py")
            _git(fixture["product"], "commit", "--quiet", "-m", "change watched dependency")
            with patch.object(execution_state, "ROOT", fixture["product"]):
                self.assertFalse(
                    execution_state.acceptance_applies_to_product_revision(
                        region_event,
                        _git(fixture["product"], "rev-parse", "HEAD"),
                        fixture["product"],
                        saved["acceptance_applicability_reviews"],
                    )
                )

    def test_applicability_review_suspends_when_a_reviewed_oracle_changes(self):
        with temporary_directory() as root:
            fixture = _applicability_fixture(root)
            payload = _applicability_review_input(
                fixture,
                result="NOT_APPLICABLE",
                change_assessment="ORACLE_CHANGED",
            )
            result = _execute_applicability_review(fixture, payload)
            self.assertEqual(result["result"], "NOT_APPLICABLE")
            saved = json.loads(fixture["state_path"].read_text(encoding="utf-8"))
            self.assertEqual(saved["acceptance_snapshot"]["current_revision_qualified"], 0)
            self.assertEqual(saved["acceptance_decisions"], fixture["original_decisions"])
            self.assertEqual(saved["acceptance_snapshot"]["release_state"], "RELEASE_HOLD")

    def test_oracle_scoped_future_watch_excludes_outside_paths_but_keeps_dependencies(self):
        with temporary_directory() as root:
            fixture = _applicability_fixture(root)
            payload = _applicability_review_input(
                fixture,
                future_watch_policy="oracle-dependencies-v1",
            )
            result = _execute_applicability_review(fixture, payload)
            self.assertEqual(result["result"], "APPLICABLE")
            saved = json.loads(fixture["state_path"].read_text(encoding="utf-8"))
            review = saved["acceptance_applicability_reviews"][-1]
            watched = {item["path"] for item in review["watch_paths"]}
            self.assertEqual(watched, {"src/region.py"})

            fixture["reviewed"].write_text(
                "REGION_SUPPORT = 'later unrelated display value'\n", encoding="utf-8"
            )
            _git(fixture["product"], "add", "--", "port.py")
            _git(fixture["product"], "commit", "--quiet", "-m", "change outside-oracle path")
            event = next(
                item for item in saved["acceptance_decisions"] if item["criterion_id"] == "REL1-011"
            )
            with patch.object(execution_state, "ROOT", fixture["product"]):
                self.assertTrue(
                    execution_state.acceptance_applies_to_product_revision(
                        event,
                        _git(fixture["product"], "rev-parse", "HEAD"),
                        fixture["product"],
                        saved["acceptance_applicability_reviews"],
                    )
                )

            fixture["dependency"].write_text("class Region: changed dependency\n", encoding="utf-8")
            _git(fixture["product"], "add", "--", "src/region.py")
            _git(fixture["product"], "commit", "--quiet", "-m", "change watched oracle dependency")
            with patch.object(execution_state, "ROOT", fixture["product"]):
                self.assertFalse(
                    execution_state.acceptance_applies_to_product_revision(
                        event,
                        _git(fixture["product"], "rev-parse", "HEAD"),
                        fixture["product"],
                        saved["acceptance_applicability_reviews"],
                    )
                )

    def test_oracle_scoped_future_watch_keeps_changed_equivalent_paths(self):
        with temporary_directory() as root:
            fixture = _applicability_fixture(root)
            payload = _applicability_review_input(
                fixture,
                change_assessment="ORACLE_EQUIVALENT",
                future_watch_policy="oracle-dependencies-v1",
            )
            _execute_applicability_review(fixture, payload)
            saved = json.loads(fixture["state_path"].read_text(encoding="utf-8"))
            review = saved["acceptance_applicability_reviews"][-1]
            watched = {item["path"] for item in review["watch_paths"]}
            self.assertEqual(watched, {"port.py", "src/region.py"})

            fixture["reviewed"].write_text(
                "REGION_SUPPORT = 'changed after equivalent review'\n", encoding="utf-8"
            )
            _git(fixture["product"], "add", "--", "port.py")
            _git(fixture["product"], "commit", "--quiet", "-m", "change reviewed oracle path")
            event = next(
                item for item in saved["acceptance_decisions"] if item["criterion_id"] == "REL1-011"
            )
            with patch.object(execution_state, "ROOT", fixture["product"]):
                self.assertFalse(
                    execution_state.acceptance_applies_to_product_revision(
                        event,
                        _git(fixture["product"], "rev-parse", "HEAD"),
                        fixture["product"],
                        saved["acceptance_applicability_reviews"],
                    )
                )

    def test_task155_authorization_revalidates_only_existing_pass_without_mutating_history(self):
        with temporary_directory() as root:
            fixture = _task155_applicability_fixture(root)
            original_decisions = json.loads(json.dumps(fixture["original_decisions"]))
            payload = _applicability_review_input(fixture)

            result = _execute_applicability_review(fixture, payload)

            self.assertEqual(result["result"], "APPLICABLE")
            saved = json.loads(fixture["state_path"].read_text(encoding="utf-8"))
            self.assertEqual(saved["acceptance_decisions"], original_decisions)
            self.assertEqual(len(saved["acceptance_decisions"]), 7)
            self.assertEqual(len(saved["acceptance_applicability_reviews"]), 1)
            event = saved["acceptance_applicability_reviews"][0]
            self.assertEqual(event["criterion_id"], "TX1-001")
            self.assertEqual(
                event["authorization"]["evidence_id"],
                execution_state.TASK155_APPLICABILITY_EVIDENCE_ID,
            )
            self.assertEqual(event["authorization"]["authorized_verdicts"], [])
            self.assertEqual(saved["acceptance_snapshot"]["release_state"], "RELEASE_HOLD")
            self.assertEqual(
                saved["evidence"][event["diff"]["evidence_id"]]["supports_work_ids"],
                ["OPS-TASK-0155"],
            )
            self.assertEqual(
                saved["evidence"][event["review_record"]["evidence_id"]]["supports_work_ids"],
                ["OPS-TASK-0155"],
            )

    def test_task155_authorization_rejects_scope_expansion_and_unlisted_criterion(self):
        with temporary_directory() as root:
            fixture = _task155_applicability_fixture(root)
            state = json.loads(fixture["state_path"].read_text(encoding="utf-8"))
            authorization_id = execution_state.TASK155_APPLICABILITY_EVIDENCE_ID

            with self.assertRaisesRegex(ValueError, "does not permit this criterion or action"):
                execution_state._validate_applicability_authorization(
                    state,
                    "TX1-002",
                    authorization_evidence_id=authorization_id,
                )

            state["evidence"][authorization_id]["authorized_criteria"].append("TX1-002")
            with self.assertRaisesRegex(ValueError, "does not permit this criterion or action"):
                execution_state._validate_applicability_authorization(
                    state,
                    "TX1-001",
                    authorization_evidence_id=authorization_id,
                )

    def test_task168_authorization_is_limited_to_the_eleven_existing_pass_ids(self):
        with temporary_directory() as root:
            authorization_id = execution_state.TASK168_APPLICABILITY_EVIDENCE_ID
            scope = execution_state.APPLICABILITY_REVALIDATION_AUTHORIZATIONS[authorization_id]
            source = "\n".join(scope["required_phrases"]) + "\n"
            approval = root / "task168-authorization.txt"
            approval.write_text(source, encoding="utf-8")
            digest = sha256_file(approval)
            state = {
                "evidence": {
                    authorization_id: {
                        "authorized_actions": ["REVALIDATE_APPLICABILITY"],
                        "authorized_criteria": sorted(scope["criteria"]),
                        "authorized_verdicts": [],
                        "kind": "USER_AUTHORIZATION",
                        "path": str(approval),
                        "revision_id": f"user-authorization:{digest}",
                        "sha256": digest,
                        "supports_work_ids": ["OPS-TASK-0168"],
                        "task_completion": "SUPPORT_ONLY",
                    }
                }
            }
            for criterion_id in execution_state.TASK168_APPLICABILITY_CRITERIA:
                record, resolved = execution_state._validate_applicability_authorization(
                    state,
                    criterion_id,
                    approval,
                    authorization_id,
                )
                self.assertEqual(record["sha256"], digest)
                self.assertEqual(resolved, approval)
            with self.assertRaisesRegex(ValueError, "does not permit this criterion or action"):
                execution_state._validate_applicability_authorization(
                    state,
                    "TX1-002",
                    approval,
                    authorization_id,
                )

    def test_applicability_review_official_cli_uses_the_explicit_state_destination(self):
        with temporary_directory() as root:
            fixture = _applicability_fixture(root)
            payload = _applicability_review_input(fixture)
            review_file = fixture["state_path"].parent / "cli-review.json"
            review_file.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            with (
                patch.object(execution_state, "ROOT", fixture["product"]),
                patch.object(
                    execution_state, "revision_fingerprints", side_effect=fixture["revision"]
                ),
            ):
                code, report = run_state_command(
                    [
                        "revalidate-applicability",
                        "--state",
                        str(fixture["state_path"]),
                        "--review-file",
                        str(review_file),
                        "--expected-state-sha256",
                        sha256_file(fixture["state_path"]),
                        "--approval-file",
                        str(fixture["approval"]),
                    ]
                )
            self.assertEqual(code, 0, report)
            self.assertEqual(report["state_source"], "explicit")
            self.assertEqual(report["criterion_id"], "REL1-011")
            self.assertEqual(report["result"], "APPLICABLE")

    def test_applicability_review_covers_changed_indirect_dependency(self):
        with temporary_directory() as root:
            fixture = _applicability_fixture(root)
            fixture["dependency"].write_text(
                "class Region: oracle behavior changed\n", encoding="utf-8"
            )
            _git(fixture["product"], "add", "--", "src/region.py")
            _git(fixture["product"], "commit", "--quiet", "-m", "change Region model dependency")
            fixture["current_head"] = _git(fixture["product"], "rev-parse", "HEAD")
            payload = _applicability_review_input(
                fixture,
                result="NOT_APPLICABLE",
                change_assessment="ORACLE_CHANGED",
            )
            dependency_review = next(
                item for item in payload["reviewed_changes"] if item["path"] == "src/region.py"
            )
            self.assertEqual(dependency_review["assessment"], "ORACLE_CHANGED")
            result = _execute_applicability_review(fixture, payload)
            self.assertEqual(result["result"], "NOT_APPLICABLE")
            saved = json.loads(fixture["state_path"].read_text(encoding="utf-8"))
            self.assertIn(
                "src/region.py",
                {
                    item["path"]
                    for item in saved["acceptance_applicability_reviews"][0]["diff"][
                        "changed_paths"
                    ]
                },
            )
            self.assertEqual(saved["acceptance_snapshot"]["current_revision_qualified"], 0)

    def test_applicability_review_rejects_incomplete_diff_and_altered_or_missing_evidence(self):
        with temporary_directory() as root:
            fixture = _applicability_fixture(root)
            before = sha256_file(fixture["state_path"])
            incomplete = _applicability_review_input(fixture, include_all_paths=False)
            with (
                patch.object(execution_state, "ROOT", fixture["product"]),
                patch.object(
                    execution_state, "revision_fingerprints", side_effect=fixture["revision"]
                ),
                self.assertRaisesRegex(ValueError, "coverage is incomplete"),
            ):
                review_file = fixture["state_path"].parent / "incomplete-review.json"
                review_file.write_text(json.dumps(incomplete), encoding="utf-8")
                revalidate_acceptance_applicability(
                    fixture["state_path"],
                    incomplete,
                    review_file=review_file,
                    approval_file=fixture["approval"],
                    expected_state_sha256=before,
                )
            self.assertEqual(sha256_file(fixture["state_path"]), before)

            payload = _applicability_review_input(fixture)
            review_evidence = fixture["state"]["evidence"][fixture["review_evidence_id"]]
            Path(review_evidence["path"]).write_text("tampered evidence\n", encoding="utf-8")
            with (
                patch.object(execution_state, "ROOT", fixture["product"]),
                patch.object(
                    execution_state, "revision_fingerprints", side_effect=fixture["revision"]
                ),
                self.assertRaisesRegex(ValueError, "hash mismatch"),
            ):
                review_file = fixture["state_path"].parent / "tampered-evidence-review.json"
                review_file.write_text(json.dumps(payload), encoding="utf-8")
                revalidate_acceptance_applicability(
                    fixture["state_path"],
                    payload,
                    review_file=review_file,
                    approval_file=fixture["approval"],
                    expected_state_sha256=before,
                )
            self.assertEqual(sha256_file(fixture["state_path"]), before)

            Path(review_evidence["path"]).unlink()
            with (
                patch.object(execution_state, "ROOT", fixture["product"]),
                patch.object(
                    execution_state, "revision_fingerprints", side_effect=fixture["revision"]
                ),
                self.assertRaisesRegex(ValueError, "missing or has a hash mismatch"),
            ):
                revalidate_acceptance_applicability(
                    fixture["state_path"],
                    payload,
                    review_file=review_file,
                    approval_file=fixture["approval"],
                    expected_state_sha256=before,
                )
            self.assertEqual(sha256_file(fixture["state_path"]), before)

    def test_applicability_review_rejects_dirty_divergent_and_unauthorized_operations(self):
        with temporary_directory() as root:
            fixture = _applicability_fixture(root)
            payload = _applicability_review_input(fixture)
            before = sha256_file(fixture["state_path"])
            wrong_approval = fixture["state_path"].parent / "wrong-approval.txt"
            wrong_approval.write_text("not the approved authorization\n", encoding="utf-8")
            review_file = fixture["state_path"].parent / "review-input.json"
            review_file.write_text(json.dumps(payload), encoding="utf-8")
            with (
                patch.object(execution_state, "ROOT", fixture["product"]),
                patch.object(
                    execution_state, "revision_fingerprints", side_effect=fixture["revision"]
                ),
                self.assertRaisesRegex(ValueError, "differs from the registered source"),
            ):
                revalidate_acceptance_applicability(
                    fixture["state_path"],
                    payload,
                    review_file=review_file,
                    approval_file=wrong_approval,
                    expected_state_sha256=before,
                )
            self.assertEqual(sha256_file(fixture["state_path"]), before)

            state = json.loads(fixture["state_path"].read_text(encoding="utf-8"))
            authorization_id = execution_state.APPLICABILITY_REVALIDATION_EVIDENCE_ID
            authorized_record = json.loads(json.dumps(state["evidence"][authorization_id]))
            state["evidence"][authorization_id]["authorized_actions"] = []
            atomic_write_state(fixture["state_path"], state)
            insufficient_hash = sha256_file(fixture["state_path"])
            with (
                patch.object(execution_state, "ROOT", fixture["product"]),
                patch.object(
                    execution_state, "revision_fingerprints", side_effect=fixture["revision"]
                ),
                self.assertRaisesRegex(ValueError, "does not permit this criterion or action"),
            ):
                revalidate_acceptance_applicability(
                    fixture["state_path"],
                    payload,
                    review_file=review_file,
                    approval_file=fixture["approval"],
                    expected_state_sha256=insufficient_hash,
                )
            self.assertEqual(sha256_file(fixture["state_path"]), insufficient_hash)
            state["evidence"][authorization_id] = authorized_record
            atomic_write_state(fixture["state_path"], state)
            before = sha256_file(fixture["state_path"])

            fixture["reviewed"].write_text("UNCOMMITTED = True\n", encoding="utf-8")
            with (
                patch.object(execution_state, "ROOT", fixture["product"]),
                patch.object(
                    execution_state, "revision_fingerprints", side_effect=fixture["revision"]
                ),
                self.assertRaisesRegex(ValueError, "worktree must be clean"),
            ):
                revalidate_acceptance_applicability(
                    fixture["state_path"],
                    payload,
                    review_file=review_file,
                    approval_file=fixture["approval"],
                    expected_state_sha256=before,
                )
            fixture["reviewed"].write_text(
                "REGION_SUPPORT = 'reviewed display value'\n", encoding="utf-8"
            )

        with temporary_directory() as root:
            fixture = _applicability_fixture(root)
            payload = _applicability_review_input(fixture)
            review_file = fixture["state_path"].parent / "review-input.json"
            review_file.write_text(json.dumps(payload), encoding="utf-8")
            _git(fixture["product"], "checkout", "--orphan", "divergent")
            _git(fixture["product"], "add", "--", "port.py", "src/region.py")
            _git(fixture["product"], "commit", "--quiet", "-m", "unrelated root")
            with (
                patch.object(execution_state, "ROOT", fixture["product"]),
                patch.object(
                    execution_state, "revision_fingerprints", side_effect=fixture["revision"]
                ),
                self.assertRaisesRegex(ValueError, "must descend from the accepted revision"),
            ):
                revalidate_acceptance_applicability(
                    fixture["state_path"],
                    payload,
                    review_file=review_file,
                    approval_file=fixture["approval"],
                    expected_state_sha256=sha256_file(fixture["state_path"]),
                )

    def test_incompatible_concurrent_applicability_reviews_cannot_both_commit(self):
        with temporary_directory() as root:
            fixture = _applicability_fixture(root)
            applicable = _applicability_review_input(fixture)
            not_applicable = _applicability_review_input(
                fixture,
                result="NOT_APPLICABLE",
                change_assessment="ORACLE_CHANGED",
            )
            review_files = []
            for name, payload in (("review-a.json", applicable), ("review-b.json", not_applicable)):
                path = fixture["state_path"].parent / name
                path.write_text(json.dumps(payload), encoding="utf-8")
                review_files.append(path)
            initial_hash = sha256_file(fixture["state_path"])

            def submit(payload: dict, review_file: Path) -> dict | str:
                try:
                    return revalidate_acceptance_applicability(
                        fixture["state_path"],
                        payload,
                        review_file=review_file,
                        approval_file=fixture["approval"],
                        expected_state_sha256=initial_hash,
                    )
                except ValueError as exc:
                    return str(exc)

            with (
                patch.object(execution_state, "ROOT", fixture["product"]),
                patch.object(
                    execution_state, "revision_fingerprints", side_effect=fixture["revision"]
                ),
                ThreadPoolExecutor(max_workers=2) as executor,
            ):
                outcomes = list(
                    executor.map(
                        lambda args: submit(*args),
                        [(applicable, review_files[0]), (not_applicable, review_files[1])],
                    )
                )
            successes = [
                item
                for item in outcomes
                if isinstance(item, dict) and not item["idempotent_replay"]
            ]
            failures = [item for item in outcomes if isinstance(item, str)]
            self.assertEqual(len(successes), 1, outcomes)
            self.assertEqual(len(failures), 1, outcomes)
            self.assertIn("incompatible applicability review", failures[0])
            saved = json.loads(fixture["state_path"].read_text(encoding="utf-8"))
            self.assertEqual(len(saved["acceptance_applicability_reviews"]), 1)
            self.assertEqual(saved["acceptance_decisions"], fixture["original_decisions"])
            self.assertEqual(saved["acceptance_snapshot"]["release_state"], "RELEASE_HOLD")

    def test_adjudication_rejects_missing_authority_evidence_and_incompatible_revision(self):
        head = "a" * 40
        fingerprints = {"revision": "revision-fixture", "environment_details": {}}
        with temporary_directory() as root:
            state_path, original, approval, matrix, applicable_path, evidence = acceptance_fixture(
                root
            )
            payload = acceptance_payload(original, matrix, applicable_path, evidence)
            before_hash = sha256_file(state_path)
            rejected_approval = root / "not-an-approval.txt"
            rejected_approval.write_text("No approval is present here.", encoding="utf-8")
            with (
                patch.object(execution_state, "ROOT", root),
                patch.object(execution_state, "product_head", return_value=head),
                patch.object(execution_state, "product_worktree_clean", return_value=True),
                patch.object(execution_state, "revision_fingerprints", return_value=fingerprints),
                self.assertRaisesRegex(ValueError, "approval evidence"),
            ):
                adjudicate_acceptance(
                    state_path,
                    payload,
                    expected_state_sha256=before_hash,
                    approval_file=rejected_approval,
                )
            self.assertEqual(sha256_file(state_path), before_hash)
            self.assertFalse((state_path.parent / "vault").exists())

            with (
                patch.object(execution_state, "ROOT", root),
                patch.object(execution_state, "product_head", return_value=head),
                patch.object(execution_state, "product_worktree_clean", return_value=True),
                patch.object(execution_state, "revision_fingerprints", return_value=fingerprints),
                self.assertRaisesRegex(ValueError, "incompatible with the current checkout"),
            ):
                incompatible = dict(payload)
                incompatible["product_revision_id"] = "old-revision"
                adjudicate_acceptance(
                    state_path,
                    incompatible,
                    expected_state_sha256=before_hash,
                    approval_file=approval,
                )
            self.assertEqual(sha256_file(state_path), before_hash)

    def test_adjudication_rejects_a_dirty_product_worktree(self):
        head = "a" * 40
        fingerprints = {"revision": "revision-fixture", "environment_details": {}}
        with temporary_directory() as root:
            state_path, original, approval, matrix, applicable_path, evidence = acceptance_fixture(
                root
            )
            payload = acceptance_payload(original, matrix, applicable_path, evidence)
            before_hash = sha256_file(state_path)
            with (
                patch.object(execution_state, "ROOT", root),
                patch.object(execution_state, "product_head", return_value=head),
                patch.object(execution_state, "product_worktree_clean", return_value=False),
                patch.object(execution_state, "revision_fingerprints", return_value=fingerprints),
                self.assertRaisesRegex(
                    ValueError,
                    "Product worktree must be clean so the decision binds a committed revision",
                ),
            ):
                adjudicate_acceptance(
                    state_path,
                    payload,
                    expected_state_sha256=before_hash,
                    approval_file=approval,
                )
            self.assertEqual(sha256_file(state_path), before_hash)
            self.assertFalse((state_path.parent / "vault").exists())

    def test_adjudication_rejects_missing_or_hash_mismatched_evidence(self):
        head = "a" * 40
        fingerprints = {"revision": "revision-fixture", "environment_details": {}}
        with temporary_directory() as root:
            state_path, original, approval, matrix, applicable_path, evidence = acceptance_fixture(
                root
            )
            before_hash = sha256_file(state_path)
            payload = acceptance_payload(original, matrix, applicable_path, evidence)
            missing = json.loads(json.dumps(payload))
            missing["evidence"][0]["evidence_id"] = "EVIDENCE-ABSENT"
            with (
                patch.object(execution_state, "ROOT", root),
                patch.object(execution_state, "product_head", return_value=head),
                patch.object(execution_state, "product_worktree_clean", return_value=True),
                patch.object(execution_state, "revision_fingerprints", return_value=fingerprints),
                self.assertRaisesRegex(ValueError, "not registered"),
            ):
                adjudicate_acceptance(
                    state_path, missing, expected_state_sha256=before_hash, approval_file=approval
                )
            evidence_path = Path(
                original["evidence"][payload["evidence"][0]["evidence_id"]]["path"]
            )
            evidence_path.write_text("tampered after registration\n", encoding="utf-8")
            with (
                patch.object(execution_state, "ROOT", root),
                patch.object(execution_state, "product_head", return_value=head),
                patch.object(execution_state, "product_worktree_clean", return_value=True),
                patch.object(execution_state, "revision_fingerprints", return_value=fingerprints),
                self.assertRaisesRegex(ValueError, "hash mismatch"),
            ):
                adjudicate_acceptance(
                    state_path, payload, expected_state_sha256=before_hash, approval_file=approval
                )
            self.assertEqual(sha256_file(state_path), before_hash)
            self.assertFalse((state_path.parent / "vault").exists())

    def test_adjudication_is_idempotent_and_rejects_a_concurrent_stale_writer(self):
        head = "a" * 40
        fingerprints = {"revision": "revision-fixture", "environment_details": {}}
        with temporary_directory() as root:
            state_path, original, approval, matrix, applicable_path, evidence = acceptance_fixture(
                root
            )
            initial_hash = sha256_file(state_path)
            first_payload = acceptance_payload(original, matrix, applicable_path, evidence)
            with (
                patch.object(execution_state, "ROOT", root),
                patch.object(execution_state, "product_head", return_value=head),
                patch.object(execution_state, "product_worktree_clean", return_value=True),
                patch.object(execution_state, "revision_fingerprints", return_value=fingerprints),
            ):
                first = adjudicate_acceptance(
                    state_path,
                    first_payload,
                    expected_state_sha256=initial_hash,
                    approval_file=approval,
                )
                replay = adjudicate_acceptance(
                    state_path,
                    first_payload,
                    expected_state_sha256=initial_hash,
                    approval_file=approval,
                )
                self.assertFalse(first["idempotent_replay"])
                self.assertTrue(replay["idempotent_replay"])
                self.assertEqual(first["decision_id"], replay["decision_id"])
                after_first = sha256_file(state_path)
                second_payload = acceptance_payload(
                    original, matrix, applicable_path, evidence, criterion_id="REL1-011"
                )
                with ThreadPoolExecutor(max_workers=2) as executor:
                    futures = [
                        executor.submit(
                            adjudicate_acceptance,
                            state_path,
                            second_payload,
                            expected_state_sha256=after_first,
                            approval_file=approval,
                        ),
                        executor.submit(
                            adjudicate_acceptance,
                            state_path,
                            acceptance_payload(
                                original, matrix, applicable_path, evidence, criterion_id="REL1-012"
                            ),
                            expected_state_sha256=after_first,
                            approval_file=approval,
                        ),
                    ]
                    outcomes = []
                    for future in futures:
                        try:
                            outcomes.append(future.result())
                        except ValueError as exc:
                            outcomes.append(str(exc))
            successes = [
                item
                for item in outcomes
                if isinstance(item, dict) and not item["idempotent_replay"]
            ]
            failures = [item for item in outcomes if isinstance(item, str)]
            self.assertEqual(len(successes), 1, outcomes)
            self.assertEqual(len(failures), 1, outcomes)
            self.assertIn("Concurrent OPS state change", failures[0])
            saved = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(len(saved["acceptance_decisions"]), 2)
            self.assertEqual(saved["acceptance_snapshot"]["current_revision_qualified"], 2)
            self.assertEqual(
                saved["acceptance_snapshot"]["historical_status_counts"],
                original["acceptance_snapshot"]["historical_status_counts"],
            )
            self.assertEqual(saved["acceptance_snapshot"]["release_state"], "RELEASE_HOLD")

    def test_v1_amendment_overlays_only_its_row_and_binds_source_hashes(self):
        with temporary_directory() as root:
            matrix = root / "matrix.csv"
            owner = root / "owner-decision.md"
            amendment_path = root / "amendment.json"
            owner.write_text("Explicit owner decision\n", encoding="utf-8")
            matrix.write_text(
                "id,acceptance,oracle,initial_status\n"
                'ID1-012,"old acceptance","old oracle","NOT_RUN"\n',
                encoding="utf-8",
            )
            matrix_hash = sha256_file(matrix)
            owner_hash = sha256_file(owner)
            product_hash = "a" * 64
            amendment = {
                "schema": "plaineda/v1-specification-amendment/1",
                "amendment_id": "V1-AMD-TEST",
                "contract_id": "PlainEDA SPEC V1 AUDITADO 2026-10-26",
                "source_product_spec_sha256": product_hash,
                "source_matrix": {"path": str(matrix), "sha256": matrix_hash},
                "owner_decision": {"path": str(owner), "sha256": owner_hash},
                "criterion_overrides": {
                    "ID1-012": {
                        "source_row": {
                            "acceptance": "old acceptance",
                            "oracle": "old oracle",
                            "initial_status": "NOT_RUN",
                        },
                        "effective_row": {
                            "acceptance": "effective acceptance",
                            "oracle": "effective oracle",
                            "initial_status": "NOT_RUN",
                        },
                    }
                },
            }
            amendment_path.write_text(json.dumps(amendment), encoding="utf-8")
            amendment_hash = sha256_file(amendment_path)
            index = {
                "specifications": {"product": {"sha256": product_hash}},
                "matrix_sha256": {"matrix.csv": matrix_hash},
                "product_acceptance": [{"id": "ID1-012", "source_file": str(matrix)}],
                "normative_amendments": [
                    {
                        "amendment_id": "V1-AMD-TEST",
                        "path": str(amendment_path),
                        "sha256": amendment_hash,
                        "affected_criteria": ["ID1-012"],
                    }
                ],
            }

            row, actual_matrix_hash, actual_amendment_hash = execution_state._load_acceptance_row(
                index, "ID1-012"
            )
            self.assertTrue(execution_state._is_adjudicable_acceptance_id("ID1-012", index))
            self.assertFalse(execution_state._is_adjudicable_acceptance_id("ID1-999", index))
            self.assertFalse(execution_state._is_adjudicable_acceptance_id("TX1-002", index))
            self.assertEqual(row["acceptance"], "effective acceptance")
            self.assertEqual(row["oracle"], "effective oracle")
            self.assertEqual(row["initial_status"], "NOT_RUN")
            self.assertEqual(actual_matrix_hash, matrix_hash)
            self.assertEqual(actual_amendment_hash, amendment_hash)
            original_index = json.loads(json.dumps(index))
            self.assertEqual(index, original_index)

            broken = json.loads(json.dumps(amendment))
            broken["criterion_overrides"]["ID1-012"]["source_row"]["oracle"] = "wrong oracle"
            amendment_path.write_text(json.dumps(broken), encoding="utf-8")
            index["normative_amendments"][0]["sha256"] = sha256_file(amendment_path)
            with self.assertRaisesRegex(ValueError, "does not narrowly match"):
                execution_state._load_normative_amendments(index)

            amendment_path.write_text(json.dumps(amendment), encoding="utf-8")
            index["normative_amendments"][0]["sha256"] = sha256_file(amendment_path)

            amendment_path.write_text(
                json.dumps({**amendment, "rationale": "changed"}), encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "fingerprint changed"):
                execution_state._load_acceptance_row(index, "ID1-012")

            index["normative_amendments"][0]["path"] = str(root / "missing-amendment.json")
            with self.assertRaisesRegex(ValueError, "missing, duplicated, or linked"):
                execution_state._load_normative_amendments(index)


if __name__ == "__main__":
    unittest.main()
