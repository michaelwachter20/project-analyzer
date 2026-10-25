"""Detectors that find things in extracted text without reading it: dates, amounts, document numbers, stations,
structures, sheets, email addresses, people, organizations and places. Each returns (value, normalized, start, end).

They favour precision over recall: a missed mention is better than a wrong connection. Everything here is plain
regular expressions, so results are the same on every run.
"""

from __future__ import annotations

import re
from datetime import date

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}
MONTH_WORD = (r"(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|"
              r"Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)")
FULL_MONTH = r"(January|February|March|April|May|June|July|August|September|October|November|December)"

Match = tuple[str, str, int, int]  # (text as found, normalized value, start, end)


def _year(text: str) -> int:
    y = int(text)
    return y if y >= 100 else (2000 + y if y < 50 else 1900 + y)


def _valid(y: int, m: int, d: int) -> bool:
    if not 1950 <= y <= 2100:
        return False
    try:
        date(y, m, d)
        return True
    except ValueError:
        return False


_DATE_PATTERNS = [
    # 2026-10-03, 2026/10/03
    (re.compile(r"\b((?:19[5-9]|20\d)\d)[-/.](0?[1-9]|1[0-2])[-/.](0?[1-9]|[12]\d|3[01])\b"), "ymd"),
    # 10/3/2026, 10-03-26 (US order)
    (re.compile(r"(?<![\d/.-])(0?[1-9]|1[0-2])[/-](0?[1-9]|[12]\d|3[01])[/-]((?:19|20)?\d\d)(?![\d/-])"), "mdy"),
    # Oct 3, 2026 / October 3rd 2026
    (re.compile(MONTH_WORD + r"\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+((?:19|20)\d\d)\b", re.I), "Mdy"),
    # 3 October 2026
    (re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+" + MONTH_WORD + r"\.?,?\s+((?:19|20)\d\d)\b", re.I), "dMy"),
    # October 2026 (month precision; full month names only, to keep noise down)
    (re.compile(r"\b" + FULL_MONTH + r",?\s+((?:19|20)\d\d)\b"), "My"),
]


def find_dates(text: str) -> list[tuple[str, str, str, int, int]]:
    """(text, ISO date, precision 'day'|'month', start, end); overlapping matches keep the first, most specific one."""
    out: list[tuple[str, str, str, int, int]] = []
    taken: list[tuple[int, int]] = []
    for pattern, kind in _DATE_PATTERNS:
        for m in pattern.finditer(text):
            s, e = m.span()
            if any(s < te and e > ts for ts, te in taken):
                continue
            g = m.groups()
            try:
                if kind == "ymd":
                    y, mo, d = int(g[0]), int(g[1]), int(g[2])
                elif kind == "mdy":
                    mo, d, y = int(g[0]), int(g[1]), _year(g[2])
                elif kind == "Mdy":
                    mo, d, y = MONTHS[g[0][:3].lower()], int(g[1]), int(g[2])
                elif kind == "dMy":
                    d, mo, y = int(g[0]), MONTHS[g[1][:3].lower()], int(g[2])
                else:
                    mo, d, y = MONTHS[g[0][:3].lower()], 1, int(g[1])
            except (KeyError, ValueError):
                continue
            if not _valid(y, mo, d):
                continue
            iso = f"{y:04d}-{mo:02d}" if kind == "My" else f"{y:04d}-{mo:02d}-{d:02d}"
            out.append((m.group(0), iso, "month" if kind == "My" else "day", s, e))
            taken.append((s, e))
    return sorted(out, key=lambda x: x[3])


_MONEY = re.compile(
    r"(?<![\w$])\$\s?(\d{1,3}(?:,\d{3})+|\d+)(\.\d{1,2})?(?:\s?(million|thousand|MM|M|K)\b)?", re.I)
_SCALE = {"million": 1e6, "mm": 1e6, "m": 1e6, "thousand": 1e3, "k": 1e3}


def find_money(text: str) -> list[Match]:
    out = []
    for m in _MONEY.finditer(text):
        value = float(m.group(1).replace(",", "") + (m.group(2) or ""))
        if m.group(3):
            value *= _SCALE[m.group(3).lower()]
        out.append((m.group(0), f"{value:.2f}", *m.span()))
    return out


_NUM = r"\s*(?:No\.?|Number|Nbr\.?|#)?\s*[-#:]?\s*"
_DOCREFS = [
    ("RFI", re.compile(r"\bRFI" + _NUM + r"(\d{1,4})\b", re.I)),
    ("CO", re.compile(r"\b(?:Change\s+Order|C\.O\.)" + _NUM + r"(\d{1,4})\b", re.I)),
    ("CO", re.compile(r"\bCO\s*(?:#|No\.?|-|\s)\s*(\d{1,4})\b")),
    ("PCO", re.compile(r"\bPCO" + _NUM + r"(\d{1,4})\b", re.I)),
    ("Submittal", re.compile(r"\bSubmittal" + _NUM + r"(\d[\d.-]{0,8}\d|\d)\b", re.I)),
    ("ASI", re.compile(r"\bASI" + _NUM + r"(\d{1,4})\b")),
    ("Addendum", re.compile(r"\bAddendum" + _NUM + r"(\d{1,3})\b", re.I)),
    ("Bulletin", re.compile(r"\bBulletin" + _NUM + r"(\d{1,3})\b", re.I)),
    ("Field Order", re.compile(r"\bField\s+Order" + _NUM + r"(\d{1,4})\b", re.I)),
    ("Work Directive", re.compile(r"\bWork\s+Directive" + _NUM + r"(\d{1,4})\b", re.I)),
    ("Pay App", re.compile(r"\bPay(?:ment)?\s+App(?:lication)?" + _NUM + r"(\d{1,3})\b", re.I)),
    ("Transmittal", re.compile(r"\bTransmittal\s*(?:No\.?|Number|#)\s*[-#:]?\s*(\d{1,5})\b", re.I)),
    ("Invoice", re.compile(r"\bInvoice\s*(?:No\.?|Number|#)\s*[-#:]?\s*([A-Z0-9][\w-]{1,20})\b", re.I)),
    ("PO", re.compile(r"\b(?:P\.O\.|PO|Purchase\s+Order)\s*(?:No\.?|Number|#)\s*[-#:]?\s*([A-Z0-9][\w-]{1,20})\b")),
    ("Permit", re.compile(r"\bPermit\s*(?:No\.?|Number|#)\s*[-#:]?\s*([A-Z0-9][\w-]{2,25})\b", re.I)),
]


def find_docrefs(text: str) -> list[Match]:
    out: list[Match] = []
    taken: list[tuple[int, int]] = []
    for label, pattern in _DOCREFS:
        for m in pattern.finditer(text):
            s, e = m.span()
            if any(s < te and e > ts for ts, te in taken):
                continue
            number = m.group(1)
            number = str(int(number)) if number.isdigit() else number.upper()
            out.append((m.group(0), f"{label} {number}", s, e))
            taken.append((s, e))
    return out


_STATION = re.compile(r"(?<![\w+.])(\d{1,4})\+(\d{2})(?:\.\d+)?(?![\d+])")


def find_stations(text: str) -> list[Match]:
    return [(m.group(0), f"{int(m.group(1))}+{m.group(2)}", *m.span()) for m in _STATION.finditer(text)]


_STRUCTURE = re.compile(r"\b(SDMH|SSMH|MH|CB|DI|INL|FES|HW|JB|WV|FH|OCS|EW)\s?[-#]?\s?(\d{1,4}[A-Z]?)\b")


def find_structures(text: str) -> list[Match]:
    return [(m.group(0), f"{m.group(1)}-{m.group(2)}", *m.span()) for m in _STRUCTURE.finditer(text)]


_SHEET = re.compile(r"\b(?:Sheet|Sht\.?|Dwg\.?|Drawing)\s*(?:No\.?|Number|#)?\s*[:=]?\s*([A-Z]{1,3})[-.]?(\d{1,4}(?:\.\d{1,2})?)\b",
                    re.I)


def find_sheets(text: str) -> list[Match]:
    return [(m.group(0), f"{m.group(1).upper()}-{m.group(2)}", *m.span()) for m in _SHEET.finditer(text)]


_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}\b", re.I)


