"""Detectors that find things in extracted text without reading it: dates, amounts, document numbers, stations,
structures, sheets, email addresses, people, organizations and places. Each returns (value, normalized, start, end).

Where this sits in the pipeline
-------------------------------
`analyze.py run` stores every file's text in the project database. `analyze.py intel` then runs analyzer/intel.py,
which reads each file's text part by part and calls the `find_*` functions here on the text.
What they return becomes rows in the `intel_mentions` table, entities in `intel_entities`, dates on the timeline
(`intel_events`), and so on. analyzer/insights.py (phase 2) also calls `find_docrefs` directly on mention contexts and
file names, and uses `NOT_PEOPLE` to ignore placeholder authors.

This module only looks at strings: it reads no files, touches no database and keeps no state between calls.

What the detectors return
-------------------------
Almost every detector returns a list of `Match` tuples: (text as found, normalized value, start, end), where start/end
are character offsets into the string that was passed in (Python slice convention: text[start:end] is the match).
The normalized value is what makes different spellings line up, e.g.

    'RFI-012', 'RFI #12', 'rfi no. 12'   -> 'RFI 12'
    'MH #12', 'MH-12', 'MH12'            -> 'MH-12'
    'STA 012+50.25'                      -> '12+50'
    '$1.2 million'                       -> '1200000.00'
    '"Smith, John" (PE)'                 -> 'John Smith'

`find_dates` is the exception: it returns 5-tuples (text, ISO date, precision, start, end).

Design choices
--------------
They favour precision over recall: a missed mention is better than a wrong connection. A wrong match is expensive
downstream, because intel.py links every file that mentions the same normalized value; one false "RFI 12" would tie
unrelated documents together. So the patterns demand context (a keyword such as "RFI", "Sheet", "Parcel", a credential
such as "P.E.", a capital letter, a number of plausible length) and reject anything ambiguous.

Everything here is plain regular expressions, so results are the same on every run (no machine learning, no
dictionaries that change, no randomness).

Several detectors run a list of patterns in order and keep a list of spans already "taken": when two patterns match
overlapping text, the earlier pattern in the list wins. The order of the pattern lists is therefore meaningful
(more specific patterns first).

Known limits
------------
- English and US conventions only: US month/day/year order for numeric dates, dollars, US street suffixes,
  US-style stations (100-foot stations written 12+50).
- People: names must be written "Capitalized Capitalized" (McDonald and O'Brien are found too); names all in capitals
  are only found through email headers, document authors or drawing title blocks.
- Organizations: found only with a trade word (Engineering, Paving ...), a legal suffix (Inc, LLC ...) or a public-body
  form ("City of ...", "... County"). A name containing ". " (e.g. "J. Smith Engineering", "St. Louis County") is cut at
  that point, because ". " is treated as the end of a sentence.
- No checking against outside lists: "Drainage Report, PE" would be taken as a person called "Drainage Report".

How to extend
-------------
- New document-number type (e.g. "NCR 4"): add a ("NCR", re.compile(...)) entry to `_DOCREFS`, reusing `_NUM` for the
  "No. / # / -" part, and put it before any broader pattern that could also match the same text.
- New structure abbreviation: add it to the alternation in `_STRUCTURE`.
- New detector: write a `find_x(text) -> list[Match]` here, then call it from the detector loop in `scan_file`
  (analyzer/scan.py) with a new mention type name; add the type to `ENTITY_TYPES` in analyzer/intel.py if it should
  become entities.
"""

from __future__ import annotations

import re
import unicodedata
from bisect import bisect_left, insort
from datetime import date

# Three-letter lowercase month abbreviation -> month number: {'jan': 1, ..., 'dec': 12}. Month words found in text
# are looked up by their first three letters, lowercased ('September' -> 'sep' -> 9).
MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}
# A month written as a word, full or abbreviated, as one capture group: 'Jan', 'January', 'Sep', 'Sept',
# 'September', 'Jun', 'June', 'Jul', 'July' ... Used with re.I by the day-month-year patterns, so case does not matter.
# Note: there is no \b in front, so the patterns that use it can start inside a longer word ('Dejan 5, 2026' gives
# 'jan 5, 2026'); in practice that is rare because a day number and a 4-digit year must follow.
MONTH_WORD = (r"(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|"
              r"Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)")
# Full month names only, capitalized (used without re.I): for "October 2026"-style month-only dates. Abbreviations and
# lowercase are excluded there because "may 2026" or "Mar 2026" are too often not dates.
FULL_MONTH = r"(January|February|March|April|May|June|July|August|September|October|November|December)"

Match = tuple[str, str, int, int]  # (text as found, normalized value, start, end)


def _year(text: str) -> int:
    """Turn a written year into a 4-digit year.

    Two-digit years pivot at 50: '03' -> 2003, '49' -> 2049, '50' -> 1950, '99' -> 1999. Years of 100 or more are
    returned unchanged ('2026' -> 2026).

    Args:
        text: the year digits as found (must be all digits; int() raises ValueError otherwise).
    """
    y = int(text)
    return y if y >= 100 else (2000 + y if y < 50 else 1900 + y)


def _valid(y: int, m: int, d: int) -> bool:
    """True when y-m-d is a real calendar date between 1950 and 2100 (inclusive).

    The year window keeps out numbers that only look like dates (e.g. '1/2/1800' in a table, or a part number);
    civil-engineering project records essentially never refer to dates outside it. `date()` rejects impossible days
    such as 2026-02-30.
    """
    if not 1950 <= y <= 2100:
        return False
    try:
        date(y, m, d)
        return True
    except ValueError:
        return False


