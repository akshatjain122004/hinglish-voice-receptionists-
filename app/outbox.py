"""The notification outbox (BUILD_PLAN 6.0b).

`enqueue` is called from inside the *same transaction* `booking.py` uses to
change an appointment — never on its own — so a row can't be promised for a
booking that didn't commit. `send_pending` is a separate worker call (a
scheduled job or a manual retry), kept dumb on purpose: it knows nothing
about WhatsApp or templates, only how to call a `sender(row)` callback and
record the outcome. That keeps retries durable across process restarts
(CLAUDE.md rule 4) instead of living as an in-memory task a pipeline
interruption could cancel.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from sqlmodel import Session, select

from app.db import NotificationOutbox

MAX_ATTEMPTS = 3


def enqueue(
    session: Session, *, kind: str, appointment_id: int, payload: dict
) -> NotificationOutbox:
    row = NotificationOutbox(
        kind=kind, appointment_id=appointment_id, payload_json=json.dumps(payload)
    )
    session.add(row)
    return row


async def send_pending(
    session: Session, sender: Callable[[NotificationOutbox], Awaitable[None]]
) -> None:
    """Try every `pending` row through `sender`. A row that keeps failing
    stays `pending` (so the next call retries it) until it has used up
    `MAX_ATTEMPTS`, at which point it's marked `failed` and left for manual
    follow-up (surfaced on the Phase 9 dashboard). Async because the real
    sender (`app.whatsapp.send_template`) is built on `httpx.AsyncClient`."""
    rows = session.exec(
        select(NotificationOutbox).where(NotificationOutbox.status == "pending")
    ).all()
    for row in rows:
        row.attempts += 1
        try:
            await sender(row)
        except Exception as exc:  # noqa: BLE001 - any sender failure is retryable
            row.last_error = str(exc)
            if row.attempts >= MAX_ATTEMPTS:
                row.status = "failed"
        else:
            row.status = "sent"
            row.sent_at = datetime.now(UTC)
        session.add(row)
    session.commit()
