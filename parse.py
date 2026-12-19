"""Step 3: parse the saved HTML / Markdown (offline) into one searchable page, output/courses.html.

Reads what crawl.py saved in output/raw/:
    departments.json      department list (prefix codes, names, counts)
    lists/*.html          one "Running Courses" list per department
    courses/*.html        one course detail page per distinct course code (until crawl.py converts
                          it into courses/combined.md and deletes it; both are read)

Writes:
    output/courses.html   one row per distinct course (credits, description, departments, ...),
                          searchable in the browser

Nothing here touches the network, so it can be re-run as often as needed.
"""
import html
import json
import re
from urllib.parse import parse_qs, urlparse

from bs4 import BeautifulSoup

from common import OUT

RAW = OUT / "raw"

# Columns of the course list table (column 0 is a running number that DataTables rewrites; skipped)
LIST_COLS = [
    "type",
    "course_code",
    "course_name",
    "course_type",
    "content_category",
    "instructors",
    "venue",
    "slot",
    "division",
    "registration_limit",
    "restrictions",
    "division_definition",
]

# Field label on the course detail page -> output key
DETAIL_FIELDS = {
    "course name": "name",
    "total credits": "credits",
    "type": "type",
    "lecture": "lecture",
    "tutorial": "tutorial",
    "practical": "practical",
    "selfstudy": "selfstudy",
    "half semester": "half_semester",
    "text reference": "text_reference",
    "description": "description",
    "last update": "last_update",
}
DETAIL_KEYS = list(DETAIL_FIELDS.values())


def clean(text):
    return re.sub(r"\s+", " ", (text or "").replace("\xa0", " ")).strip()


def cell_text(td):
    """Text of a table cell; separate lines (<br>, <hr>) are joined with ' | '."""
    parts = [clean(s) for s in td.stripped_strings]
    return " | ".join(p for p in parts if p)


def parse_departments(html_text):
    """Department list page -> [{deptcd, name, course_count, href}] (one per RunningCourses link)."""
    soup = BeautifulSoup(html_text, "lxml")
    depts, seen = [], set()
    for a in soup.select("a[href*='RunningCourses.jsp']"):
        href = a.get("href", "")
        deptcd = parse_qs(urlparse(href).query).get("deptcd", [""])[0]
        if not deptcd or deptcd in seen:
            continue
        seen.add(deptcd)
        tr = a.find_parent("tr")
        tds = tr.find_all("td", recursive=False) if tr else []
        name = clean(tds[1].get_text(" ")) if len(tds) > 1 else ""
        count = clean(tds[2].get_text(" ")) if len(tds) > 2 else ""
        depts.append(
            {
                "deptcd": deptcd,
                "name": name,
                "course_count": int(count) if count.isdigit() else None,
                "href": href,
            }
        )
    return depts


def parse_course_list(html_text):
    """Course list page -> (meta, rows). Rows are dicts keyed by LIST_COLS (+ detail_href).

    Rows can have fewer cells than the header, so missing cells become ''.
    """
    soup = BeautifulSoup(html_text, "lxml")
    dept = soup.find("input", attrs={"name": "deptcd"})
    year = soup.select_one("select[name=year] option[selected]")
    sem = soup.select_one("select[name=semester] option[selected]")
    meta = {
        "deptcd": dept.get("value", "") if dept else "",
        "year": year.get("value", "") if year else "",
        "semester": sem.get("value", "") if sem else "",
    }

    rows = []
    table = soup.find("table", id="myTable")
    tbody = table.find("tbody") if table else None
    for tr in tbody.find_all("tr", recursive=False) if tbody else []:
        tds = tr.find_all("td", recursive=False)
        if len(tds) < 4:  # "no data" placeholder row
            continue
        cells = [cell_text(td) for td in tds[1:]]
        cells += [""] * (len(LIST_COLS) - len(cells))
        row = dict(zip(LIST_COLS, cells))
        link = tds[2].find("a")
        if link:
            row["course_code"] = clean(link.get_text(" "))
            row["detail_href"] = link.get("href", "")
        else:
            row["detail_href"] = ""
        if row["course_code"]:
            rows.append(row)
    return meta, rows


def parse_course_detail(html_text):
    """Course detail page (Field/Content table) -> dict with DETAIL_KEYS plus course_code."""
    soup = BeautifulSoup(html_text, "lxml")
    out = {}
    title = soup.title.get_text() if soup.title else ""
    m = re.search(r"COURSE INFO for\s+(.+)$", clean(title))
    out["course_code"] = m.group(1).strip() if m else ""
    for tr in soup.find_all("tr"):
        tds = tr.find_all("td", recursive=False)
        if len(tds) < 2:
            continue
        key = DETAIL_FIELDS.get(clean(tds[0].get_text(" ")).lower())
        if key and key not in out:
            out[key] = clean(tds[1].get_text(" "))
    for k in DETAIL_KEYS:
        out.setdefault(k, "")
    return out