# Date patterns, tried in this order. The order matters: find_dates keeps the first match for any stretch of text,
# so the most specific formats (with a day) come before the month-only one. Each entry is (compiled pattern, kind);
# the kind tells find_dates which capture group holds the year, month and day.
_DATE_PATTERNS = [
    # 2026-10-03, 2026/10/03
    # Year 1950-2099 (19[5-9]x or 20xx), then month 1-12 and day 1-31 (leading zero optional), separated by '-' or
    # '/'. The separators may even differ ('2026-10/03'). \b on both ends so '12026-10-03' or '2026-10-031' fail.
    (re.compile(r"\b((?:19[5-9]|20\d)\d)[-/](0?[1-9]|1[0-2])[-/](0?[1-9]|[12]\d|3[01])\b"), "ymd"),
    # 2026.10.03: with dots the zeros are required and nothing may continue the run, or a version number ('2024.1.3',
    # '2024.10.1.7') reads as a date.
    (re.compile(r"(?<![\d.])((?:19[5-9]|20\d)\d)\.(0[1-9]|1[0-2])\.(0[1-9]|[12]\d|3[01])(?![\d]|\.\d)"), "ymd"),
    # 10/3/2026, 10-03-26 (US order)
    # Month 1-12, day 1-31, year with or without century, separated by '/' or '-' (not '.', to stay clear of
    # decimal numbers and version strings). The look-behind refuses a digit, '/', '.' or '-' right before, and the
    # look-ahead refuses a digit, '/' or '-' right after, so pieces of longer runs such as '1/2/3/4', '12-10-03-77'
    # or part numbers like 'A-10-03-26-1' are not read as dates. Not matched: '3/4' (no year), '1/2/3' (1-digit year).
    (re.compile(r"(?<![\d/.-])(0?[1-9]|1[0-2])[/-](0?[1-9]|[12]\d|3[01])[/-]((?:19|20)?\d\d)(?![\d/-])"), "mdy"),
    # Oct 3, 2026 / October 3rd 2026 / Oct.3 2026
    # Month word, then a space or a '.' (the space after it may be missing: OCR often reads 'Oct. 3' as 'Oct.3'), the
    # day with an optional 'st/nd/rd/th', optional comma, then a 4-digit year 19xx/20xx.
    (re.compile(MONTH_WORD + r"(?:\.\s*|\s+)(\d{1,2})(?:st|nd|rd|th)?,?\s+((?:19|20)\d\d)\b", re.I), "Mdy"),
    # 3 October 2026
    # Day (optional ordinal suffix), month word, optional '.' and comma, 4-digit year. Matches '3rd Oct. 2026'.
    (re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+" + MONTH_WORD + r"\.?,?\s+((?:19|20)\d\d)\b", re.I), "dMy"),
    # October 2026 (month precision; full month names only, to keep noise down)
    # Case-sensitive on purpose: 'October 2026' and 'October, 2026' match, 'october 2026' and 'Oct 2026' don't.
    (re.compile(r"\b" + FULL_MONTH + r",?\s+((?:19|20)\d\d)\b"), "My"),
]


# Before a number, a word that makes it an identifier: 'P/N 11-12-13', 'Serial No. 10-03-26'.
_PART_NUMBER = re.compile(r"\b(?:P/?N|S/?N|Part(?:\s*(?:No\.?|Number|#))?|Model(?:\s*(?:No\.?|Number|#))?|Serial(?:\s*(?:No\.?|Number|#))?)\s*[:#.]?\s*$", re.I)


def _overlaps(taken: list[tuple[int, int]], start: int, end: int) -> bool:
    """Whether a span overlaps one of `taken`, a sorted list of spans that don't overlap each other. Only its two
    neighbours can: asking every span took minutes on a sheet of 200,000 dates.

    >>> _overlaps([(0, 5), (10, 15)], 5, 10), _overlaps([(0, 5), (10, 15)], 4, 6), _overlaps([(0, 5), (10, 15)], 12, 13)
    (False, True, True)
    """
    at = bisect_left(taken, (start, start))
    return (at > 0 and taken[at - 1][1] > start) or (at < len(taken) and taken[at][0] < end)


def fold(text: str) -> str:
    """Letters without their accents, for ids and comparisons: 'Muñoz' -> 'Munoz'.

    >>> fold("Inés Muñoz")
    'Ines Munoz'
    """
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def find_dates(text: str) -> list[tuple[str, str, str, int, int]]:
    """(text, ISO date, precision 'day'|'month', start, end); overlapping matches keep the first, most specific one.

    Recognised forms (see _DATE_PATTERNS): '2026-10-03', '10/3/2026', '10-03-26', 'Oct 3, 2026', 'October 3rd 2026',
    '3 October 2026', and month-only 'October 2026'. Numeric dates are read in US order (month/day/year), so
    '03/10/2026' is 10 March, never 3 October.

    Args:
        text: any extracted text.

    Returns:
        A list of (text as found, ISO value, precision, start, end) sorted by start offset. The ISO value is
        'YYYY-MM-DD' when precision is 'day' and 'YYYY-MM' when precision is 'month'. Example:
        find_dates('Sent 10/3/2026, due October 2026') ->
        [('10/3/2026', '2026-10-03', 'day', 5, 14), ('October 2026', '2026-10', 'month', 20, 32)]

    Matches that are not real calendar dates, or fall outside 1950-2100, are dropped (see _valid).
    """
    out: list[tuple[str, str, str, int, int]] = []
    # (start, end) spans already claimed by an earlier, more specific pattern.
    taken: list[tuple[int, int]] = []
    for pattern, kind in _DATE_PATTERNS:
        for m in pattern.finditer(text):
            s, e = m.span()
            # Two spans overlap when each starts before the other ends. Skip text an earlier pattern already used,
            # e.g. the 'October 2026' inside '3 October 2026'.
            if _overlaps(taken, s, e):
                continue
            if kind == "mdy" and _PART_NUMBER.search(text[max(0, s - 18):s]):
                continue
            g = m.groups()
            try:
                # Pull year/month/day out of the groups according to the pattern's layout.
                if kind == "ymd":
                    y, mo, d = int(g[0]), int(g[1]), int(g[2])
                elif kind == "mdy":
                    mo, d, y = int(g[0]), int(g[1]), _year(g[2])
                elif kind == "Mdy":
                    mo, d, y = MONTHS[g[0][:3].lower()], int(g[1]), int(g[2])
                elif kind == "dMy":
                    d, mo, y = int(g[0]), MONTHS[g[1][:3].lower()], int(g[2])
                else:
                    # "My": month-only; day 1 is used only so _valid can check the year and month.
                    mo, d, y = MONTHS[g[0][:3].lower()], 1, int(g[1])
            except (KeyError, ValueError):
                # Defensive: the patterns only capture digits and known month words, so this should not happen.
                continue
            if not _valid(y, mo, d):
                continue
            iso = f"{y:04d}-{mo:02d}" if kind == "My" else f"{y:04d}-{mo:02d}-{d:02d}"
            out.append((m.group(0), iso, "month" if kind == "My" else "day", s, e))
            insort(taken, (s, e))
    # Results were collected pattern by pattern; return them in reading order.
    return sorted(out, key=lambda x: x[3])


# Dollar amounts: '$1,250', '$ 1250.50', '$2.5 million', '$40K', '$3MM'.
#   (?<![\w$])              the '$' must not follow a letter/digit/underscore or another '$' (skips 'US$5', '$$5')
#   \$\s?                   the dollar sign, optionally one space
#   (\d{1,3}(?:,\d{3})+|\d+)  group 1: digits with correct thousands commas ('1,250,000'), or plain digits ('1250000')
#   (\.\d+)?               group 2: optional decimals, all of them: '$1.255 million' cut after '1.25' lost its 'million'
#   (?:(?:\s?(?=billion|million|thousand|MM))?(billion|million|thousand|MM|M|K)\b)?  group 3: optional scale word; the \b stops
#                           '$5 Main St' reading as 5 million. A space only before the longer words: '$85 m of pipe' is
#                           85 dollars of pipe, not 85 million.
# re.I makes the scale case-insensitive.
# Not matched: amounts without '$' ('1,250 dollars', 'USD 1,250'). Badly grouped commas ('$1,23') match only '$1'.
_MONEY = re.compile(
    r"(?<![\w$])\$\s?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(?:(?:\s?(?=billion|million|thousand|MM))?(billion|million|thousand|MM|M|K)\b)?",
    re.I)
# Scale word (lowercased) -> multiplier. 'MM' is the accounting abbreviation for million (thousand thousand).
_SCALE = {"billion": 1e9, "million": 1e6, "mm": 1e6, "m": 1e6, "thousand": 1e3, "k": 1e3}
# Where a bracketed amount is an accounting negative: the '(' starts a table cell or a line (after a line break, a
# tab, a '|', two or more spaces, ':' or '=', each maybe with one space more), or a word for taking money off comes
# shortly before it ('credit ($1,200)', 'Deduct item 3 ($450)'). In a sentence, '(' after a word is an aside:
# 'Change Order #4 will cover the upgrade ($12,500.00).' costs 12,500, not -12,500.
_NEGATIVE_CELL = re.compile(r"(?:^|[\t|:=]| {2})[ ]?\Z", re.M)
_NEGATIVE_WORD = re.compile(r"\b(?:credit\w*|deduct\w*|less|minus|refund\w*|reduc\w*|decrease\w*|back\s?charge\w*)\b",
                            re.I)


def _accounting_negative(text: str, start: int) -> bool:
    """True when the '(' just before `start` (where a '$' amount begins) marks the amount negative (_NEGATIVE_CELL,
    _NEGATIVE_WORD).

    >>> _accounting_negative("credit ($1,200)", 8), _accounting_negative("| CO 4 | ($1,200) |", 10)
    (True, True)
    >>> _accounting_negative("Change Order #4 will cover the upgrade ($12,500.00).", 40)
    False
    """
    lead = text[max(0, start - 41):start - 1]
    # At the very start of the text the slice is empty or one space; a slice cut out of the middle of a longer text
    # is 40 characters, so its own start never passes for a line start.
    return bool(_NEGATIVE_CELL.search(lead) or _NEGATIVE_WORD.search(lead[-30:]))


def find_money(text: str) -> list[Match]:
    """Dollar amounts, normalized to a plain number with two decimals.

    Returns:
        List of (text as found, value, start, end), value as a string like '1250000.00'. Examples:
        '$1,250' -> '1250.00'; '$2.5 million' -> '2500000.00'; '$40K' -> '40000.00'.
        The value is a string because every mention value is stored as TEXT; intel.Reports.amounts converts it back
        with float() to sort by size.
    """
    out = []
    for m in _MONEY.finditer(text):
        value = float(m.group(1).replace(",", "") + (m.group(2) or ""))
        if m.group(3):
            value *= _SCALE[m.group(3).lower()]
        # '($1,200)' is the accounting way of writing a negative amount: a credit, or a deduct on a change order, in a
        # table cell or after a word that says so. In running text a bracketed amount is an aside, and positive.
        start, end = m.span()
        if start > 0 and text[start - 1] == "(" and text[end:end + 1] == ")" and _accounting_negative(text, start):
            value = -value
        out.append((m.group(0), f"{value:.2f}", start, end))
    return out


# The "number" part shared by most document-number patterns: optional spaces, an optional number word
# ('No', 'No.', 'Number', 'Nbr', 'Nbr.', '#'), then an optional separator ('-', '#' or ':'), then optional spaces.
# So 'RFI 12', 'RFI12', 'RFI-012', 'RFI #12', 'RFI No. 12', 'RFI Number: 12' all reach the digits.
# A spec-section number written with spaces, as on Corps of Engineers transmittals and submittal registers:
# '02 41 00', optionally with the item after it ('02 41 00-12.0', '33 05 00_4.1', '02 41 00 – 12' with spaces and
# an en dash, as a typed form often has it). Read whole, so 'Transmittal No. 02 41 00-12.0' isn't cut to
# 'Transmittal 31' (which then joined every such transmittal into one story), nor '02 41 00 – 12' to 'Transmittal
# 024100'. find_docrefs drops the spaces and writes '_' and dashes as '-': 'Transmittal 024100-12'.
_SPEC = r"\d{2}[ \t]\d{2}[ \t]\d{2}(?:(?:[ \t]*[-_\u2013\u2014][ \t]*|\.)\d(?:[\d.]*\d)?)?"
# Before a document word, a word that makes it "the one at hand" rather than a numbered one: 'NOT INCLUDED IN THIS
# SUBMITTAL' then an elevation (7.13') on the next line of a drawing.
_DETERMINER = re.compile(r"\b(?:this|that|these|those|each|every|any)\s+$", re.I)
_NUM = r"\s*(?:No\.?|Number|Nbr\.?|#)?\s*[-#:]?\s*"
_CLEANOUT = re.compile(r"\bclean\s*-?out|\bsewer\b|\blateral\b|\bSSCO\b", re.I)
# Near a 'CO 4', what says it is a change order after all, even on a sewer job: money, or the words a change order is
# handled with ('Approved CO 4 for the sewer upgrade, $12,500').
_CHANGE_ORDER_WORDS = re.compile(r"\$|\bchange\s+orders?\b|\bapprov\w*|\bexecut\w*|\bsigned\b|\bcontract\w*|\bcost\w*|"
                                 r"\bpric\w*|\bamount\w*|\bcredit\w*|\bdeduct\w*|\bPCO\b", re.I)
# Document-number detectors: (label, pattern). Group 1 of each pattern is the number. find_docrefs normalizes the
# result to '<label> <number>' (e.g. 'RFI 12'), so the label is also the visible type name in reports.
# ORDER MATTERS: when two patterns match overlapping text the earlier one wins (e.g. 'Change Order' before plain 'CO').
_DOCREFS = [
    # Request For Information: 'RFI 12', 'rfi#012'. Up to 4 digits; \b after so 'RFI 12345' is not cut to 'RFI 1234'.
    # A job's own numbering stays whole: 'RFI 1234-012' cut to 'RFI 1234' would join every RFI of the job into one.
    ("RFI", re.compile(r"\bRFI" + _NUM + r"(\d{1,4}(?:-\d{1,4})?)\b", re.I)),
    # Change orders spelled out: 'Change Order 3', 'change order no. 3', 'C.O. 3'.
    ("CO", re.compile(r"\b(?:Change\s+Order|C\.O\.)" + _NUM + r"(\d{1,4})\b", re.I)),
    # Short form 'CO' (case-sensitive, so 'co' in ordinary words never counts). It must be followed by '#', 'No',
    # 'No.', '-' or a space before the digits: 'CO 3', 'CO#3', 'CO-3', 'CO No. 3'. Not matched: 'CO2' (no separator),
    # 'Denver, CO 80202' (a 5-digit ZIP code fails the 4-digit limit plus \b).
    ("CO", re.compile(r"\bCO\s*(?:#|No\.?|-|\s)\s*(\d{1,4})\b")),
    # Potential/Proposed Change Order: 'PCO 7'. (The plain 'CO' pattern can't match inside 'PCO': there is no \b
    # between P and C.)
    ("PCO", re.compile(r"\bPCO" + _NUM + r"(\d{1,4})\b", re.I)),
    # Submittal numbers are often spec-section based: 'Submittal 033000-01', 'Submittal 03.30.00', 'Submittal 5'.
    # Group 1: a spaced spec section (_SPEC: 'Submittal 03 30 00' -> 'Submittal 033000'); or a digit, then up to 14
    # digits/dots/dashes, ending with a digit ('Submittal 033000-156.1', a section, its item and a resubmittal); or a
    # single digit.
    ("Submittal", re.compile(r"\bSubmittal" + _NUM + r"(" + _SPEC + r"|\d[\d.-]{0,14}\d|\d)\b", re.I)),
    # Architect's Supplemental Instructions: 'ASI 4'. Case-sensitive (no re.I), so the word 'asi' is ignored.
    ("ASI", re.compile(r"\bASI" + _NUM + r"(\d{1,4})\b")),
    # Bid addenda and bulletins: 'Addendum No. 2', 'Bulletin 3'. Up to 3 digits.
    ("Addendum", re.compile(r"\bAddendum" + _NUM + r"(\d{1,3})\b", re.I)),
    ("Bulletin", re.compile(r"\bBulletin" + _NUM + r"(\d{1,3})\b", re.I)),
    # 'Field Order 5', 'Work Directive 2' (the words may be separated by any whitespace, including a line break).
    ("Field Order", re.compile(r"\bField\s+Order" + _NUM + r"(\d{1,4})\b", re.I)),
    ("Work Directive", re.compile(r"\bWork\s+Directive" + _NUM + r"(\d{1,4})\b", re.I)),
    # Payment applications: 'Pay App 4', 'Payment Application No. 4', 'Pay Application #4'.
    ("Pay App", re.compile(r"\bPay(?:ment)?\s+App(?:lication)?" + _NUM + r"(\d{1,3})\b", re.I)),
    # The next patterns REQUIRE an explicit number word ('No', 'Number' or '#'), unlike _NUM where it is optional:
    # 'Transmittal No. 15' matches, 'Transmittal 15' does not.
    # The number may be a spaced spec section with its item (_SPEC: 'Transmittal No. 02 41 00-12.0'), or one without
    # spaces ('Transmittal No. 024100-12.1').
    ("Transmittal", re.compile(r"\bTransmittal\s*(?:No\.?|Number|#)\s*[-#:]?\s*(" + _SPEC
                               + r"|\d{6}[-_]\d+(?:\.\d+)?|\d{1,5})\b", re.I)),
    # Invoice numbers may contain letters and dashes: 'Invoice # INV-2026-004'. Group 1: a letter or digit then 1-20
    # word characters or dashes, and it must contain at least one digit ((?=[\w-]*\d)), so ordinary words don't
    # qualify: 'Invoice No. to follow' is not an invoice number.
    ("Invoice", re.compile(r"\bInvoice\s*(?:No\.?|Number|#)\s*[-#:]?\s*((?=[\w-]*\d)[A-Z0-9][\w-]{1,20})\b", re.I)),
    # Purchase orders: 'PO # 4410', 'P.O. No. A-17', 'Purchase Order Number 88'. Case-sensitive (no re.I), and the
    # number word is required, so 'PO Box 123' is not a purchase order. Also needs a digit.
    ("PO", re.compile(r"\b(?:P\.O\.|PO|Purchase\s+Order)\s*(?:No\.?|Number|#)\s*[-#:]?\s*((?=[\w-]*\d)[A-Z0-9][\w-]{1,20})\b")),
    # Permits: 'Permit No. SW-2026-118'. The number is at least 3 characters and must contain a digit, so 'Permit
    # Number pending' is not a permit number.
    ("Permit", re.compile(r"\bPermit\s*(?:No\.?|Number|#)\s*[-#:]?\s*((?=[\w-]*\d)[A-Z0-9][\w-]{2,25})\b", re.I)),
]


# A whole date where a number should be: 'RFI 10-3-2026' is an RFI of that day, not 'RFI 10-3' (a job numbers its RFIs
# '1234-012'). With a two-digit year it may be a spec section ('Submittal 03-30-00'), so a submittal needs all four.
_DATE_NUMBER = re.compile(r"(?:(?:0?[1-9]|1[0-2])-(?:0?[1-9]|[12]\d|3[01])-((?:19|20)\d\d|\d\d)"
                          r"|((?:19|20)\d\d)-(?:0?[1-9]|1[0-2])-(?:0?[1-9]|[12]\d|3[01]))(?![\d-]*\d)")
# Numbers that may well be written like a date: an invoice, a purchase order, a permit.
_FREE_NUMBERS = {"Invoice", "PO", "Permit"}


def _is_date(label: str, text: str, start: int) -> bool:
    """Whether what stands at `start`, where the number of a `label` document should be, is a date.

    >>> _is_date("RFI", "RFI 10-3-2026", 4), _is_date("RFI", "RFI 1234-012", 4), _is_date("Submittal", "03-30-00", 0)
    (True, False, False)
    """
    m = _DATE_NUMBER.match(text, start) if label not in _FREE_NUMBERS else None
    return bool(m) and (label != "Submittal" or len(m.group(1) or m.group(2)) == 4)


def find_docrefs(text: str) -> list[Match]:
    """Project document numbers: RFIs, change orders, submittals, ASIs, addenda, pay apps, invoices, permits ...

    Returns:
        List of (text as found, '<label> <number>', start, end), in pattern order (not sorted by position).
        All-digit numbers lose their leading zeros so spellings line up; other numbers are uppercased:
        'RFI-012' -> 'RFI 12', 'Change Order No. 3' -> 'CO 3', 'C.O. 3' -> 'CO 3', 'Submittal 033000-01' ->
        'Submittal 033000-01', 'invoice # inv-7' -> 'Invoice INV-7', 'Transmittal No. 02 41 00-12.0' ->
        'Transmittal 024100-12' (a trailing '.0' dropped).

    Used by intel.py (mentions and 'docref' entities) and by insights.py (to find which document numbers a mention's
    context or a file name refers to).
    """
    out: list[Match] = []
    taken: list[tuple[int, int]] = []  # spans already claimed by an earlier pattern in _DOCREFS
    for label, pattern in _DOCREFS:
        for m in pattern.finditer(text):
            s, e = m.span()
            if _overlaps(taken, s, e):
                continue
            # A spaced spec section loses its spaces (keeping its leading zero: '03 30 00' -> '033000'), and its '_'
            # becomes '-': '33 05 00_4.1' -> '330500-4.1'.
            spec = bool(re.search(r"[ \t]", m.group(1)))
            number = re.sub(r"[ \t]", "", m.group(1)).replace("_", "-").replace("\u2013", "-").replace("\u2014", "-")
            # '012' -> '12' (so 'RFI 012' and 'RFI 12' are the same entity); 'inv-7' -> 'INV-7'.
            number = str(int(number)) if number.isdigit() and not spec else number.upper()
            # '024100-12.0' -> '024100-12': a section-and-item number's '.0' (its first issue) is written or left off
            # by habit, so both are one document; '024100-12.1' (a resubmittal) stays its own.
            if label in ("Submittal", "Transmittal") and "-" in number:
                number = re.sub(r"\.0$", "", number)
            if _is_date(label, text, m.start(1)):
                continue
            # A quantity ("addendum: 412,300 points"), a year ("CO 2026" on a worksheet tab), zero, or the start of a
            # date ("TRANSMITTAL NO. 1/12/2026", a form whose number box is empty) isn't a document.
            if (re.match(r",\d{3}\b", text[e:e + 4]) or number == "0" or re.match(r"/\d", text[e:e + 2])
                    or (number.isdigit() and 1990 <= int(number) <= 2099 and label in ("CO", "RFI", "Addendum", "PCO"))):
                continue
            # On a sewer drawing 'CO 4' is a cleanout: 'CLEANOUT CO 4', 'install CO-4 on the lateral'. Only when nothing
            # says change order: 'CO #4' and 'CO No. 4' are numbered documents, and money or 'approved' nearby makes it
            # one too ('Approved CO 4 for the sewer upgrade, $12,500'), whatever the job is about.
            if (label == "CO" and m.group(0).startswith("CO") and not re.search(r"#|No\b", m.group(0))
                    and _CLEANOUT.search(text[max(0, s - 40):e + 40])
                    and not _CHANGE_ORDER_WORDS.search(text[max(0, s - 80):e + 80])):
                continue
            # 'this submittal 7.13' (an elevation after it), a specification's paragraph number ('Submittal 3.3.6'
            # in its contents) or a measurement ('1.74098') isn't a submittal or transmittal number; a dotted spec
            # section ('03.30.00') and a revision ('5.1') are.
            if label in ("Submittal", "Transmittal") and not spec and (
                    _DETERMINER.search(text[max(0, s - 12):s])
                    or ("-" not in number and (re.search(r"\.\d{3}", number) or (
                        number.count(".") >= 2 and not re.fullmatch(r"\d{2}\.\d{2}\.\d{2}(?:\.\d+)?", number))))):
                continue
            out.append((m.group(0), f"{label} {number}", s, e))
            insort(taken, (s, e))
    return out


# Road/pipe stations (distance along an alignment, in 100-foot stations): '12+50', '0+00.00', 'STA 1012+34.56'.
#   (?<![\w+.])  not preceded by a letter, digit, '+' or '.', so 'A12+50' or '1+12+50' are refused
#   (\d{1,4})    group 1: the station (hundreds of feet)
#   \+(\d{2})    '+' and group 2: exactly two digits of feet
#   (?:\.\d+)?   optional decimal feet, matched but dropped from the normalized value
#   (?![\d+])    not followed by another digit or '+', so '12+500' or '12+50+3' are refused
# Not matched: '1+2', '3+456'. Plain arithmetic like '3+45' in prose would match (known limit; rare in project text).
# A station may follow its label with no space: 'STA12+50', 'STA.12+50.25'. The label must be a word of its own (\b
# before it), so 'VISTA12+50' or 'COSTA1+00' isn't a station.
_STATION = re.compile(r"(?:(?<![\w+.])|(?<=\bSTA)|(?<=\bSTA\.)|(?<=\bSta)|(?<=\bSta\.))(\d{1,4})\+(\d{2})(?:\.\d+)?(?![\d+])")


def find_stations(text: str) -> list[Match]:
    """Stations along an alignment, normalized to whole-foot 'N+FF'.

    Returns:
        List of (text as found, normalized, start, end). The station number loses leading zeros and the decimals are
        dropped, so '012+50.25' and '12+50' are both '12+50' (one 'station' entity covers the whole foot).
    """
    return [(m.group(0), f"{int(m.group(1))}+{m.group(2)}", *m.span()) for m in _STATION.finditer(text)]


# Drainage/utility structure labels as written on civil plans: 'MH-12', 'CB #3A', 'SDMH 101', 'FES1'.
# Group 1 is the type abbreviation (case-sensitive, capitals only):
#   SDMH storm drain manhole, SSMH sanitary sewer manhole, MH manhole, CB catch basin, DI drop inlet, INL inlet,
#   FES flared end section, HW headwall, JB junction box, WV water valve, FH fire hydrant,
#   OCS outlet control structure, EW endwall.
# Then an optional space, optional '-' or '#', optional space, and group 2: 1-4 digits with an optional capital letter
# suffix ('3A'). The \b at both ends keeps it to whole tokens: 'SDMH' is never read as 'MH', and 'WV 26505'
# (a 5-digit ZIP) fails the 4-digit limit. What follows can't make it a measurement: 'HW 102.5' is a headwater
# elevation, 'MH 4 ft dia' a manhole's size, 'MH 48 in. dia' or 'CB 12 in pipe' inches. 'in' alone is inches only
# when a size word, a number, a '.' or the end of the phrase comes after it: 'MH 4 in the street' is manhole 4.
# A foot or inch mark after it (MH 4', MH 48") is left to find_structures, which tells it from a possessive or a
# closing quote.
_STRUCTURE = re.compile(r"\b(SDMH|SSMH|MH|CB|DI|INL|FES|HW|JB|WV|FH|OCS|EW)\s?[-#]?\s?(\d{1,4}[A-Z]?)\b"
                        r"(?!\.\d)(?!\s?(?:ft|FT|feet|foot|inch|inches|mm)\b)"
                        r"(?!\s?in\b(?:\.|[ \t]*(?:$|[,;)]|dia|DIA|diam|pipe|PIPE|RCP|PVC|HDPE|DIP|x\b|X\b|\d)))", re.M)
# A mark right after the number: a foot or inch mark (a measurement), unless it is a possessive ('MH-3's rim') or
# closes a quote that opened before the label ('label "MH-3"').
_MARKS = "'\"’”′″"
_OPENING = {"'": "'", '"': '"', "’": "‘'", "”": "“\""}


def find_structures(text: str) -> list[Match]:
    """Structure labels, normalized to 'TYPE-NUMBER'.

    Returns:
        List of (text as found, normalized, start, end): 'MH #12' -> 'MH-12', 'CB 3A' -> 'CB-3A', 'SDMH101' ->
        'SDMH-101'. Leading zeros are kept ('MH-012' stays 'MH-012').

    >>> [v for _, v, _, _ in find_structures('''MH-3's rim, label "CB-2", MH 4 in the street, MH 48", MH 5' deep''')]
    ['MH-3', 'CB-2', 'MH-4']
    """
    out = []
    for m in _STRUCTURE.finditer(text):
        s, e = m.span()
        mark = text[e:e + 1]
        if mark and mark in _MARKS:
            possessive = re.match(r"['’]s\b", text[e:e + 3])
            quoted = s > 0 and text[s - 1] in _OPENING.get(mark, "")
            if not (possessive or quoted):
                continue
        out.append((m.group(0), f"{m.group(1)}-{m.group(2)}", s, e))
    return out


# Drawing sheet numbers: 'Sheet C-101', 'Sht. C3.1', 'Dwg No. SD-2', 'Drawing: P-4'.
#   \b(?:Sheet|Sht\.?|Dwg\.?|Drawing)       the keyword is required
#   \s*(?:No\.?|Number|#)?\s*[:=]?\s*       optional number word and ':' or '='
#   ([A-Z]{1,3})                            group 1: discipline letters ('C', 'SD', 'ABC')
#   [-.]?                                   optional '-' or '.' between letters and number
#   (\d{1,4}(?:\.\d{1,2})?)\b               group 2: sheet number, optionally with a '.1'-style sub-number
# re.I, so 'SHEET c-101' also matches (letters are uppercased in the normalized value). Plain numbers without letters
# ('Sheet 5 of 12') are deliberately not matched: they repeat in every drawing set and would link unrelated files.
# Side effect of re.I: 'Drawing No12' is read as letters 'No' + number 12 -> 'NO-12'.
_SHEET = re.compile(r"\b(?:Sheet|Sht\.?|Dwg\.?|Drawing)\s*(?:No\.?|Number|#)?\s*[:=]?\s*([A-Z]{1,3})[-.]?(\d{1,4}(?:\.\d{1,2})?)\b",
                    re.I)


def find_sheets(text: str) -> list[Match]:
    """Sheet numbers, normalized to 'LETTERS-NUMBER' in capitals.

    Returns:
        List of (text as found, normalized, start, end): 'Sheet C101' -> 'C-101', 'Dwg. c.3.1' -> 'C-3.1'.
    """
    return [(m.group(0), f"{m.group(1).upper()}-{m.group(2)}", *m.span()) for m in _SHEET.finditer(text)]


# Email addresses: local part of word characters, dots, '+' or '-', then '@', a domain of one or more dot-separated
# labels, and a final top-level domain of 2+ letters. Example: 'j.smith+rfi@acme-eng.co.uk'.
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}\b", re.I)


