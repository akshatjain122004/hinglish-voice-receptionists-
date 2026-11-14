"""BUILD_PLAN 8.6: `should_forward_to_human` gates whether a live Twilio
call gets forwarded to the clinic's phone, or just falls back to
`transfer_to_human`'s existing, unconditional `CallbackRequest` logging
(the 5.9 take-a-message flow) - forwarding needs all of: the right tool,
a successful result, a real Twilio call, and the clinic actually open."""

from __future__ import annotations

from datetime import datetime

from pipecat.runner.types import CallData

from app.booking import IST
from app.voice_bot import should_forward_to_human

# 2026-11-10 is a Monday, within the clinic's 10:00-20:00 hours.
OPEN_NOW = datetime(2026, 11, 10, 12, 0, tzinfo=IST)
# 2026-11-10 21:00 - after closing.
AFTER_HOURS = datetime(2026, 11, 10, 21, 0, tzinfo=IST)

TWILIO_CALL = CallData(call_id="CA123", stream_id="MZ123")
OK_RESULT = {"ok": True, "callback_requested": True}
FAILED_RESULT = {"ok": False, "error": "bad input"}


def test_forwards_when_everything_lines_up():
    assert should_forward_to_human("transfer_to_human", OK_RESULT, TWILIO_CALL, now=OPEN_NOW)


def test_does_not_forward_a_different_tool():
    assert not should_forward_to_human("book_appointment", OK_RESULT, TWILIO_CALL, now=OPEN_NOW)


def test_does_not_forward_a_failed_tool_call():
    assert not should_forward_to_human(
        "transfer_to_human", FAILED_RESULT, TWILIO_CALL, now=OPEN_NOW
    )


def test_does_not_forward_a_browser_call():
    assert not should_forward_to_human("transfer_to_human", OK_RESULT, None, now=OPEN_NOW)


def test_does_not_forward_telephony_without_a_call_id():
    no_call_id = CallData(stream_id="MZ123")
    assert not should_forward_to_human("transfer_to_human", OK_RESULT, no_call_id, now=OPEN_NOW)


def test_does_not_forward_after_hours():
    assert not should_forward_to_human("transfer_to_human", OK_RESULT, TWILIO_CALL, now=AFTER_HOURS)
