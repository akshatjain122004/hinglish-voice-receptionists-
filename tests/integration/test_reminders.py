"""BUILD_PLAN 6.5: a periodic job finds appointments starting within 3h
that have no `reminder_sent_at`, and enqueues exactly one reminder each.

`reminder_sent_at` is stamped at *enqueue* time, not once the WhatsApp send
actually succeeds — the job's only promise is "queue it once"; whether that
queued notification is later sent, retried or marked failed is the
outbox's concern (app/outbox.py, already covered by its own tests), the
same split booking.py already uses for confirmations/cancellations."""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlmodel import select

from app import booking, reminders
from app.booking import IST
from app.db import NotificationOutbox, get_session

NOW = datetime(2026, 11, 9, 10, 0, tzinfo=IST)  # Monday


def _dt(hour: int, minute: int = 0, day: int = 9) -> datetime:
    return datetime(2026, 11, day, hour, minute, tzinfo=IST)


def _outbox_rows() -> list[NotificationOutbox]:
    with get_session() as session:
        return session.exec(select(NotificationOutbox)).all()


def test_enqueues_a_reminder_for_an_appointment_starting_within_3h(db):
    appt = booking.book("+919829012345", "Ravi", "cleaning", _dt(12, 30), now=NOW)  # 2.5h away

    with get_session() as session:
        count = reminders.enqueue_due_reminders(session, now=NOW)

    assert count == 1
    rows = [r for r in _outbox_rows() if r.kind == "reminder"]
    assert len(rows) == 1
    assert rows[0].appointment_id == appt.id


def test_ignores_an_appointment_more_than_3h_away(db):
    booking.book("+919829012345", "Ravi", "cleaning", _dt(14, 0), now=NOW)  # 4h away

    with get_session() as session:
        count = reminders.enqueue_due_reminders(session, now=NOW)

    assert count == 0
    assert [r for r in _outbox_rows() if r.kind == "reminder"] == []


def test_never_enqueues_the_same_reminder_twice(db):
    booking.book("+919829012345", "Ravi", "cleaning", _dt(12, 30), now=NOW)

    with get_session() as session:
        first = reminders.enqueue_due_reminders(session, now=NOW)
    with get_session() as session:
        second = reminders.enqueue_due_reminders(session, now=NOW + timedelta(minutes=1))

    assert first == 1
    assert second == 0
    assert len([r for r in _outbox_rows() if r.kind == "reminder"]) == 1


def test_survives_a_simulated_restart(db):
    """A fresh `enqueue_due_reminders` call (new process, new session) must
    still see `reminder_sent_at` from the previous call and not double-send —
    the whole point of stamping it in the DB rather than an in-memory set."""
    appt = booking.book("+919829012345", "Ravi", "cleaning", _dt(12, 30), now=NOW)
    with get_session() as session:
        reminders.enqueue_due_reminders(session, now=NOW)

    # Simulates a restart: a brand new session, same on-disk data.
    with get_session() as session:
        second_process_count = reminders.enqueue_due_reminders(
            session, now=NOW + timedelta(seconds=30)
        )

    assert second_process_count == 0
    with get_session() as session:
        saved = session.get(type(appt), appt.id)
        assert saved.reminder_sent_at is not None


def test_only_considers_confirmed_appointments(db):
    appt = booking.book("+919829012345", "Ravi", "cleaning", _dt(12, 30), now=NOW)
    booking.cancel(appt.id)

    with get_session() as session:
        count = reminders.enqueue_due_reminders(session, now=NOW)

    assert count == 0
