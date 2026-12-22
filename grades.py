"""Grade statistics scraper (manual.png = form, manual2.png = result page).

Course codes `output/courses_by_dept/*.md` ke `<!-- course: ME 104 -->` markers se aate hain.
Har (course, year, semester) ke liye ye GET hit karta hai:
    /academic/Grading/statistics/gradstatforcrse.jsp?year=2026&semester=1&txtcrsecode=ME+781&submit=SUBMIT

Result page par pehli table poore course ki hoti hai, uske baad section-wise tables
("Total Grades Given for section M are") aati hain. Sirf poore course ki table li jaati hai.

Output: output/grades.csv (wide: AA, AB, ... columns), output/grades.json,
output/grades_by_dept/<DEPT>_grade.md (e.g. ME_grade.md, AE_grade.md)
Resume supported (output/grades_cache.json). Ctrl+C ya "Invalid Access" par bhi cache save hota hai.

Examples:
    python grades.py --dept ME --years 2025 2026
    python grades.py --years 2024 2025 2026 --semesters 1 2
    python grades.py --export-only          # cache se csv/json/md dobara banao, portal ko hit kiye bina
"""
import argparse
import csv
import json
import random
import re
import time
from urllib.parse import urlencode

from bs4 import BeautifulSoup
from playwright.sync_api import TimeoutError as PWTimeout

from common import (
    ASC_RE, OUT, START_URL, login, needs_login, open_session, settle, sync_playwright,
)

STAT_URL = "https://asc.iitb.ac.in/academic/Grading/statistics/gradstatforcrse.jsp"
COURSE_RE = re.compile(r"<!--\s*course:\s*(.+?)\s*-->")
GRADE_RE = re.compile(r"^[A-Z]{2}$")
CACHE = OUT / "grades_cache.json"
GRADE_LINK = "a:has-text('Grading Statistics')"  # link in the left menu frame
PARSER_VERSION = 2  # v1 mixed the section tables into the course totals


def load_codes(depts):
    codes = []
    for md in sorted((OUT / "courses_by_dept").glob("*.md")):
        if depts and md.stem.upper() not in depts:
            continue
        found = COURSE_RE.findall(md.read_text("utf-8"))
        codes += [re.sub(r"\s+", " ", c).strip() for c in found]
    return list(dict.fromkeys(codes))


def level(code):
    """'ME 104' -> 100, 'ME 781' -> 700, 'CH 5001' -> 500."""
    m = re.search(r"\d+", code)
    return int(m.group()[:3]) // 100 * 100 if m else 0


def _clean(text):
    return re.sub(r"\s+", " ", text or "").strip()


def parse(html):
    """Result page -> {'found': bool, 'name': str, 'total': int, 'grades': {AA: n, ...}, 'v': 2}.

    The page has one grade table for the whole course ("Total Grades Given for  are") and, for
    courses with sections, more tables ("Total Grades Given for section M are"). Only the
    whole-course table is read; the section tables are ignored.
    """
    soup = BeautifulSoup(html, "lxml")

    name = ""
    for tr in soup.find_all("tr"):
        cells = tr.find_all(["th", "td"], recursive=False)
        if len(cells) == 2 and _clean(cells[0].get_text(" ")) == "Course Name":
            name = _clean(cells[1].get_text(" "))
            break

    total, grades, saw_section_table = None, {}, False
    for table in soup.find_all("table"):
        head = table.find("th")
        # innermost table only: the wrapper tables around it also "contain" this th
        if head is None or head.find_parent("table") is not table:
            continue
        head_text = _clean(head.get_text(" "))
        if not head_text.startswith("Total Grades Given"):
            continue
        if "section" in head_text.lower():
            saw_section_table = True
            continue
        if grades:  # a second whole-course table is not expected; keep the first
            continue
        header_total = None
        for tr in table.find_all("tr"):
            cells = tr.find_all(["th", "td"], recursive=False)
            if len(cells) != 2:
                continue
            label = _clean(cells[0].get_text(" "))
            value = _clean(cells[1].get_text(" "))
            if not value.isdigit():
                continue
            if label.startswith("Total Grades Given"):
                header_total = int(value)
            elif label == "Total":
                total = int(value)
            elif GRADE_RE.match(label):
                grades[label] = int(value)
        if total is None:
            total = header_total

    return {
        "found": bool(grades),
        "name": name,
        "total": total,
        "grades": grades,
        "v": PARSER_VERSION,
        "sections_only": saw_section_table and not grades,
    }


class AccessBlocked(Exception):
    """The portal answered 'Attempt Logged! Invalid Access.'"""


class SessionExpired(Exception):
    """Portal bounced us to /acadmenu or to a login page."""


def frame_by_name(page, name):
    for fr in page.frames:
        if fr.name == name:
            return fr
    return None


