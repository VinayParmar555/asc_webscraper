"""Step 2: crawl the Running Courses pages and save the raw HTML to output/raw/.

Walks three levels, the same way you would by clicking:
    menu "Running Courses"  ->  department list  ->  each department's course list
                                                 ->  each distinct course's detail page

Raw HTML is saved so parsing can be repeated offline (python parse.py). Re-running skips
every page that is already saved, so an interrupted crawl just continues.

Pages are opened inside the portal's own content frame with a Referer, like a click would.
Requests go out one at a time with a delay. If the portal ever answers "Invalid Access" the
crawl stops at once instead of retrying.

Examples:
    python crawl.py --depts AE CS DH --limit-courses 10    # small test first
    python crawl.py --all                                  # everything (resumes if interrupted)
    python crawl.py --all --lists-only                     # only the department course lists
"""
import argparse
import json
import random
import re
import sys
import time
from urllib.parse import quote, urljoin

from common import ASC_RE, BASE, OUT, START_URL, login, needs_login, open_session, settle, sync_playwright
from common import PWTimeout
from parse import parse_course_list, parse_departments

RAW = OUT / "raw"
LISTS = RAW / "lists"
COURSES = RAW / "courses"
DETAIL_URL = BASE + "/academic/CourseRegistration/Common/crsedetail.jsp?ccd={}&view="


class AccessBlocked(Exception):
    """The portal answered 'Attempt Logged! Invalid Access.'"""


class SessionExpired(Exception):
    pass


def safe_name(s):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", s).strip("_")


def frame_by_name(page, name):
    for fr in page.frames:
        if fr.name == name:
            return fr
    return None


def check_page(page, html):
    if "Attempt Logged" in html or "Invalid Access" in html:
        raise AccessBlocked()
    if not ASC_RE.match(page.url) or needs_login(page, wait_ms=0):
        raise SessionExpired()


def open_dept_page(page):
    """Click through the left menu to 'Running Courses' and return the department list HTML."""
    left = frame_by_name(page, "leftPage")
    if left is None:
        raise SystemExit("Menu frame 'leftPage' not found. Is the portal layout different today?")

    link = left.locator("a[href*='allDept.jsp']")
    # The menu is a collapsible tree, so the link may not exist until its parents are opened
    for label in ("Academic", "All About Courses"):
        if link.count():
            break
        node = left.locator("a", has_text=label)
        if node.count():
            node.first.evaluate("el => el.click()")
            page.wait_for_timeout(700)
    if link.count():
        link.first.evaluate("el => el.click()")
    else:
        input("Could not find the 'Running Courses' menu link. Click it yourself in the browser, "
              "wait for the department list, then press Enter here... ")

    end = time.time() + 30
    right = None
    while time.time() < end:
        right = frame_by_name(page, "rightPage")
        if right is not None and "allDept.jsp" in right.url:
            break
        page.wait_for_timeout(300)
    else:
        raise SystemExit("The department list did not open in the content frame.")

    settle(page)
    right.wait_for_selector("a[href*='RunningCourses.jsp']", timeout=20000)
    html = right.content()
    check_page(page, html)
    return html


def load(page, url, ready_selector=None, retries=2):
    """Open url in the content frame (Referer = the page shown there now) and return its HTML."""
    last = None
    for attempt in range(retries + 1):
        right = frame_by_name(page, "rightPage")
        try:
            ref = right.url if right.url.startswith("http") else None
            right.goto(url, wait_until="domcontentloaded", referer=ref)
            if ready_selector:
                try:
                    right.wait_for_selector(ready_selector, timeout=20000)
                except PWTimeout:
                    pass  # e.g. an error page; check_page / the caller decides what it is
            html = right.content()
            check_page(page, html)
            return html
        except (AccessBlocked, SessionExpired):
            raise
        except Exception as e:  # network hiccup, detached frame, ...
            last = e
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"{url}: {last}")


