#!/usr/bin/env python3
"""Build SEO-ready static article pages, structured data, sitemap, and summary RSS from Notion index."""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import posixpath
import shutil
from datetime import date as date_cls, datetime, timezone
from email.utils import format_datetime
import xml.etree.ElementTree as ET
import re
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

import markdown
import nh3
from PIL import Image, ImageOps

from editorial_style import apply_public_editorial_style, apply_public_post_overrides

SITE_URL = "https://www.sssrobotics.com"
BRAND = "S급로봇연구소"
DEFAULT_DESCRIPTION = "NVIDIA Isaac Sim, OpenUSD, ROS 2 기반 로봇 시뮬레이션과 Physical AI 기술 문서 및 엔지니어링 사례를 소개합니다."

# English editions are published as static pages in the Pages repository.
# Keep this map in sync with the reciprocal hreflang links and sitemap entries.
ENGLISH_ARTICLE_PATHS = {
    "422d9e129df780f584bae0693319b79e": "/en/archive/isaac-sim-03-sensors-ros2/",
    "424d9e129df780df8a5def6ac34ae47f": "/en/archive/isaac-sim-04-urdf-carter-import/",
    "425d9e129df780aa8acae3b613c184fa": "/en/archive/isaac-sim-05-openusd-robot-assets-ik/",
    "420d9e129df780a9bd2dd0d943ef5000": "/en/archive/openusd-01-physical-ai-omniverse/",
    "420d9e129df78066b41fe79f70458698": "/en/archive/openusd-02-stage-scene-graph/",
}
ENGLISH_STATIC_PATHS = [
    "/en/",
    "/en/archive/",
    *ENGLISH_ARTICLE_PATHS.values(),
]
MANUAL_ENGLISH_ARTICLE_PATHS = dict(ENGLISH_ARTICLE_PATHS)
ENGLISH_TRANSLATION_MARKER = "<!-- SSS_ROBOTICS_AI_TRANSLATED_ENGLISH_PAGE -->"
KOREAN_STATIC_PATHS = ["/", "/archive/"]
KOREAN_RELEASE_DATE = "2026-12-10"

ENGLISH_RELEASE_DATE = "2026-12-01"

GENERATED_MARKER = "<!-- SSS_ROBOTICS_GENERATED_SEO_PAGE -->"
# Notion exporter keeps source media under TIL/..._assets. The SEO builder creates
# optimized, same-origin public derivatives under images/articles/{slug}/.
RAW_ASSET_BASE = os.environ.get(
    "GITHUB_RAW_BASE_URL",
    "https://raw.githubusercontent.com/acestarkzip/acestarkzip.github.io/main",
).strip().rstrip("/")
ARTICLE_IMAGE_DIR = "images/articles"
ARTICLE_IMAGE_MAX_DIMENSION = 1920
ARTICLE_IMAGE_WEBP_QUALITY = 88
ARTICLE_IMAGE_RESPONSIVE_WIDTHS = (480, 768, 960, 1440)
ARTICLE_IMAGE_SIZES = "(max-width: 800px) calc(100vw - 40px), 760px"
SITE_OPTIMIZED_IMAGE_DIR = "images/optimized"
SITE_BANNER_WIDTHS = (640, 768, 1280)
SITE_LOGO_WIDTHS = (96, 192, 320)
HOME_LATEST_POSTS_LIMIT = 5
HOME_LATEST_START_MARKER = "<!-- SSS_ROBOTICS_LATEST_POSTS_START -->"
HOME_LATEST_END_MARKER = "<!-- SSS_ROBOTICS_LATEST_POSTS_END -->"


def esc(value):
    return html.escape(str(value or ""), quote=True)


def sanitize_article_html(fragment: str) -> str:
    """Sanitize Notion-derived article HTML with a maintained allowlist sanitizer."""
    allowed_tags = {
        "a", "abbr", "acronym", "b", "blockquote", "code", "em", "i", "li",
        "ol", "strong", "ul", "p", "h1", "h2", "h3", "h4", "h5", "h6",
        "img", "pre", "hr", "br", "table", "thead", "tbody", "tr", "th",
        "td", "div", "span", "details", "summary", "sup", "sub", "u",
    }
    allowed_attributes = {
        "*": {"class"},
        "a": {"href", "title", "target"},
        "abbr": {"title"},
        "acronym": {"title"},
        "h1": {"id", "style"}, "h2": {"id", "style"},
        "h3": {"id", "style"}, "h4": {"id", "style"},
        "h5": {"id", "style"}, "h6": {"id", "style"},
        "img": {
            "src", "srcset", "sizes", "alt", "title", "width", "height",
            "class", "style", "decoding", "loading", "fetchpriority",
        },
        "p": {"class", "style"},
        "blockquote": {"class", "style"},
        "ul": {"class", "style"},
        "ol": {"class", "style"},
        "li": {"class", "style"},
        "div": {"class", "style"},
        "span": {"class", "style"},
        "th": {"align"},
        "td": {"align"},
    }
    allowed_css_properties = {
        "box-sizing", "width", "max-width", "height", "margin", "display",
        "border-radius", "list-style-position", "padding", "line-height",
        "border-left", "color", "background-color", "font-size", "text-align",
        "vertical-align", "scroll-margin-top",
    }
    return nh3.clean(
        str(fragment or ""),
        tags=allowed_tags,
        clean_content_tags={
            "script", "style", "iframe", "object", "embed", "svg", "math",
            "template", "noscript",
        },
        attributes=allowed_attributes,
        url_schemes={"http", "https", "mailto"},
        filter_style_properties=allowed_css_properties,
        strip_comments=True,
        link_rel="noopener noreferrer",
    )


SITE_FAVICON_BLOCK = (
    '  <!-- SSS Robotics optimized, multi-resolution favicon set -->\n'
    '  <link rel="icon" href="/favicon.ico" sizes="any">\n'
    '  <link rel="icon" type="image/png" sizes="64x64" href="/favicon-64.png">\n'
    '  <link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png">'
)


def normalize_site_favicon_links(page, page_id="unknown"):
    """Emit the same stable favicon links on every generated article page.

    The homepage uses a compact ICO/PNG pair and a dedicated 180px Apple icon.
    Generated post pages use the same stable, optimized paths.
    Existing icon-related links in post.html are removed first so repeated
    builds cannot accumulate duplicate declarations.
    """
    def keep_non_icon_link(match):
        tag = match.group(0)
        rel_match = re.search(
            r"\brel\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+))",
            tag,
            flags=re.I,
        )
        if not rel_match:
            return tag

        rel_value = next((value for value in rel_match.groups() if value is not None), "")
        rel_tokens = [token.lower() for token in rel_value.split()]
        is_icon_link = any(
            token in {"icon", "mask-icon", "fluid-icon"}
            or token.startswith("apple-touch-icon")
            for token in rel_tokens
        )
        return "" if is_icon_link else tag

    # Remove icon declarations regardless of attribute order or quote style.
    page = re.sub(r"<link\b[^>]*>", keep_non_icon_link, page, flags=re.I)
    # Remove comments from earlier favicon patches before adding the canonical one.
    page = re.sub(
        r"<!--[ \t]*SSS Robotics (?:current brand favicon[^>]*|official favicon[^>]*)-->[ \t]*\n?",
        "",
        page,
        flags=re.I,
    )

    head_end = re.search(r"</head\s*>", page, flags=re.I)
    if not head_end:
        raise RuntimeError(f"post.html has no closing head tag while building {page_id}")

    page = page[:head_end.start()] + SITE_FAVICON_BLOCK + "\n" + page[head_end.start():]

    # Guard against accidental duplicate favicon output if this helper changes later.
    icon_links = re.findall(r"<link\b[^>]*>", page, flags=re.I)
    icon_rel_values = []
    for tag in icon_links:
        rel_match = re.search(
            r"\brel\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+))",
            tag,
            flags=re.I,
        )
        if rel_match:
            rel_value = next((value for value in rel_match.groups() if value is not None), "")
            if any(
                token.lower() == "icon" or token.lower().startswith("apple-touch-icon")
                for token in rel_value.split()
            ):
                icon_rel_values.append(rel_value.lower())
    if sorted(icon_rel_values) != ["apple-touch-icon", "icon", "icon"]:
        raise RuntimeError(
            f"Unexpected favicon declarations for {page_id}: {icon_rel_values!r}"
        )

    return page


def safe_slug(page_id):
    value = re.sub(r"[^0-9a-fA-F-]", "", str(page_id or ""))
    if len(value.replace("-", "")) != 32:
        raise ValueError(f"Invalid Notion page ID: {page_id!r}")
    return value.replace("-", "").lower()




LEGACY_REDIRECT_MARKER = "<!-- SSS_ROBOTICS_LEGACY_URL_REDIRECT -->"
SLUG_MAP_SCHEMA_VERSION = 1
SLUG_MAP_NAME = "seo-slugs.json"

KOREAN_SLUG_TERMS = {
    "강화학습": "reinforcement learning",
    "머신러닝": "machine learning",
    "딥러닝": "deep learning",
    "컴퓨터 비전": "computer vision",
    "자율주행": "autonomous driving",
    "로보틱스": "robotics",
    "인공지능": "artificial intelligence",
    "휴머노이드": "humanoid",
    "시뮬레이션": "simulation",
    "하드웨어": "hardware",
    "아키텍처": "architecture",
    "알고리즘": "algorithm",
    "네트워크": "network",
    "자동화": "automation",
    "최적화": "optimization",
    "구현": "implementation",
    "설계": "design",
    "실시간": "real time",
    "연동": "integration",
    "센서": "sensor",
    "카메라": "camera",
    "라이다": "lidar",
    "데이터": "data",
    "이미지": "image",
    "객체": "object",
    "탐지": "detection",
    "분류": "classification",
    "예측": "prediction",
    "모델": "model",
    "학습": "learning",
    "분석": "analysis",
    "처리": "processing",
    "제어": "control",
    "통신": "communication",
    "프로젝트": "project",
    "개발": "development",
    "환경": "environment",
    "서버": "server",
    "리눅스": "linux",
    "우분투": "ubuntu",
    "파이썬": "python",
    "기초": "fundamentals",
    "기본": "fundamentals",
    "심화": "advanced",
    "개요": "overview",
    "실습": "lab",
    "가이드": "guide",
    "비교": "comparison",
    "활용": "application",
    "구성": "configuration",
    "구조": "structure",
    "핵심": "core",
    "원리": "principles",
    "성능": "performance",
    "보안": "security",
    "권한": "permissions",
    "파일": "file",
    "프로세스": "process",
    "컨테이너": "container",
    "클라우드": "cloud",
    "강의": "course",
    "실무": "practical",
    "사례": "case study",
    "현장": "field",
    "리포트": "report",
    "에셋": "assets",
    "자산": "assets",
    "장애물": "obstacle",
    "경로": "path",
    "계층": "hierarchy",
    "씬": "scene",
    "그래프": "graph",
    "메모리": "memory",
    "연산": "computing",
    "함수": "functions",
    "포인터": "pointers",
    "문자열": "strings",
    "라이브러리": "library",
    "표준": "standard",
    "자료형": "data types",
    "반복문": "loops",
    "조건문": "conditionals",
    "예외": "exceptions",
    "테스트": "testing",
    "검증": "validation",
    "기술": "engineering",
    "기록": "documentation",
    "콘텐츠": "content",
    "시장": "market",
    "동향": "trends",
}

SLUG_STOP_WORDS = {
    "a", "an", "and", "are", "as", "at", "by", "for", "from", "how",
    "in", "into", "is", "of", "on", "or", "the", "to", "using", "with",
    "why", "what", "및", "the",
}


def is_valid_article_slug(value):
    value = str(value or "").strip()
    return bool(
        len(value) <= 90
        and re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", value)
    )


def article_slug(post):
    value = str(post.get("seo_slug") or "").strip()
    if not is_valid_article_slug(value):
        raise ValueError(
            f"Article has no valid SEO slug: {post.get('notion_page_id')!r}"
        )
    return value


def generate_article_slug(post, page_id):
    """Create a readable ASCII URL segment from the article title and topic tags."""
    title = str(post.get("title") or "")
    tags = notion_tag_names(post)
    source = title + " " + " ".join(str(tag) for tag in tags)

    replacements = (
        (r"open\s*usd", " openusd "),
        (r"isaac\s*sim", " isaac sim "),
        (r"isaac\s*lab", " isaac lab "),
        (r"ros\s*2", " ros2 "),
        (r"c\+\+", " cpp "),
        (r"c\s*#", " csharp "),
        (r"3d", " 3d "),
    )
    for pattern, replacement in replacements:
        source = re.sub(pattern, replacement, source, flags=re.I)

    for korean, english in sorted(
        KOREAN_SLUG_TERMS.items(), key=lambda item: len(item[0]), reverse=True
    ):
        source = source.replace(korean, " " + english + " ")

    words = re.findall(r"[a-z0-9]+", source.lower())
    normalized = []
    for word in words:
        if word in SLUG_STOP_WORDS or word in normalized:
            continue
        normalized.append(word)

    # Preserve the most informative title terms; tags are already appended as
    # a fallback source when a Korean title contains few Latin/technical tokens.
    normalized = normalized[:10]
    slug = "-".join(normalized).strip("-")
    if not slug:
        slug = "technical-note"
    slug = slug[:90].rstrip("-")
    if len(slug) < 3:
        slug = "technical-note"
    return slug


