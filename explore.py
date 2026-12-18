"""Step 1: login, then dump page HTML + screenshot + links + all JSON/XHR calls.

The portal is a frameset, so every frame is dumped separately
(<tag>_frame<N>_<name>.html) and all links from all frames go into <tag>_links.json.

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

    all_links, frames = [], []
    for i, fr in enumerate(page.frames):
        info = {"i": i, "name": fr.name, "url": fr.url}
        try:
            fn = f"{tag}_frame{i}_{slug(fr.name or 'main')}.html"
            (out / fn).write_text(fr.content(), encoding="utf-8")
            links = fr.eval_on_selector_all(
                "a[href]",
                "els => els.map(e => ({text: e.innerText.trim(), href: e.href,"
                " onclick: e.getAttribute('onclick')}))",
            )
            for link in links:
                link["frame"] = fr.name or "main"
            all_links.extend(links)
            info.update(file=fn, links=len(links))
        except Exception as e:  # frame detached / cross-origin
            info["error"] = str(e)
        frames.append(info)

    (out / f"{tag}_links.json").write_text(
        json.dumps(all_links, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (out / f"{tag}_frames.json").write_text(json.dumps(frames, indent=2), encoding="utf-8")
    print(f"[{tag}] url={page.url} | {len(frames)} frames | {len(all_links)} links saved")


def main():
    out = OUT / "explore"
    net = out / "network"
    net.mkdir(parents=True, exist_ok=True)
    calls, documents = [], []

    def on_response(resp):
        try:
            ct = resp.headers.get("content-type", "")
            if resp.request.resource_type == "document":
                documents.append(
                    {"url": resp.url, "status": resp.status, "frame": resp.frame.name}
                )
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

        n = 0
        while True:
            ans = input(
                "\nNavigate in the browser to the page that shows the course list / descriptions."
                "\nPress Enter to dump the current page (can be repeated for other pages),"
                " or type q + Enter to finish: "
            )
            if ans.strip().lower() == "q":
                break
            n += 1
            dump_page(page, "manual" if n == 1 else f"manual{n}", out)

        (out / "network_index.json").write_text(json.dumps(calls, indent=2), encoding="utf-8")
        (out / "documents.json").write_text(json.dumps(documents, indent=2), encoding="utf-8")
        print(f"\n{len(calls)} XHR/JSON calls and {len(documents)} page loads captured -> {out}")
        browser.close()


if __name__ == "__main__":
    main()