def pick(depts, wanted):
    wanted = {w.upper() for w in wanted}
    return [
        d for d in depts
        if d["deptcd"].upper() in wanted or d["deptcd"].split(",")[0].strip().upper() in wanted
    ]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--depts", nargs="+", metavar="CODE", help="only these departments, e.g. AE CS (first prefix code)")
    ap.add_argument("--all", action="store_true", help="crawl every department")
    ap.add_argument("--year", type=int, help="academic year, e.g. 2026 (default: what the portal shows)")
    ap.add_argument("--semester", type=int, help="1 autumn, 2 spring, 3 summer, 4 winter (default: portal's)")
    ap.add_argument("--limit-courses", type=int, default=None, help="fetch at most N course detail pages (for tests)")
    ap.add_argument("--lists-only", action="store_true", help="skip the course detail pages")
    ap.add_argument("--delay", type=float, default=1.5, help="seconds between requests (plus a little jitter)")
    ap.add_argument("--refresh", action="store_true", help="fetch again even if already saved")
    ap.add_argument("--headless", action="store_true")
    args = ap.parse_args()
    if not args.depts and not args.all:
        sys.exit("Pick departments with --depts AE CS ... for a test, or use --all for the full crawl.")

    LISTS.mkdir(parents=True, exist_ok=True)
    COURSES.mkdir(parents=True, exist_ok=True)

    def pause():
        time.sleep(args.delay + random.uniform(0, 0.5))

    fetched = failed = 0
    failures = []

    with sync_playwright() as p:
        browser, ctx, page = open_session(p, headless=args.headless)

        def get(url, selector=None):
            """load() that logs in again once if the session expired."""
            try:
                return load(page, url, selector)
            except SessionExpired:
                print("Session expired, logging in again...")
                login(page)
                page.goto(START_URL, wait_until="domcontentloaded")
                settle(page)
                open_dept_page(page)
                return load(page, url, selector)

        try:
            # Level 1: department list (opened through the menu, like a click)
            try:
                dept_html = open_dept_page(page)
            except SessionExpired:
                login(page)
                page.goto(START_URL, wait_until="domcontentloaded")
                settle(page)
                dept_html = open_dept_page(page)
            (RAW / "departments.html").write_text(dept_html, encoding="utf-8")
            depts = parse_departments(dept_html)
            if not depts:
                sys.exit("No departments found on the department list page.")
            (RAW / "departments.json").write_text(json.dumps(depts, indent=2, ensure_ascii=False), "utf-8")
            print(f"Department list: {len(depts)} departments")

            selected = depts if args.all else pick(depts, args.depts)
            if not selected:
                sys.exit(f"No department matches {args.depts}. Available: " + ", ".join(d["deptcd"] for d in depts))

            # Level 2: course list of each department
            codes = {}  # course code -> detail page URL (first one seen)
            for i, d in enumerate(selected, 1):
                url = urljoin(BASE, d["href"])
                if args.year:
                    url = re.sub(r"year=\d+", f"year={args.year}", url)
                if args.semester:
                    url = re.sub(r"semester=\d+", f"semester={args.semester}", url)
                ym = re.search(r"year=(\d+)&semester=(\d+)", url)
                tag = f"{ym.group(1)}_{ym.group(2)}" if ym else "x"
                f = LISTS / f"{safe_name(d['deptcd'])}_{tag}.html"

                if f.exists() and not args.refresh:
                    html = f.read_text("utf-8")
                    note = "saved"
                else:
                    try:
                        html = get(url, "#myTable_wrapper")
                    except RuntimeError as e:
                        failed += 1
                        failures.append(str(e))
                        print(f"[dept {i}/{len(selected)}] {d['deptcd']}: FAILED ({e})")
                        continue
                    f.write_text(html, encoding="utf-8")
                    fetched += 1
                    note = "fetched"
                    pause()

                meta, rows = parse_course_list(html)
                for r in rows:
                    codes.setdefault(r["course_code"], r["detail_href"])
                distinct = len({r["course_code"] for r in rows})
                warn = ""
                if d["course_count"] is not None and d["course_count"] != distinct:
                    warn = f"  <-- portal says {d['course_count']} distinct courses"
                print(f"[dept {i}/{len(selected)}] {d['deptcd']}: {len(rows)} rows, {distinct} distinct codes ({note}){warn}")

            print(f"\n{len(codes)} distinct course codes across {len(selected)} departments")
            if args.lists_only:
                return

            # Level 3: each distinct course detail page, once
            todo = sorted(codes)
            if args.limit_courses:
                todo = todo[: args.limit_courses]
            for i, code in enumerate(todo, 1):
                f = COURSES / (safe_name(code) + ".html")
                if f.exists() and not args.refresh:
                    continue
                try:
                    html = get(DETAIL_URL.format(quote(code)), "table")
                except RuntimeError as e:
                    failed += 1
                    failures.append(str(e))
                    print(f"[course {i}/{len(todo)}] {code}: FAILED")
                    continue
                if "Course Name" not in html:
                    failed += 1
                    failures.append(f"{code}: unexpected page")
                    print(f"[course {i}/{len(todo)}] {code}: unexpected page, not saved")
                    continue
                f.write_text(html, encoding="utf-8")
                fetched += 1
                print(f"[course {i}/{len(todo)}] {code}")
                pause()

        except AccessBlocked:
            print("\nSTOPPED: the portal answered 'Invalid Access'. Not retrying. "
                  "Wait a while, then re-run (finished pages are kept), or check the portal in a browser.")
            sys.exit(2)
        finally:
            try:
                ctx.storage_state(path="auth.json")
            except Exception:
                pass
            browser.close()
            print(f"\nDone. {fetched} pages fetched, {failed} failed -> {RAW}")
            for msg in failures[:20]:
                print("  failed:", msg)


if __name__ == "__main__":
    main()
