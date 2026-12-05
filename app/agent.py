"""The tool-calling loop, behind an LLM-agnostic interface.

This module never talks to a provider SDK directly. It only knows the
`LLMClient` protocol, so tests can plug in a scripted `FakeLLM` and a real
client (Sarvam) can be swapped in later without touching this file.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

import httpx
from loguru import logger

from app import prompts, tools
from app.llm_streaming import ChatDelta, ToolCallAccumulator, ToolCallDelta
from app.speech import detect_lang

MAX_TOOL_ROUNDS = 4

# BUILD_PLAN 5.4: if a single tool call runs longer than this, give the voice
# path a chance to say a filler phrase ("Ek second, check karti hoon...")
# instead of leaving dead air. Text callers (no on_slow_tool) never see this.
FILLER_THRESHOLD_SECS = 0.7

FALLBACK_MESSAGE = (
    "Maaf kijiye, thoda technical issue ho raha hai. "
    "Main staff se confirm karke aapko WhatsApp kar dungi."
)
FALLBACK_MESSAGE_EN = (
    "Sorry, I'm having a bit of a technical issue. "
    "I'll check with our staff and follow up on WhatsApp."
)


def fallback_message(lang: str) -> str:
    """Picks the fallback phrase matching the caller's language.

    Found during Phase 5's manual voice calls: this fixed phrase (and
    FILLER_TEXT/SILENCE_REPROMPT_TEXT in voice_bot.py) was spoken verbatim
    regardless of caller language, the same bug 5.10 fixed in the system
    prompt - except these are plain strings, never touched by the LLM, so
    that fix couldn't reach them.
    """
    return FALLBACK_MESSAGE_EN if lang == "en" else FALLBACK_MESSAGE


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class LLMResponse:
    content: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)


class LLMClient(Protocol):
    def stream_chat(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> AsyncIterator[ChatDelta]: ...


class SarvamLLMClient:
    """LLMClient backed by Sarvam's OpenAI-compatible chat completions API.

    Sarvam wants the key both as a normal Bearer token and as an
    `api-subscription-key` header (see pipecat's own SarvamLLMService).
    """

    def __init__(
        self,
        api_key: str,
        *,
        model: str = "sarvam-105b",
        base_url: str = "https://api.sarvam.ai/v2",
        # A 2026-11-18 Pipecat manual test hit a real httpx.ReadTimeout after
        # the *old* 60s default - a caller can't be left in dead air for a
        # full minute. 15s plus one retry (below) fails much faster while
        # still tolerating a slow-but-real response.
        timeout: float = 15.0,
        max_retries: int = 1,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._max_retries = max_retries
        self._transport = transport

    async def stream_chat(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> AsyncIterator[ChatDelta]:
        # Retries only a request that failed before any delta reached the
        # caller. Once real content has streamed, a retry would replay or
        # duplicate it, so a failure past that point always propagates
        # instead (tests/unit/test_sarvam_llm_client.py covers both cases).
        for attempt in range(self._max_retries + 1):
            yielded_any = False
            try:
                async for delta in self._stream_once(messages, tools):
                    yielded_any = True
                    yield delta
                return
            except (httpx.TimeoutException, httpx.ConnectError):
                if yielded_any or attempt == self._max_retries:
                    raise
                logger.warning(
                    f"Sarvam stream_chat() attempt {attempt + 1} failed before any output; retrying"
                )

    async def _stream_once(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> AsyncIterator[ChatDelta]:
        yielded_any = False
        async with (
            httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client,
            client.stream(
                "POST",
                f"{self._base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "api-subscription-key": self._api_key,
                },
                json={
                    "model": self._model,
                    "messages": messages,
                    "tools": tools,
                    "stream": True,
                    # BUILD_PLAN 5.7e: sarvam-105b's "hybrid thinking mode" is
                    # on (reasoning_effort="low") by default, undocumented
                    # anywhere in this project until now - every past request
                    # silently paid its latency and token cost. Nothing here
                    # needs multi-step reasoning (tool-calling and short
                    # replies), so it's disabled outright, not tuned down.
                    "reasoning_effort": None,
                },
            ) as response,
        ):
            response.raise_for_status()
            async for line in response.aiter_lines():
                delta = self._parse_sse_line(line)
                if delta is not None:
                    yielded_any = True
                    yield delta
        if not yielded_any:
            logger.warning("Sarvam stream_chat() yielded no deltas for this request")

    @staticmethod
    def _parse_sse_line(line: str) -> ChatDelta | None:
        if not line.startswith("data:"):
            return None
        payload = line[len("data:") :].strip()
        if payload == "[DONE]":
            return None
        try:
            chunk = json.loads(payload)
        except json.JSONDecodeError:
            logger.debug(f"Skipping malformed SSE line from Sarvam: {line!r}")
            return None

        choices = chunk.get("choices") or []
        if not choices:
            # Sarvam's final streaming chunk carries `usage` with an empty
            # `choices` array, sent automatically - no stream_options opt-in
            # needed, unlike plain OpenAI (BUILD_PLAN 5.7a, verified against
            # Sarvam's own docs). No other trailer shape is documented, so
            # anything else with empty choices is skipped, same as before.
            usage = chunk.get("usage")
            return ChatDelta(usage=usage) if usage else None

        delta_obj = choices[0].get("delta") or {}
        tool_call_deltas = [
            ToolCallDelta(
                index=tc["index"],
                id=tc.get("id"),
                name=(tc.get("function") or {}).get("name"),
                arguments_fragment=(tc.get("function") or {}).get("arguments") or "",
            )
            for tc in delta_obj.get("tool_calls") or []
        ]
        return ChatDelta(content=delta_obj.get("content"), tool_call_deltas=tool_call_deltas)


class Agent:
    """Runs the tool-calling loop and keeps conversation history per session."""

    def __init__(
        self,
        llm: LLMClient,
        *,
        max_tool_rounds: int = MAX_TOOL_ROUNDS,
        now: datetime | None = None,
        system_prompt: str | None = None,
        caller_phone: str | None = None,
        filler_threshold_secs: float = FILLER_THRESHOLD_SECS,
    ) -> None:
        self.llm = llm
        self.max_tool_rounds = max_tool_rounds
        self.now = now
        self.filler_threshold_secs = filler_threshold_secs
        self.system_prompt = system_prompt or prompts.SYSTEM_PROMPT
        self.caller_phone = caller_phone
        self._sessions: dict[str, list[dict[str, Any]]] = {}

    def _history(self, session_id: str) -> list[dict[str, Any]]:
        return self._sessions.setdefault(
            session_id, [{"role": "system", "content": self.system_prompt}]
        )

    async def handle_turn(
        self,
        session_id: str,
        user_text: str,
        *,
        on_tool_call: Callable[[str, dict[str, Any], dict[str, Any]], None] | None = None,
        on_reply_chunk: Callable[[str], Awaitable[None]] | None = None,
        on_slow_tool: Callable[[str], Awaitable[None]] | None = None,
        on_usage: Callable[[dict[str, int]], None] | None = None,
        caller_phone: str | None = None,
    ) -> str:
        caller_phone = caller_phone if caller_phone is not None else self.caller_phone
        history = self._history(session_id)
        history.append({"role": "user", "content": user_text})
        # Turn-scoped (BUILD_PLAN 5.4): once a filler has been spoken for this
        # turn, a second slow tool round in the same turn must not speak a
        # second one.
        filler_fired = False

        for _ in range(self.max_tool_rounds):
            accumulator = ToolCallAccumulator()
            content_buffer = ""
            saw_tool_call_delta = False

            # Found during a 2026-11-18 Pipecat manual test: Sarvam's chat-
            # completions API can hang with zero bytes back for a long time
            # (a real httpx.ReadTimeout took 60s). Only a slow *tool* call had
            # a filler (above); a slow or stalled LLM stream left the caller
            # in total dead air. Same "don't cancel, just stop waiting
            # silently" pattern as the tool-call filler: the pending
            # `__anext__()` is never cancelled, so a slow-but-eventually-
            # successful response still comes through after the filler plays.
            stream = self.llm.stream_chat(history, tools.TOOL_SCHEMAS).__aiter__()
            first_delta = True
            while True:
                next_task = asyncio.ensure_future(stream.__anext__())
                if first_delta and not filler_fired and on_slow_tool is not None:
                    done, _pending = await asyncio.wait(
                        {next_task}, timeout=self.filler_threshold_secs
                    )
                    if next_task not in done:
                        filler_fired = True
                        await on_slow_tool(detect_lang(user_text))
                first_delta = False
                try:
                    delta = await next_task
                except StopAsyncIteration:
                    break

                if delta.tool_call_deltas:
                    saw_tool_call_delta = True
                    for tool_call_delta in delta.tool_call_deltas:
                        accumulator.add(tool_call_delta)
                if delta.content:
                    content_buffer += delta.content
                    if on_reply_chunk is not None and not saw_tool_call_delta:
                        await on_reply_chunk(delta.content)
                if delta.usage is not None and on_usage is not None:
                    on_usage(delta.usage)

            tool_calls = [
                ToolCall(id=f.id, name=f.name, arguments=f.arguments) for f in accumulator.finish()
            ]

            if not tool_calls:
                reply = content_buffer
                history.append({"role": "assistant", "content": reply})
                return reply

            history.append(
                {
                    "role": "assistant",
                    "content": content_buffer or None,
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)},
                        }
                        for tc in tool_calls
                    ],
                }
            )
            for tc in tool_calls:
                # Run off the event loop thread (BUILD_PLAN 5.4's own "check
                # first": tools.call_tool is a plain synchronous function -
                # answer_faq's embedding lookup in particular blocks the CPU
                # for real work - so a 700ms asyncio timer below could never
                # fire, and the audio pipeline would stall too, if this ran
                # inline). Not cancelled on a slow-tool timeout below; we just
                # stop *waiting silently* for it, the call itself still runs
                # to completion and its result is always used.
                task = asyncio.ensure_future(
                    asyncio.to_thread(
                        tools.call_tool,
                        tc.name,
                        tc.arguments,
                        now=self.now,
                        caller_phone=caller_phone,
                    )
                )
                if not filler_fired and on_slow_tool is not None:
                    done, _pending = await asyncio.wait({task}, timeout=self.filler_threshold_secs)
                    if task not in done:
                        filler_fired = True
                        await on_slow_tool(detect_lang(user_text))
                result = await task
                if on_tool_call is not None:
                    on_tool_call(tc.name, tc.arguments, result)
                history.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": tc.name,
                        "content": json.dumps(result),
                    }
                )

        msg = fallback_message(detect_lang(user_text))
        history.append({"role": "assistant", "content": msg})
        return msg
