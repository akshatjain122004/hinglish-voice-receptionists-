"""Google Calendar sync (BUILD_PLAN 7.2/7.3).

A bot booking shows up on the clinic's real Google Calendar (`create_event`/
`update_event`/`delete_event`, via the outbox), and a manual block on the
clinic's Calendar shows up to the bot (`list_busy`, read by `app.
calendar_busy_cache`'s background refresh - this module only wraps the
Calendar API call, it doesn't cache anything itself). Sync rows travel
through the *same* notification outbox as WhatsApp (6.0b) — `app.booking`'s
book()/cancel()/reschedule() enqueue a second row per action on the
`"calendar"` channel, alongside the existing `"whatsapp"` one — so a
Calendar outage retries exactly like a WhatsApp outage, and never blocks or
unwinds the booking itself (CLAUDE.md rule 4).

`CalendarClient` is a thin Protocol, the same pattern as `app.agent.
LLMClient` / `FakeLLM`: business logic here never imports `googleapiclient`
directly, so tests use `tests/fixtures/fake_calendar.FakeCalendarClient`
instead of touching the network (CLAUDE.md rule 6).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Protocol, runtime_checkable

from loguru import logger

from app.db import Appointment, NotificationOutbox, get_session

CALENDAR_SCOPES = ["https://www.googleapis.com/auth/calendar"]

# Which outbox `kind` needs a Calendar write, and which write. "reminder"
# has no entry: a reminder doesn't change the appointment, so it never gets
# a "calendar" channel row in the first place (app.booking only enqueues
# one for confirmation/cancellation/rescheduled).
KIND_ACTION: dict[str, str] = {
    "confirmation": "upsert",
    "rescheduled": "upsert",
    "cancellation": "delete",
}


class CalendarEventNotFoundError(Exception):
    """The event id no longer exists in Calendar - e.g. the doctor deleted
    it by hand. SQLite stays the source of truth (Phase 7 decision 1): a
    caller updating treats this as "recreate and log a warning", a caller
    deleting treats it as already done."""


@runtime_checkable
class CalendarClient(Protocol):
    async def create_event(self, *, summary: str, start: datetime, end: datetime) -> str: ...

    async def update_event(
        self, event_id: str, *, summary: str, start: datetime, end: datetime
    ) -> None: ...

    async def delete_event(self, event_id: str) -> None: ...

    async def list_busy(
        self, *, start: datetime, end: datetime
    ) -> list[tuple[datetime, datetime]]: ...


class GoogleCalendarClient:
    """The real `CalendarClient`, built from the Phase 0.4 service account.
    `googleapiclient` is a blocking/sync library, so every call runs in a
    worker thread (`asyncio.to_thread`) - fine here since this only ever
    runs in the background outbox worker, never the live voice turn."""

    def __init__(self, *, service_account_file: str, calendar_id: str):
        self._calendar_id = calendar_id
        self._service = self._build_service(service_account_file)

    @staticmethod
    def _build_service(service_account_file: str):
        from google.oauth2 import service_account
        from googleapiclient.discovery import build

        creds = service_account.Credentials.from_service_account_file(
            service_account_file, scopes=CALENDAR_SCOPES
        )
        return build("calendar", "v3", credentials=creds, cache_discovery=False)

    async def create_event(self, *, summary: str, start: datetime, end: datetime) -> str:
        return await asyncio.to_thread(self._create_event_sync, summary, start, end)

    def _create_event_sync(self, summary: str, start: datetime, end: datetime) -> str:
        body = _event_body(summary, start, end)
        event = self._service.events().insert(calendarId=self._calendar_id, body=body).execute()
        return event["id"]

    async def update_event(
        self, event_id: str, *, summary: str, start: datetime, end: datetime
    ) -> None:
        await asyncio.to_thread(self._update_event_sync, event_id, summary, start, end)

    def _update_event_sync(
        self, event_id: str, summary: str, start: datetime, end: datetime
    ) -> None:
        from googleapiclient.errors import HttpError

        body = _event_body(summary, start, end)
        try:
            self._service.events().patch(
                calendarId=self._calendar_id, eventId=event_id, body=body
            ).execute()
        except HttpError as exc:
            if exc.resp.status in (404, 410):
                raise CalendarEventNotFoundError(event_id) from exc
            raise

    async def delete_event(self, event_id: str) -> None:
        await asyncio.to_thread(self._delete_event_sync, event_id)

    def _delete_event_sync(self, event_id: str) -> None:
        from googleapiclient.errors import HttpError

        try:
            self._service.events().delete(calendarId=self._calendar_id, eventId=event_id).execute()
        except HttpError as exc:
            if exc.resp.status not in (404, 410):  # already gone counts as deleted
                raise

    async def list_busy(self, *, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
        return await asyncio.to_thread(self._list_busy_sync, start, end)

    def _list_busy_sync(self, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
        body = {
            "timeMin": start.isoformat(),
            "timeMax": end.isoformat(),
            "items": [{"id": self._calendar_id}],
        }
        response = self._service.freebusy().query(body=body).execute()
        busy = response["calendars"][self._calendar_id]["busy"]
        return [
            (datetime.fromisoformat(b["start"]), datetime.fromisoformat(b["end"])) for b in busy
        ]


def _event_body(summary: str, start: datetime, end: datetime) -> dict:
    return {
        "summary": summary,
        "start": {"dateTime": start.isoformat()},
        "end": {"dateTime": end.isoformat()},
    }


def _event_summary(appt: Appointment) -> str:
    return f"{appt.patient_name} - {appt.service}"


def build_outbox_sender(
    client: CalendarClient,
) -> Callable[[NotificationOutbox], Awaitable[None]]:
    """The glue between a generic outbox row and a `CalendarClient` (mirrors
    `app.whatsapp.build_outbox_sender`) - `app.outbox.send_pending` only
    ever sees this as an opaque `sender(row)` callback. Reads the live
    `Appointment` row rather than the outbox row's own JSON payload, since
    the field this module cares about (`gcal_event_id`) lives there, not in
    a point-in-time snapshot."""

    async def sender(row: NotificationOutbox) -> None:
        action = KIND_ACTION.get(row.kind)
        if action is None:
            return

        with get_session() as session:
            appt = session.get(Appointment, row.appointment_id)
            if appt is None:
                return

            if action == "delete":
                if appt.gcal_event_id:
                    await client.delete_event(appt.gcal_event_id)
                return

            if appt.gcal_event_id:
                try:
                    await client.update_event(
                        appt.gcal_event_id,
                        summary=_event_summary(appt),
                        start=appt.start,
                        end=appt.end,
                    )
                    return
                except CalendarEventNotFoundError:
                    logger.warning(
                        f"Calendar event {appt.gcal_event_id} for appointment "
                        f"{appt.id} is gone (likely deleted by hand) - recreating"
                    )
                    appt.gcal_event_id = None

            event_id = await client.create_event(
                summary=_event_summary(appt), start=appt.start, end=appt.end
            )
            appt.gcal_event_id = event_id
            session.add(appt)
            session.commit()

    return sender
