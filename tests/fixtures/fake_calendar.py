"""A scripted `CalendarClient` test double — see `app.calendar_sync.CalendarClient`."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from app.calendar_sync import CalendarEventNotFoundError


@dataclass
class FakeCalendarEvent:
    summary: str
    start: datetime
    end: datetime


class FakeCalendarClient:
    """In-memory stand-in for `GoogleCalendarClient` - no network, no
    googleapiclient. `missing_ids` lets a test simulate an event the doctor
    deleted by hand (Phase 7 decision 1): `update_event` on one of those ids
    raises `CalendarEventNotFoundError` instead of updating."""

    def __init__(self) -> None:
        self.events: dict[str, FakeCalendarEvent] = {}
        self.deleted_ids: list[str] = []
        self.missing_ids: set[str] = set()
        # What list_busy() returns - a test sets this directly to simulate
        # a manual "Leave" block, independent of events created above.
        self.busy_ranges: list[tuple[datetime, datetime]] = []
        self._next_id = 1

    async def create_event(self, *, summary: str, start: datetime, end: datetime) -> str:
        event_id = f"evt{self._next_id}"
        self._next_id += 1
        self.events[event_id] = FakeCalendarEvent(summary, start, end)
        return event_id

    async def update_event(
        self, event_id: str, *, summary: str, start: datetime, end: datetime
    ) -> None:
        if event_id in self.missing_ids or event_id not in self.events:
            raise CalendarEventNotFoundError(event_id)
        self.events[event_id] = FakeCalendarEvent(summary, start, end)

    async def delete_event(self, event_id: str) -> None:
        self.events.pop(event_id, None)
        self.deleted_ids.append(event_id)

    async def list_busy(self, *, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
        return list(self.busy_ranges)
