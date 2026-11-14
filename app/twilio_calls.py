"""Twilio REST call-control helpers (BUILD_PLAN 8.5/8.6): hanging up or
forwarding a *live* call. Not outbox candidates like the WhatsApp/Calendar
sends in `app/outbox.py` — there's no "queue and retry later" for a call
that's already ending, so these are one-shot, best-effort POSTs that log on
failure rather than raise, mirroring pipecat's own
`TwilioFrameSerializer._hang_up_call()`."""

from __future__ import annotations

import httpx
from loguru import logger

CALLS_URL = "https://api.twilio.com/2010-04-01/Accounts/{account_sid}/Calls/{call_sid}.json"


async def hang_up(
    call_sid: str,
    *,
    account_sid: str,
    auth_token: str,
    client: httpx.AsyncClient | None = None,
) -> None:
    """Ends a live call cleanly (BUILD_PLAN 8.5's `end_call()` hook)."""
    await _post_call_update(
        call_sid,
        {"Status": "completed"},
        account_sid=account_sid,
        auth_token=auth_token,
        client=client,
    )


async def redirect_to_dial(
    call_sid: str,
    phone_number: str,
    *,
    account_sid: str,
    auth_token: str,
    client: httpx.AsyncClient | None = None,
) -> None:
    """Redirects a live call to a new `<Dial>` (BUILD_PLAN 8.6's human
    forward) — replaces whatever TwiML/Media Stream is currently running,
    so the caller ends up talking to the clinic's phone instead."""
    twiml = (
        f'<?xml version="1.0" encoding="UTF-8"?><Response><Dial>{phone_number}</Dial></Response>'
    )
    await _post_call_update(
        call_sid,
        {"Twiml": twiml},
        account_sid=account_sid,
        auth_token=auth_token,
        client=client,
    )


async def _post_call_update(
    call_sid: str,
    data: dict[str, str],
    *,
    account_sid: str,
    auth_token: str,
    client: httpx.AsyncClient | None = None,
) -> None:
    url = CALLS_URL.format(account_sid=account_sid, call_sid=call_sid)
    owns_client = client is None
    client = client or httpx.AsyncClient()
    try:
        response = await client.post(url, data=data, auth=(account_sid, auth_token), timeout=10.0)
        response.raise_for_status()
    except Exception as exc:  # noqa: BLE001 - best-effort call control, never raise into a call teardown
        logger.error(f"Twilio call-control POST failed for call {call_sid}: {exc}")
    finally:
        if owns_client:
            await client.aclose()
