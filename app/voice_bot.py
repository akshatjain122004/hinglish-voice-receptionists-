"""Bridges Pipecat's voice pipeline to the Phase 2/3 text agent.

The BUILD_PLAN's pipeline diagram is:

    transport.input -> Silero VAD -> Sarvam STT -> user aggregator
        -> LLM (with tools from Phase 2) -> Sarvam TTS
        -> transport.output -> assistant aggregator

`Agent` (app/agent.py) already *is* the "user aggregator -> LLM (with tools)"
step: it keeps per-session history and runs the tool-calling loop, tested
against a `FakeLLM` in Phase 2/3. `AgentProcessor` below is only the bridge
between Pipecat's STT/TTS frames and that existing, already-tested loop — it
must never reimplement tool-calling itself (see
tests/integration/test_voice_text_equivalence.py).
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiohttp
import yaml
from loguru import logger
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    Frame,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    TextFrame,
    TranscriptionFrame,
    TTSAudioRawFrame,
    TTSSpeakFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.audio.vad_processor import VADProcessor
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.runner.types import CallData, RunnerArguments
from pipecat.runner.utils import create_transport
from pipecat.services.sarvam.stt import SarvamSTTService
from pipecat.services.sarvam.tts import SarvamHttpTTSService
from pipecat.transports.base_transport import BaseTransport, TransportParams
from pipecat.transports.websocket.fastapi import FastAPIWebsocketParams
from pipecat.workers.runner import WorkerRunner

from app import calendar_sync, twilio_calls
from app.agent import Agent, SarvamLLMClient, fallback_message
from app.booking import IST, InvalidBookingError, clinic_phone, is_clinic_open, normalize_phone
from app.config import get_settings
from app.db import CallLog, get_session
from app.metrics import TurnTracker, ensure_file_sink
from app.speech import detect_lang, is_closing, normalise_for_speech
from app.stt_noise import is_noise

OnToolCall = Callable[[str, dict[str, Any], dict[str, Any]], None]
OnTurn = Callable[[str, str], None]
EndCall = Callable[[], Awaitable[None]]

# BUILD_PLAN 5.3: after this many seconds of the bot waiting (not thinking,
# not speaking) for the caller to say something, SilenceProcessor reprompts
# once, then ends the call after a second silent window of the same length.
SILENCE_TIMEOUT_SECS = 5.0
SILENCE_REPROMPT_TEXT = "Hello, kya aap line par hain?"
SILENCE_REPROMPT_TEXT_EN = "Hello, are you still there?"
SILENCE_GOODBYE_TEXT = "Theek hai, main call band kar rahi hoon. Dhanyavaad, alvida!"
SILENCE_GOODBYE_TEXT_EN = "Okay, I'll end the call now. Thank you, goodbye!"

# BUILD_PLAN 5.4: spoken when Agent.handle_turn()'s on_slow_tool fires (a
# single tool call running past app.agent.FILLER_THRESHOLD_SECS).
FILLER_TEXT = "Ek second, check karti hoon..."
FILLER_TEXT_EN = "One second, let me check..."


def _lang_text(lang: str, hi_text: str, en_text: str) -> str:
    """Picks between a Hindi/Hinglish and an English fixed phrase.

    Found during Phase 5's manual voice calls: FILLER_TEXT,
    SILENCE_REPROMPT_TEXT and SILENCE_GOODBYE_TEXT (and app.agent's
    FALLBACK_MESSAGE) were all spoken verbatim regardless of caller
    language - these are plain strings the LLM never touches, so the
    system-prompt language fix from 5.10 couldn't reach them.
    """
    return en_text if lang == "en" else hi_text


CLINIC_PATH = Path(__file__).resolve().parent.parent / "data" / "clinic.yaml"

# Trailing silence (seconds) Silero VAD waits before finalizing a stop.
# Pipecat's default is 0.2s -- too short for natural Hinglish speech: the
# Phase 4 live test showed a caller's "haan, kar do" land as two separate
# VAD-detected utterances 0.6s apart, so the agent only ever saw an isolated,
# unconfirmable "haan" fragment and escalated to a human instead of booking.
# 0.7s survives that gap with margin. See docs/architecture.md's Phase 5 note
# for the latency tradeoff and why this is provisional pending Phase 5's
# multi-person manual call check.
VAD_STOP_SECS = 0.7


def placeholder_caller_phone(session_id: str) -> str:
    """A valid-shaped but fake caller phone, deterministic per session.

    A browser WebRTC call has no real phone number (that arrives with
    Twilio in Phase 8), but `Agent` still needs *some* `caller_phone` —
    `book_appointment`/`cancel_appointment`/`reschedule_appointment` all
    require one (see `app.tools.PHONE_INJECTED_TOOLS`); without it, every
    one of those calls raises `TypeError: missing 1 required keyword-only
    argument: 'phone'`, which the agent retries until it exhausts its tool
    rounds and falls back to a generic error. Derived from the session id
    (not random) so two concurrent browser testers get different phones —
    `booking.py` keys cancel/reschedule by phone, so sharing one fixed
    placeholder would let one tester's session see another's appointment.
    """
    digest = hashlib.sha256(session_id.encode("utf-8")).hexdigest()
    digits = str(int(digest[:12], 16))[-10:].zfill(10)
    return f"+91{digits}"


def resolve_caller_phone(session_id: str, dev_caller_phone: str) -> str:
    """BUILD_PLAN 6.0c: a browser session's confirmation can only reach a
    real phone if `DEV_CALLER_PHONE` (your own WhatsApp-verified number) is
    set; otherwise keep using the Phase 4 placeholder."""
    return dev_caller_phone or placeholder_caller_phone(session_id)


async def hang_up_if_telephony(
    call_data: CallData | None, *, account_sid: str, auth_token: str
) -> None:
    """BUILD_PLAN 8.5: the real Twilio hang-up `end_call()` (5.3's silence
    hook) plugs in. A no-op for a browser call (no `call_data`) - cancelling
    the pipeline's `WorkerRunner` is already enough to tear that one down,
    there's no separate phone call to hang up."""
    if call_data is not None and call_data.call_id:
        await twilio_calls.hang_up(
            call_data.call_id, account_sid=account_sid, auth_token=auth_token
        )


