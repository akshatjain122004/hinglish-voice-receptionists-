"""BUILD_PLAN 7.3: `get_free_slots()` and `book()` respect a manual Calendar
block ("Leave") - both read `app.calendar_busy_cache.busy_time_cache`
directly, set here the way a real background refresh would populate it, no
live API call anywhere in this file (CLAUDE.md rule 6)."""

from __future__ import annotations

from datetime import datetime, time

import pytest

from app import booking
from app.booking import IST
from app.calendar_busy_cache import busy_time_cache

NOW = datetime(2026, 11, 9, 10, 0, tzinfo=IST)  # Monday


@pytest.fixture(autouse=True)
def _reset_busy_cache():
    """The cache is a process-wide singleton (app/calendar_busy_cache.py) -
    every test here must start from empty so one test's manual block can't
    leak into the next."""
    busy_time_cache._ranges = []
    busy_time_cache.last_error = None
    yield
    busy_time_cache._ranges = []
    busy_time_cache.last_error = None


def test_a_manual_block_removes_its_slots(db):
    day = datetime(2026, 11, 10, tzinfo=IST).date()
    busy_time_cache._ranges = [
        (
            datetime.combine(day, time(17, 0), tzinfo=IST),
            datetime.combine(day, time(18, 0), tzinfo=IST),
        )
    ]

    slots = booking.get_free_slots(day, "cleaning")

    blocked_times = {s.time() for s in slots if time(17, 0) <= s.time() < time(18, 0)}
    assert blocked_times == set()
    assert any(s.time() < time(17, 0) for s in slots)  # slots outside the block are untouched


def test_book_refuses_a_slot_inside_a_manual_block(db):
    busy_time_cache._ranges = [
        (datetime(2026, 11, 10, 17, 0, tzinfo=IST), datetime(2026, 11, 10, 18, 0, tzinfo=IST))
    ]

    with pytest.raises(booking.SlotTakenError, match="blocked"):
        booking.book(
            "+919829012345", "Ravi", "cleaning", datetime(2026, 11, 10, 17, 0, tzinfo=IST), now=NOW
        )


def test_book_still_works_outside_the_blocked_window(db):
    busy_time_cache._ranges = [
        (datetime(2026, 11, 10, 17, 0, tzinfo=IST), datetime(2026, 11, 10, 18, 0, tzinfo=IST))
    ]

    appt = booking.book(
        "+919829012345", "Ravi", "cleaning", datetime(2026, 11, 10, 11, 0, tzinfo=IST), now=NOW
    )

    assert appt.status == "confirmed"


def test_reschedule_refuses_a_slot_inside_a_manual_block(db):
    appt = booking.book(
        "+919829012345", "Ravi", "cleaning", datetime(2026, 11, 10, 11, 0, tzinfo=IST), now=NOW
    )
    busy_time_cache._ranges = [
        (datetime(2026, 11, 10, 17, 0, tzinfo=IST), datetime(2026, 11, 10, 18, 0, tzinfo=IST))
    ]

    with pytest.raises(booking.SlotTakenError, match="blocked"):
        booking.reschedule(appt.id, datetime(2026, 11, 10, 17, 0, tzinfo=IST), now=NOW)
