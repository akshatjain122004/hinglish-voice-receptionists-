"""BUILD_PLAN 8.1: `/twilio/voice` returns TwiML opening a bidirectional
Media Stream to `/ws/twilio`, carrying the caller's number through as a
custom `<Parameter>` (BUILD_PLAN 8.4 reads it back out). Requests here
carry a valid Twilio signature (BUILD_PLAN 8.7 added that check) -
`test_twilio_signature.py` covers the signature-rejection cases."""

from __future__ import annotations

import base64
import hashlib
import hmac
import xml.etree.ElementTree as ET

from fastapi.testclient import TestClient

from app import twilio_webhook


def _client() -> TestClient:
    from app.server import app

    return TestClient(app)


def _sign(url: str, auth_token: str) -> str:
    """Twilio's signature for a request with no POST params - computed
    independently of `app.twilio_webhook.verify_signature` so this test
    doesn't just check the implementation against itself."""
    digest = hmac.new(auth_token.encode(), url.encode(), hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


def test_twilio_voice_returns_twiml_with_the_stream_url(monkeypatch):
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://clinic.example.trycloudflare.com")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "test-auth-token")
    url = "https://clinic.example.trycloudflare.com/twilio/voice"

    response = _client().post(
        "/twilio/voice", headers={"X-Twilio-Signature": _sign(url, "test-auth-token")}
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/xml")
    root = ET.fromstring(response.text)
    stream = root.find("./Connect/Stream")
    assert stream is not None
    assert stream.get("url") == "wss://clinic.example.trycloudflare.com/ws/twilio"


class TestBuildVoiceTwiml:
    """Pure XML generation, tested directly - the FastAPI test above covers
    the endpoint wiring, this covers the TwiML shape itself."""

    def test_uses_connect_stream_not_start_stream(self):
        xml = twilio_webhook.build_voice_twiml("https://example.com")
        root = ET.fromstring(xml)
        assert root.find("./Connect/Stream") is not None
        assert root.find("./Start") is None

    def test_carries_from_and_to_as_twilio_template_parameters(self):
        xml = twilio_webhook.build_voice_twiml("https://example.com")
        root = ET.fromstring(xml)
        params = {p.get("name"): p.get("value") for p in root.findall("./Connect/Stream/Parameter")}
        assert params == {"from_number": "{{From}}", "to_number": "{{To}}"}

    def test_converts_https_base_url_to_a_wss_stream_url(self):
        xml = twilio_webhook.build_voice_twiml("https://example.com/")
        root = ET.fromstring(xml)
        assert root.find("./Connect/Stream").get("url") == "wss://example.com/ws/twilio"

    def test_converts_http_base_url_to_a_ws_stream_url(self):
        xml = twilio_webhook.build_voice_twiml("http://localhost:8000")
        root = ET.fromstring(xml)
        assert root.find("./Connect/Stream").get("url") == "ws://localhost:8000/ws/twilio"
