"""SQLite models and session management."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from sqlmodel import Field, Session, SQLModel, create_engine

DEFAULT_DATABASE_URL = "sqlite:///data/app.db"

engine = create_engine(DEFAULT_DATABASE_URL, connect_args={"check_same_thread": False})


class Appointment(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    patient_name: str
    phone: str
    service: str
    start: datetime
    end: datetime
    status: str = "confirmed"
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    reminder_sent_at: datetime | None = None
    # The matching Google Calendar event id (Phase 7). None until the first
    # successful sync; a sync failure never blocks the booking (CLAUDE.md
    # rule 4), it just leaves this None for the outbox worker to retry.
    gcal_event_id: str | None = None


class CallLog(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    caller: str
    started_at: datetime
    ended_at: datetime | None = None
    transcript: str = ""
    outcome: str = ""


class UnansweredQuestion(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    question: str
    caller_phone: str | None = None
    asked_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class CallbackRequest(SQLModel, table=True):
    """A caller asking for a human (BUILD_PLAN 5.9) — a real transfer only
    comes in Phase 8 (Twilio); until then, this is the promise that a staff
    member calls back. `name` is nullable: the transfer_to_human tool schema
    never asks the LLM for it, so it's always None from that path for now."""

    id: int | None = Field(default=None, primary_key=True)
    phone: str
    name: str | None = None
    message: str | None = None
    reason: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    status: str = "pending"


class NotificationOutbox(SQLModel, table=True):
    """A side effect to send (WhatsApp now; Phase 7's Calendar sync reuses
    this). Written in the same transaction as the appointment change it
    describes, so it can never be promised for a booking that didn't commit,
    and a send failure can never undo one that did (CLAUDE.md rule 4)."""

    id: int | None = Field(default=None, primary_key=True)
    kind: str  # "confirmation" | "cancellation" | "rescheduled" | "reminder"
    # Which side effect this row drives (Phase 7 adds "calendar" alongside
    # the original "whatsapp"). Rows are otherwise identical in shape -
    # `send_pending` filters by this so one sender never sees another
    # channel's rows (app/outbox.py).
    channel: str = "whatsapp"
    appointment_id: int
    payload_json: str = "{}"
    status: str = "pending"  # pending | sent | failed
    attempts: int = 0
    last_error: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    sent_at: datetime | None = None
    whatsapp_message_id: str | None = None
    # Meta's own delivery status (sent/delivered/read/failed) reported by the
    # 6.6 webhook — distinct from `status` above, which only tracks whether
    # *our* send attempt succeeded, not what happened to the message after.
    delivery_status: str | None = None

    @property
    def payload(self) -> dict:
        return json.loads(self.payload_json)


def create_all(target_engine=None) -> None:
    SQLModel.metadata.create_all(target_engine or engine)


def get_session() -> Session:
    return Session(engine)
