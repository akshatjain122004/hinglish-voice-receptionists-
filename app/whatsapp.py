"""WhatsApp Cloud API client (BUILD_PLAN 6.3).

`send_template` is called only from the notification-outbox worker
(`app/outbox.py`), never directly from a tool — CLAUDE.md rule 4 means a
WhatsApp failure can only ever retry/fail a queued outbox row, never block
or unwind a booking. It retries transient failures itself (a handful of
seconds, exponential backoff) on top of the outbox's own across-call
attempts, which cover a longer, restart-spanning outage.

Every template's body uses the same four placeholders in the same order
(name, service, date, time), decided at 6.2 so the one param-order table
below is reused for confirmation, reminder and cancellation, with
`appointment_rescheduled` reusing `appointment_confirmation` rather than
needing a fourth template and a fourth Meta approval. The clinic's name is
literal text in the body, not a fifth variable: the first real submission
attempt (2026-11-14) was rejected by Meta's own validation — not sent for
review, nothing created — for two reasons: "parameters words ratio exceeds
limit" (5 variables was too many for the body's length) and "leading or
trailing params not allowed" (the body ended on the clinic-name variable).
Dropping clinic name to a literal and adding a closing sentence fixed both.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime

import httpx
from loguru import logger

from app.db import NotificationOutbox

GRAPH_API_VERSION = "v21.0"
MAX_ATTEMPTS = 3
BASE_BACKOFF_SECONDS = 1.0

TEMPLATE_PARAM_ORDER: dict[str, tuple[str, ...]] = {
    "appointment_confirmation": ("patient_name", "service", "date", "time"),
    "appointment_reminder": ("patient_name", "service", "date", "time"),
    "appointment_cancelled": ("patient_name", "service", "date", "time"),
}

# BUILD_PLAN 6.4: which outbox `kind` (app/outbox.py, WhatsApp-agnostic)
# triggers which template. "rescheduled" reuses the confirmation template
# per 6.2's decision — there is no appointment_rescheduled template.
KIND_TO_TEMPLATE: dict[str, str] = {
    "confirmation": "appointment_confirmation",
    "cancellation": "appointment_cancelled",
    "rescheduled": "appointment_confirmation",
    "reminder": "appointment_reminder",
}


class WhatsAppSendError(Exception):
    """Raised once every attempt in `send_template` has failed."""


def _build_payload(to: str, template: str, params: dict[str, str]) -> dict:
    try:
        order = TEMPLATE_PARAM_ORDER[template]
    except KeyError:
        raise ValueError(f"unknown WhatsApp template: {template}") from None
    return {
        "messaging_product": "whatsapp",
        "to": to,
        "type": "template",
        "template": {
            "name": template,
            # "en", not "hi": every template's body is Hinglish written in
            # Latin script, not Devanagari, and Meta's template language code
            # must exactly match what was approved under that name.
            "language": {"code": "en"},
            "components": [
                {
                    "type": "body",
                    "parameters": [{"type": "text", "text": params[key]} for key in order],
                }
            ],
        },
    }


async def send_template(
    to: str,
    template: str,
    params: dict[str, str],
    *,
    token: str,
    phone_number_id: str,
    client: httpx.AsyncClient | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> str:
    """Send one WhatsApp template message. Returns Meta's message id on
    success. Raises `ValueError` immediately for an unknown template (a
    programming error, not worth retrying) or `WhatsAppSendError` once
    `MAX_ATTEMPTS` HTTP attempts have all failed."""
    payload = _build_payload(to, template, params)
    url = f"https://graph.facebook.com/{GRAPH_API_VERSION}/{phone_number_id}/messages"
    headers = {"Authorization": f"Bearer {token}"}

    owns_client = client is None
    client = client or httpx.AsyncClient()
    try:
        last_error: Exception | None = None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                response = await client.post(url, json=payload, headers=headers, timeout=10.0)
                response.raise_for_status()
                message_id = response.json()["messages"][0]["id"]
                logger.info(f"WhatsApp {template} sent to {to}: {message_id}")
                return message_id
            except Exception as exc:  # noqa: BLE001 - any failure here is retryable
                last_error = exc
                if attempt < MAX_ATTEMPTS:
                    await sleep(BASE_BACKOFF_SECONDS * 2 ** (attempt - 1))
        raise WhatsAppSendError(
            f"failed to send {template} to {to} after {MAX_ATTEMPTS} attempts: {last_error}"
        ) from last_error
    finally:
        if owns_client:
            await client.aclose()


def _format_date_time(start_iso: str) -> tuple[str, str]:
    """`booking._notification_payload` stores `start` as the appointment's
    own ISO timestamp, not pre-split strings — a template needs written
    text ("10 Nov", "5:30 PM"), not "17:30" (CLAUDE.md's spoken-not-read
    rule is about the voice path, but a digit-free, human time still reads
    better in a text message)."""
    dt = datetime.fromisoformat(start_iso)
    date_str = dt.strftime("%d %b").lstrip("0")
    time_str = dt.strftime("%I:%M %p").lstrip("0")
    return date_str, time_str


def build_outbox_sender(
    *,
    token: str,
    phone_number_id: str,
    client: httpx.AsyncClient | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> Callable[[NotificationOutbox], Awaitable[None]]:
    """The glue between a generic outbox row and `send_template` (BUILD_PLAN
    6.4) — `app/outbox.py`'s `send_pending` only ever sees this as an opaque
    `sender(row)` callback, never WhatsApp specifics. `client`/`sleep` are
    forwarded to `send_template` as-is, mainly so tests driving many sends
    (e.g. `tests/integration/test_whatsapp_hooks.py`) can avoid its default
    real `asyncio.sleep` backoff."""

    async def sender(row: NotificationOutbox) -> None:
        template = KIND_TO_TEMPLATE[row.kind]
        payload = row.payload
        date_str, time_str = _format_date_time(payload["start"])
        params = {
            "patient_name": payload["patient_name"],
            "service": payload["service"],
            "date": date_str,
            "time": time_str,
        }
        message_id = await send_template(
            payload["phone"],
            template,
            params,
            token=token,
            phone_number_id=phone_number_id,
            client=client,
            sleep=sleep,
        )
        row.whatsapp_message_id = message_id

    return sender
