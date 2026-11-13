"""app.whatsapp.send_template (BUILD_PLAN 6.3) is the only thing allowed to
call the WhatsApp Cloud API, and only the outbox worker (app/outbox.py)
calls it — never a tool directly — so a WhatsApp failure can only ever
retry/fail a queued row, never block or unwind a booking (CLAUDE.md rule 4).
"""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from app.db import NotificationOutbox
from app.whatsapp import (
    MAX_ATTEMPTS,
    WhatsAppSendError,
    _format_date_time,
    build_outbox_sender,
    send_template,
)

MESSAGES_URL = "https://graph.facebook.com/v21.0/123456/messages"

PARAMS = {
    "patient_name": "Ravi",
    "service": "cleaning",
    "date": "10 Nov",
    "time": "5:30 PM",
}


async def _fake_sleep(seconds: float) -> None:
    pass


@pytest.mark.asyncio
@respx.mock
async def test_sends_correct_payload_and_returns_message_id():
    route = respx.post(MESSAGES_URL).mock(
        return_value=httpx.Response(200, json={"messages": [{"id": "wamid.ABC123"}]})
    )

    message_id = await send_template(
        "+919829012345",
        "appointment_confirmation",
        PARAMS,
        token="fake-token",
        phone_number_id="123456",
        sleep=_fake_sleep,
    )

    assert message_id == "wamid.ABC123"
    assert route.call_count == 1
    sent = route.calls.last.request
    assert sent.headers["Authorization"] == "Bearer fake-token"
    payload = json.loads(sent.content)
    assert payload["messaging_product"] == "whatsapp"
    assert payload["to"] == "+919829012345"
    assert payload["template"]["name"] == "appointment_confirmation"
    body_params = payload["template"]["components"][0]["parameters"]
    assert [p["text"] for p in body_params] == ["Ravi", "cleaning", "10 Nov", "5:30 PM"]


@pytest.mark.asyncio
@respx.mock
async def test_retries_on_server_error_then_succeeds():
    route = respx.post(MESSAGES_URL).mock(
        side_effect=[
            httpx.Response(500),
            httpx.Response(500),
            httpx.Response(200, json={"messages": [{"id": "wamid.XYZ"}]}),
        ]
    )
    sleeps: list[float] = []

    async def recording_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    message_id = await send_template(
        "+919829012345",
        "appointment_confirmation",
        PARAMS,
        token="fake-token",
        phone_number_id="123456",
        sleep=recording_sleep,
    )

    assert message_id == "wamid.XYZ"
    assert route.call_count == 3
    assert sleeps == [1.0, 2.0]  # exponential backoff, no sleep after the final attempt


@pytest.mark.asyncio
@respx.mock
async def test_raises_after_exhausting_all_attempts():
    route = respx.post(MESSAGES_URL).mock(return_value=httpx.Response(500))

    with pytest.raises(WhatsAppSendError):
        await send_template(
            "+919829012345",
            "appointment_confirmation",
            PARAMS,
            token="fake-token",
            phone_number_id="123456",
            sleep=_fake_sleep,
        )

    assert route.call_count == MAX_ATTEMPTS


@pytest.mark.asyncio
@respx.mock
async def test_unknown_template_raises_without_any_http_call():
    route = respx.post(MESSAGES_URL).mock(return_value=httpx.Response(200))

    with pytest.raises(ValueError):
        await send_template(
            "+919829012345",
            "not_a_real_template",
            PARAMS,
            token="fake-token",
            phone_number_id="123456",
            sleep=_fake_sleep,
        )

    assert route.call_count == 0


class TestFormatDateTime:
    """BUILD_PLAN 6.4: an outbox row's payload stores `start` as the
    appointment's own ISO timestamp (booking.py's `_notification_payload`),
    not pre-split date/time strings — this is where that split happens, once,
    for every template."""

    def test_splits_iso_start_into_written_date_and_12h_time(self):
        date_str, time_str = _format_date_time("2026-11-10T17:30:00+05:30")
        assert date_str == "10 Nov"
        assert time_str == "5:30 PM"

    def test_strips_leading_zero_from_single_digit_hour(self):
        _, time_str = _format_date_time("2026-11-10T09:05:00+05:30")
        assert time_str == "9:05 AM"

    def test_keeps_two_digit_hour_as_is(self):
        _, time_str = _format_date_time("2026-11-10T10:05:00+05:30")
        assert time_str == "10:05 AM"


