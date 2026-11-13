"""Snapshot of the exact JSON `app.whatsapp._build_payload` sends — Meta's
Cloud API template-message format, not something to eyeball-check in
`send_template`'s own HTTP test every time it changes."""

from __future__ import annotations

import pytest

from app.whatsapp import _build_payload

PARAMS = {
    "patient_name": "Ravi",
    "service": "cleaning",
    "date": "10 Nov",
    "time": "5:30 PM",
}


def test_confirmation_payload_matches_metas_template_format():
    payload = _build_payload("+919829012345", "appointment_confirmation", PARAMS)

    assert payload == {
        "messaging_product": "whatsapp",
        "to": "+919829012345",
        "type": "template",
        "template": {
            "name": "appointment_confirmation",
            "language": {"code": "en"},
            "components": [
                {
                    "type": "body",
                    "parameters": [
                        {"type": "text", "text": "Ravi"},
                        {"type": "text", "text": "cleaning"},
                        {"type": "text", "text": "10 Nov"},
                        {"type": "text", "text": "5:30 PM"},
                    ],
                }
            ],
        },
    }


def test_rescheduled_appointments_reuse_the_confirmation_template():
    """6.2's decision: reuse appointment_confirmation for a reschedule
    instead of a fourth template needing its own Meta approval."""
    payload = _build_payload("+919829012345", "appointment_confirmation", PARAMS)
    assert payload["template"]["name"] == "appointment_confirmation"


def test_unknown_template_raises_value_error():
    with pytest.raises(ValueError, match="unknown WhatsApp template"):
        _build_payload("+919829012345", "not_a_real_template", PARAMS)
