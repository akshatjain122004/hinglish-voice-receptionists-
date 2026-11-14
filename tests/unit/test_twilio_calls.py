"""BUILD_PLAN 8.5/8.6: `app/twilio_calls.py`'s REST helpers - hanging up or
redirecting a live call. Both are best-effort: a failed POST is logged, never
raised, since the call is already ending (or the forward attempt failed)
regardless of whether we retry."""

from __future__ import annotations

import httpx
import pytest
import respx

from app import twilio_calls

CALL_URL = "https://api.twilio.com/2010-04-01/Accounts/AC123/Calls/CA123.json"


@pytest.mark.asyncio
@respx.mock
async def test_hang_up_posts_status_completed_with_basic_auth():
    route = respx.post(CALL_URL).mock(
        return_value=httpx.Response(200, json={"status": "completed"})
    )

    await twilio_calls.hang_up("CA123", account_sid="AC123", auth_token="secret-token")

    assert route.called
    request = route.calls.last.request
    assert request.headers["Authorization"].startswith("Basic ")
    assert request.read() == b"Status=completed"


@pytest.mark.asyncio
@respx.mock
async def test_redirect_to_dial_posts_dial_twiml():
    route = respx.post(CALL_URL).mock(
        return_value=httpx.Response(200, json={"status": "in-progress"})
    )

    await twilio_calls.redirect_to_dial(
        "CA123", "+919829000000", account_sid="AC123", auth_token="secret-token"
    )

    assert route.called
    body = route.calls.last.request.read().decode()
    assert "Twiml=" in body
    assert "%2B919829000000" in body  # "+919829000000" <Dial> target, URL-encoded


@pytest.mark.asyncio
@respx.mock
async def test_hang_up_logs_and_does_not_raise_on_http_failure():
    respx.post(CALL_URL).mock(return_value=httpx.Response(500, text="server error"))

    await twilio_calls.hang_up("CA123", account_sid="AC123", auth_token="secret-token")  # no raise


@pytest.mark.asyncio
@respx.mock
async def test_hang_up_logs_and_does_not_raise_on_network_error():
    respx.post(CALL_URL).mock(side_effect=httpx.ConnectError("boom"))

    await twilio_calls.hang_up("CA123", account_sid="AC123", auth_token="secret-token")  # no raise
