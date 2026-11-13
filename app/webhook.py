"""WhatsApp delivery-status webhook logic (BUILD_PLAN 6.6), kept separate
from `app/server.py`'s FastAPI routes so the parsing/matching logic is
plain functions, not bound to request/response objects."""

from __future__ import annotations

from sqlmodel import Session, select

from app.db import NotificationOutbox


class VerificationError(Exception):
    """Raised when Meta's GET handshake doesn't present the expected token."""


def verify_handshake(
    mode: str | None, token: str | None, challenge: str | None, *, expected_token: str
) -> str:
    """Returns the challenge to echo back on success. Meta's documented
    handshake: `hub.mode=subscribe` and `hub.verify_token` must match what
    you configured in the app dashboard."""
    if mode == "subscribe" and token == expected_token:
        return challenge or ""
    raise VerificationError("webhook verification failed")


def extract_statuses(payload: dict) -> list[dict]:
    """Pulls `{"message_id", "status"}` out of every status update in
    Meta's webhook payload, however many `entry`/`changes` it bundles."""
    statuses = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            for status in change.get("value", {}).get("statuses", []):
                statuses.append({"message_id": status.get("id"), "status": status.get("status")})
    return statuses


def record_delivery_statuses(session: Session, statuses: list[dict]) -> int:
    """Updates `NotificationOutbox.delivery_status` for every status whose
    `message_id` matches a row's `whatsapp_message_id`. A status for a
    message_id with no match (e.g. it predates this deploy, or was never
    ours) is silently skipped — Meta expects a 200 either way."""
    matched = 0
    for item in statuses:
        row = session.exec(
            select(NotificationOutbox).where(
                NotificationOutbox.whatsapp_message_id == item["message_id"]
            )
        ).first()
        if row is not None:
            row.delivery_status = item["status"]
            session.add(row)
            matched += 1
    session.commit()
    return matched
