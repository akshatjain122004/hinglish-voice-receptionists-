"""A booking made on a call reaches Google Calendar within seconds, not only
when `app.server`'s 60s tick next runs - and not at all when only the voice
bot is running (found 2026-12-15: a browser-call booking sat in the outbox
with 0 attempts because nothing in `scripts/run_voice_bot.py`'s process
flushed the "calendar" channel).

`GoogleCalendarClient` is monkeypatched out in every test here, so this file
never makes a real Calendar call (CLAUDE.md rule 6)."""

from __future__ import annotations

import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from sqlmodel import select

from app import booking, calendar_sync
from app.db import NotificationOutbox, get_session
from app.voice_bot import schedule_calendar_sync, should_sync_calendar_now
from tests.fixtures.fake_calendar import FakeCalendarClient

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 11, 9, 10, 0, tzinfo=IST)
SLOT = datetime(2026, 11, 10, 11, 0, tzinfo=IST)


class SlowFakeCalendarClient(FakeCalendarClient):
    """Yields to the event loop inside `create_event`, like the real client's
    `asyncio.to_thread` call does - so two overlapping flushes can actually
    interleave in a test."""

    async def create_event(self, *, summary: str, start: datetime, end: datetime) -> str:
        await asyncio.sleep(0.01)
        return await super().create_event(summary=summary, start=start, end=end)


def _configure_fake_calendar(monkeypatch, fake_client: FakeCalendarClient) -> None:
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_JSON", "fake-path.json")
    monkeypatch.setenv("GOOGLE_CALENDAR_ID", "fake-calendar-id")
    monkeypatch.setattr(calendar_sync, "GoogleCalendarClient", lambda **_kwargs: fake_client)


def _calendar_row_status() -> str:
    with get_session() as session:
        row = session.exec(
            select(NotificationOutbox).where(NotificationOutbox.channel == "calendar")
        ).first()
        return row.status


@pytest.mark.parametrize(
    "name,result,expected",
    [
        ("book_appointment", {"ok": True, "appointment": {}}, True),
        ("cancel_appointment", {"ok": True}, True),
        ("reschedule_appointment", {"ok": True, "appointment": {}}, True),
        ("book_appointment", {"ok": False, "error": "slot taken"}, False),
        ("check_slots", {"ok": True, "slots": []}, False),
        ("answer_faq", {"ok": True, "answer": "..."}, False),
        ("transfer_to_human", {"ok": True}, False),
    ],
)
def test_should_sync_calendar_now(name, result, expected):
    assert should_sync_calendar_now(name, result) is expected


@pytest.mark.asyncio
async def test_flush_calendar_outbox_skips_when_unconfigured(monkeypatch, db):
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_JSON", "")
    monkeypatch.setenv("GOOGLE_CALENDAR_ID", "")
    booking.book("+919829012345", "Ravi", "cleaning", SLOT, now=NOW)

    await calendar_sync.flush_calendar_outbox()  # must not raise

    assert _calendar_row_status() == "pending"


@pytest.mark.asyncio
async def test_overlapping_flushes_create_the_event_only_once(monkeypatch, db):
    fake_client = SlowFakeCalendarClient()
    _configure_fake_calendar(monkeypatch, fake_client)
    booking.book("+919829012345", "Ravi", "cleaning", SLOT, now=NOW)

    await asyncio.gather(
        calendar_sync.flush_calendar_outbox(), calendar_sync.flush_calendar_outbox()
    )

    assert len(fake_client.events) == 1
    assert _calendar_row_status() == "sent"


@pytest.mark.asyncio
async def test_a_booking_tool_call_syncs_the_calendar_in_the_background(monkeypatch, db):
    fake_client = FakeCalendarClient()
    _configure_fake_calendar(monkeypatch, fake_client)
    booking.book("+919829012345", "Ravi", "cleaning", SLOT, now=NOW)
    tasks: set[asyncio.Task] = set()

    task = schedule_calendar_sync("book_appointment", {"ok": True}, tasks=tasks)
    assert task is not None
    await task

    assert len(fake_client.events) == 1
    assert _calendar_row_status() == "sent"
    assert tasks == set()  # finished tasks drop their own reference


@pytest.mark.asyncio
async def test_a_non_booking_tool_call_schedules_nothing(monkeypatch, db):
    tasks: set[asyncio.Task] = set()

    assert schedule_calendar_sync("check_slots", {"ok": True}, tasks=tasks) is None
    assert tasks == set()


@pytest.mark.asyncio
async def test_a_failing_background_sync_is_logged_not_raised(monkeypatch, db):
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_JSON", "fake-path.json")
    monkeypatch.setenv("GOOGLE_CALENDAR_ID", "fake-calendar-id")

    def _broken_client(**_kwargs):
        raise FileNotFoundError("fake-path.json")

    monkeypatch.setattr(calendar_sync, "GoogleCalendarClient", _broken_client)
    booking.book("+919829012345", "Ravi", "cleaning", SLOT, now=NOW)

    task = schedule_calendar_sync("book_appointment", {"ok": True}, tasks=set())
    await task  # must not raise - the booking itself is already saved (rule 4)

    assert _calendar_row_status() == "pending"  # left for the server tick to retry
