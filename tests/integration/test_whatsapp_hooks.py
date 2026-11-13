"""BUILD_PLAN 6.4 — the full stack, mocked HTTP: book()/cancel() really do
enqueue through the outbox (6.0b) and really do get sent via
build_outbox_sender + send_template (6.3/6.4), with the retry/failure
behaviour CLAUDE.md rule 4 promises (a WhatsApp failure never breaks a
booking) actually exercised end to end, not just asserted per-module.

`sleep` is always overridden with a no-op fake below: `send_template`'s own
backoff defaults to real `asyncio.sleep`, and these tests deliberately drive
it past its retry limit (so real delays would make the suite slow for no
reason — see test_whatsapp.py::TestBuildOutboxSender::
test_forwards_sleep_so_callers_can_avoid_real_delays for that contract)."""

from __future__ import annotations

import json
from datetime import datetime

import httpx
import pytest
import respx
from sqlmodel import select

from app import booking, outbox
from app.booking import IST
from app.db import Appointment, NotificationOutbox, get_session
from app.whatsapp import MAX_ATTEMPTS, build_outbox_sender

MESSAGES_URL = "https://graph.facebook.com/v21.0/123456/messages"
NOW = datetime(2026, 11, 9, 10, 0, tzinfo=IST)  # Monday


def _dt(hour: int, minute: int = 0, day: int = 10) -> datetime:
    return datetime(2026, 11, day, hour, minute, tzinfo=IST)


async def _fake_sleep(seconds: float) -> None:
    pass


def _sender():
    return build_outbox_sender(token="fake-token", phone_number_id="123456", sleep=_fake_sleep)


def _outbox_rows() -> list[NotificationOutbox]:
    """Only the "whatsapp" channel: Phase 7 added a parallel "calendar" row
    per booking action, which this file's assertions aren't about."""
    with get_session() as session:
        return session.exec(
            select(NotificationOutbox).where(NotificationOutbox.channel == "whatsapp")
        ).all()


@pytest.mark.asyncio
@respx.mock
async def test_booking_enqueues_and_sends_exactly_one_confirmation(db):
    route = respx.post(MESSAGES_URL).mock(
        return_value=httpx.Response(200, json={"messages": [{"id": "wamid.1"}]})
    )

    booking.book("+919829012345", "Ravi", "cleaning", _dt(11, 0), now=NOW)
    with get_session() as session:
        await outbox.send_pending(session, sender=_sender())

    assert route.call_count == 1
    sent_payload = json.loads(route.calls.last.request.content)
    assert sent_payload["to"] == "+919829012345"
    assert sent_payload["template"]["name"] == "appointment_confirmation"
    rows = _outbox_rows()
    assert len(rows) == 1
    assert rows[0].status == "sent"
    assert rows[0].whatsapp_message_id == "wamid.1"  # persisted, not just set on the in-memory row


@pytest.mark.asyncio
@respx.mock
async def test_cancel_sends_exactly_one_cancellation(db):
    route = respx.post(MESSAGES_URL).mock(
        return_value=httpx.Response(200, json={"messages": [{"id": "wamid.1"}]})
    )
    appt = booking.book("+919829012345", "Ravi", "cleaning", _dt(11, 0), now=NOW)
    with get_session() as session:
        await outbox.send_pending(session, sender=_sender())  # flush the confirmation first
    calls_before_cancel = route.call_count

    booking.cancel(appt.id)
    with get_session() as session:
        await outbox.send_pending(session, sender=_sender())

    assert route.call_count - calls_before_cancel == 1
    sent_payload = json.loads(route.calls.last.request.content)
    assert sent_payload["template"]["name"] == "appointment_cancelled"


@pytest.mark.asyncio
@respx.mock
async def test_persistent_500_is_retried_then_failed_and_booking_survives(db):
    """Two independent retry layers compound here: `send_template` itself
    retries MAX_ATTEMPTS times per call (app/whatsapp.py), and this loop
    calls `send_pending` MAX_ATTEMPTS times too (app/outbox.py) — so a
    sustained outage costs MAX_ATTEMPTS**2 real HTTP attempts before the row
    is marked failed, not just MAX_ATTEMPTS. That's deliberate (a short blip
    is absorbed inside one send_template call; a longer outage needs the
    outbox's own across-restart attempts) — see docs/architecture.md."""
    route = respx.post(MESSAGES_URL).mock(return_value=httpx.Response(500))

    appt = booking.book("+919829012345", "Ravi", "cleaning", _dt(11, 0), now=NOW)
    for _ in range(MAX_ATTEMPTS):
        with get_session() as session:
            await outbox.send_pending(session, sender=_sender())

    assert route.call_count == MAX_ATTEMPTS * MAX_ATTEMPTS
    rows = _outbox_rows()
    assert rows[0].status == "failed"
    assert rows[0].attempts == MAX_ATTEMPTS
    with get_session() as session:
        saved = session.get(Appointment, appt.id)
        assert saved is not None
        assert saved.status == "confirmed"  # the failed notification never touched the booking


@pytest.mark.asyncio
@respx.mock
async def test_rolled_back_booking_enqueues_nothing(db):
    route = respx.post(MESSAGES_URL).mock(
        return_value=httpx.Response(200, json={"messages": [{"id": "wamid.1"}]})
    )
    start = _dt(17, 30)
    booking.book("+919829012345", "Ravi", "cleaning", start, now=NOW)

    with pytest.raises(booking.SlotTakenError):
        booking.book("+919800000000", "Sita", "cleaning", start, now=NOW)

    rows = _outbox_rows()
    assert len(rows) == 1  # only the first, successful booking's confirmation
    with get_session() as session:
        await outbox.send_pending(session, sender=_sender())
    assert route.call_count == 1  # the rejected booking never reached the outbox at all
