"""BUILD_PLAN 7.3: `BusyTimeCache.refresh` populates `busy_ranges()` from a
`CalendarClient`, and a failed refresh keeps serving the last good snapshot
instead of raising (Phase 7 decision 2) - all offline via
`FakeCalendarClient` (CLAUDE.md rule 6)."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.calendar_busy_cache import BusyTimeCache
from tests.fixtures.fake_calendar import FakeCalendarClient

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 11, 9, 10, 0, tzinfo=IST)


@pytest.mark.asyncio
async def test_refresh_populates_busy_ranges_and_clears_staleness():
    client = FakeCalendarClient()
    block = (datetime(2026, 11, 10, 17, 0, tzinfo=IST), datetime(2026, 11, 10, 18, 0, tzinfo=IST))
    client.busy_ranges = [block]
    cache = BusyTimeCache()

    await cache.refresh(client, now=NOW)

    assert cache.busy_ranges() == [block]
    assert cache.last_refreshed_at == NOW
    assert cache.stale is False


@pytest.mark.asyncio
async def test_a_never_refreshed_cache_is_not_considered_stale():
    """An empty cache right after a restart is the normal fail-open state,
    not an error - `stale` only turns true after an actual failed attempt."""
    cache = BusyTimeCache()

    assert cache.busy_ranges() == []
    assert cache.stale is False


@pytest.mark.asyncio
async def test_a_failed_refresh_keeps_serving_the_last_good_snapshot():
    client = FakeCalendarClient()
    block = (datetime(2026, 11, 10, 17, 0, tzinfo=IST), datetime(2026, 11, 10, 18, 0, tzinfo=IST))
    client.busy_ranges = [block]
    cache = BusyTimeCache()
    await cache.refresh(client, now=NOW)

    class _FailingClient:
        async def list_busy(self, *, start, end):
            raise RuntimeError("Calendar API 500")

    await cache.refresh(_FailingClient(), now=NOW)

    assert cache.busy_ranges() == [block]  # unchanged - last good snapshot
    assert cache.stale is True
    assert "500" in cache.last_error


@pytest.mark.asyncio
async def test_a_later_successful_refresh_clears_staleness():
    class _FailingClient:
        async def list_busy(self, *, start, end):
            raise RuntimeError("Calendar API 500")

    cache = BusyTimeCache()
    await cache.refresh(_FailingClient(), now=NOW)
    assert cache.stale is True

    client = FakeCalendarClient()
    await cache.refresh(client, now=NOW)

    assert cache.stale is False
    assert cache.busy_ranges() == []
