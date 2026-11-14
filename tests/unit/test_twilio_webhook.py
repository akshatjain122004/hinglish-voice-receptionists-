"""BUILD_PLAN 8.7: `verify_signature`'s pure HMAC-SHA1 logic, independent of
the FastAPI route - `tests/integration/test_twilio_signature.py` covers the
`/twilio/voice` endpoint wiring itself."""

from __future__ import annotations

import base64
import hashlib
import hmac

from app import twilio_webhook


def _sign(url: str, params: dict[str, str], auth_token: str) -> str:
    data = url + "".join(f"{key}{params[key]}" for key in sorted(params))
    digest = hmac.new(auth_token.encode(), data.encode(), hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


def test_accepts_a_correctly_computed_signature():
    url = "https://example.com/twilio/voice"
    params = {"CallSid": "CA123", "From": "+919829012345"}
    signature = _sign(url, params, "secret-token")

    assert twilio_webhook.verify_signature(url, params, signature, "secret-token")


def test_rejects_a_tampered_param():
    url = "https://example.com/twilio/voice"
    signature = _sign(url, {"CallSid": "CA123"}, "secret-token")

    assert not twilio_webhook.verify_signature(url, {"CallSid": "CA999"}, signature, "secret-token")


def test_rejects_the_wrong_auth_token():
    url = "https://example.com/twilio/voice"
    params = {"CallSid": "CA123"}
    signature = _sign(url, params, "secret-token")

    assert not twilio_webhook.verify_signature(url, params, signature, "wrong-token")


def test_rejects_a_missing_signature():
    url = "https://example.com/twilio/voice"
    assert not twilio_webhook.verify_signature(url, {"CallSid": "CA123"}, "", "secret-token")


def test_params_are_sorted_by_key_before_signing():
    url = "https://example.com/twilio/voice"
    params = {"To": "+919829000000", "From": "+919829012345", "CallSid": "CA123"}
    signature = _sign(url, params, "secret-token")

    # Same params, built/inserted in a different order - must still verify,
    # since Twilio's algorithm sorts by key before signing.
    reordered = {"CallSid": "CA123", "To": "+919829000000", "From": "+919829012345"}
    assert twilio_webhook.verify_signature(url, reordered, signature, "secret-token")
