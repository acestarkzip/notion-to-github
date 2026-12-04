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
from datetime import datetime, timedelta, timezone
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


class OpenAIQuotaError(RuntimeError):
    """Non-retryable API billing or project-usage limit error."""


def openai_error_details(response: requests.Response) -> tuple[str, str, str]:
    """Extract safe, useful error metadata without logging request headers or secrets."""
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    error = payload.get("error", {}) if isinstance(payload, dict) else {}
    if not isinstance(error, dict):
        error = {}
    code = str(error.get("code") or "")
    error_type = str(error.get("type") or "")
    message = str(error.get("message") or getattr(response, "text", "") or "")
    message = re.sub(r"\s+", " ", message).strip()[:600]
    return code, error_type, message


def is_openai_quota_error(code: str, error_type: str, message: str) -> bool:
    """Distinguish exhausted billing/usage quota from temporary request-rate limits."""
    values = " ".join((code, error_type, message)).lower()
    return any(
        marker in values
        for marker in (
            "insufficient_quota",
            "billing_hard_limit",
            "billing hard limit",
            "billing_not_active",
            "quota_exceeded",
            "exceeded your current quota",
            "billing limit",
        )
    )




class OpenAIRateLimitDeferred(RuntimeError):
    """Stop the current translation batch until a model rate-limit window resets."""

    def __init__(self, wait_seconds: float | None, detail: str):
        self.wait_seconds = wait_seconds
        self.detail = detail
        wait_text = (
            f" Retry after approximately {wait_seconds / 60:.1f} minutes."
            if wait_seconds is not None
            else ""
        )
        super().__init__(detail + wait_text)


def parse_retry_after_message(message: str) -> float | None:
    """Read durations such as '13h57m38.88s' or '28m48s' from API errors."""
    match = re.search(
        r"try again in\s+(?:(\d+(?:\.\d+)?)h)?"
        r"(?:(\d+(?:\.\d+)?)m)?"
        r"(?:(\d+(?:\.\d+)?)s)?",
        str(message or ""),
        flags=re.I,
    )
    if not match:
        return None
    hours, minutes, seconds = match.groups()
    if not any((hours, minutes, seconds)):
        return None
    return (
        float(hours or 0) * 3600
        + float(minutes or 0) * 60
        + float(seconds or 0)
    )


def deferred_rate_limit_wait(
    code: str,
    message: str,
    retry_after_header: str | None = None,
) -> float | None:
    """Return the reset wait for long model buckets; None means a short retry is OK."""
    if str(code or "").lower() != "rate_limit_exceeded":
        return None

    body_wait = parse_retry_after_message(message)
    bucket_text = str(message or "").lower()
    long_window_bucket = any(
        marker in bucket_text
        for marker in (
            "requests per day",
            "requests per day (rpd)",
            "tokens per min",
            "tokens per minute",
            "tokens per day",
            "requests per month",
        )
    )
    header_wait = None
    try:
        if retry_after_header:
            header_wait = float(retry_after_header)
    except (TypeError, ValueError):
        header_wait = None

    if long_window_bucket or (body_wait is not None and body_wait > 60):
        waits = [value for value in (body_wait, header_wait) if value is not None]
        return max(waits) if waits else None
    if header_wait is not None and header_wait > 60:
        return header_wait
    return None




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

        if response.status_code == 429:
            error_code, error_type, error_message = openai_error_details(response)
            print(
                f"[TRANSLATE] HTTP 429 type={error_type or 'unknown'} "
                f"code={error_code or 'unknown'}: {error_message or 'No error message returned.'}",
                flush=True,
            )
            if is_openai_quota_error(error_code, error_type, error_message):
                raise OpenAIQuotaError(
                    "OpenAI API usage quota/billing limit was reached "
                    f"(code={error_code or error_type or 'unknown'}). "
                    "Check the API project's Billing and Usage limits; retrying cannot clear this limit."
                )
            retry_after = response.headers.get("Retry-After")
            deferred_wait = deferred_rate_limit_wait(
                error_code,
                error_message,
                retry_after_header=retry_after,
            )
            if deferred_wait is not None:
                raise OpenAIRateLimitDeferred(
                    deferred_wait,
                    f"OpenAI model rate-limit window is exhausted "
                    f"(type={error_type or 'unknown'}, code={error_code or 'unknown'}): "
                    f"{error_message}",
                )
            if attempt == 3:
                raise requests.HTTPError(
                    f"OpenAI API rate limit persisted after retries "
                    f"(code={error_code or 'unknown'}): {error_message}",
                    response=response,
                )
            try:
                delay = float(retry_after) if retry_after else min(5 * (2 ** attempt), 45)
            except ValueError:
                delay = min(5 * (2 ** attempt), 45)
            delay = max(2, min(delay, 60))
            print(
                f"[TRANSLATE] temporary rate limit; retry {attempt + 1}/3 in {delay:.0f}s",
                flush=True,
            )
            time.sleep(delay)
            continue

        if 500 <= response.status_code < 600:
            if attempt == 3:
                response.raise_for_status()
            delay = min(5 * (2 ** attempt), 45)
            print(
                f"[TRANSLATE] API returned {response.status_code}; retry {attempt + 1}/3 in {delay}s",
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
    try:
        interval = float(os.environ.get("OPENAI_TRANSLATION_MIN_INTERVAL_SECONDS", "3"))
    except ValueError:
        interval = 3.0
    if interval > 0:
        time.sleep(min(interval, 30.0))
    return page_id, title


BACKOFF_FILENAME = ".openai-rate-limit-backoff.json"


def read_rate_limit_backoff(cache_root: Path) -> dict[str, Any] | None:
    """Skip future requests until the API-provided rate-limit reset time."""
    marker = cache_root / BACKOFF_FILENAME
    if not marker.is_file():
        return None
    try:
        payload = json.loads(marker.read_text(encoding="utf-8"))
        reset_at = datetime.fromisoformat(
            str(payload.get("not_before_utc") or "").replace("Z", "+00:00")
        )
        if reset_at.tzinfo is None:
            reset_at = reset_at.replace(tzinfo=timezone.utc)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        marker.unlink(missing_ok=True)
        return None
    now = datetime.now(timezone.utc)
    if reset_at <= now:
        marker.unlink(missing_ok=True)
        print("[TRANSLATE] saved OpenAI rate-limit backoff expired; resuming translations.", flush=True)
        return None
    return payload


def write_rate_limit_backoff(cache_root: Path, wait_seconds: float | None, detail: str) -> None:
    """Persist cooldown in the hidden Pages cache so later workflows do not hammer 429."""
    delay = max(60.0, float(wait_seconds or 300.0))
    reset_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
    payload = {
        "not_before_utc": reset_at.isoformat(timespec="seconds"),
        "reason": "OpenAI model rate limit",
        "detail": re.sub(r"\\s+", " ", str(detail or "")).strip()[:1000],
    }
    marker = cache_root / BACKOFF_FILENAME
    temporary = marker.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\\n",
        encoding="utf-8",
    )
    temporary.replace(marker)
    print(
        f"[TRANSLATE] persisted rate-limit cooldown until {payload['not_before_utc']} UTC",
        flush=True,
    )



