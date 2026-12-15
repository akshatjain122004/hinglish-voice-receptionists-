from datetime import date, datetime

import pytest

from app.booking import IST
from app.timeparse import TimeParseError, parse, parse_date

NOW = datetime(2026, 11, 9, 10, 0, tzinfo=IST)  # Monday


@pytest.mark.parametrize(
    "text,expected",
    [
        # --- from the build plan ---
        ("kal shaam saade paanch", datetime(2026, 11, 10, 17, 30, tzinfo=IST)),
        ("parso subah 10 baje", datetime(2026, 11, 11, 10, 0, tzinfo=IST)),
        ("aaj paune chhe", datetime(2026, 11, 9, 17, 45, tzinfo=IST)),
        ("Friday 4 pm", datetime(2026, 11, 13, 16, 0, tzinfo=IST)),
        # --- relative days, English ---
        ("today 10am", datetime(2026, 11, 9, 10, 0, tzinfo=IST)),
        ("tomorrow 5:30 pm", datetime(2026, 11, 10, 17, 30, tzinfo=IST)),
        ("day after tomorrow quarter to six", datetime(2026, 11, 11, 17, 45, tzinfo=IST)),
        ("today half past five", datetime(2026, 11, 9, 17, 30, tzinfo=IST)),
        ("tomorrow quarter past five", datetime(2026, 11, 10, 17, 15, tzinfo=IST)),
        # --- relative days, Hinglish ---
        ("aaj subah sava das", datetime(2026, 11, 9, 10, 15, tzinfo=IST)),
        ("kal dopahar 2 baje", datetime(2026, 11, 10, 14, 0, tzinfo=IST)),
        ("kal raat 9 baje", datetime(2026, 11, 10, 21, 0, tzinfo=IST)),
        ("parso shaam paune saat", datetime(2026, 11, 11, 18, 45, tzinfo=IST)),
        ("aaj 11 baje", datetime(2026, 11, 9, 11, 0, tzinfo=IST)),
        ("kal 3 baje", datetime(2026, 11, 10, 15, 0, tzinfo=IST)),
        ("parso 12 baje", datetime(2026, 11, 11, 12, 0, tzinfo=IST)),
        ("aaj raat 12 baje", datetime(2026, 11, 9, 0, 0, tzinfo=IST)),
        ("kal subah saade nau", datetime(2026, 11, 10, 9, 30, tzinfo=IST)),
        ("parso 6:15 pm", datetime(2026, 11, 11, 18, 15, tzinfo=IST)),
        ("aaj 9:45 am", datetime(2026, 11, 9, 9, 45, tzinfo=IST)),
        # --- English weekday names ---
        ("Tuesday 9 am", datetime(2026, 11, 10, 9, 0, tzinfo=IST)),
        ("Wednesday 5 pm", datetime(2026, 11, 11, 17, 0, tzinfo=IST)),
        ("Thursday sava paanch", datetime(2026, 11, 12, 17, 15, tzinfo=IST)),
        ("Saturday 10:30", datetime(2026, 11, 14, 10, 30, tzinfo=IST)),
        ("Sunday subah 8 baje", datetime(2026, 11, 15, 8, 0, tzinfo=IST)),
        ("Monday 11 am", datetime(2026, 11, 9, 11, 0, tzinfo=IST)),
        # --- Hindi (romanised) weekday names ---
        ("somvaar 4 pm", datetime(2026, 11, 9, 16, 0, tzinfo=IST)),
        ("mangalvar subah 10 baje", datetime(2026, 11, 10, 10, 0, tzinfo=IST)),
        ("budhwar shaam 6 baje", datetime(2026, 11, 11, 18, 0, tzinfo=IST)),
        ("guruvar raat saade aath", datetime(2026, 11, 12, 20, 30, tzinfo=IST)),
        ("shukravar sava gyarah", datetime(2026, 11, 13, 11, 15, tzinfo=IST)),
        ("shanivar dopahar paune teen", datetime(2026, 11, 14, 14, 45, tzinfo=IST)),
        ("raviwar 7 pm", datetime(2026, 11, 15, 19, 0, tzinfo=IST)),
        ("itwar subah sava nau", datetime(2026, 11, 15, 9, 15, tzinfo=IST)),
    ],
)
def test_parse(text, expected):
    assert parse(text, now=NOW) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "hello there",
        "kal cleaning chahiye",
    ],
)
def test_parse_raises_when_no_time_found(text):
    with pytest.raises(TimeParseError):
        parse(text, now=NOW)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("aaj", date(2026, 11, 9)),
        ("kal", date(2026, 11, 10)),
        ("parso", date(2026, 11, 11)),
        ("today", date(2026, 11, 9)),
        ("tomorrow", date(2026, 11, 10)),
        ("Friday", date(2026, 11, 13)),
        ("kal shaam", date(2026, 11, 10)),
    ],
)
def test_parse_date(text, expected):
    assert parse_date(text, now=NOW) == expected


def test_parse_date_raises_when_no_date_found():
    with pytest.raises(TimeParseError):
        parse_date("saade paanch baje", now=NOW)


