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


def test_book_enqueues_exactly_one_pending_confirmation(db):
    appt = booking.book("+919829012345", "Ravi", "cleaning", _dt(11, 0), now=NOW)

    rows = _outbox_rows()
    assert len(rows) == 1
    assert rows[0].kind == "confirmation"
    assert rows[0].appointment_id == appt.id
    assert rows[0].status == "pending"
    assert rows[0].payload["patient_name"] == "Ravi"
    assert rows[0].payload["service"] == "cleaning"


def test_double_booking_enqueues_nothing_extra(db):
    start = _dt(17, 30)
    booking.book("+919829012345", "Ravi", "cleaning", start, now=NOW)
    with pytest.raises(booking.SlotTakenError):
        booking.book("+919800000000", "Sita", "cleaning", start, now=NOW)

    rows = _outbox_rows()
    assert len(rows) == 1  # only the first, successful booking


def test_cancel_enqueues_a_cancellation(db):
    appt = booking.book("+919829012345", "Ravi", "cleaning", _dt(11, 0), now=NOW)
    booking.cancel(appt.id)

    rows = _outbox_rows()
    assert [r.kind for r in rows] == ["confirmation", "cancellation"]
    assert rows[1].appointment_id == appt.id


def test_reschedule_enqueues_a_rescheduled_notification(db):
    appt = booking.book("+919829012345", "Ravi", "cleaning", _dt(11, 0), now=NOW)
    new_start = _dt(12, 0)
    booking.reschedule(appt.id, new_start, now=NOW)

    rows = _outbox_rows()
    assert [r.kind for r in rows] == ["confirmation", "rescheduled"]
    assert rows[1].payload["service"] == "cleaning"
