"""Notion TIL -> GitHub Markdown exporter.

Required environment variables:
    NOTION_TOKEN          Notion integration token
    NOTION_DATABASE_ID    Database ID containing TIL pages

Optional environment variables:
    FETCH_MODE            TODAY, YESTERDAY, WEEK, MONTH, ALL, or internal EDITED_WEEK
    RESET_MODE            true / false (default false)
    GITHUB_RAW_BASE_URL   Raw URL base for the destination repository (optional)

The script intentionally keeps the original Notion API version (2022-06-28)
so that the existing /v1/databases/{id}/query workflow remains compatible.
"""

from __future__ import annotations

import hashlib
import html
import ipaddress
import json
import mimetypes
import os
import re
import socket
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote, unquote, urljoin, urlparse

import requests
from privacy_assets import (
    SUPPRESSED_PUBLIC_ASSET,
    SUPPRESSED_PUBLIC_IMAGE_BLOB_SHA1S,
    git_blob_sha1_from_file,
)


# =======================================================
# [사용자 설정 영역]
# =======================================================

EXPORTER_VERSION = "2026.12.01-security-hardening-v8"
HIGHLIGHT_BACKGROUND_POLICY = "inline backgrounds come only from explicit per-run annotations; block background fallback is disabled"

SAVE_DIR_ROOT = Path("TIL")
ACTIVE_PAGES_MANIFEST = Path("notion-active-pages.json")
NOTION_PROPERTY_TITLE = "제목"
NOTION_PROPERTY_DATE = "날짜"
NOTION_PROPERTY_MEMO = "간단메모"
NOTION_PROPERTY_NUMBER = "번호"
README_FILE = Path("README.md")
TIMEZONE_HOURS = 9

# README에서 글 목록이 자동으로 교체될 영역
MARKER_START = "<!-- TIL_LIST_START -->"
MARKER_END = "<!-- TIL_LIST_END -->"

# Notion 페이지에 table_of_contents 블록이 있을 때만 해당 위치에 목차를 렌더링합니다.
# GitHub는 Notion의 네이티브 목차 위젯을 지원하지 않으므로 Markdown 링크 목록으로 변환합니다.

# Notion 파일을 GitHub 저장소에 내려받을 때 사용할 설정
DOWNLOAD_NOTION_FILES = True
ASSET_FOLDER_SUFFIX = "_assets"
MAX_DOWNLOAD_SIZE_MB = 100  # 100MB를 초과하는 파일은 다운로드하지 않고 원본 링크 사용
REQUEST_TIMEOUT_SECONDS = 30
MAX_DOWNLOAD_REDIRECTS = 5

# 공개 GitHub Pages 저장소에 보관할 첨부파일 형식을 명시적으로 제한합니다.
# HTML/스크립트/XML/SVG/CSS 등 브라우저에서 활성 콘텐츠가 될 수 있는 유형은 제외합니다.
ALLOWED_ATTACHMENT_EXTENSIONS = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff",
    ".pdf", ".mp4", ".mov", ".avi", ".webm", ".mp3", ".wav", ".m4a",
    ".zip", ".csv", ".txt", ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx",
})
ALLOWED_IMAGE_EXTENSIONS = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff",
})

MAX_API_RETRIES = 4
MAX_BLOCK_DEPTH = 30
API_MIN_INTERVAL_SECONDS = 0.35  # Notion API 요청 속도 제한을 고려

# Markdown Preview에서 이미지를 클릭하면 GitHub의 blob 파일 페이지가 아니라
# raw 이미지 자체가 열리도록 합니다. 현재 자동 배포 대상 저장소 기준값입니다.
# 다른 저장소/브랜치로 변경하면 GitHub Actions 환경 변수로 덮어쓸 수 있습니다.
GITHUB_RAW_BASE_URL = os.environ.get(
    "GITHUB_RAW_BASE_URL",
    "https://raw.githubusercontent.com/acestarkzip/acestarkzip.github.io/main",
).strip().rstrip("/")

# 각 문서별 _assets 폴더에 이미지 미리보기 갤러리 README.md를 자동 생성합니다.
# GitHub 폴더 화면에서 PNG/GIF 파일명을 하나씩 열지 않고도 이미지를 확인할 수 있습니다.
GENERATE_ASSET_GALLERY = True

DEFAULT_README_TEMPLATE = f"""# 📝 My TIL Collection

노션에서 작성된 TIL(Today I Learned)이 자동으로 업로드되는 저장소입니다.

## 📚 글 목록
{MARKER_START}
{MARKER_END}
"""


# =======================================================
# [Notion API 설정]
# =======================================================

NOTION_TOKEN = os.environ.get("NOTION_TOKEN", "").strip()
DATABASE_ID = os.environ.get("NOTION_DATABASE_ID", "").strip()

HEADERS = {
    "Authorization": f"Bearer {NOTION_TOKEN}",
    "Content-Type": "application/json",
    # 기존 자동화와의 호환성을 위해 유지합니다.
    "Notion-Version": "2022-06-28",
}

SESSION = requests.Session()
_LAST_API_REQUEST_AT = 0.0


# =======================================================
# [공통 유틸리티]
# =======================================================

def log(message: str) -> None:
    print(message, flush=True)


def notion_request(method: str, url: str, **kwargs: Any) -> Dict[str, Any]:
    """Notion API 요청. 속도 제한, 재시도, HTTP 오류를 처리합니다."""
    global _LAST_API_REQUEST_AT

    if not NOTION_TOKEN:
        raise RuntimeError("환경 변수 NOTION_TOKEN이 설정되지 않았습니다.")

    for attempt in range(MAX_API_RETRIES):
        elapsed = time.monotonic() - _LAST_API_REQUEST_AT
        if elapsed < API_MIN_INTERVAL_SECONDS:
            time.sleep(API_MIN_INTERVAL_SECONDS - elapsed)

        try:
            response = SESSION.request(
                method,
                url,
                headers=HEADERS,
                timeout=REQUEST_TIMEOUT_SECONDS,
                **kwargs,
            )
            _LAST_API_REQUEST_AT = time.monotonic()

            if response.status_code == 429 or 500 <= response.status_code < 600:
                if attempt == MAX_API_RETRIES - 1:
                    response.raise_for_status()
                retry_after = response.headers.get("Retry-After")
                wait_seconds = float(retry_after) if retry_after else min(2 ** attempt, 15)
                log(f">> [WARN] Notion API 응답 {response.status_code}. {wait_seconds:.1f}초 후 재시도합니다.")
                time.sleep(wait_seconds)
                continue

            response.raise_for_status()
            return response.json()

        except requests.HTTPError as exc:
            # 400/401/403/404 등 요청 자체의 오류는 재시도해도 해결되지
            # 않으므로 Notion이 반환한 상세 메시지를 출력하고 즉시 중단합니다.
            response = getattr(exc, "response", None)
            if response is not None:
                try:
                    error_payload = response.json()
                    error_code = error_payload.get("code", "unknown")
                    error_message = error_payload.get("message", response.text)
                except (ValueError, AttributeError):
                    error_code = "unknown"
                    error_message = getattr(response, "text", str(exc))

                log(
                    f">> [NOTION API ERROR] HTTP {response.status_code} "
                    f"({error_code}): {error_message}"
                )

                if 400 <= response.status_code < 500 and response.status_code != 429:
                    raise

            if attempt == MAX_API_RETRIES - 1:
                raise
            time.sleep(min(2 ** attempt, 15))

        except requests.RequestException:
            if attempt == MAX_API_RETRIES - 1:
                raise
            time.sleep(min(2 ** attempt, 15))

    raise RuntimeError("Notion API 요청에 실패했습니다.")


