# ASC course scraper

## Setup
```bash
pip install -r requirements.txt
python -m playwright install chromium
copy .env.example .env      # then put your LDAP user/pass in .env
```

## Run (in this order)
1. `python explore.py`  - logs in, dumps the page structure and JSON/XHR calls (`output/explore/`).
   A browser opens; navigate to the courses page yourself and press Enter in the terminal.
2. `python crawl.py --depth 2 --max-pages 100`  - saves raw HTML to `output/raw/`.
3. `python parse.py`  - writes `output/courses.json`, `courses.csv` and `courses.html` (searchable, single page).

## Notes
- Never push `.env` or `auth.json` (session cookies) to git (both are in `.gitignore`).
- If an OTP/captcha appears, complete it in the browser; the script will wait.
- For personal use only; don't lower `--delay`.
