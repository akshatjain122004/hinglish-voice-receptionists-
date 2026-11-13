"""BUILD_PLAN 6.6: the WhatsApp delivery-status webhook — Meta's GET
verification handshake, and the POST that reports what happened to a
message we sent (sent/delivered/read/failed), matched back to our own
`NotificationOutbox` row by the `whatsapp_message_id` 6.4 stamps on send."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlmodel import select

from app import webhook
from app.db import NotificationOutbox, get_session


def _client() -> TestClient:
    from app.server import app

    return TestClient(app)


def test_verification_handshake_echoes_challenge_when_token_matches(db, monkeypatch):
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", "secret-verify-token")
    response = _client().get(
        "/whatsapp/webhook",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "secret-verify-token",
            "hub.challenge": "1234567",
        },
    )

    assert response.status_code == 200
    assert response.text == "1234567"


def test_verification_handshake_rejects_wrong_token(db, monkeypatch):
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", "secret-verify-token")
    response = _client().get(
        "/whatsapp/webhook",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "wrong-token",
            "hub.challenge": "1234567",
        },
    )

    assert response.status_code == 403


STATUS_PAYLOAD = {
    "entry": [
        {
            "changes": [
                {
                    "field": "messages",
                    "value": {
                        "statuses": [
                            {"id": "wamid.ABC123", "status": "delivered"},
                        ]
                    },
                }
            ]
        }
    ]
}


def test_status_update_is_stored_against_the_matching_outbox_row(db):
    with get_session() as session:
        row = NotificationOutbox(
            kind="confirmation",
            appointment_id=1,
            payload_json="{}",
            status="sent",
            whatsapp_message_id="wamid.ABC123",
        )
        session.add(row)
        session.commit()

    response = _client().post("/whatsapp/webhook", json=STATUS_PAYLOAD)

    assert response.status_code == 200
    with get_session() as session:
        saved = session.exec(
            select(NotificationOutbox).where(
                NotificationOutbox.whatsapp_message_id == "wamid.ABC123"
            )
        ).one()
    assert saved.delivery_status == "delivered"


def test_status_update_for_unknown_message_id_is_a_no_op(db):
    response = _client().post("/whatsapp/webhook", json=STATUS_PAYLOAD)

    assert response.status_code == 200  # Meta expects 200 regardless, or it will retry forever


class TestExtractStatuses:
    """Pure parsing, tested directly — the FastAPI tests above cover the
    endpoint wiring, this covers every shape of Meta's payload."""

    def test_extracts_id_and_status_from_a_well_formed_payload(self):
        assert webhook.extract_statuses(STATUS_PAYLOAD) == [
            {"message_id": "wamid.ABC123", "status": "delivered"}
        ]

    def test_empty_payload_extracts_nothing(self):
        assert webhook.extract_statuses({}) == []

    def test_entry_with_no_statuses_extracts_nothing(self):
        payload = {"entry": [{"changes": [{"field": "messages", "value": {}}]}]}
        assert webhook.extract_statuses(payload) == []
