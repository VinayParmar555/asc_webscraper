# ASC course scraper

## Setup
```bash
pip install -r requirements.txt
python -m playwright install chromium
copy .env.example .env      # phir .env mein apna LDAP user/pass daalo
```

## Run (is order mein)
1. `python explore.py`  - login karta hai, page structure + JSON/XHR calls dump karta hai (`output/explore/`).
   Browser khulega; courses wale page pe khud jao aur terminal mein Enter dabao.
2. `python crawl.py --depth 2 --max-pages 100`  - raw HTML `output/raw/` mein save.
3. `python parse.py`  - `output/courses.json`, `courses.csv`, `courses.html` (searchable, ek hi page mein).

## Notes
- `.env` aur `auth.json` (session cookies) kabhi git pe push mat karna (`.gitignore` mein hain).
- OTP/captcha aaya to browser mein khud complete karo, script wait karegi.
- Sirf personal use ke liye; `--delay` low mat karo.
