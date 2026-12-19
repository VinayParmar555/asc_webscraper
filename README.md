# ASC Course Scraper

## Setup
```bash
pip install -r requirements.txt
python -m playwright install chromium
copy .env.example .env
```

### Install pandoc (needed by `crawl.py` to make `combined.md`)
[Pandoc](https://pandoc.org) converts the saved course pages to Markdown. It must be installed
and on your `PATH`. You only need the normal pandoc program: no LaTeX or PDF tools.

**Windows** (pick one)
```powershell
winget install --source winget --id JohnMacFarlane.Pandoc
# or:  choco install pandoc      (Chocolatey)
# or:  scoop install pandoc      (Scoop)
```
Or download the `.msi` installer from <https://pandoc.org/installing.html> and run it.

**macOS**
```bash
brew install pandoc
```

**Linux**
```bash
sudo apt install pandoc        # Debian/Ubuntu (may be an older version, which is fine)
# or download the newest .deb / .tar.gz from https://pandoc.org/installing.html
```

**Check it works** - close and reopen your terminal (and VS Code) first so the new `PATH` is picked up, then:
```bash
pandoc --version
```
If this prints a version number, you are done. If it says the command is not found, the
install folder is not on your `PATH`; reinstall with the installer above or add the folder yourself.
Without pandoc the crawl still works: it skips the conversion and keeps every html page. Install
pandoc later and run `python crawl.py --markdown-only`.

## Run (in this order)
1. `python explore.py`  - logs in, dumps the page structure and JSON/XHR calls (`output/explore/`).
   A browser opens; navigate to the courses page yourself and press Enter in the terminal.
2. `python crawl.py --depts AE CS DH --limit-courses 10` (test) or `python crawl.py --all` - saves raw HTML to `output/raw/`.
   When it finishes normally, pandoc adds every saved course page to `output/raw/courses/combined.md`
   and then deletes that page's html, but only after checking that the markdown matches the page.
   - Each course in `combined.md` starts with an invisible `<!-- course: AE 152 -->` line. Don't remove these:
     they tell the crawler which courses are already done and let `parse.py` read the file.
   - `--keep-html` keeps the course html pages; `--no-markdown` skips the conversion;
     `python crawl.py --markdown-only` runs just the conversion (no login, no crawling).
   - Re-running skips courses already in `combined.md`; `--refresh` fetches them again and replaces their section.
3. `python parse.py`  - writes `output/courses.json`, `courses.csv` and `courses.html` (searchable, single page).
   It reads the course details from `combined.md` (and from any html pages still on disk).

## Useful commands

### Crawl
```bash
python crawl.py --depts AE CS DH --limit-courses 10   # small test run
python crawl.py --depts AE                            # one department, all its courses
python crawl.py --all                                 # every department (long run, resumes if interrupted)
python crawl.py --all --lists-only                    # only the department course lists, no course pages
python crawl.py --all --year 2026 --semester 2        # pick year / semester (1 autumn, 2 spring, 3 summer, 4 winter)
python crawl.py --all --delay 2                       # seconds between requests (plus a little jitter)
python crawl.py --all --refresh                       # fetch again even if already saved
python crawl.py --all --keep-html                     # keep the course html after converting
python crawl.py --all --no-markdown                   # crawl only, skip the pandoc step
python crawl.py --all --headless                      # run the browser without a visible window
python crawl.py --help                                # all options
```
- `--depts` takes the first prefix code of a department (e.g. `AE`, `CS`, `DH`).
- `--limit-courses N` caps the **total** number of course pages across all departments, not per department.
- If the portal answers "Invalid Access" the crawl stops immediately instead of retrying.

### Convert to Markdown (needs pandoc, no login)
```bash
python crawl.py --markdown-only                       # convert saved pages into combined.md, delete their html
python crawl.py --markdown-only --keep-html           # same, but keep the html files
pandoc --version                                      # check that pandoc is installed
```

### Build the output files
```bash
python parse.py                                       # courses./html in output/
```

### Explore the portal (first-time setup)
```bash
python explore.py                                     # log in and dump the page structure
```

## Notes
- Never push `.env` or `auth.json` (session cookies) to git (both are in `.gitignore`).
- If an OTP/captcha appears, complete it in the browser; the script will wait.
- For personal use only; don't lower `--delay`.