def load_or_create_article_slugs(site_root, posts):
    """Persist one readable, immutable Korean slug per Notion page ID."""
    map_path = Path(site_root) / SLUG_MAP_NAME
    stored = {}
    if map_path.is_file():
        try:
            payload = json.loads(map_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise RuntimeError(f"Cannot read {SLUG_MAP_NAME}: {error}") from error
        if not isinstance(payload, dict) or not isinstance(payload.get("pages"), dict):
            raise RuntimeError(
                f"{SLUG_MAP_NAME} must contain an object named 'pages'; refusing to reset URL mappings"
            )
        stored = payload["pages"]

    page_records = {}
    reserved = {}
    for raw_id, raw_record in stored.items():
        page_id = safe_slug(raw_id)
        if isinstance(raw_record, dict):
            record = dict(raw_record)
            existing_slug = str(record.get("ko") or record.get("slug") or "").strip()
        elif isinstance(raw_record, str):
            record = {"ko": raw_record}
            existing_slug = raw_record.strip()
        else:
            raise RuntimeError(f"Invalid slug-map entry for Notion page {page_id}")
        if not is_valid_article_slug(existing_slug):
            raise RuntimeError(
                f"Invalid stored Korean slug for Notion page {page_id}: {existing_slug!r}"
            )
        if existing_slug in reserved and reserved[existing_slug] != page_id:
            raise RuntimeError(
                f"Duplicate stored SEO slug {existing_slug!r} maps to multiple Notion pages"
            )
        reserved[existing_slug] = page_id
        record["ko"] = existing_slug
        page_records[page_id] = record

    slug_by_id = {}
    for post in posts:
        page_id = safe_slug(post.get("notion_page_id"))
        record = page_records.get(page_id, {})
        slug = str(record.get("ko") or "").strip()
        if not slug:
            slug = generate_article_slug(post, page_id)
            owner = reserved.get(slug)
            if owner and owner != page_id:
                slug = f"{slug}-{page_id[:6]}"
            if slug in reserved and reserved[slug] != page_id:
                raise RuntimeError(
                    f"Could not allocate a unique SEO slug for Notion page {page_id}"
                )
            reserved[slug] = page_id
        record["ko"] = slug
        english_path = ENGLISH_ARTICLE_PATHS.get(page_id)
        if english_path:
            record["en"] = english_path
        else:
            record.pop("en", None)
        page_records[page_id] = record
        post["seo_slug"] = slug
        slug_by_id[page_id] = slug

    output = {
        "schema_version": SLUG_MAP_SCHEMA_VERSION,
        "strategy": "stable-notion-page-id-to-readable-url",
        "pages": {
            page_id: page_records[page_id]
            for page_id in sorted(page_records)
        },
    }
    temporary = map_path.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps(output, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(map_path)
    return slug_by_id


def is_generated_legacy_article_page(old_text, old_id):
    if LEGACY_REDIRECT_MARKER in old_text:
        return True
    expected_canonicals = {f"{SITE_URL}/posts/{old_id}/", f"{SITE_URL}/archive/{old_id}/"}
    canonical_match = re.search(
        r"<link\s+rel=[\"']canonical[\"']\s+href=[\"']([^\"']+)[\"']",
        old_text,
        flags=re.I,
    )
    if GENERATED_MARKER in old_text:
        return bool(canonical_match and canonical_match.group(1) in expected_canonicals)
    if not re.fullmatch(r"[0-9a-f]{32}", str(old_id or "")):
        return False
    has_blogposting = re.search(r'"@type"\s*:\s*"BlogPosting"', old_text)
    author_pattern = (
        r"<meta\s+name=[\"']author[\"']\s+content=[\"']"
        + re.escape(BRAND)
        + r"[\"']"
    )
    return bool(
        canonical_match
        and canonical_match.group(1) in expected_canonicals
        and has_blogposting
        and re.search(author_pattern, old_text, flags=re.I)
    )


def write_legacy_article_redirect(site_root, page_id, slug, title):
    """Replace an existing generated ID-based article with a zero-second redirect page.

    GitHub Pages static hosting does not let this workflow set an HTTP 301 status.
    The legacy URL therefore remains available as a lightweight redirect document.
    """
    legacy_path = Path(site_root) / "posts" / page_id / "index.html"
    if not legacy_path.is_file():
        return False
    try:
        old_text = legacy_path.read_text(encoding="utf-8")
    except OSError as error:
        raise RuntimeError(f"Cannot read legacy article page {legacy_path}: {error}") from error
    if not is_generated_legacy_article_page(old_text, page_id):
        print(
            f"[WARN] legacy URL was not overwritten because the page is not recognized "
            f"as a generated article: {legacy_path}"
        )
        return False

    target = f"{SITE_URL}/archive/{slug}/"
    title_text = esc(title or "기술 문서")
    script_target = json.dumps(target, ensure_ascii=False).replace("</", "<\\/")
    redirect_html = f"""<!doctype html>
{LEGACY_REDIRECT_MARKER}
<html lang="ko">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="refresh" content="0; url={esc(target)}">
  <link rel="canonical" href="{esc(target)}">
  <title>{title_text} | S급로봇연구소</title>
  <script>window.location.replace({script_target});</script>
</head>
<body>
  <p>이 기술 문서의 주소가 변경되었습니다.</p>
  <p><a href="{esc(target)}">새 기술 문서 주소로 이동</a></p>
</body>
</html>
"""
    legacy_path.write_text(redirect_html, encoding="utf-8", newline="\n")
    return True


def resolve_site_page_file(site_root, public_path):
    """Resolve a public URL path to its physical file in the GitHub Pages checkout.

    Directory-style URLs (for example /en/archive/example/) map to index.html.
    Explicit file paths such as /sitemap.xml or /about.html remain unchanged.
    """
    raw_path = str(public_path or "").split("?", 1)[0].split("#", 1)[0].strip()
    if not raw_path:
        raise ValueError("Cannot resolve an empty public site path")
    relative = Path(raw_path.lstrip("/"))
    if raw_path.endswith("/") or not relative.suffix:
        relative = relative / "index.html"
    return Path(site_root) / relative


def update_english_article_hreflang(site_root, slug_by_id):
    """Keep each manually published English article paired with its Korean slug."""
    link_pattern = re.compile(r"<link\b[^>]*>", re.I)
    anchor_pattern = re.compile(r"<a\b[^>]*>", re.I)
    changed = 0
    for page_id, english_path in ENGLISH_ARTICLE_PATHS.items():
        page_path = resolve_site_page_file(site_root, english_path)
        if not page_path.is_file():
            raise RuntimeError(f"Missing English article paired with Korean post {page_id}: {page_path}")
        korean_slug = slug_by_id.get(page_id)
        if not korean_slug:
            # Keep the existing bilingual page intact if its Korean edition is not active.
            continue
        korean_url = f"{SITE_URL}/archive/{korean_slug}/"
        content = page_path.read_text(encoding="utf-8")
        replacements = {"hreflang": 0, "switch": 0}

        def update_link(match):
            tag = match.group(0)
            if (
                re.search(r"\brel=[\"']alternate[\"']", tag, re.I)
                and re.search(r"\bhreflang=[\"']ko[\"']", tag, re.I)
            ):
                updated = re.sub(
                    r"(\bhref\s*=\s*)([\"']).*?\2",
                    lambda href_match: href_match.group(1)
                    + href_match.group(2)
                    + esc(korean_url)
                    + href_match.group(2),
                    tag,
                    count=1,
                    flags=re.I,
                )
                replacements["hreflang"] += 1
                return updated
            return tag

        content = link_pattern.sub(update_link, content)

        def update_switch(match):
            tag = match.group(0)
            if (
                re.search(r"\bclass=[\"'][^\"']*\blanguage-switch\b", tag, re.I)
                and re.search(r"\blang=[\"']ko[\"']", tag, re.I)
            ):
                updated = re.sub(
                    r"(\bhref\s*=\s*)([\"']).*?\2",
                    lambda href_match: href_match.group(1)
                    + href_match.group(2)
                    + esc(korean_url)
                    + href_match.group(2),
                    tag,
                    count=1,
                    flags=re.I,
                )
                replacements["switch"] += 1
                return updated
            return tag

        content = anchor_pattern.sub(update_switch, content)
        if replacements["hreflang"] != 1 or replacements["switch"] != 1:
            raise RuntimeError(
                f"Expected one Korean hreflang and language switch in {page_path}; "
                f"found {replacements}"
            )
        page_path.write_text(content, encoding="utf-8", newline="\n")
        validate_blogposting_page(
            content,
            canonical=SITE_URL + english_path,
            english_url=SITE_URL + english_path,
        )
        changed += 1
    return changed


def extract_jsonld_objects(page_text):
    objects = []
    pattern = re.compile(
        r"<script\b[^>]*type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>",
        re.I | re.S,
    )
    for match in pattern.finditer(str(page_text or "")):
        try:
            value = json.loads(match.group(1).strip())
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            objects.append(value)
        elif isinstance(value, list):
            objects.extend(item for item in value if isinstance(item, dict))
    return objects


def validate_blogposting_page(page_text, canonical=None, english_url=None):
    """Fail the build if an article's canonical or essential Article schema is incomplete."""
    canonical_match = re.search(
        r"<link\s+rel=[\"']canonical[\"']\s+href=[\"']([^\"']+)[\"']",
        page_text,
        re.I,
    )
    actual_canonical = canonical_match.group(1) if canonical_match else ""
    if canonical and actual_canonical != canonical:
        raise RuntimeError(
            f"Article canonical mismatch: expected {canonical!r}, got {actual_canonical!r}"
        )
    objects = extract_jsonld_objects(page_text)
    article = next(
        (item for item in objects if item.get("@type") in {"BlogPosting", "Article"}),
        None,
    )
    if not article:
        raise RuntimeError("Article page is missing BlogPosting/Article JSON-LD")
    required = ("headline", "description", "image", "author", "publisher", "datePublished", "dateModified", "mainEntityOfPage")
    missing = [key for key in required if not article.get(key)]
    if missing:
        raise RuntimeError("Article JSON-LD is missing required fields: " + ", ".join(missing))
    images = article.get("image")
    if not isinstance(images, list) or not images or not str(images[0]).startswith(("https://", "http://")):
        raise RuntimeError("Article JSON-LD image must contain an absolute HTTP(S) image URL")
    if not isinstance(article.get("author"), dict) or not isinstance(article.get("publisher"), dict):
        raise RuntimeError("Article JSON-LD author and publisher must be structured objects")
    if article.get("inLanguage") not in {"ko-KR", "en"}:
        raise RuntimeError(f"Unexpected Article JSON-LD language: {article.get('inLanguage')!r}")
    if english_url:
        expected_ko = re.search(
            r"<link\b(?=[^>]*\brel=[\"']alternate[\"'])(?=[^>]*\bhreflang=[\"']ko[\"'])[^>]*\bhref=[\"']([^\"']+)[\"']",
            page_text,
            re.I,
        )
        if not expected_ko:
            raise RuntimeError("English article is missing its reciprocal Korean hreflang link")
        if SITE_URL + "/archive/" not in expected_ko.group(1):
            raise RuntimeError("English article Korean hreflang does not point to the Korean article path")
    return article


def update_english_archive_page_html(site_root, posts, translations):
    """Update visible English archive cards while preserving the five hand-written cards."""
    archive_path = Path(site_root) / "en" / "archive" / "index.html"
    if not archive_path.is_file():
        raise RuntimeError(f"Missing English archive index: {archive_path}")

    content = archive_path.read_text(encoding="utf-8")
    start_marker = "<!-- SSS_ENGLISH_STATIC_ARCHIVE_START -->"
    end_marker = "<!-- SSS_ENGLISH_STATIC_ARCHIVE_END -->"
    if content.count(start_marker) != 1 or content.count(end_marker) != 1:
        raise RuntimeError(
            "en/archive/index.html must contain exactly one SSS_ENGLISH_STATIC_ARCHIVE_START/END marker pair"
        )
    start = content.index(start_marker) + len(start_marker)
    end = content.index(end_marker)
    if end < start:
        raise RuntimeError("English archive markers are reversed")

    existing_html = content[start:end]
    existing_cards = re.findall(
        r"<a\b(?=[^>]*\bclass=['\"][^'\"]*\bpost-item\b)[^>]*>.*?</a>",
        existing_html,
        flags=re.I | re.S,
    )
    manual_paths = set(MANUAL_ENGLISH_ARTICLE_PATHS.values())
    manual_cards = []
    for card in existing_cards:
        opening = re.search(r"<a\b[^>]*>", card, flags=re.I | re.S)
        href = re.search(r"\bhref=['\"]([^'\"]+)['\"]", opening.group(0), flags=re.I) if opening else None
        if not href:
            continue
        path = urlsplit(href.group(1)).path
        if not path.endswith("/"):
            path += "/"
        if path in manual_paths:
            manual_cards.append(card)

    generated_cards = []
    generated_index = 0
    for post in posts:
        page_id = safe_slug(post.get("notion_page_id"))
        if page_id in MANUAL_ENGLISH_ARTICLE_PATHS:
            continue
        translation = translations.get(page_id)
        english_path = ENGLISH_ARTICLE_PATHS.get(page_id)
        if not translation or not english_path:
            continue

        raw_date = (
            normalize_iso_datetime(post.get("date"))
            or normalize_iso_datetime(post.get("created_time"))
        )
        date_value = raw_date[:10]
        try:
            date_object = date_cls.fromisoformat(date_value)
        except (TypeError, ValueError):
            print(f"[WARN] English archive card skipped because date is invalid: {page_id}")
            continue

        title = str(translation.get("title") or "").strip()
        description = trim_description(translation.get("description"), 155)
        if not title or not description:
            continue

        # Show only already-English technical tags here. The article title and
        # summary are translated text, while Korean-only taxonomy tags are hidden
        # rather than leaking untranslated UI labels into the English archive.
        tags = [
            tag for tag in notion_tag_names(post)
            if tag and not re.search(r"[가-힣]", tag)
        ][:4]
        topics = "|".join(tags)
        category = " / ".join(tag.upper() for tag in tags[:3]) or "TECHNICAL DOCUMENTATION"

        raw_number = post.get("number")
        try:
            number = int(raw_number)
        except (TypeError, ValueError, OverflowError):
            generated_index += 1
            number = generated_index

        pretty_date = date_object.strftime("%B %d, %Y").replace(" 0", " ")
        chips = "".join(
            f'<span class="post-tag-chip">{esc(tag)}</span>'
            for tag in tags
        )
        card = (
            f'<a class="post-item" href="{esc(english_path)}" '
            f'data-date="{esc(date_value)}" data-topics="{esc(topics)}" '
            f'aria-label="{esc(title)}, {esc(pretty_date)}">'
            f'<span class="post-number">{number:02d}</span>'
            f'<time class="post-date" datetime="{esc(date_value)}">{date_value.replace("-", ".")}</time>'
            f'<span class="post-main"><span class="post-category">{esc(category)}</span>'
            f'<span class="post-title">{esc(title)}</span></span>'
            f'<span class="post-tags">{chips}</span>'
            f'<span class="post-memo">{esc(description)}</span>'
            '<span class="post-arrow" aria-hidden="true">↗</span>'
            '</a>'
        )
        generated_cards.append(card)

    cards = manual_cards + generated_cards
    cards.sort(
        key=lambda card: (
            (re.search(r'\bdata-date=["\'](\d{4}-\d{2}-\d{2})["\']', card, re.I) or [None, ""])[1],
            card,
        ),
        reverse=True,
    )
    rendered_cards = "\n    ".join(cards)
    updated = (
        content[:start]
        + "\n    "
        + rendered_cards
        + "\n    "
        + content[end:]
    )

    count_pattern = re.compile(
        r'(<strong\b[^>]*\bid=["\']post-count["\'][^>]*>).*?(</strong>)',
        re.I | re.S,
    )
    updated, count_replaced = count_pattern.subn(
        lambda match: match.group(1) + f"{len(cards):02d}" + match.group(2),
        updated,
        count=1,
    )
    if count_replaced != 1:
        raise RuntimeError("en/archive/index.html must contain exactly one #post-count element")
    card_start = start_marker_index(updated, start_marker)
    card_end = updated.index(end_marker, card_start)
    actual_cards = re.findall(
        r"<a\b(?=[^>]*\bclass=['\"][^'\"]*\bpost-item\b)[^>]*>",
        updated[card_start:card_end],
        flags=re.I | re.S,
    )
    if len(actual_cards) != len(cards):
        raise RuntimeError(
            f"English archive card count mismatch: rendered={len(cards)}, detected={len(actual_cards)}"
        )
    archive_path.write_text(updated, encoding="utf-8", newline="\n")
    print(
        f"[EN] wrote {len(generated_cards)} translated entries and preserved "
        f"{len(manual_cards)} manual entries in en/archive/index.html"
    )
    return len(cards)



def update_english_homepage_cards(site_root, posts, translations):
    """Show the five newest available English articles on the English homepage."""
    home_path = Path(site_root) / "en" / "index.html"
    if not home_path.is_file():
        raise RuntimeError(f"Missing English homepage: {home_path}")

    content = home_path.read_text(encoding="utf-8")
    start_marker = "<!-- SSS_ENGLISH_HOME_LIBRARY_START -->"
    end_marker = "<!-- SSS_ENGLISH_HOME_LIBRARY_END -->"
    if content.count(start_marker) != 1 or content.count(end_marker) != 1:
        raise RuntimeError(
            "en/index.html must contain exactly one SSS_ENGLISH_HOME_LIBRARY_START/END marker pair"
        )
    start = content.index(start_marker) + len(start_marker)
    end = content.index(end_marker)
    if end < start:
        raise RuntimeError("English homepage library markers are reversed")

    existing_html = content[start:end]
    existing_cards = re.findall(
        r'<a\b(?=[^>]*\bclass="[^"]*\ben-article-card\b)[^>]*>.*?</a>',
        existing_html,
        flags=re.I | re.S,
    )
    manual_paths = set(MANUAL_ENGLISH_ARTICLE_PATHS.values())
    cards = []
    for card in existing_cards:
        opening = re.search(r'<a\b[^>]*>', card, flags=re.I | re.S)
        href = re.search(r'\bhref="([^"]+)"', opening.group(0), flags=re.I) if opening else None
        if not href:
            continue
        path = urlsplit(href.group(1)).path
        if not path.endswith("/"):
            path += "/"
        if path not in manual_paths:
            continue
        meta = re.search(
            r'<span\b[^>]*class="[^"]*\ben-card-meta\b[^"]*">(.*?)</span>',
            card,
            flags=re.I | re.S,
        )
        date_match = re.search(r'\b(\d{4}-\d{2}-\d{2})\b', meta.group(1) if meta else "")
        if not date_match:
            continue
        cards.append({
            "date": date_match.group(1),
            "html": card,
            "path": path,
        })

    for post in posts:
        page_id = safe_slug(post.get("notion_page_id"))
        if page_id in MANUAL_ENGLISH_ARTICLE_PATHS:
            continue
        translation = translations.get(page_id)
        english_path = ENGLISH_ARTICLE_PATHS.get(page_id)
        if not translation or not english_path:
            continue

        raw_date = (
            normalize_iso_datetime(post.get("date"))
            or normalize_iso_datetime(post.get("created_time"))
        )
        date_value = raw_date[:10]
        try:
            date_cls.fromisoformat(date_value)
        except (TypeError, ValueError):
            print(f"[WARN] English homepage card skipped because date is invalid: {page_id}")
            continue

        title = str(translation.get("title") or "").strip()
        description = trim_description(translation.get("description"), 155)
        if not title or not description:
            continue

        tags = [
            tag for tag in notion_tag_names(post)
            if tag and not re.search(r"[가-힣]", tag)
        ][:4]
        category = " / ".join(tag.upper() for tag in tags[:3]) or "TECHNICAL DOCUMENTATION"
        meta = f"{category} · {date_value}"
        card = (
            f'<a class="en-article-card" href="{esc(english_path)}">'
            f'<span class="en-card-meta">{esc(meta)}</span>'
            f'<h3>{esc(title)}</h3>'
            f'<p>{esc(description)}</p>'
            '<span class="en-card-link">READ ARTICLE ↗</span>'
            '</a>'
        )
        cards.append({
            "date": date_value,
            "html": card,
            "path": english_path,
        })

    cards.sort(
        key=lambda item: (item["date"], item["path"]),
        reverse=True,
    )
    selected = cards[:5]
    rendered_cards = "\n".join(item["html"] for item in selected)
    updated = (
        content[:start]
        + "\n"
        + rendered_cards
        + "\n"
        + content[end:]
    )
    home_path.write_text(updated, encoding="utf-8", newline="\n")
    print(
        f"[EN] wrote {len(selected)} latest English homepage cards "
        f"from {len(cards)} available English articles"
    )
    return len(selected)



def start_marker_index(content, marker):
    """Return the first character after a unique marker."""
    if content.count(marker) != 1:
        raise RuntimeError(f"Expected exactly one marker: {marker}")
    return content.index(marker) + len(marker)


def update_archive_collection_jsonld(site_root, relative_path, canonical, name, description, language, entries):
    """Add CollectionPage/ItemList JSON-LD to an archive page without duplicating scripts."""
    schema = {
        "@context": "https://schema.org",
        "@type": "CollectionPage",
        "@id": canonical + "#collection",
        "url": canonical,
        "name": name,
        "description": description,
        "inLanguage": language,
        "mainEntity": {
            "@type": "ItemList",
            "itemListOrder": "https://schema.org/ItemListOrderDescending",
            "numberOfItems": len(entries),
            "itemListElement": [
                {
                    "@type": "ListItem",
                    "position": position,
                    "item": {
                        "@type": "Article",
                        "@id": entry["url"] + "#article",
                        "headline": entry["title"],
                        "url": entry["url"],
                    },
                }
                for position, entry in enumerate(entries, start=1)
            ],
        },
    }
    encoded = json.dumps(schema, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    block = (
        "<!-- SSS_ROBOTICS_ARCHIVE_JSONLD -->\n"
        '<script type="application/ld+json" id="sss-robotics-archive-schema">'
        + encoded
        + "</script>"
    )
    page_path = Path(site_root) / relative_path
    if not page_path.is_file():
        raise RuntimeError(f"Missing archive page for CollectionPage JSON-LD: {page_path}")
    content = page_path.read_text(encoding="utf-8")
    marker_pattern = re.compile(
        r"<!-- SSS_ROBOTICS_ARCHIVE_JSONLD -->\s*<script\b[^>]*id=[\"']sss-robotics-archive-schema[\"'][^>]*>.*?</script>",
        re.I | re.S,
    )
    if marker_pattern.search(content):
        content = marker_pattern.sub(lambda _match: block, content, count=1)
    else:
        head_end = re.search(r"</head\s*>", content, re.I)
        if not head_end:
            raise RuntimeError(f"Archive page has no </head>: {page_path}")
        content = content[:head_end.start()] + block + "\n" + content[head_end.start():]
    page_path.write_text(content, encoding="utf-8", newline="\n")
    parsed = extract_jsonld_objects(content)
    if not any(item.get("@type") == "CollectionPage" for item in parsed):
        raise RuntimeError(f"CollectionPage JSON-LD was not written to {page_path}")



def trim_description(value, max_chars=155):
    """Normalize and cap a search description without cutting a word in half."""
    value = html.unescape(str(value or ""))
    value = re.sub(r"<[^>]+>", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    value = value.strip(" \t\r\n-—|:;,.·")
    if len(value) <= max_chars:
        return value

    shortened = value[:max_chars].rsplit(" ", 1)[0].rstrip(" ,;:-—·")
    if not shortened:
        shortened = value[:max_chars].rstrip(" ,;:-—·")
    if shortened and not shortened.endswith((".", "…", "!", "?")):
        shortened += "…"
    return shortened


def description_from(markdown_text, memo):
    """Use the Notion memo first; fall back to meaningful article text.

    The memo is the editorial summary maintained specifically for the archive,
    so it should take precedence over introductory material such as YouTube
    links, greetings, and video announcements in the body.
    """
    # SEO_MEMO_FIRST_2026
    memo_description = trim_description(memo)
    if memo_description:
        return memo_description

    text = re.sub(r"<!--.*?-->", " ", str(markdown_text or ""), flags=re.S)
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    lines = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(("#", ">", "|", "---")):
            continue
        # Do not use generated table-of-contents entries as search snippets.
        if re.match(r"^\s*(?:[-*+] |\d+\. )?\[[^]]+\]\(#notion-heading-[0-9a-f]{32}\)", line, re.I):
            continue
        # Ignore social/video promotion lines and generic channel greetings.
        if re.match(r"^(?:[•·*+\-]\s*)?(?:youtube|유튜브)\s*[:：]", line, re.I):
            continue
        if re.match(
            r"^(?:안녕하세요|반갑습니다)[!！,.\s]*(?:s급\s*로봇\s*연구소|sss\s*robotics)",
            line,
            re.I,
        ):
            continue

        line = re.sub(r"!\[([^]]*)\]\([^)]*\)", r"\1", line)
        line = re.sub(r"\[([^]]+)\]\([^)]*\)", r"\1", line)
        line = re.sub(r"[`*_~]", "", line)
        line = re.sub(r"<[^>]+>", " ", line)
        line = re.sub(r"\s+", " ", line).strip()
        if line and not line.startswith(("http://", "https://")):
            lines.append(line)
        if sum(map(len, lines)) >= 180:
            break

    body_description = trim_description(" ".join(lines))
    return body_description or trim_description(memo) or DEFAULT_DESCRIPTION


def build_rss_feed(dated_posts, built_at=None):
    """Build a compact RSS feed containing summaries, links, dates, and categories.

    Full article HTML stays on canonical article pages. Keeping it out of
    content:encoded avoids duplicating article markup and image references. This
    compact feed is regenerated on every scheduled and manual Notion deployment.
    """
    atom_ns = "http://www.w3.org/2005/Atom"
    ET.register_namespace("atom", atom_ns)
    rss = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = f"{BRAND} 기술 아카이브"
    ET.SubElement(channel, "link").text = f"{SITE_URL}/archive/"
    ET.SubElement(channel, "description").text = DEFAULT_DESCRIPTION
    ET.SubElement(channel, "language").text = "ko-KR"
    ET.SubElement(channel, f"{{{atom_ns}}}link", {
        "href": f"{SITE_URL}/rss.xml", "rel": "self", "type": "application/rss+xml"
    })

    build_time = built_at or datetime.now(timezone.utc)
    if build_time.tzinfo is None:
        build_time = build_time.replace(tzinfo=timezone.utc)
    ET.SubElement(channel, "lastBuildDate").text = format_datetime(
        build_time.astimezone(timezone.utc), usegmt=True
    )

    for post_date, post, link, content in dated_posts:
        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = content["title"]
        ET.SubElement(item, "link").text = link
        ET.SubElement(item, "guid", {"isPermaLink": "true"}).text = link
        published = datetime.combine(post_date, datetime.min.time(), tzinfo=timezone.utc)
        ET.SubElement(item, "pubDate").text = format_datetime(published, usegmt=True)
        ET.SubElement(item, "description").text = content["description"]
        for tag in content.get("tags", []):
            ET.SubElement(item, "category").text = tag

    return rss


def normalize_iso_datetime(value, fallback_date=""):
    """Return a Schema.org-friendly ISO datetime/date without inventing timestamps."""
    raw = str(value or "").strip()
    if raw:
        # A Notion date property is often date-only; keep it date-only rather than
        # inventing a midnight UTC timestamp. last_edited_time remains a datetime.
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
            try:
                return date_cls.fromisoformat(raw).isoformat()
            except ValueError:
                return ""
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        except ValueError:
            try:
                return date_cls.fromisoformat(raw[:10]).isoformat()
            except ValueError:
                pass
    if fallback_date:
        try:
            return date_cls.fromisoformat(str(fallback_date)[:10]).isoformat()
        except ValueError:
            pass
    return ""


def notion_tag_names(post):
    """Read tag names from the current Notion-authoritative blog-index schema."""
    names = []
    for tag in post.get("tags", []) or []:
        if isinstance(tag, dict):
            name = str(tag.get("name") or "").strip()
        else:
            name = str(tag or "").strip()
        if name and name not in names:
            names.append(name)
    return names


GENERIC_RELATION_TAGS = {
    "가이드", "리서치", "프로젝트", "인사이트", "학습", "기록", "기타",
}
RELATION_TOPIC_TERMS = (
    "isaac sim", "isaac lab", "openusd", "omniverse", "physical ai",
    "sim-to-real", "sim to real", "ros 2", "ros2", "urdf", "lidar",
    "moveit 2", "moveit", "nav2", "robotics", "robot", "로보틱스",
    "강화학습", "reinforcement learning", "digital twin", "디지털 트윈",
    "c++", "python", "linux", "machine learning", "deep learning",
    "computer vision", "cnn", "rnn", "lstm", "pytorch", "numpy",
    "pandas", "llm", "rag", "mcp", "tool calling", "transformer",
    "openai api", "에이전트", "agent",
)


def article_topic_terms(post):
    text = " ".join((
        str(post.get("title") or ""),
        str(post.get("memo") or ""),
        " ".join(notion_tag_names(post)),
    )).lower()
    return {term for term in RELATION_TOPIC_TERMS if term in text}


def article_series_key(title):
    match = re.match(r"^\s*(.*?)\s+#\d+\s*[|｜]", str(title or ""), flags=re.I)
    return re.sub(r"\s+", " ", match.group(1)).strip().lower() if match else ""


def related_posts_for(source_post, candidates, limit=3):
    """Choose a small set of genuinely related active posts.

    Strong signals: the same numbered series, a shared non-generic Notion tag,
    and specific technical terms in the title/summary. Generic tags such as
    '가이드' and '리서치' never create a relationship by themselves.
    """
    source_id = safe_slug(source_post.get("notion_page_id"))
    source_series = article_series_key(source_post.get("title"))
    source_tags = {
        tag.lower() for tag in notion_tag_names(source_post)
        if tag.lower() not in GENERIC_RELATION_TAGS
    }
    source_terms = article_topic_terms(source_post)
    ranked = []

    for candidate in candidates:
        candidate_id = safe_slug(candidate.get("notion_page_id"))
        if candidate_id == source_id:
            continue

        score = 0
        candidate_series = article_series_key(candidate.get("title"))
        if source_series and candidate_series and source_series == candidate_series:
            score += 12

        candidate_tags = {
            tag.lower() for tag in notion_tag_names(candidate)
            if tag.lower() not in GENERIC_RELATION_TAGS
        }
        shared_tags = source_tags & candidate_tags
        if shared_tags:
            score += min(8, 5 * len(shared_tags))

        shared_terms = source_terms & article_topic_terms(candidate)
        if shared_terms:
            score += min(8, 4 * len(shared_terms))

        if score < 4:
            continue

        try:
            source_date = date_cls.fromisoformat(str(source_post.get("date", ""))[:10])
            candidate_date = date_cls.fromisoformat(str(candidate.get("date", ""))[:10])
            day_distance = abs((source_date - candidate_date).days)
        except (ValueError, TypeError):
            day_distance = 9999

        ranked.append((score, -day_distance, candidate))

    ranked.sort(
        key=lambda item: (
            item[0],
            item[1],
            str(item[2].get("date") or ""),
            str(item[2].get("title") or ""),
        ),
        reverse=True,
    )
    return [item[2] for item in ranked[:limit]]


def render_related_posts_html(source_post, candidates):
    related = related_posts_for(source_post, candidates, limit=3)
    if not related:
        return ""

    cards = []
    for post in related:
        page_id = article_slug(post)
        title = esc(post.get("title") or "관련 기술 문서")
        memo = esc(trim_description(post.get("memo") or "", max_chars=110))
        date_value = esc(str(post.get("date") or ""))
        cards.append(
            '<a class="related-post-card" href="/archive/' + page_id + '/">'
            '<span class="related-post-date">' + date_value + '</span>'
            '<span class="related-post-title">' + title + '</span>'
            + ('<span class="related-post-summary">' + memo + '</span>' if memo else "")
            + '<span class="related-post-arrow" aria-hidden="true">↗</span>'
            '</a>'
        )

    return (
        '<section class="related-posts" aria-labelledby="related-posts-title">'
        '<div class="related-posts-heading">'
        '<span class="related-posts-kicker">KEEP EXPLORING</span>'
        '<h2 id="related-posts-title">관련 기술 문서</h2>'
        '</div>'
        '<div class="related-posts-grid">'
        + "".join(cards)
        + '</div></section>'
    )


def archive_category(post):
    title = str(post.get("title") or "").lower()
    if "openusd" in title or "usd" in title:
        return "OPENUSD"
    if "isaac" in title or "robot" in title or "ros" in title:
        return "ROBOTICS"
    if "python" in title or "pandas" in title or "numpy" in title:
        return "PYTHON"
    if "machine learning" in title or "ensemble" in title or "boosting" in title:
        return "MACHINE LEARNING"
    if "github" in title or "git" in title:
        return "DEVELOPMENT"
    if "linux" in title or "server" in title or "infra" in title or "ubuntu" in title:
        return "INFRASTRUCTURE"
    return "TECHNICAL NOTE"


def render_static_archive_html(posts, total_count=None):
    """Render real crawlable article anchors into an archive or homepage."""
    items = []
    total = len(posts) if total_count is None else int(total_count)
    for index, post in enumerate(posts):
        page_id = article_slug(post)
        title = esc(post.get("title") or "Untitled")
        memo = esc(trim_description(post.get("memo") or "", max_chars=155))
        date_value = str(post.get("date") or "")
        safe_date = esc(date_value)
        tags = notion_tag_names(post)
        tag_html = "".join(
            '<span class="post-tag-chip">' + esc(tag) + '</span>'
            for tag in tags
        )
        aria_summary = (", " + memo) if memo else ""
        aria_label = esc(
            f'{post.get("title") or "Untitled"}, {date_value}{aria_summary} 게시글 읽기'
        )
        number = str(total - index).zfill(2)
        items.append(
            '<a class="post-item" href="/archive/' + page_id + '/" aria-label="' + aria_label + '">'
            '<span class="post-number">' + number + '</span>'
            '<time class="post-date" datetime="' + safe_date + '">' + safe_date.replace("-", ".") + '</time>'
            '<span class="post-main">'
            '<span class="post-category">' + archive_category(post) + '</span>'
            '<span class="post-title">' + title + '</span>'
            '</span>'
            '<span class="post-tags">' + tag_html + '</span>'
            '<span class="post-memo">' + memo + '</span>'
            '<span class="post-arrow" aria-hidden="true">↗</span>'
            '</a>'
        )
    return "\n        ".join(items)


def update_archive_static_post_count_html(page_html: str, total_count: int) -> str:
    """Write the archive item count into crawlable HTML before JavaScript runs."""
    pattern = re.compile(
        r'(<strong\s+id=["\']post-count["\']\s*>).*?(</strong>)',
        flags=re.IGNORECASE | re.DOTALL,
    )
    updated, replaced = pattern.subn(
        lambda match: match.group(1) + str(max(0, int(total_count))) + match.group(2),
        page_html,
        count=1,
    )
    if replaced != 1:
        raise RuntimeError("archive/index.html must contain exactly one #post-count strong element")
    return updated


def update_archive_page_html(site_root, posts):
    """Replace the marked archive with static article links and a static count."""
    archive_path = Path(site_root) / "archive" / "index.html"
    if not archive_path.is_file():
        print("[WARN] archive/index.html not found; static archive links were not written")
        return

    content = archive_path.read_text(encoding="utf-8")
    start_marker = "<!-- SSS_STATIC_ARCHIVE_START -->"
    end_marker = "<!-- SSS_STATIC_ARCHIVE_END -->"
    if content.count(start_marker) != 1 or content.count(end_marker) != 1:
        raise RuntimeError(
            "archive/index.html must contain exactly one SSS_STATIC_ARCHIVE_START/END marker pair"
        )
    start = content.index(start_marker) + len(start_marker)
    end = content.index(end_marker)
    if end < start:
        raise RuntimeError("archive/index.html static archive markers are reversed")

    archive_html = render_static_archive_html(posts)
    updated = content[:start] + "\n        " + archive_html + "\n        " + content[end:]
    updated = update_archive_static_post_count_html(updated, len(posts))
    archive_path.write_text(updated, encoding="utf-8", newline="\n")
    print(f"[SEO] wrote {len(posts)} crawlable article links and static count to archive/index.html")




def render_static_home_posts_html(posts, total_count=None):
    """Render a small, server-generated latest-post list for homepage crawlability."""
    total = len(posts) if total_count is None else int(total_count)
    rendered = render_static_archive_html(posts, total_count=total)
    if rendered:
        return (
            '<div class="home-static-fallback">\n'
            + rendered
            + "\n</div>"
        )
    return (
        '<div class="home-static-fallback">'
        '<p class="empty-state">현재 공개된 기술 문서가 없습니다.</p>'
        "</div>"
    )


def update_home_latest_posts_html(site_root, posts):
    """Write the latest five dated articles into index.html before JavaScript runs."""
    home_path = Path(site_root) / "index.html"
    if not home_path.is_file():
        raise RuntimeError("index.html is required for static homepage article links")

    content = home_path.read_text(encoding="utf-8")
    if content.count(HOME_LATEST_START_MARKER) != 1 or content.count(HOME_LATEST_END_MARKER) != 1:
        raise RuntimeError(
            "index.html must contain exactly one SSS_ROBOTICS_LATEST_POSTS_START/END marker pair"
        )
    start = content.index(HOME_LATEST_START_MARKER) + len(HOME_LATEST_START_MARKER)
    end = content.index(HOME_LATEST_END_MARKER)
    if end < start:
        raise RuntimeError("Homepage latest-post markers are reversed")

    ordered = sorted(
        posts,
        key=lambda post: (
            str(post.get("date") or "")[:10],
            str(post.get("title") or ""),
        ),
        reverse=True,
    )
    latest = ordered[:HOME_LATEST_POSTS_LIMIT]
    fallback_html = render_static_home_posts_html(latest, total_count=len(ordered))
    updated = (
        content[:start]
        + "\n        "
        + fallback_html
        + "\n        "
        + content[end:]
    )

    count_pattern = re.compile(
        r'(<strong\b[^>]*\bid=["\']post-count["\'][^>]*>).*?(</strong>)',
        re.I | re.S,
    )
    updated, count_replaced = count_pattern.subn(
        lambda match: match.group(1) + esc(len(ordered)) + match.group(2),
        updated,
        count=1,
    )
    if count_replaced != 1:
        raise RuntimeError("index.html must contain exactly one #post-count element")

    list_pattern = re.compile(
        r'(<div\b(?=[^>]*\bid=["\']post-list["\'])[^>]*\baria-busy=)["\'](?:true|false)["\']',
        re.I,
    )
    updated, busy_replaced = list_pattern.subn(r'\1"false"', updated, count=1)
    if busy_replaced != 1:
        raise RuntimeError("index.html must contain a #post-list element with aria-busy")

    home_path.write_text(updated, encoding="utf-8", newline="\n")
    print(
        f"[SEO] wrote {len(latest)} static latest-post links to index.html "
        f"(published total={len(ordered)})"
    )


def _file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _article_image_alt(current_alt, source_path, article_title="", nearby_heading=""):
    """Prefer meaningful source captions; replace repeated article-title alt text."""
    current = re.sub(r"\s+", " ", str(current_alt or "")).strip()
    title = re.sub(r"\s+", " ", str(article_title or "")).strip()
    normalized_current = re.sub(r"[\W_]+", "", current.casefold())
    normalized_title = re.sub(r"[\W_]+", "", title.casefold())

    if current and normalized_current not in {"image", "photo", "picture"} and normalized_current != normalized_title:
        cleaned = re.sub(r"^[^\w가-힣]+", "", current).strip()
        if cleaned:
            return cleaned[:160]

    heading = re.sub(r"\s+", " ", str(nearby_heading or "")).strip()
    if heading and re.sub(r"[\W_]+", "", heading.casefold()) != normalized_title:
        heading = re.sub(r"^[^\w가-힣]+", "", heading).strip()
        if heading:
            return heading[:160]

    filename = Path(source_path).stem
    filename = re.sub(r"^\d+[_\-\s.]+", "", filename)
    lowered = filename.casefold()
    if "rviz" in lowered:
        return "RViz2 센서 데이터 시각화 화면"
    if "front-sensor" in lowered or "front_sensor" in lowered or "전방-센서" in lowered:
        return "로봇 전방 센서 배치 구성 화면"
    if "sensor-mount" in lowered or "sensor_mount" in lowered:
        return "로봇 센서 마운트 구성 화면"
    if ("camera" in lowered or "카메라" in lowered) and ("lidar" in lowered or "라이다" in lowered):
        return "Isaac Sim 카메라 및 LiDAR 센서 구성 화면"
    if "lidar" in lowered or "라이다" in lowered:
        return "Isaac Sim LiDAR 센서 측정 및 시각화 화면"
    if "camera" in lowered or "카메라" in lowered:
        return "Isaac Sim RGB 카메라 설정 화면"
    if "omnigraph" in lowered or "omni-graph" in lowered:
        return "Isaac Sim OmniGraph 노드 구성 화면"

    readable = re.sub(r"[_\-]+", " ", filename)
    readable = re.sub(r"\s+", " ", readable).strip(" .-_")
    return (readable or "로봇 시뮬레이션 기술 이미지")[:160]


def optimize_article_image(site_root, relative_path, post_slug, image_index, article_title=""):
    """Create a compressed same-origin WebP derivative while preserving the TIL source."""
    root = Path(site_root).resolve()
    relative = Path(str(relative_path).replace("\\", "/"))
    if (
        relative.is_absolute()
        or ".." in relative.parts
        or not relative.as_posix().startswith("TIL/")
    ):
        return None

    source = (root / relative).resolve()
    try:
        source.relative_to(root)
    except ValueError:
        return None
    if not source.is_file():
        return None

    allowed = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
    if source.suffix.lower() not in allowed:
        return None

    digest = _file_sha256(source)[:12]
    output_dir = root / ARTICLE_IMAGE_DIR / post_slug
    output_dir.mkdir(parents=True, exist_ok=True)
    prefix = f"image-{int(image_index):02d}-{digest}"

    # A previously generated derivative with the same source hash is immutable
    # and can be reused on every daily Notion sync. Responsive variants are
    # regenerated only when missing, and all outputs remain separate from TIL.
    existing = next(iter(sorted(output_dir.glob(prefix + ".*"))), None)
    if existing and existing.is_file():
        try:
            with Image.open(existing) as cached_image:
                width, height = cached_image.size
            srcset = build_responsive_image_srcset(root, existing, prefix)
            result = {
                "url": SITE_URL + "/" + quote(existing.relative_to(root).as_posix(), safe="/-._~"),
                "width": width,
                "height": height,
                "alt": _article_image_alt("", source, article_title),
                "source_path": relative.as_posix(),
            }
            if srcset:
                result["srcset"] = srcset
                result["sizes"] = ARTICLE_IMAGE_SIZES
            return result
        except (OSError, ValueError):
            existing.unlink(missing_ok=True)

    try:
        with Image.open(source) as original:
            is_animated = bool(getattr(original, "is_animated", False))
            oriented = ImageOps.exif_transpose(original)
            oriented.load()
            oriented.thumbnail(
                (ARTICLE_IMAGE_MAX_DIMENSION, ARTICLE_IMAGE_MAX_DIMENSION),
                Image.Resampling.LANCZOS,
            )
            width, height = oriented.size

            if is_animated:
                output = output_dir / (prefix + source.suffix.lower())
                shutil.copy2(source, output)
            else:
                webp_output = output_dir / (prefix + ".webp")
                if not webp_output.exists():
                    has_alpha = (
                        "A" in oriented.getbands()
                        or "transparency" in getattr(oriented, "info", {})
                    )
                    prepared = oriented.convert("RGBA" if has_alpha else "RGB")
                    prepared.save(
                        webp_output,
                        format="WEBP",
                        quality=ARTICLE_IMAGE_WEBP_QUALITY,
                        method=6,
                    )
                if webp_output.stat().st_size < source.stat().st_size:
                    output = webp_output
                else:
                    webp_output.unlink(missing_ok=True)
                    output = output_dir / (prefix + source.suffix.lower())
                    if not output.exists():
                        shutil.copy2(source, output)

        with Image.open(output) as final_image:
            width, height = final_image.size
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        print(f"[WARN] image optimization skipped for {relative.as_posix()}: {error}")
        return None

    result = {
        "url": SITE_URL + "/" + quote(output.relative_to(root).as_posix(), safe="/-._~"),
        "width": width,
        "height": height,
        "alt": _article_image_alt("", source, article_title),
        "source_path": relative.as_posix(),
    }
    srcset = build_responsive_image_srcset(root, output, prefix)
    if srcset:
        result["srcset"] = srcset
        result["sizes"] = ARTICLE_IMAGE_SIZES
    return result


def build_responsive_image_srcset(site_root, image_path, prefix):
    """Create same-format responsive variants and return an absolute srcset."""
    root = Path(site_root).resolve()
    image_path = Path(image_path).resolve()
    try:
        image_path.relative_to(root)
        with Image.open(image_path) as original:
            if bool(getattr(original, "is_animated", False)):
                return ""
            image_format = str(original.format or "").upper()
            if image_format not in {"WEBP", "JPEG", "PNG"}:
                return ""
            original.load()
            width, height = original.size
            has_alpha = (
                "A" in original.getbands()
                or "transparency" in getattr(original, "info", {})
            )
            variants = []
            for target_width in ARTICLE_IMAGE_RESPONSIVE_WIDTHS:
                if target_width >= width:
                    continue
                target_height = max(1, round(height * target_width / width))
                variant_path = image_path.with_name(f"{prefix}-{target_width}{image_path.suffix}")
                if not variant_path.is_file():
                    variant = original.copy()
                    variant.thumbnail(
                        (target_width, target_height),
                        Image.Resampling.LANCZOS,
                    )
                    if image_format == "WEBP":
                        variant = variant.convert("RGBA" if has_alpha else "RGB")
                        variant.save(
                            variant_path,
                            format="WEBP",
                            quality=82,
                            method=6,
                        )
                    elif image_format == "JPEG":
                        variant = variant.convert("RGB")
                        variant.save(
                            variant_path,
                            format="JPEG",
                            quality=84,
                            optimize=True,
                            progressive=True,
                        )
                    else:
                        if has_alpha:
                            variant = variant.convert("RGBA")
                        elif variant.mode not in {"RGB", "L"}:
                            variant = variant.convert("RGB")
                        variant.save(
                            variant_path,
                            format="PNG",
                            optimize=True,
                            compress_level=9,
                        )
                with Image.open(variant_path) as generated:
                    actual_width = generated.size[0]
                variants.append((actual_width, variant_path))

            # Include the full-size derivative as the largest srcset candidate.
            variants.append((width, image_path))
            variants.sort(key=lambda item: item[0])
            entries = []
            for candidate_width, candidate_path in variants:
                relative = candidate_path.relative_to(root).as_posix()
                url = SITE_URL + "/" + quote(relative, safe="/-._~")
                entries.append(f"{url} {candidate_width}w")
            return ", ".join(entries)
    except (OSError, ValueError, Image.DecompressionBombError):
        return ""


def _save_webp_variant(source_path, output_path, max_width, quality=84):
    """Save one width-limited WebP derivative without changing its source."""
    with Image.open(source_path) as original:
        if bool(getattr(original, "is_animated", False)):
            return None
        image = ImageOps.exif_transpose(original)
        image.load()
        if image.width > max_width:
            target_height = max(1, round(image.height * max_width / image.width))
            image = image.resize(
                (max_width, target_height),
                Image.Resampling.LANCZOS,
            )
        has_alpha = (
            "A" in image.getbands()
            or "transparency" in getattr(image, "info", {})
        )
        image = image.convert("RGBA" if has_alpha else "RGB")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        image.save(
            output_path,
            format="WEBP",
            quality=quality,
            method=6,
        )
        return image.size


def optimize_site_brand_assets(site_root):
    """Build lightweight banner, logo, and favicon assets while preserving originals."""
    root = Path(site_root).resolve()
    optimized_dir = root / SITE_OPTIMIZED_IMAGE_DIR
    results = {}

    banner_sources = {
        "sssrobotics_youtube_banner": root / "images" / "sssrobotics_youtube_banner_trimmed.png",
        "sssrobotics_github_banner": root / "images" / "sssrobotics_github_banner_trimmed.png",
    }
    for asset_name, source_path in banner_sources.items():
        if not source_path.is_file():
            print(f"[WARN] brand banner source not found: {source_path}")
            continue
        for target_width in SITE_BANNER_WIDTHS:
            output_path = optimized_dir / f"{asset_name}-{target_width}.webp"
            try:
                dimensions = _save_webp_variant(source_path, output_path, target_width)
                if dimensions:
                    results[output_path.relative_to(root).as_posix()] = {
                        "width": dimensions[0],
                        "height": dimensions[1],
                        "bytes": output_path.stat().st_size,
                    }
            except (OSError, ValueError, Image.DecompressionBombError) as error:
                print(f"[WARN] brand image optimization skipped for {source_path}: {error}")

    logo_source = root / "images" / "sss-robotics-logo.png"
    if logo_source.is_file():
        try:
            for target_width in SITE_LOGO_WIDTHS:
                suffix = "" if target_width == 320 else f"-{target_width}"
                logo_output = optimized_dir / f"sss-robotics-logo{suffix}.webp"
                dimensions = _save_webp_variant(
                    logo_source,
                    logo_output,
                    target_width,
                    quality=84 if target_width < 320 else 86,
                )
                if dimensions:
                    results[logo_output.relative_to(root).as_posix()] = {
                        "width": dimensions[0],
                        "height": dimensions[1],
                        "bytes": logo_output.stat().st_size,
                    }
        except (OSError, ValueError, Image.DecompressionBombError) as error:
            print(f"[WARN] logo optimization skipped for {logo_source}: {error}")

    og_source = root / "images" / "og-image.png"
    if og_source.is_file():
        try:
            with Image.open(og_source) as original:
                image = ImageOps.exif_transpose(original)
                image.load()
                has_alpha = (
                    "A" in image.getbands()
                    or "transparency" in getattr(image, "info", {})
                )
                if has_alpha:
                    rgba = image.convert("RGBA")
                    background = Image.new("RGBA", rgba.size, (8, 11, 9, 255))
                    background.alpha_composite(rgba)
                    image = background.convert("RGB")
                else:
                    image = image.convert("RGB")

                og_image = ImageOps.fit(
                    image,
                    (1200, 627),
                    method=Image.Resampling.LANCZOS,
                    centering=(0.5, 0.5),
                )

            jpeg_output = optimized_dir / "og-image-1200.jpg"
            jpeg_output.parent.mkdir(parents=True, exist_ok=True)
            og_image.save(
                jpeg_output,
                format="JPEG",
                quality=88,
                optimize=True,
                progressive=True,
                subsampling=0,
            )

            webp_output = optimized_dir / "og-image-1200.webp"
            og_image.save(
                webp_output,
                format="WEBP",
                quality=84,
                method=6,
            )

            for output_path in (jpeg_output, webp_output):
                results[output_path.relative_to(root).as_posix()] = {
                    "width": 1200,
                    "height": 627,
                    "bytes": output_path.stat().st_size,
                }
        except (OSError, ValueError, Image.DecompressionBombError) as error:
            print(f"[WARN] Open Graph image optimization skipped for {og_source}: {error}")

    favicon_source = root / "favicon.png"
    if favicon_source.is_file():
        try:
            with Image.open(favicon_source) as original:
                icon = ImageOps.exif_transpose(original).convert("RGBA")
                icon.load()

            def square_icon(size):
                contained = ImageOps.contain(
                    icon,
                    (size, size),
                    Image.Resampling.LANCZOS,
                )
                canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
                canvas.alpha_composite(
                    contained,
                    ((size - contained.width) // 2, (size - contained.height) // 2),
                )
                return canvas

            favicon_png = root / "favicon-64.png"
            square_icon(64).save(
                favicon_png,
                format="PNG",
                optimize=True,
                compress_level=9,
            )
            apple_icon = root / "apple-touch-icon.png"
            square_icon(180).save(
                apple_icon,
                format="PNG",
                optimize=True,
                compress_level=9,
            )
            square_icon(180).save(
                root / "favicon.ico",
                format="ICO",
                sizes=[(16, 16), (32, 32), (48, 48)],
            )
            for icon_path in (favicon_png, apple_icon, root / "favicon.ico"):
                results[icon_path.relative_to(root).as_posix()] = {
                    "bytes": icon_path.stat().st_size,
                }
        except (OSError, ValueError, Image.DecompressionBombError) as error:
            print(f"[WARN] favicon optimization skipped for {favicon_source}: {error}")

    total_bytes = sum(item["bytes"] for item in results.values())
    print(
        f"[ASSETS] optimized {len(results)} brand asset variants "
        f"({total_bytes:,} bytes); original source assets remain untouched"
    )
    return results


def protect_standalone_hashtag_rows(markdown_text):
    """Keep hashtag-only rows as paragraphs instead of parsing the first # as an H1 marker.

    Python-Markdown can interpret a line beginning with ``#Tag`` as a heading.
    For a row that contains several hashtags, escape only the initial marker so
    the literal first hashtag is preserved in the generated HTML. Fenced code
    blocks are left untouched.
    """
    lines = str(markdown_text or "").splitlines(keepends=True)
    fence_character = ""
    fence_length = 0

    for index, line in enumerate(lines):
        fence = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if fence:
            marker = fence.group(1)
            if not fence_character:
                fence_character = marker[0]
                fence_length = len(marker)
            elif marker[0] == fence_character and len(marker) >= fence_length:
                fence_character = ""
                fence_length = 0
            continue

        if fence_character:
            continue

        # Match a literal hashtag at the start (no whitespace after #).
        # Require multiple tags to avoid changing ordinary short headings.
        match = re.match(r"^([ \t]{0,3})(#)(?=\S)(.*?)(\r?\n)?$", line)
        if not match:
            continue

        hashtag_row = match.group(2) + match.group(3)
        hashtag_count = re.findall(r"(?<!\S)#[^\s#]+", hashtag_row)
        if len(hashtag_count) < 3:
            continue

        newline = match.group(4) or ""
        lines[index] = f"{match.group(1)}\\{hashtag_row}{newline}"

    return "".join(lines)


def demote_markdown_headings(fragment):
    """Keep the article title as the sole H1 and shift body headings down one level.

    The first H1 from the Notion Markdown is removed because the page template
    already renders the article title as H1. Remaining source headings are
    therefore body sections and must begin at H2. Existing heading IDs and
    attributes are preserved, so table-of-contents anchors continue to work.
    """
    return re.sub(
        r"<(/?)h([1-5])(\b[^>]*)>",
        lambda match: f"<{match.group(1)}h{int(match.group(2)) + 1}{match.group(3)}>",
        fragment,
        flags=re.I,
    )


def attach_heading_anchor_ids(fragment):
    """Move legacy Notion anchors onto the next H1-H6 before Bleach sanitizes HTML."""
    anchor = r'<a\b[^>]*\bname=["\'](?P<name>notion-heading-[0-9a-f]{32})["\'][^>]*>\s*</a>'
    pattern = re.compile(
        r'(?:<p\b[^>]*>\s*)?' + anchor + r'(?:\s*</p>)?\s*(?P<heading><h[1-6]\b[^>]*>)',
        re.I,
    )
    converted = 0

    def replace(match):
        nonlocal converted
        heading_tag = match.group("heading")
        anchor_id = match.group("name")
        if re.search(r'\bid=["\']', heading_tag, re.I):
            heading_tag = re.sub(
                r'\bid=(["\'])[^"\']*\1',
                lambda _id_match: f'id="{esc(anchor_id)}"',
                heading_tag,
                count=1,
                flags=re.I,
            )
        else:
            heading_tag = heading_tag[:-1] + f' id="{esc(anchor_id)}">'

        # Avoid having the sticky navigation cover the target heading.
        if re.search(r'\bstyle=["\']', heading_tag, re.I):
            heading_tag = re.sub(
                r'\bstyle=(["\'])(.*?)\1',
                lambda style_match: (
                    f'style={style_match.group(1)}'
                    f'{style_match.group(2).rstrip("; ")};scroll-margin-top:112px'
                    f'{style_match.group(1)}'
                ),
                heading_tag,
                count=1,
                flags=re.I,
            )
        else:
            heading_tag = heading_tag[:-1] + ' style="scroll-margin-top:112px">'
        converted += 1
        return heading_tag

    output = pattern.sub(replace, fragment)
    # Remove remaining empty legacy anchors; valid anchors have moved to headings.
    output = re.sub(r'(?:<p\b[^>]*>\s*)?' + anchor + r'(?:\s*</p>)?', "", output, flags=re.I)

    toc_ids = set(re.findall(r'href=["\']#(notion-heading-[0-9a-f]{32})["\']', output, flags=re.I))
    heading_ids = set(re.findall(r'<h[1-6]\b[^>]*\bid=["\'](notion-heading-[0-9a-f]{32})["\']', output, flags=re.I))
    missing = sorted(toc_ids - heading_ids)
    if missing:
        raise RuntimeError(
            "TOC contains heading links without matching heading IDs after anchor conversion: "
            + ", ".join(missing[:10])
        )
    return output, converted, len(toc_ids)

def first_image_from_html(fragment):
    from html.parser import HTMLParser

    class ImageExtractor(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.image = None

        def handle_starttag(self, tag, attrs):
            if tag.lower() != "img" or self.image:
                return
            attrs = dict(attrs)
            src = str(attrs.get("src") or "").strip()
            if src.startswith(("https://", "http://")):
                self.image = {"url": src, "alt": str(attrs.get("alt") or "").strip()}

    parser = ImageExtractor()
    parser.feed(str(fragment or ""))
    parser.close()
    return parser.image


def build_breadcrumb_jsonld(title, canonical):
    """Create BreadcrumbList JSON-LD matching the visible article navigation."""
    schema = {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {
                "@type": "ListItem",
                "position": 1,
                "name": "홈",
                "item": SITE_URL + "/",
            },
            {
                "@type": "ListItem",
                "position": 2,
                "name": "기술 아카이브",
                "item": SITE_URL + "/archive/",
            },
            {
                "@type": "ListItem",
                "position": 3,
                "name": str(title or BRAND),
            },
        ],
    }
    encoded = json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
    encoded = encoded.replace("</", "<\\/")
    return '<script type="application/ld+json">' + encoded + "</script>"


def build_blogposting_jsonld(post, title, description, canonical, article_image, body):
    """Create per-article structured data using only Notion/source-derived fields."""
    date_published = normalize_iso_datetime(post.get("date"))
    date_modified = normalize_iso_datetime(post.get("last_edited_time"), date_published)
    tags = notion_tag_names(post)
    image_obj = first_image_from_html(body)
    image_url = image_obj["url"] if image_obj else article_image
    schema = {
        "@context": "https://schema.org",
        "@type": "BlogPosting",
        "@id": canonical + "#blogposting",
        "mainEntityOfPage": {"@type": "WebPage", "@id": canonical},
        "headline": title,
        "description": description,
        "image": [image_url],
        "author": {
            "@type": "Organization",
            "@id": SITE_URL + "/#organization",
            "name": "SSS Robotics",
            "alternateName": [BRAND, "S급 로봇 연구소"],
            "url": SITE_URL + "/",
        },
        "publisher": {
            "@type": "Organization",
            "@id": SITE_URL + "/#organization",
            "name": "SSS Robotics",
            "alternateName": [BRAND, "S급 로봇 연구소"],
            "logo": {"@type": "ImageObject", "url": SITE_URL + "/images/sss-robotics-logo.png"},
        },
        "inLanguage": "ko-KR",
        "isAccessibleForFree": True,
    }
    if date_published:
        schema["datePublished"] = date_published
    if date_modified:
        schema["dateModified"] = date_modified
    if tags:
        schema["keywords"] = tags
        schema["articleSection"] = tags[0]
    encoded = json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
    encoded = encoded.replace("</", "<\\/")
    return '<script type="application/ld+json">' + encoded + "</script>"


def rewrite_local_links(
    fragment,
    md_path,
    site_root,
    post_id_by_path=None,
    post_slug=None,
    article_title="",
):
    """Resolve local links and publish optimized article images on the site origin."""
    from html.parser import HTMLParser

    root = Path(site_root).resolve()
    source = Path(md_path).resolve()
    try:
        md_relative = source.relative_to(root).as_posix()
    except ValueError as exc:
        raise ValueError(f"Markdown file is outside the Pages repository: {source}") from exc

    slug = str(post_slug or "technical-note")
    raw_base = urlsplit(RAW_ASSET_BASE)
    raw_base_path = raw_base.path.rstrip("/") + "/"

    class Rewriter(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=False)
            self.out = []
            self.asset_cache = {}
            self.asset_index = 0
            self.image_count = 0
            self.last_heading = ""
            self.heading_capture = False
            self.heading_parts = []

        def optimized_asset(self, repo_relative_path):
            relative = posixpath.normpath(str(repo_relative_path).replace("\\", "/"))
            if not relative.startswith("TIL/") or relative == "TIL":
                return None
            if relative not in self.asset_cache:
                self.asset_index += 1
                self.asset_cache[relative] = optimize_article_image(
                    root,
                    relative,
                    slug,
                    self.asset_index,
                    article_title=article_title,
                )
            return self.asset_cache[relative]

        def raw_asset_path(self, value):
            parsed = urlsplit(value)
            if parsed.netloc.lower() != raw_base.netloc.lower():
                return None
            if not parsed.path.startswith(raw_base_path):
                return None
            relative = unquote(parsed.path[len(raw_base_path):])
            return relative if relative.startswith("TIL/") else None

        @staticmethod
        def set_attr(attrs, key, value):
            for index, (existing_key, _existing_value) in enumerate(attrs):
                if existing_key.lower() == key.lower():
                    attrs[index] = (existing_key, str(value))
                    return
            attrs.append((key, str(value)))

        def handle_starttag(self, tag, attrs):
            tag_lower = tag.lower()
            attrs = list(attrs)
            if tag_lower in {"h2", "h3", "h4", "h5", "h6"}:
                self.heading_capture = True
                self.heading_parts = []

            is_image = tag_lower == "img"
            if is_image:
                self.image_count += 1

            prepared_image = None
            new_attrs = []
            for key, value in attrs:
                key_lower = key.lower()
                if not value or key_lower not in {"src", "href"}:
                    new_attrs.append((key, value))
                    continue

                # The Notion exporter wraps images in an anchor whose href is a
                # raw GitHub URL. Rewrite that href to the same optimized asset.
                if tag_lower == "a" and key_lower == "href":
                    raw_relative = self.raw_asset_path(value)
                    if raw_relative:
                        prepared_image = self.optimized_asset(raw_relative)
                        if prepared_image:
                            value = prepared_image["url"]
                        new_attrs.append((key, value))
                        continue

                # Resolve relative src/href values against the source Markdown file.
                if re.match(r"^(?:[a-z][a-z0-9+.-]*:|//|#|/)", value, re.I):
                    new_attrs.append((key, value))
                    continue

                parsed = urlsplit(value)
                relative_target = unquote(parsed.path)
                resolved = posixpath.normpath(
                    posixpath.join(posixpath.dirname(md_relative), relative_target)
                )
                if resolved == ".." or resolved.startswith("../") or resolved.startswith("/"):
                    new_attrs.append((key, value))
                    continue

                encoded = quote(resolved, safe="/-._~")
                suffix = (f"?{parsed.query}" if parsed.query else "") + (
                    f"#{parsed.fragment}" if parsed.fragment else ""
                )
                target_page_slug = None
                if tag_lower == "a" and key_lower == "href" and resolved.lower().endswith(".md"):
                    target_page_slug = (post_id_by_path or {}).get(resolved.lower())

                if target_page_slug:
                    value = f"/archive/{target_page_slug}/"
                elif tag_lower == "img" and key_lower == "src" and resolved.startswith("TIL/"):
                    prepared_image = self.optimized_asset(resolved)
                    if prepared_image:
                        value = prepared_image["url"]
                    else:
                        # Missing/unsupported source images remain reachable from
                        # the raw GitHub endpoint rather than becoming broken links.
                        value = f"{RAW_ASSET_BASE}/{encoded}{suffix}"
                else:
                    value = f"/{encoded}{suffix}"
                new_attrs.append((key, value))

            if is_image:
                if prepared_image is None:
                    src = next((v for k, v in new_attrs if k.lower() == "src"), "")
                    raw_relative = self.raw_asset_path(src) if src else None
                    if raw_relative:
                        prepared_image = self.optimized_asset(raw_relative)

                alt_value = next((v for k, v in new_attrs if k.lower() == "alt"), "")
                if prepared_image:
                    self.set_attr(new_attrs, "width", prepared_image["width"])
                    self.set_attr(new_attrs, "height", prepared_image["height"])
                    alt_value = _article_image_alt(
                        alt_value,
                        prepared_image.get("source_path", prepared_image["url"]),
                        article_title,
                        self.last_heading,
                    )
                    self.set_attr(new_attrs, "alt", alt_value)
                    if prepared_image.get("srcset"):
                        self.set_attr(new_attrs, "srcset", prepared_image["srcset"])
                        self.set_attr(new_attrs, "sizes", prepared_image.get("sizes", ARTICLE_IMAGE_SIZES))
                elif not alt_value:
                    self.set_attr(new_attrs, "alt", self.last_heading or article_title or BRAND)

                self.set_attr(new_attrs, "decoding", "async")
                if self.image_count == 1:
                    self.set_attr(new_attrs, "loading", "eager")
                    self.set_attr(new_attrs, "fetchpriority", "high")
                else:
                    self.set_attr(new_attrs, "loading", "lazy")
                    # Avoid preserving an old high-priority hint on below-the-fold images.
                    new_attrs = [
                        (key, value)
                        for key, value in new_attrs
                        if key.lower() != "fetchpriority"
                    ]

            self.out.append(
                "<" + tag + "".join(
                    f' {key}="{esc(value)}"' if value is not None else f" {key}"
                    for key, value in new_attrs
                ) + ">"
            )

        def handle_startendtag(self, tag, attrs):
            self.handle_starttag(tag, attrs)
            self.out[-1] = self.out[-1][:-1] + " />"

        def handle_endtag(self, tag):
            if tag.lower() in {"h2", "h3", "h4", "h5", "h6"} and self.heading_capture:
                heading = re.sub(r"\s+", " ", "".join(self.heading_parts)).strip()
                if heading:
                    self.last_heading = heading
                self.heading_capture = False
                self.heading_parts = []
            self.out.append(f"</{tag}>")

        def handle_data(self, data):
            if self.heading_capture:
                self.heading_parts.append(data)
            self.out.append(data)

        def handle_entityref(self, name):
            if self.heading_capture:
                self.heading_parts.append(f"&{name};")
            self.out.append(f"&{name};")

        def handle_charref(self, name):
            if self.heading_capture:
                self.heading_parts.append(f"&#{name};")
            self.out.append(f"&#{name};")

        def handle_comment(self, data):
            pass

    parser = Rewriter()
    parser.feed(fragment)
    parser.close()
    return "".join(parser.out)


def strip_static_article_markdown_runtime(page_html: str) -> str:
    """Remove Markdown libraries from pre-rendered article pages.

    Generated SEO pages already contain sanitized static article HTML and do
    not load post.js. Keep these dependencies in post.html for its legacy
    query-string fallback, but do not request them on generated static pages.
    """
    unused_scripts = (
        "https://cdn.jsdelivr.net/npm/marked@18.4.0/lib/marked.umd.js",
        "https://cdn.jsdelivr.net/npm/dompurify@3.5.0/dist/purify.min.js",
    )
    for source in unused_scripts:
        page_html = page_html.replace(f'<script src="{source}" defer></script>', "")
    return page_html

def defer_static_article_main_script(page_html: str) -> str:
    """Load shared page behavior after the static article has had its first paint."""
    script_tag = '<script src="/js/main.js" defer></script>'
    if script_tag not in page_html:
        return page_html
    page_html = page_html.replace(script_tag, "", 1)
    loader = """<script>
(() => {
  const schedule = window.requestAnimationFrame
    ? window.requestAnimationFrame.bind(window)
    : (callback) => window.setTimeout(callback, 16);
  schedule(() => schedule(() => window.setTimeout(() => {
    const script = document.createElement("script");
    script.src = "/js/main.js";
    script.async = true;
    document.body.appendChild(script);
  }, 140)));
})();
</script>
"""
    if "</body>" not in page_html.lower():
        raise RuntimeError("Generated article page has no closing body tag")
    return re.sub(r"</body>", lambda match: loader + match.group(0), page_html, count=1, flags=re.IGNORECASE)


def defer_static_article_assistant(page_html: str) -> str:
    """Load the same bilingual floating assistant used by English articles.

    Korean generated articles are pre-rendered and do not need the legacy
    Markdown runtime. The shared assistant is independent, so load its public
    config first and then the language-aware assistant bundle after first paint.
    """
    marker = "<!-- SSS_ROBOTICS_DEFER_ASSISTANT -->"
    if marker in page_html or "/js/sss-assistant.js" in page_html:
        return page_html

    loader = """<!-- SSS_ROBOTICS_DEFER_ASSISTANT -->
<script>
(() => {
  "use strict";

  const scheduleAfterPaint = (callback) => {
    const raf = window.requestAnimationFrame
      ? window.requestAnimationFrame.bind(window)
      : (fn) => window.setTimeout(fn, 16);
    raf(() => raf(callback));
  };

  const scheduleIdle = (callback, timeout) => {
    if (typeof window.requestIdleCallback === "function") {
      window.requestIdleCallback(callback, { timeout });
    } else {
      callback();
    }
  };

  const addScript = (src, onload) => {
    const script = document.createElement("script");
    script.src = src;
    script.async = true;
    if (typeof onload === "function") script.addEventListener("load", onload, { once: true });
    script.addEventListener("error", () => {
      console.error("SSS Robotics assistant script failed to load:", src);
    }, { once: true });
    document.body.appendChild(script);
  };

  scheduleAfterPaint(() => {
    window.setTimeout(() => {
      scheduleIdle(() => {
        addScript("/js/sss-assistant-config.js?v=20261204-bilingual-v1", () => {
          addScript("/js/sss-assistant.js?v=20261213-archive-top-v2");
        });
      }, 1800);
    }, 3800);
  });
})();
</script>
"""

    if "</body>" not in page_html.lower():
        raise RuntimeError("Generated Korean article page has no closing body tag")
    return re.sub(
        r"</body>",
        lambda match: loader + match.group(0),
        page_html,
        count=1,
        flags=re.IGNORECASE,
    )


def defer_web_font_stylesheets(page_html: str) -> str:
    """Load optional web-font stylesheets only after the page's first paint.

    Keep the no-JavaScript font fallback intact. This mirrors the homepage's
    proven post-paint scheduling without changing local critical CSS or markup.
    """
    marker = "<!-- SSS_ROBOTICS_DEFER_WEB_FONTS -->"
    if marker in page_html:
        return page_html

    font_stylesheets = {
        "https://fonts.googleapis.com/css2?family=DM+Mono:wght@400;500&display=swap",
        "https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/variable/pretendardvariable-dynamic-subset.min.css",
    }
    font_preconnect_hosts = {
        "https://fonts.googleapis.com",
        "https://fonts.gstatic.com",
        "https://cdn.jsdelivr.net",
    }

    def attribute(tag: str, name: str) -> str:
        match = re.search(
            rf"""\b{re.escape(name)}\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""",
            tag,
            flags=re.I,
        )
        if not match:
            return ""
        return next((value for value in match.groups() if value is not None), "")

    removed_font_preloads = 0

    def remove_font_preload(match):
        nonlocal removed_font_preloads
        tag = match.group(0)
        rel = attribute(tag, "rel").lower()
        as_value = attribute(tag, "as").lower()
        href = attribute(tag, "href")
        if rel == "preload" and as_value == "style" and href in font_stylesheets:
            removed_font_preloads += 1
            return ""
        return tag

    page_html = re.sub(r"<link\b[^>]*>", remove_font_preload, page_html, flags=re.I)
    if removed_font_preloads == 0:
        return page_html

    def remove_font_preconnect(match):
        tag = match.group(0)
        return (
            ""
            if attribute(tag, "rel").lower() == "preconnect"
            and attribute(tag, "href") in font_preconnect_hosts
            else tag
        )

    page_html = re.sub(r"<link\b[^>]*>", remove_font_preconnect, page_html, flags=re.I)

    loader = """<!-- SSS_ROBOTICS_DEFER_WEB_FONTS -->
<script>
(() => {
  "use strict";

  const scheduleAfterPaint = (callback) => {
    const raf = window.requestAnimationFrame
      ? window.requestAnimationFrame.bind(window)
      : (fn) => window.setTimeout(fn, 16);
    raf(() => raf(callback));
  };

  const scheduleIdle = (callback, timeout) => {
    if (typeof window.requestIdleCallback === "function") {
      window.requestIdleCallback(callback, { timeout });
    } else {
      callback();
    }
  };

  const addStylesheet = (href) => {
    const link = document.createElement("link");
    link.rel = "preload";
    link.as = "style";
    link.href = href;
    link.addEventListener("load", () => {
      link.rel = "stylesheet";
      link.removeAttribute("as");
    }, { once: true });
    document.head.appendChild(link);
  };

  scheduleAfterPaint(() => {
    window.setTimeout(() => {
      scheduleIdle(() => {
        addStylesheet("https://fonts.googleapis.com/css2?family=DM+Mono:wght@400;500&display=swap");
        addStylesheet("https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/variable/pretendardvariable-dynamic-subset.min.css");
      }, 1400);
    }, 900);
  });
})();
</script>
"""
    if not re.search(r"</body\s*>", page_html, flags=re.I):
        raise RuntimeError("Page has no closing body tag for deferred web-font loader")
    return re.sub(
        r"</body\s*>",
        lambda match: loader + match.group(0),
        page_html,
        count=1,
        flags=re.I,
    )


def defer_web_fonts_on_static_site_pages(site_root):
    """Apply post-paint web-font loading to the Korean archive and English static pages."""
    public_paths = ["/archive/", *ENGLISH_STATIC_PATHS]
    optimized = 0
    for public_path in public_paths:
        page_path = resolve_site_page_file(site_root, public_path)
        if not page_path.is_file():
            print(f"[WARN] static page missing; web-font deferral skipped: {page_path}")
            continue
        original = page_path.read_text(encoding="utf-8")
        updated = defer_web_font_stylesheets(original)
        if updated != original:
            page_path.write_text(updated, encoding="utf-8", newline="\n")
            optimized += 1
            print(f"[PERF] deferred web-font loading: {public_path}")
    return optimized




def cleanup_unreferenced_article_images(site_root) -> int:
    """Remove generated article image variants no longer referenced by published HTML.

    The SEO builder preserves immutable variants between runs. When a source image is
    intentionally suppressed or removed from an article, its old WebP derivatives must
    not remain publicly addressable forever.
    """
    root = Path(site_root).resolve()
    image_root = root / ARTICLE_IMAGE_DIR
    if not image_root.is_dir():
        return 0

    referenced = set()
    image_url_pattern = re.compile(
        r"""(?:https?://[^/"'\s<>]+)?/?images/articles/[^"'\s<>),;]+""",
        re.IGNORECASE,
    )
    for html_path in root.rglob("*.html"):
        if not html_path.is_file():
            continue
        try:
            html_text = html_path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        for match in image_url_pattern.finditer(html_text):
            candidate = match.group(0).rstrip("),;")
            relative = unquote(urlsplit(candidate).path).lstrip("/")
            normalized = posixpath.normpath(relative)
            if normalized.startswith(ARTICLE_IMAGE_DIR + "/") and ".." not in Path(normalized).parts:
                referenced.add(normalized)

    removed = 0
    image_extensions = {".webp", ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff"}
    for asset in image_root.rglob("*"):
        if not asset.is_file() or asset.is_symlink() or asset.suffix.lower() not in image_extensions:
            continue
        relative = asset.relative_to(root).as_posix()
        if relative not in referenced:
            asset.unlink()
            removed += 1

    # Remove only empty generated subdirectories. Keep the images/articles root itself.
    for directory in sorted(
        (item for item in image_root.rglob("*") if item.is_dir()),
        key=lambda item: len(item.parts),
        reverse=True,
    ):
        try:
            directory.rmdir()
        except OSError:
            pass

    return removed


def load_english_translation_cache(site_root, posts):
    """Load cached translations for the currently active Notion pages only."""
    cache_root = Path(site_root) / ".translations" / "en"
    translations = {}
    for post in posts:
        page_id = safe_slug(post.get("notion_page_id"))
        if page_id in MANUAL_ENGLISH_ARTICLE_PATHS:
            continue
        cache_path = cache_root / f"{page_id}.json"
        if not cache_path.is_file():
            continue
        try:
            record = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"[WARN] invalid English translation cache for {page_id}: {exc}")
            continue
        required = ("title", "description", "content_markdown")
        if any(not isinstance(record.get(key), str) or not record[key].strip() for key in required):
            print(f"[WARN] incomplete English translation cache for {page_id}; page omitted")
            continue
        translations[page_id] = record
        print(f"[EN] loaded cached translation: {page_id}")
    return translations


def _replace_meta_content(page_html, selector_attribute, selector_value, new_value):
    """Update the content field of one meta tag selected by name/property."""
    selector = re.compile(r"<meta\b[^>]*>", re.IGNORECASE)
    escaped_value = esc(new_value)

    def replace_tag(match):
        tag = match.group(0)
        if not re.search(
            rf"\b{re.escape(selector_attribute)}=['\"]{re.escape(selector_value)}['\"]",
            tag,
            re.I,
        ):
            return tag
        return re.sub(
            r'(\bcontent\s*=\s*)(["\'])[^"\']*\2',
            lambda content_match: (
                content_match.group(1) + content_match.group(2)
                + escaped_value + content_match.group(2)
            ),
            tag,
            count=1,
            flags=re.I,
        )

    return selector.sub(replace_tag, page_html)


def render_english_translation_pages(site_root, posts, slug_by_id, translations, post_id_by_path):
    """Render cached English Markdown with the shared production English article shell."""
    if not translations:
        return 0

    donor_path = resolve_site_page_file(
        site_root, next(iter(MANUAL_ENGLISH_ARTICLE_PATHS.values()))
    )
    if not donor_path.is_file():
        raise RuntimeError(f"English article template is missing: {donor_path}")
    donor = donor_path.read_text(encoding="utf-8")
    canonical_match = re.search(
        r"<link\b[^>]*rel=['\"]canonical['\"][^>]*href=['\"]([^'\"]+)",
        donor,
        re.I,
    )
    ko_match = re.search(
        r"<link\b(?=[^>]*rel=['\"]alternate['\"])(?=[^>]*hreflang=['\"]ko['\"])[^>]*href=['\"]([^'\"]+)",
        donor,
        re.I,
    )
    if not canonical_match or not ko_match:
        raise RuntimeError("The English article template must include canonical and Korean hreflang links.")
    donor_english_url = canonical_match.group(1)
    donor_korean_url = ko_match.group(1)

    generated = 0
    active_generated_files = set()
    for post in posts:
        page_id = safe_slug(post.get("notion_page_id"))
        translation = translations.get(page_id)
        if not translation:
            continue
        korean_slug = slug_by_id.get(page_id)
        english_path = ENGLISH_ARTICLE_PATHS.get(page_id)
        if not korean_slug or not english_path:
            print(f"[WARN] cannot pair English translation without a Korean slug: {page_id}")
            continue

        md_rel = Path(str(post.get("path", "")))
        if (
            md_rel.is_absolute()
            or ".." in md_rel.parts
            or not md_rel.as_posix().startswith("TIL/")
            or md_rel.suffix.lower() != ".md"
        ):
            print(f"[WARN] skip unsafe English source Markdown path: {md_rel}")
            continue
        md_file = Path(site_root) / md_rel
        if not md_file.is_file():
            print(f"[WARN] skip English article with missing Korean source: {md_file}")
            continue

        title = str(translation["title"]).strip()
        description = trim_description(translation["description"], 155)
        if not description:
            description = trim_description(
                description_from(md_file.read_text(encoding="utf-8"), post.get("memo", "")),
                155,
            )
        raw_markdown = str(translation["content_markdown"])
        markdown_html = markdown.markdown(
            protect_standalone_hashtag_rows(raw_markdown),
            extensions=["extra", "sane_lists", "nl2br"],
        )
        markdown_html = re.sub(
            r"<h1\b[^>]*>.*?</h1>\s*", "", markdown_html, count=1, flags=re.I | re.S
        )
        markdown_html = demote_markdown_headings(markdown_html)
        markdown_html, anchor_count, toc_link_count = attach_heading_anchor_ids(markdown_html)
        markdown_html = sanitize_article_html(markdown_html)
        markdown_html = rewrite_local_links(
            markdown_html,
            md_file,
            site_root,
            post_id_by_path,
            post_slug=article_slug(post),
            article_title=title,
        )
        if toc_link_count != anchor_count and (toc_link_count or anchor_count):
            raise RuntimeError(
                f"English TOC anchor mismatch for {page_id}: links={toc_link_count}, anchors={anchor_count}"
            )
        if re.search(r"<h1\b", markdown_html, flags=re.I):
            raise RuntimeError(f"Unexpected H1 remains in English body for {page_id}")

        published_time = normalize_iso_datetime(post.get("date")) or normalize_iso_datetime(
            post.get("created_time")
        )
        modified_time = normalize_iso_datetime(post.get("last_edited_time"), published_time)
        if not published_time:
            raise RuntimeError(f"English article has no valid source date: {page_id}")
        image_info = first_image_from_html(markdown_html)
        default_image = f"{SITE_URL}/images/sss-robotics-logo.png"
        image_url = image_info["url"] if image_info else default_image
        image_alt = (image_info.get("alt") if image_info else "") or f"{title} - SSS Robotics"
        canonical = SITE_URL + english_path
        korean_url = f"{SITE_URL}/archive/{korean_slug}/"
        article_title = f"{title} | SSS Robotics"
        pretty_date = datetime.fromisoformat(
            published_time.replace("Z", "+00:00")
        ).strftime("%b %-d, %Y").upper()

        page = donor.replace(donor_english_url, canonical).replace(donor_korean_url, korean_url)
        page = re.sub(
            r"<title>.*?</title>",
            f"<title>{esc(article_title)}</title>",
            page,
            count=1,
            flags=re.I | re.S,
        )
        page = re.sub(
            r"<link\b[^>]*rel=['\"]canonical['\"][^>]*>",
            f'<link rel="canonical" href="{esc(canonical)}">',
            page,
            count=1,
            flags=re.I,
        )
        page = re.sub(
            r"<link\b(?=[^>]*rel=['\"]alternate['\"])[^>]*>",
            "",
            page,
            flags=re.I,
        )
        alternates = (
            f'<link rel="alternate" hreflang="en" href="{esc(canonical)}">\n'
            f'  <link rel="alternate" hreflang="ko" href="{esc(korean_url)}">'
        )
        page = re.sub(
            r'(<link rel="canonical"[^>]*>)',
            lambda match: match.group(1) + "\n  " + alternates,
            page,
            count=1,
            flags=re.I,
        )

        for selector_attribute, selector_value, value in (
            ("name", "description", description),
            ("property", "og:title", article_title),
            ("property", "og:description", description),
            ("property", "og:url", canonical),
            ("property", "og:image", image_url),
            ("property", "og:image:alt", image_alt),
            ("property", "og:locale", "en_US"),
            ("name", "twitter:title", article_title),
            ("name", "twitter:description", description),
            ("name", "twitter:image", image_url),
        ):
            page = _replace_meta_content(
                page, selector_attribute, selector_value, value
            )

        blog_schema = {
            "@context": "https://schema.org",
            "@type": "BlogPosting",
            "mainEntityOfPage": {"@type": "WebPage", "@id": canonical},
            "headline": title,
            "description": description,
            "image": [image_url],
            "datePublished": published_time,
            "dateModified": modified_time or published_time,
            "inLanguage": "en",
            "author": {"@type": "Organization", "name": "SSS Robotics", "url": SITE_URL + "/en/"},
            "publisher": {
                "@type": "Organization",
                "@id": SITE_URL + "/#organization",
                "name": "SSS Robotics",
                "url": SITE_URL + "/",
            },
        }
        breadcrumb_schema = {
            "@context": "https://schema.org",
            "@type": "BreadcrumbList",
            "itemListElement": [
                {"@type": "ListItem", "position": 1, "name": "Home", "item": SITE_URL + "/en/"},
                {"@type": "ListItem", "position": 2, "name": "Technical Archive", "item": SITE_URL + "/en/archive/"},
                {"@type": "ListItem", "position": 3, "name": title},
            ],
        }
        schemas = iter((blog_schema, breadcrumb_schema))
        page = re.sub(
            r"<script\b[^>]*type=['\"]application/ld\+json['\"][^>]*>.*?</script>",
            lambda _match: (
                '<script type="application/ld+json">'
                + json.dumps(next(schemas), ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
                + "</script>"
            ),
            page,
            count=2,
            flags=re.I | re.S,
        )

        page = re.sub(
            r'(<li\s+aria-current=["\']page["\']>).*?(</li>)',
            lambda match: match.group(1) + esc(title) + match.group(2),
            page,
            count=1,
            flags=re.I | re.S,
        )
        page = re.sub(
            r'(<h1\s+class=["\']article-title["\']>).*?(</h1>)',
            lambda match: match.group(1) + esc(title) + match.group(2),
            page,
            count=1,
            flags=re.I | re.S,
        )
        page = re.sub(
            r'<span class="category">.*?</span>',
            '<span class="category">TECHNICAL DOCUMENTATION</span>',
            page,
            count=1,
            flags=re.I | re.S,
        )
        page = re.sub(
            r"<time\b[^>]*>.*?</time>",
            f'<time datetime="{esc(published_time[:10])}">ENGLISH EDITION · {pretty_date}</time>',
            page,
            count=1,
            flags=re.I | re.S,
        )
        source_date = str(post.get("date") or published_time[:10])
        page = re.sub(
            r'<p class="article-path">.*?</p>',
            f'<p class="article-path">Original Korean edition: {esc(source_date)} · English translation</p>',
            page,
            count=1,
            flags=re.I | re.S,
        )

        source_note = (
            '<div class="en-source-note"><strong>Original Korean article</strong>'
            f'<p>{esc(str(post.get("title") or ""))}</p>'
            f'<a href="{esc(korean_url)}">Read the Korean edition ↗</a></div>'
        )
        article_pattern = re.compile(
            r'(<article\s+class=["\']markdown-body en-markdown["\']>).*?(</article>)',
            re.I | re.S,
        )
        if not article_pattern.search(page):
            raise RuntimeError(f"English article shell has no article body container: {page_id}")
        page = article_pattern.sub(
            lambda match: (
                match.group(1) + "\n" + markdown_html + "\n"
                + source_note + "\n" + match.group(2)
            ),
            page,
            count=1,
        )
        page = re.sub(
            r"<!doctype\s+html\s*>",
            lambda match: match.group(0) + "\n" + ENGLISH_TRANSLATION_MARKER,
            page,
            count=1,
            flags=re.I,
        )
        validate_blogposting_page(page, canonical=canonical, english_url=canonical)

        output_path = resolve_site_page_file(site_root, english_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(page, encoding="utf-8", newline="\n")
        active_generated_files.add(output_path.resolve())
        generated += 1
        print(f"[EN] generated English article: {english_path}")

    # Remove only generated pages that no longer have an active translation.
    en_archive_root = Path(site_root) / "en" / "archive"
    if en_archive_root.is_dir():
        for old_page in en_archive_root.glob("*/index.html"):
            if old_page.resolve() in active_generated_files:
                continue
            try:
                old_text = old_page.read_text(encoding="utf-8")
            except OSError:
                continue
            if ENGLISH_TRANSLATION_MARKER not in old_text:
                continue
            old_page.unlink()
            try:
                old_page.parent.rmdir()
            except OSError:
                pass
            print(f"[EN] removed inactive generated translation: {old_page.relative_to(site_root).as_posix()}")
    return generated


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--site-dir", default="pages-site")
    args = ap.parse_args()

    root = Path(args.site_dir).resolve()
    index_path = root / "TIL" / "blog-index.json"
    template_path = root / "post.html"
    if not index_path.is_file() or not template_path.is_file():
        raise SystemExit("Missing TIL/blog-index.json or post.html")

    index = json.loads(index_path.read_text(encoding="utf-8"))
    if index.get("source_of_truth") != "notion_database" or not isinstance(index.get("posts"), list):
        raise SystemExit("Refusing to build from a non-authoritative blog index")

    template = template_path.read_text(encoding="utf-8")
    optimize_site_brand_assets(root)
    # First allocate stable Korean URLs, then attach only successful cached translations.
    ENGLISH_ARTICLE_PATHS.clear()
    ENGLISH_ARTICLE_PATHS.update(MANUAL_ENGLISH_ARTICLE_PATHS)
    slug_by_id = load_or_create_article_slugs(root, index["posts"])
    english_translations = load_english_translation_cache(root, index["posts"])
    manual_paths = set(MANUAL_ENGLISH_ARTICLE_PATHS.values())
    for post in index["posts"]:
        page_id = safe_slug(post.get("notion_page_id"))
        if page_id in MANUAL_ENGLISH_ARTICLE_PATHS or page_id not in english_translations:
            continue
        korean_slug = slug_by_id.get(page_id)
        if not korean_slug:
            continue
        source_path = Path(str(post.get("path") or ""))
        if (
            source_path.is_absolute()
            or ".." in source_path.parts
            or not source_path.as_posix().startswith("TIL/")
            or source_path.suffix.lower() != ".md"
            or not (root / source_path).is_file()
        ):
            continue
        english_path = f"/en/archive/{korean_slug}/"
        if english_path in manual_paths:
            english_path = f"/en/archive/{korean_slug}-{page_id[:6]}/"
        ENGLISH_ARTICLE_PATHS[page_id] = english_path
    # Persist reciprocal English paths in seo-slugs.json for every translated article.
    slug_by_id = load_or_create_article_slugs(root, index["posts"])
    ENGLISH_STATIC_PATHS[:] = ["/en/", "/en/archive/", *ENGLISH_ARTICLE_PATHS.values()]
    # Public copy overrides affect only generated display metadata. Stable SEO slugs
    # are resolved first and remain unchanged; Notion source records are untouched.
    index["posts"] = apply_public_post_overrides(index["posts"])
    # Expose the stable path in the public index so the browser-side archive
    # renderer uses exactly the same URL as the static HTML and RSS generator.
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    urls = {SITE_URL + "/", SITE_URL + "/archive/"}
    urls.update(SITE_URL + path for path in ENGLISH_STATIC_PATHS)
    generated = 0
    rss_content_by_id = {}
    raw_ids = [safe_slug(post.get("notion_page_id")) for post in index["posts"]]
    available_posts = []
    post_id_by_path = {}
    for indexed_post in index["posts"]:
        indexed_path = Path(str(indexed_post.get("path", "")))
        if (
            indexed_path.is_absolute()
            or ".." in indexed_path.parts
            or not str(indexed_path).startswith("TIL/")
            or indexed_path.suffix.lower() != ".md"
        ):
            continue
        if (root / indexed_path).is_file():
            available_posts.append(indexed_post)
            post_id_by_path[posixpath.normpath(indexed_path.as_posix()).lower()] = article_slug(
                indexed_post
            )
    if len(raw_ids) != len(set(raw_ids)):
        raise RuntimeError("Duplicate Notion page IDs detected in blog-index.json")

    for post in index["posts"]:
        md_rel = Path(str(post.get("path", "")))
        if md_rel.is_absolute() or ".." in md_rel.parts or not str(md_rel).startswith("TIL/") or md_rel.suffix.lower() != ".md":
            print(f"[WARN] skip unsafe markdown path: {md_rel}")
            continue
        md_file = root / md_rel
        if not md_file.is_file():
            print(f"[WARN] missing markdown: {md_rel}")
            continue

        page_id = safe_slug(post.get("notion_page_id"))
        title = str(post.get("title") or md_file.stem)
        date = str(post.get("date") or "")
        raw = md_file.read_text(encoding="utf-8")
        desc = description_from(raw, post.get("memo", ""))
        markdown_for_html = protect_standalone_hashtag_rows(raw)
        body = markdown.markdown(markdown_for_html, extensions=["extra", "sane_lists", "nl2br"])
        # The first H1 is the document title rendered in the page header, not body content.
        body = re.sub(r"<h1\b[^>]*>.*?</h1>\s*", "", body, count=1, flags=re.I | re.S)
        # Remaining Notion headings are body sections: shift H1→H2, H2→H3,
        # etc. so the template's article title remains the only page-level H1.
        body = demote_markdown_headings(body)
        body, anchor_count, toc_link_count = attach_heading_anchor_ids(body)
        body = sanitize_article_html(body)
        body = apply_public_editorial_style(body)
        body = rewrite_local_links(
            body,
            md_file,
            root,
            post_id_by_path,
            post_slug=article_slug(post),
            article_title=title,
        )
        body += render_related_posts_html(post, available_posts)
        # The page template owns the single H1 article title; body content must
        # never introduce a second H1.
        if re.search(r"<h1\b", body, flags=re.I):
            raise RuntimeError(f"Unexpected H1 remains in article body for {page_id}")
        # Re-check after sanitization/link rewriting, not only before sanitization.
        final_toc_ids = set(re.findall(r'href=["\']#(notion-heading-[0-9a-f]{32})["\']', body, flags=re.I))
        final_heading_ids = set(re.findall(r'<h[1-6]\b[^>]*\bid=["\'](notion-heading-[0-9a-f]{32})["\']', body, flags=re.I))
        final_missing = sorted(final_toc_ids - final_heading_ids)
        if final_missing:
            raise RuntimeError(
                f"TOC targets were removed during HTML sanitization for {page_id}: "
                + ", ".join(final_missing[:10])
            )

        slug = article_slug(post)
        canonical = f"{SITE_URL}/archive/{slug}/"
        page = template
        # The post.html template uses a lowercase doctype. Match HTML doctype
        # case-insensitively so the generated-page marker is always inserted.
        page, marker_count = re.subn(
            r"<!doctype\s+html\s*>",
            lambda match: match.group(0) + "\n" + GENERATED_MARKER,
            page,
            count=1,
            flags=re.I,
        )
        if marker_count != 1:
            raise RuntimeError(f"Could not insert generated-page marker for {page_id}")

        # Set a unique description for this article.
        description_tag = f'<meta name="description" content="{esc(desc)}">'
        page, replaced = re.subn(
            r'<meta name="description" content="[^"]*">',
            lambda _match: description_tag,
            page,
            count=1,
            flags=re.I,
        )
        if replaced != 1:
            raise RuntimeError("post.html must contain exactly one meta description tag")

        # Remove the generic fallback metadata in post.html, then add article-specific values.
        page = "\n".join(
            line for line in page.splitlines()
            if not re.match(r'^[ \t]*<meta[ \t]+(?:property="og:|name="twitter:)', line, re.I)
            and not re.match(r'^[ \t]*<meta[ \t]+name="robots"', line, re.I)
            and not re.match(r'^[ \t]*<link[ \t]+rel="canonical"', line, re.I)
        )
        article_title = f"{title} | {BRAND}"
        default_article_image = f"{SITE_URL}/images/sss-robotics-logo.png"
        image_info = first_image_from_html(body)
        article_image = image_info["url"] if image_info else default_article_image
        article_image_alt = (image_info.get("alt") if image_info else "") or f"{title} - {BRAND}"
        tags = notion_tag_names(post)
        article_category_label = archive_category(post)
        published_time = normalize_iso_datetime(date)
        modified_time = normalize_iso_datetime(post.get("last_edited_time"), published_time)
        article_meta_lines = [
            f'  <link rel="canonical" href="{canonical}">',
            f'  <meta name="author" content="{esc(BRAND)}">',
            f'  <meta name="keywords" content="{esc(", ".join(tags))}">',
            '  <meta property="og:type" content="article">',
            f'  <meta property="og:site_name" content="{esc(BRAND)}">',
            f'  <meta property="og:title" content="{esc(article_title)}">',
            f'  <meta property="og:description" content="{esc(desc)}">',
            f'  <meta property="og:url" content="{canonical}">',
            f'  <meta property="og:image" content="{esc(article_image)}">',
            f'  <meta property="og:image:alt" content="{esc(article_image_alt)}">',
            '  <meta property="og:locale" content="ko_KR">',
            '  <meta name="twitter:card" content="summary_large_image">',
            f'  <meta name="twitter:title" content="{esc(article_title)}">',
            f'  <meta name="twitter:description" content="{esc(desc)}">',
            f'  <meta name="twitter:image" content="{esc(article_image)}">',
        ]
        if published_time:
            article_meta_lines.append(f'  <meta property="article:published_time" content="{esc(published_time)}">')
        if modified_time:
            article_meta_lines.append(f'  <meta property="article:modified_time" content="{esc(modified_time)}">')
        if tags:
            article_meta_lines.append(f'  <meta property="article:section" content="{esc(tags[0])}">')
            article_meta_lines.extend(f'  <meta property="article:tag" content="{esc(tag)}">' for tag in tags)
        english_path = ENGLISH_ARTICLE_PATHS.get(page_id)
        if english_path:
            article_meta_lines.extend([
                f'  <link rel="alternate" hreflang="ko" href="{canonical}">',
                f'  <link rel="alternate" hreflang="en" href="{SITE_URL}{english_path}">',
                '  <meta property="og:locale:alternate" content="en_US">',
            ])
        article_meta = "\n".join(article_meta_lines)
        page = page.replace(description_tag, description_tag + "\n" + article_meta, 1)
        category_placeholder = '<span class="category" id="article-category">BLOG</span>'
        category_replacement = (
            '<span class="category" id="article-category">'
            + esc(article_category_label)
            + '</span>'
        )
        if page.count(category_placeholder) != 1:
            raise RuntimeError("post.html must contain exactly one article category placeholder")
        page = page.replace(category_placeholder, category_replacement, 1)

        korean_aside_blog = '<span class="aside-label">S급로봇연구소 / BLOG</span>'
        if korean_aside_blog in page:
            page = page.replace(
                korean_aside_blog,
                '<span class="aside-label">S급로봇연구소 / ARCHIVE</span>',
                1,
            )
        jsonld_script = build_blogposting_jsonld(post, title, desc, canonical, default_article_image, body)
        breadcrumb_jsonld_script = build_breadcrumb_jsonld(title, canonical)
        if "</head>" not in page.lower():
            raise RuntimeError(f"post.html has no closing head tag: {page_id}")
        page = re.sub(
            r"</head>",
            jsonld_script + "\n" + breadcrumb_jsonld_script + "\n</head>",
            page,
            count=1,
            flags=re.I,
        )
        page = page.replace(
            "<title>S급로봇연구소 - 로봇과 인간이 공존할 미래를 준비합니다.</title>",
            f"<title>{esc(title)} | {BRAND}</title>",
        )
        page = page.replace('href="./', 'href="/').replace('src="./', 'src="/')
        # Keep every generated article on the exact same stable favicon URL as the homepage.
        page = normalize_site_favicon_links(page, page_id)
        page = page.replace('href="/index.html#', 'href="/#')
        page = page.replace('href="/index.html"', 'href="/"')
        page = page.replace("게시글을 불러오는 중입니다...", esc(title))
        page = page.replace(
            '<li aria-current="page" id="article-breadcrumb-current">게시글</li>',
            f'<li aria-current="page" id="article-breadcrumb-current">{esc(title)}</li>',
        )
        if english_path:
            page = page.replace(
                '<a class="language-switch" id="article-language-switch" href="/en/" lang="en" hidden>EN</a>',
                f'<a class="language-switch" id="article-language-switch" href="{english_path}" lang="en" aria-label="English edition">EN</a>',
                1,
            )
        page = page.replace(
            '<p class="article-path" id="article-path"></p>',
            f'<p class="article-path" id="article-path">{esc(date)} · {esc(post.get("memo", ""))}</p>',
        )
        loading = '<div class="loading-state"><span class="loading-ring" aria-hidden="true"></span><span>Markdown을 불러오는 중입니다...</span></div>'
        page = page.replace(loading, body)
        page = page.replace('<script src="/js/post.js" defer></script>', "")
        page = strip_static_article_markdown_runtime(page)
        page = defer_static_article_main_script(page)
        page = defer_static_article_assistant(page)
        page = defer_web_font_stylesheets(page)

        out = root / "archive" / slug / "index.html"
        out.parent.mkdir(parents=True, exist_ok=True)
        # Fail the build rather than publishing an article whose TOC has dangling links.
        if toc_link_count != anchor_count:
            # A page without a TOC legitimately has zero link count and zero anchors.
            if toc_link_count or anchor_count:
                raise RuntimeError(
                    f"TOC anchor count mismatch for {page_id}: links={toc_link_count}, anchors={anchor_count}"
                )
        if '"@type":"BlogPosting"' not in jsonld_script:
            raise RuntimeError(f"BlogPosting JSON-LD missing for {page_id}")
        validate_blogposting_page(page, canonical=canonical)
        out.write_text(page, encoding="utf-8", newline="\n")
        rss_content_by_id[page_id] = {"description": desc, "title": title, "tags": tags, "slug": slug}
        urls.add(canonical)
        generated += 1

    # Render new English article pages from durable translation cache before validating
    # their reciprocal hreflang links and rebuilding the English archive collection.
    english_generated = render_english_translation_pages(
        root, available_posts, slug_by_id, english_translations, post_id_by_path
    )
    print(f"[EN] machine-translated article pages generated: {english_generated}")

    english_archive_card_count = update_english_archive_page_html(
        root, available_posts, english_translations
    )
    print(f"[EN] visible English archive cards: {english_archive_card_count}")
    english_home_card_count = update_english_homepage_cards(
        root, available_posts, english_translations
    )
    print(f"[EN] visible English homepage cards: {english_home_card_count}")

    for name in ("about.html", "projects.html", "contact.html"):
        if (root / name).is_file():
            urls.add(f"{SITE_URL}/{name}")

    # Preserve already-published ID-based URLs as lightweight redirects to their
    # readable canonical paths. Only pages positively identified as generated SEO
    # pages are replaced; manually authored content is never overwritten.
    redirected_legacy = 0
    for post in index["posts"]:
        page_id = safe_slug(post.get("notion_page_id"))
        if write_legacy_article_redirect(root, page_id, article_slug(post), post.get("title")):
            redirected_legacy += 1

    # Remove only inactive pages generated by this SEO pipeline. This includes both
    # old ID directories and new readable-slug directories, but never manual pages.
    def is_generated_seo_page(old_page, old_text, old_id):
        return is_generated_legacy_article_page(old_text, old_id)

    active_ids = {safe_slug(post.get("notion_page_id")) for post in index["posts"]
                  if post.get("notion_page_id")}
    active_slugs = {article_slug(post) for post in index["posts"]
                    if post.get("notion_page_id")}
    posts_root = root / "posts"
    if posts_root.exists():
        for old_page in posts_root.glob("*/index.html"):
            try:
                old_text = old_page.read_text(encoding="utf-8")
            except OSError:
                continue
            old_folder = old_page.parent.name.lower()
            if (
                old_folder not in active_ids
                and old_folder not in active_slugs
                and is_generated_seo_page(old_page, old_text, old_folder)
            ):
                old_page.unlink()
                try:
                    old_page.parent.rmdir()
                except OSError:
                    pass
                print(f"[SEO] removed stale generated page: {old_folder}")
    # Readable /archive/<slug>/ pages must disappear with their Notion page too;
    # otherwise deleted articles stay reachable and indexable after leaving the index.
    archive_root = root / "archive"
    if archive_root.exists():
        for old_page in archive_root.glob("*/index.html"):
            old_folder = old_page.parent.name
            if old_folder in active_slugs:
                continue
            try:
                old_text = old_page.read_text(encoding="utf-8")
            except OSError:
                continue
            if "<!-- SSS_ROBOTICS_GENERATED_SEO_PAGE -->" not in old_text[:400]:
                continue
            old_page.unlink()
            try:
                old_page.parent.rmdir()
            except OSError:
                pass
            print(f"[SEO] removed stale archive page: /archive/{old_folder}/")

    english_pairs_updated = update_english_article_hreflang(root, slug_by_id)
    update_archive_page_html(root, available_posts)
    update_home_latest_posts_html(root, available_posts)

    korean_archive_entries = [
        {
            "title": str(post.get("title") or "기술 문서"),
            "url": f"{SITE_URL}/archive/{article_slug(post)}/",
        }
        for post in available_posts
    ]
    update_archive_collection_jsonld(
        root,
        "archive/index.html",
        SITE_URL + "/archive/",
        "로봇 시뮬레이션 기술 아카이브 | S급로봇연구소",
        DEFAULT_DESCRIPTION,
        "ko-KR",
        korean_archive_entries,
    )

    english_archive_entries = []
    for page_id, english_path in ENGLISH_ARTICLE_PATHS.items():
        english_page = resolve_site_page_file(root, english_path)
        if not english_page.is_file():
            continue
        english_text = english_page.read_text(encoding="utf-8")
        english_article = next(
            (item for item in extract_jsonld_objects(english_text)
             if item.get("@type") in {"BlogPosting", "Article"}),
            None,
        )
        english_title = str(
            (english_article or {}).get("headline") or Path(english_path).name
        )
        english_archive_entries.append({
            "title": english_title,
            "url": SITE_URL + english_path,
            "datePublished": str((english_article or {}).get("datePublished") or ""),
        })
        validate_blogposting_page(
            english_text,
            canonical=SITE_URL + english_path,
            english_url=SITE_URL + english_path,
        )
    english_archive_entries.sort(
        key=lambda entry: entry.get("datePublished", ""),
        reverse=True,
    )
    update_archive_collection_jsonld(
        root,
        "en/archive/index.html",
        SITE_URL + "/en/archive/",
        "Technical Archive | SSS Robotics",
        "Technical documentation and implementation case studies on Isaac Sim, OpenUSD, ROS 2, and Physical AI robotics.",
        "en",
        english_archive_entries,
    )

    # The homepage already defers optional fonts. Apply the same behavior to
    # archive and English static pages so web-font requests cannot compete with
    # the initial text/image paint on those routes.
    deferred_font_pages = defer_web_fonts_on_static_site_pages(root)
    print(f"[PERF] deferred web-font loading on {deferred_font_pages} static site pages")

    # Remove stale generated image variants after all active HTML pages have been rebuilt.
    removed_article_images = cleanup_unreferenced_article_images(root)
    print(f"[PRIVACY] removed {removed_article_images} unreferenced article image files")

    # Build an authoritative lastmod map from Notion's post date. Avoid fake
    # modification timestamps: use the real date field only when it is valid.
    lastmods = {}
    for post in index["posts"]:
        try:
            page_id = safe_slug(post.get("notion_page_id"))
            slug = article_slug(post)
            lastmods[f"{SITE_URL}/archive/{slug}/"] = normalize_iso_datetime(
                post.get("last_edited_time"), str(post.get("date", ""))
            )[:10]
        except (ValueError, TypeError):
            continue

    # Korean homepage and archive received an SEO metadata refresh on this release date.
    # Keep these in the sitemap on every Notion-to-Pages rebuild.
    for korean_path in KOREAN_STATIC_PATHS:
        lastmods[SITE_URL + korean_path] = KOREAN_RELEASE_DATE

    # English home/archive use the static-page release date. Individual English
    # article URLs use their original Notion publication/update dates.
    for english_path in ("/en/", "/en/archive/"):
        lastmods[SITE_URL + english_path] = ENGLISH_RELEASE_DATE
    for post in available_posts:
        page_id = safe_slug(post.get("notion_page_id"))
        english_path = ENGLISH_ARTICLE_PATHS.get(page_id)
        if not english_path:
            continue
        english_lastmod = normalize_iso_datetime(
            post.get("last_edited_time"), str(post.get("date", ""))
        )[:10]
        if english_lastmod:
            lastmods[SITE_URL + english_path] = english_lastmod

    # Sitemap: unique canonical URLs + lastmod where a real source date exists.
    sitemap_root = ET.Element("urlset", {"xmlns": "http://www.sitemaps.org/schemas/sitemap/0.9"})
    for url in sorted(urls):
        entry = ET.SubElement(sitemap_root, "url")
        ET.SubElement(entry, "loc").text = url
        if url in lastmods:
            ET.SubElement(entry, "lastmod").text = lastmods[url]
    sitemap_path = root / "sitemap.xml"
    ET.indent(sitemap_root, space="  ")
    ET.ElementTree(sitemap_root).write(sitemap_path, encoding="utf-8", xml_declaration=True)

    # Prepare RSS entries from the same validated posts used to generate static
    # article pages. Keep only real Notion dates; never invent publication dates.
    dated_posts = []
    for post in available_posts:
        page_id = safe_slug(post.get("notion_page_id"))
        content = rss_content_by_id.get(page_id)
        if not content:
            continue
        raw_date = str(post.get("date") or "").strip()
        try:
            post_date = date_cls.fromisoformat(raw_date[:10])
        except (TypeError, ValueError):
            continue
        link = f"{SITE_URL}/archive/{article_slug(post)}/"
        dated_posts.append((post_date, post, link, content))
    dated_posts.sort(key=lambda item: (item[0], item[2]), reverse=True)

    # RSS 2.0 feed: concise summaries and canonical article links only.
    rss = build_rss_feed(dated_posts)
    rss_path = root / "rss.xml"
    ET.indent(rss, space="  ")
    ET.ElementTree(rss).write(rss_path, encoding="utf-8", xml_declaration=True)

    # Validate generated XML and enforce uniqueness/count consistency before commit.
    sitemap_check = ET.parse(sitemap_path).getroot()
    ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    sitemap_locs = [node.text for node in sitemap_check.findall("sm:url/sm:loc", ns)]
    if len(sitemap_locs) != len(set(sitemap_locs)):
        raise RuntimeError("Duplicate URL detected in sitemap.xml")
    expected_post_urls = {f"{SITE_URL}/archive/{article_slug(p)}/" for p in index["posts"]}
    missing_urls = expected_post_urls.difference(sitemap_locs)
    if missing_urls:
        raise RuntimeError("Sitemap is missing active post URLs: " + ", ".join(sorted(missing_urls)))
    expected_english_urls = {SITE_URL + path for path in ENGLISH_STATIC_PATHS}
    missing_english_urls = expected_english_urls.difference(sitemap_locs)
    if missing_english_urls:
        raise RuntimeError(
            "Sitemap is missing English edition URLs: "
            + ", ".join(sorted(missing_english_urls))
        )
    if len(dated_posts) != len(index["posts"]):
        print(f"[WARN] RSS contains {len(dated_posts)} of {len(index['posts'])} posts with valid dates")
    rss_check = ET.parse(rss_path).getroot()  # Ensure summary RSS is well-formed XML.
    rss_items = rss_check.findall("./channel/item")
    if len(rss_items) != len(dated_posts):
        raise RuntimeError(
            f"RSS item count mismatch: items={len(rss_items)}, expected={len(dated_posts)}"
        )
    for item in rss_items:
        if not (item.findtext("description") or "").strip():
            raise RuntimeError("RSS item is missing its summary description")
        if item.find("{http://purl.org/rss/1.0/modules/content/}encoded") is not None:
            raise RuntimeError("RSS must not duplicate full article HTML in content:encoded")
    print(
        f"[SEO] generated {generated} static posts; sitemap URLs={len(sitemap_locs)}; "
        f"RSS items={len(rss_items)} (summary only); BlogPosting JSON-LD={generated}; "
        f"English pages={len(ENGLISH_STATIC_PATHS)}; legacy redirects={redirected_legacy}; "
        f"English/Korean pairs updated={english_pairs_updated}"
    )


if __name__ == "__main__":
    main()
