"""BUILD_PLAN 7.2's live test: create and delete a real event on the real
shared Calendar (Phase 0.4/7.1's service account), to catch anything a
`FakeCalendarClient` can't - auth actually working, the real API's response
shape matching what `GoogleCalendarClient` expects. Costs nothing (Calendar
API is free) but still @pytest.mark.live per CLAUDE.md rule 7: run only
when asked, with
    pytest -m live tests/integration/test_calendar_live.py
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.calendar_sync import GoogleCalendarClient
from app.config import get_settings


@pytest.mark.live
@pytest.mark.asyncio
async def test_create_and_delete_a_real_event():
    settings = get_settings()
    assert settings.google_service_account_json and settings.google_calendar_id, (
        "GOOGLE_SERVICE_ACCOUNT_JSON / GOOGLE_CALENDAR_ID not set in .env"
    )
    client = GoogleCalendarClient(
        service_account_file=settings.google_service_account_json,
        calendar_id=settings.google_calendar_id,
    )

    start = datetime.now().astimezone() + timedelta(days=30)
    end = start + timedelta(minutes=15)
    event_id = await client.create_event(
        summary="[test] Swagat AI calendar_sync live test - safe to ignore", start=start, end=end
    )

    try:
        busy = await client.list_busy(
            start=start - timedelta(minutes=1), end=end + timedelta(minutes=1)
        )
        assert any(b_start <= start and b_end >= end for b_start, b_end in busy)
    finally:
        await client.delete_event(event_id)  # clean up even if the assertion above fails
