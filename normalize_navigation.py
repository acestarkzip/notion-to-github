#!/usr/bin/env python3
"""Normalize SSS Robotics navigation across home, archive, and article HTML pages.

Runs after build_seo.py in the Notion -> GitHub Pages deployment. Only the primary
navigation is replaced; article bodies, metadata, breadcrumbs, and source Markdown
remain untouched.
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path
from urllib.parse import urlsplit

SITE_URL = "https://www.sssrobotics.com"
NAV_RE = re.compile(
    r'(?P<open><nav\b(?=[^>]*\bclass=["\'][^"\']*\bprimary-nav\b[^"\']*["\'])[^>]*>)'
    r'.*?(?P<close></nav\s*>)',
    re.IGNORECASE | re.DOTALL,
)
CANONICAL_RE = re.compile(
    r'<link\b(?=[^>]*\brel=["\']canonical["\'])(?=[^>]*\bhref=["\']([^"\']+)["\'])[^>]*>',
    re.IGNORECASE,
)
ALTERNATE_RE = re.compile(
    r'<link\b(?=[^>]*\brel=["\']alternate["\'])(?=[^>]*\bhreflang=["\'](ko|en)["\'])(?=[^>]*\bhref=["\']([^"\']+)["\'])[^>]*>',
    re.IGNORECASE,
)


VISITOR_COUNTER_MARKER = 'data-sss-visitor-counter="true"'
STYLE_CACHE_VERSION = "20261204-visitor-counter-v1"


def bump_style_asset_version(document: str) -> str:
    """Bust cached stylesheet URLs after shared CSS changes."""
    return re.sub(
        r"""((?:\.\./|/|\.\/)*css/style\.css)\?v=[^"']+""",
        lambda match: match.group(1) + "?v=" + STYLE_CACHE_VERSION,
        document,
        flags=re.IGNORECASE,
    )


VISITOR_COUNTER_SCRIPT = (
    '<script src="/js/visitor-counter.js?v=20261204-v1" defer '
    + VISITOR_COUNTER_MARKER
    + '></script>'
)


def inject_visitor_counter_script(document: str) -> str:
    """Load the first-party visitor counter once on every public HTML page."""
    if VISITOR_COUNTER_MARKER in document:
        return document
    if not re.search(r"</body\s*>", document, flags=re.IGNORECASE):
        return document
    return re.sub(
        r"</body\s*>",
        lambda match: VISITOR_COUNTER_SCRIPT + "\n" + match.group(0),
        document,
        count=1,
        flags=re.IGNORECASE,
    )


def _canonical_url(document: str, path: Path) -> str:
    match = CANONICAL_RE.search(document)
    if match:
        return match.group(1)
    if path.as_posix() == "index.html":
        return SITE_URL + "/"
    if path.as_posix() == "en/index.html":
        return SITE_URL + "/en/"
    return SITE_URL + "/"


def _language(document: str, path: Path) -> str:
    if path.parts and path.parts[0].lower() == "en":
        return "en"
    match = re.search(r'<html\b[^>]*\blang=["\'](en)(?:-|["\'])', document, re.I)
    return "en" if match else "ko"


def _alternate_targets(document: str) -> dict[str, str]:
    targets: dict[str, str] = {}
    for match in ALTERNATE_RE.finditer(document):
        targets[match.group(1).lower()] = match.group(2)
    return targets


def build_navigation(language: str, is_archive: bool, language_target: str) -> str:
    if language == "en":
        links = [
            ("/en/#about", "ABOUT", False),
            ("/en/#domains", "DOMAINS", False),
            ("/en/#projects", "PROJECTS", False),
            ("/en/#library", "ARCHIVE", is_archive),
            ("/en/#contact", "CONTACT", False),
        ]
        switch_label, switch_lang, switch_aria = "KOREAN", "ko", "Switch language to Korean"
        nav_aria = "Primary navigation"
    else:
        links = [
            ("/#about", "ABOUT", False),
            ("/#domains", "DOMAINS", False),
            ("/#projects", "PROJECTS", False),
            ("/#blog", "ARCHIVE", is_archive),
            ("/#contact", "CONTACT", False),
        ]
        switch_label, switch_lang, switch_aria = "ENGLISH", "en", "Switch language to English"
        nav_aria = "주 메뉴"

    items = []
    for href, label, active in links:
        attrs = ' class="active" aria-current="page"' if active else ""
        dot = ' <span class="nav-dot" aria-hidden="true"></span>' if active else ""
        items.append(f'<a href="{href}"{attrs}>{label}{dot}</a>')
    items.append(
        f'<a class="language-switch" href="{language_target}" lang="{switch_lang}" '
        f'aria-label="{switch_aria}">{switch_label}</a>'
    )
    return (
        f'<nav class="primary-nav" id="primary-nav" aria-label="{nav_aria}">\n'
        + "\n".join(f"    {item}" for item in items)
        + "\n  </nav>"
    )


def normalize_document(path: Path, site_root: Path) -> bool:
    try:
        original = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise RuntimeError(f"Cannot read {path}: {exc}") from exc

    updated = bump_style_asset_version(original)
    if NAV_RE.search(updated):
        relative = path.relative_to(site_root)
        language = _language(original, relative)
        canonical = _canonical_url(original, relative)
        canonical_path = urlsplit(canonical).path or "/"
        is_archive = canonical_path.startswith("/archive/") or canonical_path.startswith("/en/archive/")
        alternates = _alternate_targets(original)
        default_target = "/en/" if language == "ko" else "/"
        language_target = alternates.get("en" if language == "ko" else "ko", default_target)
        nav = build_navigation(language, is_archive, language_target)
        updated = NAV_RE.sub(lambda _match: nav, updated, count=1)

    updated = inject_visitor_counter_script(updated)
    if updated != original:
        path.write_text(updated, encoding="utf-8", newline="\n")
        return True
    return False


def candidate_pages(site_root: Path) -> list[Path]:
    candidates = {
        site_root / "index.html",
        site_root / "en" / "index.html",
        site_root / "archive" / "index.html",
        site_root / "en" / "archive" / "index.html",
        site_root / "post.html",
        site_root / "about.html",
        site_root / "projects.html",
        site_root / "contact.html",
    }
    for folder in (site_root / "archive", site_root / "en" / "archive"):
        if folder.is_dir():
            candidates.update(folder.glob("*/index.html"))
    return sorted(path for path in candidates if path.is_file())


def normalize_site(site_root: Path) -> tuple[int, int]:
    root = site_root.resolve()
    if not root.is_dir():
        raise SystemExit(f"Site directory does not exist: {root}")
    pages = candidate_pages(root)
    changed = sum(normalize_document(path, root) for path in pages)
    print(f"[NAV] inspected={len(pages)} changed={changed}")
    return len(pages), changed


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--site-dir", default="pages-site")
    args = parser.parse_args()
    normalize_site(Path(args.site_dir))


if __name__ == "__main__":
    main()
