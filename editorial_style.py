"""Public editorial normalization for the SSS Robotics technical archive.

This module changes only generated public copy. It never mutates Notion source data,
Markdown source files, URL slugs, heading IDs, code samples, or media attributes.
"""

from __future__ import annotations

import re
import unicodedata
from copy import deepcopy
from html import escape, unescape
from html.parser import HTMLParser
from typing import Any, Dict, Iterable, List


# Keep the product name in the article title because it is the actual subject of
# the engineering write-up. Remove the repetitive internal-workflow phrasing from
# the public archive card and search description.
PUBLIC_COPY_OVERRIDES = {
    "40bd9e129df78021b9c3fc931c30a161": {
        "title": "[DevLog] 기술 문서 자동 퍼블리싱 파이프라인 구축: Notion–GitHub 연동",
        "memo": (
            "원본 기술 문서를 Markdown으로 변환하고 GitHub Pages 정적 페이지로 배포하는 "
            "자동화 구조와 안전한 동기화 절차를 정리합니다."
        ),
    }
}


def apply_public_post_overrides(posts: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Return public-facing copies with narrowly scoped editorial metadata overrides."""
    result: List[Dict[str, Any]] = []
    for source in posts:
        post = deepcopy(source)
        page_id = re.sub(r"[^0-9a-fA-F]", "", str(post.get("notion_page_id") or "")).lower()
        override = PUBLIC_COPY_OVERRIDES.get(page_id)
        if override:
            post.update(override)
        result.append(post)
    return result


def _is_decorative_symbol(character: str) -> bool:
    """Recognize pictographic emoji while preserving ordinary technical symbols."""
    if character in {"©", "®", "™"}:
        return False
    codepoint = ord(character)
    if codepoint in {0x200D, 0xFE0E, 0xFE0F}:
        return True
    if 0x1F3FB <= codepoint <= 0x1F3FF:  # emoji skin-tone modifiers
        return True
    return unicodedata.category(character) in {"So", "Sk"}


def _editorial_text(value: str) -> str:
    """Normalize visible prose without touching attributes or code samples."""
    leading = value.lstrip(" \t\r\n")
    started_with_emoji = bool(leading and _is_decorative_symbol(leading[0]))
    text = "".join(ch for ch in value if not _is_decorative_symbol(ch))
    if started_with_emoji:
        text = text.lstrip(" \t")

    replacements = (
        ("안녕하세요!", ""),
        ("안녕하세요.", ""),
        ("S급 로봇 연구소(SSS Robotics)입니다.", ""),
        ("S급 로봇 연구소입니다.", ""),
        ("S급로봇연구소(SSS Robotics)입니다.", ""),
        ("S급로봇연구소입니다.", ""),
        ("목차 (Contents)", "목차"),
        ("목차(Contents)", "목차"),
        ("오늘의 진행 내용 (Today's Topics)", "주요 내용"),
        ("오늘의 진행 내용(Today's Topics)", "주요 내용"),
        ("오늘의 진행 내용", "주요 내용"),
        ("회고 및 다음 과제 (Retropective&Next Steps)", "결과 및 후속 과제"),
        ("회고 및 다음 과제 (Retrospective&Next Steps)", "결과 및 후속 과제"),
        ("회고 및 다음 과제 (Retrospective & Next Steps)", "결과 및 후속 과제"),
        ("회고 및 다음 과제", "결과 및 후속 과제"),
        ("참고 문헌 (References)", "참고 자료"),
        ("참고 문헌(References)", "참고 자료"),
        ("참고 문헌", "참고 자료"),
        ("문의하기 (Contact us)", "문의"),
        ("문의하기(Contact us)", "문의"),
        ("문의하기", "문의"),
        ("이번 시간에는", "이 문서에서는"),
        ("이번 글에서는", "이 문서에서는"),
        ("이번 포스팅에서는", "이 문서에서는"),
        ("오늘부터", "이 시리즈에서는"),
        ("알아보도록 하겠습니다", "살펴봅니다"),
        ("알아보겠습니다", "살펴봅니다"),
        ("정리해보겠습니다", "정리합니다"),
    )
    for old, new in replacements:
        text = text.replace(old, new)

    # Remove only the recurring lab greeting; preserve ordinary greetings in examples
    # and all code/preformatted content (the HTML parser skips code nodes).
    text = re.sub(
        r"""안녕하세요\s*[,，!！.。]?\s*[‘'“"]?\s*S급\s*로봇\s*연구소\s*[’'”"]?\s*입니다\s*[.!。]?""",
        "",
        text,
    )

    text = re.sub(r"이번\s+(EP\.\s*\d+)\s*에서는", r"\1에서는", text, flags=re.I)
    text = re.sub(r"\b오늘은\b", "이 문서에서는", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return text


class _EditorialHTMLParser(HTMLParser):
    """Preserve the original sanitized HTML while editing text nodes only."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.parts: List[str] = []
        self.code_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.parts.append(self.get_starttag_text())
        if tag.lower() in {"pre", "code"}:
            self.code_depth += 1

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.parts.append(self.get_starttag_text())

    def handle_endtag(self, tag: str) -> None:
        self.parts.append(f"</{tag}>")
        if tag.lower() in {"pre", "code"} and self.code_depth:
            self.code_depth -= 1

    def handle_data(self, data: str) -> None:
        self.parts.append(data if self.code_depth else _editorial_text(data))

    def handle_entityref(self, name: str) -> None:
        raw = f"&{name};"
        decoded = unescape(raw)
        transformed = decoded if self.code_depth else _editorial_text(decoded)
        self.parts.append(raw if transformed == decoded else escape(transformed, quote=False))

    def handle_charref(self, name: str) -> None:
        raw = f"&#{name};"
        decoded = unescape(raw)
        transformed = decoded if self.code_depth else _editorial_text(decoded)
        self.parts.append(raw if transformed == decoded else escape(transformed, quote=False))

    def handle_comment(self, data: str) -> None:
        self.parts.append(f"<!--{data}-->")

    def handle_decl(self, decl: str) -> None:
        self.parts.append(f"<!{decl}>")

    def handle_pi(self, data: str) -> None:
        self.parts.append(f"<?{data}>")

    def get_html(self) -> str:
        return "".join(self.parts)


_YOUTUBE_CHANNEL_PROMO = re.compile(
    r"""(?:
        <p\b[^>]*>\s*(?:<strong\b[^>]*>\s*)?[•·]?\s*(?:youtube|유튜브)\s*[:：]\s*(?:</strong>\s*)?(?:<br\s*/?>\s*)?
        <a\b(?=[^>]*\bhref\s*=\s*["']https://www\.youtube\.com/@sssrobotics/?["'])[^>]*>.*?</a>\s*</p>
        |
        <li\b[^>]*>\s*(?:<strong\b[^>]*>\s*)?[•·]?\s*(?:youtube|유튜브)\s*[:：]\s*(?:</strong>\s*)?(?:<br\s*/?>\s*)?
        <a\b(?=[^>]*\bhref\s*=\s*["']https://www\.youtube\.com/@sssrobotics/?["'])[^>]*>.*?</a>\s*</li>
    )""",
    flags=re.IGNORECASE | re.DOTALL | re.VERBOSE,
)
_CALLOUT_ICON = re.compile(
    r"""<span\b(?=[^>]*\bclass\s*=\s*["'][^"']*\bnotion-callout-icon\b[^"']*["'])[^>]*>.*?</span>""",
    flags=re.IGNORECASE | re.DOTALL,
)
_LEADING_METADATA_BLOCK = re.compile(
    r"""^\s*(<blockquote\b[^>]*>.*?</blockquote>)\s*(?:<hr\b[^>]*>)?""",
    flags=re.IGNORECASE | re.DOTALL,
)
_METADATA_LABEL = re.compile(
    r"""(?:날짜|내용|간단메모|원본\s*(?:노션|notion))\s*[:：]""",
    flags=re.IGNORECASE,
)


def apply_public_editorial_style(fragment: str) -> str:
    """Polish generated article HTML consistently across the active archive.

    - Drop the exporter-generated date/content metadata quote duplicated in the page header.
    - Remove generic channel promotion and decorative Notion callout icons.
    - Remove greeting boilerplate and decorative emoji from visible prose/headings.
    - Normalize recurring section labels to concise technical-document terminology.
    - Preserve code, image URLs/alt text, links, and explicit heading anchor IDs.
    """
    body = str(fragment or "")

    leading = _LEADING_METADATA_BLOCK.match(body)
    if leading and _METADATA_LABEL.search(leading.group(1)):
        body = body[leading.end():]

    body = _YOUTUBE_CHANNEL_PROMO.sub("", body)
    body = _CALLOUT_ICON.sub("", body)

    parser = _EditorialHTMLParser()
    parser.feed(body)
    parser.close()
    body = parser.get_html()
    # Removing the greeting can leave an empty bold wrapper with only a line break.
    body = re.sub(
        r"""<(strong|b)\b[^>]*>(?:\s|<br\s*/?>|&nbsp;|&#160;)*</\1>""",
        "",
        body,
        flags=re.IGNORECASE | re.DOTALL,
    )
    return body