def find_emails(text: str) -> list[Match]:
    """Email addresses, normalized to lowercase.

    Returns:
        List of (text as found, lowercased address, start, end): 'J.Smith@Acme.com' -> 'j.smith@acme.com'.
    """
    return [(m.group(0), m.group(0).lower(), *m.span()) for m in _EMAIL.finditer(text)]


# --- people ---------------------------------------------------------------------------------------------------------

# One name word: a capital letter, then lowercase letters, apostrophes or hyphens, again after an inner capital
# ('Smith', 'Anne-Marie', 'Muñoz', "O'Brien", 'McDonald', 'Smith-Lee'). All-capital words don't qualify.
# Note: patterns compiled with re.I make this case-insensitive (see the sign-off pattern below).
_UPPER, _LOWER = "A-ZÀ-ÖØ-Þ", "a-zß-öø-ÿ"
_NAME = rf"[{_UPPER}][{_LOWER}'’-]+(?:[{_UPPER}][{_LOWER}'’-]+)*"
# Professional credentials written after a name: P.E./PE/P. E. (professional engineer), PLS / P.L.S. (licensed
# surveyor), RLA (registered landscape architect), AIA (architect), EIT (engineer in training), PMP (project manager).
# 'P.L.S.' is listed first so the longer dotted form wins. Where it's used, it is followed by _CRED_END ("not followed
# by a letter") rather than \b: after the final '.' of 'P.L.S.' or 'P.E.' there is no word boundary before a space.
_CREDENTIAL = r"P\.L\.S\.|P\.?\s?E\.?|PLS|RLA|AIA|EIT|PMP"
_CRED_END = r"(?![A-Za-z])"
# What shows the letters aren't someone's credential, on the same line: 'Payment Certificate AIA Document G702' (a form
# of the architects' institute), 'Black Corrugated PE pipe' (polyethylene).
_NOT_CRED = (r"(?!\.?[^\S\r\n]+\(?(?:Document|[A-G]\d{3}|(?i:pipes?|piping|tubing|liners?|fittings?|conduit|sleeves?|"
             r"film|sheeting|poly\w*))\b)")
