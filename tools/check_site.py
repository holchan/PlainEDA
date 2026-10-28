"""Validate the built manual's local links, anchors, assets, and search coverage."""

from __future__ import annotations

import json
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit


class Page(HTMLParser):
    """Collect only the HTML facts needed for offline-manual validation."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.ids: set[str] = set()
        self.links: list[str] = []
        self.titles = 0
        self.duplicates: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Collect IDs, references, and document headings."""
        attributes = dict(attrs)
        identity = attributes.get("id")
        if identity:
            if identity in self.ids:
                self.duplicates.add(identity)
            self.ids.add(identity)
        if tag == "h1":
            self.titles += 1
        for key in ("href", "src"):
            if attributes.get(key):
                self.links.append(str(attributes[key]))
        if tag == "meta" and attributes.get("http-equiv", "").lower() == "refresh":
            content = attributes.get("content") or ""
            if "url=" in content.lower():
                self.links.append(content.split("=", 1)[1].strip())


def validate_site(site: Path) -> list[str]:
    """Return actionable diagnostics for the completed static site."""
    site = site.resolve()
    errors: list[str] = []
    pages: dict[Path, Page] = {}
    for path in sorted(site.rglob("*.html")):
        page = Page()
        page.feed(path.read_text(encoding="utf-8"))
        pages[path] = page
        if path.parent != site and page.titles != 1:
            errors.append(f"Expected one h1: {path.relative_to(site)}")
        for identity in sorted(page.duplicates):
            errors.append(f"Duplicate anchor {identity}: {path.relative_to(site)}")
    if not pages:
        return ["The built manual has no HTML pages."]
    for path, page in pages.items():
        for link in page.links:
            url = urlsplit(link)
            if url.scheme or url.netloc:
                continue
            decoded = unquote(url.path)
            target = (
                (
                    site / decoded.lstrip("/") if decoded.startswith("/") else path.parent / decoded
                ).resolve()
                if decoded
                else path
            )
            if target.is_dir():
                target /= "index.html"
            if not target.is_relative_to(site) or not target.is_file():
                errors.append(f"Missing local target {link}: {path.relative_to(site)}")
            elif (
                url.fragment and target in pages and unquote(url.fragment) not in pages[target].ids
            ):
                errors.append(f"Missing anchor {link}: {path.relative_to(site)}")
    index_path = site / "_/search-index.json"
    if not index_path.is_file():
        errors.append("The local search index is missing.")
    else:
        records = json.loads(index_path.read_text(encoding="utf-8"))
        indexed = {(site / record["url"]).resolve() for record in records}
        expected = {path for path in pages if path.is_relative_to(site / "plaineda")}
        if indexed != expected or len(records) != len(indexed):
            errors.append("Search coverage does not match the manual pages exactly.")
        if any(not record.get("title") or not record.get("text") for record in records):
            errors.append("The search index contains an empty page.")
    return errors