def find_emails(text: str) -> list[Match]:
    return [(m.group(0), m.group(0).lower(), *m.span()) for m in _EMAIL.finditer(text)]


# --- people ---------------------------------------------------------------------------------------------------------

_NAME = r"[A-Z][a-z'-]+"
_CREDENTIAL = r"P\.?\s?E\.?|PLS|P\.L\.S\.|RLA|AIA|EIT|PMP"
_PERSON_PATTERNS = [
    # J. Smith (PE) / John Smith, P.E. / John Q. Smith PLS
    re.compile(rf"\b((?:{_NAME}\s+(?:[A-Z]\.\s+)?{_NAME})|(?:[A-Z]\.\s?{_NAME})),?\s*\(?\s*(?:{_CREDENTIAL})\b\)?"),
    # Mr. Smith / Ms. Robin Lee / Dr. A. Jones
    re.compile(rf"\b(?:Mr|Ms|Mrs|Dr)\.?\s+((?:{_NAME}\s+|[A-Z]\.\s?)?{_NAME})\b"),
    # Sign-offs: "Regards,\nRobin Lee"
    re.compile(rf"(?:Thanks|Thank you|Regards|Best regards|Kind regards|Sincerely|Respectfully|Best|Cheers)[,!.]?[ \t]*\r?\n"
               rf"(?:[ \t]*\r?\n)*[ \t]*({_NAME}(?:\s+[A-Z]\.)?\s+{_NAME})[ \t]*(?:\r?\n|$)", re.I),
]
# "J. Smith": counted only when it matches a person found some other way.
_INITIAL_NAME = re.compile(rf"\b([A-Z]\.\s?{_NAME})\b")
# Title-block attributes in drawings: "DRAWN BY = J. SMITH", "CHECKED: RL"
_TITLE_BLOCK = re.compile(r"\b(?:DRAWN|DRN|DESIGNED|DSGN|DES|CHECKED|CHKD|CHK|APPROVED|APPR|ENGINEER|SURVEYED|SURVEYOR)"
                          r"(?:[ _]?BY)?\s*[=:]\s*([A-Z][A-Za-z.' -]{3,40}?)\s*(?:$|\n|\|)", re.M)