# Words that make a sign-off line a job title, not a name ('Thanks,\nProject Manager'). Compared in lower case.
TITLE_WORDS = {"manager", "engineer", "director", "inspector", "superintendent", "coordinator", "supervisor", "foreman",
               "surveyor", "estimator", "technician", "designer", "architect", "associate", "president", "principal",
               "administrator", "department", "team", "office", "group", "assistant", "planner", "consultant"}
# Person patterns; group 1 of each is the name. All three count as "strong" evidence in intel.py.
_PERSON_PATTERNS = [
    # J. Smith (PE) / John Smith, P.E. / John Q. Smith PLS
    # Group 1 is either 'First [M.] Last' or 'J. Last'; then an optional comma, an optional '(' and a credential.
    # A credential is required: two capitalized words alone are far too common ('Storm Drain') to mean a person.
    re.compile(rf"\b((?:{_NAME}\s+(?:[A-Z]\.\s+)?{_NAME})|(?:[A-Z]\.\s?{_NAME})),?\s*\(?\s*(?:{_CREDENTIAL}){_CRED_END}"
               rf"{_NOT_CRED}\)?"),
    # Mr. Smith / Ms. Robin Lee / Dr. A. Jones
    # Honorific (dot optional), then group 1: an optional first name or initial and a last name. A single surname
    # ('Mr. Smith' -> 'Smith') is accepted here because the honorific makes it clearly a person.
    re.compile(rf"\b(?:Mr|Ms|Mrs|Dr)\.?\s+((?:{_NAME}\s+|[A-Z]\.\s?)?{_NAME})\b"),
    # Sign-offs: "Regards,\nRobin Lee"
    # A closing word ('Thanks', 'Regards', 'Best', ...) with optional punctuation, end of line, optional blank lines,
    # then a line that holds only 'First [M.] Last' (group 1). The name line must end right after the name.
    # Only the closing word ignores case ((?i:...)); the name words must be capitalized, so 'Thanks,\nsee attached'
    # is not a person. A job title on that line ('Project Manager') is dropped by clean_person (TITLE_WORDS).
    re.compile(rf"(?i:Thanks|Thank you|Regards|Best regards|Kind regards|Sincerely|Respectfully|Best|Cheers)[,!.]?[ \t]*"
               rf"\r?\n(?:[ \t]*\r?\n)*[ \t]*({_NAME}(?:\s+[A-Z]\.)?\s+{_NAME})[ \t]*(?:\r?\n|$)"),
]
# "J. Smith": counted only when it matches a person found some other way.
# Initial, dot, optional space, surname: 'J. Smith', 'J.Smith'. intel.py treats these as "weak" records that only attach
# to a person already known from a strong source (credential, header, author) with the same initial and surname.
_INITIAL_NAME = re.compile(rf"\b([A-Z]\.\s?{_NAME})\b")
# Title-block attributes in drawings: "DRAWN BY = J. SMITH", "CHECKED: R. LEE"
# dxftext.describe writes block attributes as 'TAG = value' on their own line, so this reads lines such as
# '[block TITLE, layer TB] DRAWN_BY = J. SMITH'. Parts:
#   keyword in capitals (DRAWN, DESIGNED, CHECKED, APPROVED, ENGINEER, SURVEYED ... and short forms DRN, CHKD ...)
#   (?:[ _]?BY)?        optional 'BY', 'BY' after a space, or '_BY'
#   (?:...)             '=' with its value on the same line (a block attribute; an empty one took the next line's
#                       text), or ':' whose value may be on the next line ('DRAWN BY:' over 'J. SMITH')
#   ([A-Z][A-Za-z.' -]{3,40}?)  group 1: the value, starting with a capital, 4 to 41 characters (lazy, so it stops at
#                       the first possible end)
#   \s*(?:$|\n|\|)      then end of line (re.M) or a '|' cell separator
# Note: the value must be at least 4 characters, so bare initials such as 'CHECKED: RL' are NOT matched; and
# find_people also drops one-word values. Only names like 'J. SMITH' or 'ROBIN LEE' get through.
_TITLE_BLOCK = re.compile(r"(?:\b|AEC_)(?:DRAWN|DRAWER|DRN|DESIGNED|DESIGNER|DSGN|DES|CHECKED|CHECKER|CHKD|CHK|"
                          r"APPROVED|APPR|REVIEWER|ENGINEER|SURVEYED|SURVEYOR)"
                          r"(?:[ _]?BY)?\s*(?:=[^\S\r\n]*|:\s*)([A-Z][A-Za-z.' -]{3,40}?)\s*(?:$|\n|\|)", re.M)
