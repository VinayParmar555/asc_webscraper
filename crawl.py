"""Step 2: crawl pages (after login) and save raw HTML to output/raw/.

Raw HTML saved hota hai, taaki parsing baar-baar offline ho sake (server pe load nahi).
Resume supported: dobara chalao to already-fetched pages skip ho jayenge.

Examples:
    python crawl.py --depth 2 --max-pages 100
    python crawl.py --include "course|acad" --depth 3
"""
import argparse
import hashlib
import json
import re
import time
from collections import deque
from urllib.parse import urldefrag, urlparse

from common import ASC_RE, OUT, START_URL, login, open_session, settle, sync_playwright

SKIP_EXT = re.compile(
    r"\.(pdf|jpe?g|png|gif|svg|ico|zip|rar|docx?|xlsx?|pptx?|css|js|mp4|mp3)(\?.*)?$", re.I
)
SKIP_PATH = re.compile(r"logout|signout|sign-out|logoff", re.I)
HOST = urlparse(START_URL).netloc


def norm(u):
    return urldefrag(u)[0].rstrip("/")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--depth", type=int, default=2)
    ap.add_argument("--max-pages", type=int, default=200)
    ap.add_argument("--delay", type=float, default=1.0, help="seconds between requests")
    ap.add_argument("--include", default=None, help="regex: only follow URLs matching this")
    ap.add_argument("--headless", action="store_true")
    args = ap.parse_args()
    include = re.compile(args.include, re.I) if args.include else None

    raw = OUT / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    index_path = raw / "index.json"
    index = json.loads(index_path.read_text("utf-8")) if index_path.exists() else {}

    start = norm(START_URL)
    queue, seen = deque([(start, 0)]), {start}
    fetched_now = 0

    with sync_playwright() as p:
        browser, ctx, page = open_session(p, headless=args.headless)

        while queue and len(index) < args.max_pages:
            url, depth = queue.popleft()

            if url in index:
                links = index[url]["links"]
            else:
                try:
                    page.goto(url, wait_until="domcontentloaded")
                    settle(page)
                    if not ASC_RE.match(page.url):  # session expired
                        login(page)
                        page.goto(url, wait_until="domcontentloaded")
                        settle(page)
                    html = page.content()
                    links = page.eval_on_selector_all("a[href]", "els => els.map(e => e.href)")
                except Exception as e:
                    print(f"[skip] {url} -> {e}")
                    continue

                fn = hashlib.md5(url.encode()).hexdigest()[:12] + ".html"
                (raw / fn).write_text(html, encoding="utf-8")
                index[url] = {"file": fn, "title": page.title(), "depth": depth, "links": links}
                index_path.write_text(json.dumps(index, indent=2, ensure_ascii=False), "utf-8")
                fetched_now += 1
                print(f"[{len(index)}/{args.max_pages}] d={depth} {url}  ({page.title()[:50]})")
                time.sleep(args.delay)

            if depth >= args.depth:
                continue
            for link in links:
                nl = norm(link)
                if (
                    nl not in seen
                    and urlparse(nl).netloc == HOST
                    and not SKIP_EXT.search(nl)
                    and not SKIP_PATH.search(nl)
                    and (include is None or include.search(nl))
                ):
                    seen.add(nl)
                    queue.append((nl, depth + 1))

        ctx.storage_state(path="auth.json")
        browser.close()

    print(f"\nDone. {fetched_now} naye pages fetched, total {len(index)} -> {raw}")


if __name__ == "__main__":
    main()
