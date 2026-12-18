"""Step 1: login, then dump page HTML + screenshot + links + all JSON/XHR calls.

Run this first. It tells us how the course data is actually served,
so the crawler/parser can be tuned to the real structure.
"""
import json
import re

from common import OUT, open_session, sync_playwright


def slug(s):
    return re.sub(r"[^a-zA-Z0-9]+", "_", s)[:80]


def dump_page(page, tag, out):
    (out / f"{tag}.html").write_text(page.content(), encoding="utf-8")
    page.screenshot(path=str(out / f"{tag}.png"), full_page=True)
    links = page.eval_on_selector_all(
        "a[href]", "els => els.map(e => ({text: e.innerText.trim(), href: e.href}))"
    )
    (out / f"{tag}_links.json").write_text(
        json.dumps(links, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print(f"[{tag}] url={page.url} | {len(links)} links saved")


def main():
    out = OUT / "explore"
    net = out / "network"
    net.mkdir(parents=True, exist_ok=True)
    calls = []

    def on_response(resp):
        try:
            ct = resp.headers.get("content-type", "")
            if resp.request.resource_type not in ("xhr", "fetch") and "json" not in ct:
                return
            body = resp.body()
            i = len(calls)
            ext = "json" if "json" in ct else "txt"
            fn = f"{i:03d}_{resp.request.method}_{slug(resp.url)}.{ext}"
            (net / fn).write_bytes(body)
            calls.append(
                {"i": i, "method": resp.request.method, "status": resp.status,
                 "url": resp.url, "content_type": ct, "file": fn}
            )
        except Exception:
            pass  # redirects / aborted requests have no body

    with sync_playwright() as p:
        browser, ctx, page = open_session(p, headless=False, on_response=on_response)
        dump_page(page, "acadmenu", out)

        input(
            "\nAb browser mein khud us page pe jao jahan course list / descriptions dikhte hain,"
            "\nphir yahan Enter dabao (us page ka bhi dump ban jayega)... "
        )
        dump_page(page, "manual", out)
        (out / "network_index.json").write_text(json.dumps(calls, indent=2), encoding="utf-8")
        print(f"\n{len(calls)} XHR/JSON calls captured -> {net}")
        browser.close()


if __name__ == "__main__":
    main()
