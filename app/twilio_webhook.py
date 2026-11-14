"""Twilio voice-webhook logic (BUILD_PLAN 8.1), kept separate from
`app/server.py`'s FastAPI routes so the TwiML/signature logic is plain
functions, not bound to request/response objects - same split as
`app/webhook.py` for the WhatsApp webhook."""

from __future__ import annotations

import xml.etree.ElementTree as ET


def build_voice_twiml(public_base_url: str) -> str:
    """TwiML for `/twilio/voice`: tells Twilio to open a bidirectional
    Media Stream to `/ws/twilio`. `<Connect><Stream>`, not `<Start><Stream>`
    - the bot's TTS audio has to flow back to the caller too, and
    `<Start><Stream>` is listen-only.

    The `from_number`/`to_number` `<Parameter>`s use Twilio's own
    `{{From}}`/`{{To}}` template syntax, which Twilio substitutes with the
    real call's values before opening the stream. Twilio's Media Stream
    `start` event doesn't carry the caller's number on its own - without
    these, the bot would never learn who's calling (BUILD_PLAN 8.4 reads
    them back out of `call_data.from_number`/`.to_number`)."""
    stream_url = (
        public_base_url.rstrip("/").replace("https://", "wss://", 1).replace("http://", "ws://", 1)
        + "/ws/twilio"
    )

    response = ET.Element("Response")
    connect = ET.SubElement(response, "Connect")
    stream = ET.SubElement(connect, "Stream", url=stream_url)
    ET.SubElement(stream, "Parameter", name="from_number", value="{{From}}")
    ET.SubElement(stream, "Parameter", name="to_number", value="{{To}}")

    return '<?xml version="1.0" encoding="UTF-8"?>' + ET.tostring(response, encoding="unicode")
