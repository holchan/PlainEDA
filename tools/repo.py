"""Check, build, and serve the PlainEDA repository documentation."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
PAGES = ROOT / "docs/modules/ROOT/pages"
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "src"))

from implementation_catalog import AuditResult, audit_local  # noqa: E402

from plaineda.documentation import manual_path, serve_manual  # noqa: E402


def run(args: list[str], cwd: Path = ROOT) -> None:
    """Run one checked subprocess without shell interpolation."""
    subprocess.run(args, cwd=cwd, check=True)


def safe_path(root: Path, relative: str) -> Path:
    """Resolve one repository-relative resource path within its declared root."""
    if not relative or "\\" in relative or ":" in relative:
        raise ValueError(f"Invalid canonical path: {relative!r}")
    parts = relative.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"Invalid canonical path segment: {relative!r}")
    result = (root / relative).resolve()
    if not result.is_relative_to(root.resolve()):
        raise ValueError(f"Path escapes its root: {relative!r}")
    return result


def source_files(root: Path | None = None) -> list[Path]:
    """Enumerate repository sources without local build or dependency trees."""
    root = ROOT if root is None else root
    excluded = {
        "node_modules",
        ".plaineda",
        ".git",
        ".venv",
        "__pycache__",
        ".ruff_cache",
        ".pytest_cache",
        ".pyright",
    }
    paths: list[Path] = []
    for directory, names, files in os.walk(root, followlinks=False):
        here = Path(directory)
        names[:] = [
            name
            for name in names
            if name not in excluded
            and not (here / name).is_symlink()
            and not (here / name).is_junction()
        ]
        if here == root:
            names[:] = [name for name in names if name not in {"build", "dist", "workspace"}]
        if here == root / "docs":
            names[:] = [name for name in names if name != "site"]
        paths.extend(here / name for name in files)
    return sorted(paths)


def snapshot(output: Path, root: Path | None = None) -> int:
    """Export review sources, keeping runtime state and the rendered site outside."""
    root = ROOT if root is None else root
    output = output.resolve()
    if output.exists():
        raise ValueError(f"Snapshot output already exists: {output}")
    excluded = {
        ".pyc",
        ".pyo",
        ".zip",
        ".whl",
        ".exe",
        ".dll",
        ".pyd",
        ".dra",
        ".brd",
        ".psm",
        ".ssm",
        ".fsm",
        ".pad",
        ".max",
        ".dsn",
        ".olb",
    }
    payload = {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in source_files(root)
        if path.resolve().is_relative_to(root.resolve())
        and not path.is_symlink()
        and not path.is_junction()
        and path.suffix.lower() not in excluded
        and not path.name.startswith(".plaineda-review-")
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    # Build and verify the archive before publishing it. Hard-link creation
    # refuses a concurrently created destination instead of overwriting it.
    # A private TemporaryDirectory gives children restrictive Windows ACLs.
    # Stage directly beside the destination so the exported file inherits its
    # intended folder permissions, while exclusive creation prevents collision.
    staged = output.with_name(".plaineda-review-" + uuid4().hex + ".tmp")
    stream = staged.open("xb")
    try:
        with stream, zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, content in sorted(payload.items()):
                info = zipfile.ZipInfo("PlainEDA/" + name)
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, content)
        with zipfile.ZipFile(staged) as archive:
            if archive.testzip() is not None or any(
                archive.read("PlainEDA/" + name) != content for name, content in payload.items()
            ):
                raise RuntimeError("Snapshot content verification failed.")
        os.link(staged, output)
    finally:
        staged.unlink()
    return len(payload)


def check(
    *,
    verify_control_evidence: bool = False,
    require_capability_evidence: bool = False,
    review_bindings: Path | None = None,
) -> None:
    """Validate Product; optionally verify Control-linked proofs in an explicit engineering run."""
    from generate_reference import generate

    errors: list[str] = []
    control_state: Path | None = None
    if review_bindings is not None and not verify_control_evidence:
        raise RuntimeError("--review-bindings requires --verify-control-evidence.")
    if require_capability_evidence and not verify_control_evidence:
        raise RuntimeError(
            "--require-capability-evidence requires --verify-control-evidence and an external "
            "PLAINEDA_OPS_STATE binding."
        )
    if verify_control_evidence:
        from execution_state import resolve_state_path

        control_state, source = resolve_state_path(None)
        if source != "control":
            raise RuntimeError(
                "Control evidence verification requires PLAINEDA_OPS_STATE; legacy .plaineda "
                "fallback is not permitted."
            )
        from execution_state import _load_and_validate_state  # pyright: ignore[reportPrivateUsage]

        state, ops_report = _load_and_validate_state(control_state, verify_evidence_hashes=True)
        if state is None or ops_report.get("queue") != "VALID":
            raise RuntimeError(
                f"External Control OPS is not valid at {control_state}: "
                + "; ".join(ops_report.get("errors", []))
            )
        if ops_report.get("checkpoint") != "CURRENT":
            raise RuntimeError(f"External Control checkpoint is not CURRENT at {control_state}.")
        print(f"Control evidence context: {control_state} (state_source=control)")
    selected_reviews = None
    if review_bindings is not None:
        selected_reviews = _load_review_bindings(review_bindings)
    catalog_errors, capability_report = _catalog_validation(
        control_state=control_state,
        review=verify_control_evidence,
        review_bindings=selected_reviews,
    )
    errors.extend(catalog_errors)
    from check_requirements import check as check_requirement_tests

    errors.extend(check_requirement_tests())
    from check_assertions import check as check_assertion_reviews

    errors.extend(check_assertion_reviews())
    pages = {p.relative_to(PAGES).as_posix(): p for p in PAGES.rglob("*.adoc")}
    nav = (ROOT / "docs/modules/ROOT/nav.adoc").read_text(encoding="utf-8")
    linked = set(re.findall(r"xref:([^\[]+)\[", nav))
    for missing in sorted(pages.keys() - linked):
        errors.append(f"Page is missing from navigation: {missing}")
    for p in [*pages.values(), ROOT / "docs/modules/ROOT/nav.adoc"]:
        content = p.read_text(encoding="utf-8")
        if p.name != "nav.adoc" and not content.startswith("= "):
            errors.append(f"Missing page title: {p.relative_to(ROOT)}")
        for target in re.findall(r"xref:([^\[]+)\[", content):
            page = target.split("#", 1)[0]
            if page and page not in pages:
                errors.append(f"Broken xref {target}: {p.relative_to(ROOT)}")
        if content.count("\n----\n") % 2:
            errors.append(f"Unclosed source block: {p.relative_to(ROOT)}")
        for target in re.findall(r"include::example\$([^\[]+)\[", content):
            if not (ROOT / "docs/modules/ROOT/examples" / target).is_file():
                errors.append(f"Missing include {target}: {p.relative_to(ROOT)}")
    for p in source_files():
        if p.suffix == ".toml":
            try:
                tomllib.loads(p.read_text(encoding="utf-8"))
            except (ValueError, OSError) as exc:
                errors.append(f"Invalid TOML {p.relative_to(ROOT)}: {exc}")
        elif p.suffix == ".json":
            try:
                json.loads(p.read_text(encoding="utf-8"))
            except (ValueError, OSError) as exc:
                errors.append(f"Invalid JSON {p.relative_to(ROOT)}: {exc}")
    errors.extend(generate(check_only=True))
    try:
        from validate_examples import validate

        errors.extend(validate())
    except ImportError:
        errors.append(
            "Install the check tools: python -m pip install -r tools/requirements-dev.txt"
        )
    for failed_capability in capability_report.failed:
        print(f"FAIL: capability evidence {failed_capability}", file=sys.stderr)
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        raise SystemExit(1)
    for gap in capability_report.gaps:
        print(f"GAP: {gap}")
    if require_capability_evidence and capability_report.gaps:
        print(
            "FAIL: capability evidence gate has "
            f"{len(capability_report.gaps)} gap(s); INT1-006 is not complete.",
            file=sys.stderr,
        )
        raise RuntimeError(
            "Capability evidence gate failed: "
            f"{len(capability_report.gaps)} promoted capability gap(s); INT1-006 is not complete."
        )
    summary = (
        f"PASS: {len(pages)} pages, local references, registry generation, and example schemas"
    )
    if verify_control_evidence:
        summary += (
            f"; capability evidence PASS {len(capability_report.complete)}, "
            f"GAP {len(capability_report.gaps)}, FAIL {len(capability_report.failed)} "
            f"of {len(capability_report.promoted)} promoted records."
        )
    print(summary)


def _load_review_bindings(path: Path) -> dict[str, str]:
    document = tomllib.loads(path.read_text(encoding="utf-8"))
    reviews: Any = document.get("reviews")
    if (
        set(document) != {"captured_at", "reviews"}
        or not isinstance(document["captured_at"], str)
        or re.fullmatch(r"[0-9a-f]{40}", document["captured_at"]) is None
        or not isinstance(reviews, dict)
        or any(
            not isinstance(key, str)
            or not key.strip()
            or not isinstance(value, str)
            or not value.strip()
            for key, value in cast(dict[object, object], reviews).items()
        )
    ):
        raise ValueError("Review bindings require captured_at commit and a [reviews] mapping.")
    return cast(dict[str, str], reviews)


def _catalog_validation(
    root: Path = ROOT,
    *,
    control_state: Path | None = None,
    review: bool = False,
    review_bindings: Mapping[str, str] | None = None,
) -> tuple[list[str], AuditResult]:
    """Validate catalog paths and evidence while retaining reportable proof gaps."""
    if review_bindings is not None and not (review or control_state is not None):
        raise ValueError("Review bindings require explicit external review.")
    catalog = tomllib.loads(
        (root / "tools/catalog/implementation.toml").read_text(encoding="utf-8")
    )
    errors: list[str] = []
    identities: set[str] = set()
    for area in catalog["areas"]:
        identity = area["id"]
        if identity in identities:
            errors.append(f"Duplicate implementation area: {identity}")
        identities.add(identity)
        try:
            location = safe_path(root, area["path"].removesuffix("/"))
        except ValueError as exc:
            errors.append(f"Invalid implementation location for {identity}: {exc}")
            continue
        if not location.exists():
            errors.append(f"Missing implementation location for {identity}: {area['path']}")
    rows = catalog.get("verification", [])
    if review or control_state is not None:
        from implementation_evidence import audit

        capability_report = audit(
            rows, identities, root, control_state=control_state, review_bindings=review_bindings
        )
    else:
        capability_report = audit_local(rows, identities, root)
    errors.extend(capability_report.errors)
    return errors, capability_report


def check_catalog(root: Path = ROOT) -> list[str]:
    """Every declared implementation location must name a real repository resource."""
    errors, _ = _catalog_validation(root)
    return errors


def capability_evidence_report(
    root: Path = ROOT,
    *,
    control_state: Path | None = None,
    review_bindings: Mapping[str, str] | None = None,
) -> AuditResult:
    """Return exact proof gaps, optionally against one explicit external Control state."""
    _, report = _catalog_validation(
        root, control_state=control_state, review=True, review_bindings=review_bindings
    )
    return report


def build_docs() -> None:
    """Build Antora from an isolated local Git source and project-owned UI."""
    from generate_reference import generate

    generate(check_only=False)
    git = shutil.which("git")
    if git is None:
        raise RuntimeError("Git is required to rebuild the manual. Install Git and retry.")
    antora = ROOT / "tools/node_modules/@antora/cli/bin/antora"
    if not antora.is_file():
        raise RuntimeError("Antora is missing. Run npm ci --prefix tools and retry.")
    state = ROOT / ".plaineda/docs"
    content = state / "content"
    content.mkdir(parents=True, exist_ok=True)
    shutil.copytree(
        ROOT / "docs",
        content / "docs",
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns("site"),
    )
    # Remove deleted source pages from the reusable snapshot without recursive shell deletion.
    for p in (content / "docs").rglob("*"):
        if p.is_file() and not (ROOT / p.relative_to(content)).exists():
            p.unlink()
    if not (content / ".git").exists():
        run([git, "init", "-b", "main", "--quiet"], content)
    run([git, "config", "core.autocrlf", "false"], content)
    run([git, "config", "core.longpaths", "true"], content)
    run([git, "add", "docs"], content)
    run(
        [
            git,
            "-c",
            "user.name=PlainEDA Docs",
            "-c",
            "user.email=docs@localhost",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "--quiet",
            "--allow-empty",
            "-m",
            "Docs snapshot",
        ],
        content,
    )
    with zipfile.ZipFile(state / "ui.zip", "w", zipfile.ZIP_DEFLATED) as archive:
        for p in sorted((ROOT / "docs/ui").rglob("*")):
            if p.is_file():
                archive.write(p, p.relative_to(ROOT / "docs/ui").as_posix())
    env = os.environ.copy()
    env["ANTORA_CACHE_DIR"] = str(state / "cache")
    subprocess.run(
        ["node", str(antora), "--clean", "antora-playbook.yml"],
        cwd=ROOT / "docs",
        env=env,
        check=True,
    )
    build_search()
    check_site()
    print("Documentation built: docs/site/index.html")


def build_search() -> None:
    """Create a local search index from generated HTML without remote services."""
    from html import unescape

    site = ROOT / "docs/site"
    records: list[dict[str, str]] = []
    for p in sorted((site / "plaineda").rglob("*.html")):
        html = p.read_text(encoding="utf-8")
        title = re.search(r"<h1[^>]*>(.*?)</h1>", html, flags=re.S)
        article = re.search(r'<article class="doc[^\"]*">(.*?)</article>', html, flags=re.S)
        if not title or not article:
            continue
        body = re.sub(r"<[^>]+>", " ", article.group(1))
        records.append(
            {
                "title": unescape(re.sub(r"<[^>]+>", "", title.group(1))),
                "url": p.relative_to(site).as_posix(),
                "text": re.sub(r"\s+", " ", unescape(body)).strip(),
            }
        )
    (site / "_/search-index.json").write_text(
        json.dumps(records, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    print(f"Local search: {len(records)} indexed pages.")


def check_site() -> None:
    """Check the complete generated manual before reporting a successful build."""
    from check_site import validate_site

    errors = validate_site(ROOT / "docs/site")
    if errors:
        raise RuntimeError("Built manual validation failed:\n" + "\n".join(errors))
    print("PASS: built HTML links, anchors, local assets, and complete search coverage.")


def serve(port: int, open_browser: bool) -> None:
    """Serve the included manual without installing build dependencies."""
    serve_manual(manual_path(ROOT), port, open_browser)


def main() -> int:
    """Dispatch repository tools with explicit dependency errors."""
    if sys.version_info < (3, 13):  # noqa: UP036 -- Preview can run without package installation.
        print("Python 3.13 or later is required.", file=sys.stderr)
        return 2
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    check_command = sub.add_parser("check", help="Check the repository and example schemas")
    check_command.add_argument(
        "--verify-control-evidence",
        action="store_true",
        help=(
            "Use the explicitly bound external PLAINEDA_OPS_STATE to verify Control/Vault "
            "proof links"
        ),
    )
    check_command.add_argument(
        "--require-capability-evidence",
        action="store_true",
        help=(
            "Fail if any promoted capability still has a proof gap (requires Control verification)"
        ),
    )
    check_command.add_argument(
        "--review-bindings",
        type=Path,
        help="Select an external captured_at/[reviews] TOML (requires Control verification)",
    )
    sub.add_parser("test", help="Run all non-native unit tests in normal and optimized Python")
    sub.add_parser("docs", help="Regenerate reference and build the Antora manual")
    sub.add_parser("generate", help="Regenerate reference pages from registries")
    sub.add_parser("check-site", help="Check the included HTML manual and local search")
    review = sub.add_parser("snapshot", help="Export sources for review without caches or HTML")
    review.add_argument("--output", type=Path, default=ROOT / "PlainEDA-review.zip")
    preview = sub.add_parser("serve", help="Serve the included manual locally")
    preview.add_argument("--port", type=int, default=8765)
    preview.add_argument("--open", action="store_true")
    args = parser.parse_args()
    try:
        if args.command == "check":
            check(
                verify_control_evidence=args.verify_control_evidence,
                require_capability_evidence=args.require_capability_evidence,
                review_bindings=args.review_bindings,
            )
        elif args.command == "test":
            run([sys.executable, str(ROOT / "tools/run_unit_tests.py")])
        elif args.command == "docs":
            build_docs()
        elif args.command == "generate":
            from generate_reference import generate

            generate(check_only=False)
        elif args.command == "check-site":
            check_site()
        elif args.command == "snapshot":
            count = snapshot(args.output)
            print(f"Review snapshot: {args.output.resolve()} ({count} source files)")
        else:
            serve(args.port, args.open)
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"PlainEDA: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