NOT_PEOPLE = {"user", "admin", "administrator", "owner", "unknown", "wordcraft user", "microsoft office user",
              "authorised user", "authorized user", "windows user", "valued customer", "the user", "nick"}


def find_people(text: str) -> list[Match]:
    out: list[Match] = []
    for pattern in _PERSON_PATTERNS:
        for m in pattern.finditer(text):
            name = clean_person(m.group(1))
            if name:
                out.append((m.group(1), name, *m.span(1)))
    for m in _TITLE_BLOCK.finditer(text):
        name = clean_person(m.group(1).title())
        if name and " " in name:
            out.append((m.group(1), name, *m.span(1)))
    return out


def find_initial_names(text: str) -> list[Match]:
    return [(m.group(1), clean_person(m.group(1)), *m.span(1)) for m in _INITIAL_NAME.finditer(text)]


def clean_person(name: str) -> str:
    """'"Smith, John" (PE)' -> 'John Smith'; '' when it doesn't look like a person's name."""
    name = re.sub(r"\(.*?\)|\[.*?\]", " ", str(name or "")).strip().strip("'\"")
    name = re.sub(rf",?\s*\b(?:{_CREDENTIAL})\b\.?", "", name)
    name = re.sub(r"^(?:Mr|Ms|Mrs|Dr|Prof)\.?\s+", "", name)
    if name.count(",") == 1:
        last, first = (p.strip() for p in name.split(","))
        if re.fullmatch(r"[A-Za-z'-]+", last) and re.fullmatch(r"[A-Za-z.' -]+", first):
            name = f"{first} {last}"
    name = re.sub(r"\s+", " ", name).strip(" .,")
    if not name or "@" in name or name.lower() in NOT_PEOPLE or len(name) > 60:
        return ""
    words = name.split()
    if len(words) > 4 or not all(re.fullmatch(r"[A-Za-z][A-Za-z.'-]*", w) for w in words):
        return ""
    return name


def person_key(name: str) -> str:
    return re.sub(r"[^a-z ]", "", name.lower().replace(".", " ")).strip().replace("  ", " ")


# --- organizations --------------------------------------------------------------------------------------------------

_LEGAL = r"Inc\.?|Incorporated|LLC|L\.L\.C\.|Corp\.?|Corporation|Ltd\.?|LLP|PLLC|P\.C\."
_TRADE = (r"Engineers|Engineering|Associates|Group|Construction|Contractors|Contracting|Paving|Surveying|Consultants|"
          r"Architects|Excavating|Utilities|Services|Partners|Company")
# Names stay on one line ([ \t], never \s) so they can't run into the next sentence or paragraph.
_ORG_PATTERNS = [
    re.compile(rf"\b((?:[A-Z][\w&'.-]*[ \t]+){{0,4}}?(?:[A-Z][\w&'.-]*[ \t]+)?(?:{_TRADE}))(?:,?[ \t]+(?:{_LEGAL}))?\b"),
    re.compile(rf"\b((?:[A-Z][\w&'.-]*[ \t]+){{1,4}}?)(?:,?[ \t]*)(?:{_LEGAL})(?![\w])"),
    re.compile(r"\b((?:City|County|Town|Village|State|Department|Dept\.?|Board|District|Authority|Commission)[ \t]+of[ \t]+"
               r"(?:the[ \t]+)?(?:[A-Z][\w'-]*[ \t]?){1,4})"),
    re.compile(r"\b((?:[A-Z][\w'-]*[ \t]){1,3}(?:County|Township|Water District|Sewer District|School District))\b"),
]
_ORG_STOP = {"the", "a", "an", "dear", "from", "to", "per", "and", "our", "your", "with", "for", "by", "of", "at", "in",
             "on", "re", "fw", "fwd", "subject", "attn", "cc", "owner", "contractor", "engineer", "client"}
