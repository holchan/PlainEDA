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
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
PAGES = ROOT / "docs/modules/ROOT/pages"
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.workspace import MANIFEST  # noqa: E402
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
        "htmlcov",
    }
    paths: list[Path] = []
    for directory, names, files in os.walk(root, followlinks=False):
        here = Path(directory)
        if here != root and (here / MANIFEST).is_file():
            names[:] = []
            files[:] = []
            continue
        names[:] = [
            name
            for name in names
            if name not in excluded
            and not (here / name).is_symlink()
            and not (here / name).is_junction()
            and not (here / name / MANIFEST).is_file()
        ]
        if here == root:
            names[:] = [name for name in names if name not in {"build", "dist", "workspace"}]
        if here == root / "docs":
            names[:] = [name for name in names if name != "site"]
        files[:] = [
            name
            for name in files
            if name != ".coverage"
            and not name.startswith(".coverage.")
            and name != ".env"
            and (not name.startswith(".env.") or name == ".env.example")
        ]
        paths.extend(here / name for name in files)
    return sorted(paths)


def snapshot(output: Path, root: Path | None = None) -> int:
    """Export source files, keeping runtime state and the rendered site outside."""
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


def check() -> None:
    """Validate checkout-local Product sources and generated references."""
    from generate_reference import generate

    errors: list[str] = []
    errors.extend(check_catalog())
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
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        raise SystemExit(1)
    print(f"PASS: {len(pages)} pages, local references, registry generation, and example schemas")


def check_catalog(root: Path = ROOT) -> list[str]:
    """Validate implementation locations and public support records locally."""
    try:
        catalog = tomllib.loads(
            (root / "tools/catalog/implementation.toml").read_text(encoding="utf-8")
        )
    except (OSError, ValueError) as exc:
        return [f"Invalid implementation catalog: {exc}"]
    errors: list[str] = []
    if catalog.get("schema") != "plaineda/implementation-support/2":
        errors.append("Unsupported implementation catalog schema")
    if set(catalog) != {"schema", "areas", "support", "execution"}:
        errors.append("Implementation catalog has unknown or missing top-level fields")
    identities: set[str] = set()
    areas = catalog.get("areas")
    if not isinstance(areas, list):
        return ["Implementation catalog must declare an areas array"]
    for area in areas:
        if (
            not isinstance(area, dict)
            or set(area) != {"id", "path", "status"}
            or not isinstance(area.get("id"), str)
            or not area["id"].strip()
        ):
            errors.append("Implementation area must declare id, path and status")
            continue
        identity = area["id"]
        if identity in identities:
            errors.append(f"Duplicate implementation area: {identity}")
        identities.add(identity)
        if not isinstance(area["status"], str) or area["status"] not in {
            "available",
            "partial",
            "boundary",
            "outside scope",
            "planned",
        }:
            errors.append(f"Invalid implementation status for {identity}: {area['status']!r}")
        if not isinstance(area["path"], str) or not area["path"].strip():
            errors.append(f"Missing implementation location for {identity}")
            continue
        try:
            location = safe_path(root, area["path"].removesuffix("/"))
        except ValueError as exc:
            errors.append(f"Invalid implementation location for {identity}: {exc}")
            continue
        if not location.exists():
            errors.append(f"Missing implementation location for {identity}: {area['path']}")
    support = catalog.get("support")
    if not isinstance(support, list):
        errors.append("Implementation catalog must declare a support array")
    else:
        operations: set[str] = set()
        for row in support:
            required = {"operation", "scope", "profile"}
            keys = set(row) if isinstance(row, dict) else set()
            feature_record = keys == {"operation", "feature"}
            if not isinstance(row, dict) or (
                not feature_record
                and keys not in (required | {"limitation"}, required | {"execution"})
            ):
                errors.append(
                    "Support record must declare operation and either a feature or scope, "
                    "profile and limitation/execution profile"
                )
                continue
            operation = row["operation"]
            if not isinstance(operation, str) or not operation.strip() or operation in operations:
                errors.append(f"Invalid or duplicate support operation: {operation!r}")
                continue
            operations.add(operation)
            if feature_record:
                if not isinstance(row["feature"], str) or not row["feature"].strip():
                    errors.append(f"Support record {operation!r} has no feature")
                continue
            for key in ("scope", "profile"):
                if not isinstance(row[key], str) or not row[key].strip():
                    errors.append(f"Support record {operation!r} has no {key}")
            if "limitation" in row:
                if not isinstance(row["limitation"], str) or not row["limitation"].strip():
                    errors.append(f"Support record {operation!r} has no limitation")
            else:
                execution_profiles = catalog.get("execution")
                reference = row["execution"]
                profile = (
                    execution_profiles.get(reference)
                    if isinstance(execution_profiles, dict) and isinstance(reference, str)
                    else None
                )
                limitations = profile.get("limitations") if isinstance(profile, dict) else None
                if (
                    not isinstance(limitations, list)
                    or not limitations
                    or not all(isinstance(value, str) and value.strip() for value in limitations)
                ):
                    errors.append(
                        f"Support record {operation!r} references no execution limitations"
                    )
    execution = catalog.get("execution")
    allegro = execution.get("allegro") if isinstance(execution, dict) else None
    if not isinstance(allegro, dict):
        errors.append("Implementation catalog must retain Allegro execution settings")
    else:
        required_execution = {
            "build_artwork_kinds",
            "build_domains",
            "canonical_extraction",
            "limitations",
            "max_host_verified",
            "native_regression_units",
            "profile",
        }
        if set(allegro) != required_execution:
            errors.append("Allegro execution settings are incomplete or contain unknown fields")
        for key in (
            "build_artwork_kinds",
            "build_domains",
            "limitations",
            "native_regression_units",
        ):
            if not isinstance(allegro.get(key), list) or not all(
                isinstance(value, str) and value for value in allegro.get(key, [])
            ):
                errors.append(f"Allegro execution setting {key} must be a string array")
        if not isinstance(allegro.get("profile"), str) or not allegro["profile"].strip():
            errors.append("Allegro execution profile is missing")
        for key in ("canonical_extraction", "max_host_verified"):
            if not isinstance(allegro.get(key), bool):
                errors.append(f"Allegro execution setting {key} must be boolean")
    return errors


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
    sub.add_parser("check", help="Check the repository and example schemas")
    sub.add_parser("test", help="Run all non-native unit tests in normal and optimized Python")
    sub.add_parser("docs", help="Regenerate reference and build the Antora manual")
    sub.add_parser("generate", help="Regenerate reference pages from registries")
    sub.add_parser("check-site", help="Check the included HTML manual and local search")
    snapshot_command = sub.add_parser("snapshot", help="Export sources without caches or HTML")
    snapshot_command.add_argument("--output", type=Path, default=ROOT / "PlainEDA-source.zip")
    preview = sub.add_parser("serve", help="Serve the included manual locally")
    preview.add_argument("--port", type=int, default=8765)
    preview.add_argument("--open", action="store_true")
    args = parser.parse_args()
    try:
        if args.command == "check":
            check()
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
            print(f"Source snapshot: {args.output.resolve()} ({count} source files)")
        else:
            serve(args.port, args.open)
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"PlainEDA: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