# combined.md (made by crawl.py with pandoc) holds one section per course, each starting with
# an invisible marker line:  <!-- course: AE 152 -->
COMBINED_MD = RAW / "courses" / "combined.md"
MARKER_RE = re.compile(r"^<!-- course: (.+?) -->\r?\n", re.M)


def split_combined(text):
    """combined.md text -> {course code: that course's markdown}"""
    parts = MARKER_RE.split(text)
    return dict(zip(parts[1::2], parts[2::2]))


def parse_course_markdown(md_text, course_code=""):
    """One course's markdown (pandoc gfm pipe table) -> same dict shape as parse_course_detail()."""
    out = {"course_code": course_code}
    for line in md_text.splitlines():
        m = re.match(r"^\|\s*(.+?)\s*\|\s*(.*?)\s*\|\s*$", line)
        if not m:
            continue
        key = DETAIL_FIELDS.get(m.group(1).lower())
        if key and key not in out:
            out[key] = clean(re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", m.group(2)))  # drop pandoc's backslash escapes
    for k in DETAIL_KEYS:
        out.setdefault(k, "")
    return out


def write_html(courses, keys, path):
    head = "".join(f"<th>{html.escape(k)}</th>" for k in keys)
    body = "".join(
        "<tr>" + "".join(f"<td>{html.escape(str(c.get(k, '')))}</td>" for k in keys) + "</tr>"
        for c in courses
    )
    path.write_text(
        f"""<!doctype html><meta charset="utf-8"><title>IITB Courses</title>
<style>body{{font-family:sans-serif;margin:1rem}}table{{border-collapse:collapse;width:100%}}
td,th{{border:1px solid #ccc;padding:4px 8px;vertical-align:top;font-size:14px}}
th{{background:#eee;position:sticky;top:0}}input{{width:100%;padding:8px;margin-bottom:8px}}</style>
<input id="q" placeholder="Search courses..." oninput="f()">
<table id="t"><tr>{head}</tr>{body}</table>
<script>function f(){{const q=document.getElementById('q').value.toLowerCase();
document.querySelectorAll('#t tr:not(:first-child)').forEach(r=>
r.style.display=r.innerText.toLowerCase().includes(q)?'':'none')}}</script>""",
        encoding="utf-8",
    )


def flatten(rows):
    """Turn list values (e.g. departments) into 'A; B' text so they fit in a table cell."""
    return [{k: ("; ".join(v) if isinstance(v, list) else v) for k, v in r.items()} for r in rows]


def main():
    list_files = sorted((RAW / "lists").glob("*.html"))
    if not list_files:
        raise SystemExit("No course lists found. Run `python crawl.py` first (see its --help).")

    dept_file = RAW / "departments.json"
    dept_names = {}
    if dept_file.exists():
        dept_names = {d["deptcd"]: d["name"] for d in json.loads(dept_file.read_text("utf-8"))}

    # 1) offerings: one row per list row; identical rows seen under several departments are merged
    offerings = {}
    for f in list_files:
        meta, rows = parse_course_list(f.read_text("utf-8"))
        for r in rows:
            r = {k: v for k, v in r.items() if k != "detail_href"}
            key = (meta["year"], meta["semester"], *(r[c] for c in LIST_COLS))
            o = offerings.setdefault(
                key, {"year": meta["year"], "semester": meta["semester"], **r, "departments": []}
            )
            if meta["deptcd"] not in o["departments"]:
                o["departments"].append(meta["deptcd"])
    offer_rows = list(offerings.values())

    # 2) distinct courses: detail page fields + the departments they were listed under
    details = {}
    if COMBINED_MD.exists():  # pages already converted by crawl.py (their html may be deleted)
        for code, md in split_combined(COMBINED_MD.read_text("utf-8")).items():
            details[code] = parse_course_markdown(md, code)
    for f in sorted((RAW / "courses").glob("*.html")):  # html still on disk wins
        d = parse_course_detail(f.read_text("utf-8"))
        if d["course_code"]:
            details[d["course_code"]] = d

    by_code = {}
    for o in offer_rows:
        c = by_code.setdefault(
            o["course_code"], {"course_code": o["course_code"], "list_name": o["course_name"], "departments": [], "offerings": 0}
        )
        c["offerings"] += 1
        for dept in o["departments"]:
            if dept not in c["departments"]:
                c["departments"].append(dept)

    courses = []
    for code in sorted(by_code):
        d = details.get(code)
        row = {**by_code[code], "has_detail": bool(d)}
        for k in DETAIL_KEYS:
            row[k] = d[k] if d else ""
        courses.append(row)
    course_keys = ["course_code", "name", "list_name", "departments", "offerings", "has_detail", *DETAIL_KEYS[1:]]
    write_html(flatten(courses), course_keys, OUT / "courses.html")

    missing = sum(1 for c in courses if not c["has_detail"])
    print(f"{len(courses)} distinct courses from {len(list_files)} department lists ({missing} without a detail page yet) -> output/courses.html")
    if dept_names:
        print(f"Departments crawled: {', '.join(sorted({d for o in offer_rows for d in o['departments']}))}")


if __name__ == "__main__":
    main()