def open_grading_form(page):
    """Click Academic > All About Courses > Grading Statistics in the left menu, like a user.

    The portal only accepts grade requests that come from inside its content frame
    ('rightPage') after this click; a plain ctx.request.get() is redirected to /acadmenu.
    Returns the form page URL (used as Referer for every later request).
    """
    left = frame_by_name(page, "leftPage")
    if left is None:
        raise SystemExit("Menu frame 'leftPage' not found. Is the portal layout different today?")

    link = left.locator(GRADE_LINK)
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
        input("Could not find 'Grading Statistics' in the menu. Click it yourself in the browser "
              "(Academic > All About Courses > Grading Statistics), wait for the form, then press Enter here... ")

    end = time.time() + 30
    right = None
    while time.time() < end:
        right = frame_by_name(page, "rightPage")
        if right is not None and "gradstatistics.jsp" in right.url:
            break
        page.wait_for_timeout(300)
    else:
        raise SystemExit("The Grading Statistics form did not open in the content frame.")

    settle(page)
    right.wait_for_selector("form[name=gradestat]", timeout=20000)
    return right.url


def load_result(page, form_url, params):
    """Open the result URL inside the content frame (Referer = the form page) and return its HTML."""
    right = frame_by_name(page, "rightPage")
    if right is None:
        raise SessionExpired()
    url = f"{STAT_URL}?{urlencode(params)}"
    right.goto(url, wait_until="domcontentloaded", referer=form_url)
    try:
        right.wait_for_selector("#grades", timeout=8000)
    except PWTimeout:
        pass  # no-data / error page: the caller decides what it is
    html = right.content()
    if "Attempt Logged" in html or "Invalid Access" in html:
        raise AccessBlocked()
    redirected = "acadmenu" in right.url or ("refresh" in html.lower() and "acadmenu" in html)
    if redirected or not ASC_RE.match(page.url) or needs_login(page, wait_ms=0):
        raise SessionExpired()
    return html


def fetch(page, state, code, year, sem):
    params = {"year": year, "semester": sem, "txtcrsecode": code, "submit": "SUBMIT"}
    last = None
    for attempt in range(3):
        try:
            return load_result(page, state["form_url"], params)
        except SessionExpired as e:
            last = e
            if attempt == 2:
                break
            print("Session / frame state lost, reopening the Grading Statistics form...")
            if not ASC_RE.match(page.url) or needs_login(page, wait_ms=0):
                login(page)
            page.goto(START_URL, wait_until="domcontentloaded")
            settle(page)
            state["form_url"] = open_grading_form(page)
        except AccessBlocked:
            raise
        except Exception as e:  # network hiccup, detached frame, ...
            last = e
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"fetch failed: {code} {year} sem{sem} ({last!r})")


def load_cache():
    """Read the cache and drop results written by the old parser that mixed in section tables.

    Those entries have a total that is not the sum of their grades (the last 'Total' row on the
    page, a section's, overwrote the course total). They are removed so they get fetched again.
    """
    cache = json.loads(CACHE.read_text("utf-8")) if CACHE.exists() else {}
    stale = [
        k for k, d in cache.items()
        if d.get("found") and d.get("v") != PARSER_VERSION and sum(d["grades"].values()) != d["total"]
    ]
    for k in stale:
        del cache[k]
    return cache, len(stale)


