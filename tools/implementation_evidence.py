"""Validate evidence bindings for promoted implementation capabilities."""

from __future__ import annotations

import ast
import hashlib
import json
import re
import subprocess
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, cast

from implementation_catalog import (
    CONTROL_EVIDENCE_FIELD,
    PROOF_ROLES,
    AuditResult,
    audit_local,
    file_sha256,
    is_link,
)
from implementation_catalog import (
    DIMENSIONS as DIMENSIONS,
)

ROLE_REVIEW_SCHEMA = "plaineda/capability-role-review/1"
ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class ControlContext:
    """One explicitly selected external Control ledger and its trusted root."""

    state_path: Path
    root: Path
    state: dict[str, Any]


def _control_file(value: object, context: ControlContext) -> tuple[Path | None, str | None]:
    """Resolve one ledger path only inside the explicitly selected Control repository."""
    if not isinstance(value, str) or not value:
        return None, "Control evidence path is missing"
    candidate = Path(value)
    if not candidate.is_absolute():
        return None, "Control evidence path must be absolute in the ledger"
    try:
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(context.root.resolve(strict=True))
    except (OSError, ValueError):
        return None, "Control evidence path is missing or escapes the Control repository"
    current = candidate
    while current != context.root:
        if is_link(current):
            return None, "Control evidence path traverses a symlink or junction"
        current = current.parent
    if not resolved.is_file():
        return None, "Control evidence path is not an ordinary file"
    return resolved, None


def _load_control_context(state_path: Path) -> tuple[ControlContext | None, str | None]:
    """Load external Control explicitly; never discover or fall back to Product state."""
    try:
        supplied = state_path.absolute()
        if any(is_link(part) for part in (supplied, *supplied.parents)):
            return None, "Control state path traverses a symlink or junction"
        resolved = supplied.resolve(strict=True)
        if resolved.name != "ops-execution-state.json" or resolved.parent.name != "control":
            return None, "Control evidence requires control/ops-execution-state.json"
        root = resolved.parent.parent
        if is_link(resolved) or is_link(resolved.parent) or is_link(root):
            return None, "Control state path traverses a symlink or junction"
        state = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
        return None, "Explicit Control state is missing or invalid JSON"
    if (
        not isinstance(state, dict)
        or cast(dict[str, Any], state).get("schema") != "plaineda/ops-execution-state/1"
        or not isinstance(cast(dict[str, Any], state).get("evidence"), dict)
        or not isinstance(cast(dict[str, Any], state).get("tasks"), list)
    ):
        return None, "Explicit Control state does not match the existing OPS ledger schema"
    return ControlContext(resolved, root, cast(dict[str, Any], state)), None


def _control_evidence(
    context: ControlContext, evidence_id: object, errors: list[str], location: str
) -> tuple[dict[str, Any] | None, Path | None]:
    if not isinstance(evidence_id, str) or not evidence_id:
        errors.append(f"{location}: Control evidence ID is invalid")
        return None, None
    record = context.state["evidence"].get(evidence_id)
    if not isinstance(record, dict):
        errors.append(f"{location}: dangling Control evidence ID {evidence_id}")
        return None, None
    record = cast(dict[str, Any], record)
    path, path_error = _control_file(record.get("path"), context)
    if path_error is not None or path is None:
        errors.append(f"{location}: {path_error}")
        return None, None
    expected = record.get("sha256")
    if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
        errors.append(f"{location}: Control evidence has an invalid SHA-256")
        return record, path
    if file_sha256(path) != expected:
        errors.append(f"{location}: Control evidence hash mismatch for {evidence_id}")
        return record, path
    if not isinstance(record.get("kind"), str) or not record.get("kind"):
        errors.append(f"{location}: Control evidence kind is missing")
    supported = record.get("supports_work_ids")
    tasks = {
        cast(dict[str, Any], task).get("work_id")
        for task in context.state["tasks"]
        if isinstance(task, dict)
    }
    if (
        not isinstance(supported, list)
        or not supported
        or any(work_id not in tasks for work_id in cast(list[Any], supported))
    ):
        errors.append(f"{location}: Control evidence has no valid OPS task binding")
    return record, path