# --- 2026-12-15 voice-call bug: calendar dates and Devanagari never parsed ---
# Saarika's codemix STT writes Hindi words in Devanagari ("17 दिसंबर", "कल"),
# and nothing parsed a day-plus-month date in any language ("17 December"),
# so check_slots failed and the bot fell back to "staff se confirm karke".


@pytest.mark.parametrize(
    "text,expected",
    [
        # --- day + month, English ---
        ("17 December", date(2026, 12, 17)),
        ("December 17", date(2026, 12, 17)),
        ("17 dec", date(2026, 12, 17)),
        ("17th December", date(2026, 12, 17)),
        ("on 1st January", date(2027, 1, 1)),
        ("9 November", date(2026, 11, 9)),  # today
        ("5 November", date(2027, 11, 5)),  # already passed this year -> next year
        # --- day + month, Hinglish (romanised Hindi month) ---
        ("17 disambar", date(2026, 12, 17)),
        # --- day + month, Hindi (Devanagari, as the STT writes it) ---
        ("17 दिसंबर", date(2026, 12, 17)),
        ("17 दिसम्बर", date(2026, 12, 17)),
        ("१७ दिसंबर", date(2026, 12, 17)),
        ("17 दिसंबर।", date(2026, 12, 17)),
        ("3 फ़रवरी", date(2027, 2, 3)),
        # --- relative days and weekdays, Devanagari ---
        ("आज", date(2026, 11, 9)),
        ("कल", date(2026, 11, 10)),
        ("परसों", date(2026, 11, 11)),
        ("शुक्रवार", date(2026, 11, 13)),
        ("कल शाम", date(2026, 11, 10)),
    ],
)
def test_parse_date_calendar_dates_and_devanagari(text, expected):
    assert parse_date(text, now=NOW) == expected


@pytest.mark.parametrize("text", ["31 February", "30 फरवरी", "December", "दिसंबर"])
def test_parse_date_rejects_impossible_or_dayless_dates(text):
    with pytest.raises(TimeParseError):
        parse_date(text, now=NOW)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("17 December 4 pm", datetime(2026, 12, 17, 16, 0, tzinfo=IST)),
        ("17 दिसंबर शाम 5 बजे", datetime(2026, 12, 17, 17, 0, tzinfo=IST)),
        ("कल शाम साढ़े पांच बजे", datetime(2026, 11, 10, 17, 30, tzinfo=IST)),
        ("कल शाम साढ़े पाँच", datetime(2026, 11, 10, 17, 30, tzinfo=IST)),
        ("परसों सुबह 10 बजे", datetime(2026, 11, 11, 10, 0, tzinfo=IST)),
        ("शुक्रवार दोपहर 2 बजे", datetime(2026, 11, 13, 14, 0, tzinfo=IST)),
        ("आज पौने छह", datetime(2026, 11, 9, 17, 45, tzinfo=IST)),
    ],
)
def test_parse_calendar_dates_and_devanagari(text, expected):
    assert parse(text, now=NOW) == expected


# --- a day with no month means this month (next month once it's passed) ---


@pytest.mark.parametrize(
    "text,expected",
    [
        ("17 tarikh", date(2026, 11, 17)),
        ("17 tareekh", date(2026, 11, 17)),
        ("tarikh 17", date(2026, 11, 17)),
        ("17 तारीख", date(2026, 11, 17)),
        ("17 तारीख़", date(2026, 11, 17)),
        ("१७ तारीख", date(2026, 11, 17)),
        ("17th", date(2026, 11, 17)),
        ("on the 17th", date(2026, 11, 17)),
        ("17 date", date(2026, 11, 17)),
        ("17", date(2026, 11, 17)),  # the whole date argument is just a day
        ("17 ko", date(2026, 11, 17)),
        ("17 को", date(2026, 11, 17)),
        ("9 tarikh", date(2026, 11, 9)),  # today
        ("5 tarikh", date(2026, 12, 5)),  # already passed this month -> next month
        ("31 tarikh", date(2026, 12, 31)),  # November has no 31st -> next month's
        ("17th December", date(2026, 12, 17)),  # a month, when given, still wins
    ],
)
def test_parse_date_day_without_month(text, expected):
    assert parse_date(text, now=NOW) == expected


@pytest.mark.parametrize("text", ["32 tarikh", "0 tarikh", "5 baje", "5 pm"])
def test_parse_date_rejects_non_days(text):
    with pytest.raises(TimeParseError):
        parse_date(text, now=NOW)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("17 tarikh shaam 5 baje", datetime(2026, 11, 17, 17, 0, tzinfo=IST)),
        ("17 तारीख शाम साढ़े पांच बजे", datetime(2026, 11, 17, 17, 30, tzinfo=IST)),
        ("17th 4 pm", datetime(2026, 11, 17, 16, 0, tzinfo=IST)),
    ],
)
def test_parse_day_without_month(text, expected):
    assert parse(text, now=NOW) == expected


@pytest.mark.parametrize("text", ["5 baje", "saade paanch", "17 shaam 5 baje"])
def test_parse_bare_numbers_are_never_a_day(text):
    """In a date-and-time phrase a bare number is a clock time; only a
    marker (tarikh/तारीख/date, or an ordinal like 17th) makes it a day."""
    with pytest.raises(TimeParseError):
        parse(text, now=NOW)