def should_forward_to_human(
    name: str, result: dict[str, Any], call_data: CallData | None, *, now: datetime
) -> bool:
    """BUILD_PLAN 8.6: forward a live call to the clinic's phone only for a
    successful `transfer_to_human` call, on a real Twilio call (there's
    nothing to `<Dial>` on a browser session), while the clinic is actually
    open to take it. Otherwise the tool's own unconditional `CallbackRequest`
    logging is already the right fallback (5.9's take-a-message flow) -
    nothing extra to do here."""
    return (
        name == "transfer_to_human"
        and result.get("ok") is True
        and call_data is not None
        and bool(call_data.call_id)
        and is_clinic_open(now)
    )


# Tools whose success changes an appointment, so `app.booking` has just queued
# a "calendar" outbox row for it.
CALENDAR_SYNC_TOOLS = {"book_appointment", "cancel_appointment", "reschedule_appointment"}


def should_sync_calendar_now(name: str, result: dict[str, Any]) -> bool:
    """Only a *successful* book/cancel/reschedule queued a Calendar change."""
    return name in CALENDAR_SYNC_TOOLS and result.get("ok") is True


async def _sync_calendar_quietly() -> None:
    """Never raises: the appointment is already saved (CLAUDE.md rule 4), and
    a row that didn't go out stays `pending` for `app.server`'s 60s tick."""
    try:
        await calendar_sync.flush_calendar_outbox()
    except Exception:  # noqa: BLE001 - a background sync must never crash a call
        logger.exception("Immediate Google Calendar sync failed; the server tick will retry")


def schedule_calendar_sync(
    name: str, result: dict[str, Any], *, tasks: set[asyncio.Task]
) -> asyncio.Task | None:
    """Send a just-made booking change to Google Calendar right away, in the
    background - found 2026-12-15: with only `scripts/run_voice_bot.py`
    running, nothing flushed the calendar outbox at all, and even with the
    server up it could take up to its 60s tick. Not awaited, so the caller
    never waits on Google. `tasks` holds a reference until the task finishes
    (asyncio keeps only weak references to running tasks)."""
    if not should_sync_calendar_now(name, result):
        return None
    task = asyncio.create_task(_sync_calendar_quietly())
    tasks.add(task)
    task.add_done_callback(tasks.discard)
    return task


