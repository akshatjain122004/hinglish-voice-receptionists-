"""BUILD_PLAN 8.2: confirms Twilio's 8 kHz mu-law Media Stream audio format
round-trips through pipecat's `TwilioFrameSerializer` into PCM at the
pipeline's sample rate. `app/voice_bot.py`'s "twilio" transport entry relies
on pipecat to build and wire this serializer itself - this test checks the
audio-format assumption it's relying on, not our own code."""

from __future__ import annotations

import audioop
import base64
import json
from types import SimpleNamespace

import pytest
from pipecat.frames.frames import InputAudioRawFrame
from pipecat.serializers.twilio import TwilioFrameSerializer


def _twilio_media_event(ulaw_bytes: bytes) -> str:
    return json.dumps(
        {
            "event": "media",
            "streamSid": "MZ123",
            "media": {"payload": base64.b64encode(ulaw_bytes).decode("ascii")},
        }
    )


def _make_serializer() -> TwilioFrameSerializer:
    return TwilioFrameSerializer(
        stream_sid="MZ123",
        call_sid="CA123",
        account_sid="AC123",
        auth_token="test-token",
        # Pipeline rate matches Twilio's own rate, so no resampling happens -
        # the mu-law<->PCM conversion is exactly 1 byte in : 2 bytes out.
        params=TwilioFrameSerializer.InputParams(sample_rate=8000),
    )


@pytest.mark.asyncio
async def test_8khz_mulaw_media_event_deserializes_to_pcm_at_pipeline_rate():
    serializer = _make_serializer()
    await serializer.setup(SimpleNamespace(audio_in_sample_rate=8000))

    # 160 samples = 20ms of 16-bit PCM at 8kHz, one Twilio media frame's worth.
    pcm_in = b"\x10\x00" * 160
    ulaw_in = audioop.lin2ulaw(pcm_in, 2)

    frame = await serializer.deserialize(_twilio_media_event(ulaw_in))

    assert isinstance(frame, InputAudioRawFrame)
    assert frame.sample_rate == 8000
    assert frame.num_channels == 1
    assert len(frame.audio) == len(pcm_in)


@pytest.mark.asyncio
async def test_non_media_events_deserialize_to_none():
    serializer = _make_serializer()
    await serializer.setup(SimpleNamespace(audio_in_sample_rate=8000))

    assert await serializer.deserialize(json.dumps({"event": "start"})) is None
