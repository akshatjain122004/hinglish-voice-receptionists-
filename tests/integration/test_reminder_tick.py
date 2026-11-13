"""BUILD_PLAN 6.5: `app.server.run_reminder_and_outbox_tick` is what the
APScheduler job (app/server.py's lifespan) actually calls every minute —
this exercises that full chain (find due reminders -> enqueue -> send)
directly, without needing a real scheduler tick or a live server process."""

from __future__ import annotations

import json
from datetime import datetime

import httpx
import pytest
import respx
from sqlmodel import select

from app import booking
from app.booking import IST
from app.db import NotificationOutbox, get_session
from app.server import run_reminder_and_outbox_tick

NOW = datetime(2026, 11, 9, 10, 0, tzinfo=IST)  # Monday


@pytest.mark.asyncio
@respx.mock
async def test_tick_enqueues_and_sends_a_due_reminder(db, monkeypatch):
    monkeypatch.setenv("WHATSAPP_TOKEN", "fake-token")
    monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", "123456")
    route = respx.post("https://graph.facebook.com/v21.0/123456/messages").mock(
        return_value=httpx.Response(200, json={"messages": [{"id": "wamid.tick"}]})
    )
    # 2.5h from "now" - inside the 3h reminder window.
    booking.book(
        "+919829012345", "Ravi", "cleaning", datetime(2026, 11, 9, 12, 30, tzinfo=IST), now=NOW
    )

    await run_reminder_and_outbox_tick(now=NOW)

    # 2 sends total: booking.book() already enqueued its own confirmation;
    # the tick additionally finds and sends the now-due reminder.
    assert route.call_count == 2
    sent_templates = [json.loads(c.request.content)["template"]["name"] for c in route.calls]
    assert sent_templates == ["appointment_confirmation", "appointment_reminder"]
    with get_session() as session:
        rows = session.exec(
            select(NotificationOutbox).where(NotificationOutbox.kind == "reminder")
        ).all()
    assert len(rows) == 1
    assert rows[0].status == "sent"
