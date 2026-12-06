"""Read-only browser smoke tests against a temporary local Pages checkout."""
import argparse
import functools
import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright, expect


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass


def run(root):
    handler = functools.partial(QuietHandler, directory=str(root))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    origin = f"http://127.0.0.1:{server.server_port}"
    index = root / "TIL" / "blog-index.json"
    archive_data = index.read_text(encoding="utf-8")
    cases = [
        ("/", "ko", "home"),
        ("/en/", "en", "home"),
        ("/archive/", "ko", "archive"),
        ("/en/archive/", "en", "archive"),
    ]
    for prefix, lang in [("archive", "ko"), ("en/archive", "en")]:
        articles = sorted((root / prefix).glob("*/index.html"))
        generated = [
            p for p in articles
            if "SSS_ROBOTICS_GENERATED_SEO_PAGE" in p.read_text(encoding="utf-8")[:512]
            or "SSS_ROBOTICS_AI_TRANSLATED_ENGLISH_PAGE" in p.read_text(encoding="utf-8")[:512]
        ]
        manual = [p for p in articles if p not in generated]
        for kind, pool in [("generated", generated), ("manual", manual)]:
            if pool:
                cases.append(("/" + pool[0].parent.relative_to(root).as_posix() + "/", lang, kind))
        if not generated:
            raise AssertionError(f"No generated article found: {lang}")

    def intercept(route):
        req = route.request
        u = urlparse(req.url)
        # Never send writes or credentials to any real backend.
        if req.method not in ("GET", "HEAD"):
            route.abort()
        elif u.netloc == urlparse(origin).netloc:
            if u.path.startswith("/api/"):
                route.fulfill(status=200, json={"user": None, "session": None, "available": False,
                                                "googleEnabled": False, "emailPasswordEnabled": False})
            else:
                route.continue_()
        elif u.hostname == "raw.githubusercontent.com" and u.path.endswith("/TIL/blog-index.json"):
            route.fulfill(status=200, content_type="application/json", body=archive_data)
        else:
            route.abort()

    count = 0
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for width, height in [(1440, 900), (390, 844)]:
                for path, lang, kind in cases:
                    context = browser.new_context(viewport={"width": width, "height": height},
                                                  reduced_motion="reduce", service_workers="block")
                    context.route("**/*", intercept)
                    page = context.new_page()
                    page.set_default_timeout(12000)
                    try:
                        response = page.goto(origin + path, wait_until="domcontentloaded")
                        assert response and response.ok, path
                        expect(page.locator("html")).to_have_attribute("lang", lang)
                        nav = page.locator(".primary-nav")
                        expect(nav).to_have_count(1)
                        if width < 681:
                            toggle = page.locator(".menu-toggle")
                            expect(toggle).to_be_visible()
                            toggle.click()
                            expect(toggle).to_have_attribute("aria-expanded", "true")
                            expect(nav).to_be_visible()
                            toggle.click()
                            expect(toggle).to_have_attribute("aria-expanded", "false")
                        else:
                            expect(nav).to_be_visible()
                        if kind in ("home", "generated"):
                            expect(nav.locator("[data-community-link]")).to_have_count(1)
                            expect(nav.locator("[data-member-auth-link]")).to_have_count(1)
                        if kind in ("home", "archive", "generated", "manual"):
                            launcher = page.locator(".sss-assistant-launcher")
                            expect(launcher).to_have_count(1, timeout=20000)
                            expect(launcher).to_be_visible()
                            launcher.click()
                            expect(launcher).to_have_attribute("aria-expanded", "true")
                            expect(page.locator("#sss-assistant-panel")).to_be_visible()
                            launcher.click()
                            expect(launcher).to_have_attribute("aria-expanded", "false")
                        if kind == "archive":
                            search = page.locator("#post-search")
                            expect(search).to_be_visible()
                            expect(page.locator("#post-list a.post-item").first).to_be_visible()
                            expect(page.locator("#tag-filters button").first).to_be_visible()
                            search.fill("zzzz-no-match-regression-98765")
                            expect(page.locator("#post-list a.post-item")).to_have_count(0)
                            search.fill("")
                            expect(page.locator("#post-list a.post-item").first).to_be_visible()
                        count += 1
                        print(f"PASS {width}px {path} ({kind})", flush=True)
                    finally:
                        context.close()
            browser.close()
        print(f"Browser smoke tests passed: {count} page/viewport combinations", flush=True)
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("site_dir", type=Path)
    run(parser.parse_args().site_dir.resolve())
