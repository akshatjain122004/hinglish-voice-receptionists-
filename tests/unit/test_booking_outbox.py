"""book()/cancel()/reschedule() must enqueue their notification in the same
transaction as the appointment change (BUILD_PLAN 6.0b) — never call out to
WhatsApp directly, and never skip the outbox, or CLAUDE.md rule 4 ("a
WhatsApp failure never breaks a booking") has nothing to stand on."""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlmodel import select

from app import booking
from app.booking import IST
from app.db import NotificationOutbox, get_session

NOW = datetime(2026, 11, 9, 10, 0, tzinfo=IST)  # Monday


def _dt(hour: int, minute: int = 0, day: int = 10) -> datetime:
    return datetime(2026, 11, day, hour, minute, tzinfo=IST)


def _outbox_rows() -> list[NotificationOutbox]:
    with get_session() as session:
        return session.exec(select(NotificationOutbox)).all()


def _by_channel(rows: list[NotificationOutbox], channel: str) -> list[NotificationOutbox]:
    return [r for r in rows if r.channel == channel]


def test_book_enqueues_exactly_one_pending_confirmation_per_channel(db):
    appt = booking.book("+919829012345", "Ravi", "cleaning", _dt(11, 0), now=NOW)

    rows = _outbox_rows()
    assert len(rows) == 2  # one WhatsApp row, one Calendar row (Phase 7)
    whatsapp_row = _by_channel(rows, "whatsapp")[0]
    calendar_row = _by_channel(rows, "calendar")[0]
    for row in (whatsapp_row, calendar_row):
        assert row.kind == "confirmation"
        assert row.appointment_id == appt.id
        assert row.status == "pending"
        assert row.payload["patient_name"] == "Ravi"
        assert row.payload["service"] == "cleaning"


def test_double_booking_enqueues_nothing_extra(db):
    start = _dt(17, 30)
    booking.book("+919829012345", "Ravi", "cleaning", start, now=NOW)
    with pytest.raises(booking.SlotTakenError):
        booking.book("+919800000000", "Sita", "cleaning", start, now=NOW)

    rows = _outbox_rows()
    assert len(rows) == 2  # only the first, successful booking (one row/channel)


def test_cancel_enqueues_a_cancellation_per_channel(db):
    appt = booking.book("+919829012345", "Ravi", "cleaning", _dt(11, 0), now=NOW)
    booking.cancel(appt.id)

    rows = _outbox_rows()
    assert [r.kind for r in _by_channel(rows, "whatsapp")] == ["confirmation", "cancellation"]
    assert [r.kind for r in _by_channel(rows, "calendar")] == ["confirmation", "cancellation"]
    assert _by_channel(rows, "calendar")[1].appointment_id == appt.id


def test_reschedule_enqueues_a_rescheduled_notification_per_channel(db):
    appt = booking.book("+919829012345", "Ravi", "cleaning", _dt(11, 0), now=NOW)
    new_start = _dt(12, 0)
    booking.reschedule(appt.id, new_start, now=NOW)

    rows = _outbox_rows()
    assert [r.kind for r in _by_channel(rows, "whatsapp")] == ["confirmation", "rescheduled"]
    assert [r.kind for r in _by_channel(rows, "calendar")] == ["confirmation", "rescheduled"]
    assert _by_channel(rows, "whatsapp")[1].payload["service"] == "cleaning"