# What a title block holds next to the names: under an empty 'DRAWN BY:', 'GRADING PLAN' is the sheet's title.
_SHEET_WORDS = re.compile(r"\b(?:Plans?|Sheets?|Details?|Drainage|Profiles?|Sections?|Notes|Layout|Scale|Date|Project|"
                          r"Drawings?|Survey|Title|Revisions?|Issued?|Improvements)\b")
# Lowercased names that are never real people: default account/author names written by Office and other programs
# into document properties or email headers. 'nick' is a lone first name listed so that it is never treated as a
# person. Also used by insights.py to hide such authors.
NOT_PEOPLE = {"user", "admin", "administrator", "owner", "unknown", "wordcraft user", "microsoft office user",
              "authorised user", "authorized user", "windows user", "valued customer", "the user", "nick", "suite"}
# What US government email display names add to a name ("Parker, Dana J CIV USARMY CESWF (USA)", "USACE Jordan
# Reyes"): status and service words, and the office code after USARMY (CESWF), dropped before the name is read.
_DESIGNATORS = re.compile(r"\b(?:CIV|CTR|MIL)\b|\bUSARMY(?:\s+[A-Z]{3,6})?\b|\b(?:USACE|USN|USAF|USMC|USCG|DOD|DHS)\b")
# A name whose last word is one of these is a company: "Acme Surveying Inc".
_COMPANY_END = {"inc", "llc", "corp", "co", "company", "ltd", "lp", "llp", "pllc", "pc", "pa", "jv", "group"}


