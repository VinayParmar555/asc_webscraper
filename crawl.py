"""Step 2: crawl the Running Courses pages and save the raw HTML to output/raw/.

Walks three levels, the same way you would by clicking:
    menu "Running Courses"  ->  department list  ->  each department's course list
                                                 ->  each distinct course's detail page

Raw HTML is saved so parsing can be repeated offline (python parse.py). Re-running skips
every page that is already saved, so an interrupted crawl just continues.

When the crawl finishes normally, pandoc converts every saved course page and adds it to one
Markdown file, output/raw/courses/combined.md. Each page's html is then deleted, but only once
its markdown has been written and checked against the page (--keep-html keeps the html).
Courses already in combined.md count as done, so a re-run does not fetch them again.
Skip the conversion with --no-markdown; run it alone, without logging in, with --markdown-only.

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
import shutil
import subprocess
import sys
import time
from urllib.parse import quote, urljoin

from common import ASC_RE, BASE, OUT, START_URL, login, needs_login, open_session, settle, sync_playwright
from common import PWTimeout
from parse import (
    DETAIL_KEYS,
    parse_course_detail,
    parse_course_list,
    parse_course_markdown,
    parse_departments,
    split_combined,
)
from textfix import clean_markdown, fix_html

RAW = OUT / "raw"
LISTS = RAW / "lists"
COURSES = RAW / "courses"
COMBINED = COURSES / "combined.md"
DETAIL_URL = BASE + "/academic/CourseRegistration/Common/crsedetail.jsp?ccd={}&view="


class AccessBlocked(Exception):
    """The portal answered 'Attempt Logged! Invalid Access.'"""


class SessionExpired(Exception):
    pass


def safe_name(s):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", s).strip("_")


def course_number(code):
    """'CE 410' or 'CE410' -> 410, or None if the code has no number."""
    m = re.match(r"[A-Za-z]+\s*(\d+)", code.strip())
    return int(m.group(1)) if m else None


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


def read_combined():
    """combined.md -> {course code: markdown}  ({} if it does not exist yet)."""
    return split_combined(COMBINED.read_text("utf-8")) if COMBINED.exists() else {}


def html_to_markdown(pandoc, html_text):
    """Same as:  pandoc page.html -f html -t gfm  (the page is passed on stdin)."""
    r = subprocess.run([pandoc, "-f", "html", "-t", "gfm"], input=html_text.encode("utf-8"), capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode("utf-8", "replace").strip())
    return r.stdout.decode("utf-8").replace("\r\n", "\n")


def _norm(s):
    return re.sub(r"\W+", "", s or "").lower()


def markdown_matches_page(page, md):
    """True if reading the markdown back gives the same course data as the html page."""
    return all(_norm(page[k]) == _norm(md[k]) for k in DETAIL_KEYS)


DEPT_DIR = OUT / "courses_by_dept"


def write_dept_files(sections):
    """One Markdown file per course-code prefix (AE.md, ME.md, ...) from {course code: markdown}."""
    names = {}  # prefix -> department name, from the department list if it was crawled
    dj = RAW / "departments.json"
    if dj.exists():
        for d in json.loads(dj.read_text("utf-8")):
            for pre in d["deptcd"].split(","):
                names.setdefault(pre.strip().upper(), d["name"])

    groups = {}
    for code in sections:
        m = re.match(r"[A-Za-z]+", code.strip())
        groups.setdefault(m.group().upper() if m else "OTHER", []).append(code)

    DEPT_DIR.mkdir(parents=True, exist_ok=True)
    for old in DEPT_DIR.glob("*.md"):  # rebuilt from the full combined.md every time
        old.unlink()
    for pre, codes in sorted(groups.items()):
        title = f"# {pre} - {names[pre]}" if pre in names else f"# {pre}"
        body = "".join(f"<!-- course: {c} -->\n{sections[c]}\n" for c in sorted(codes))
        with open(DEPT_DIR / f"{pre}.md", "w", encoding="utf-8", newline="\n") as fh:
            fh.write(f"{title}\n\n{len(codes)} courses\n\n{body}")
    print(f"Wrote {len(groups)} department files -> {DEPT_DIR}")


def build_combined_markdown(keep_html=False):
    """Convert the saved course pages with pandoc and add them to output/raw/courses/combined.md

    For each page this is:  pandoc page.html -f html -t gfm   (pages go through stdin one at a
    time, so thousands of files never hit the Windows command-line length limit).
    Every course in combined.md starts with an invisible marker line  <!-- course: AE 152 -->
    so a later run can skip it, replace it (--refresh) or read it (parse.py).

    A page's html is deleted only after its markdown was written to combined.md AND reading the
    markdown back gives the same fields as the html. Anything else keeps its html.
    """
    pandoc = shutil.which("pandoc")
    if not pandoc:
        print("\npandoc not found on PATH, so combined.md was not updated and no html was deleted. "
              "See the pandoc install steps in README.md, then run: python crawl.py --markdown-only")
        return
    files = sorted(COURSES.glob("*.html"))
    if not files:
        print("\nNo course pages waiting to be converted.")
        write_dept_files(read_combined())
        return

    print(f"\nConverting {len(files)} course pages to Markdown with pandoc...")
    sections = read_combined()
    safe_to_delete = []
    for i, f in enumerate(files, 1):
        html = fix_html(f.read_text("utf-8"))
        page = parse_course_detail(html)
        code = page["course_code"] or f.stem
        try:
            md = clean_markdown(html_to_markdown(pandoc, html))
        except Exception as e:
            print(f"  pandoc failed on {f.name}, html kept: {e}")
            continue
        sections[code] = md.strip() + "\n"
        if not keep_html:
            if markdown_matches_page(page, parse_course_markdown(md, code)):
                safe_to_delete.append(f)
            else:
                print(f"  {f.name}: the markdown does not match the page exactly, html kept")
        if i % 100 == 0:
            print(f"  {i}/{len(files)}")

    if not sections:
        return
    text = "".join(f"<!-- course: {c} -->\n{sections[c]}\n" for c in sorted(sections))
    tmp = COMBINED.with_name("combined.md.tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    tmp.replace(COMBINED)
    print(f"Wrote {COMBINED} ({len(sections)} courses)")
    write_dept_files(sections)

    for f in safe_to_delete:  # only after combined.md is safely written
        f.unlink()
    if safe_to_delete:
        print(f"Deleted {len(safe_to_delete)} html pages that are now in combined.md")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--depts", nargs="+", metavar="CODE", help="only these departments, e.g. AE CS (first prefix code)")
    ap.add_argument("--all", action="store_true", help="crawl every department")
    ap.add_argument("--year", type=int, help="academic year, e.g. 2026 (default: what the portal shows)")
    ap.add_argument("--semester", type=int, help="1 autumn, 2 spring, 3 summer, 4 winter (default: portal's)")
    ap.add_argument("--limit-courses", type=int, default=None, help="fetch at most N course detail pages (for tests)")
    ap.add_argument("--min-level", type=int, default=None, help="only fetch courses whose number is at least this, e.g. 400")
    ap.add_argument("--lists-only", action="store_true", help="skip the course detail pages")
    ap.add_argument("--delay", type=float, default=1.5, help="seconds between requests (plus a little jitter)")
    ap.add_argument("--refresh", action="store_true", help="fetch again even if already saved")
    ap.add_argument("--no-markdown", action="store_true", help="do not run pandoc at the end (combined.md)")
    ap.add_argument("--markdown-only", action="store_true", help="only run pandoc on the pages already saved (no crawling)")
    ap.add_argument("--keep-html", action="store_true", help="keep the course html pages after converting them to combined.md")
    ap.add_argument("--headless", action="store_true")
    args = ap.parse_args()
    if args.markdown_only:
        build_combined_markdown(keep_html=args.keep_html)
        return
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
            if args.min_level:
                todo = [c for c in todo if (n := course_number(c)) is not None and n >= args.min_level]
                print(f"--min-level {args.min_level}: {len(todo)} of {len(codes)} courses")
            if args.limit_courses:
                todo = todo[: args.limit_courses]
            done = {safe_name(c) for c in read_combined()}  # already converted to combined.md (html deleted)
            for i, code in enumerate(todo, 1):
                f = COURSES / (safe_name(code) + ".html")
                if (f.exists() or safe_name(code) in done) and not args.refresh:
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

    # Crawl finished normally (not blocked, not --lists-only): turn the saved pages into Markdown
    if not args.no_markdown:
        build_combined_markdown(keep_html=args.keep_html)

if __name__ == "__main__":
    main()
