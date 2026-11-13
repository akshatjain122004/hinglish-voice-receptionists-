"""BUILD_PLAN 7.2 / CLAUDE.md rule 4: a Calendar API failure never blocks or
unwinds a booking - it only leaves the "calendar" outbox row retrying, the
same way a WhatsApp outage leaves a "whatsapp" row retrying."""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlmodel import select

from app import booking, calendar_sync, outbox
from app.booking import IST
from app.db import Appointment, NotificationOutbox, get_session

NOW = datetime(2026, 11, 9, 10, 0, tzinfo=IST)  # Monday


class _AlwaysFailsCalendarClient:
    async def create_event(self, *, summary, start, end):
        raise RuntimeError("Calendar API 500")

    async def update_event(self, event_id, *, summary, start, end):
        raise RuntimeError("Calendar API 500")

    async def delete_event(self, event_id):
        raise RuntimeError("Calendar API 500")


@pytest.mark.asyncio
async def test_calendar_outage_does_not_block_or_undo_the_booking(db):
    appt = booking.book(
        "+919829012345", "Ravi", "cleaning", datetime(2026, 11, 10, 11, 0, tzinfo=IST), now=NOW
    )

    sender = calendar_sync.build_outbox_sender(_AlwaysFailsCalendarClient())
    with get_session() as session:
        await outbox.send_pending(session, sender=sender, channel="calendar")

    with get_session() as session:
        refreshed = session.get(Appointment, appt.id)
        assert refreshed.status == "confirmed"  # the booking itself is untouched
        assert refreshed.gcal_event_id is None  # the sync just never landed

        row = session.exec(
            select(NotificationOutbox).where(NotificationOutbox.channel == "calendar")
        ).first()
        assert row.status == "pending"  # queued for retry, not failed yet
        assert row.attempts == 1
        assert "500" in row.last_error


@pytest.mark.asyncio
async def test_calendar_outage_eventually_marks_the_row_failed_and_stops_retrying(db):
    booking.book(
        "+919829012345", "Ravi", "cleaning", datetime(2026, 11, 10, 11, 0, tzinfo=IST), now=NOW
    )
    sender = calendar_sync.build_outbox_sender(_AlwaysFailsCalendarClient())

    for _ in range(outbox.MAX_ATTEMPTS):
        with get_session() as session:
            await outbox.send_pending(session, sender=sender, channel="calendar")

    with get_session() as session:
        row = session.exec(
            select(NotificationOutbox).where(NotificationOutbox.channel == "calendar")
        ).first()
        assert row.status == "failed"
        assert row.attempts == outbox.MAX_ATTEMPTS