def find_people(text: str) -> list[Match]:
    """Names of people that come with strong evidence: a credential, an honorific, a sign-off, or a title-block field.

    Returns:
        List of (text as found, cleaned name, start, end), where start/end are the span of the name itself (group 1),
        not of the whole match. Examples: 'John Smith, P.E.' -> 'John Smith'; 'Mr. Smith' -> 'Smith';
        'DRAWN BY = J. SMITH' -> 'J. Smith'. Results are in pattern order and may repeat the same name.

    Bare 'J. Smith' mentions are not returned here; see find_initial_names.
    """
    out: list[Match] = []
    for pattern in _PERSON_PATTERNS:
        for m in pattern.finditer(text):
            name = clean_person(m.group(1))
            if name:
                out.append((m.group(1), name, *m.span(1)))
    for m in _TITLE_BLOCK.finditer(text):
        # Title blocks are usually in capitals: 'J. SMITH' -> 'J. Smith' so it can match names found elsewhere.
        name = clean_person(m.group(1).title())
        # Require at least two words: a single word in a title block is too often initials or a company code. 'ENGINEER:
        # ACME ENGINEERING' or 'APPROVED BY: CITY OF RALEIGH' is a firm or an agency.
        if name and " " in name and not _SHEET_WORDS.search(name) and not re.search(
                rf"\b(?:{_TRADE}|{_LEGAL})(?![A-Za-z])|^(?:City|County|Town|State) ", name):
            out.append((m.group(1), name, *m.span(1)))
    return out


def find_initial_names(text: str) -> list[Match]:
    """Every 'J. Smith'-style mention (initial + surname), for intel.py's weak person records.

    Returns:
        List of (text as found, cleaned name, start, end). The cleaned name can be '' when clean_person rejects it
        (callers skip those).
    """
    return [(m.group(1), clean_person(m.group(1)), *m.span(1)) for m in _INITIAL_NAME.finditer(text)]


# An empty spreadsheet cell as markitdown (pandas) writes it: 'NaN', or a header with no name ('Unnamed: 3').
_EMPTY_CELL = re.compile(r"(?<=\|)[ \t]*(?:NaN|Unnamed: \d+)[ \t]*(?=\|)")


def blank_cells(text: str) -> str:
    """A Markdown table with its empty cells blank instead of 'NaN' or 'Unnamed: 3', so a row reads as its words.

    >>> blank_cells("| Unnamed: 0 | Qty | | DO NOT USE | NaN | NaN |")
    '| | Qty | | DO NOT USE | | |'
    """
    return _EMPTY_CELL.sub(" ", text)


_THING_END = {"pipe", "pipes", "liner", "liners", "culvert", "culverts", "drain", "drains", "inlet", "inlets", "manhole",
              "manholes", "valve", "valves", "headwall", "headwalls", "conduit", "sleeve", "fitting", "fittings"}


def clean_person(name: str) -> str:
    """'"Smith, John" (PE)' -> 'John Smith'; '' when it doesn't look like a person's name.

    Used on detector matches, on email header display names and on document authors, so it must cope with messy
    input. Steps:
      1. Drop anything in (parentheses) or [brackets], then surrounding quotes.
      2. Drop credentials (', P.E.', ' PLS' ...) and a leading honorific ('Mr.', 'Dr', 'Prof.').
      3. 'Last, First' -> 'First Last' when there is exactly one comma, the part before it is one word and the part
         after it is letters/dots/spaces ('Smith, John Q.' -> 'John Q. Smith').
      4. Collapse whitespace, trim spaces, dots and commas at the ends.
      5. Reject: empty, contains '@', a placeholder from NOT_PEOPLE, a job title (last word in TITLE_WORDS, e.g.
         'Project Manager'), longer than 60 characters, more than 4 words, or any word that is not letters plus
         . ' - (so digits, '&', '/' etc. reject the whole name).

    Args:
        name: raw text; None or non-strings are tolerated (converted with str()).

    Returns:
        The cleaned name (original capitalisation kept), or '' when it is not a plausible person name.
        Examples: 'Dr. Robin Lee' -> 'Robin Lee'; 'Microsoft Office User' -> ''; 'jsmith@acme.com' -> '';
        'Acme 2 LLC' -> ''; 'Parker, Dana J CIV USARMY CESWF (USA)' -> 'Dana J Parker'; 'ROBIN LEE' -> 'Robin Lee';
        'Acme Surveying Inc' -> ''; 'Field Office User' -> ''; 'opus' -> ''.
    """
    name = re.sub(r"\(.*?\)|\[.*?\]", " ", str(name or "")).strip().strip("'\"")
    name = re.sub(r"\s+", " ", _DESIGNATORS.sub(" ", name)).strip(" ,")
    name = re.sub(rf",?\s*\b(?:{_CREDENTIAL}){_CRED_END}\.?", "", name)
    name = re.sub(r"^(?:Mr|Ms|Mrs|Dr|Prof)\.?\s+", "", name)
    if name.count(",") == 1:
        last, first = (p.strip() for p in name.split(","))
        if re.fullmatch(r"(?:[^\W\d_]|['’-])+", last) and re.fullmatch(r"(?:[^\W\d_]|[.'’ -])+", first):
            name = f"{first} {last}"
    name = re.sub(r"\s+", " ", name).strip(" .,")
    if not name or "@" in name or name.lower() in NOT_PEOPLE or len(name) > 60:
        return ""
    if name.split()[-1].lower().strip(".") in _COMPANY_END:
        return ""
    # A computer's account ('Field Office User', 'Windows Users') or a program's one-word lower-case name ('opus').
    if name.split()[-1].lower() in ("user", "users") or (" " not in name and name.islower()):
        return ""
    # 'JORDAN ALEX REYES' -> 'Jordan Alex Reyes', so it matches the same name written normally.
    if name.isupper() and " " in name:
        name = name.title()
    # A job title, not a name: 'Project Manager', 'Field Engineer' (sign-off lines often hold one).
    if name.split()[-1].lower() in TITLE_WORDS:
        return ""
    # A thing in a title block's 'Drawn by' column or a material schedule: 'Drain Pipe PE liner'.
    if name.split()[-1].lower() in _THING_END:
        return ""
    words = name.split()
    if len(words) > 4 or not all(re.fullmatch(r"[^\W\d_](?:[^\W\d_]|[.'’-])*", w) for w in words):
        return ""
    return name


def person_key(name: str) -> str:
    """A comparison key for a person's name: lowercase letters and single spaces only.

    Dots become spaces and everything except a-z and spaces is removed, so different spellings of the same written
    name compare equal: 'J. Smith' -> 'j smith', 'J.Smith' -> 'j smith', 'John Q. Smith' -> 'john q smith',
    "O'Brien" -> 'obrien'. It does not reorder names: 'Smith, John' -> 'smith john' (run clean_person first to get
    'John Smith'). The final replace collapses one level of double spaces, which is enough for clean_person output.

    intel.py uses these keys as union-find node names ('n:<key>') to merge records of the same person.
    """
    return re.sub(r"[^a-z ]", "", fold(name).lower().replace(".", " ")).strip().replace("  ", " ")


# --- organizations --------------------------------------------------------------------------------------------------

# Legal-form suffixes of company names (an alternation, used inside larger patterns). Longer forms come first so
# 'Incorporated' isn't read as 'Inc' + 'orporated'; the final dot of the dotted forms is optional because clean_org
# trims trailing dots before removing the suffix.
_LEGAL = r"Incorporated|Inc\.?|LLC|L\.L\.C\.?|Corporation|Corp\.?|Ltd\.?|LLP|PLLC|P\.C\.?"
# Trade words that end many civil/construction firm names ('Smith Engineering', 'Acme Paving'). Case-sensitive.
_TRADE = (r"Engineers|Engineering|Associates|Group|Construction|Contractors|Contracting|Paving|Surveying|Consultants|"
          r"Architects|Excavating|Utilities|Services|Partners|Company")