def get_paginated_results(
    url: str,
    method: str = "GET",
    payload: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Notion API의 has_more / next_cursor를 끝까지 따라가 결과를 반환합니다."""
    results: List[Dict[str, Any]] = []
    request_payload = dict(payload or {})

    while True:
        data = notion_request(method, url, json=request_payload) if method.upper() != "GET" else notion_request(
            "GET", url, params=request_payload or None
        )
        results.extend(data.get("results", []))

        if not data.get("has_more") or not data.get("next_cursor"):
            break

        request_payload["start_cursor"] = data["next_cursor"]

    return results


def plain_text(rich_text_list: Optional[List[Dict[str, Any]]]) -> str:
    """Notion rich_text 배열에서 서식 없는 텍스트를 안전하게 추출합니다.

    Notion API는 mention/equation 등의 항목에서 `text`가 null일 수 있으므로
    중첩 값을 딕셔너리라고 가정하지 않습니다.
    """
    parts: List[str] = []
    for item in rich_text_list or []:
        if not isinstance(item, dict):
            continue

        plain = item.get("plain_text")
        if plain is not None:
            parts.append(str(plain))
            continue

        text_data = item.get("text")
        if isinstance(text_data, dict) and text_data.get("content") is not None:
            parts.append(str(text_data["content"]))
            continue

        equation_data = item.get("equation")
        if isinstance(equation_data, dict) and equation_data.get("expression") is not None:
            parts.append(str(equation_data["expression"]))

    return "".join(parts)


def inline_code_span(text: str) -> str:
    """Render a Notion inline-code annotation as a Markdown code span."""
    longest = max((len(match.group(0)) for match in re.finditer(r"`+", text)), default=0)
    delimiter = "`" * (longest + 1)
    needs_padding = (
        text.startswith("`") or text.endswith("`")
        or text.startswith(" ") or text.endswith(" ")
    )
    padding = " " if needs_padding else ""
    return f"{delimiter}{padding}{text}{padding}{delimiter}"


GITHUB_LANGUAGE_ALIASES = {
    "plain text": "text", "plaintext": "text", "shell": "bash",
    "sh": "bash", "zsh": "bash", "c++": "cpp", "c#": "csharp",
    "f#": "fsharp", "objective-c": "objectivec", "visual basic": "vb",
    "vb.net": "vbnet", "docker": "dockerfile", "yml": "yaml",
    "js": "javascript", "ts": "typescript", "py": "python",
    "ps1": "powershell", "pwsh": "powershell", "md": "markdown",
    "html5": "html", "jsonc": "json",
}


def normalize_github_language(language: Optional[str]) -> str:
    """Map Notion language labels to GitHub-compatible code-fence hints."""
    value = re.sub(r"\s+", " ", str(language or "").strip().lower())
    if not value:
        return "text"
    return GITHUB_LANGUAGE_ALIASES.get(value, value.replace(" ", ""))


# Notion rich-text color tokens -> dark-theme-friendly CSS.
# Values are fixed constants; API-provided strings are never inserted into CSS directly.
NOTION_TEXT_COLOR_HEX = {
    "gray": "#B5B5B0",
    "brown": "#D9AD95",
    "orange": "#F2A66A",
    "yellow": "#F0D27A",
    "green": "#9BD39A",
    "blue": "#8CC7E6",
    "purple": "#C6A7E8",
    "pink": "#E9A9CB",
    "red": "#F08F89",
}

NOTION_BACKGROUND_COLOR_CSS = {
    "default_background": "rgba(255,255,255,.10)",
    "gray_background": "rgba(160,160,155,.20)",
    "brown_background": "rgba(169,115,83,.22)",
    "orange_background": "rgba(217,115,13,.22)",
    # Notion yellow highlight: vivid highlighter yellow for clear contrast on the dark blog theme.
    "yellow_background": "#FFE600",
    # Strong NVIDIA-style green highlighter for clearly visible inline emphasis.
    "green_background": "#76B900",
    "blue_background": "rgba(51,126,169,.24)",
    "purple_background": "rgba(144,101,176,.24)",
    "pink_background": "rgba(193,76,138,.24)",
    "red_background": "rgba(212,76,71,.24)",
}


def notion_color_style(color: Optional[str]) -> str:
    """Return a safe CSS declaration for a Notion color token."""
    token = str(color or "default").strip().lower()
    if token in NOTION_TEXT_COLOR_HEX:
        return f"color:{NOTION_TEXT_COLOR_HEX[token]}"
    if token in NOTION_BACKGROUND_COLOR_CSS:
        # Bright yellow/green highlighters need dark foreground text, including bold runs.
        foreground = "color:#111827;" if token in {"yellow_background", "green_background"} else ""
        return (
            f"background-color:{NOTION_BACKGROUND_COLOR_CSS[token]};"
            f"{foreground}"
            "border-radius:3px;padding:0 .15em;"
            "-webkit-box-decoration-break:clone;box-decoration-break:clone"
        )
    return ""


def rich_text_color_token(annotations: Dict[str, Any], default_color: Optional[str] = None) -> str:
    """Return a rich-text run's color without inheriting block-level backgrounds.

    Notion's block-level ``color`` controls the paragraph/list/callout container,
    not every inline text run. Earlier versions used it as a fallback for each
    run; that made unhighlighted words inherit gray/green background patches in
    some posts. Inline background highlights must therefore come only from the
    run's explicit ``annotations.color``. A block-level *foreground* text color
    is still retained for compatibility, but block-level background tokens are
    intentionally not inherited by inline text.
    """
    color = annotations.get("color")
    if color and str(color).strip().lower() not in {"default", "default_background"}:
        return str(color).strip().lower()

    fallback = str(default_color or "default").strip().lower()
    if fallback in NOTION_TEXT_COLOR_HEX:
        return fallback
    return "default"


def rich_text_color_style(annotations: Dict[str, Any], default_color: Optional[str] = None) -> str:
    """Resolve visible rich-text styling without treating the default background as a highlight.

    Notion may return ``default_background`` for an unhighlighted run or as a
    block-level fallback. It represents the absence of an explicit inline
    highlight in this renderer, so it must never create a colored text patch.
    """
    token = rich_text_color_token(annotations, default_color)
    if token == "default_background":
        return ""
    return notion_color_style(token)


# Only explicit non-default background annotations create inline highlight groups.
# ``default_background`` is intentionally excluded: it is not a user-selected
# text highlight and otherwise paints unformatted text with a faint rectangle.
NOTION_INLINE_HIGHLIGHT_TOKENS = frozenset(
    token for token in NOTION_BACKGROUND_COLOR_CSS if token != "default_background"
)


def iter_rich_text_groups(
    rich_text_list: Optional[List[Dict[str, Any]]],
    default_color: Optional[str] = None,
) -> Iterable[Tuple[Optional[str], List[Dict[str, Any]]]]:
    """Group adjacent rich-text runs that share one background color.

    Formatting such as bold, italic, underline, code, and links remains on the
    individual child runs. The shared background is emitted once around the
    complete contiguous group so font-metric differences cannot create visible
    seams between adjacent highlighted fragments.
    """
    items = list(rich_text_list or [])
    index = 0
    while index < len(items):
        item = items[index]
        if not isinstance(item, dict):
            index += 1
            continue

        annotations = item.get("annotations", {}) or {}
        token = rich_text_color_token(annotations, default_color)
        background_token = token if token in NOTION_INLINE_HIGHLIGHT_TOKENS else None

        if background_token:
            group: List[Dict[str, Any]] = []
            while index < len(items):
                candidate = items[index]
                if not isinstance(candidate, dict):
                    break
                candidate_annotations = candidate.get("annotations", {}) or {}
                candidate_token = rich_text_color_token(candidate_annotations, default_color)
                if candidate_token != background_token:
                    break
                group.append(candidate)
                index += 1
            if group:
                yield background_token, group
            continue

        yield None, [item]
        index += 1


def rich_text_to_markdown(
    rich_text_list: Optional[List[Dict[str, Any]]],
    preserve_bold: bool = True,
    default_color: Optional[str] = None,
) -> str:
    """Convert Notion rich_text to Markdown while preserving inline formatting.

    Adjacent runs with the same Notion background color share one outer span;
    individual child runs retain their own bold/italic/link/code formatting.
    """
    output: List[str] = []

    def render_item(item: Dict[str, Any], grouped_background: bool = False) -> str:
        text_data = item.get("text")
        if not isinstance(text_data, dict):
            text_data = {}
        text_value = item.get("plain_text")
        if text_value is None:
            text_value = text_data.get("content", "")
        if text_value is None:
            equation_data = item.get("equation")
            text_value = equation_data.get("expression", "") if isinstance(equation_data, dict) else ""
        text_value = str(text_value or "")
        if not text_value:
            return ""

        annotations = item.get("annotations", {}) or {}
        effective_token = rich_text_color_token(annotations, default_color)
        color_style = "" if grouped_background else rich_text_color_style(annotations, default_color)
        has_html_formatting = (
            (preserve_bold and annotations.get("bold"))
            or annotations.get("italic")
            or annotations.get("strikethrough")
            or annotations.get("underline")
            or bool(color_style)
            or grouped_background
        )

        if annotations.get("code"):
            # Use HTML code when inside a shared highlight; otherwise retain the
            # Markdown code span when there is no color formatting.
            if color_style or grouped_background:
                value = f"<code>{html.escape(text_value, quote=False)}</code>"
            else:
                value = inline_code_span(text_value)
        else:
            value = html.escape(text_value, quote=False) if has_html_formatting else text_value
            if preserve_bold and annotations.get("bold"):
                value = f"<strong>{value}</strong>"
            if annotations.get("italic"):
                value = f"<em>{value}</em>"
            if annotations.get("strikethrough"):
                value = f"<del>{value}</del>"
            if annotations.get("underline"):
                value = f"<u>{value}</u>"

        if color_style:
            value = f'<span style="{color_style}">{value}</span>'

        link_data = text_data.get("link") if isinstance(text_data.get("link"), dict) else {}
        href = item.get("href") or link_data.get("url")
        if href:
            safe_href = safe_html_url(str(href))
            if safe_href:
                # HTML anchors safely preserve colors and annotated runs.
                if color_style or has_html_formatting:
                    value = f'<a href="{safe_href}">{value}</a>'
                else:
                    escaped_href = str(href).replace("(", "%28").replace(")", "%29").replace(" ", "%20")
                    value = f"[{value}]({escaped_href})"
        return value

    for background_token, group in iter_rich_text_groups(rich_text_list, default_color):
        if background_token:
            inner = "".join(render_item(item, grouped_background=True) for item in group)
            if inner:
                shared_style = notion_color_style(background_token)
                output.append(f'<span class="notion-inline-highlight" style="{shared_style}">{inner}</span>')
        else:
            output.append(render_item(group[0]))

    return "".join(output)


def get_block_rich_text(block: Dict[str, Any]) -> List[Dict[str, Any]]:
    block_data = block.get(block.get("type", ""), {}) or {}
    return block_data.get("rich_text", []) or []


def sanitize_filename(name: str) -> str:
    clean = re.sub(r'[\\/*?:"<>|]', "", name).strip()
    clean = re.sub(r"\s+", "_", clean)
    clean = clean.strip("._")
    return clean[:150] or "untitled"


def heading_anchor_name(block: Dict[str, Any]) -> str:
    """Notion heading 블록마다 충돌하지 않는 사용자 지정 HTML 앵커를 만듭니다.

    GitHub의 자동 heading slug는 이모지, 문장부호, 반복 공백 및 중복 제목
    처리에 따라 달라질 수 있으므로 이를 추측하지 않습니다. Notion API가
    반환하는 고유 block id를 사용해 목차 링크와 실제 본문 위치를 직접 연결합니다.
    """
    block_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(block.get("id") or ""))
    if not block_id:
        # Notion API는 정상적으로 block id를 반환합니다. 이 fallback은
        # 테스트 데이터나 비정상 응답에서만 사용됩니다.
        fallback = hashlib.sha1(plain_text(get_block_rich_text(block)).encode("utf-8")).hexdigest()[:16]
        block_id = fallback
    return f"notion-heading-{block_id.replace('-', '')}"


def get_title_from_page(page: Dict[str, Any]) -> str:
    properties = page.get("properties", {})
    title_property = properties.get(NOTION_PROPERTY_TITLE, {})
    title_items = title_property.get("title", [])
    title = plain_text(title_items).strip()

    if not title:
        for prop in properties.values():
            if prop.get("type") == "title" or "title" in prop:
                title = plain_text(prop.get("title", [])).strip()
                if title:
                    break

    return title or "제목없음"


def get_page_date(page: Dict[str, Any]) -> Optional[str]:
    date_property = page.get("properties", {}).get(NOTION_PROPERTY_DATE, {})
    date_value = date_property.get("date") or {}
    start = date_value.get("start")
    return str(start)[:10] if start else None


def get_page_number(page: Dict[str, Any]) -> Optional[float]:
    """Notion 데이터베이스의 '번호' 숫자 속성을 읽습니다.

    숫자 속성이 비어 있거나 존재하지 않으면 None을 반환하여
    게시글 생성 시각을 보조 정렬 기준으로 사용할 수 있게 합니다.
    """
    properties = page.get("properties", {}) or {}
    number_property = properties.get(NOTION_PROPERTY_NUMBER, {}) or {}
    if not isinstance(number_property, dict):
        return None

    value = number_property.get("number")

    # 수식/고유 ID 속성으로 설정된 데이터베이스에도 대응합니다.
    if value is None:
        formula = number_property.get("formula", {}) or {}
        if isinstance(formula, dict):
            value = formula.get("number")
    if value is None:
        unique_id = number_property.get("unique_id", {}) or {}
        if isinstance(unique_id, dict):
            value = unique_id.get("number")

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def get_page_memo(page: Dict[str, Any]) -> str:
    """Notion 데이터베이스의 '간단메모' 텍스트 속성을 읽습니다.

    일반 텍스트(rich_text)를 기본으로 읽고, title 형식으로 설정된 경우도
    호환되도록 처리합니다. README 한 줄 목록을 위해 줄바꿈은 공백으로 정리합니다.
    """
    properties = page.get("properties", {}) or {}
    memo_property = properties.get(NOTION_PROPERTY_MEMO, {}) or {}
    if not isinstance(memo_property, dict):
        return ""

    memo_items = memo_property.get("rich_text")
    if memo_items is None:
        memo_items = memo_property.get("title", [])

    memo = plain_text(memo_items)
    return re.sub(r"\s+", " ", memo).strip()


def get_page_tags(page: Dict[str, Any]) -> List[Dict[str, str]]:
    """Notion 데이터베이스의 '태그' 다중 선택 속성을 읽습니다.

    블로그 필터에서 태그 이름을 사용하고, 필요하면 Notion 색상도 활용할 수
    있도록 name과 color를 함께 저장합니다.
    """
    properties = page.get("properties", {}) or {}
    tag_property = properties.get("태그", {}) or {}
    if not isinstance(tag_property, dict):
        return []

    # Notion Multi-select 속성은 API 응답에서 multi_select 배열로 반환됩니다.
    selected_tags = tag_property.get("multi_select", []) or []
    tags: List[Dict[str, str]] = []

    for item in selected_tags:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        tags.append({
            "name": name,
            "color": str(item.get("color") or "default"),
        })

    return tags


# =======================================================
# [Notion 블록 조회: 페이지네이션 + 중첩 블록]
# =======================================================

def get_page_blocks(block_id: str) -> List[Dict[str, Any]]:
    url = f"https://api.notion.com/v1/blocks/{block_id}/children"
    return get_paginated_results(url, method="GET", payload={"page_size": 100})


def load_block_tree(
    blocks: List[Dict[str, Any]],
    depth: int = 0,
    visited: Optional[set] = None,
) -> List[Dict[str, Any]]:
    """has_children인 블록의 하위 블록을 재귀적으로 조회합니다."""
    if visited is None:
        visited = set()
    if depth > MAX_BLOCK_DEPTH:
        log(f">> [WARN] 하위 블록 깊이가 {MAX_BLOCK_DEPTH}를 초과하여 일부 조회를 생략했습니다.")
        return blocks

    for block in blocks:
        block_id = block.get("id")
        if block.get("has_children") and block_id and block_id not in visited:
            visited.add(block_id)
            try:
                children = get_page_blocks(block_id)
                block["_children"] = load_block_tree(children, depth + 1, visited)
            except requests.RequestException as exc:
                log(f">> [WARN] 하위 블록 조회 실패 ({block_id}): {exc}")
                block["_children"] = []
        else:
            block["_children"] = []

    return blocks


# =======================================================
# [파일/이미지 다운로드]
# =======================================================

def extension_from_url_or_type(url: str, content_type: str = "") -> str:
    path_ext = Path(unquote(urlparse(url).path)).suffix
    if path_ext and len(path_ext) <= 10:
        return path_ext.lower()
    guessed = mimetypes.guess_extension(content_type.split(";")[0].strip()) if content_type else None
    return (guessed or ".bin").lower()


def is_public_https_url(url: str) -> bool:
    """Allow only HTTPS URLs whose resolved addresses are all globally routable.

    The check is repeated for every redirect destination. Any DNS failure,
    private/reserved address, credential-bearing URL, or non-standard port
    fails closed so an attachment URL cannot target local runner services.
    """
    try:
        parsed = urlparse(str(url or "").strip())
        if parsed.scheme.lower() != "https" or not parsed.hostname:
            return False
        if parsed.username is not None or parsed.password is not None:
            return False
        if parsed.port not in (None, 443):
            return False

        hostname = parsed.hostname.rstrip(".").lower()
        if not hostname or "%" in hostname:
            return False

        # Notion-uploaded files are delivered from Notion's S3 file host.
        # External media URLs are left as HTTPS links instead of being fetched
        # by the GitHub Actions runner, avoiding arbitrary-host SSRF.
        if not re.fullmatch(
            r"(?:prod-files-secure[.])?s3(?:[.][a-z0-9-]+)?[.]amazonaws[.]com",
            hostname,
            flags=re.I,
        ):
            return False

        try:
            resolved = [ipaddress.ip_address(hostname)]
        except ValueError:
            ascii_hostname = hostname.encode("idna").decode("ascii")
            records = socket.getaddrinfo(ascii_hostname, 443, type=socket.SOCK_STREAM)
            resolved = [
                ipaddress.ip_address(record[4][0].split("%", 1)[0])
                for record in records
            ]

        return bool(resolved) and all(address.is_global for address in resolved)
    except (UnicodeError, OSError, ValueError):
        return False


def sanitize_asset_label(name: str, max_length: int = 30) -> str:
    """이미지/첨부 파일용 짧고 읽기 쉬운 파일명을 만듭니다.

    한글과 영문, 숫자는 보존하고 공백/밑줄은 하이픈으로 정리합니다.
    파일 확장자는 실제 다운로드한 파일 바이트를 기준으로 별도 결정합니다.
    """
    value = str(name or "").strip()
    if not value:
        return "image"
    # Path.suffix는 "5. 참고 자료"의 ". 참고 자료"까지 확장자로 오인할 수 있습니다.
    # 실제 미디어/문서 확장자로 확인되는 경우에만 제거합니다.
    suffix = Path(value).suffix.lower()
    known_extensions = {
        ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".svg",
        ".pdf", ".mp4", ".mov", ".avi", ".webm", ".mp3", ".wav", ".m4a",
        ".zip", ".csv", ".txt", ".md", ".ppt", ".pptx", ".doc", ".docx",
        ".xls", ".xlsx",
    }
    if suffix in known_extensions:
        value = value[:-len(suffix)]
    # Heading의 앞쪽 번호(예: "5. 참고 자료", "2.1. 회귀")는
    # 순번 prefix와 중복되므로 파일명 label에서는 제거합니다.
    value = re.sub(r"^\s*\d+(?:\.\d+)*[.)]\s*", "", value)
    value = re.sub(r"[\s_]+", "-", value)
    value = re.sub(r"[^\w가-힣-]", "", value, flags=re.UNICODE)
    value = re.sub(r"-+", "-", value).strip("-.")
    return (value[:max_length].rstrip("-.") or "image")


def is_generic_asset_name(name: str) -> bool:
    value = str(name or "").strip()
    suffix = Path(value).suffix
    if suffix and len(suffix) <= 10:
        value = value[:-len(suffix)]
    normalized = re.sub(r"[\W_]+", "", value.lower(), flags=re.UNICODE)
    # Notion 또는 원본 업로더가 파일명을 "5", "01"처럼 숫자만으로
    # 지정하는 경우에는 의미 있는 파일명으로 취급하지 않고 Heading 문맥을 사용합니다.
    return value.isdigit() or normalized in {
        "image", "이미지", "file", "파일", "attachment", "첨부파일",
        "image파일", "이미지파일", "image첨부파일",
    }


def detect_actual_extension(prefix: bytes, url: str, content_type: str = "") -> str:
    """파일 앞부분의 시그니처를 우선 확인해 실제 파일 형식에 맞는 확장자를 반환합니다."""
    if prefix.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if prefix.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if prefix.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if prefix.startswith(b"RIFF") and prefix[8:12] == b"WEBP":
        return ".webp"
    if prefix.startswith(b"BM"):
        return ".bmp"
    if prefix.startswith((b"II*\x00", b"MM\x00*")):
        return ".tif"
    if prefix.startswith(b"%PDF-"):
        return ".pdf"

    stripped = prefix.lstrip(b"\xef\xbb\xbf\x00\t\r\n ").lower()
    if b"<svg" in stripped[:512] or (stripped.startswith(b"<?xml") and b"<svg" in stripped[:1024]):
        return ".svg"

    mime = content_type.split(";")[0].strip().lower()
    guessed = mimetypes.guess_extension(mime) if mime else None
    if guessed == ".jpe":
        guessed = ".jpg"
    if guessed:
        return guessed
    return extension_from_url_or_type(url, content_type)


def detect_image_extension(prefix: bytes) -> Optional[str]:
    """이미지 응답의 실제 바이트 시그니처만으로 확장자를 판별합니다.

    Content-Type만 보고 HTML 오류 페이지를 PNG/JPEG로 오인하지 않도록 합니다.
    """
    if prefix.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if prefix.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if prefix.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if prefix.startswith(b"RIFF") and prefix[8:12] == b"WEBP":
        return ".webp"
    if prefix.startswith(b"BM"):
        return ".bmp"
    if prefix.startswith((b"II*\x00", b"MM\x00*")):
        return ".tif"
    stripped = prefix.lstrip(b"\xef\xbb\xbf\x00\t\r\n ").lower()
    if b"<svg" in stripped[:512] or (stripped.startswith(b"<?xml") and b"<svg" in stripped[:1024]):
        return ".svg"
    return None



def download_notion_file(
    url: str,
    block_id: str,
    asset_dir: Path,
    preferred_name: str = "",
    asset_index: int = 0,
    asset_kind: str = "file",
) -> Optional[str]:
    """Notion 파일을 짧고 구분하기 쉬운 이름으로 저장하고 Markdown 상대 경로를 반환합니다.

    이미지 파일은 응답 본문 시그니처를 확인해 확장자 불일치/HTML 오류 페이지 저장을 방지합니다.
    페이지별 asset_index와 의미 있는 이름을 결합해 서로 다른 이미지가 덮어써지지 않게 합니다.
    """
    def omit_unverified_image(reason: str) -> Optional[str]:
        if asset_kind == "image":
            log(
                ">> [PRIVACY] Omitted an image because its bytes could not be verified; "
                f"the original source URL will not be published ({reason})."
            )
            return SUPPRESSED_PUBLIC_ASSET
        return None

    if not DOWNLOAD_NOTION_FILES or not url:
        return omit_unverified_image("image download disabled or URL missing")
    if not url.startswith("https://"):
        return omit_unverified_image("non-HTTPS source URL")

    asset_dir.mkdir(parents=True, exist_ok=True)
    index_tag = f"{max(1, int(asset_index)):02d}"
    label = sanitize_asset_label(preferred_name or ("image" if asset_kind == "image" else asset_kind))

    try:
        current_url = str(url).strip()
        response = None

        # requests follows redirects by default. Disable that behavior and
        # validate every destination before making the next network request.
        for redirect_count in range(MAX_DOWNLOAD_REDIRECTS + 1):
            if not is_public_https_url(current_url):
                raise ValueError("HTTPS 공개 주소가 아니거나 사설/예약 IP로 연결되는 URL입니다.")

            candidate = SESSION.get(
                current_url,
                stream=True,
                timeout=REQUEST_TIMEOUT_SECONDS,
                allow_redirects=False,
            )
            if candidate.status_code in {301, 302, 303, 307, 308}:
                location = candidate.headers.get("Location")
                candidate.close()
                if not location:
                    raise ValueError("리다이렉트 응답에 Location 헤더가 없습니다.")
                if redirect_count >= MAX_DOWNLOAD_REDIRECTS:
                    raise ValueError("허용된 리다이렉트 횟수를 초과했습니다.")
                current_url = urljoin(current_url, location)
                continue
            if 300 <= candidate.status_code < 400:
                candidate.close()
                raise ValueError(f"지원하지 않는 리다이렉트 상태 코드입니다: {candidate.status_code}")

            response = candidate
            break

        if response is None:
            raise ValueError("첨부파일 다운로드 응답을 받지 못했습니다.")

        with response:
            response.raise_for_status()
            content_type = response.headers.get("Content-Type", "")
            content_length = response.headers.get("Content-Length")
            if content_length:
                try:
                    if int(content_length) > MAX_DOWNLOAD_SIZE_MB * 1024 * 1024:
                        log(f">> [WARN] 파일이 {MAX_DOWNLOAD_SIZE_MB}MB를 초과하여 다운로드하지 않습니다: {preferred_name or url}")
                        return None
                except (TypeError, ValueError):
                    pass

            # 응답을 임시 파일에 쓴 뒤 실제 바이트에 맞춰 확장자를 결정합니다.
            # 블록 ID 일부를 임시 파일명에 넣어 중단/재시도 시 임시 파일 충돌을 피합니다.
            block_tag = hashlib.sha1(str(block_id or url).encode("utf-8")).hexdigest()[:8]
            temp_path = asset_dir / f".{index_tag}_{label}_{block_tag}.download"
            total = 0
            prefix = b""
            try:
                with temp_path.open("wb") as file_handle:
                    for chunk in response.iter_content(chunk_size=64 * 1024):
                        if not chunk:
                            continue
                        if len(prefix) < 4096:
                            prefix += chunk[: 4096 - len(prefix)]
                        total += len(chunk)
                        if total > MAX_DOWNLOAD_SIZE_MB * 1024 * 1024:
                            raise ValueError(f"다운로드 중 {MAX_DOWNLOAD_SIZE_MB}MB 제한 초과")
                        file_handle.write(chunk)

                if total == 0:
                    raise ValueError("다운로드된 파일이 비어 있습니다.")

                lowered_prefix = prefix.lstrip().lower()
                if (
                    "text/html" in content_type.lower()
                    or lowered_prefix.startswith((b"<!doctype html", b"<html", b"<script"))
                ):
                    raise ValueError("HTML 콘텐츠는 공개 첨부파일로 저장하지 않습니다.")

                if asset_kind == "image":
                    looks_like_html = (
                        "text/html" in content_type.lower()
                        or lowered_prefix.startswith((b"<!doctype html", b"<html", b'{"error"'))
                    )
                    actual_ext = detect_image_extension(prefix)
                    if looks_like_html or actual_ext is None:
                        raise ValueError(
                            f"이미지 응답이 유효한 이미지 형식이 아닙니다 (Content-Type: {content_type or 'unknown'})"
                        )
                else:
                    actual_ext = detect_actual_extension(prefix, current_url, content_type)
                    # 바이너리 MIME으로 내려오는 일반 첨부는 Notion 원본 이름의 확장자를 보조로 사용합니다.
                    if actual_ext == ".bin":
                        original_suffix = Path(str(preferred_name or "")).suffix
                        if original_suffix:
                            actual_ext = original_suffix.lower()

                if actual_ext not in ALLOWED_ATTACHMENT_EXTENSIONS:
                    raise ValueError(f"허용되지 않는 첨부파일 형식입니다: {actual_ext}")
                if asset_kind == "image" and actual_ext not in ALLOWED_IMAGE_EXTENSIONS:
                    raise ValueError(f"안전한 래스터 이미지 형식이 아닙니다: {actual_ext}")

                if asset_kind == "image":
                    git_blob_sha1 = git_blob_sha1_from_file(temp_path, total)
                    if git_blob_sha1 in SUPPRESSED_PUBLIC_IMAGE_BLOB_SHA1S:
                        temp_path.unlink(missing_ok=True)
                        log(
                            ">> [PRIVACY] Suppressed a previously reviewed public image "
                            f"(Git blob {git_blob_sha1[:12]}); Notion source was left untouched."
                        )
                        return SUPPRESSED_PUBLIC_ASSET

                filename = f"{index_tag}_{label}{actual_ext}"
                destination = asset_dir / filename

                # 같은 문서를 다시 배포하면 같은 파일명을 재사용해 불필요한 -2, -3 파일을 만들지 않습니다.
                # temp_path.replace는 기존 목적지 파일을 원자적으로 교체합니다.
                temp_path.replace(destination)
                log(f">> [MEDIA] 저장 완료: {destination.as_posix()} ({actual_ext}, {total:,} bytes)")
                return f"./{quote(asset_dir.name, safe='')}/{quote(filename, safe='')}"

            except Exception:
                temp_path.unlink(missing_ok=True)
                raise

    except (requests.RequestException, OSError, ValueError) as exc:
        if asset_kind == "image":
            return omit_unverified_image(f"download/validation failure: {type(exc).__name__}")
        log(f">> [WARN] 파일 다운로드 실패. 원본 링크를 사용합니다: {exc}")
        return None


def get_media_source(media_data: Dict[str, Any]) -> Tuple[str, str]:
    """미디어 블록에서 URL과 유형(file/external)을 반환합니다."""
    for source_type in ("file", "external"):
        source = media_data.get(source_type) or {}
        if source.get("url"):
            return source["url"], source_type
    return "", ""


def youtube_video_id(url: str) -> Optional[str]:
    try:
        parsed = urlparse(url)
        host = parsed.netloc.lower().replace("www.", "")
        if host == "youtu.be":
            video_id = parsed.path.strip("/").split("/")[0]
        elif host in {"youtube.com", "m.youtube.com", "youtube-nocookie.com"}:
            if parsed.path == "/watch":
                from urllib.parse import parse_qs
                video_id = parse_qs(parsed.query).get("v", [""])[0]
            else:
                parts = parsed.path.strip("/").split("/")
                video_id = parts[1] if len(parts) >= 2 and parts[0] in {"embed", "shorts", "live"} else ""
        else:
            return None
        return video_id if re.fullmatch(r"[A-Za-z0-9_-]{6,20}", video_id or "") else None
    except Exception:
        return None


def youtube_markdown(url: str, title: str = "YouTube 영상") -> str:
    video_id = youtube_video_id(url)
    if not video_id:
        return f"[▶ {title}]({url})\n\n"
    thumbnail = f"https://img.youtube.com/vi/{video_id}/hqdefault.jpg"
    return f"[![{title}]({thumbnail})]({url})\n\n"


# =======================================================
# [목차 생성]
# =======================================================

def collect_headings(blocks: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """본문의 heading_1~6을 문서 순서대로 찾아 사용자 지정 앵커와 함께 반환합니다."""
    headings: List[Dict[str, Any]] = []
    for block in blocks:
        block_type = block.get("type")
        if block_type in {"heading_1", "heading_2", "heading_3", "heading_4", "heading_5", "heading_6"}:
            content = plain_text(get_block_rich_text(block)).strip()
            if content:
                headings.append({
                    "id": block.get("id"),
                    "level": int(block_type[-1]),
                    "title": content,
                    "anchor": heading_anchor_name(block),
                })

        headings.extend(collect_headings(block.get("_children", []) or []))

    return headings


def build_table_of_contents(headings: List[Dict[str, Any]]) -> str:
    """Notion의 table_of_contents 블록 위치에 클릭 가능한 GitHub 목차를 만듭니다.

    실제 Notion 목차 블록이 존재할 때만 호출합니다. 각 링크의 fragment는
    각 제목 앞에 삽입하는 고유 HTML anchor를 가리킵니다.
    GitHub의 자동 slug 계산 방식에 의존하지 않으므로 한글/이모지/중복 제목에도 안전합니다.
    """
    if not headings:
        return ""

    min_level = min(item["level"] for item in headings)
    lines: List[str] = []
    for item in headings:
        # Python-Markdown needs four leading spaces per nested list level.
        # Two spaces can be parsed as a sibling list, flattening H1/H2/H3/H4 in the HTML.
        indent = "    " * max(0, int(item["level"]) - min_level)
        # Escape Markdown link-label brackets without changing visible title text.
        label = str(item["title"]).replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")
        lines.append(f"{indent}- [{label}](#{item['anchor']})")
    return "\n".join(lines) + "\n\n"


def contains_table_of_contents(blocks: Iterable[Dict[str, Any]]) -> bool:
    """페이지 어디에든 Notion 목차 블록이 직접 삽입되어 있는지 확인합니다."""
    for block in blocks:
        if block.get("type") == "table_of_contents":
            return True
        if contains_table_of_contents(block.get("_children", []) or []):
            return True
    return False


# =======================================================
# [Notion 블록 -> Markdown 변환]
# =======================================================

def fenced_code(language: str, content: str) -> str:
    longest = max((len(m.group(0)) for m in re.finditer(r"`+", content)), default=2)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{language or 'text'}\n{content}\n{fence}\n\n"


def get_caption(media_data: Dict[str, Any]) -> str:
    return plain_text(media_data.get("caption", [])).strip()


def github_raw_url_for_asset(asset_dir: Path, local_markdown_path: str) -> Optional[str]:
    """저장소 내부 이미지 경로를 raw.githubusercontent.com 주소로 변환합니다.

    GitHub Markdown Preview에서 이미지 자체는 정상 표시되지만, 이미지를 클릭하면
    GitHub의 blob 페이지에서 미리보기가 깨지는 경우가 있습니다. 이때 이미지 클릭
    목적지를 raw URL로 지정하면 파일 뷰어를 거치지 않고 이미지 바이너리를 바로 엽니다.
    """
    if not GITHUB_RAW_BASE_URL or not local_markdown_path:
        return None

    parsed_path = unquote(urlparse(local_markdown_path).path)
    filename = Path(parsed_path).name
    if not filename:
        return None

    repo_relative_path = (asset_dir / filename).as_posix().lstrip("./")
    encoded_path = quote(repo_relative_path, safe="/-._~")
    return f"{GITHUB_RAW_BASE_URL}/{encoded_path}"


def nearest_heading_label(heading_stack: List[Tuple[int, str]], fallback: str = "") -> str:
    """가장 가까운(가장 낮은 레벨의) 유효한 제목을 미디어 파일명으로 사용합니다.

    heading_stack은 (레벨, 제목)을 H1 -> H6 순서로 보관합니다.
    현재 레벨의 제목이 비어 있으면 상위 레벨의 마지막 유효 제목으로 돌아갑니다.
    """
    for _level, heading_title in reversed(heading_stack):
        normalized = str(heading_title or "").strip()
        if normalized:
            return normalized
    return str(fallback or "").strip() or "image"


def render_file_block(
    block: Dict[str, Any],
    block_type: str,
    asset_dir: Path,
    asset_index: int = 0,
    context_label: str = "",
) -> str:
    data = block.get(block_type, {}) or {}
    url, source_type = get_media_source(data)
    caption = get_caption(data)
    original_name = str(data.get("name") or "").strip()

    # 이미지 파일명은 현재 위치에서 가장 가까운(가장 낮은 레벨의) Heading을 우선합니다.
    # Heading이 비어 있거나 아직 등장하지 않았다면 상위 Heading 또는 페이지 제목을 사용합니다.
    # 단, alt text에는 아래에서 Notion 캡션을 계속 우선 적용합니다.
    if block_type == "image" and context_label:
        # 이미지 파일명은 Notion 캡션/업로드 파일명보다 Heading 문맥을 우선합니다.
        # 이는 사용자가 요청한 "가장 낮은 Heading → 상위 Heading → 페이지 제목" 규칙입니다.
        title = context_label
    elif caption:
        title = caption
    elif original_name and not is_generic_asset_name(original_name):
        title = original_name
    elif context_label:
        title = context_label
    else:
        title = "이미지" if block_type == "image" else f"{block_type.upper()} 파일"

    if block_type == "image":
        log(
            f">> [MEDIA-NAME] block={str(block.get('id', ''))[:8]} "
            f"heading='{context_label or '(없음)'}' original='{original_name or '(없음)'}' "
            f"=> filename_label='{title}'"
        )

    local_path = None
    # Notion 파일 URL(file)뿐 아니라 외부 이미지 URL(external)도 로컬로 내려받습니다.
    # 특히 image 블록의 PNG/JPG/GIF/WEBP는 가능하면 문서별 _assets 폴더에 보관합니다.
    downloadable_types = {"image", "file", "pdf", "audio", "video"}
    if url and source_type in {"file", "external"} and block_type in downloadable_types:
        local_path = download_notion_file(
            url,
            block.get("id", ""),
            asset_dir,
            title,
            asset_index=asset_index,
            asset_kind=block_type,
        )
        if block_type == "image" and local_path == SUPPRESSED_PUBLIC_ASSET:
            log(">> [PRIVACY] A blocked or unverified image block was omitted from the public Markdown export.")
            return ""
        if block_type == "image" and local_path:
            log(f">> [MEDIA-NAME] saved='{Path(unquote(urlparse(local_path).path)).name}'")

    if local_path == SUPPRESSED_PUBLIC_ASSET:
        return ""
    target = local_path or url
    if not target:
        return f"> [파일을 가져오지 못했습니다: {title}]\n\n"

    if block_type == "image":
        # Render images at the full article width. The former Markdown syntax inherited
        # the site's narrower generic image rule, leaving banners misaligned with callouts.
        alt_text = html.escape(caption or title, quote=True)
        safe_src = safe_html_url(target)
        if not safe_src:
            return f"<p>[이미지를 불러오지 못했습니다: {html.escape(title)}]</p>\n\n"

        # Preserve the existing click-through behavior (raw URL for locally saved assets).
        click_url = github_raw_url_for_asset(asset_dir, local_path) if local_path else url
        safe_click = safe_html_url(click_url) or safe_src
        return (
            '<p class="notion-image" style="box-sizing:border-box;width:100%;max-width:100%;margin:.75rem 0;">'
            f'<a href="{safe_click}"><img src="{safe_src}" alt="{alt_text}" '
            'style="display:block;width:100%;max-width:100%;height:auto;border-radius:8px;"></a>'
            '</p>\n\n'
        )

    label = "PDF 문서 열기" if block_type == "pdf" else title
    if block_type == "video" and url and youtube_video_id(url):
        return youtube_markdown(url, title)
    return f"[📎 {label}]({target})\n\n"


def render_table(block: Dict[str, Any]) -> str:
    rows = block.get("_children", [])
    if not rows:
        return ""

    table_options = block.get("table", {}) or {}
    has_column_header = bool(table_options.get("has_column_header"))
    parsed_rows: List[List[str]] = []

    for row in rows:
        if row.get("type") != "table_row":
            continue
        cells = row.get("table_row", {}).get("cells", [])
        parsed_rows.append([
            rich_text_to_markdown(cell).replace("|", "\\|").replace("\n", "<br>")
            for cell in cells
        ])

    if not parsed_rows:
        return ""

    column_count = max(len(row) for row in parsed_rows)
    parsed_rows = [row + [""] * (column_count - len(row)) for row in parsed_rows]
    output = ["| " + " | ".join(parsed_rows[0]) + " |"]

    if has_column_header:
        output.append("| " + " | ".join(["---"] * column_count) + " |")
        data_rows = parsed_rows[1:]
    else:
        # GitHub Markdown 표는 헤더 행이 필요하므로 첫 행을 헤더로 사용합니다.
        output.append("| " + " | ".join(["---"] * column_count) + " |")
        data_rows = parsed_rows[1:]

    for row in data_rows:
        output.append("| " + " | ".join(row) + " |")

    return "\n".join(output) + "\n\n"


# =======================================================
# [Notion Callout / Quote -> HTML 변환]
# =======================================================


def safe_html_url(url: str) -> str:
    """HTML href/src에 사용할 URL을 제한하고 속성 이스케이프를 적용합니다."""
    value = str(url or "").strip()
    if not value:
        return ""
    parsed = urlparse(value)
    if parsed.scheme and parsed.scheme.lower() not in {"http", "https", "mailto"}:
        return ""
    return html.escape(value, quote=True)


def rich_text_to_html(
    rich_text_list: Optional[List[Dict[str, Any]]],
    default_color: Optional[str] = None,
) -> str:
    """Render Notion rich_text as safe HTML with continuous background highlights."""
    output: List[str] = []

    def render_item(item: Dict[str, Any], grouped_background: bool = False) -> str:
        text_data = item.get("text") if isinstance(item.get("text"), dict) else {}
        raw_text = item.get("plain_text")
        if raw_text is None:
            raw_text = text_data.get("content", "")
        if raw_text is None:
            equation_data = item.get("equation")
            raw_text = equation_data.get("expression", "") if isinstance(equation_data, dict) else ""
        value = html.escape(str(raw_text or ""), quote=False).replace("\n", "<br>\n")
        if not value:
            return ""

        annotations = item.get("annotations", {}) or {}
        if annotations.get("code"):
            value = f"<code>{value}</code>"
        else:
            if annotations.get("bold"):
                value = f"<strong>{value}</strong>"
            if annotations.get("italic"):
                value = f"<em>{value}</em>"
            if annotations.get("strikethrough"):
                value = f"<del>{value}</del>"
            if annotations.get("underline"):
                value = f"<u>{value}</u>"

        effective_token = rich_text_color_token(annotations, default_color)
        color_style = "" if grouped_background else rich_text_color_style(annotations, default_color)
        if color_style:
            value = f'<span style="{color_style}">{value}</span>'

        link_data = text_data.get("link") if isinstance(text_data.get("link"), dict) else {}
        href = safe_html_url(item.get("href") or link_data.get("url") or "")
        if href:
            value = f'<a href="{href}">{value}</a>'
        return value

    for background_token, group in iter_rich_text_groups(rich_text_list, default_color):
        if background_token:
            inner = "".join(render_item(item, grouped_background=True) for item in group)
            if inner:
                shared_style = notion_color_style(background_token)
                output.append(f'<span class="notion-inline-highlight" style="{shared_style}">{inner}</span>')
        else:
            output.append(render_item(group[0]))

    return "".join(output)


def render_table_html(block: Dict[str, Any]) -> str:
    """HTML 컨테이너 안에서도 표가 사라지지 않도록 Notion 표를 HTML로 출력합니다."""
    rows = (block.get("_children", []) or [])
    if not rows:
        return ""

    table_options = block.get("table", {}) or {}
    has_column_header = bool(table_options.get("has_column_header"))
    rendered_rows: List[str] = []
    for row_index, row in enumerate(rows):
        if row.get("type") != "table_row":
            continue
        cells = (row.get("table_row", {}) or {}).get("cells", [])
        cell_tag = "th" if has_column_header and row_index == 0 else "td"
        rendered_cells = "".join(
            f'<{cell_tag} style="border:1px solid rgba(127,127,127,.35);padding:.5rem .65rem;text-align:left;vertical-align:top;">'
            f'{rich_text_to_html(cell)}</{cell_tag}>'
            for cell in cells
        )
        rendered_rows.append(f"<tr>{rendered_cells}</tr>")

    if not rendered_rows:
        return ""
    return (
        '<div style="max-width:100%;overflow-x:auto;margin:.75rem 0;">'
        '<table style="width:100%;border-collapse:collapse;">'
        + "".join(rendered_rows)
        + "</table></div>\n"
    )


def render_media_block_html(
    block: Dict[str, Any],
    block_type: str,
    asset_dir: Path,
    asset_counter: List[int],
) -> str:
    """HTML 블록 내부의 이미지/파일도 유지합니다."""
    data = block.get(block_type, {}) or {}
    url, source_type = get_media_source(data)
    caption = get_caption(data)
    original_name = str(data.get("name") or "").strip()
    title = caption or original_name or ("이미지" if block_type == "image" else f"{block_type.upper()} 파일")

    local_path = None
    if url and source_type in {"file", "external"} and block_type in {"image", "file", "pdf", "audio", "video"}:
        asset_counter[0] += 1
        local_path = download_notion_file(
            url, block.get("id", ""), asset_dir, title,
            asset_index=asset_counter[0], asset_kind=block_type,
        )

    if local_path == SUPPRESSED_PUBLIC_ASSET:
        return ""
    target = local_path or url
    safe_target = safe_html_url(target)
    if not safe_target:
        return f'<p>[파일을 가져오지 못했습니다: {html.escape(title)}]</p>\n'

    if block_type == "image":
        alt = html.escape(caption or title, quote=True)
        click_url = github_raw_url_for_asset(asset_dir, local_path) if local_path else url
        safe_click = safe_html_url(click_url) or safe_target
        return (
            '<p class="notion-image" style="box-sizing:border-box;width:100%;max-width:100%;margin:.75rem 0;">'
            f'<a href="{safe_click}"><img src="{safe_target}" alt="{alt}" '
            'style="display:block;width:100%;max-width:100%;height:auto;border-radius:8px;"></a>'
            '</p>\n'
        )

    if block_type == "video" and url and youtube_video_id(url):
        video_id = youtube_video_id(url)
        thumbnail = safe_html_url(f"https://img.youtube.com/vi/{video_id}/hqdefault.jpg")
        return (
            f'<p><a href="{safe_target}">'
            f'<img src="{thumbnail}" alt="{html.escape(title, quote=True)}" '
            'style="display:block;max-width:100%;height:auto;border-radius:8px;">'
            f'{html.escape(title)}</a></p>\n'
        )

    label = "PDF 문서 열기" if block_type == "pdf" else title
    return f'<p><a href="{safe_target}">📎 {html.escape(label)}</a></p>\n'



def render_callout_icon_html(
    icon_data: Any,
    block: Dict[str, Any],
    asset_dir: Path,
    asset_counter: List[int],
) -> str:
    """Render the selected Notion callout icon across legacy and current API shapes.

    Notion can return an emoji, a native named icon, a custom emoji, or an
    uploaded/external image. Missing/unknown values are deliberately omitted;
    they are never replaced with a misleading default lightbulb.
    """
    # Some callers/test fixtures may wrap the callout object one level deeper.
    if not icon_data and isinstance(block, dict):
        icon_data = block.get("icon")
        if not icon_data and isinstance(block.get("callout"), dict):
            icon_data = block["callout"].get("icon")

    if isinstance(icon_data, str):
        value = icon_data.strip()
        if value:
            return html.escape(value, quote=False)
        return ""
    if not isinstance(icon_data, dict):
        log(f">> [CALLOUT ICON] {block.get('id', 'unknown')}: missing icon data; no fallback icon inserted")
        return ""

    # Current Notion responses use {type: 'emoji', emoji: '📌'} or
    # {type: 'icon', name: 'pin', color: '...'}; tolerate wrapped variants too.
    icon_type = str(icon_data.get("type") or icon_data.get("object") or "").strip().lower()
    emoji = icon_data.get("emoji")
    if isinstance(emoji, dict):
        emoji = emoji.get("emoji") or emoji.get("value") or emoji.get("name")
    if isinstance(emoji, str) and emoji.strip():
        result = html.escape(emoji.strip(), quote=False)
        log(f">> [CALLOUT ICON] {block.get('id', 'unknown')}: emoji={emoji.strip()} rendered")
        return result

    # Some serialized payloads wrap the selected icon data inside an "icon" key.
    nested_icon = icon_data.get("icon")
    if isinstance(nested_icon, dict) and not icon_data.get("name"):
        nested_type = str(nested_icon.get("type") or "").strip().lower()
        nested_emoji = nested_icon.get("emoji")
        if isinstance(nested_emoji, str) and nested_emoji.strip():
            log(f">> [CALLOUT ICON] {block.get('id', 'unknown')}: nested emoji={nested_emoji.strip()} rendered")
            return html.escape(nested_emoji.strip(), quote=False)
        if nested_type:
            icon_data = nested_icon
            icon_type = nested_type

    if icon_type in {"icon", "native_icon", "built_in_icon", "builtin_icon"}:
        name_value = icon_data.get("name") or icon_data.get("icon_name")
        if not name_value and isinstance(icon_data.get("icon"), dict):
            name_value = icon_data["icon"].get("name")
        name = str(name_value or "").strip().lower()
        normalized = re.sub(r"[^a-z0-9]+", "", name)

        # Keep common Notion native icons recognizable as their familiar symbols.
        icon_aliases = {
            "pin": "📌", "pushpin": "📌", "pinfilled": "📌", "pinned": "📌",
            "lightbulb": "💡", "bulb": "💡", "idea": "💡",
            "warning": "⚠️", "alert": "⚠️", "alerttriangle": "⚠️",
            "check": "✅", "checkmark": "✅", "checkcircle": "✅",
            "star": "⭐", "rocket": "🚀", "robot": "🤖",
            "info": "ℹ️", "infocircle": "ℹ️", "question": "❔",
            "book": "📚", "bookopen": "📖", "calendar": "📅",
            "target": "🎯", "mail": "✉️", "globe": "🌐",
            "sparkles": "✨", "flame": "🔥", "heart": "❤️",
        }
        rendered = icon_aliases.get(normalized)
        if rendered:
            log(f">> [CALLOUT ICON] {block.get('id', 'unknown')}: native icon name='{name}' mapped to {rendered}")
            return rendered
        log(f">> [CALLOUT ICON] {block.get('id', 'unknown')}: unsupported native icon '{name}'; no fallback inserted")
        return ""

    # Custom emoji and uploaded/external icons are rendered as images.
    image_data: Dict[str, Any] = {}
    if icon_type in {"custom_emoji", "customemoji"}:
        image_data = icon_data.get("custom_emoji", {}) or icon_data.get("customEmoji", {}) or {}
    elif icon_type == "external":
        image_data = icon_data.get("external", {}) or icon_data
    elif icon_type in {"file", "file_upload", "fileupload"}:
        image_data = icon_data.get("file", {}) or icon_data.get("file_upload", {}) or icon_data.get("fileUpload", {}) or {}

    if not isinstance(image_data, dict):
        log(f">> [CALLOUT ICON] {block.get('id', 'unknown')}: unsupported icon payload type '{icon_type}'")
        return ""

    image_url = str(image_data.get("url") or image_data.get("file_url") or "").strip()
    if not image_url:
        # Workspace custom emoji records may have a recognizable name even if
        # a URL is omitted in a cached/partial response.
        custom_name = str(image_data.get("name") or "").strip().lower()
        normalized_name = re.sub(r"[^a-z0-9]+", "", custom_name)
        if normalized_name in {"pushpin", "pin", "roundpushpin"}:
            log(f">> [CALLOUT ICON] {block.get('id', 'unknown')}: custom emoji name mapped to pin")
            return "📌"
        log(f">> [CALLOUT ICON] {block.get('id', 'unknown')}: image icon URL missing; no fallback inserted")
        return ""

    target = image_url
    if icon_type in {"file", "file_upload", "fileupload"}:
        asset_counter[0] += 1
        local_path = download_notion_file(
            image_url,
            str(block.get("id") or "callout-icon"),
            asset_dir,
            preferred_name="callout-icon",
            asset_index=asset_counter[0],
            asset_kind="image",
        )
        if local_path == SUPPRESSED_PUBLIC_ASSET:
            log(f">> [PRIVACY] Omitted blocked or unverified callout image from block {str(block.get('id') or 'unknown')[:8]}.")
            return ""
        if local_path:
            target = local_path

    safe_src = safe_html_url(target)
    if not safe_src:
        log(f">> [CALLOUT ICON] {block.get('id', 'unknown')}: icon URL rejected; no fallback inserted")
        return ""
    log(f">> [CALLOUT ICON] {block.get('id', 'unknown')}: {icon_type or 'image'} rendered as image")
    return (
        f'<img class="notion-callout-icon-image" src="{safe_src}" '
        'alt="" aria-hidden="true">'
    )


def render_blocks_as_html(
    blocks: Iterable[Dict[str, Any]],
    asset_dir: Path,
    asset_counter: Optional[List[int]] = None,
    depth: int = 0,
) -> str:
    """Render nested Notion blocks to HTML without losing spacing, colors or structure."""
    if depth > MAX_BLOCK_DEPTH:
        return '<p><em>중첩 블록 깊이 제한으로 일부 내용을 생략했습니다.</em></p>\n'
    if asset_counter is None:
        asset_counter = [0]

    items = list(blocks or [])
    output: List[str] = []
    index = 0
    while index < len(items):
        block = items[index]
        block_type = block.get("type", "")
        data = block.get(block_type, {}) or {}
        rich = data.get("rich_text", []) or []
        block_color = data.get("color")
        # Callout.color styles the outer Notion callout container. It is not an
        # inline rich-text highlight. Passing it as a fallback made every uncolored
        # title run appear highlighted on the GitHub page. Per-run annotations
        # (for example yellow_background) are still preserved by rich_text_to_html.
        inline_default_color = None if block_type == "callout" else block_color
        content = rich_text_to_html(rich, default_color=inline_default_color)
        children = block.get("_children", []) or []

        # Group adjacent list items while retaining nested children inside each item.
        if block_type in {"bulleted_list_item", "numbered_list_item"}:
            tag = "ul" if block_type == "bulleted_list_item" else "ol"
            list_items: List[str] = []
            while index < len(items) and items[index].get("type") == block_type:
                list_block = items[index]
                list_data = list_block.get(block_type, {}) or {}
                list_content = rich_text_to_html(
                    list_data.get("rich_text", []) or [], default_color=list_data.get("color")
                )
                nested = render_blocks_as_html(
                    list_block.get("_children", []) or [], asset_dir, asset_counter, depth + 1
                )
                list_items.append(
                    f'<li style="margin:.30rem 0;line-height:1.5;">{list_content}{nested}</li>'
                )
                index += 1
            output.append(
                f'<{tag} style="list-style-position:outside;margin:.5rem 0 .75rem;'
                'padding-left:1.5rem;">' + "".join(list_items) + f"</{tag}>\n"
            )
            continue

        if block_type == "paragraph":
            if content.strip():
                output.append(f'<p style="margin:.35rem 0 .75rem;line-height:1.55;">{content}</p>\n')
            else:
                # An empty Notion paragraph is a deliberate visual spacer, not disposable content.
                output.append(
                    '<div class="notion-spacer" aria-hidden="true" '
                    'style="display:block;width:100%;height:1.5rem;min-height:1.5rem;"></div>\n'
                )
            if children:
                output.append(render_blocks_as_html(children, asset_dir, asset_counter, depth + 1))
        elif block_type in {"heading_1", "heading_2", "heading_3", "heading_4", "heading_5", "heading_6"}:
            level = int(block_type[-1])
            output.append(f'<h{level} style="margin:1rem 0 .55rem;line-height:1.4;">{content}</h{level}>\n')
            if children:
                output.append(render_blocks_as_html(children, asset_dir, asset_counter, depth + 1))
        elif block_type == "to_do":
            checked = bool(data.get("checked"))
            mark = "☑" if checked else "☐"
            nested = render_blocks_as_html(children, asset_dir, asset_counter, depth + 1)
            output.append(f'<div style="margin:.35rem 0;line-height:1.5;">{mark} {content}{nested}</div>\n')
        elif block_type == "toggle":
            summary = content or "자세히 보기"
            nested = render_blocks_as_html(children, asset_dir, asset_counter, depth + 1)
            output.append(f'<details style="margin:.5rem 0;"><summary>{summary}</summary>{nested}</details>\n')
        elif block_type == "quote":
            nested = render_blocks_as_html(children, asset_dir, asset_counter, depth + 1)
            output.append(
                '<blockquote class="notion-quote" style="box-sizing:border-box;width:100%;max-width:100%;'
                'margin:1rem 0 1.25rem;padding:.35rem 0 .35rem 1rem;'
                'border-left:3px solid rgba(220,220,220,.72);color:inherit;">'
                f'{f"<p style=\"margin:.25rem 0 .5rem;\">{content}</p>" if content else ""}{nested}</blockquote>\n'
            )
        elif block_type == "callout":
            icon_data = data.get("icon")
            if icon_data is None:
                icon_data = block.get("icon")
            icon_html = render_callout_icon_html(
                icon_data, block, asset_dir, asset_counter
            )
            # Keep title and child blocks together; show the Notion icon without a badge.
            nested = render_blocks_as_html(children, asset_dir, asset_counter, depth + 1)
            body = f'{content}{nested}'
            icon_column = (
                f'<span class="notion-callout-icon" aria-hidden="true">{icon_html}</span>'
                if icon_html else ""
            )
            output.append(
                '<div class="notion-callout" style="box-sizing:border-box;display:block;'
                'width:100%;max-width:100%;margin:1.1rem 0;padding:1rem 1.25rem;'
                'background:rgba(255,255,255,.075);border:1px solid rgba(255,255,255,.12);'
                'border-left:4px solid #76b900;border-radius:10px;color:inherit;line-height:1.55;">'
                '<div class="notion-callout-layout" style="display:flex;align-items:flex-start;'
                'gap:.65rem;width:100%;min-width:0;">'
                f'{icon_column}'
                f'<div class="notion-callout-content" style="box-sizing:border-box;flex:1 1 auto;'
                f'min-width:0;width:100%;">{body}</div>'
                '</div></div>\n'
            )
        elif block_type == "code":
            language = normalize_github_language(data.get("language", "text"))
            code_content = html.escape(plain_text(data.get("rich_text", [])))
            output.append(
                f'<pre style="overflow-x:auto;"><code class="language-{html.escape(language, quote=True)}">'
                f'{code_content}</code></pre>\n'
            )
        elif block_type == "table":
            output.append(render_table_html(block))
        elif block_type in {"image", "file", "pdf", "audio", "video"}:
            output.append(render_media_block_html(block, block_type, asset_dir, asset_counter))
        elif block_type in {"embed", "bookmark", "link_preview"}:
            url = data.get("url", "")
            safe_url = safe_html_url(url)
            label = get_caption(data) or ("외부 콘텐츠" if block_type == "embed" else url or "링크")
            if safe_url:
                output.append(f'<p><a href="{safe_url}">🔗 {html.escape(str(label))}</a></p>\n')
        elif block_type == "equation":
            expression = html.escape(str(data.get("expression", "")))
            if expression:
                output.append(f'<p>\\({expression}\\)</p>\n')
        elif block_type == "divider":
            output.append("<hr>\n")
        elif block_type in {"column_list", "column", "synced_block", "template"}:
            if children:
                output.append(render_blocks_as_html(children, asset_dir, asset_counter, depth + 1))
            elif content:
                output.append(f'<p>{content}</p>\n')
        elif block_type == "child_page":
            child_title = data.get("title", "하위 페이지")
            page_url = f"https://www.notion.so/{str(block.get('id', '')).replace('-', '')}"
            output.append(f'<p><a href="{safe_html_url(page_url)}">📄 {html.escape(str(child_title))}</a></p>\n')
        elif block_type == "link_to_page":
            page_ref = data.get("page_id") or data.get("database_id") or ""
            if page_ref:
                page_url = f"https://www.notion.so/{str(page_ref).replace('-', '')}"
                output.append(f'<p><a href="{safe_html_url(page_url)}">Notion 페이지 열기</a></p>\n')
        else:
            if content:
                output.append(f'<p>{content}</p>\n')
            if children:
                output.append(render_blocks_as_html(children, asset_dir, asset_counter, depth + 1))

        index += 1

    return "".join(output)


def render_blocks(
    blocks: Iterable[Dict[str, Any]],
    asset_dir: Path,
    indent: int = 0,
    toc_markdown: str = "",
    asset_counter: Optional[List[int]] = None,
    asset_context: Optional[List[str]] = None,
    heading_stack: Optional[List[Tuple[int, str]]] = None,
) -> str:
    # asset_counter is shared across nested blocks; heading_stack is copied for child scopes.
    if asset_counter is None:
        asset_counter = [0]
    if asset_context is None:
        asset_context = [""]
    if heading_stack is None:
        heading_stack = []
    output: List[str] = []
    indent_text = " " * indent
    list_block_types = {"bulleted_list_item", "numbered_list_item", "to_do"}
    previous_was_list = False

    for block in blocks:
        block_type = block.get("type", "")
        # Notion may return structural blocks that do not render as standalone content.
        if block_type in {"breadcrumb", "table_row"}:
            continue

        is_list_block = block_type in list_block_types
        # A Markdown list must be separated from the following paragraph, heading,
        # table, quote, etc. by a blank line. Without it GitHub may treat that next
        # block as part of the final list item (which caused the section 8 text to
        # appear on the same line as the previous bullet in Preview).
        if previous_was_list and not is_list_block:
            output.append("\n")

        data = block.get(block_type, {}) or {}
        rich = data.get("rich_text", []) or []
        # 제목은 #~###### 자체로 시각적 강조가 적용되므로,
        # Notion의 굵게 서식까지 **로 중복 변환하지 않습니다.
        is_heading = block_type in {"heading_1", "heading_2", "heading_3", "heading_4", "heading_5", "heading_6"}
        # A callout's color belongs to its panel, not to its uncolored rich-text runs.
        # Explicit per-run Notion annotations remain intact.
        inline_default_color = None if block_type == "callout" else data.get("color")
        content = rich_text_to_markdown(
            rich, preserve_bold=not is_heading, default_color=inline_default_color
        )
        children = block.get("_children", []) or []

        if block_type == "paragraph":
            if content.strip():
                output.append(f"{indent_text}{content}\n\n")
            else:
                output.append('<div class="notion-spacer" aria-hidden="true" style="height:1.5rem;min-height:1.5rem;"></div>\n\n')
            if children:
                output.append(render_blocks(children, asset_dir, indent, toc_markdown, asset_counter, [asset_context[0]], list(heading_stack)))

        elif block_type in {"heading_1", "heading_2", "heading_3", "heading_4", "heading_5", "heading_6"}:
            level = int(block_type[-1])
            plain_heading = plain_text(rich).strip()

            # 새 제목이 시작되면 같은 레벨 및 더 낮은(숫자가 큰) 하위 제목을 제거합니다.
            # 예: H1 > H2 > H3 다음에 새 H2가 오면 이전 H3는 더 이상 현재 문맥이 아닙니다.
            while heading_stack and heading_stack[-1][0] >= level:
                heading_stack.pop()
            if plain_heading:
                heading_stack.append((level, plain_heading))
                asset_context[0] = plain_heading

            # Notion 목차 블록이 있는 문서에서는 제목 바로 앞에 고유한 HTML anchor를
            # 직접 삽입합니다. 링크가 GitHub의 자동 slug 규칙에 의존하지 않게 합니다.
            if toc_markdown:
                anchor = heading_anchor_name(block)
                output.append(f'<a name="{anchor}"></a>\n\n')
            output.append(f"{indent_text}{'#' * level} {content}\n\n")
            if children:
                output.append(render_blocks(children, asset_dir, indent, toc_markdown, asset_counter, [asset_context[0]], list(heading_stack)))

        elif block_type == "bulleted_list_item":
            output.append(f"{indent_text}- {content}\n")
            if children:
                # Python-Markdown (used by the static SEO page builder) expects
                # four spaces for each nested list level. Two spaces can be parsed
                # as a separate top-level list, making Notion bullets look flat.
                output.append(render_blocks(children, asset_dir, indent + 4, toc_markdown, asset_counter, [asset_context[0]], list(heading_stack)))

        elif block_type == "numbered_list_item":
            output.append(f"{indent_text}1. {content}\n")
            if children:
                output.append(render_blocks(children, asset_dir, indent + 4, toc_markdown, asset_counter, [asset_context[0]], list(heading_stack)))

        elif block_type == "to_do":
            checked = "x" if data.get("checked") else " "
            output.append(f"{indent_text}- [{checked}] {content}\n")
            if children:
                output.append(render_blocks(children, asset_dir, indent + 4, toc_markdown, asset_counter, [asset_context[0]], list(heading_stack)))

        elif block_type == "toggle":
            output.append(f"{indent_text}<details>\n{indent_text}<summary>{content or '자세히 보기'}</summary>\n\n")
            if children:
                output.append(render_blocks(children, asset_dir, indent, toc_markdown, asset_counter, [asset_context[0]], list(heading_stack)))
            output.append(f"{indent_text}</details>\n\n")

        elif block_type in {"quote", "callout"}:
            # 이 두 블록은 일반 Markdown 인용문으로 평탄화하지 않습니다.
            # HTML wrapper 안에 하위 블록도 HTML로 출력하여 박스/인용 구조를 유지합니다.
            output.append(render_blocks_as_html([block], asset_dir, asset_counter) + "\n")

        elif block_type == "code":
            # GitHub applies syntax highlighting based on this language identifier.
            language = normalize_github_language(data.get("language", "text"))
            code_content = plain_text(data.get("rich_text", []))
            output.append(fenced_code(language, code_content))

        elif block_type == "image":
            asset_counter[0] += 1
            output.append(render_file_block(
                block, "image", asset_dir, asset_counter[0],
                context_label=nearest_heading_label(heading_stack, asset_context[0])
            ))

        elif block_type in {"file", "pdf", "audio", "video"}:
            asset_counter[0] += 1
            output.append(render_file_block(
                block, block_type, asset_dir, asset_counter[0],
                context_label=nearest_heading_label(heading_stack, asset_context[0])
            ))

        elif block_type == "embed":
            url = data.get("url", "")
            title = get_caption(data) or "외부 콘텐츠"
            if url and youtube_video_id(url):
                output.append(youtube_markdown(url, title))
            elif url:
                output.append(f"[🔗 {title}]({url})\n\n")

        elif block_type == "bookmark":
            url = data.get("url", "")
            caption = get_caption(data)
            title = caption or url or "북마크"
            if url and youtube_video_id(url):
                output.append(youtube_markdown(url, title))
            elif url:
                output.append(f"[🔗 {title}]({url})\n\n")

        elif block_type == "link_preview":
            url = data.get("url", "")
            if url:
                if youtube_video_id(url):
                    output.append(youtube_markdown(url))
                else:
                    output.append(f"[🔗 {url}]({url})\n\n")

        elif block_type == "table":
            output.append(render_table(block))

        elif block_type in {"column_list", "column", "synced_block"}:
            if children:
                output.append(render_blocks(children, asset_dir, indent, toc_markdown, asset_counter, [asset_context[0]], list(heading_stack)))
                if block_type in {"column", "column_list"}:
                    output.append("\n")

        elif block_type == "equation":
            expression = data.get("expression", "")
            if expression:
                output.append(f"$$\n{expression}\n$$\n\n")

        elif block_type == "child_page":
            child_title = data.get("title", "하위 페이지")
            child_url = f"https://www.notion.so/{block.get('id', '').replace('-', '')}"
            output.append(f"[📄 {child_title}]({child_url})\n\n")
            if children:
                output.append(render_blocks(children, asset_dir, indent, toc_markdown, asset_counter, [asset_context[0]], list(heading_stack)))

        elif block_type == "child_database":
            db_title = data.get("title", "하위 데이터베이스")
            output.append(f"> 📚 하위 데이터베이스: **{db_title}**\n\n")

        elif block_type == "link_to_page":
            page_ref = data.get("page_id") or data.get("database_id") or ""
            page_url = f"https://www.notion.so/{page_ref.replace('-', '')}" if page_ref else ""
            if page_url:
                output.append(f"[Notion 페이지 열기]({page_url})\n\n")

        elif block_type == "divider":
            output.append("---\n\n")

        elif block_type == "table_of_contents":
            # Notion에 목차 블록을 직접 삽입한 경우에만 이 위치에 목차를 표시합니다.
            if toc_markdown:
                output.append(toc_markdown)

        elif block_type in {"breadcrumb", "table_row"}:
            continue

        elif block_type == "template":
            if content:
                output.append(f"{indent_text}{content}\n\n")
            if children:
                output.append(render_blocks(children, asset_dir, indent, toc_markdown, asset_counter, [asset_context[0]], list(heading_stack)))

        else:
            # 알 수 없는 블록이라도 완전히 조용히 버리지 않고 유형을 기록합니다.
            output.append(f"<!-- Notion block type not yet converted: {block_type or 'unknown'} -->\n\n")
            if children:
                output.append(render_blocks(children, asset_dir, indent, toc_markdown, asset_counter, [asset_context[0]], list(heading_stack)))

        previous_was_list = is_list_block

    return "".join(output)


# =======================================================
# [Notion 페이지 저장]
# =======================================================

def cleanup_unused_assets(asset_dir: Path, markdown_content: str) -> None:
    """새 Markdown에서 더 이상 참조하지 않는 예전 자산 파일을 정리합니다.

    파일명 규칙 변경 전의 긴 해시 파일명이 저장소에 계속 남지 않도록 합니다.
    해당 폴더는 이 스크립트가 관리하는 페이지별 _assets 폴더입니다.
    """
    if not asset_dir.exists() or not asset_dir.is_dir():
        return

    for asset_path in asset_dir.iterdir():
        if not asset_path.is_file():
            continue
        # _assets/README.md는 폴더 미리보기 갤러리이므로 일반 미디어 정리 대상에서 제외합니다.
        if asset_path.name.lower() == "readme.md":
            continue
        relative = f"./{quote(asset_dir.name, safe='')}/{quote(asset_path.name, safe='')}"
        if relative not in markdown_content:
            try:
                asset_path.unlink()
                log(f">> [INFO] 사용하지 않는 이전 미디어 파일 정리: {asset_path.name}")
            except OSError as exc:
                log(f">> [WARN] 이전 미디어 파일 정리 실패 ({asset_path.name}): {exc}")

    try:
        if not any(asset_dir.iterdir()):
            asset_dir.rmdir()
    except OSError:
        pass


IMAGE_ASSET_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".svg"}


def natural_asset_sort_key(path: Path) -> Tuple[int, str]:
    """01_, 02_처럼 번호가 붙은 미디어 파일을 자연스러운 순서로 정렬합니다."""
    match = re.match(r"^(\d+)_", path.name)
    return (int(match.group(1)) if match else 10**9, path.name.casefold())


def write_asset_gallery(asset_dir: Path) -> int:
    """_assets 폴더에 GitHub에서 바로 보이는 이미지/GIF 갤러리 README를 생성합니다.

    GitHub 저장소의 폴더 목록은 파일 이름만 나열하므로, README.md를 함께 만들어
    폴더 화면 하단에 PNG/GIF 미리보기를 렌더링합니다. 각 썸네일 클릭은 Raw 이미지로 연결됩니다.
    """
    if not GENERATE_ASSET_GALLERY or not asset_dir.exists():
        return 0

    image_files = sorted(
        [p for p in asset_dir.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_ASSET_EXTENSIONS],
        key=natural_asset_sort_key,
    )
    gallery_path = asset_dir / "README.md"

    if not image_files:
        gallery_path.unlink(missing_ok=True)
        try:
            if not any(asset_dir.iterdir()):
                asset_dir.rmdir()
        except OSError:
            pass
        return 0

    lines = [
        "# 이미지 및 GIF 미리보기",
        "",
        "> 이 폴더에 저장된 이미지 파일의 자동 생성 갤러리입니다.",
        "> 원본 파일은 각 미리보기를 클릭해 열 수 있습니다.",
        "",
    ]

    for image_path in image_files:
        label = re.sub(r"^\d+_", "", image_path.stem).replace("-", " ").strip() or image_path.stem
        safe_label = label.replace("[", "\\[").replace("]", "\\]")
        relative_url = "./" + quote(image_path.name, safe="-._~")
        # GitHub Actions는 저장소 루트에서 실행되므로 상대 경로를 Raw URL에 사용합니다.
        # 절대 경로로 테스트하거나 실행하는 경우에도 저장소 루트 기준 경로를 우선 계산합니다.
        asset_full_path = asset_dir / image_path.name
        if asset_full_path.is_absolute():
            try:
                repo_relative = asset_full_path.resolve().relative_to(Path.cwd().resolve()).as_posix()
            except ValueError:
                repo_relative = image_path.name
        else:
            repo_relative = asset_full_path.as_posix().lstrip("./")
        raw_url = (
            f"{GITHUB_RAW_BASE_URL}/{quote(repo_relative, safe='/-._~')}"
            if GITHUB_RAW_BASE_URL else relative_url
        )
        lines.extend([
            f"## {safe_label}",
            "",
            f"[![{safe_label}]({relative_url})]({raw_url})",
            "",
            f"`{image_path.name}`",
            "",
        ])

    gallery_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    log(f">> [MEDIA] 이미지 갤러리 생성: {gallery_path.as_posix()} ({len(image_files)}개)")
    return len(image_files)


def save_as_markdown(page: Dict[str, Any], date_str: str) -> Tuple[str, Path]:
    date_str = str(date_str)[:10]
    title = get_title_from_page(page)
    page_id = page["id"]

    date_obj = datetime.strptime(date_str, "%Y-%m-%d")
    directory = SAVE_DIR_ROOT / date_obj.strftime("%Y") / date_obj.strftime("%m")
    directory.mkdir(parents=True, exist_ok=True)

    safe_title = sanitize_filename(title)
    filename = directory / f"{date_str}_{safe_title}.md"
    asset_dir = directory / f"{date_str}_{safe_title}{ASSET_FOLDER_SUFFIX}"

    log(f">> [INFO] Notion 블록 조회: {title}")
    blocks = load_block_tree(get_page_blocks(page_id))

    # 목차는 사용자가 Notion 페이지에 삽입한 경우에만 생성합니다.
    # GitHub에는 Notion의 동적 목차 위젯이 없으므로, 해당 블록 위치에
    # 같은 페이지의 제목들을 가리키는 Markdown 링크 목록을 렌더링합니다.
    toc_markdown = ""
    if contains_table_of_contents(blocks):
        headings = collect_headings(blocks)
        toc_markdown = build_table_of_contents(headings)
        log(f">> [INFO] Notion 목차 블록 감지: GitHub 링크 {len(headings)}개 생성")
        if not headings:
            log(">> [WARN] 목차 블록은 있지만 H1~H6 제목을 찾지 못했습니다.")
    else:
        log(">> [INFO] Notion 목차 블록이 없어 GitHub 목차를 추가하지 않습니다.")

    memo = get_page_memo(page)

    # Invisible metadata lets the deployment workflow and public blog identify
    # this Notion page even when its title/date changes and a new .md path is created.
    normalized_page_id = re.sub(r"[^0-9a-fA-F]", "", str(page_id)).lower()
    last_edited_time = str(page.get("last_edited_time") or "")
    markdown_content = (
        "<!-- notion-to-github-managed -->\n"
        f"<!-- notion-page-id: {normalized_page_id} -->\n"
        f"<!-- notion-last-edited-time: {last_edited_time} -->\n\n"
        f"# {title}\n\n"
    )
    # 메타정보를 인용문 안의 목록으로 표시합니다. 메모가 비어 있어도 항목은 유지합니다.
    markdown_content += f"> - **날짜 :** {date_str}\n"
    markdown_content += f"> - **내용 :** {memo}\n\n"
    markdown_content += "---\n\n"
    markdown_content += render_blocks(
        blocks,
        asset_dir,
        toc_markdown=toc_markdown,
        asset_context=[title],
        heading_stack=[],
    )

    # 반복 배포 시 오래된 파일이 남지 않도록 빈 자산 폴더는 만들지 않습니다.
    cleanup_unused_assets(asset_dir, markdown_content)
    gallery_count = write_asset_gallery(asset_dir)
    if gallery_count:
        log(f">> [INFO] 자산 폴더에 이미지 미리보기가 추가되었습니다: {gallery_count}개")
    filename.write_text(markdown_content.rstrip() + "\n", encoding="utf-8")

    return title, filename


# =======================================================
# [메인 README 목록 생성]
# =======================================================

def extract_markdown_title(path: Path) -> str:
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("# "):
                return line[2:].strip()
    except OSError:
        pass
    return path.stem[11:].replace("_", " ") if len(path.stem) > 11 else path.stem


def extract_markdown_memo(path: Path) -> str:
    """새 형식과 기존 형식의 Markdown에서 Notion 간단메모를 읽습니다."""
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            # 새 형식: > - **내용 :** 내용
            # 이전 형식인 '간단메모'도 기존 게시글 호환을 위해 계속 지원합니다.
            match = re.match(r"^>\s*-\s*\*\*(?:내용|간단메모)\s*:\*\*\s*(.*)$", line)
            if match:
                return match.group(1).strip()

            # 인용문 형태로 저장된 이전 버전도 계속 읽을 수 있도록 호환합니다.
            legacy_prefixes = ("> 내용:", "> 내용 :", "> 간단메모:", "> 간단메모 :")
            for prefix in legacy_prefixes:
                if line.startswith(prefix):
                    return line[len(prefix):].strip()
    except OSError:
        pass
    return ""


def update_main_readme_by_scanning(reset_mode: str) -> None:
    if not SAVE_DIR_ROOT.exists():
        log(">> [INFO] TIL 디렉터리가 없어 README 목록을 갱신하지 않습니다.")
        return

    files_data: List[Dict[str, Any]] = []
    for path in SAVE_DIR_ROOT.rglob("*.md"):
        date_str = path.name[:10]
        try:
            date_obj = datetime.strptime(date_str, "%Y-%m-%d")
        except ValueError:
            continue

        files_data.append({
            "date": date_obj,
            "date_str": date_str,
            "title": extract_markdown_title(path),
            "memo": extract_markdown_memo(path),
            "path": path,
        })

    files_data.sort(key=lambda item: item["date"], reverse=True)

    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for item in files_data:
        month_key = item["date"].strftime("%Y년 %m월")
        grouped.setdefault(month_key, []).append(item)

    new_content_parts: List[str] = []
    for index, (month, items) in enumerate(grouped.items()):
        lines = [f"### {month}"]
        for item in items:
            relative_path = item["path"].as_posix()
            safe_path = quote(relative_path, safe="/._-")
            entry = f"- [{item['date_str']} : {item['title']}](./{safe_path})"
            if item["memo"]:
                entry += f" — {item['memo']}"
            lines.append(entry)

        month_content = "\n".join(lines) + "\n"
        if index == 0:
            new_content_parts.append(month_content)
        else:
            new_content_parts.append(
                f"<details>\n<summary>{month} ({len(items)}개)</summary>\n\n"
                f"{month_content}\n</details>\n"
            )

    new_content = "\n".join(new_content_parts).strip()

    if reset_mode == "true" or not README_FILE.exists():
        log(f">> [INFO] README.md 템플릿을 초기화합니다. (RESET_MODE: {reset_mode})")
        README_FILE.write_text(DEFAULT_README_TEMPLATE, encoding="utf-8")

    readme_text = README_FILE.read_text(encoding="utf-8")
    start_idx = readme_text.find(MARKER_START)
    end_idx = readme_text.find(MARKER_END)

    if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
        content_start = start_idx + len(MARKER_START)
        final_content = (
            readme_text[:content_start]
            + "\n"
            + new_content
            + "\n"
            + readme_text[end_idx:]
        )
    else:
        # 기존 README에 마커가 없거나 손상된 경우, 파일 끝에 새 마커 영역을 추가합니다.
        separator = "\n" if readme_text.endswith("\n") else "\n\n"
        final_content = (
            readme_text
            + separator
            + MARKER_START
            + "\n"
            + new_content
            + "\n"
            + MARKER_END
            + "\n"
        )

    README_FILE.write_text(final_content, encoding="utf-8")
    log(f">> [INFO] README.md 목록 갱신 완료: {len(files_data)}개 문서")


# =======================================================
# [데이터베이스 조회 및 실행]
# =======================================================

def date_range_for_fetch_mode(
    fetch_mode: str,
    now_kst: Optional[datetime] = None,
) -> Optional[Tuple[str, str]]:
    """Return an inclusive KST date range for a Notion query.

    TODAY:      today only
    YESTERDAY:  yesterday only
    WEEK:       the most recent 7 calendar days, including today
    MONTH:      the current calendar month from day 1 through today
    ALL:        no date filter

    DAILY remains a backward-compatible alias for YESTERDAY.
    """
    mode = str(fetch_mode or "").strip().upper()
    if mode == "DAILY":
        mode = "YESTERDAY"

    if mode == "ALL":
        return None
    if mode not in {"TODAY", "YESTERDAY", "WEEK", "MONTH"}:
        raise ValueError(
            f"지원하지 않는 FETCH_MODE={fetch_mode!r}. "
            "TODAY, YESTERDAY, WEEK, MONTH, ALL 중 하나를 사용하세요."
        )

    kst = timezone(timedelta(hours=TIMEZONE_HOURS))
    current = now_kst or datetime.now(kst)
    if current.tzinfo is None:
        current = current.replace(tzinfo=kst)
    else:
        current = current.astimezone(kst)

    today = current.date()
    if mode == "TODAY":
        start_date = end_date = today
    elif mode == "YESTERDAY":
        start_date = end_date = today - timedelta(days=1)
    elif mode == "WEEK":
        # 최근 7일: 오늘을 포함해 오늘 - 6일부터 오늘까지
        start_date = today - timedelta(days=6)
        end_date = today
    else:  # MONTH
        # 이번 달 1일부터 오늘까지. 미래 날짜는 포함하지 않습니다.
        start_date = today.replace(day=1)
        end_date = today

    return start_date.strftime("%Y-%m-%d"), end_date.strftime("%Y-%m-%d")


def query_database_recently_edited(days: int = 14) -> List[Dict[str, Any]]:
    """Return pages edited in the recent rolling window, regardless of their TIL date.

    This is intentionally separate from Today/Yesterday/Week/Month, which continue to
    filter by the user's Notion '날짜' property. A rolling 14-day window gives a weekly
    schedule one missed-run overlap. The monthly ALL schedule remains the full backstop.
    """
    if days < 1:
        raise ValueError("days must be at least 1")

    url = f"https://api.notion.com/v1/databases/{DATABASE_ID}/query"
    now_utc = datetime.now(timezone.utc)
    edited_after = (now_utc - timedelta(days=days)).isoformat(timespec="seconds").replace("+00:00", "Z")
    payload: Dict[str, Any] = {
        "page_size": 100,
        "filter": {
            "timestamp": "last_edited_time",
            "last_edited_time": {"on_or_after": edited_after},
        },
    }
    log(
        f">> [모드: EDITED_WEEK] 최근 {days}일간 수정된 Notion 페이지를 조회합니다. "
        f"기준 시각: {edited_after} (작성 날짜와 무관)"
    )
    return get_paginated_results(url, method="POST", payload=payload)


def query_database(fetch_mode: str) -> List[Dict[str, Any]]:
    url = f"https://api.notion.com/v1/databases/{DATABASE_ID}/query"
    payload: Dict[str, Any] = {"page_size": 100}
    mode = str(fetch_mode or "").strip().upper()
    if mode == "DAILY":
        mode = "YESTERDAY"

    if mode == "EDITED_WEEK":
        return query_database_recently_edited(days=14)

    date_range = date_range_for_fetch_mode(mode)
    if date_range is None:
        log(">> [모드: ALL] 모든 Notion 기록을 조회합니다. (월간 전체 재동기화 포함)")
    else:
        start_date, end_date = date_range
        descriptions = {
            "TODAY": "오늘",
            "YESTERDAY": "어제",
            "WEEK": "최근 7일(오늘 포함, 날짜 속성 기준)",
            "MONTH": "이번 달(1일~오늘, 날짜 속성 기준)",
        }
        log(
            f">> [모드: {mode}] {descriptions[mode]} Notion 기록을 조회합니다: "
            f"{start_date} ~ {end_date}"
        )
        if start_date == end_date:
            # 단일 날짜 조회는 하나의 date 조건으로 충분합니다.
            payload["filter"] = {
                "property": NOTION_PROPERTY_DATE,
                "date": {"equals": start_date},
            }
        else:
            # Notion API는 한 date 필터 안에 범위 연산자 두 개를 함께
            # 넣는 대신, 각각의 필터를 compound AND로 연결해야 합니다.
            # 이 형태는 WEEK / MONTH 범위 조회에서 HTTP 400을 방지합니다.
            payload["filter"] = {
                "and": [
                    {
                        "property": NOTION_PROPERTY_DATE,
                        "date": {"on_or_after": start_date},
                    },
                    {
                        "property": NOTION_PROPERTY_DATE,
                        "date": {"on_or_before": end_date},
                    },
                ]
            }

    return get_paginated_results(url, method="POST", payload=payload)



def write_active_pages_manifest(pages: List[Dict[str, Any]], fetch_mode: str) -> None:
    """Write a complete, authoritative snapshot of currently active Notion database pages.

    The selected FETCH_MODE controls which page bodies are exported to Markdown. This
    manifest is deliberately built from an ALL database query on every run so deletions
    in Notion disappear from the public blog index without deleting archived Markdown.
    """
    active_pages: List[Dict[str, Any]] = []
    seen_ids = set()

    for page in pages:
        if not isinstance(page, dict):
            continue
        if page.get("archived") is True or page.get("in_trash") is True:
            continue

        raw_id = str(page.get("id") or "")
        page_id = re.sub(r"[^0-9a-fA-F]", "", raw_id).lower()
        if not page_id or page_id in seen_ids:
            continue
        seen_ids.add(page_id)

        page_date = get_page_date(page) or ""
        # Pages without a date cannot be placed in the dated TIL archive, but keep them
        # in the manifest for diagnostics; the public index builder will omit them.
        active_pages.append({
            "notion_page_id": page_id,
            "title": get_title_from_page(page),
            "date": page_date,
            "number": get_page_number(page),
            "created_time": str(page.get("created_time") or ""),
            "memo": get_page_memo(page),
            "tags": get_page_tags(page),
            "url": str(page.get("url") or ""),
            "last_edited_time": str(page.get("last_edited_time") or ""),
        })

    payload = {
        "schema_version": 1,
        "source_of_truth": "notion_database",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "fetch_mode": str(fetch_mode or "").upper(),
        "total_page_count": len(active_pages),
        "dated_page_count": sum(1 for item in active_pages if item["date"]),
        "pages": active_pages,
    }
    temporary = ACTIVE_PAGES_MANIFEST.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(ACTIVE_PAGES_MANIFEST)
    log(
        f">> [NOTION MANIFEST] 현재 활성 페이지 {len(active_pages)}개, "
        f"날짜 있는 페이지 {payload['dated_page_count']}개 → {ACTIVE_PAGES_MANIFEST}"
    )

def main() -> None:
    global NOTION_TOKEN, DATABASE_ID, HEADERS

    log(f">> [EXPORTER VERSION] {EXPORTER_VERSION}")
    log(f">> [EXPORTER SOURCE] {Path(__file__).resolve()}")

    NOTION_TOKEN = os.environ.get("NOTION_TOKEN", "").strip()
    DATABASE_ID = os.environ.get("NOTION_DATABASE_ID", "").strip()
    HEADERS = {
        "Authorization": f"Bearer {NOTION_TOKEN}",
        "Content-Type": "application/json",
        "Notion-Version": "2022-06-28",
    }

    if not NOTION_TOKEN:
        raise SystemExit("[ERROR] GitHub Secrets에 NOTION_TOKEN이 설정되어 있는지 확인하세요.")
    if not DATABASE_ID:
        raise SystemExit("[ERROR] GitHub Secrets에 NOTION_DATABASE_ID가 설정되어 있는지 확인하세요.")

    fetch_mode = os.environ.get("FETCH_MODE", "TODAY").strip().upper()
    reset_mode = os.environ.get("RESET_MODE", "false").lower()

    # 기존 DAILY 값은 호환성을 위해 YESTERDAY로 해석합니다.
    if fetch_mode == "DAILY":
        fetch_mode = "YESTERDAY"
    # EDITED_WEEK은 Workflow의 주간 예약 전용 모드입니다.
    # 수동 메뉴(Today/Yesterday/Week/Month/ALL)는 기존 날짜 속성 기준을 유지합니다.
    if fetch_mode not in {"TODAY", "YESTERDAY", "WEEK", "MONTH", "ALL", "EDITED_WEEK"}:
        raise SystemExit(
            f"[ERROR] 잘못된 FETCH_MODE={fetch_mode!r}. "
            "TODAY, YESTERDAY, WEEK, MONTH, ALL 또는 내부 예약 모드 EDITED_WEEK 중 하나를 사용하세요."
        )

    # Selected mode controls Markdown body export. The public index always uses a full,
    # fresh Notion database snapshot so deleted Notion pages disappear from the blog.
    pages = query_database(fetch_mode)
    log(f">> [INFO] 선택 범위({fetch_mode}) 조회된 Notion 페이지: {len(pages)}개")

    all_pages = pages if fetch_mode == "ALL" else query_database("ALL")
    log(f">> [INFO] 전체 Notion 데이터베이스 활성 페이지 조회: {len(all_pages)}개")

    # Refuse to publish a possibly incomplete/empty authority snapshot if the selected
    # query returned records but the subsequent full-database query did not contain them.
    all_ids = {
        re.sub(r"[^0-9a-fA-F]", "", str(item.get("id") or "")).lower()
        for item in all_pages if isinstance(item, dict)
    }
    missing_selected_ids = [
        str(item.get("id") or "") for item in pages
        if isinstance(item, dict)
        and re.sub(r"[^0-9a-fA-F]", "", str(item.get("id") or "")).lower() not in all_ids
    ]
    if missing_selected_ids:
        raise RuntimeError(
            "전체 Notion 조회 결과가 선택 범위 조회와 일치하지 않습니다. "
            "안전한 동기화를 위해 manifest 생성을 중단합니다. 누락 ID: "
            + ", ".join(missing_selected_ids[:10])
        )

    write_active_pages_manifest(all_pages, fetch_mode)

    for page in pages:
        page_date = get_page_date(page)
        if not page_date:
            log(f">> [SKIP] 날짜 속성이 비어 있는 페이지: {get_title_from_page(page)}")
            continue

        try:
            title, filepath = save_as_markdown(page, page_date)
            log(f">> [DONE] 저장 완료 - {page_date} : {title} -> {filepath.as_posix()}")
        except (requests.RequestException, ValueError, KeyError, OSError) as exc:
            log(f">> [ERROR] 페이지 처리 실패 - {get_title_from_page(page)} ({page.get('id')}): {exc}")

    update_main_readme_by_scanning(reset_mode)
    log(">> [DONE] Notion → GitHub Markdown 변환 작업이 완료되었습니다.")


if __name__ == "__main__":
    main()