FREE_MAIL = {"gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "aol.com", "icloud.com", "live.com", "msn.com",
             "comcast.net", "att.net", "verizon.net", "me.com", "mail.com", "protonmail.com", "ymail.com"}


def clean_org(name: str) -> str:
    name = re.split(r"\.\s", name)[0]  # stop at the end of a sentence
    words = re.sub(r"\s+", " ", name).strip(" ,.").split(" ")
    while words and words[0].lower().strip(".:") in _ORG_STOP:
        words = words[1:]
    name = " ".join(words)
    name = re.sub(rf",?\s+(?:{_LEGAL})$", "", name).strip(" ,.")
    return name if len(name) >= 3 and re.search(r"[A-Za-z]{2}", name) else ""


def org_key(name: str) -> str:
    key = re.sub(rf"\b(?:{_LEGAL})", "", name, flags=re.I)
    return re.sub(r"[^a-z0-9]+", " ", key.lower()).strip()


def find_orgs(text: str) -> list[Match]:
    out: list[Match] = []
    taken: list[tuple[int, int]] = []
    for pattern in _ORG_PATTERNS:
        for m in pattern.finditer(text):
            s, e = m.span(1)
            if any(s < te and e > ts for ts, te in taken):
                continue
            name = clean_org(m.group(1))
            if name and len(name.split()) >= 2:
                out.append((m.group(0), name, s, e))
                taken.append((s, e))
    return out


# --- places ---------------------------------------------------------------------------------------------------------

_SUFFIXES = {"st": "Street", "ave": "Avenue", "rd": "Road", "dr": "Drive", "ln": "Lane", "blvd": "Boulevard",
             "hwy": "Highway", "pkwy": "Parkway", "ct": "Court", "pl": "Place", "cir": "Circle", "trl": "Trail"}
_SUFFIX_RE = (r"Street|St|Avenue|Ave|Road|Rd|Drive|Dr|Lane|Ln|Boulevard|Blvd|Way|Court|Ct|Highway|Hwy|Parkway|Pkwy|"
              r"Place|Pl|Circle|Cir|Trail|Trl")
_ADDRESS = re.compile(rf"\b(\d{{1,6}})\s+((?:[NSEW]\.?\s+)?(?:[A-Z][a-z]+\s+){{1,3}})({_SUFFIX_RE})\b\.?")
_STREET = re.compile(r"\b((?:[A-Z][a-z]+\s+){1,3})(Street|Avenue|Road|Drive|Lane|Boulevard|Highway|Parkway)\b")
_PARCEL = re.compile(r"\b(?:Parcel|APN|PIN|Tax\s+Map)\s*(?:No\.?|#|ID)?\s*[:#-]?\s*(\d[\d-]{4,20}\d)\b")
_STREET_STOP = {"the", "on", "at", "of", "and", "from", "to", "along", "north", "south", "east", "west"}


def _street_name(words: str, suffix: str) -> str:
    parts = [w for w in words.split() if w]
    while parts and parts[0].lower() in _STREET_STOP:
        parts = parts[1:]
    if not parts:
        return ""
    return " ".join(parts + [_SUFFIXES.get(suffix.lower().rstrip("."), suffix.title())])


def find_places(text: str) -> list[Match]:
    out: list[Match] = []
    taken: list[tuple[int, int]] = []
    for m in _ADDRESS.finditer(text):
        street = _street_name(m.group(2), m.group(3))
        if street:
            out.append((m.group(0), f"{m.group(1)} {street}", *m.span()))
            taken.append(m.span())
    for m in _STREET.finditer(text):
        s, e = m.span()
        if any(s < te and e > ts for ts, te in taken):
            continue
        street = _street_name(m.group(1), m.group(2))
        if street and len(street.split()) >= 2:
            out.append((m.group(0), street, s, e))
    for m in _PARCEL.finditer(text):
        out.append((m.group(0), f"Parcel {m.group(1)}", *m.span()))
    return out