# Names stay on one line ([ \t], never \s) so they can't run into the next sentence or paragraph.
# Group 1 of each pattern is the name itself (without the legal suffix); find_orgs keeps the earlier pattern on overlap.
_ORG_PATTERNS = [
    # Capitalized words ending in a trade word, optionally followed by a legal suffix:
    # 'Smith Engineering', 'Acme Paving, LLC', 'Blue Ridge Surveying Inc.'. Up to five words before the trade word
    # ({0,4}? plus one optional). A word is a capital followed by word characters, '&', apostrophes, dots or dashes
    # ('AT&T', 'J.R.'). Leading filler words ('The', 'Dear', 'Re') are removed later by clean_org.
    re.compile(rf"\b((?:[A-Z][\w&'.-]*[ \t]+){{0,4}}?(?:[A-Z][\w&'.-]*[ \t]+)?(?:{_TRADE}))(?:,?[ \t]+(?:{_LEGAL}))?\b"),
    # One to four capitalized words followed by a legal suffix: 'Acme Holdings Inc', 'Blue Ridge, LLC'. Group 1 keeps
    # its trailing spaces; clean_org trims them. (?![\w]) makes sure the suffix is a whole word ('Incline' is refused).
    re.compile(rf"\b((?:[A-Z][\w&'.-]*[ \t]+){{1,4}}?)(?:,?[ \t]*)(?:{_LEGAL})(?![\w])"),
    # Public bodies of the form '<body> of [the] <Name>': 'City of Raleigh', 'Department of Transportation',
    # 'Board of the County Commissioners'. Up to four capitalized words after 'of'.
    re.compile(r"\b((?:City|County|Town|Village|State|Department|Dept\.?|Board|District|Authority|Commission)[ \t]+of[ \t]+"
               r"(?:the[ \t]+)?(?:[A-Z][\w'-]*[ \t]?){1,4})"),
    # Public bodies of the form '<Name> County' etc.: 'Wake County', 'Cary Township', 'Neuse Water District'.
    # One to three capitalized words before the kind.
    re.compile(r"\b((?:[A-Z][\w'-]*[ \t]){1,3}(?:County|Township|Water District|Sewer District|School District))\b"),
]
# Leading words that are not part of an organization's name (greetings, prepositions, email prefixes, roles). clean_org
# strips them from the front of a match: 'Dear Smith Engineering' -> 'Smith Engineering'. Compared lowercase.
_ORG_STOP = {"the", "a", "an", "dear", "from", "to", "per", "and", "our", "your", "with", "for", "by", "of", "at", "in",
             "on", "re", "fw", "fwd", "subject", "attn", "cc", "owner", "contractor", "engineer", "client"}
# Public webmail domains: an address there says nothing about which company the person works for, so intel.py does not
# turn these domains into organizations.
FREE_MAIL = {"gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "aol.com", "icloud.com", "live.com", "msn.com",
             "comcast.net", "att.net", "verizon.net", "me.com", "mail.com", "protonmail.com", "ymail.com"}


def clean_org(name: str) -> str:
    """Tidy an organization name found by a pattern; '' when nothing name-like is left.

    Steps: cut at the first '. ' (end of a sentence), collapse whitespace, trim spaces/commas/dots at the ends, drop
    leading filler words from _ORG_STOP, drop a trailing legal suffix, and require at least 3 characters including two
    letters in a row.

    Examples: 'Dear Smith Engineering' -> 'Smith Engineering'; 'Re: Acme Paving' -> 'Acme Paving';
    'Acme Holdings, Inc' -> 'Acme Holdings'; 'Blue Ridge, L.L.C.' -> 'Blue Ridge'. Limit: 'J. Smith Engineering' ->
    'J' -> '' (the '. ' cut).
    """
    name = re.split(r"\.\s", name)[0]  # stop at the end of a sentence
    words = re.sub(r"\s+", " ", name).strip(" ,.").split(" ")
    # 'Re:' and 'Attn.' should count as the stop words 're' and 'attn', so trailing '.' and ':' are ignored here.
    while words and words[0].lower().strip(".:") in _ORG_STOP:
        words = words[1:]
    name = " ".join(words)
    name = re.sub(rf",?\s+(?:{_LEGAL})$", "", name).strip(" ,.")
    return name if len(name) >= 3 and re.search(r"[A-Za-z]{2}", name) else ""


def org_key(name: str) -> str:
    """A comparison key for an organization: no legal suffix, lowercase, words separated by single spaces.

    'Acme Paving, Inc.' -> 'acme paving'; 'ACME PAVING' -> 'acme paving'; 'Acme Incorporated' -> 'acme' (same as
    'Acme Inc'). intel.py uses it as the union-find node name ('o:<key>') and compares it (spaces removed) with email
    domains. A suffix is only removed as a whole word, so 'Corporate Paving' stays 'corporate paving'.
    """
    key = re.sub(rf"\b(?:{_LEGAL})(?![A-Za-z])", "", name, flags=re.I)
    return re.sub(r"[^a-z0-9]+", " ", key.lower()).strip()


def find_orgs(text: str) -> list[Match]:
    """Organization names: firms with a trade word or legal suffix, and public bodies.

    Returns:
        List of (whole match as found, cleaned name, start, end). Note the asymmetry: the found text is the whole
        match (it may include ', LLC' or a leading 'Dear'), while start/end are the span of the name group only.
        Only names of two or more words after cleaning are kept ('Engineering' alone is not an organization).
    """
    out: list[Match] = []
    taken: list[tuple[int, int]] = []  # name spans already claimed by an earlier pattern
    for pattern in _ORG_PATTERNS:
        for m in pattern.finditer(text):
            s, e = m.span(1)
            if _overlaps(taken, s, e):
                continue
            name = clean_org(m.group(1))
            if name and len(name.split()) >= 2:
                out.append((m.group(0), name, s, e))
                insort(taken, (s, e))
    return out


# --- places ---------------------------------------------------------------------------------------------------------

# Street-suffix abbreviation (lowercase, without dot) -> full word, so '12 Main St.' and '12 Main Street' normalize the
# same. Suffixes not listed (e.g. 'Way') are kept as written, title-cased.
_SUFFIXES = {"st": "Street", "ave": "Avenue", "rd": "Road", "dr": "Drive", "ln": "Lane", "blvd": "Boulevard",
             "hwy": "Highway", "pkwy": "Parkway", "ct": "Court", "pl": "Place", "cir": "Circle", "trl": "Trail"}
# Street suffixes, full and abbreviated, for street addresses. Within each pair the full word comes first so 'Drive' is
# not cut to 'Dr'. Case-sensitive (capitalized).
_SUFFIX_RE = (r"Street|St|Avenue|Ave|Road|Rd|Drive|Dr|Lane|Ln|Boulevard|Blvd|Way|Court|Ct|Highway|Hwy|Parkway|Pkwy|"
              r"Place|Pl|Circle|Cir|Trail|Trl")
# Street addresses with a house number: '123 Main Street', '45 N. Oak Ave.', '7 Old Mill Rd'.
# On one line: 'Sheet 12' over 'Main Street Drainage' isn't 12 Main Street (_GAP: spaces, no line break).
#   (\d{1,6})                         group 1: house number
#   ((?:[NSEW]\.?\s+)?(?:[A-Z][a-z]+\s+){1,3})  group 2: optional compass letter, then 1-3 capitalized words
#   ({_SUFFIX_RE})\b\.?               group 3: the suffix, plus an optional abbreviation dot
_GAP = r"[^\S\r\n]+"
_ADDRESS = re.compile(rf"\b(\d{{1,6}}){_GAP}((?:[NSEW]\.?{_GAP})?(?:[A-Z][a-z]+{_GAP}){{1,3}})({_SUFFIX_RE})\b\.?")
# Street names without a house number: 'Quarry Road', 'Main Street'. Only spelled-out suffixes are accepted here
# (abbreviations like 'St' or 'Dr' are only trusted after a house number), and only the most common ones.
_STREET = re.compile(rf"\b((?:[A-Z][a-z]+{_GAP}){{1,3}})(Street|Avenue|Road|Drive|Lane|Boulevard|Highway|Parkway)\b")
# Parcel / tax identifiers: 'Parcel 0712-34-5678', 'APN: 123-456-789', 'PIN 0712345678', 'Tax Map 12-34-56'.
# The keyword is case-sensitive; then an optional 'No', 'No.', '#' or 'ID', an optional ':' '#' or '-', and group 1:
# 6 to 22 characters of digits and dashes that starts and ends with a digit.
_PARCEL = re.compile(r"\b(?:Parcel|APN|PIN|Tax\s+Map)\s*(?:No\.?|#|ID)?\s*[:#-]?\s*(\d[\d-]{4,20}\d)\b")
# Leading words that are not part of a street's name ('on Main Street', 'along Quarry Road'). Compared lowercase.
# Note: the full compass words are removed, but single-letter compass prefixes ('N.') are kept.
_STREET_STOP = {"the", "on", "at", "of", "and", "from", "to", "along", "north", "south", "east", "west"}


