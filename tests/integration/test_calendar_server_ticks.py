"""BUILD_PLAN 7.2/7.3: `app.server`'s calendar tick functions skip cleanly
when Google Calendar isn't configured, and - when it is - drive the real
chain (outbox flush / busy-cache refresh) through an injected
`FakeCalendarClient`. `GoogleCalendarClient` itself is monkeypatched out in
every "configured" test here, so this file never risks a real network call
to this machine's actual, working service account (CLAUDE.md rule 6) even
though the real `.env` has one configured."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from sqlmodel import select

from app import booking, calendar_sync, server
from app.calendar_busy_cache import busy_time_cache
from app.db import Appointment, NotificationOutbox, get_session
from tests.fixtures.fake_calendar import FakeCalendarClient

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 11, 9, 10, 0, tzinfo=IST)


@pytest.fixture(autouse=True)
def _reset_busy_cache():
    busy_time_cache._ranges = []
    busy_time_cache.last_error = None
    yield
    busy_time_cache._ranges = []
    busy_time_cache.last_error = None


def _configure_fake_calendar(monkeypatch, fake_client: FakeCalendarClient) -> None:
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_JSON", "fake-path.json")
    monkeypatch.setenv("GOOGLE_CALENDAR_ID", "fake-calendar-id")
    monkeypatch.setattr(calendar_sync, "GoogleCalendarClient", lambda **_kwargs: fake_client)


@pytest.mark.asyncio
async def test_calendar_ticks_skip_cleanly_when_unconfigured(monkeypatch, db):
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_JSON", "")
    monkeypatch.setenv("GOOGLE_CALENDAR_ID", "")

    await server.run_calendar_outbox_tick()  # must not raise
    await server.run_calendar_busy_refresh_tick(now=NOW)  # must not raise

    assert busy_time_cache.busy_ranges() == []
    assert busy_time_cache.last_refreshed_at is None


@pytest.mark.asyncio
async def test_calendar_outbox_tick_flushes_the_calendar_channel(monkeypatch, db):
    fake_client = FakeCalendarClient()
    _configure_fake_calendar(monkeypatch, fake_client)

    appt = booking.book(
        "+919829012345", "Ravi", "cleaning", datetime(2026, 11, 10, 11, 0, tzinfo=IST), now=NOW
    )

    await server.run_calendar_outbox_tick()

    assert len(fake_client.events) == 1
    with get_session() as session:
        refreshed = session.get(Appointment, appt.id)
        assert refreshed.gcal_event_id is not None
        row = session.exec(
            select(NotificationOutbox).where(NotificationOutbox.channel == "calendar")
        ).first()
        assert row.status == "sent"


@pytest.mark.asyncio
async def test_calendar_busy_refresh_tick_populates_the_cache(monkeypatch, db):
    fake_client = FakeCalendarClient()
    block = (datetime(2026, 11, 10, 17, 0, tzinfo=IST), datetime(2026, 11, 10, 18, 0, tzinfo=IST))
    fake_client.busy_ranges = [block]
    _configure_fake_calendar(monkeypatch, fake_client)

    await server.run_calendar_busy_refresh_tick(now=NOW)

    assert busy_time_cache.busy_ranges() == [block]
    assert busy_time_cache.last_refreshed_at == NOW
    assert busy_time_cache.stale is False
