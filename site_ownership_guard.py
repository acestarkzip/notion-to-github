"""Fail closed if the Notion exporter changes site-owned files or HTML shell."""
import re
import subprocess
import sys
from pathlib import Path

SHARED = {
    "index.html": "SSS_ROBOTICS_LATEST_POSTS",
    "en/index.html": "SSS_ENGLISH_HOME_LIBRARY",
    "archive/index.html": "SSS_STATIC_ARCHIVE",
    "en/archive/index.html": "SSS_ENGLISH_STATIC_ARCHIVE",
}
OUTPUTS = {"seo-slugs.json", "sitemap.xml", "rss.xml"}

def allowed(path):
    return (path in SHARED or path in OUTPUTS
            or path.startswith(("TIL/", ".translations/en/", "images/articles/"))
            or re.fullmatch(r"(?:en/)?archive/[^/]+/index\.html", path)
            or re.fullmatch(r"posts/[0-9a-fA-F-]{32,36}/index\.html", path))

def shell(html, marker):
    start, end = "<!-- " + marker + "_START -->", "<!-- " + marker + "_END -->"
    if html.count(start) != 1 or html.count(end) != 1 or html.index(start) >= html.index(end):
        raise ValueError("Missing or invalid content markers: " + marker)
    html = html[:html.index(start)+len(start)] + html[html.index(end):]
    html = re.sub(r'(<strong\b[^>]*\bid=["\']post-count["\'][^>]*>).*?(</strong>)', r'\1\2', html, flags=re.I|re.S)
    html = re.sub(r'(<div\b(?=[^>]*\bid=["\']post-list["\'])[^>]*\baria-busy=)["\'](?:true|false)["\']', r'\1"false"', html, flags=re.I)
    html = re.sub(r'<!-- SSS_ROBOTICS_ARCHIVE_JSONLD -->\s*<script\b[^>]*id=["\']sss-robotics-archive-schema["\'][^>]*>.*?</script>\n?', '', html, flags=re.I|re.S)
    return html

def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args])

ARTICLE_PATH = re.compile(r"(?:en/)?archive/[^/]+/index\.html|posts/[0-9a-fA-F-]{32,36}/index\.html")
GENERATED_MARKERS = {
    b"<!-- SSS_ROBOTICS_GENERATED_SEO_PAGE -->",
    b"<!-- SSS_ROBOTICS_AI_TRANSLATED_ENGLISH_PAGE -->",
    b"<!-- SSS_ROBOTICS_LEGACY_URL_REDIRECT -->",
}

def generated_article(blob):
    return any(marker in blob[:512] for marker in GENERATED_MARKERS)

def read_blob(root, revision, path):
    result = subprocess.run(["git", "-C", str(root), "show", revision + ":" + path],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return result.stdout if result.returncode == 0 else None

def validate(root, base, target=None):
    args = ["diff", "--name-only", "-z", "--no-renames"]
    args += [base, target] if target else ["--cached", base]
    paths = git(root, *args).decode().split("\0")
    for path in filter(None, paths):
        if not allowed(path):
            raise ValueError("Protected site file: " + path)
        if path not in SHARED and ARTICLE_PATH.fullmatch(path):
            before = read_blob(root, base, path)
            after = read_blob(root, target or "", path)
            if before is not None and not generated_article(before):
                raise ValueError("Protected manually maintained article: " + path)
            if after is not None and not generated_article(after):
                raise ValueError("Missing generated article ownership marker: " + path)
        if path in SHARED:
            before = git(root, "show", base + ":" + path).decode()
            after = git(root, "show", (target or "") + ":" + path).decode()
            if shell(before, SHARED[path]) != shell(after, SHARED[path]):
                raise ValueError("Site-owned HTML shell changed: " + path)
    print("Site ownership guard passed")

if __name__ == "__main__":
    validate(Path(sys.argv[1]), sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None)
