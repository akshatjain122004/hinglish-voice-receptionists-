"""Background cache of Google Calendar busy-times (BUILD_PLAN 7.3).

`get_free_slots()` and `book()`'s re-check (`app/booking.py`) read ONLY
`busy_ranges()`, never the Google API directly — Phase 7 decision 2: a live
freebusy call on every voice turn would put a slow external dependency on
the live voice path, which CLAUDE.md's latency targets and "don't add a step
to the voice path without measuring its latency" rule both rule out. A
background job (`app.server`, every few minutes) calls `refresh()`; if a
refresh fails, the previous snapshot keeps serving and the failure is only
logged — booking never blocks on Calendar being reachable.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from loguru import logger

from app.calendar_sync import CalendarClient

# A bit past booking.py's own `booking_window_days` default (30) so a slot
# right at the edge of the booking window still has a true busy/free answer.
REFRESH_WINDOW_DAYS = 35


class BusyTimeCache:
    """Process-wide in-memory snapshot - not persisted, by design: an empty
    cache after a restart just means "no known manual blocks yet," which is
    the same fail-open default as a slow first refresh, not a correctness
    problem (`app/booking.py`'s own confirmed-appointment check in SQLite is
    unaffected either way)."""

    def __init__(self) -> None:
        self._ranges: list[tuple[datetime, datetime]] = []
        self.last_refreshed_at: datetime | None = None
        self.last_error: str | None = None

    async def refresh(self, client: CalendarClient, *, now: datetime) -> None:
        try:
            ranges = await client.list_busy(
                start=now, end=now + timedelta(days=REFRESH_WINDOW_DAYS)
            )
        except Exception as exc:  # noqa: BLE001 - keep serving the last good snapshot
            self.last_error = str(exc)
            logger.warning(f"Calendar busy-time refresh failed, serving last snapshot: {exc}")
            return
        self._ranges = ranges
        self.last_refreshed_at = now
        self.last_error = None

    def busy_ranges(self) -> list[tuple[datetime, datetime]]:
        return list(self._ranges)

    @property
    def stale(self) -> bool:
        """True once a refresh has failed - not merely "never refreshed
        yet," since an empty, never-refreshed cache is the normal state
        right after a restart, not an error condition."""
        return self.last_error is not None


# A single process-wide cache, read directly by app/booking.py - the same
# global-resource pattern app/db.py's `engine` already uses, rather than
# threading a cache object through every booking call.
busy_time_cache = BusyTimeCache()
