"""FastAPI app: webhooks, and (BUILD_PLAN 6.5/9.x) the always-on home for
the reminder scheduler. Run with `uvicorn app.server:app --reload`.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

from app import db as db_module
from app import migrations, outbox, reminders, webhook
from app.config import get_settings
from app.db import get_session
from app.whatsapp import build_outbox_sender

REMINDER_JOB_INTERVAL_SECONDS = 60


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


@asynccontextmanager
async def lifespan(app: FastAPI):
    db_module.create_all()
    migrations.run_migrations()
    scheduler = AsyncIOScheduler()
    scheduler.add_job(
        run_reminder_and_outbox_tick, "interval", seconds=REMINDER_JOB_INTERVAL_SECONDS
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
