#!/usr/bin/env python3
"""Create durable English Markdown translations for the SSS Robotics archive.

Translations are cached in the hidden .translations directory inside the Pages
checkout. Korean source Markdown is never modified. Missing API credentials or an
individual translation failure must not block the Korean publishing pipeline.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any

import requests

API_URL = "https://api.openai.com/v1/responses"
DEFAULT_MODEL = "gpt-6-luna"
MANUALLY_TRANSLATED_PAGE_IDS = {
    "422d9e129df780f584bae0693319b79e",
    "424d9e129df780df8a5def6ac34ae47f",
    "425d9e129df780aa8acae3b613c184fa",
    "420d9e129df780a9bd2dd0d943ef5000",
    "420d9e129df78066b41fe79f70458698",
}
PROTECTED_PATTERN = re.compile(
    r"(?ms)^[ \t]*(\x60{3,}|~{3,}).*?^[ \t]*\1[ \t]*(?:\n|$)"
    r"|(?<!\x60)\x60[^\n\x60]+\x60(?!\x60)"
    r"|<[^>\n]+>"
    r"|(?<=\]\()[^)\n]+(?=\))"
    r"|https?://[^\s<>]+"
)


def protect_markdown(source: str) -> tuple[str, dict[str, str]]:
    """Replace code, raw HTML tags, link destinations, and URLs with stable tokens."""
    protected: dict[str, str] = {}

    def replace(match: re.Match[str]) -> str:
        token = f"SSSROBOTICSPROTECTEDTOKEN{len(protected):05d}END"
        protected[token] = match.group(0)
        return token

    return PROTECTED_PATTERN.sub(replace, source), protected


def restore_markdown(translated: str, protected: dict[str, str]) -> str:
    """Restore protected source fragments; fail rather than publish altered code or URLs."""
    result = translated
    missing = [token for token in protected if token not in result]
    if missing:
        raise ValueError(
            "The translation changed protected Markdown/code/URL placeholders: "
            + ", ".join(missing[:5])
        )
    for token, original in protected.items():
        result = result.replace(token, original)
    return result


def source_digest(title: str, memo: str, markdown: str) -> str:
    payload = json.dumps(
        {"title": title, "memo": memo, "markdown": markdown},
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def extract_response_text(payload: dict[str, Any]) -> str:
    direct = payload.get("output_text")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    parts: list[str] = []
    for item in payload.get("output", []):
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        for part in item.get("content", []):
            if isinstance(part, dict) and part.get("type") == "output_text":
                value = part.get("text")
                if isinstance(value, str):
                    parts.append(value)
    if not parts:
        raise ValueError("The Responses API returned no text output.")
    return "\n".join(parts).strip()


def request_translation(
    api_key: str,
    model: str,
    title: str,
    memo: str,
    protected_markdown: str,
) -> dict[str, str]:
    instructions = (
        "You are the senior technical editor and Korean-to-English translator for "
        "SSS Robotics, a robotics simulation and Physical AI engineering knowledge archive. "
        "Translate Korean prose into precise, natural, publication-ready technical English. "
        "Do not summarize, omit, add, speculate, or silently correct technical claims. "
        "Preserve the complete meaning, examples, ordering, section hierarchy, lists, "
        "tables, equations, Markdown structure, and paragraph boundaries. Keep product "
        "names, API names, software versions, numeric values, units, robot names, "
        "identifiers, file paths, commands, and terminology exact. All protected tokens "
        "must be copied exactly once and unchanged. Keep existing English text where it "
        "is already appropriate. Translate the title and memo naturally; the description "
        "must be a concise search snippet of at most 155 characters. Return only a JSON "
        "object with string keys title, description, and content_markdown."
    )
    user_input = (
        "Translate the following Korean technical article into English. "
        "The Markdown content has protected tokens for code, HTML tags, URLs, and link "
        "destinations; do not edit or remove them.\n\n"
        f"Korean title: {title}\n"
        f"Korean memo: {memo}\n\n"
        "Markdown article:\n"
        f"{protected_markdown}"
    )
    request_body = {
        "model": model,
        "instructions": instructions,
        "input": user_input,
        "text": {
            "format": {
                "type": "json_schema",
                "name": "sss_robotics_english_translation",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "description": {"type": "string"},
                        "content_markdown": {"type": "string"},
                    },
                    "required": ["title", "description", "content_markdown"],
                    "additionalProperties": False,
                },
            }
        },
        "max_output_tokens": 30000,
        "store": False,
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    for attempt in range(4):
        try:
            response = requests.post(
                API_URL,
                headers=headers,
                json=request_body,
                timeout=(20, 180),
            )
        except (requests.Timeout, requests.ConnectionError) as exc:
            if attempt == 3:
                raise
            delay = min(2 ** (attempt + 1), 20)
            print(
                f"[TRANSLATE] network timeout/error; retry {attempt + 1}/3 in {delay}s: {exc}",
                flush=True,
            )
            time.sleep(delay)
            continue

        if response.status_code == 429 or 500 <= response.status_code < 600:
            if attempt == 3:
                response.raise_for_status()
            retry_after = response.headers.get("Retry-After")
            try:
                delay = float(retry_after) if retry_after else min(2 ** (attempt + 1), 30)
            except ValueError:
                delay = min(2 ** (attempt + 1), 30)
            delay = max(1, min(delay, 60))
            print(
                f"[TRANSLATE] API returned {response.status_code}; "
                f"retry {attempt + 1}/3 in {delay:.0f}s",
                flush=True,
            )
            time.sleep(delay)
            continue

        response.raise_for_status()
        payload = response.json()
        output_text = extract_response_text(payload)
        if output_text.startswith(chr(96) * 3):
            output_text = re.sub(
                r"^\s*\x60{3}(?:json)?\s*|\s*\x60{3}\s*$",
                "",
                output_text,
                flags=re.I,
            )
        translated = json.loads(output_text)
        required = ("title", "description", "content_markdown")
        if any(
            not isinstance(translated.get(key), str) or not translated[key].strip()
            for key in required
        ):
            raise ValueError(
                "Translation JSON is missing one or more required non-empty strings."
            )
        return {key: translated[key].strip() for key in required}

    raise RuntimeError("Translation request failed after retries.")


def _translate_one(post: dict[str, Any], cache_root: Path,
                   api_key: str, model: str) -> tuple[str, str]:
    """Translate one source article and atomically persist its independent cache."""
    page_id = str(post["page_id"])
    title = str(post["title"])
    memo = str(post["memo"])
    markdown_source = str(post["markdown"])
    digest = str(post["digest"])
    cache_path = cache_root / f"{page_id}.json"

    protected_source, protected = protect_markdown(markdown_source)
    print(
        f"[TRANSLATE] start {page_id}: {title} "
        f"({len(markdown_source)} chars; {len(protected)} protected fragments)",
        flush=True,
    )
    result = request_translation(api_key, model, title, memo, protected_source)
    result["content_markdown"] = restore_markdown(
        result["content_markdown"], protected
    )
    record = {
        **result,
        "notion_page_id": page_id,
        "source_sha256": digest,
        "model": model,
    }
    temporary = cache_path.with_suffix(f".{os.getpid()}.tmp")
    temporary.write_text(
        json.dumps(record, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(cache_path)
    print(f"[TRANSLATE] complete {page_id}: {title}", flush=True)
    return page_id, title


def translate_site(site_root: Path) -> tuple[int, int, int]:
    from concurrent.futures import ThreadPoolExecutor, as_completed

    index_path = site_root / "TIL" / "blog-index.json"
    if not index_path.is_file():
        raise SystemExit(f"Missing Notion archive index: {index_path}")
    index = json.loads(index_path.read_text(encoding="utf-8"))
    if index.get("source_of_truth") != "notion_database" or not isinstance(index.get("posts"), list):
        raise SystemExit("Refusing to translate from a non-authoritative blog index.")

    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not api_key:
        print(
            "::warning::OPENAI_API_KEY is not configured. English translation was skipped; "
            "Korean publishing continues.",
            flush=True,
        )
        return 0, 0, 0

    model = os.environ.get("OPENAI_TRANSLATION_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL
    try:
        workers = int(os.environ.get("OPENAI_TRANSLATION_WORKERS", "3"))
    except ValueError:
        workers = 3
    workers = max(1, min(workers, 6))

    cache_root = site_root / ".translations" / "en"
    cache_root.mkdir(parents=True, exist_ok=True)
    translated_count = 0
    cached_count = 0
    failed_count = 0
    pending: list[dict[str, Any]] = []

    for post in index["posts"]:
        raw_page_id = str(post.get("notion_page_id") or "").replace("-", "").lower()
        if not re.fullmatch(r"[0-9a-f]{32}", raw_page_id):
            print(
                f"::warning::Skipping translation with invalid Notion page ID: "
                f"{post.get('notion_page_id')!r}",
                flush=True,
            )
            continue
        if raw_page_id in MANUALLY_TRANSLATED_PAGE_IDS:
            continue

        relative = Path(str(post.get("path") or ""))
        if (
            relative.is_absolute()
            or ".." in relative.parts
            or not relative.as_posix().startswith("TIL/")
            or relative.suffix.lower() != ".md"
        ):
            print(
                f"::warning::Skipping unsafe translation source path for {raw_page_id}",
                flush=True,
            )
            continue
        source_path = site_root / relative
        if not source_path.is_file():
            print(
                f"::warning::Translation source is missing for {raw_page_id}: {relative}",
                flush=True,
            )
            continue

        try:
            markdown_source = source_path.read_text(encoding="utf-8")
            title = str(post.get("title") or source_path.stem).strip()
            memo = str(post.get("memo") or "").strip()
            digest = source_digest(title, memo, markdown_source)
            cache_path = cache_root / f"{raw_page_id}.json"

            if cache_path.is_file():
                try:
                    existing = json.loads(cache_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    existing = {}
                if (
                    existing.get("source_sha256") == digest
                    and all(
                        isinstance(existing.get(key), str) and existing[key].strip()
                        for key in ("title", "description", "content_markdown")
                    )
                ):
                    cached_count += 1
                    continue

            pending.append({
                "page_id": raw_page_id,
                "title": title,
                "memo": memo,
                "markdown": markdown_source,
                "digest": digest,
            })
        except Exception as exc:
            failed_count += 1
            print(
                f"::warning::Could not prepare English translation for {raw_page_id}: "
                f"{type(exc).__name__}: {exc}",
                flush=True,
            )

    print(
        f"[TRANSLATE] model={model}; pending={len(pending)}; cache_hits={cached_count}; "
        f"workers={workers}",
        flush=True,
    )

    fatal_error = None
    if pending:
        with ThreadPoolExecutor(
            max_workers=workers,
            thread_name_prefix="sss-english-translation",
        ) as executor:
            futures = {
                executor.submit(
                    _translate_one, post, cache_root, api_key, model
                ): post
                for post in pending
            }
            for future in as_completed(futures):
                post = futures[future]
                page_id = post["page_id"]
                try:
                    future.result()
                    translated_count += 1
                except requests.HTTPError as exc:
                    failed_count += 1
                    response = getattr(exc, "response", None)
                    status = response.status_code if response is not None else None
                    print(
                        f"::warning::OpenAI translation request failed for {page_id} "
                        f"(HTTP {status}): {exc}",
                        flush=True,
                    )
                    if status in {400, 401, 403, 404} and fatal_error is None:
                        fatal_error = (
                            f"OpenAI API configuration/request error (HTTP {status}); "
                            "English translation stopped. Korean publishing remains enabled."
                        )
                        for other in futures:
                            if other is not future:
                                other.cancel()
                except Exception as exc:
                    failed_count += 1
                    print(
                        f"::warning::English translation failed for {page_id}: "
                        f"{type(exc).__name__}: {exc}",
                        flush=True,
                    )

    print(
        f"[TRANSLATE] model={model}; new_or_updated={translated_count}; "
        f"unchanged_cache={cached_count}; failed={failed_count}",
        flush=True,
    )
    if fatal_error:
        raise SystemExit(fatal_error)
    return translated_count, cached_count, failed_count

def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--site-dir", default="pages-site")
    args = parser.parse_args()
    site_root = Path(args.site_dir).resolve()
    if not site_root.is_dir():
        raise SystemExit(f"Pages checkout does not exist: {site_root}")
    translate_site(site_root)


if __name__ == "__main__":
    main()
