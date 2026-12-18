"""Step 3: parse saved HTML (offline) into one courses.json / courses.csv / courses.html.

`extract_courses()` ek generic table-based guess hai. Real page structure dekhne ke baad
isi function ko customize karenge (selectors / JSON API ke hisaab se).
"""
import csv
import html
import json

from bs4 import BeautifulSoup

from common import OUT

RAW = OUT / "raw"


def extract_courses(soup, url):
    """Return list of dicts, one per course. CUSTOMIZE after seeing real structure."""
    rows = []
    for table in soup.find_all("table"):
        trs = table.find_all("tr")
        if len(trs) < 2:
            continue
        headers = [c.get_text(" ", strip=True).lower() for c in trs[0].find_all(["th", "td"])]
        if not any("course" in h or "code" in h for h in headers):
            continue
        for tr in trs[1:]:
            cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
            if len(cells) == len(headers) and any(cells):
                rows.append({**dict(zip(headers, cells)), "source_url": url})
    return rows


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


def main():
    index_path = RAW / "index.json"
    if not index_path.exists():
        raise SystemExit("Pehle `python crawl.py` chalao (output/raw/index.json nahi mila).")
    index = json.loads(index_path.read_text("utf-8"))

    courses, pages = [], []
    for url, meta in index.items():
        soup = BeautifulSoup((RAW / meta["file"]).read_text("utf-8"), "lxml")
        pages.append({"url": url, "title": meta["title"], "text": soup.get_text("\n", strip=True)})
        courses.extend(extract_courses(soup, url))

    # fallback dump: har page ka plain text, taaki kuch bhi miss na ho
    (OUT / "pages.json").write_text(json.dumps(pages, indent=2, ensure_ascii=False), "utf-8")

    if not courses:
        print(f"Koi course extract nahi hua ({len(pages)} pages parsed).")
        print("output/pages.json dekho aur extract_courses() ko real structure ke hisaab se edit karo.")
        return

    keys = list(dict.fromkeys(k for c in courses for k in c))
    (OUT / "courses.json").write_text(json.dumps(courses, indent=2, ensure_ascii=False), "utf-8")
    with open(OUT / "courses.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(courses)
    write_html(courses, keys, OUT / "courses.html")
    print(f"{len(courses)} courses -> output/courses.json, courses.csv, courses.html")


if __name__ == "__main__":
    main()
