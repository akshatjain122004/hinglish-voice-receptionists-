"""The notification outbox (BUILD_PLAN 6.0b) is the mechanism behind
CLAUDE.md rule 4: a side effect is written in the *same transaction* as the
appointment change it describes, so it can't be promised for a booking that
never committed, and a send failure can never undo a booking that did.

`send_pending` is async (6.4) because the real sender — `app.whatsapp.
send_template` — is: it's built on `httpx.AsyncClient`, not because the
outbox itself needs to be async."""

from __future__ import annotations

import pytest
from sqlmodel import select

from app import outbox
from app.db import NotificationOutbox, get_session


def _only_row() -> NotificationOutbox:
    with get_session() as session:
        return session.exec(select(NotificationOutbox)).first()


def test_enqueue_creates_a_pending_row(db):
    with get_session() as session:
        row = outbox.enqueue(
            session,
            kind="confirmation",
            appointment_id=1,
            payload={"patient_name": "Ravi", "service": "cleaning"},
        )
        session.commit()
        session.refresh(row)

    assert row.status == "pending"
    assert row.attempts == 0
    assert row.appointment_id == 1
    assert row.payload == {"patient_name": "Ravi", "service": "cleaning"}


@pytest.mark.asyncio
async def test_send_pending_marks_success_and_stamps_sent_at(db):
    with get_session() as session:
        outbox.enqueue(session, kind="confirmation", appointment_id=1, payload={})
        session.commit()

    sent_kinds = []

    async def sender(row):
        sent_kinds.append(row.kind)

    with get_session() as session:
        await outbox.send_pending(session, sender=sender)

    row = _only_row()
    assert sent_kinds == ["confirmation"]
    assert row.status == "sent"
    assert row.sent_at is not None
    assert row.attempts == 1


@pytest.mark.asyncio
async def test_send_pending_retries_failures_without_marking_failed_early(db):
    with get_session() as session:
        outbox.enqueue(session, kind="confirmation", appointment_id=1, payload={})
        session.commit()

    async def failing_sender(row):
        raise RuntimeError("WhatsApp API 500")

    with get_session() as session:
        await outbox.send_pending(session, sender=failing_sender)

    row = _only_row()
    assert row.status == "pending"
    assert row.attempts == 1
    assert "500" in row.last_error


@pytest.mark.asyncio
async def test_send_pending_marks_failed_after_max_attempts(db):
    with get_session() as session:
        outbox.enqueue(session, kind="confirmation", appointment_id=1, payload={})
        session.commit()

    async def failing_sender(row):
        raise RuntimeError("WhatsApp API 500")

    for _ in range(outbox.MAX_ATTEMPTS):
        with get_session() as session:
            await outbox.send_pending(session, sender=failing_sender)

    row = _only_row()
    assert row.status == "failed"
    assert row.attempts == outbox.MAX_ATTEMPTS


@pytest.mark.asyncio
async def test_send_pending_skips_rows_already_sent_or_failed(db):
    with get_session() as session:
        outbox.enqueue(session, kind="confirmation", appointment_id=1, payload={})
        session.commit()

    calls = []

    async def sender(row):
        calls.append(1)

    with get_session() as session:
        await outbox.send_pending(session, sender=sender)
    with get_session() as session:
        await outbox.send_pending(session, sender=sender)

    assert calls == [1]  # the second call found nothing pending left
