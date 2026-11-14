"""FastAPI app: webhooks, and (BUILD_PLAN 6.5/9.x) the always-on home for
the reminder scheduler. Run with `uvicorn app.server:app --reload`.
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import datetime

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI, HTTPException, Query, Request, Response, WebSocket
from fastapi.responses import PlainTextResponse
from pipecat.runner.types import WebSocketRunnerArguments

from app import calendar_sync, migrations, outbox, reminders, twilio_webhook, voice_bot, webhook
from app import db as db_module
from app.booking import IST
from app.calendar_busy_cache import busy_time_cache
from app.config import get_settings
from app.db import get_session
from app.whatsapp import build_outbox_sender

REMINDER_JOB_INTERVAL_SECONDS = 60
# Phase 7 decision 2: a background refresh every 2-5 min, not a live API
# call per check_slots. 180s sits in the middle of that range.
CALENDAR_BUSY_REFRESH_INTERVAL_SECONDS = 180


async def run_reminder_and_outbox_tick(*, now: datetime | None = None) -> None:
    """One scheduler tick (BUILD_PLAN 6.5): enqueue any newly-due reminders,
    then flush whatever's pending in the outbox — reminders included.
    `now` defaults to real time for the scheduler; tests pass a fixed one
    (CLAUDE.md: no bare `datetime.now()` inside tested logic)."""
    settings = get_settings()
    with get_session() as session:
        reminders.enqueue_due_reminders(session, now=now)
    sender = build_outbox_sender(
        token=settings.whatsapp_token, phone_number_id=settings.whatsapp_phone_number_id
    )
    with get_session() as session:
        await outbox.send_pending(session, sender=sender)


def _build_calendar_client() -> calendar_sync.CalendarClient | None:
    """None when Google Calendar isn't configured yet - both calendar tick
    functions below skip their work rather than erroring, the same way an
    unconfigured WhatsApp token just means `send_template` never gets
    called, not a startup failure."""
    settings = get_settings()
    if not (settings.google_service_account_json and settings.google_calendar_id):
        return None
    return calendar_sync.GoogleCalendarClient(
        service_account_file=settings.google_service_account_json,
        calendar_id=settings.google_calendar_id,
    )


async def run_calendar_outbox_tick() -> None:
    """Flushes the "calendar" outbox channel (BUILD_PLAN 7.2, deferred from
    that task - see docs/architecture.md). Kept as its own job, never folded
    into `run_reminder_and_outbox_tick`: `googleapiclient` goes through
    `httplib2`/`urllib3`, not `httpx`, so `respx` can't intercept it the way
    it does the WhatsApp tick - a shared tick would have made
    `tests/integration/test_reminder_tick.py` place a real Calendar API call
    using this machine's real configured credentials."""
    client = _build_calendar_client()
    if client is None:
        return
    sender = calendar_sync.build_outbox_sender(client)
    with get_session() as session:
        await outbox.send_pending(session, sender=sender, channel="calendar")


async def run_calendar_busy_refresh_tick(*, now: datetime | None = None) -> None:
    """Refreshes the busy-time cache `app.booking` reads from (BUILD_PLAN
    7.3). Never called from the live voice path - only this background job
    and tests call it directly."""
    client = _build_calendar_client()
    if client is None:
        return
    await busy_time_cache.refresh(client, now=now or datetime.now(IST))


@asynccontextmanager
async def lifespan(app: FastAPI):
    db_module.create_all()
    migrations.run_migrations()
    scheduler = AsyncIOScheduler()
    scheduler.add_job(
        run_reminder_and_outbox_tick, "interval", seconds=REMINDER_JOB_INTERVAL_SECONDS
    )
    scheduler.add_job(run_calendar_outbox_tick, "interval", seconds=REMINDER_JOB_INTERVAL_SECONDS)
    scheduler.add_job(
        run_calendar_busy_refresh_tick,
        "interval",
        seconds=CALENDAR_BUSY_REFRESH_INTERVAL_SECONDS,
    )
    scheduler.start()
    app.state.scheduler = scheduler
    try:
        yield
    finally:
        scheduler.shutdown(wait=False)


app = FastAPI(lifespan=lifespan)


@app.get("/whatsapp/webhook")
async def verify_whatsapp_webhook(
    hub_mode: str | None = Query(default=None, alias="hub.mode"),
    hub_verify_token: str | None = Query(default=None, alias="hub.verify_token"),
    hub_challenge: str | None = Query(default=None, alias="hub.challenge"),
) -> PlainTextResponse:
    settings = get_settings()
    try:
        challenge = webhook.verify_handshake(
            hub_mode,
            hub_verify_token,
            hub_challenge,
            expected_token=settings.whatsapp_verify_token,
        )
    except webhook.VerificationError as exc:
        raise HTTPException(status_code=403, detail="verification failed") from exc
    return PlainTextResponse(challenge)


@app.post("/whatsapp/webhook")
async def receive_whatsapp_status(request: Request) -> dict:
    payload = await request.json()
    statuses = webhook.extract_statuses(payload)
    with get_session() as session:
        webhook.record_delivery_statuses(session, statuses)
    return {"ok": True}


@app.post("/twilio/voice")
async def twilio_voice(request: Request) -> Response:
    """BUILD_PLAN 8.1/8.7: Twilio hits this the instant a call connects.
    Returns TwiML opening a Media Stream to `/ws/twilio` - `{{From}}`/`{{To}}`
    in that TwiML are Twilio's own template placeholders, filled in by
    Twilio itself, not something we read out of the POST body here.

    The signed URL is rebuilt from `settings.public_base_url`, not
    `request.url` - behind the Cloudflare Tunnel, Starlette's own
    reconstructed URL can disagree with what Twilio actually signed
    (scheme/host from forwarded headers), while `public_base_url` is the
    same known-good value the TwiML itself already uses.
    """
    settings = get_settings()
    form = await request.form()
    signature = request.headers.get("X-Twilio-Signature", "")
    url = settings.public_base_url.rstrip("/") + "/twilio/voice"
    if not twilio_webhook.verify_signature(url, dict(form), signature, settings.twilio_auth_token):
        raise HTTPException(status_code=403, detail="invalid Twilio signature")
    xml = twilio_webhook.build_voice_twiml(settings.public_base_url)
    return Response(content=xml, media_type="application/xml")


@app.websocket("/ws/twilio")
async def twilio_media_stream(websocket: WebSocket) -> None:
    """BUILD_PLAN 8.2: the Media Stream `/twilio/voice`'s TwiML points at.

    `session_id` is set to a fresh id now because `RunnerArguments` needs
    *some* non-None value before the handshake is even read; `voice_bot.bot`
    reads the real caller phone out of `runner_args.call_data` once
    `create_transport` has parsed it (BUILD_PLAN 8.4), not from this id."""
    await websocket.accept()
    runner_args = WebSocketRunnerArguments(websocket=websocket, session_id=str(uuid.uuid4()))
    await voice_bot.bot(runner_args)