def caller_phone_from_call_data(call_data: CallData | None) -> str | None:
    """BUILD_PLAN 8.4: the real caller phone, for a Twilio call.

    `call_data.from_number` is populated from the `from_number` `<Parameter>`
    `app/twilio_webhook.py`'s TwiML carries on `<Stream>` (Twilio's Media
    Stream `start` event doesn't carry the caller's number on its own).
    Returns `None` for a browser call (no `call_data` at all) or a blocked/
    unparseable caller ID ("anonymous", empty) - callers get
    `resolve_caller_phone()`'s placeholder/dev-phone fallback instead, the
    same as today.
    """
    if call_data is None or not call_data.from_number:
        return None
    try:
        return normalize_phone(call_data.from_number)
    except InvalidBookingError:
        return None


@dataclass
class CallLogger:
    """Saves one call's transcript to `CallLog`, one turn at a time.

    `caller` is the real phone number on a Twilio call (BUILD_PLAN 8.4), or
    the WebRTC session id for a browser call, which has no phone number.
    """

    caller: str
    log_id: int | None = field(default=None, init=False)

    def start(self, *, now: datetime | None = None) -> None:
        with get_session() as session:
            entry = CallLog(caller=self.caller, started_at=now or datetime.now(UTC))
            session.add(entry)
            session.commit()
            session.refresh(entry)
            self.log_id = entry.id

    def record_turn(self, user_text: str, reply: str) -> None:
        if self.log_id is None:
            raise RuntimeError("CallLogger.record_turn called before start()")
        with get_session() as session:
            entry = session.get(CallLog, self.log_id)
            entry.transcript += f"Caller: {user_text}\nBot: {reply}\n"
            session.add(entry)
            session.commit()

    def end(self, outcome: str = "", *, now: datetime | None = None) -> None:
        if self.log_id is None:
            raise RuntimeError("CallLogger.end called before start()")
        with get_session() as session:
            entry = session.get(CallLog, self.log_id)
            if entry.ended_at is not None:
                # Already ended - e.g. SilenceProcessor's end_call() already
                # logged outcome="dropped" and is now tearing down the
                # transport, which would otherwise trigger the normal
                # on_client_disconnected handler's end() right after and
                # silently overwrite that outcome with the default "".
                return
            entry.ended_at = now or datetime.now(UTC)
            entry.outcome = outcome
            session.add(entry)
            session.commit()


