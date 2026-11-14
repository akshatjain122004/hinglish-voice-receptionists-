"""BUILD_PLAN 8.4: the caller's real phone number reaches the session on a
Twilio call (normalised to E.164), while a browser call keeps today's
placeholder/dev-phone fallback - `run_bot()` computes
`caller_phone_from_call_data(runner_args.call_data) or resolve_caller_phone(...)`,
so whenever `call_data` carries a usable number, the placeholder is never
reached at all (`or` short-circuits)."""

from __future__ import annotations

from pipecat.runner.types import CallData

from app.voice_bot import caller_phone_from_call_data


class TestCallerPhoneFromCallData:
    def test_no_call_data_means_a_browser_call(self):
        assert caller_phone_from_call_data(None) is None

    def test_normalises_twilios_e164_from_number(self):
        call_data = CallData(from_number="+919829012345")
        assert caller_phone_from_call_data(call_data) == "+919829012345"

    def test_normalises_a_bare_ten_digit_number(self):
        call_data = CallData(from_number="9829012345")
        assert caller_phone_from_call_data(call_data) == "+919829012345"

    def test_missing_from_number_falls_back_to_none(self):
        call_data = CallData(call_id="CA123", stream_id="MZ123")
        assert caller_phone_from_call_data(call_data) is None

    def test_blocked_caller_id_falls_back_to_none_instead_of_raising(self):
        call_data = CallData(from_number="anonymous")
        assert caller_phone_from_call_data(call_data) is None
