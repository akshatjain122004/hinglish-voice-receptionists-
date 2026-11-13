"""Appointment reminders (BUILD_PLAN 6.5).

Poll-based by design, not one in-memory job per appointment: a scheduler
(e.g. APScheduler, every minute — see `app.server`) calls
`enqueue_due_reminders` on a fixed cadence, and `reminder_sent_at` on the
`Appointment` row itself is what prevents a double-send — not anything the
scheduler or this process has to remember, so a restart loses nothing.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlmodel import Session, select

from app import outbox
from app.booking import IST, notification_payload
from app.db import Appointment

REMINDER_WINDOW = timedelta(hours=3)


def find_appointments_needing_reminder(
    session: Session, *, now: datetime, window: timedelta = REMINDER_WINDOW
) -> list[Appointment]:
    return session.exec(
        select(Appointment).where(
            Appointment.status == "confirmed",
            Appointment.reminder_sent_at.is_(None),
            Appointment.start >= now,
            Appointment.start <= now + window,
        )
    ).all()


def enqueue_due_reminders(session: Session, *, now: datetime | None = None) -> int:
    """Enqueue one `reminder` outbox row for every appointment starting
    within `REMINDER_WINDOW` that hasn't had one yet, and stamp
    `reminder_sent_at` in the same transaction so the next call (even from a
    different process) never enqueues it again. Returns how many were
    enqueued."""
    now = now or datetime.now(IST)
    due = find_appointments_needing_reminder(session, now=now)
    for appt in due:
        outbox.enqueue(
            session,
            kind="reminder",
            appointment_id=appt.id,
            payload=notification_payload(appt),
        )
        appt.reminder_sent_at = now
        session.add(appt)
    session.commit()
    return len(due)
