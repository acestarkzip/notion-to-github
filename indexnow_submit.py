#!/usr/bin/env python3
"""Notify IndexNow about canonical URLs changed by the Notion → Pages deployment.

The public key file is required by the IndexNow protocol. It is intentionally
served from the website root and is not a private credential.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

import requests

SITE_URL = "https://www.sssrobotics.com"
INDEXNOW_ENDPOINT = "https://api.indexnow.org/indexnow"
KEY_FILE_NAME = "5b73b22c926213fac95006576fa575af.txt"
MAX_URLS_PER_REQUEST = 10_000


def run_git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return result.stdout


def changed_paths(repo: Path) -> list[str]:
    """Return paths changed by the just-pushed commit, including deletions."""
    output = run_git(
        repo,
        "show",
        "--format=",
        "--name-status",
        "--no-renames",
        "HEAD",
    )
    paths: list[str] = []
    for line in output.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        # With --no-renames, name-status rows contain one path after the status.
        paths.extend(parts[1:])
    return paths


def load_post_url_maps(repo: Path) -> tuple[dict[str, str], dict[str, str]]:
    """Load current Markdown and Notion-ID mappings to canonical article URLs.

    The SEO builder writes seo_slug into blog-index.json before this notifier runs.
    During migration, legacy ID-based pages redirect to these readable canonical
    URLs, so IndexNow must submit the canonical slug URL, not the legacy redirect.
    """
    index_path = repo / "TIL" / "blog-index.json"
    if not index_path.is_file():
        return {}, {}

    try:
        payload = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"::warning::blog-index.json을 읽지 못했습니다: {exc}")
        return {}, {}

    markdown_map: dict[str, str] = {}
    page_id_map: dict[str, str] = {}
    for post in payload.get("posts", []):
        if not isinstance(post, dict):
            continue
        relative = str(post.get("path") or "").replace("\\", "/").lstrip("/")
        page_id = re.sub(r"[^0-9a-f]", "", str(post.get("notion_page_id") or "").lower())
        seo_slug = str(post.get("seo_slug") or "").strip().lower()

        if re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", seo_slug):
            canonical_url = f"{SITE_URL}/archive/{seo_slug}/"
        elif re.fullmatch(r"[0-9a-f]{32}", page_id):
            # Backward compatibility for an index created before readable slugs.
            canonical_url = f"{SITE_URL}/archive/{page_id}/"
        else:
            continue

        if relative:
            markdown_map[relative.lower()] = canonical_url
        if re.fullmatch(r"[0-9a-f]{32}", page_id):
            page_id_map[page_id] = canonical_url

    return markdown_map, page_id_map


def load_markdown_to_url_map(repo: Path) -> dict[str, str]:
    """Backward-compatible Markdown-to-canonical-URL map."""
    markdown_map, _page_id_map = load_post_url_maps(repo)
    return markdown_map


def urls_for_changed_paths(repo: Path, paths: list[str]) -> list[str]:
    markdown_map, page_id_map = load_post_url_maps(repo)
    urls: set[str] = set()

    for raw_path in paths:
        path = raw_path.replace("\\", "/").lstrip("./")

        if path == "index.html":
            urls.add(f"{SITE_URL}/")
            continue

        if path in {"blog.html", "archive/index.html"}:
            urls.add(f"{SITE_URL}/archive/")
            continue

        if path == "en/index.html":
            urls.add(f"{SITE_URL}/en/")
            continue

        if path in {"en/articles/index.html", "en/archive/index.html"}:
            urls.add(f"{SITE_URL}/en/archive/")
            continue

        english_article_match = re.fullmatch(
            r"(?:en/articles|en/archive)/([a-z0-9][a-z0-9-]*)/index\.html", path, re.IGNORECASE
        )
        if english_article_match:
            urls.add(f"{SITE_URL}/en/archive/{english_article_match.group(1)}/")
            continue

        post_match = re.fullmatch(r"(?:posts|archive)/([^/]+)/index\.html", path, re.IGNORECASE)
        if post_match:
            segment = post_match.group(1).lower()
            if re.fullmatch(r"[0-9a-f]{32}", segment):
                # A legacy ID URL now redirects to the matching readable canonical URL.
                # Notify the canonical destination, not the non-canonical redirect.
                mapped = page_id_map.get(segment)
                if mapped:
                    urls.add(mapped)
                else:
                    # Retain notifications for genuinely removed legacy pages.
                    urls.add(f"{SITE_URL}/archive/{segment}/")
            elif re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", segment):
                urls.add(f"{SITE_URL}/archive/{segment}/")
            continue

        if path.lower().startswith("til/") and path.lower().endswith(".md"):
            mapped = markdown_map.get(path.lower())
            if mapped:
                urls.add(mapped)

    return sorted(urls)


def sitemap_seed_urls(repo: Path) -> list[str]:
    """Return current public canonical URLs for a one-time initial IndexNow seed."""
    sitemap_path = repo / "sitemap.xml"
    if not sitemap_path.is_file():
        raise RuntimeError("Cannot seed IndexNow: sitemap.xml is missing.")

    import xml.etree.ElementTree as ET

    root = ET.parse(sitemap_path).getroot()
    urls: set[str] = set()
    for node in root.iter():
        if not node.tag.endswith("}loc") and node.tag != "loc":
            continue
        value = (node.text or "").strip()
        parsed = urlsplit(value)
        # Seed every canonical URL published on this exact HTTPS host, including
        # Korean and English landing pages plus both language editions of articles.
        if (
            parsed.scheme == "https"
            and parsed.netloc == "www.sssrobotics.com"
            and parsed.path.startswith("/")
            and not parsed.query
            and not parsed.fragment
        ):
            urls.add(value)
    return sorted(urls)


def read_and_verify_key(pages_repo: Path) -> tuple[str, str]:
    key_path = pages_repo / KEY_FILE_NAME
    if not key_path.is_file():
        raise RuntimeError(
            f"IndexNow public key file is missing: {key_path}. "
            "Merge the Pages key-file PR before enabling this workflow step."
        )

    key = key_path.read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"[A-Za-z0-9-]{8,128}", key):
        raise RuntimeError("IndexNow key must be 8–128 letters, digits, or hyphens.")

    key_location = f"{SITE_URL}/{KEY_FILE_NAME}"
    last_error = "key file has not become publicly available"

    # Verify that GitHub Pages is serving the exact key before submitting URLs.
    for attempt in range(1, 13):
        try:
            response = requests.get(
                key_location,
                headers={"Cache-Control": "no-cache"},
                timeout=15,
            )
            if response.status_code == 200 and response.text.strip() == key:
                print(f"[IndexNow] Public key file verified: {key_location}")
                return key, key_location
            last_error = (
                f"HTTP {response.status_code}; response body did not match "
                "the repository key"
            )
        except requests.RequestException as exc:
            last_error = str(exc)

        if attempt < 12:
            print(f"[IndexNow] Key verification attempt {attempt}/12: {last_error}")
            time.sleep(5)

    raise RuntimeError(f"Could not verify IndexNow key file: {last_error}")


def submit_urls(urls: list[str], key: str, key_location: str) -> None:
    if not urls:
        print("[IndexNow] No canonical content URLs changed; submission skipped.")
        return

    session = requests.Session()
    total_batches = (len(urls) + MAX_URLS_PER_REQUEST - 1) // MAX_URLS_PER_REQUEST

    for batch_index in range(total_batches):
        batch = urls[
            batch_index * MAX_URLS_PER_REQUEST:
            (batch_index + 1) * MAX_URLS_PER_REQUEST
        ]
        payload = {
            "host": "www.sssrobotics.com",
            "key": key,
            "keyLocation": key_location,
            "urlList": batch,
        }
        response = session.post(
            INDEXNOW_ENDPOINT,
            json=payload,
            headers={"Content-Type": "application/json; charset=utf-8"},
            timeout=30,
        )

        if response.status_code not in (200, 202):
            detail = (response.text or "").strip().replace("\n", " ")[:500]
            retry_after = response.headers.get("Retry-After")
            raise RuntimeError(
                f"IndexNow returned HTTP {response.status_code}. "
                f"Retry-After={retry_after!r}; response={detail!r}"
            )

        print(
            f"[IndexNow] Batch {batch_index + 1}/{total_batches} accepted: "
            f"{len(batch)} URL(s), HTTP {response.status_code}"
        )
        for url in batch:
            print(f"[IndexNow] submitted: {url}")


def main() -> int:
    repo = Path("pages-site").resolve()
    if not repo.is_dir():
        print("::warning::pages-site checkout not found; IndexNow was skipped.")
        return 0

    try:
        paths = changed_paths(repo)
        urls = set(urls_for_changed_paths(repo, paths))
        seed_mode = os.environ.get("INDEXNOW_SEED", "").strip().lower() == "true"
        if seed_mode:
            seed_urls = sitemap_seed_urls(repo)
            urls.update(seed_urls)
            print(f"[IndexNow] Initial seed mode: {len(seed_urls)} current sitemap URLs added.")

        urls = sorted(urls)
        print(f"[IndexNow] Changed paths in deployed commit: {len(paths)}")
        print(f"[IndexNow] Canonical URLs selected: {len(urls)}")

        if not urls:
            print("[IndexNow] No page-level URL changes to notify.")
            return 0

        key, key_location = read_and_verify_key(repo)
        submit_urls(urls, key, key_location)
        return 0
    except Exception as exc:  # Keep the optional notification visible in Actions.
        print(f"::warning::IndexNow submission failed; the site deployment remains successful: {exc}")
        return 0


if __name__ == "__main__":
    sys.exit(main())
