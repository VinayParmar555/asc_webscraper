"""Grade statistics scraper (manual.png = form, manual2.png = result page).

Course codes come from the `<!-- course: ME 104 -->` markers in `output/courses_by_dept/*.md`.
For each (course, year, semester) the script sends this GET request:
    /academic/Grading/statistics/gradstatforcrse.jsp?year=2026&semester=1&txtcrsecode=ME+781&submit=SUBMIT

The result page has separate tables: one with no section name ("Total Grades Given for  are")
and one per section ("... for section S1 are"). All tables are added up except section M.

Output: output/grades.csv (wide: AA, AB, ... columns), output/grades.json,
output/grades_by_dept/<DEPT>_grade.md (e.g. ME_grade.md, AE_grade.md)
Each course heading shows its slot from the newest course lists saved by crawl.py (output/raw/lists/).
Resume is supported (output/grades_cache.json). The cache is also saved on Ctrl+C or "Invalid Access".

Examples:
    python grades.py --dept ME --years 2025 2026
    python grades.py --years 2024 2025 2026 --semesters 1 2
    python grades.py --export-only          # rebuild csv/json/md from the cache without hitting the portal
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
from parse import parse_course_list

STAT_URL = "https://asc.iitb.ac.in/academic/Grading/statistics/gradstatforcrse.jsp"
COURSE_RE = re.compile(r"<!--\s*course:\s*(.+?)\s*-->")
GRADE_RE = re.compile(r"^[A-Z]{2}$")
CACHE = OUT / "grades_cache.json"
GRADE_LINK = "a:has-text('Grading Statistics')"  # link in the left menu frame
PARSER_VERSION = 3  # v1 mixed tables, v2 dropped every section; older results are fetched again
SKIP_SECTIONS = {"M"}
DAY_SLOT_RE = re.compile(r"^(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)-([A-Z0-9]+)-")


def slot_labels(cell):
    """Slot column of a course list row -> {'11'}, or {'L1', 'L3'} for lab blocks."""
    parts = [p.strip() for p in cell.split("|") if p.strip()]
    blocks = [m.group(1) for p in parts if (m := DAY_SLOT_RE.match(p))]
    head = next((p for p in parts if not DAY_SLOT_RE.match(p)), "")
    if head.isdigit():
        return {head}
    if head:  # 'L' (lab) or 'X': the exact block is in the day entries, e.g. L1, X2
        return {b for b in blocks if b.startswith(head)} or {head}
    return {re.sub(r"(?<=\d)[A-C]$", "", b) for b in blocks}


def load_slots():
    """{course code: '11' or 'L1, L3'} from the newest semester's course lists saved by crawl.py."""
    terms = {}
    for f in (OUT / "raw" / "lists").glob("*.html"):
        m = re.search(r"_(\d{4})_(\d+)$", f.stem)
        if m:
            terms[f] = (int(m.group(1)), int(m.group(2)))
    slots = {}
    for f, term in terms.items():
        if term != max(terms.values()):
            continue
        for row in parse_course_list(f.read_text("utf-8"))[1]:
            slots.setdefault(row["course_code"], set()).update(slot_labels(row["slot"]))

    def natural(label):
        return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", label)]

    return {code: ", ".join(sorted(v, key=natural)) for code, v in slots.items() if v}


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
    """Result page -> {'found': bool, 'name': str, 'total': int, 'grades': {AA: n, ...}, 'v': 3}.

    The page has one grade table per group: one with no section name ("Total Grades Given for
    are") and one per section ("... for section S1 are"). The course figures are the sum of all
    of them except the sections in SKIP_SECTIONS.
    """
    soup = BeautifulSoup(html, "lxml")

    name = ""
    for tr in soup.find_all("tr"):
        cells = tr.find_all(["th", "td"], recursive=False)
        if len(cells) == 2 and _clean(cells[0].get_text(" ")) == "Course Name":
            name = _clean(cells[1].get_text(" "))
            break

    total, grades = 0, {}
    for table in soup.find_all("table"):
        head = table.find("th")
        # innermost table only: the wrapper tables around it also "contain" this th
        if head is None or head.find_parent("table") is not table:
            continue
        head_text = _clean(head.get_text(" "))
        if not head_text.startswith("Total Grades Given"):
            continue
        section = re.search(r"\bsection\s+(\S+)\s+are\b", head_text, re.I)
        if section and section.group(1).upper() in SKIP_SECTIONS:
            continue
        table_total, header_total = None, 0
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
                table_total = int(value)
            elif GRADE_RE.match(label):
                grades[label] = grades.get(label, 0) + int(value)
        total += header_total if table_total is None else table_total

    return {
        "found": bool(grades),
        "name": name,
        "total": total if grades else None,
        "grades": grades,
        "v": PARSER_VERSION,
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
    """Read the cache and drop every result with grades that an older parser wrote.

    Old results can't be trusted even when they add up (one section alone also adds up), so they
    are all removed and fetched again. "No data" entries stay.
    """
    cache = json.loads(CACHE.read_text("utf-8")) if CACHE.exists() else {}
    stale = [k for k, d in cache.items() if d.get("found") and d.get("v") != PARSER_VERSION]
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

    # markdown: a separate file per department (ME_grade.md, AE_grade.md, ...)
    by_dept = {}
    for r in rows:
        code = r["course_code"]
        dept = re.match(r"[A-Z]*", code).group() or "OTHER"
        by_dept.setdefault(dept, {}).setdefault(code, []).append(r)
    gcols = sorted(grade_cols)
    slots = load_slots()
    md_dir = OUT / "grades_by_dept"
    md_dir.mkdir(parents=True, exist_ok=True)
    for dept, by_code in by_dept.items():
        lines = [f"# {dept} grade statistics", ""]
        for code in sorted(by_code):
            rs = sorted(by_code[code], key=lambda r: (r["year"], r["semester"]), reverse=True)
            slot = f" (Slot {slots[code]})" if code in slots else ""
            name = rs[0]["course_name"] if rs else names[code]
            title = f"## {code} - {name}{slot}" if name else f"## {code}{slot}"
            if not rs:
                lines += [title, "", "No grade data.", ""]
                continue
            lines += [
                title,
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
    ap.add_argument("--semesters", nargs="+", default=["1", "2"], help="1, 2 or 5 (Project)")
    ap.add_argument("--dept", nargs="*", default=None, help="e.g. ME CE (md file names)")
    ap.add_argument("--min-level", type=int, default=None, help="e.g. 400 -> only courses at level 400 and above")
    ap.add_argument("--max-level", type=int, default=None, help="e.g. 400 -> only courses up to level 400")
    ap.add_argument("--delay", type=float, default=1.0,
                    help="seconds between requests (random 0-50%% extra is added); old default was 0.3")
    ap.add_argument("--limit", type=int, default=None, help="only the first N courses (for testing)")
    ap.add_argument("--export-only", action="store_true",
                    help="build grades.csv/json/md from the cache, no requests to the portal")
    ap.add_argument("--headless", action="store_true")
    args = ap.parse_args()

    cache, dropped = load_cache()
    if dropped:
        print(f"{dropped} cached results came from an older parser; "
              "they are dropped and will be fetched again.")

    if args.export_only:
        if not cache:
            raise SystemExit("The cache is empty (output/grades_cache.json). Run python grades.py first.")
        if not any(d["found"] for d in cache.values()):
            raise SystemExit("No up-to-date grade results in the cache, so the output files are left as they are. "
                             "Run without --export-only to fetch them.")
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
        raise SystemExit("No course codes found (check output/courses_by_dept/*.md).")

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