class AgentProcessor(FrameProcessor):
    """Turns a final STT transcription into an `Agent` reply, as TTS text frames.

    One `AgentProcessor` serves one call: `session_id` is the key `Agent`
    uses to keep that call's conversation history separate from others.
    """

    def __init__(
        self,
        agent: Agent,
        *,
        session_id: str = "default",
        on_tool_call: OnToolCall | None = None,
        on_turn: OnTurn | None = None,
        turn_tracker: TurnTracker | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.agent = agent
        self.session_id = session_id
        self.on_tool_call = on_tool_call
        self.on_turn = on_turn
        self.turn_tracker = turn_tracker
        # Set True by an InterruptionFrame that arrives mid-turn (see below) and
        # reset at the start of every new turn. Only suppresses *speaking* -
        # handle_turn() itself is never cancelled (see the `frame.interruptible =
        # False` note below), so a tool call already decided on (e.g. a booking)
        # always finishes and lands in history even if the caller stops hearing it.
        self._interrupted = False
        # Updated on every real caller turn (see below); read by
        # build_pipeline()'s SilenceProcessor (via lang_provider) so the
        # silence reprompt/goodbye also matches the caller's language, even
        # though no new caller text exists at the moment it fires.
        self.last_caller_lang = "hi"
        # Updated on every real caller turn alongside last_caller_lang; read
        # by build_pipeline()'s SilenceProcessor (via closing_provider) so
        # it can skip arming its timer once after a reply to a turn that
        # sounds like the caller wrapping up - BUILD_PLAN 5.10's Phase 5
        # manual-call finding: every one of 9/9 calls that reached a clean
        # closing got a redundant "are you there?" right after it.
        self.last_turn_was_closing = False

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        if isinstance(frame, InterruptionFrame):
            self._interrupted = True
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, VADUserStoppedSpeakingFrame):
            if self.turn_tracker is not None:
                self.turn_tracker.mark_speech_end(frame.timestamp)
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, TranscriptionFrame) and not is_noise(frame.text):
            self._interrupted = False
            self.last_caller_lang = detect_lang(frame.text)
            self.last_turn_was_closing = is_closing(frame.text)

            # Never cancel a booking halfway (BUILD_PLAN 5.2's #1 concern):
            # Pipecat's default interruption handling cancels whatever task is
            # currently processing a frame in this processor. If the caller
            # starts talking again while handle_turn() is still mid-loop (e.g.
            # awaiting the LLM's next round right after a book_appointment tool
            # call already committed), a cancellation there would abandon that
            # tool's result before it's recorded in history, even though the
            # booking itself already happened. Marking this frame uninterruptible
            # (see Frame.interruptible's docstring - this is Pipecat's own
            # mechanism for exactly this, also used internally by its Flows
            # manager) keeps this processor's task running to natural
            # completion; `self._interrupted` above is what actually stops the
            # *speaking*, via the on_reply_chunk guard below.
            frame.interruptible = False

            if self.turn_tracker is not None:
                self.turn_tracker.mark_stt_final(time.time())

            await self.push_frame(LLMFullResponseStartFrame(), direction)

            # Turn-scoped: tracks whether any content chunk was streamed for *this*
            # turn. This is a different scope from the tool-call suppression gate
            # inside Agent.handle_turn() (saw_tool_call_delta), which is round-scoped
            # (reset every tool-calling round within a turn). Known gap this doesn't
            # fix: a turn that streams some preamble content in an early round and
            # then exhausts max_tool_rounds in a later round (hitting FALLBACK_MESSAGE
            # via the *normal* return path, not an exception) still won't have the
            # fallback message pushed here, since first_chunk_seen is already True -
            # same gap as before this change, only the exception case below is fixed.
            first_chunk_seen = False

            async def on_reply_chunk(chunk: str) -> None:
                nonlocal first_chunk_seen
                if self._interrupted:
                    # Drop remaining chunks after an interruption (BUILD_PLAN
                    # 5.2's #2 concern) - handle_turn() keeps running so its
                    # tool calls and history update still complete, but nothing
                    # more of this turn's reply reaches TTS once the caller has
                    # started talking again.
                    return
                if self.turn_tracker is not None and not first_chunk_seen:
                    self.turn_tracker.mark_llm_first_token(time.time())
                first_chunk_seen = True
                await self.push_frame(TextFrame(chunk), direction)

            async def on_slow_tool(lang: str) -> None:
                # BUILD_PLAN 5.4: a fixed phrase from code, not LLM-generated
                # content, so it's safe to speak even though this round
                # contains a tool call - the suppression gate above only ever
                # exists to stop *LLM* preambles from being spoken. Pushed as
                # a TTSSpeakFrame (bypasses the sentence aggregator - it would
                # otherwise sit waiting for punctuation that never arrives)
                # and skipped once the caller has already started talking
                # again, same reasoning as on_reply_chunk's guard. `lang` is
                # Agent.handle_turn()'s own detect_lang(user_text) for this
                # turn - see app.agent.fallback_message's docstring for why
                # this plain string needed its own language fix.
                if not self._interrupted:
                    text = _lang_text(lang, FILLER_TEXT, FILLER_TEXT_EN)
                    await self.push_frame(TTSSpeakFrame(text=text), direction)

            def on_usage(usage: dict[str, int]) -> None:
                # BUILD_PLAN 5.7a: the latest round's usage wins if a turn
                # has more than one (each tool-calling round has its own
                # trailer) - that's the round whose generation is what
                # llm_first_token/llm_latency_ms actually measured.
                if self.turn_tracker is not None:
                    self.turn_tracker.mark_usage(usage)

            turn_failed = False
            try:
                reply = await self.agent.handle_turn(
                    self.session_id,
                    frame.text,
                    on_tool_call=self.on_tool_call,
                    on_reply_chunk=on_reply_chunk,
                    on_slow_tool=on_slow_tool,
                    on_usage=on_usage,
                )
            except Exception:  # noqa: BLE001 - Sarvam's HTTP call is known-flaky
                # (httpx.ReadTimeout etc.); any exception here must still close out
                # the turn with a fallback, not propagate and leave TTS's turn
                # context open for the next caller turn.
                logger.exception("Agent.handle_turn failed mid-stream; falling back")
                reply = fallback_message(detect_lang(frame.text))
                turn_failed = True

            if (not first_chunk_seen or turn_failed) and not self._interrupted:
                # handle_turn() can return a reply (e.g. FALLBACK_MESSAGE, after
                # hitting max_tool_rounds) without ever streaming content through
                # on_reply_chunk - push it now so the caller still hears something.
                # Also pushed when handle_turn() raised mid-stream (turn_failed),
                # even if some chunks were already streamed before the failure.
                # Never pushed if the caller already started talking again
                # (self._interrupted) - same reasoning as the on_reply_chunk guard
                # above: don't start speaking a fresh reply over an interruption.
                if self.turn_tracker is not None and not first_chunk_seen:
                    self.turn_tracker.mark_llm_first_token(time.time())
                await self.push_frame(TextFrame(reply), direction)

            if self.on_turn is not None:
                self.on_turn(frame.text, reply)
            await self.push_frame(LLMFullResponseEndFrame(), direction)
            return

        await self.push_frame(frame, direction)


