#!/usr/bin/env python3
"""Normalize SSS Robotics navigation across home, archive, and article HTML pages.

Runs after build_seo.py. Only generated article navigation may be replaced.
Hand-maintained navigation and stylesheet versions belong to the site repository.
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path
from urllib.parse import urlsplit
from site_ownership_guard import generated_article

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
            ("/#about", "소개", False),
            ("/#domains", "연구분야", False),
            ("/#projects", "프로젝트", False),
            ("/#blog", "아카이브", is_archive),
            ("/#contact", "문의", False),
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



def sync_article_ui(document: str, relative: Path, site_root: Path) -> str:
    """Use the current site-owned homepage navigation and shared asset versions."""
    language = _language(document, relative)
    home = site_root / ("en/index.html" if language == "en" else "index.html")
    source = home.read_text(encoding="utf-8")
    donor = NAV_RE.search(source)
    if donor is None or NAV_RE.search(document) is None:
        raise RuntimeError(f"Missing site-owned navigation: {relative}")
    nav = donor.group(0)
    target = _alternate_targets(document).get("ko" if language == "en" else "en", "/" if language == "en" else "/en/")
    from html import escape
    nav, count = re.subn(r'(<a\b(?=[^>]*\bclass=["\'][^"\']*\blanguage-switch\b)[^>]*\bhref=["\'])[^"\']+(["\'])', lambda m: m.group(1) + escape(target, quote=True) + m.group(2), nav, count=1, flags=re.I)
    if count != 1:
        raise RuntimeError(f"Missing language switch: {home}")
    anchor = "/en/#library" if language == "en" else "/#blog"
    nav, count = re.subn(r'(<a\b[^>]*\bhref=["\']' + re.escape(anchor) + r'["\'][^>]*)(>)(.*?)(</a>)', lambda m: m.group(1) + ' class="active" aria-current="page"' + m.group(2) + m.group(3) + ' <span class="nav-dot" aria-hidden="true"></span>' + m.group(4), nav, count=1, flags=re.I | re.S)
    if count != 1:
        raise RuntimeError(f"Missing archive navigation: {home}")
    document = NAV_RE.sub(lambda _: nav, document, count=1)
    for asset in ("sss-assistant-config.js", "sss-assistant.js", "member-auth-ui.js", "visitor-counter.js"):
        pattern = r'/js/' + re.escape(asset) + r'(?:\?v=[\w.-]+)?'
        match = re.search(pattern, source)
        if not match:
            raise RuntimeError(f"Missing shared asset {asset}: {home}")
        document, count = re.subn(pattern, lambda _: match.group(0), document)
        if count == 0:
            tag = '<script src="' + match.group(0) + '" defer'
            if asset == "visitor-counter.js":
                tag += ' data-sss-visitor-counter="true"'
            document = re.sub(r'</body\s*>', lambda m: tag + '></script>\n' + m.group(0), document, count=1, flags=re.I)
    return document

def normalize_document(path: Path, site_root: Path) -> bool:
    try:
        original = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise RuntimeError(f"Cannot read {path}: {exc}") from exc

    updated = original
    relative = path.relative_to(site_root)
    parts = relative.parts
    is_article_path = (
        len(parts) == 3 and parts[0] == "archive" and parts[-1] == "index.html"
    ) or (
        len(parts) == 4 and parts[:2] == ("en", "archive") and parts[-1] == "index.html"
    )
    if is_article_path and generated_article(original.encode('utf-8')) and NAV_RE.search(updated):
        updated = sync_article_ui(updated, relative, site_root)
    # Hand-maintained pages belong to the website repository; never inject UI.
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