class TestBuildOutboxSender:
    """BUILD_PLAN 6.4: the glue between a generic `NotificationOutbox` row
    (app/outbox.py, WhatsApp-agnostic) and the specific `send_template` call
    it should trigger — the outbox worker itself never needs to know this
    mapping exists."""

    def _row(self, kind: str) -> NotificationOutbox:
        return NotificationOutbox(
            kind=kind,
            appointment_id=1,
            payload_json=json.dumps(
                {
                    "patient_name": "Ravi",
                    "phone": "+919829012345",
                    "service": "cleaning",
                    "start": "2026-11-10T17:30:00+05:30",
                }
            ),
        )

    @pytest.mark.asyncio
    @respx.mock
    async def test_confirmation_sends_the_confirmation_template(self):
        respx.post(MESSAGES_URL).mock(
            return_value=httpx.Response(200, json={"messages": [{"id": "wamid.1"}]})
        )
        sender = build_outbox_sender(token="fake-token", phone_number_id="123456")

        await sender(self._row("confirmation"))

        sent = respx.calls.last.request
        payload = json.loads(sent.content)
        assert payload["to"] == "+919829012345"
        assert payload["template"]["name"] == "appointment_confirmation"
        body_params = payload["template"]["components"][0]["parameters"]
        assert [p["text"] for p in body_params] == ["Ravi", "cleaning", "10 Nov", "5:30 PM"]

    @pytest.mark.asyncio
    @respx.mock
    async def test_stamps_the_row_with_metas_message_id_on_success(self):
        """6.6: the delivery-status webhook looks a row up by this id —
        nothing else ties a NotificationOutbox row to a WhatsApp message."""
        respx.post(MESSAGES_URL).mock(
            return_value=httpx.Response(200, json={"messages": [{"id": "wamid.ABC123"}]})
        )
        sender = build_outbox_sender(token="fake-token", phone_number_id="123456")
        row = self._row("confirmation")

        await sender(row)

        assert row.whatsapp_message_id == "wamid.ABC123"

    @pytest.mark.asyncio
    @respx.mock
    async def test_cancellation_sends_the_cancelled_template(self):
        respx.post(MESSAGES_URL).mock(
            return_value=httpx.Response(200, json={"messages": [{"id": "wamid.2"}]})
        )
        sender = build_outbox_sender(token="fake-token", phone_number_id="123456")

        await sender(self._row("cancellation"))

        payload = json.loads(respx.calls.last.request.content)
        assert payload["template"]["name"] == "appointment_cancelled"

    @pytest.mark.asyncio
    @respx.mock
    async def test_reminder_sends_the_reminder_template(self):
        """Regression: KIND_TO_TEMPLATE had no "reminder" entry at all until
        this was added — `build_outbox_sender` raised KeyError for every
        reminder, silently swallowed by send_pending's broad except Exception
        (caught by tests/integration/test_reminder_tick.py, not by any
        per-module test, since every other test here only exercised
        confirmation/cancellation/rescheduled)."""
        respx.post(MESSAGES_URL).mock(
            return_value=httpx.Response(200, json={"messages": [{"id": "wamid.5"}]})
        )
        sender = build_outbox_sender(token="fake-token", phone_number_id="123456")

        await sender(self._row("reminder"))

        payload = json.loads(respx.calls.last.request.content)
        assert payload["template"]["name"] == "appointment_reminder"

    @pytest.mark.asyncio
    @respx.mock
    async def test_rescheduled_reuses_the_confirmation_template(self):
        """6.2's decision: no separate appointment_rescheduled template."""
        respx.post(MESSAGES_URL).mock(
            return_value=httpx.Response(200, json={"messages": [{"id": "wamid.3"}]})
        )
        sender = build_outbox_sender(token="fake-token", phone_number_id="123456")

        await sender(self._row("rescheduled"))

        payload = json.loads(respx.calls.last.request.content)
        assert payload["template"]["name"] == "appointment_confirmation"

    @pytest.mark.asyncio
    @respx.mock
    async def test_forwards_sleep_so_callers_can_avoid_real_delays(self):
        """`send_template`'s own backoff defaults to real `asyncio.sleep` —
        callers that drive many sends in a test (e.g.
        tests/integration/test_whatsapp_hooks.py) need to override it."""
        respx.post(MESSAGES_URL).mock(
            side_effect=[
                httpx.Response(500),
                httpx.Response(200, json={"messages": [{"id": "wamid.4"}]}),
            ]
        )
        sleeps: list[float] = []

        async def recording_sleep(seconds: float) -> None:
            sleeps.append(seconds)

        sender = build_outbox_sender(
            token="fake-token", phone_number_id="123456", sleep=recording_sleep
        )

        await sender(self._row("confirmation"))

        assert sleeps == [1.0]