def translate_site(site_root: Path) -> tuple[int, int, int]:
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
        workers = int(os.environ.get("OPENAI_TRANSLATION_WORKERS", "1"))
    except ValueError:
        workers = 1
    workers = max(1, min(workers, 6))

    cache_root = site_root / ".translations" / "en"
    cache_root.mkdir(parents=True, exist_ok=True)
    backoff = read_rate_limit_backoff(cache_root)
    if backoff:
        print(
            f"::warning::Skipping OpenAI translation until "
            f"{backoff.get('not_before_utc')} UTC because the saved model rate limit has not reset. "
            "Cached English pages and Korean publishing will continue.",
            flush=True,
        )
        return 0, 0, 0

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
    rate_limit_stopped = False
    for post in pending:
        page_id = post["page_id"]
        try:
            _translate_one(post, cache_root, api_key, model)
            translated_count += 1
        except OpenAIQuotaError as exc:
            failed_count += 1
            fatal_error = (
                f"OpenAI API quota/billing limit for {page_id}: {exc} "
                "English translation stopped; cached pages and Korean publishing continue."
            )
            print(f"::warning::{fatal_error}", flush=True)
            break
        except OpenAIRateLimitDeferred as exc:
            failed_count += 1
            rate_limit_stopped = True
            write_rate_limit_backoff(cache_root, exc.wait_seconds, exc.detail)
            wait_text = (
                f"retry window about {exc.wait_seconds / 60:.1f} minutes"
                if exc.wait_seconds is not None
                else "retry window not provided"
            )
            print(
                f"::warning::OpenAI rate-limit bucket exhausted for {page_id}; "
                f"stopping the sequential batch ({wait_text}). "
                f"Completed cache entries will still be published. {exc.detail}",
                flush=True,
            )
            break
        except requests.HTTPError as exc:
            failed_count += 1
            response = getattr(exc, "response", None)
            status = response.status_code if response is not None else None
            details = openai_error_details(response) if response is not None else ("", "", "")
            code, error_type, message = details
            print(
                f"::warning::OpenAI translation request failed for {page_id} "
                f"(HTTP {status}; type={error_type or 'unknown'}; "
                f"code={code or 'unknown'}): {message or exc}",
                flush=True,
            )
            if status == 429:
                rate_limit_stopped = True
                wait = deferred_rate_limit_wait(code, message)
                write_rate_limit_backoff(
                    cache_root,
                    wait,
                    message or "OpenAI returned a persistent HTTP 429 rate limit.",
                )
                break
            if status in {400, 401, 403, 404}:
                fatal_error = (
                    f"OpenAI API configuration/request error (HTTP {status}); "
                    "English translation stopped. Cached pages and Korean publishing continue."
                )
                break
        except Exception as exc:
            failed_count += 1
            print(
                f"::warning::English translation failed for {page_id}: "
                f"{type(exc).__name__}: {exc}",
                flush=True,
            )

    skipped_count = max(0, len(pending) - translated_count - failed_count)
    print(
        f"[TRANSLATE] model={model}; new_or_updated={translated_count}; "
        f"unchanged_cache={cached_count}; failed={failed_count}; "
        f"pending_not_attempted={skipped_count}; rate_limit_stopped={rate_limit_stopped}",
        flush=True,
    )
    if fatal_error:
        print(f"::warning::{fatal_error}", flush=True)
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
