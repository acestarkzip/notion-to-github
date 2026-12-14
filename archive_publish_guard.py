"""Fail-closed production guard for Notion publishing (no network access)."""
import argparse
import json
import re
import subprocess
import xml.etree.ElementTree as ET

INDEX = "TIL/blog-index.json"
SLUGS = "seo-slugs.json"
SITEMAP = "sitemap.xml"
# These aggregate files may change when adding posts. Article HTML, Markdown,
# media, translations, UI and other tracked files remain byte-for-byte protected.
MUTABLE = {INDEX, SLUGS, SITEMAP, "rss.xml"}
NEW_PREFIXES = ("TIL/", "archive/", "posts/", "en/archive/", ".translations/en/")


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args])


def read(repo, ref, path):
    return git(repo, "show", f"{ref}:{path}")


def post_map(payload):
    rows = payload["posts"]
    if not isinstance(rows, list) or not rows or payload["total_count"] != len(rows):
        raise ValueError("Invalid or empty archive index")
    result = {}
    paths = set()
    for row in rows:
        key = row["notion_page_id"]
        path = row["path"]
        if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{32}", key):
            raise ValueError("Invalid Notion page ID")
        if not isinstance(path, str) or not path.startswith("TIL/") or ".." in path.split("/") or key in result or path in paths:
            raise ValueError("Duplicate or invalid article identity/path")
        result[key] = row
        paths.add(path)
    return result


def sitemap_urls(data):
    root = ET.fromstring(data)
    urls = {node.text.strip() for node in root.findall("{*}url/{*}loc") if node.text and node.text.strip()}
    if not urls:
        raise ValueError("Empty sitemap")
    return urls


def validate(repo, base, head):
    errors = []
    raw = git(repo, "diff", "--name-status", "-z", "--no-renames", base, head, "--").decode("utf-8")
    tokens = raw.rstrip("\0").split("\0") if raw else []
    if len(tokens) % 2:
        raise ValueError("Unexpected Git diff format")
    for status, path in zip(tokens[::2], tokens[1::2]):
        if status == "A":
            if not path.startswith(NEW_PREFIXES):
                errors.append(f"Unexpected new path: {path}")
            # Do not publish symlinks or submodules.
            entry = git(repo, "ls-tree", head, "--", path).decode("utf-8")
            if not entry.startswith(("100644 blob ", "100755 blob ")):
                errors.append(f"Unexpected new file type: {path}")
        elif status == "M" and path in MUTABLE:
            entry = git(repo, "ls-tree", head, "--", path).decode("utf-8")
            if not entry.startswith("100644 blob "):
                errors.append(f"Unexpected aggregate file type: {path}")
        else:
            errors.append(f"Existing tracked file would change ({status}): {path}")

    old = post_map(json.loads(read(repo, base, INDEX)))
    new = post_map(json.loads(read(repo, head, INDEX)))
    for key, record in old.items():
        if key not in new:
            errors.append(f"Public article would disappear: {record['path']}")
        elif new[key] != record:
            errors.append(f"Public article metadata/path would change: {record['path']}")
    for key, record in new.items():
        if key not in old:
            try:
                read(repo, head, record["path"])
            except subprocess.CalledProcessError:
                errors.append(f"New article has no source blob: {record['path']}")
    old_slugs = json.loads(read(repo, base, SLUGS))["pages"]
    new_slugs = json.loads(read(repo, head, SLUGS))["pages"]
    for key, value in old_slugs.items():
        if new_slugs.get(key) != value:
            errors.append(f"Existing SEO slug mapping would change: {key}")
    removed = sitemap_urls(read(repo, base, SITEMAP)) - sitemap_urls(read(repo, head, SITEMAP))
    errors.extend(f"Public sitemap URL would disappear: {url}" for url in sorted(removed))
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site-dir", required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    args = parser.parse_args()
    try:
        errors = validate(args.site_dir, args.base, args.head)
    except (ValueError, KeyError, TypeError, OSError, subprocess.CalledProcessError, ET.ParseError) as exc:
        print(f"Guard could not verify the candidate: {exc}")
        return 1
    if errors:
        print("PRODUCTION BLOCKED: review the following changes separately.")
        for error in errors:
            print(error)
        return 1
    print("Production guard passed: existing tracked content and indexed identities preserved.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
