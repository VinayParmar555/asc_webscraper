# ASC Course Scraper

## Setup
```bash
pip install -r requirements.txt
python -m playwright install chromium
copy .env.example .env
```

### Install pandoc (needed by `crawl.py` to make `combined.md`)
[Pandoc](https://pandoc.org) converts the saved course pages to Markdown. It must be installed
and on your `PATH`.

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
If this prints a version number, you are done.

## Commands

| Command | What it does |
|---|---|
| `python explore.py` | One-time: logs in and dumps the portal page structure to `output/explore/`. A browser opens; go to the page you want, press Enter in the terminal, type `q` to finish. |
| `python crawl.py --depts AE CS --limit-courses 10` | Small test run (first prefix code of each department; the limit is the total number of course pages). |
| `python crawl.py --depts AE` | One department, all its courses. |
| `python crawl.py --depts AE ME CE HS --min-level 400` | Fetches only courses whose number is at least 400 (CE 410, CE 598, ...). Works with `--all` or any `--depts`. Lower-level courses are skipped; a later run without `--min-level` fetches them. |
| `python crawl.py --all` | Every department. Resumes if interrupted and skips courses already in `combined.md`. |
| `python crawl.py --all --refresh --lists-only` | Re-fetches only the department course lists, to pick up new courses. Then run `python crawl.py --all`. |
| `python crawl.py --all --year 2026 --semester 2` | Picks the year and semester (1 autumn, 2 spring, 3 summer, 4 winter). |
| `python crawl.py --all --delay 2` | Seconds between requests (default 1.5, plus a little jitter). |
| `python crawl.py --all --refresh` | Fetches everything again and replaces what is saved. |
| `python crawl.py --all --keep-html` | Keeps the course html pages after converting them. |
| `python crawl.py --all --no-markdown` | Crawls only, skips the pandoc step. |
| `python crawl.py --all --headless` | Runs the browser without a visible window. |
| `python crawl.py --help` | Lists all options. |
| `python crawl.py --markdown-only` | Rebuilds the Markdown files from saved pages (needs pandoc, no login). |
| `python parse.py` | Writes `output/courses.html` (one searchable page of all courses). |

Output:
- `output/raw/courses/combined.md` - all courses. Keep the `<!-- course: ... -->` lines; the crawler and `parse.py` use them.
- `output/courses_by_dept/` - one file per department prefix (`AE.md`, `ME.md`, ...).
- If the portal answers "Invalid Access", the crawl stops immediately.

## Notes
- Never push `.env` or `auth.json` (session cookies) to git (both are in `.gitignore`).
- If an OTP/captcha appears, complete it in the browser; the script will wait.
- For personal use only; don't lower `--delay`.
