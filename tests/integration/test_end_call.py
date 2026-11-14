"""BUILD_PLAN 8.5: `hang_up_if_telephony` is the gate `end_call()` (the 5.3
silence-timeout hook) uses to decide whether there's a real phone call to
hang up via Twilio's REST API, or just a browser WorkerRunner to cancel."""

from __future__ import annotations

import httpx
import pytest
import respx
from pipecat.runner.types import CallData

from app.voice_bot import hang_up_if_telephony

CALL_URL = "https://api.twilio.com/2010-04-01/Accounts/AC123/Calls/CA123.json"


@pytest.mark.asyncio
@respx.mock
async def test_hangs_up_the_real_call_when_call_data_is_present():
    route = respx.post(CALL_URL).mock(
        return_value=httpx.Response(200, json={"status": "completed"})
    )

    await hang_up_if_telephony(
        CallData(call_id="CA123", stream_id="MZ123"),
        account_sid="AC123",
        auth_token="secret-token",
    )

    assert route.called


@pytest.mark.asyncio
@respx.mock
async def test_no_call_data_means_a_browser_call_no_rest_call_made():
    route = respx.post(CALL_URL).mock(return_value=httpx.Response(200))

    await hang_up_if_telephony(None, account_sid="AC123", auth_token="secret-token")

    assert not route.called


@pytest.mark.asyncio
@respx.mock
async def test_call_data_without_a_call_id_makes_no_rest_call():
    route = respx.post(CALL_URL).mock(return_value=httpx.Response(200))

    await hang_up_if_telephony(
        CallData(stream_id="MZ123"), account_sid="AC123", auth_token="secret-token"
    )

    assert not route.called
