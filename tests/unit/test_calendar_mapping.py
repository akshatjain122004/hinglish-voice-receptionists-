"""BUILD_PLAN 7.2: `app.calendar_sync.build_outbox_sender` maps an outbox row
to a create/update/delete call on a `CalendarClient`, and keeps
`Appointment.gcal_event_id` in sync - all offline, via `FakeCalendarClient`
(CLAUDE.md rule 6: never touch a real API in the default test suite)."""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlmodel import select

from app import booking, calendar_sync
from app.booking import IST
from app.db import Appointment, NotificationOutbox, get_session
from tests.fixtures.fake_calendar import FakeCalendarClient

NOW = datetime(2026, 11, 9, 10, 0, tzinfo=IST)  # Monday


def _calendar_rows() -> list[NotificationOutbox]:
    with get_session() as session:
        return session.exec(
            select(NotificationOutbox).where(NotificationOutbox.channel == "calendar")
        ).all()


def _appointment(appt_id: int) -> Appointment:
    with get_session() as session:
        return session.get(Appointment, appt_id)


@pytest.mark.asyncio
async def test_confirmation_creates_an_event_and_stores_its_id(db):
    appt = booking.book(
        "+919829012345", "Ravi", "cleaning", datetime(2026, 11, 10, 11, 0, tzinfo=IST), now=NOW
    )
    client = FakeCalendarClient()
    sender = calendar_sync.build_outbox_sender(client)

    row = _calendar_rows()[0]
    await sender(row)

    assert len(client.events) == 1
    [event_id] = client.events.keys()
    assert client.events[event_id].summary == "Ravi - cleaning"

    refreshed = _appointment(appt.id)
    assert refreshed.gcal_event_id == event_id


@pytest.mark.asyncio
async def test_rescheduled_updates_the_existing_event_in_place(db):
    appt = booking.book(
        "+919829012345", "Ravi", "cleaning", datetime(2026, 11, 10, 11, 0, tzinfo=IST), now=NOW
    )
    client = FakeCalendarClient()
    sender = calendar_sync.build_outbox_sender(client)
    await sender(_calendar_rows()[0])  # confirmation -> create
    original_event_id = _appointment(appt.id).gcal_event_id

    new_start = datetime(2026, 11, 10, 15, 0, tzinfo=IST)
    booking.reschedule(appt.id, new_start, now=NOW)
    await sender(_calendar_rows()[1])  # rescheduled -> update

    assert len(client.events) == 1  # updated in place, not a second event
    refreshed = _appointment(appt.id)
    assert refreshed.gcal_event_id == original_event_id
    assert client.events[original_event_id].start == new_start


@pytest.mark.asyncio
async def test_cancellation_deletes_the_event(db):
    appt = booking.book(
        "+919829012345", "Ravi", "cleaning", datetime(2026, 11, 10, 11, 0, tzinfo=IST), now=NOW
    )
    client = FakeCalendarClient()
    sender = calendar_sync.build_outbox_sender(client)
    await sender(_calendar_rows()[0])  # confirmation -> create
    event_id = _appointment(appt.id).gcal_event_id

    booking.cancel(appt.id)
    await sender(_calendar_rows()[1])  # cancellation -> delete

    assert client.events == {}
    assert client.deleted_ids == [event_id]


@pytest.mark.asyncio
async def test_reschedule_recreates_when_the_calendar_event_was_deleted_by_hand(db):
    """Phase 7 decision 1: a hand-deleted Calendar event never cancels the
    booking. The sync layer notices on the next write and recreates."""
    appt = booking.book(
        "+919829012345", "Ravi", "cleaning", datetime(2026, 11, 10, 11, 0, tzinfo=IST), now=NOW
    )
    client = FakeCalendarClient()
    sender = calendar_sync.build_outbox_sender(client)
    await sender(_calendar_rows()[0])  # confirmation -> create
    stale_event_id = _appointment(appt.id).gcal_event_id
    client.missing_ids.add(stale_event_id)  # simulate the doctor deleting it by hand

    new_start = datetime(2026, 11, 10, 15, 0, tzinfo=IST)
    booking.reschedule(appt.id, new_start, now=NOW)
    await sender(_calendar_rows()[1])  # rescheduled -> update fails -> recreate

    refreshed = _appointment(appt.id)
    assert refreshed.gcal_event_id is not None
    assert refreshed.gcal_event_id != stale_event_id
    assert refreshed.gcal_event_id in client.events


@pytest.mark.asyncio
async def test_sender_ignores_a_kind_with_no_calendar_action(db):
    """ "reminder" rows never land on the calendar channel in the first
    place, but the sender is defensive about an unknown kind anyway."""
    client = FakeCalendarClient()
    sender = calendar_sync.build_outbox_sender(client)
    row = NotificationOutbox(kind="reminder", channel="calendar", appointment_id=1)

    await sender(row)  # must not raise

    assert client.events == {}