def _street_name(words: str, suffix: str) -> str:
    """Build a normalized street name from the words before the suffix and the suffix itself.

    Leading stop words are dropped and the suffix is expanded: ('along Old Mill ', 'Rd') -> 'Old Mill Road';
    ('N. Main ', 'St') -> 'N. Main Street'. Returns '' when no words remain (e.g. ('the ', 'Road')).
    """
    parts = [w for w in words.split() if w]
    while parts and parts[0].lower() in _STREET_STOP:
        parts = parts[1:]
    if not parts:
        return ""
    return " ".join(parts + [_SUFFIXES.get(suffix.lower().rstrip("."), suffix.title())])


def find_places(text: str) -> list[Match]:
    """Street addresses, street names and parcel numbers.

    Returns:
        List of (text as found, normalized, start, end):
          - addresses:  '123 N. Main St.' -> '123 N. Main Street'
          - streets:    'along Quarry Road' -> 'Quarry Road' (skipped where an address already covers the text)
          - parcels:    'APN: 123-456-789' -> 'Parcel 123-456-789'
        intel.py additionally records an address's street without the number ('N. Main Street') as its own place, so
        a street is linked to every file that names it with or without a house number.
    """
    out: list[Match] = []
    taken: list[tuple[int, int]] = []  # spans of addresses, so the street pass doesn't report the same street again
    for m in _ADDRESS.finditer(text):
        street = _street_name(m.group(2), m.group(3))
        if street:
            out.append((m.group(0), f"{m.group(1)} {street}", *m.span()))
            insort(taken, m.span())
    for m in _STREET.finditer(text):
        s, e = m.span()
        if _overlaps(taken, s, e):
            continue
        street = _street_name(m.group(1), m.group(2))
        # A non-empty street always has a name word plus the suffix, so this length check is a safety net.
        if street and len(street.split()) >= 2:
            out.append((m.group(0), street, s, e))
    for m in _PARCEL.finditer(text):
        out.append((m.group(0), f"Parcel {m.group(1)}", *m.span()))
    return out


# --- requirement changes ----------------------------------------------------------------------------------------------
# Wording that says how the work must be done from now on, or that an earlier way is replaced: the sentences a person
# reviews first, newest first, to know the current standard (intel.py puts them on the timeline as kind 'change' and
# the reading queue puts their files first). Categories, in the order they are tried (the first one found in a
# sentence names it):
#   from now on   'going forward', 'from now on', 'effective immediately', 'until further notice'
#   replaced      'no longer', 'instead of', 'supersedes', 'disregard the previous', 'do not use', 'has changed'
#   revised       'revised spec', 'updated standard', 'new requirement', 'latest revision', 'new naming'
#   instruction   (emails only) 'please use', 'please make sure', 'you must', 'are required', 'per the client'
_CHANGE_CUES = [
    ("from now on", r"(?:going|moving) forward|from (?:now|here|this point) on|from this point forward|"
                    r"until further notice|effective (?:immediately|today|tomorrow|as of|on|\d)|"
                    r"as of (?:today|now|this (?:week|month)|\d)"),
    ("replaced", r"no longer(?! than| then)|supersed(?:e|es|ed|ing)|replaces|replaced (?:by|with)|"
                 r"(?:disregard|ignore) (?:the |my |our |that )?(?:previous|prior|earlier|last|old|original)|"
                 r"do not use|don'?t use|stop using|start using|(?:has|have) (?:been |now )?changed|"
                 r"(?:changed|switch(?:ed|ing)?|changing) (?:it |this |that |them |everything )?(?:to|over to)\b"),
    ("revised", r"(?:revised|updated|new|latest|current|amended|corrected) (?:requirements?|standards?|specs?|"
                r"specifications?|criteria|procedures?|process|templates?|formats?|coding|codes?|code list|naming|"
                r"tolerances?|details?|typicals?|guidelines?|deliverables?|layers?|layer names|versions?|revisions?|"
                r"rev\b|plans?|drawings?|design|alignment|grades?|elevations?|offsets?|stationing|datum|geoid)"),
    # In an email "instead of" and "in lieu of" announce a change; in a specification they are its normal wording
    # ("in lieu of stationing"), so like "instruction" they are looked for in emails only (EMAIL_ONLY).
    ("replaced", r"instead of|in lieu of"),
    ("instruction", r"please (?:use|make sure|ensure|start|stop|always|never|do not|don'?t|only|include|add|remove|"
                    r"change|switch|follow|submit|send|label|name|show|set)|"
                    r"(?:you|we|they|everyone|crews?) (?:must|shall|need to|have to|are required to|should always)|"
                    r"(?:is|are) (?:now )?(?:required|mandatory)|"
                    r"per (?:the |our |their )?(?:client|owner|engineer(?: of record)?|eor|inspector|pm|"
                    r"project manager|district|county|city|agency|corps|contractor)\b"),
]
_CHANGE_RE = [(label, re.compile(r"(?<![\w'])(?:" + pattern + r")(?![\w'])", re.I)) for label, pattern in _CHANGE_CUES]
# Positions in _CHANGE_RE of the cues looked for in emails only: the "instruction" wording and "instead of".
EMAIL_ONLY = {len(_CHANGE_CUES) - 2, len(_CHANGE_CUES) - 1}
# Where an email's own words end and the quoted earlier messages begin.
_QUOTE_START = re.compile(
    r"^(?:-{2,}\s*Original Message\s*-{2,}|_{10,}|>|On .{5,200}wrote:\s*$|From:\s.+\n(?:.*\n){0,3}?(?:Sent|Date):\s)",
    re.I | re.M)
MAX_CHANGE_CHARS = 300


def own_words(email_body: str) -> str:
    """The part of an email body its sender wrote: everything before the first quoted earlier message ('-----Original
    Message-----', Outlook's 'From: ... Sent:' block, 'On ... wrote:', '>' lines, a line of underscores). A change
    quoted in a reply is then dated by the message that made it, not by every reply after it."""
    m = _QUOTE_START.search(email_body)
    return email_body[: m.start()] if m else email_body


def find_changes(text: str, email: bool = False) -> list[Match]:
    """Sentences that change or set how the work must be done (see _CHANGE_CUES); `email` adds the 'instruction'
    wording, which in specifications would match nearly every sentence.

    Returns:
        List of (the sentence, at most MAX_CHANGE_CHARS characters, category, start, end), one per sentence (its
        first cue's category), in text order. Sentences end at '.', '!', '?' followed by a space, or a line break.
    """
    out: list[Match] = []
    taken: list[tuple[int, int]] = []
    for i, (label, pattern) in enumerate(_CHANGE_RE):
        if i in EMAIL_ONLY and not email:
            continue
        for m in pattern.finditer(text):
            if _overlaps(taken, m.start(), m.start() + 1):
                continue
            # The sentence around the cue: back to the previous sentence end or line break, on to the next one. Each
            # mark is looked for only as far as the nearest one found: a text with no '! ' in it was searched from end
            # to end for every cue (a long specification took minutes).
            back = text.rfind("\n", 0, m.start())
            for mark in (". ", "! ", "? "):
                back = max(back, text.rfind(mark, back + 1, m.start()))
            start = back + 1
            ahead = text.find("\n", m.end())
            for mark in (". ", "! ", "? "):
                nearer = text.find(mark, m.end(), ahead + 1 if ahead >= 0 else len(text))
                ahead = nearer if nearer >= 0 else ahead
            end = ahead + 1 if ahead >= 0 else len(text)
            while start < end and text[start] in " .!?\t\r\n":
                start += 1
            sentence = re.sub(r"\s+", " ", text[start:end]).strip()
            if len(sentence) < 12:
                continue
            if len(sentence) > MAX_CHANGE_CHARS:
                # Keep the cue, with as much of the sentence around it as fits.
                at = max(0, m.start() - start - MAX_CHANGE_CHARS // 2)
                sentence = "…" + re.sub(r"\s+", " ", text[start + at: start + at + MAX_CHANGE_CHARS]).strip() + "…"
            insort(taken, (start, end))
            out.append((sentence, label, start, end))
    return sorted(out, key=lambda match: match[2])