def save_outputs(cache):
    rows, grade_cols = [], set()
    for key, d in cache.items():
        if not d["found"]:
            continue
        code, year, sem = key.split("|")
        rows.append({"course_code": code, "year": year, "semester": sem,
                     "course_name": d["name"], "total": d["total"], **d["grades"]})
        grade_cols |= set(d["grades"])
    cols = ["course_code", "year", "semester", "course_name", "total"] + sorted(grade_cols)
    with open(OUT / "grades.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
    (OUT / "grades.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False), "utf-8")

    # markdown: har department ki alag file (ME_grade.md, AE_grade.md, ...)
    by_dept = {}
    for r in rows:
        code = r["course_code"]
        dept = re.match(r"[A-Z]*", code).group() or "OTHER"
        by_dept.setdefault(dept, {}).setdefault(code, []).append(r)
    gcols = sorted(grade_cols)
    md_dir = OUT / "grades_by_dept"
    md_dir.mkdir(parents=True, exist_ok=True)
    for dept, by_code in by_dept.items():
        lines = [f"# {dept} grade statistics", ""]
        for code in sorted(by_code):
            rs = sorted(by_code[code], key=lambda r: (r["year"], r["semester"]), reverse=True)
            lines += [
                f"## {code} - {rs[0]['course_name']}",
                "",
                "| Year | Sem | Total | " + " | ".join(gcols) + " |",
                "|" + "---|" * (3 + len(gcols)),
            ]
            for r in rs:
                counts = " | ".join(str(r.get(g, 0)) for g in gcols)
                lines.append(f"| {r['year']} | {r['semester']} | {r['total']} | {counts} |")
            lines.append("")
        (md_dir / f"{dept}_grade.md").write_text("\n".join(lines), "utf-8")
    return len(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--years", nargs="+", default=["2025", "2026"])
    ap.add_argument("--semesters", nargs="+", default=["1", "2"], help="1, 2 ya 5 (Project)")
    ap.add_argument("--dept", nargs="*", default=None, help="e.g. ME CE (md file ke naam)")
    ap.add_argument("--min-level", type=int, default=None, help="e.g. 400 -> sirf 400+ level courses")
    ap.add_argument("--max-level", type=int, default=None, help="e.g. 400 -> sirf 400 tak")
    ap.add_argument("--delay", type=float, default=1.0,
                    help="seconds between requests (random 0-50%% extra is added); old default was 0.3")
    ap.add_argument("--limit", type=int, default=None, help="sirf pehle N courses (test ke liye)")
    ap.add_argument("--export-only", action="store_true",
                    help="cache se grades.csv/json/md banao, portal ko koi request nahi")
    ap.add_argument("--headless", action="store_true")
    args = ap.parse_args()

    cache, dropped = load_cache()
    if dropped:
        print(f"{dropped} cached results came from the old parser (section tables mixed in); "
              "they are dropped and will be fetched again.")

    if args.export_only:
        if not cache:
            raise SystemExit("Cache khaali hai (output/grades_cache.json). Pehle python grades.py chalao.")
        n = save_outputs(cache)
        print(f"{n} (course, year, sem) records -> output/grades_by_dept/, grades.csv, grades.json (no requests made)")
        if dropped:
            print(f"Note: {dropped} stale entries are left out. Run without --export-only to fetch them again.")
        return

    codes = load_codes({d.upper() for d in args.dept} if args.dept else None)
    if args.min_level is not None:
        codes = [c for c in codes if level(c) >= args.min_level]
    if args.max_level is not None:
        codes = [c for c in codes if level(c) <= args.max_level]
    if args.limit:
        codes = codes[: args.limit]
    if not codes:
        raise SystemExit("Koi course code nahi mila (output/courses_by_dept/*.md check karo).")

    jobs = [(c, y, s) for c in codes for y in args.years for s in args.semesters]
    todo = [j for j in jobs if f"{j[0]}|{j[1]}|{j[2]}" not in cache]
    print(f"{len(codes)} courses x {len(args.years)} years x {len(args.semesters)} sems = {len(jobs)} requests, "
          f"{len(jobs) - len(todo)} already cached, {len(todo)} to fetch")

    stopped = None
    done = 0
    with sync_playwright() as p:
        browser, ctx, page = open_session(p, headless=args.headless)
        try:
            # The portal only serves grade pages requested from inside its content frame,
            # so open the form through the menu once and reuse it as the Referer.
            state = {"form_url": open_grading_form(page)}
            for i, (code, year, sem) in enumerate(todo, 1):
                key = f"{code}|{year}|{sem}"
                try:
                    html = fetch(page, state, code, year, sem)
                    if "Course wise Statistics" not in html:
                        # Unexpected page (login/error/etc.): keep it for inspection, don't cache
                        (OUT / "debug_last.html").write_text(html, "utf-8")
                        print(f"[warn] unexpected page for {key} -> output/debug_last.html")
                        continue
                    result = parse(html)
                    if result["sections_only"]:
                        (OUT / "debug_last.html").write_text(html, "utf-8")
                        print(f"[warn] {key}: only section tables found, not cached -> output/debug_last.html")
                        continue
                    if result["found"] and sum(result["grades"].values()) != result["total"]:
                        (OUT / "debug_last.html").write_text(html, "utf-8")
                        print(f"[warn] {key}: grades add up to {sum(result['grades'].values())} "
                              f"but total is {result['total']} -> output/debug_last.html")
                    cache[key] = result
                except AccessBlocked:
                    stopped = ("The portal answered 'Invalid Access'. Stopping now without retrying; "
                               "finished results are saved. Wait a while, then run again.")
                    break
                except Exception as e:
                    print(f"[skip] {key} -> {e}")
                    continue
                done += 1
                if cache[key]["found"]:
                    print(f"[{i}/{len(todo)}] {key}: total={cache[key]['total']}")
                if done % 25 == 0:
                    CACHE.write_text(json.dumps(cache, ensure_ascii=False), "utf-8")
                time.sleep(args.delay * random.uniform(1.0, 1.5))
        except KeyboardInterrupt:
            stopped = "Interrupted. Finished results are saved; run the same command again to continue."
        finally:
            CACHE.write_text(json.dumps(cache, ensure_ascii=False), "utf-8")
            browser.close()

    n = save_outputs(cache)
    print(f"\n{n} (course, year, sem) records -> output/grades_by_dept/, grades.csv, grades.json")
    if stopped:
        print(stopped)
        raise SystemExit(2)


if __name__ == "__main__":
    main()