class BargeInProcessor(FrameProcessor):
    """Stops TTS immediately when the caller starts speaking.

    Sits right after `VADProcessor` in `build_pipeline()`. Pipecat's base
    `TTSService._handle_interruption()` (used by both the HTTP and WebSocket
    Sarvam TTS services) already resets text aggregation and drops
    queued/in-flight audio on receiving an `InterruptionFrame` - the only
    thing missing was something that actually broadcasts one when the caller
    starts talking, which is this processor's entire job. No new VAD tuning
    needed: `start_secs=0.2s` (Pipecat's Silero default, untouched by
    `VAD_STOP_SECS` above) already debounces a single-blip false trigger
    before `VADUserStartedSpeakingFrame` is even created.
    """

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, VADUserStartedSpeakingFrame):
            await self.broadcast_interruption()
        await self.push_frame(frame, direction)


class SilenceProcessor(FrameProcessor):
    """Reprompts after ~5s of silence, then ends the call after a second one.

    Placed after `AgentProcessor` and before `tts` in `build_pipeline()`: it
    needs `LLMFullResponseStartFrame`/`LLMFullResponseEndFrame` (pushed
    downstream by `AgentProcessor`) to know when a turn - including every TTS
    clip of a multi-sentence streamed reply, not just the first - has
    actually finished, and `BotStartedSpeakingFrame`/`BotStoppedSpeakingFrame`
    (emitted upstream *and* downstream by the base output transport, so they
    reach every earlier pipeline stage regardless of this processor's exact
    position) to know when the bot is actually making sound.

    The timer only ever starts on a `BotStoppedSpeakingFrame` that arrives
    while no turn is in progress - this is what keeps it from firing while
    the agent is thinking or running a slow tool (e.g. `answer_faq`'s
    embedding lookup), or during the gap between two TTS clips of the same
    streamed reply: both of those are "bot stopped speaking" moments that
    happen *before* `LLMFullResponseEndFrame`, so `_turn_in_progress` is still
    True and no timer starts.
    """

    def __init__(
        self,
        *,
        silence_timeout: float = SILENCE_TIMEOUT_SECS,
        reprompt_text: str | None = None,
        goodbye_text: str | None = None,
        lang_provider: Callable[[], str] | None = None,
        closing_provider: Callable[[], bool] | None = None,
        end_call: EndCall | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._silence_timeout = silence_timeout
        # An explicit reprompt_text/goodbye_text always wins (e.g. a test
        # pinning exact text); otherwise the language-matching text is
        # picked from lang_provider() each time the timer actually fires -
        # not once at construction - since the caller's language can change
        # between the processor being built and the timer firing.
        # lang_provider defaults to "hi" (unchanged behaviour) when not
        # given, same reasoning as app.agent.fallback_message.
        self._reprompt_text_override = reprompt_text
        self._goodbye_text_override = goodbye_text
        self._lang_provider = lang_provider or (lambda: "hi")
        # closing_provider defaults to "never closing" (unchanged behaviour)
        # - see app.speech.is_closing's docstring for why this skip exists.
        self._closing_provider = closing_provider or (lambda: False)
        self._end_call = end_call
        self._turn_in_progress = False
        self._reprompted = False
        self._timer_task: asyncio.Task | None = None

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        if isinstance(frame, LLMFullResponseStartFrame):
            self._turn_in_progress = True
            await self._cancel_timer()
        elif isinstance(frame, LLMFullResponseEndFrame):
            self._turn_in_progress = False
        elif isinstance(frame, BotStartedSpeakingFrame):
            await self._cancel_timer()
        elif isinstance(frame, BotStoppedSpeakingFrame):
            if not self._turn_in_progress and not self._closing_provider():
                await self._start_timer()
        elif isinstance(frame, VADUserStartedSpeakingFrame):
            # The caller proved they're on the line - any *future* silence
            # starts fresh from the first warning, not straight to goodbye.
            self._reprompted = False
            await self._cancel_timer()

        await self.push_frame(frame, direction)

    async def cleanup(self) -> None:
        await self._cancel_timer()
        await super().cleanup()

    async def _start_timer(self) -> None:
        await self._cancel_timer()
        self._timer_task = self.create_task(self._timer_handler())

    async def _cancel_timer(self) -> None:
        if self._timer_task is not None:
            await self.cancel_task(self._timer_task)
            self._timer_task = None

    async def _timer_handler(self) -> None:
        await asyncio.sleep(self._silence_timeout)
        self._timer_task = None
        if not self._reprompted:
            # First silent window: reprompt, then arm a second, identical
            # window - if the caller still says nothing, the *next* expiry
            # ends the call. Pushed as a TTSSpeakFrame, not through the LLM,
            # so it's never added to Agent's history (BUILD_PLAN 5.3).
            self._reprompted = True
            text = self._reprompt_text_override or _lang_text(
                self._lang_provider(), SILENCE_REPROMPT_TEXT, SILENCE_REPROMPT_TEXT_EN
            )
            await self.push_frame(TTSSpeakFrame(text=text), FrameDirection.DOWNSTREAM)
        else:
            text = self._goodbye_text_override or _lang_text(
                self._lang_provider(), SILENCE_GOODBYE_TEXT, SILENCE_GOODBYE_TEXT_EN
            )
            await self.push_frame(TTSSpeakFrame(text=text), FrameDirection.DOWNSTREAM)
            if self._end_call is not None:
                await self._end_call()


class TTSLatencyMarker(FrameProcessor):
    """Marks the first TTS audio byte of a turn, and logs the completed turn.

    Sits right after the TTS stage. Only the first `TTSAudioRawFrame` of the
    whole *turn* is marked - BUILD_PLAN 5.0b: resetting on every
    `TTSStartedFrame` (as this used to) re-arms on every TTS clip, and since
    5.1's streaming synthesizes sentence by sentence, a 3-sentence reply has
    3 `TTSStartedFrame`s, so it was logging (and counting, in
    `latency_report.py`) one "turn" per sentence instead of one per real
    turn. Resetting on `LLMFullResponseStartFrame` instead (pushed once per
    turn by `AgentProcessor`, win before any TTS clip) ties the reset to a
    turn boundary, not a clip boundary - first audio is what the caller
    actually waits for.
    """

    def __init__(
        self, turn_tracker: TurnTracker, *, session_id: str = "default", **kwargs: Any
    ) -> None:
        super().__init__(**kwargs)
        self.turn_tracker = turn_tracker
        self.session_id = session_id
        self._marked_this_turn = False

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        if isinstance(frame, LLMFullResponseStartFrame):
            self._marked_this_turn = False
        elif isinstance(frame, TTSAudioRawFrame) and not self._marked_this_turn:
            self._marked_this_turn = True
            self.turn_tracker.mark_tts_first_audio(time.time(), session_id=self.session_id)

        await self.push_frame(frame, direction)


def build_pipeline(
    transport: Any,
    agent: Agent,
    *,
    vad_analyzer: Any,
    stt: FrameProcessor,
    tts: FrameProcessor,
    session_id: str = "default",
    on_tool_call: OnToolCall | None = None,
    on_turn: OnTurn | None = None,
    turn_tracker: TurnTracker | None = None,
    end_call: EndCall | None = None,
) -> Pipeline:
    """Assembles the voice pipeline in the BUILD_PLAN's stage order.

    `BargeInProcessor` sits right after VAD (BUILD_PLAN 5.2), so a caller
    interruption is broadcast before STT/the agent/TTS ever see the frame
    that triggered it. `SilenceProcessor` (BUILD_PLAN 5.3) sits right after
    `AgentProcessor`, since it needs to see `LLMFullResponseStartFrame`/
    `LLMFullResponseEndFrame` to know when a turn is actually finished.
    `TTSLatencyMarker` is only added when `turn_tracker` is given, since it's
    the thing that needs one to do anything.
    """
    agent_processor = AgentProcessor(
        agent,
        session_id=session_id,
        on_tool_call=on_tool_call,
        on_turn=on_turn,
        turn_tracker=turn_tracker,
    )
    stages = [
        transport.input(),
        VADProcessor(vad_analyzer=vad_analyzer),
        BargeInProcessor(),
        stt,
        agent_processor,
        # lang_provider/closing_provider read agent_processor's attributes
        # live (not a snapshot) - BUILD_PLAN 5.10's Phase 5 manual-call
        # findings: the reprompt/goodbye are plain strings, so they need the
        # same caller-language matching the system prompt and
        # FALLBACK_MESSAGE/FILLER_TEXT already got, and skipping the
        # reprompt once after a closing-sounding turn (see
        # app.speech.is_closing) stops the redundant "are you there?" that
        # fired after every single call's own goodbye.
        SilenceProcessor(
            end_call=end_call,
            lang_provider=lambda: agent_processor.last_caller_lang,
            closing_provider=lambda: agent_processor.last_turn_was_closing,
        ),
        tts,
    ]
    if turn_tracker is not None:
        stages.append(TTSLatencyMarker(turn_tracker, session_id=session_id))
    stages.append(transport.output())
    return Pipeline(stages)


def _vad_params() -> VADParams:
    """The tuned VAD params for `SileroVADAnalyzer`; see `VAD_STOP_SECS`."""
    return VADParams(stop_secs=VAD_STOP_SECS)


def _greeting() -> str:
    """Namaste! <clinic> mein aapka swagat hai... with the clinic's own name."""
    clinic = yaml.safe_load(CLINIC_PATH.read_text())
    return f"Namaste! {clinic['name']} mein aapka swagat hai. Main aapki kya madad kar sakti hoon?"


async def _speak_normalised(text: str, text_type: str | Any) -> str:
    """BUILD_PLAN 5.6: registered as `SarvamHttpTTSService`'s `text_transforms`
    hook (Pipecat's current, non-deprecated TTS text-rewrite mechanism - see
    `app/speech.py`'s module docstring for why this needed no custom
    sentence-buffering processor). Pipecat already hands this the
    *aggregated* sentence, never a partial streamed chunk, and only what
    reaches the synthesizer is changed - `Agent`'s history and `CallLog`'s
    transcript (and the evals, which grade that same original text) never
    see the rewrite.
    """
    return normalise_for_speech(text, detect_lang(text))


async def run_bot(transport: BaseTransport, runner_args: RunnerArguments) -> None:
    """Runs the voice pipeline for one call over an already-built transport.

    STT uses `saaras:v4` in `codemix` mode (built for Hinglish, not plain
    `hi-IN`) and TTS uses `bulbul:v3` with a female speaker (`shreya`) to match
    the receptionist persona already baked into `app/prompts.py` (e.g.
    "...WhatsApp kar dungi") — see `docs/architecture.md` for both choices.
    """
    # Lazy, not at module/script startup: pipecat.runner.run.main() resets
    # logging (logger.remove() + its own stderr sink) after that code runs,
    # which would silently wipe a sink added any earlier (see
    # app.metrics.configure_file_sink's docstring).
    ensure_file_sink()

    settings = get_settings()
    real_phone = caller_phone_from_call_data(runner_args.call_data)
    agent = Agent(
        SarvamLLMClient(settings.sarvam_api_key),
        caller_phone=real_phone
        or resolve_caller_phone(runner_args.session_id, settings.dev_caller_phone),
    )
    call_logger = CallLogger(caller=real_phone or runner_args.session_id)
    call_logger.start()
    turn_tracker = TurnTracker()
    runner: WorkerRunner | None = None  # assigned below; end_call() closes over it

    async def end_call() -> None:
        """BUILD_PLAN 5.3/8.5: hung up after a second silent window.

        Logs the outcome, hangs up for real on a Twilio call
        (`hang_up_if_telephony` is a no-op for a browser call), then cancels
        this call's own worker/runner either way. A failed Twilio REST call
        is logged, never raised - the call is already ending regardless.
        """
        call_logger.end(outcome="dropped")
        await hang_up_if_telephony(
            runner_args.call_data,
            account_sid=settings.twilio_account_sid,
            auth_token=settings.twilio_auth_token,
        )
        if runner is not None:
            await runner.cancel()

    background_tasks: set[asyncio.Task] = set()

    def on_tool_call(name: str, arguments: dict[str, Any], result: dict[str, Any]) -> None:
        """BUILD_PLAN 8.6: `transfer_to_human` always logs a `CallbackRequest`
        (the 5.9 take-a-message flow) on its own - this only adds the live
        forward, during clinic hours, on a real Twilio call. Fired as a
        background task: `on_tool_call` runs synchronously inside
        `Agent.handle_turn()`, which must not block on a REST call. A
        successful booking change also kicks off an immediate Calendar sync,
        in the background for the same reason."""
        schedule_calendar_sync(name, result, tasks=background_tasks)
        if should_forward_to_human(name, result, runner_args.call_data, now=datetime.now(IST)):
            call_logger.end(outcome="transferred")
            assert runner_args.call_data is not None  # guaranteed by should_forward_to_human
            asyncio.create_task(
                twilio_calls.redirect_to_dial(
                    runner_args.call_data.call_id,
                    clinic_phone(),
                    account_sid=settings.twilio_account_sid,
                    auth_token=settings.twilio_auth_token,
                )
            )

    async with aiohttp.ClientSession() as session:
        stt = SarvamSTTService(api_key=settings.sarvam_api_key, mode="codemix")
        tts = SarvamHttpTTSService(
            api_key=settings.sarvam_api_key,
            aiohttp_session=session,
            settings=SarvamHttpTTSService.Settings(voice="shreya"),
            text_transforms=[("*", _speak_normalised)],
        )
        vad_analyzer = SileroVADAnalyzer(params=_vad_params())

        pipeline = build_pipeline(
            transport,
            agent,
            vad_analyzer=vad_analyzer,
            stt=stt,
            tts=tts,
            session_id=runner_args.session_id,
            on_turn=call_logger.record_turn,
            on_tool_call=on_tool_call,
            turn_tracker=turn_tracker,
            end_call=end_call,
        )

        worker = PipelineWorker(pipeline, params=PipelineParams())
        runner = WorkerRunner(handle_sigint=runner_args.handle_sigint)
        await runner.add_workers(worker)

        @transport.event_handler("on_client_connected")
        async def on_client_connected(transport: BaseTransport, client: Any) -> None:
            logger.info("Caller connected")
            await worker.queue_frame(TextFrame(_greeting()))

        @transport.event_handler("on_client_disconnected")
        async def on_client_disconnected(transport: BaseTransport, client: Any) -> None:
            logger.info("Caller disconnected")
            call_logger.end()
            await runner.cancel()

        await runner.run()


async def bot(runner_args: RunnerArguments) -> None:
    """Entry point for one call, over either transport:

    - a browser WebRTC session (Pipecat's dev runner, `scripts/run_voice_bot.py`);
    - a Twilio phone call (`app/server.py`'s `/ws/twilio` route, BUILD_PLAN 8.2).

    `create_transport` picks the right one by the runtime type of
    `runner_args` (`SmallWebRTCRunnerArguments` vs. `WebSocketRunnerArguments`)
    - adding Twilio only needed one more dict entry here, not a rewrite, per
    `docs/architecture.md`'s Phase 4 note. For a `WebSocketRunnerArguments`,
    `create_transport` also auto-detects the telephony provider from the
    socket's first message and builds the matching `TwilioFrameSerializer`
    itself (8 kHz mu-law, per 8.2) - we never construct one directly."""
    transport = await create_transport(
        runner_args,
        {
            "webrtc": lambda: TransportParams(audio_in_enabled=True, audio_out_enabled=True),
            "twilio": lambda: FastAPIWebsocketParams(audio_in_enabled=True, audio_out_enabled=True),
        },
    )
    await run_bot(transport, runner_args)
