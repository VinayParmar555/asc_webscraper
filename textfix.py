"""Clean-up for the scraped course text: portal data glitches and pandoc noise.

fix_html(html)       run on a course page's html BEFORE parsing / pandoc
clean_markdown(md)   run on pandoc's markdown output
fix_text(text)       both of the above on any text (used for an existing combined.md)

Usage on an existing file:  python textfix.py output/raw/courses/combined.md
"""
import re
import sys
from pathlib import Path

# The portal's database sometimes returns non-ASCII characters as octal byte values with the
# backslashes lost, e.g. O'Reilly -> "O302222Reilly" (302 222 = bytes C2 92 = cp1252 right quote),
# Aurelien -> "Aur303251lien".  Every 3 digits are one byte; decode them back into text.
_OCTAL_BYTES = re.compile(r"(?:30[23]2[0-7]{2})+")


def _decode_octal(m):
    digits = m.group()
    raw = bytes(int(digits[i:i + 3], 8) for i in range(0, len(digits), 3))
    try:
        s = raw.decode("utf-8")
    except UnicodeDecodeError:
        return digits  # not what we think it is, leave it alone
    try:  # double-encoded text, e.g. a-circumflex + euro + quote  ->  en dash
        s = s.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    # characters 0x80-0x9F are really Windows-1252 (curly quotes, dashes, bullet)
    s = "".join(bytes([ord(c)]).decode("cp1252", "replace") if 0x80 <= ord(c) <= 0x9F else c for c in s)
    return s.replace("\xa0", " ")


def fix_html(html):
    html = _OCTAL_BYTES.sub(_decode_octal, html)
    return html.replace("Course deails of", "Course details of")  # typo in the portal's own page


_UNESCAPE = re.compile(r"\\([.)\[\]\-])")
_BACKTICK_APOSTROPHE = re.compile(r"(?<=\w)\\`")  # Shigley\`s -> Shigley’s, Heaps\` Law -> Heaps’ Law


def clean_markdown(md):
    # pandoc writes a lone backslash line for every <br> the portal puts around the title and table
    md = re.sub(r"^\\[ \t]*\n", "", md, flags=re.M)
    md = re.sub(r"\n{3,}", "\n\n", md)
    out = []
    for line in md.split("\n"):
        if line.startswith("|"):  # table rows: the escapes are only there to stop list/link syntax
            line = _BACKTICK_APOSTROPHE.sub("\u2019", line)
            line = _UNESCAPE.sub(r"\1", line)
        out.append(line)
    return "\n".join(out)


def fix_text(text):
    return clean_markdown(fix_html(text))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    path = Path(sys.argv[1])
    old = path.read_text("utf-8")
    new = fix_text(old)
    path.write_text(new, encoding="utf-8", newline="\n")
    print(f"{path}: {len(old):,} -> {len(new):,} characters")
