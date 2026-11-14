"""BUILD_PLAN 8.7: `/twilio/voice` rejects requests that don't carry a valid
Twilio signature. `test_twiml.py` covers the happy path (correctly signed);
this file is the signature-rejection cases themselves."""

from __future__ import annotations

import base64
import hashlib
import hmac

from fastapi.testclient import TestClient

VOICE_URL = "https://clinic.example.trycloudflare.com/twilio/voice"


def _client() -> TestClient:
    from app.server import app

    return TestClient(app)


def _sign(url: str, params: dict[str, str], auth_token: str) -> str:
    data = url + "".join(f"{key}{params[key]}" for key in sorted(params))
    digest = hmac.new(auth_token.encode(), data.encode(), hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


def _setup(monkeypatch) -> None:
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://clinic.example.trycloudflare.com")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "test-auth-token")


def test_missing_signature_header_is_rejected(monkeypatch):
    _setup(monkeypatch)

    response = _client().post("/twilio/voice")

    assert response.status_code == 403


def test_wrong_signature_is_rejected(monkeypatch):
    _setup(monkeypatch)

    response = _client().post("/twilio/voice", headers={"X-Twilio-Signature": "not-the-real-one"})

    assert response.status_code == 403


def test_signature_computed_with_the_wrong_auth_token_is_rejected(monkeypatch):
    _setup(monkeypatch)
    signature = _sign(VOICE_URL, {}, "some-other-token")

    response = _client().post("/twilio/voice", headers={"X-Twilio-Signature": signature})

    assert response.status_code == 403


def test_valid_signature_with_post_params_is_accepted(monkeypatch):
    _setup(monkeypatch)
    params = {"CallSid": "CA123", "From": "+919829012345", "To": "+919829000000"}
    signature = _sign(VOICE_URL, params, "test-auth-token")

    response = _client().post(
        "/twilio/voice", data=params, headers={"X-Twilio-Signature": signature}
    )

    assert response.status_code == 200


def test_tampering_with_a_signed_param_is_rejected(monkeypatch):
    _setup(monkeypatch)
    signed_params = {"CallSid": "CA123"}
    signature = _sign(VOICE_URL, signed_params, "test-auth-token")

    # Same signature, different body - must not verify.
    response = _client().post(
        "/twilio/voice",
        data={"CallSid": "CA999"},
        headers={"X-Twilio-Signature": signature},
    )

    assert response.status_code == 403
