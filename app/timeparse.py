"""Turn Hinglish/Hindi/English date-and-time phrases into datetimes.

Pure, deterministic parsing — no LLM involved, so `agent.py` and the eval
suite can trust the result. Covers the phrase shapes a caller actually
uses on the phone: relative days (aaj/kal/parso), weekday names (Hindi and
English), parts of day (subah/dopahar/shaam/raat), Hindi half/quarter time
words (saade/paune/sava), calendar dates ("17 December", "17 दिसंबर") and
plain digital/clock times. Devanagari input (how Saarika's codemix STT writes
Hindi words) is first mapped onto the same romanised vocabulary.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

NUM_WORDS = {
    "ek": 1,
    "do": 2,
    "teen": 3,
    "char": 4,
    "chaar": 4,
    "paanch": 5,
    "panch": 5,
    "chhe": 6,
    "che": 6,
    "saat": 7,
    "aath": 8,
    "ath": 8,
    "nau": 9,
    "das": 10,
    "dus": 10,
    "gyarah": 11,
    "gyara": 11,
    "baarah": 12,
    "barah": 12,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
}

NUM_PATTERN = r"(\d{1,2}|" + "|".join(sorted(NUM_WORDS, key=len, reverse=True)) + r")"

WEEKDAYS = {
    "monday": 0,
    "somvaar": 0,
    "somvar": 0,
    "tuesday": 1,
    "mangalvar": 1,
    "mangalwar": 1,
    "wednesday": 2,
    "budhvar": 2,
    "budhwar": 2,
    "thursday": 3,
    "guruvar": 3,
    "brihaspativar": 3,
    "brihaspatiwar": 3,
    "friday": 4,
    "shukravar": 4,
    "shukrawar": 4,
    "saturday": 5,
    "shanivar": 5,
    "shaniwar": 5,
    "sunday": 6,
    "raviwar": 6,
    "ravivar": 6,
    "itwar": 6,
}

PERIOD_WORDS = {
    "subah": "am",
    "morning": "am",
    "dopahar": "pm",
    "afternoon": "pm",
    "shaam": "pm",
    "sham": "pm",
    "evening": "pm",
    "raat": "pm",
    "night": "pm",
}

NIGHT_WORDS = {"raat", "night"}


MONTHS = {
    "january": 1,
    "jan": 1,
    "february": 2,
    "feb": 2,
    "farvari": 2,
    "march": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "may": 5,
    "june": 6,
    "jun": 6,
    "july": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "agast": 8,
    "september": 9,
    "sept": 9,
    "sep": 9,
    "sitambar": 9,
    "october": 10,
    "oct": 10,
    "aktubar": 10,
    "november": 11,
    "nov": 11,
    "navambar": 11,
    "december": 12,
    "dec": 12,
    "disambar": 12,
}

MONTH_PATTERN = r"(" + "|".join(sorted(MONTHS, key=len, reverse=True)) + r")"
DAY_PATTERN = r"(\d{1,2})(?:st|nd|rd|th)?"
# What marks a bare number as a day of the month rather than a clock time.
DAY_MARKER = r"(?:tarikh|tareekh|tarik|date)"

# Devanagari date/time words -> the romanised vocabulary above. Keys are
# nukta-free (see `_normalise`), so "फ़रवरी"/"फरवरी" and "साढ़े"/"साढे" both hit.
# Spelling variants the STT actually alternates between (anusvara vs.
# half-nasal, chandrabindu vs. anusvara) are listed separately.
DEVANAGARI_WORDS = {
    "आज": "aaj",
    "कल": "kal",
    "परसों": "parso",
    "परसो": "parso",
    "सोमवार": "somvaar",
    "मंगलवार": "mangalvar",
    "बुधवार": "budhvar",
    "गुरुवार": "guruvar",
    "बृहस्पतिवार": "brihaspativar",
    "शुक्रवार": "shukravar",
    "शनिवार": "shanivar",
    "रविवार": "ravivar",
    "इतवार": "itwar",
    "सुबह": "subah",
    "दोपहर": "dopahar",
    "शाम": "shaam",
    "रात": "raat",
    "बजे": "baje",
    "साढे": "saade",
    "पौने": "paune",
    "सवा": "sava",
    "एक": "ek",
    "दो": "do",
    "तीन": "teen",
    "चार": "char",
    "पांच": "paanch",
    "पाँच": "paanch",
    "छह": "chhe",
    "छः": "chhe",
    "छे": "chhe",
    "सात": "saat",
    "आठ": "aath",
    "नौ": "nau",
    "दस": "das",
    "ग्यारह": "gyarah",
    "बारह": "barah",
    "जनवरी": "january",
    "फरवरी": "february",
    "मार्च": "march",
    "अप्रैल": "april",
    "मई": "may",
    "जून": "june",
    "जुलाई": "july",
    "अगस्त": "august",
    "सितंबर": "september",
    "सितम्बर": "september",
    "अक्टूबर": "october",
    "अक्तूबर": "october",
    "नवंबर": "november",
    "नवम्बर": "november",
    "दिसंबर": "december",
    "दिसम्बर": "december",
    "तारीख": "tarikh",
    "को": "ko",
}

_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
_NUKTA = "\u093c"


class TimeParseError(ValueError):
    """Raised when no date or no time could be found in the phrase."""


def _num(token: str) -> int:
    return int(token) if token.isdigit() else NUM_WORDS[token]


def _normalise(text: str) -> str:
    """Lowercase, and map Devanagari digits and date/time words onto the
    romanised vocabulary the patterns below match. Token by token rather
    than with regex word boundaries: Devanagari vowel signs aren't `\\w`
    characters, so `\\b` would split words in the middle."""
    text = text.lower().translate(_DEVANAGARI_DIGITS).replace(_NUKTA, "")
    parts = re.split(r"([\s,.!?।॥]+)", text)
    return "".join(DEVANAGARI_WORDS.get(part, part) for part in parts)


def _calendar_date(text: str, now: datetime) -> date | None:
    """ "17 december" / "december 17th". A date already passed this year
    means next year - the same forward-only rule as weekday names; the
    booking window (`booking_window_days`) still rejects anything too far
    out. An impossible date ("31 february") counts as no date at all."""
    match = re.search(rf"\b{DAY_PATTERN}\s+{MONTH_PATTERN}\b", text)
    if match:
        day, month = int(match.group(1)), MONTHS[match.group(2)]
    else:
        match = re.search(rf"\b{MONTH_PATTERN}\s+{DAY_PATTERN}\b", text)
        if not match:
            return None
        month, day = MONTHS[match.group(1)], int(match.group(2))

    for year in (now.year, now.year + 1):
        try:
            candidate = date(year, month, day)
        except ValueError:
            return None
        if candidate >= now.date():
            return candidate
    return None


def _day_of_month(text: str, now: datetime, *, bare_number_is_day: bool) -> date | None:
    """ "17 tarikh" / "17 तारीख" / "17th" / "17 date": a day with no month means
    this month, or next month once that day has passed (or doesn't exist, as
    "31 tarikh" in November) - the same forward-only rule as weekday names.
    A bare number ("17", "17 ko") counts only when it is the whole phrase and the caller
    asked for a date alone (`parse_date`); in a date-and-time phrase it's a
    clock time ("5 baje")."""
    match = (
        re.search(r"\b(\d{1,2})(?:st|nd|rd|th)\b", text)
        or re.search(rf"\b(\d{{1,2}})\s+{DAY_MARKER}\b", text)
        or re.search(rf"\b{DAY_MARKER}\s+(\d{{1,2}})\b", text)
        or (re.fullmatch(r"\s*(\d{1,2})(?:\s+ko)?\s*", text) if bare_number_is_day else None)
    )
    if not match:
        return None
    day = int(match.group(1))
    if not 1 <= day <= 31:
        return None

    year, month = now.year, now.month
    for _ in range(2):
        try:
            candidate = date(year, month, day)
        except ValueError:
            candidate = None
        if candidate is not None and candidate >= now.date():
            return candidate
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return None


def _resolve_date(text: str, now: datetime, *, bare_number_is_day: bool = False) -> date | None:
    # Checked first, most specific first: a full calendar date, then a day of
    # the month, then relative words and weekday names.
    calendar_date = _calendar_date(text, now)
    if calendar_date is not None:
        return calendar_date
    day_of_month = _day_of_month(text, now, bare_number_is_day=bare_number_is_day)
    if day_of_month is not None:
        return day_of_month
    if re.search(r"\bparso\b", text):
        return (now + timedelta(days=2)).date()
    if re.search(r"\bday after tomorrow\b", text):
        return (now + timedelta(days=2)).date()
    if re.search(r"\bkal\b", text):
        return (now + timedelta(days=1)).date()
    if re.search(r"\btomorrow\b", text):
        return (now + timedelta(days=1)).date()
    if re.search(r"\baaj\b", text) or re.search(r"\btoday\b", text):
        return now.date()

    for word, weekday in WEEKDAYS.items():
        if re.search(rf"\b{word}\b", text):
            days_ahead = (weekday - now.weekday()) % 7
            return (now + timedelta(days=days_ahead)).date()

    return None


def _explicit_period(text: str) -> str | None:
    for word, period in PERIOD_WORDS.items():
        if re.search(rf"\b{word}\b", text):
            return period
    return None


def _default_period(hour12: int) -> str:
    """A clinic is open 10:00-20:00, so an unqualified hour is most likely
    that business-hours reading: 8-11 -> morning, 1-7 and 12 -> afternoon/
    evening (noon counts as midday, i.e. "pm")."""
    if 8 <= hour12 <= 11:
        return "am"
    return "pm"


def _to_24h(hour12: int, period: str) -> int:
    if period == "am":
        return 0 if hour12 == 12 else hour12
    return 12 if hour12 == 12 else hour12 + 12


def _resolve_time(text: str) -> tuple[int, int] | None:
    patterns: list[tuple[str, callable]] = [
        (r"half past " + NUM_PATTERN, lambda m: (_num(m.group(1)), 30)),
        (r"quarter to " + NUM_PATTERN, lambda m: (_num(m.group(1)) - 1, 45)),
        (r"quarter past " + NUM_PATTERN, lambda m: (_num(m.group(1)), 15)),
        (r"saade " + NUM_PATTERN, lambda m: (_num(m.group(1)), 30)),
        (r"paune " + NUM_PATTERN, lambda m: (_num(m.group(1)) - 1, 45)),
        (r"sava " + NUM_PATTERN, lambda m: (_num(m.group(1)), 15)),
        (r"(\d{1,2}):(\d{2})\s*(am|pm)?", None),
        (NUM_PATTERN + r"\s*baje", lambda m: (_num(m.group(1)), 0)),
        (r"(\d{1,2})\s*(am|pm)", None),
    ]

    for pattern, builder in patterns:
        match = re.search(pattern, text)
        if not match:
            continue

        if pattern.startswith(r"(\d{1,2}):(\d{2})"):
            hour12 = int(match.group(1))
            minute = int(match.group(2))
            explicit = match.group(3)
        elif pattern.endswith(r"(am|pm)"):
            hour12 = int(match.group(1))
            minute = 0
            explicit = match.group(2)
        else:
            hour12, minute = builder(match)
            explicit = None

        if hour12 == 0:
            hour12 = 12

        period = explicit or _explicit_period(text) or _default_period(hour12)
        is_night = any(re.search(rf"\b{word}\b", text) for word in NIGHT_WORDS)
        if hour12 == 12 and period == "pm" and is_night and not explicit:
            return 0, minute
        return _to_24h(hour12, period), minute

    return None


def parse_date(text: str, *, now: datetime) -> date:
    """Parse just the day from a phrase (no clock time required), e.g. for
    `check_slots`, which only needs a date plus a separate part_of_day."""
    date_part = _resolve_date(_normalise(text), now, bare_number_is_day=True)
    if date_part is None:
        raise TimeParseError(f"could not parse a date from: {text!r}")
    return date_part


def parse(text: str, *, now: datetime) -> datetime:
    """Parse a Hinglish/Hindi/English date-and-time phrase relative to `now`."""
    normalised = _normalise(text)

    date_part = _resolve_date(normalised, now)
    time_part = _resolve_time(normalised)
    if date_part is None or time_part is None:
        raise TimeParseError(f"could not parse a date and time from: {text!r}")

    hour, minute = time_part
    return datetime.combine(date_part, datetime.min.time(), tzinfo=now.tzinfo).replace(
        hour=hour, minute=minute
    )
