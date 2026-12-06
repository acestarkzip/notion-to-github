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

def validate(root, base, target=None):
    args = ["diff", "--name-only", "-z", "--no-renames"]
    args += [base, target] if target else ["--cached", base]
    paths = git(root, *args).decode().split("\0")
    for path in filter(None, paths):
        if not allowed(path):
            raise ValueError("Protected site file: " + path)
        if path in SHARED:
            before = git(root, "show", base + ":" + path).decode()
            after = git(root, "show", (target or "") + ":" + path).decode()
            if shell(before, SHARED[path]) != shell(after, SHARED[path]):
                raise ValueError("Site-owned HTML shell changed: " + path)
    print("Site ownership guard passed")

if __name__ == "__main__":
    validate(Path(sys.argv[1]), sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None)