def _current_product_head(root: Path) -> tuple[str | None, str | None]:
    git = "git"
    try:
        head = subprocess.run(
            [git, "-C", str(root), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        ).stdout.strip()
        status = subprocess.run(
            [git, "-C", str(root), "status", "--porcelain"],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return None, "Product HEAD could not be read for applicability"
    if status:
        return head, "Product worktree is not clean for current-HEAD evidence review"
    return head, None


def _verify_native_artifacts(
    proof: dict[str, Any],
    reference: dict[str, Any],
    profile: str,
    context: ControlContext,
    product_root: Path,
    applicability_revision: str,
    errors: list[str],
    location: str,
) -> None:
    artifacts = proof.get("artifacts")
    required = {
        "bundle_evidence_id",
        "manifest_evidence_id",
        "product_revision_evidence_id",
        "native_report_evidence_id",
        "native_test_evidence_id",
        "test_member",
        "profile_member",
    }
    if not isinstance(artifacts, dict) or not required <= set(cast(dict[str, Any], artifacts)):
        errors.append(f"{location}: native proof lacks its bundle, manifest, profile or run links")
        return
    artifacts = cast(dict[str, Any], artifacts)
    records: dict[str, tuple[dict[str, Any] | None, Path | None]] = {}
    for key in (
        "bundle_evidence_id",
        "manifest_evidence_id",
        "product_revision_evidence_id",
        "native_report_evidence_id",
        "native_test_evidence_id",
    ):
        identity = artifacts[key]
        record, path = _control_evidence(context, identity, errors, location)
        records[key] = (record, path)
    bundle_record, bundle_path = records["bundle_evidence_id"]
    manifest_record, manifest_path = records["manifest_evidence_id"]
    product_revision_record, product_revision_path = records["product_revision_evidence_id"]
    report_record, report_path = records["native_report_evidence_id"]
    test_record, test_path = records["native_test_evidence_id"]
    if not all(
        (
            bundle_record,
            bundle_path,
            manifest_record,
            manifest_path,
            product_revision_record,
            product_revision_path,
            report_record,
            report_path,
            test_record,
            test_path,
        )
    ):
        return
    bundle_record = cast(dict[str, Any], bundle_record)
    bundle_path = cast(Path, bundle_path)
    manifest_record = cast(dict[str, Any], manifest_record)
    manifest_path = cast(Path, manifest_path)
    product_revision_record = cast(dict[str, Any], product_revision_record)
    product_revision_path = cast(Path, product_revision_path)
    report_record = cast(dict[str, Any], report_record)
    report_path = cast(Path, report_path)
    test_record = cast(dict[str, Any], test_record)
    test_path = cast(Path, test_path)
    if bundle_record.get("kind") != "NATIVE_VERIFICATION_BUNDLE":
        errors.append(f"{location}: bundle reference has the wrong evidence kind")
    if manifest_record.get("kind") != "VERIFICATION_ARTIFACT_MANIFEST":
        errors.append(f"{location}: manifest reference has the wrong evidence kind")
    if product_revision_record.get("kind") != "PRODUCT_REVISION_MANIFEST":
        errors.append(f"{location}: Product revision reference has the wrong evidence kind")
    if report_record.get("kind") != "NATIVE_CHARACTERIZATION":
        errors.append(f"{location}: native profile reference has the wrong evidence kind")
    if test_record.get("kind") != "NATIVE_PUBLIC_BUILD_EXTRACT_GEN2_RESULT":
        errors.append(f"{location}: native test reference has the wrong evidence kind")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        product_revision = json.loads(product_revision_path.read_text(encoding="utf-8"))
        native_report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        errors.append(f"{location}: native report or artifact manifest is invalid")
        return
    if not all(isinstance(value, dict) for value in (manifest, product_revision, native_report)):
        errors.append(f"{location}: native report and manifest roots must be objects")
        return
    manifest = cast(dict[str, Any], manifest)
    product_revision = cast(dict[str, Any], product_revision)
    native_report = cast(dict[str, Any], native_report)
    bundle_digest = bundle_record.get("sha256")
    bundle_work_ids = bundle_record.get("supports_work_ids")
    if (
        manifest.get("schema") != "plaineda/task-evidence-bundle/1"
        or manifest.get("bundle_sha256") != bundle_digest
        or not isinstance(bundle_work_ids, list)
        or manifest.get("work_id") not in bundle_work_ids
    ):
        errors.append(f"{location}: Vault bundle and its existing manifest do not agree")
        return
    native_revision = manifest.get("product_revision")
    if manifest_record.get("revision_id") != native_revision:
        errors.append(f"{location}: manifest Product revision does not match its OPS evidence")
    if product_revision.get("product_head") != native_revision:
        errors.append(f"{location}: Product revision manifest does not match the test bundle")
    if (
        product_revision.get("native_test_code_revision") != manifest.get("native_code_revision")
        or test_record.get("revision_id") != manifest.get("native_code_revision")
        or manifest.get("native_code_revision") != applicability_revision
    ):
        errors.append(f"{location}: native test revision does not match the bound Product code")
    if native_report.get("product_head") != product_revision.get(
        "native_characterization_baseline"
    ):
        errors.append(
            f"{location}: native characterization baseline does not match its revision manifest"
        )
    if native_report.get("native_release") != "25.1":
        errors.append(f"{location}: native report does not demonstrate Allegro 25.1")
    test_member = artifacts.get("test_member")
    profile_member = artifacts.get("profile_member")
    manifest_files = manifest.get("files")
    if not isinstance(test_member, str) or not isinstance(profile_member, str):
        errors.append(f"{location}: native artifact member paths must be strings")
        return
    if any(
        "\\" in member
        or PurePosixPath(member).is_absolute()
        or any(part in {"", ".", ".."} for part in PurePosixPath(member).parts)
        for member in (test_member, profile_member)
    ):
        errors.append(f"{location}: native artifact member path is not canonical")
        return
    if not isinstance(manifest_files, list):
        errors.append(f"{location}: artifact manifest file list is invalid")
        return
    names = {
        cast(dict[str, Any], item).get("path"): cast(dict[str, Any], item)
        for item in cast(list[Any], manifest_files)
        if isinstance(item, dict)
    }
    product_member = "product/" + str(reference.get("test_file", ""))
    if test_member != product_member:
        errors.append(f"{location}: bundle test member does not match the Product test path")
    for member, expected in (
        (test_member, reference.get("sha256")),
        (profile_member, None),
    ):
        entry = names.get(member)
        if not isinstance(entry, dict) or not isinstance(entry.get("sha256"), str):
            errors.append(
                f"{location}: referenced file is absent from the Vault manifest: {member}"
            )
            continue
        if expected is not None and entry["sha256"] != expected:
            errors.append(f"{location}: Vault test hash does not match the Product reference")
    try:
        with zipfile.ZipFile(bundle_path) as archive:
            if archive.testzip() is not None:
                errors.append(f"{location}: Vault bundle has a corrupt ZIP member")
            for member in (test_member, profile_member):
                if member not in archive.namelist():
                    errors.append(f"{location}: Vault bundle member is missing: {member}")
            if test_member in archive.namelist() and _bytes_sha256(
                archive.read(test_member)
            ) != reference.get("sha256"):
                errors.append(f"{location}: Vault test member hash mismatch")
            if profile_member in archive.namelist():
                marker = profile.removeprefix("Allegro ")
                runtime = archive.read(profile_member).decode("utf-8", errors="replace")
                if marker not in runtime:
                    errors.append(f"{location}: Vault runtime profile does not match {profile!r}")
    except (OSError, zipfile.BadZipFile, KeyError):
        errors.append(f"{location}: Vault bundle could not be read")
    try:
        test_result = test_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        test_result = ""
    unittest_summary = re.search(
        r"(?m)^(\d+) passed; unittest reported Ran (\d+) tests and OK\.$",
        test_result,
    )
    pytest_summary = re.search(r"(?m)^pytest reported (\d+) passed; exit code 0\.$", test_result)
    listed_tests = re.search(r"(?m)^Tests: (.+)$", test_result)
    if (unittest_summary is None and pytest_summary is None) or listed_tests is None:
        errors.append(
            f"{location}: linked native test run lacks a structured passing result and test list"
        )
    else:
        if unittest_summary is not None:
            passed_count, ran_count = (int(value) for value in unittest_summary.groups())
        else:
            assert pytest_summary is not None
            passed_count = ran_count = int(pytest_summary.group(1))
        test_ids = [item.strip() for item in listed_tests.group(1).split(";")]
        if (
            passed_count != ran_count
            or ran_count != len(test_ids)
            or len(set(test_ids)) != len(test_ids)
        ):
            errors.append(
                f"{location}: linked native test count does not match its distinct listed test IDs"
            )
        if reference.get("test_id") not in test_ids:
            errors.append(
                f"{location}: linked native test run does not list the referenced Product test ID"
            )
    limits = native_report.get("limits")
    if not isinstance(limits, list) or not any(
        "S010" in str(limit) for limit in cast(list[Any], limits)
    ):
        errors.append(
            f"{location}: native characterization report does not preserve the S010 limit"
        )


def _bytes_sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _symbol_sha256(source_bytes: bytes, symbol: str) -> str | None:
    """Hash one reviewed Python class/function body when unrelated file lines changed."""
    try:
        source = source_bytes.decode("utf-8")
        source = source.replace("\r\n", "\n").replace("\r", "\n")
        tree = ast.parse(source)
    except (UnicodeError, SyntaxError):
        return None
    nodes: list[ast.stmt] = tree.body
    selected: ast.AST | None = None
    parts = symbol.split(".")
    for index, part in enumerate(parts):
        selected = next(
            (
                node
                for node in nodes
                if isinstance(
                    node,
                    (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef),
                )
                and node.name == part
            ),
            None,
        )
        if selected is None:
            return None
        if index < len(parts) - 1:
            if not isinstance(selected, ast.ClassDef):
                return None
            nodes = selected.body
    if selected is None:
        return None
    segment = ast.get_source_segment(source, selected)
    return _bytes_sha256(segment.encode("utf-8")) if segment else None


def _verify_control_role_review(
    *,
    identity: str,
    row: dict[str, Any],
    profile: str,
    proof_refs: dict[str, list[dict[str, Any]]],
    context: ControlContext,
    product_root: Path,
    product_head: str,
    errors: list[str],
    missing: list[str],
    selected_review: str | None = None,
) -> None:
    review_ids = {
        reference.get(CONTROL_EVIDENCE_FIELD)
        for references in proof_refs.values()
        for reference in references
        if reference.get(CONTROL_EVIDENCE_FIELD)
    }
    if selected_review is not None:
        review_ids = {selected_review}
    if not review_ids:
        missing.append("Control-reviewed role binding")
        return
    if len(review_ids) != 1:
        errors.append(f"{identity}: proof roles point to different Control role reviews")
        return
    review_id = next(iter(review_ids))
    review_record, review_path = _control_evidence(
        context, review_id, errors, f"{identity}: role review"
    )
    if review_record is None or review_path is None:
        return
    if review_record.get("kind") != "CAPABILITY_ROLE_REVIEW":
        errors.append(f"{identity}: Control review reference has the wrong evidence kind")
        return
    try:
        review = json.loads(review_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        errors.append(f"{identity}: Control role review is invalid JSON")
        return
    if (
        not isinstance(review, dict)
        or cast(dict[str, Any], review).get("schema") != ROLE_REVIEW_SCHEMA
    ):
        errors.append(f"{identity}: Control role review schema is invalid")
        return
    review = cast(dict[str, Any], review)
    for field, expected in (
        ("capability", identity),
        ("area", row.get("area")),
        ("profile", profile),
        ("product_revision", product_head),
    ):
        if review.get(field) != expected:
            errors.append(
                f"{identity}: Control role review {field} {review.get(field)!r} "
                f"does not match {expected!r}"
            )
    work_id = review.get("work_id")
    task_ids = {
        cast(dict[str, Any], task).get("work_id")
        for task in context.state["tasks"]
        if isinstance(task, dict)
    }
    if not isinstance(work_id, str) or work_id not in task_ids:
        errors.append(f"{identity}: Control role review is not attached to a known OPS task")
    elif work_id not in review_record.get("supports_work_ids", []):
        errors.append(f"{identity}: Control role review evidence is not bound to its OPS task")
    proofs = review.get("proofs")
    if not isinstance(proofs, dict):
        errors.append(f"{identity}: Control role review has no role records")
        return
    proofs = cast(dict[str, Any], proofs)
    if set(proofs) != set(PROOF_ROLES):
        errors.append(
            f"{identity}: Control role review must contain exactly the four required roles"
        )
    applicability_revision = review.get("native_code_revision")
    applicability_paths = review.get("applicability_paths")
    if (
        not isinstance(applicability_revision, str)
        or not re.fullmatch(r"[0-9a-f]{40}", applicability_revision)
        or not isinstance(applicability_paths, list)
        or not applicability_paths
    ):
        errors.append(f"{identity}: current-HEAD applicability review is incomplete")
        applicability_revision = ""
        applicability_paths = []
    for item in cast(list[Any], applicability_paths):
        if not isinstance(item, dict) or set(cast(dict[str, Any], item)) not in (
            {"path", "sha256"},
            {"path", "symbol", "sha256"},
        ):
            errors.append(f"{identity}: applicability path record is invalid")
            continue
        item = cast(dict[str, Any], item)
        relative = item.get("path")
        digest = item.get("sha256")
        if (
            not isinstance(relative, str)
            or "\\" in relative
            or not relative
            or PurePosixPath(relative).is_absolute()
            or any(part in {"", ".", ".."} for part in PurePosixPath(relative).parts)
        ):
            errors.append(f"{identity}: applicability path is not repository-relative")
            continue
        candidate = product_root.joinpath(*PurePosixPath(relative).parts)
        try:
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(product_root.resolve(strict=True))
        except (OSError, ValueError):
            errors.append(f"{identity}: applicability path is missing or escapes Product")
            continue
        if not resolved.is_file() or is_link(candidate):
            errors.append(f"{identity}: applicability path is not an ordinary Product file")
            continue
        symbol = item.get("symbol")
        current_digest = (
            _symbol_sha256(resolved.read_bytes(), symbol)
            if isinstance(symbol, str)
            else file_sha256(resolved)
        )
        if current_digest is None:
            errors.append(f"{identity}: applicability symbol is missing in {relative}")
            continue
        if current_digest != digest:
            errors.append(f"{identity}: current applicability hash mismatch for {relative}")
            continue
        try:
            baseline = subprocess.run(
                ["git", "-C", str(product_root), "show", f"{applicability_revision}:{relative}"],
                check=True,
                capture_output=True,
            ).stdout
        except (OSError, subprocess.CalledProcessError):
            errors.append(
                f"{identity}: native evidence revision lacks applicability path {relative}"
            )
            continue
        baseline_digest = (
            _symbol_sha256(baseline, symbol) if isinstance(symbol, str) else _bytes_sha256(baseline)
        )
        if baseline_digest != current_digest:
            errors.append(f"{identity}: native evidence is not applicable to current {relative}")
    for role in PROOF_ROLES:
        references = proof_refs.get(role, [])
        if not references:
            continue
        review_proof = proofs.get(role)
        if review_proof is None:
            missing.append(f"Control review for {role}")
            continue
        if not isinstance(review_proof, dict):
            errors.append(f"{identity}: Control review {role} record is invalid")
            continue
        review_proof = cast(dict[str, Any], review_proof)
        expected_fields = {
            "test_id",
            "test_file",
            "sha256",
            "evidence_context",
            "reviewed_behavior",
            "evidence_ids",
        }
        if review_proof.get("evidence_context") == "native":
            expected_fields.add("artifacts")
        if set(review_proof) != expected_fields:
            errors.append(f"{identity}: Control review {role} has incomplete or unknown fields")
        if len(references) != 1:
            errors.append(f"{identity}: pilot requires one distinct {role} reference")
            continue
        reference = references[0]
        for field in ("test_id", "test_file", "sha256"):
            if review_proof.get(field) != reference.get(field):
                errors.append(
                    f"{identity}: {role} Product reference does not match the reviewed {field}"
                )
        context_kind = review_proof.get("evidence_context")
        expected_context = "source_preflight" if role == "negative" else "native"
        if context_kind != expected_context:
            errors.append(
                f"{identity}: {role} evidence context {context_kind!r} does not match "
                f"{expected_context!r}"
            )
        behavior = review_proof.get("reviewed_behavior")
        if not isinstance(behavior, str) or len(behavior.strip()) < 24:
            errors.append(f"{identity}: {role} has no concrete reviewed behavior")
        linked_ids = review_proof.get("evidence_ids")
        if not isinstance(linked_ids, list) or not linked_ids:
            missing.append(f"Control evidence for {role}")
            continue
        linked_records: dict[str, dict[str, Any]] = {}
        linked_paths: dict[str, Path] = {}
        for evidence_id in cast(list[Any], linked_ids):
            evidence_record, evidence_path = _control_evidence(
                context, evidence_id, errors, f"{identity}: {role}"
            )
            if evidence_record is not None:
                linked_records[str(evidence_id)] = evidence_record
            if evidence_path is not None:
                linked_paths[str(evidence_id)] = evidence_path
        if context_kind == "native":
            artifacts = review_proof.get("artifacts")
            if not isinstance(artifacts, dict):
                errors.append(f"{identity}: {role} native artifact links are missing")
                continue
            artifacts = cast(dict[str, Any], artifacts)
            for key in (
                "bundle_evidence_id",
                "manifest_evidence_id",
                "product_revision_evidence_id",
                "native_report_evidence_id",
                "native_test_evidence_id",
            ):
                if artifacts.get(key) not in linked_ids:
                    errors.append(
                        f"{identity}: {role} does not include {key} in its Control evidence"
                    )
            _verify_native_artifacts(
                review_proof,
                reference,
                profile,
                context,
                product_root,
                applicability_revision,
                errors,
                f"{identity}: {role}",
            )
        else:
            source_runs = [
                (linked_records[evidence_id], linked_paths[evidence_id])
                for evidence_id in linked_records.keys() & linked_paths.keys()
                if linked_records[evidence_id].get("kind") == "FOCUSED_UNIT_TEST_RUN"
            ]
            if not any(record.get("revision_id") == product_head for record, _ in source_runs):
                missing.append("current-HEAD focused source refusal test run")
            elif not any(
                reference["test_id"].split(".")[-1] in path.read_text(encoding="utf-8")
                and "Ran 1 test" in path.read_text(encoding="utf-8")
                and "OK" in path.read_text(encoding="utf-8")
                for _, path in source_runs
            ):
                errors.append(
                    f"{identity}: focused source test result does not match {role} test ID"
                )


def audit(
    rows: object,
    areas: set[str],
    root: Path | None = None,
    *,
    control_state: Path | None = None,
    product_revision: str | None = None,
    review_bindings: Mapping[str, str] | None = None,
) -> AuditResult:
    """Review local declarations using explicit selections or historical inline bindings."""
    root = root or ROOT
    local = audit_local(rows, areas, root)
    if not isinstance(rows, list):
        return local
    errors = list(local.errors)
    gaps: list[str] = []
    complete: list[str] = []
    failed = list(local.failed)
    selections: dict[str, str] = {}
    if review_bindings is not None:
        if not isinstance(cast(object, review_bindings), Mapping):
            errors.append("Review bindings must be a capability-to-review mapping")
        else:
            for identity, selected in cast(Mapping[object, object], review_bindings).items():
                if (
                    not isinstance(identity, str)
                    or identity not in local.promoted
                    or not isinstance(selected, str)
                    or not selected.strip()
                ):
                    errors.append(f"Invalid review binding selection: {identity!r}")
                    if isinstance(identity, str) and identity in local.promoted:
                        failed.append(identity)
                else:
                    selections[identity] = selected
    control_context: ControlContext | None = None
    control_error: str | None = None
    current_head = product_revision
    if control_state is not None:
        control_context, control_error = _load_control_context(control_state)
        if control_context is not None and current_head is None:
            current_head, control_error = _current_product_head(root)
        if control_error is not None:
            errors.append(control_error)
    seen: set[str] = set()
    for candidate in cast(list[Any], rows):
        row: Any = candidate
        if not isinstance(row, dict):
            continue
        row = cast(dict[str, Any], row)
        identity = row.get("id")
        if not isinstance(identity, str) or identity not in local.promoted or identity in seen:
            continue
        seen.add(identity)
        row_error_start = len(errors)
        missing: list[str] = []
        if row.get("native_read") != "verified":
            missing.append("verified native_read")
        if row.get("fresh_reopen") != "verified":
            missing.append("verified fresh_reopen")
        profile = row.get("profile")
        if profile is None:
            missing.append("runtime profile")
        selected = selections.get(identity)
        proofs = row.get("proofs")
        if proofs is None:
            missing.extend(PROOF_ROLES)
        elif isinstance(proofs, dict) and identity not in local.failed:
            proofs = cast(dict[str, Any], proofs)
            for binding in ("capability", "area", "profile"):
                if proofs.get(binding) is None:
                    missing.append(f"{binding} binding")
            for role in PROOF_ROLES:
                references = proofs.get(role)
                if not references:
                    missing.append(role)
                    continue
                if not isinstance(references, list):
                    continue
                for reference in cast(list[Any], references):
                    if not isinstance(reference, dict):
                        continue
                    reference = cast(dict[str, Any], reference)
                    inline = reference.get(CONTROL_EVIDENCE_FIELD)
                    if inline is not None and (not isinstance(inline, str) or not inline.strip()):
                        errors.append(f"{identity}: invalid inline Control role review binding")
                    elif selected is not None and inline is not None and inline != selected:
                        errors.append(
                            f"{identity}: conflicting detached and inline review selections"
                        )
                    if not inline and selected is None:
                        missing.append(f"{role} Control role review binding")
            if control_state is not None:
                if control_context is None or current_head is None or control_error is not None:
                    errors.append(f"{identity}: explicit Control evidence review is unavailable")
                elif len(errors) == row_error_start and identity not in failed:
                    _verify_control_role_review(
                        identity=identity,
                        row=row,
                        profile=str(profile),
                        proof_refs={
                            role: references
                            for role, references in proofs.items()
                            if role in PROOF_ROLES and isinstance(references, list)
                        },
                        context=control_context,
                        product_root=root,
                        product_head=current_head,
                        errors=errors,
                        missing=missing,
                        selected_review=selected,
                    )
            elif selected is not None or any(
                isinstance(reference, dict)
                and cast(dict[str, Any], reference).get(CONTROL_EVIDENCE_FIELD)
                for role in PROOF_ROLES
                for reference in cast(
                    list[Any],
                    proofs.get(role, []) if isinstance(proofs.get(role, []), list) else [],
                )
            ):
                missing.append("explicit Control state not supplied for external evidence")
        if len(errors) > row_error_start and identity not in failed:
            failed.append(identity)
        if missing:
            gaps.append(f"{identity}: missing " + ", ".join(dict.fromkeys(missing)))
        elif identity not in failed:
            complete.append(identity)
    return AuditResult(tuple(errors), tuple(gaps), local.promoted, tuple(complete), tuple(failed))


def check(rows: object, areas: set[str]) -> list[str]:
    """Compatibility wrapper used by repository checks that need only hard errors."""
    return list(audit_local(rows, areas).errors)
