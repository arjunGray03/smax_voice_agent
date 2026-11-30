"""
OpenAI Realtime API handler for Twilio calls.

Pipeline:
  Twilio WS → TwilioFrameSerializer → FastAPIWebsocketTransport
            → OpenAIRealtimeLLMService  ←→  OpenAI Realtime WebSocket
            → FastAPIWebsocketTransport → Twilio WS

No separate STT/TTS — the realtime service handles audio-in and audio-out.

Frame directions in OpenAIRealtimeLLMService (pipecat 0.0.108+):
  - TranscriptionFrame / InterimTranscriptionFrame → UPSTREAM (right-to-left)
  - LLMFullResponseStartFrame / LLMFullResponseEndFrame → DOWNSTREAM (left-to-right)
  - TTSTextFrame / TTSAudioRawFrame / TTSStartedFrame / TTSStoppedFrame → DOWNSTREAM

Because TranscriptionFrame goes UPSTREAM, any LLMUserAggregator placed between
transport.input and the LLM will intercept it, mistake it for a new user turn,
broadcast an interruption, and then lose its turn strategy — causing the bot to
stop responding after the first barge-in.  The user aggregator must NOT be in
the pipeline.
"""
import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any

from fastapi import WebSocket
from pipecat.frames.frames import (
    ErrorFrame, Frame, InputAudioRawFrame,
    LLMFullResponseEndFrame, LLMFullResponseStartFrame,
    LLMContextFrame,
    TextFrame, TranscriptionFrame, TTSAudioRawFrame, TTSStartedFrame, TTSStoppedFrame, TTSTextFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.serializers.twilio import TwilioFrameSerializer
from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService
from pipecat.services.openai.realtime.events import (
    AudioConfiguration, AudioInput, AudioOutput,
    ConversationItem, ConversationItemCreateEvent,
    InputAudioTranscription, ItemContent,
    ResponseCreateEvent, SessionProperties, TurnDetection,
)
from pipecat.transports.websocket.fastapi import (
    FastAPIWebsocketParams,
    FastAPIWebsocketTransport,
)

from app.core.rag import _RAG_DESCRIPTION, _rag_query

from app.config import settings
from app.services.db import get_agent, get_skills_by_ids, update_call_completed
from app.services.twilio_service import hangup_call
from app.core.agent_utils import apply_dynamic_vars, build_pronunciation_note
from app.core.realtime_prewarm import claim_warm_connection
from app.core.realtime_shared import (
    INACTIVITY_TIMEOUT_SECS,
    MAX_FOLLOWUPS,
    FOLLOWUP_PROMPTS,
    LANG_ISO,
    build_realtime_prompt,
)

logger = logging.getLogger(__name__)

# OpenAI renamed several Realtime API event types after pipecat 0.0.108 was released.
# Translate new → old names so pipecat's event handlers fire correctly.
_OAI_EVENT_RENAMES: dict[str, str] = {
    "response.audio.delta":            "response.output_audio.delta",
    "response.audio.done":             "response.output_audio.done",
    "response.audio_transcript.delta": "response.output_audio_transcript.delta",
    "response.audio_transcript.done":  "response.output_audio_transcript.done",
    "conversation.item.created":       "conversation.item.added",
}

async def _realtime_rag_handler(params):
    question = (params.arguments or {}).get("question", "")
    result = await _rag_query(question)
    await params.result_callback(result)

class _PrewarmedRealtimeLLM(OpenAIRealtimeLLMService):
    """Skips the ~1.5s WebSocket handshake by reusing a pre-established connection.

    Also overrides _receive_task_handler to gracefully skip server event types
    that pipecat 0.0.108 doesn't know about (e.g. conversation.item.created).
    Without this, a single unrecognised event kills the receive loop permanently.
    """

    def __init__(self, prewarmed_ws=None, **kwargs):
        super().__init__(**kwargs)
        self._prewarmed_ws = prewarmed_ws
        self._rt_metrics: "_RealtimeMetricsCollector | None" = None  # injected after construction

    async def send_client_event(self, event) -> None:
        """Override to work around pipecat 0.0.108 ↔ OpenAI Realtime API field mismatches.

        Per current OpenAI Realtime API docs (gpt-realtime-2):
          - session.update no longer accepts flat top-level 'modalities' or 'voice'.
            'voice' must stay nested under session.audio.output.voice.
            There is no session-level modality field at all anymore — output
            modality is negotiated per-response via response.create.
          - response.create only accepts 'modalities': ["text"] OR ["audio"],
            never both together — pipecat's output_modalities=["audio"] must
            be passed through as-is, not coerced into ["audio", "text"].
        """
        from pipecat.services.openai.realtime import events as _rt_events

        if isinstance(event, _rt_events.SessionUpdateEvent):
            sess = event.session
            flat: dict = {}
            if sess.instructions is not None:
                flat["instructions"] = sess.instructions
            # NOTE: no top-level 'modalities' on session.update — OpenAI rejects
            # 'session.modalities' for gpt-realtime-2. Modality is set per-turn
            # via response.create instead (see below).
            if sess.tools is not None:
                flat["tools"] = sess.tools
            if sess.tool_choice is not None:
                flat["tool_choice"] = sess.tool_choice
            if sess.max_output_tokens is not None:
                flat["max_response_output_tokens"] = sess.max_output_tokens
            if sess.audio:
                audio: dict = {}
                if sess.audio.output:
                    output: dict = {}
                    if sess.audio.output.voice:
                        output["voice"] = sess.audio.output.voice
                    if sess.audio.output.speed is not None:
                        output["speed"] = sess.audio.output.speed
                    if output:
                        audio["output"] = output
                if sess.audio.input:
                    ai = sess.audio.input
                    input_: dict = {}
                    if ai.transcription is not None:
                        input_["transcription"] = ai.transcription.model_dump(
                            exclude_none=True
                        )
                    if ai.turn_detection is not None:
                        if ai.turn_detection is False:
                            input_["turn_detection"] = None
                        else:
                            input_["turn_detection"] = ai.turn_detection.model_dump(
                                exclude_none=True
                            )
                    if input_:
                        audio["input"] = input_
                if audio:
                    flat["audio"] = audio
            # Reduce phone-line echo being transcribed as user speech.
            # "near_field" suits handset calls; "far_field" is for speakerphone.
            flat.setdefault("audio", {}).setdefault("input", {})["noise_reduction"] = {
                "type": "near_field"
            }
            flat["type"] = "realtime"
            payload = {"type": "session.update", "session": flat}
            logger.info("[Realtime] session.update payload: %s", json.dumps(payload))
            await self._ws_send(payload)
            return

        if isinstance(event, _rt_events.ResponseCreateEvent):
            payload = event.model_dump(exclude_none=True)
            resp = payload.get("response", {})
            # if "output_modalities" in resp:
            #     resp["modalities"] = resp.pop("output_modalities")
            resp.pop("output_modalities", None)  
            resp.pop("modalities", None) 
            if not resp:
                payload.pop("response", None)
            # OpenAI only accepts ["text"] XOR ["audio"] — never both together.
            # Do not coerce to ["audio", "text"]; that combination is invalid.
            logger.info("[Realtime] response.create → %s", json.dumps(payload))
            await self._ws_send(payload)
            return

        await super().send_client_event(event)

    async def _connect(self) -> None:
        if self._prewarmed_ws:
            self._websocket = self._prewarmed_ws
            self._prewarmed_ws = None
            self._receive_task = self.create_task(self._receive_task_handler())
            logger.info("[Prewarm] Using pre-warmed OpenAI Realtime connection")
            # session.created was consumed by the pre-warm pool; _handle_evt_session_created
            # will never fire for this connection.  Send session.update manually so OpenAI
            # responds with session.updated, which sets _api_session_ready=True and
            # unblocks _create_response().  Without this the bot never speaks.
            await self._send_session_update()
        else:
            logger.info("[Prewarm] No warm connection available — connecting fresh")
            await super()._connect()

    async def _handle_evt_session_updated(self, evt):
        # Log the session modalities OpenAI confirms, then delegate
        try:
            sess = getattr(evt, "session", None)
            mods = getattr(sess, "modalities", None) if sess else None
            voice = getattr(sess, "voice", None) if sess else None
            logger.info("[Realtime] session.updated confirmed — modalities=%s voice=%s", mods, voice)
        except Exception:
            pass
        await super()._handle_evt_session_updated(evt)

    async def _handle_evt_error(self, evt) -> None:
        error = getattr(evt, "error", None)
        error_type = getattr(error, "type", None)
        if error_type == "server_error":
            logger.error(
                "[Realtime] OpenAI server_error — pushing fatal ErrorFrame to cancel pipeline: %s",
                getattr(error, "message", str(evt))[:200],
            )
            await super()._handle_evt_error(evt)
            # Make the error fatal so PipelineTask cancels immediately instead of
            # flooding the closed OpenAI WebSocket with audio-buffer events.
            await self.push_frame(ErrorFrame(str(evt), fatal=True), FrameDirection.DOWNSTREAM)
            return
        await super()._handle_evt_error(evt)

    async def _handle_evt_response_done(self, evt) -> None:
        usage = getattr(getattr(evt, "response", None), "usage", None)
        if usage and self._rt_metrics:
            self._rt_metrics.record_usage(
                getattr(usage, "input_tokens", 0),
                getattr(usage, "output_tokens", 0),
                getattr(usage, "total_tokens", 0),
            )
        await super()._handle_evt_response_done(evt)

    async def _handle_evt_audio_delta(self, evt):
        logger.info("[Realtime] Audio delta from OpenAI: item=%s content=%s bytes=%d",
                    getattr(evt, "item_id", "?"),
                    getattr(evt, "content_index", "?"),
                    len(getattr(evt, "delta", "") or "") * 3 // 4)
        await super()._handle_evt_audio_delta(evt)

    async def _receive_task_handler(self):
        """Wrap the parent receive loop with a websocket proxy that filters unknown events."""
        from pipecat.services.openai.realtime import events as _rt_events

        real_ws = self._websocket

        class _SafeWS:
            """Proxy that silently skips server events pipecat cannot parse."""

            def __aiter__(self_inner):
                return self_inner._safe_iter()

            async def _safe_iter(self_inner):
                async for msg in real_ws:
                    # Pre-parse raw type BEFORE calling parse_server_event so we
                    # always see what OpenAI sends, even if pydantic validation fails.
                    try:
                        data = json.loads(msg)
                        raw_type = data.get("type", "?")
                    except Exception:
                        raw_type = "?"
                        data = None
                    logger.debug("[Realtime][RAW] %s", raw_type)

                    # Translate renamed events so pipecat 0.0.108 handlers fire
                    if raw_type in _OAI_EVENT_RENAMES and data is not None:
                        new_type = _OAI_EVENT_RENAMES[raw_type]
                        data["type"] = new_type
                        msg = json.dumps(data)
                        logger.debug("[Realtime] Renamed %s → %s", raw_type, new_type)

                    try:
                        evt = _rt_events.parse_server_event(msg)
                    except Exception as exc:
                        exc_msg = str(exc)
                        if "Unimplemented server event type" in exc_msg:
                            logger.debug(
                                "[Realtime] Ignoring unimplemented server event: %s", raw_type
                            )
                            continue
                        logger.warning(
                            "[Realtime] parse_server_event FAILED for %s: %s",
                            raw_type, exc_msg[:200],
                        )
                        continue  # skip unparseable events rather than crashing the loop
                    logger.debug("[Realtime][OAI-EVT] %s", evt.type)
                    # Filter error events that would permanently kill the receive
                    # loop but are actually non-fatal (malformed payloads from
                    # pipecat ↔ API field mismatches).
                    _IGNORABLE_CODES = {"unknown_parameter", "invalid_value"}
                    if (evt.type == "error"
                            and hasattr(evt, "error")
                            and getattr(evt.error, "code", None) in _IGNORABLE_CODES):
                        logger.warning(
                            "[Realtime] Ignoring non-fatal OpenAI error: %s — %s",
                            evt.error.code, getattr(evt.error, "message", ""),
                        )
                        continue
                    yield msg

            def __getattr__(self_inner, name):
                return getattr(real_ws, name)

        self._websocket = _SafeWS()
        try:
            await super()._receive_task_handler()
        finally:
            self._websocket = real_ws


def _build_session_properties(
    effective_prompt: str,
    voice: str,
    language: str,
    tool_defs: list,
) -> SessionProperties:
    """Build SessionProperties with prompt, voice, language-aware transcription, and tools."""
    iso = LANG_ISO.get(language) if language else None
    return SessionProperties(
        type=None,                          # must be None — OpenAI rejects 'session.type' in session.update
        output_modalities=["audio", "text"],  # must be set explicitly — None → no modalities in session.update → text-only mode
        instructions=effective_prompt,
        audio=AudioConfiguration(
            input=AudioInput(
                transcription=InputAudioTranscription(
                    model="whisper-1",
                    language=iso,  # None = auto-detect
                ),
                turn_detection=TurnDetection(
                    type="server_vad",
                    threshold=0.7,       # higher = less sensitive to echo/noise
                    prefix_padding_ms=300,
                    silence_duration_ms=700,  # longer silence required before VAD commits
                ),
            ),
            output=AudioOutput(voice=voice),
        ),
        tools=tool_defs or None,
    )


class _AudioFlowLogger(FrameProcessor):
    """Logs audio input frames and user transcriptions."""

    def __init__(self):
        super().__init__()
        self._audio_chunks = 0
        self._last_log = 0.0

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)
        if isinstance(frame, InputAudioRawFrame) and direction == FrameDirection.DOWNSTREAM:
            self._audio_chunks += 1
            now = asyncio.get_running_loop().time()
            if now - self._last_log >= 5.0:
                self._last_log = now
                logger.info("[AudioFlow] Twilio audio flowing — %d chunks (%d bytes each)",
                            self._audio_chunks, len(frame.audio))
        elif isinstance(frame, TranscriptionFrame) and direction == FrameDirection.UPSTREAM:
            logger.info("[AudioFlow] USER TRANSCRIPTION: %r", frame.text)


class _SpeechTracker(FrameProcessor):
    """Resets inactivity timer on user speech (upstream TranscriptionFrame)."""

    def __init__(self, state: dict[str, Any]):
        super().__init__()
        self._state = state

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)
        if isinstance(frame, TranscriptionFrame) and direction == FrameDirection.UPSTREAM:
            self._state["last_speech"] = asyncio.get_running_loop().time()
            self._state["followup_count"] = 0
        elif isinstance(frame, LLMFullResponseStartFrame) and direction == FrameDirection.DOWNSTREAM:
            # Bot starting a response — also reset inactivity (bot responded = user spoke)
            self._state["last_speech"] = asyncio.get_running_loop().time()
            self._state["followup_count"] = 0


class _UserConvLogger(FrameProcessor):
    """Captures user transcriptions (upstream) for DB storage.

    Placed LEFT of the LLM so it sees TranscriptionFrame going upstream.
    """

    def __init__(self, conversation: list, metrics: "_RealtimeMetricsCollector | None" = None):
        super().__init__()
        self._conversation = conversation
        self._rt_metrics = metrics

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)
        if direction == FrameDirection.UPSTREAM:
            if isinstance(frame, UserStoppedSpeakingFrame):
                if self._rt_metrics:
                    self._rt_metrics.on_user_stopped()
            elif isinstance(frame, TranscriptionFrame) and frame.text and frame.text.strip():
                self._conversation.append({"role": "user", "content": frame.text.strip()})


class _BotConvLogger(FrameProcessor):
    """Captures bot text responses (downstream) for DB storage.

    Placed RIGHT of the LLM so it sees TTSTextFrame going downstream.
    Note: LLMTextFrames are not emitted with audio modality; use TTSTextFrame.
    """

    def __init__(self, conversation: list, metrics: "_RealtimeMetricsCollector | None" = None):
        super().__init__()
        self._conversation = conversation
        self._bot_buf: list[str] = []
        self._rt_metrics = metrics

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)
        if direction != FrameDirection.DOWNSTREAM:
            return
        if isinstance(frame, TTSStartedFrame):
            if self._rt_metrics:
                self._rt_metrics.on_first_audio()
        elif isinstance(frame, TTSTextFrame) and frame.text:
            self._bot_buf.append(frame.text)
        elif isinstance(frame, TextFrame) and frame.text and not isinstance(frame, TTSTextFrame):
            self._bot_buf.append(frame.text)
        elif isinstance(frame, LLMFullResponseEndFrame):
            if self._bot_buf:
                text = "".join(self._bot_buf).strip()
                self._bot_buf = []
                if text:
                    self._conversation.append({"role": "assistant", "content": text})
                    if self._rt_metrics:
                        self._rt_metrics.on_bot_turn(text)


class _BotAudioLogger(FrameProcessor):
    """Logs TTSAudioRawFrame and TTSStartedFrame for diagnostics."""

    def __init__(self):
        super().__init__()
        self._audio_chunks = 0

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)
        if direction == FrameDirection.DOWNSTREAM:
            if isinstance(frame, TTSStartedFrame):
                logger.info("[BotAudio] TTSStartedFrame downstream — bot starting to speak")
            elif isinstance(frame, TTSStoppedFrame):
                logger.info("[BotAudio] TTSStoppedFrame downstream — bot stopped, total chunks=%d", self._audio_chunks)
                self._audio_chunks = 0
            elif isinstance(frame, TTSAudioRawFrame):
                self._audio_chunks += 1
                if self._audio_chunks == 1:
                    logger.info("[BotAudio] First TTSAudioRawFrame: %d bytes at %dHz", len(frame.audio), frame.sample_rate)


class _ErrorCollector(FrameProcessor):
    """Collects ErrorFrames for DB storage."""

    def __init__(self):
        super().__init__()
        self.errors: list[str] = []

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)
        if isinstance(frame, ErrorFrame) and frame.error:
            self.errors.append(str(frame.error))


class _RealtimeMetricsCollector:
    """Plain (non-pipeline) collector for realtime call metrics.

    Timing: UserStoppedSpeakingFrame → TTSStartedFrame measures the true
    end-to-end LLM TTFB (speech committed → first audio out).  Stored as both
    avg_response_latency_ms (main table) and avg_llm_ttfb_ms (waterfall detail).

    Token counts injected by _PrewarmedRealtimeLLM._handle_evt_response_done.
    """

    def __init__(self) -> None:
        self._turns: int = 0
        self._latencies: list[float] = []
        self._stopped_at: float | None = None
        self._tts_chars: int = 0
        self.total_input_tokens: int = 0
        self.total_output_tokens: int = 0
        self.total_tokens: int = 0

    def on_user_stopped(self) -> None:
        """Called on UserStoppedSpeakingFrame — starts LLM TTFB timer."""
        self._stopped_at = asyncio.get_running_loop().time()

    def on_first_audio(self) -> None:
        """Called on TTSStartedFrame — records LLM TTFB for this turn."""
        if self._stopped_at is not None:
            self._latencies.append((asyncio.get_running_loop().time() - self._stopped_at) * 1000)
            self._stopped_at = None

    def on_bot_turn(self, text: str) -> None:
        """Called when bot turn text is flushed — records turn count and char count."""
        self._turns += 1
        self._tts_chars += len(text)

    def record_usage(self, input_tok: int, output_tok: int, total_tok: int) -> None:
        self.total_input_tokens  += input_tok
        self.total_output_tokens += output_tok
        self.total_tokens        += total_tok

    def get_summary(self) -> dict | None:
        if not self._turns:
            return None
        avg_lat = round(sum(self._latencies) / len(self._latencies)) if self._latencies else 0
        return {
            "turns": self._turns,
            "avg_response_latency_ms": avg_lat,
            "avg_llm_ttfb_ms": avg_lat,   # for realtime, LLM TTFB = end-to-end latency
            "total_input_tokens": self.total_input_tokens,
            "total_output_tokens": self.total_output_tokens,
            "total_tokens": self.total_tokens,
            "total_tts_chars": self._tts_chars,
        }


async def _inactivity_monitor(
    task: PipelineTask,
    call_sid: str | None,
    state: dict[str, Any],
    speak_fn,
) -> None:
    try:
        while True:
            await asyncio.sleep(1)
            now = asyncio.get_running_loop().time()
            if now - state["last_speech"] < INACTIVITY_TIMEOUT_SECS:
                continue
            idx = state["followup_count"]
            if idx >= MAX_FOLLOWUPS:
                logger.info("Realtime inactivity: max follow-ups — hanging up %s", call_sid)
                if call_sid:
                    try:
                        hangup_call(call_sid)
                    except Exception as exc:
                        logger.error("Hangup error: %s", exc)
                return
            prompt = FOLLOWUP_PROMPTS[idx]
            logger.info("Realtime inactivity follow-up #%d: %r", idx + 1, prompt)
            state["followup_count"] += 1
            state["last_speech"] = now
            await speak_fn(prompt)
    except asyncio.CancelledError:
        pass


async def _read_start_event(websocket: WebSocket) -> dict:
    while True:
        raw = await websocket.receive_text()
        msg = json.loads(raw)
        if msg.get("event") == "start":
            return msg["start"]


async def handle_realtime_stream(websocket: WebSocket) -> None:
    """Entry point called by inbound and outbound routers for realtime-mode agents."""
    await websocket.accept()
    logger.info("=== REALTIME HANDLER: websocket accepted ===")

    try:
        start = await _read_start_event(websocket)
        stream_sid: str = start.get("streamSid", "")
        call_sid: str = start.get("callSid", "")
        custom: dict = start.get("customParameters", {})
        started_at = datetime.now(timezone.utc)
    except Exception as exc:
        logger.error("Failed to read Twilio start event: %s", exc, exc_info=True)
        return

    # Defaults
    realtime_model = "gpt-realtime-2"
    realtime_voice = "alloy"
    effective_prompt = settings.SYSTEM_PROMPT
    greeting = ""
    language = ""
    who_speaks_first = "agent"
    pronunciation_rules: list[dict] = []
    agent: dict = {}
    skills: list[dict] = []

    agent_id = custom.get("agent_id")
    if agent_id:
        try:
            agent = await get_agent(agent_id)
            if agent:
                if agent.get("skill_ids"):
                    skills = await get_skills_by_ids(agent["skill_ids"])
                    logger.info("Loaded %d skill(s) for agent %s", len(skills), agent_id)
                if agent.get("prompt"):
                    effective_prompt = agent["prompt"]
                if agent.get("realtime_model"):
                    realtime_model = agent["realtime_model"]
                if agent.get("realtime_voice"):
                    realtime_voice = agent["realtime_voice"]
                greeting = agent.get("greeting") or ""
                language = agent.get("language") or ""
                who_speaks_first = agent.get("who_speaks_first") or "agent"
                pronunciation_rules = agent.get("pronunciation_rules") or []
        except Exception as exc:
            logger.error("Failed to load agent config: %s", exc)

    effective_prompt = apply_dynamic_vars(effective_prompt, agent, custom)
    pron_note = build_pronunciation_note(pronunciation_rules)
    if pron_note:
        effective_prompt = effective_prompt.rstrip() + "\n\n" + pron_note
    effective_prompt = build_realtime_prompt(effective_prompt, language)
    if greeting and who_speaks_first != "user":
        effective_prompt += f'\n\nIMPORTANT: Open this conversation by saying exactly: "{greeting}"'

    logger.info(
        "Realtime stream: %s | call=%s | model=%s | voice=%s",
        stream_sid, call_sid, realtime_model, realtime_voice,
    )

    # ── Transport ─────────────────────────────────────────────────────────────
    serializer = TwilioFrameSerializer(
        stream_sid=stream_sid,
        call_sid=call_sid,
        account_sid=settings.TWILIO_ACCOUNT_SID,
        auth_token=settings.TWILIO_AUTH_TOKEN,
    )
    transport = FastAPIWebsocketTransport(
        websocket=websocket,
        params=FastAPIWebsocketParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            add_wav_header=False,
            serializer=serializer,
        ),
    )

    # ── Tools (built before LLM — tools go into session_properties) ───────────
    from app.core.skill_executor import execute_skill, skill_to_realtime_tool

    _HANGUP_TOOL = {
        "type": "function",
        "name": "end_call",
        "description": (
            "Hang up the phone call. Call this when the user says goodbye "
            "or the conversation is naturally complete. "
            "Always say a brief farewell before calling this."
        ),
        "parameters": {"type": "object", "properties": {}, "required": []},
    }
    _RAG_TOOL = {
        "type": "function",
        "name": "query_knowledge_base",
        "description": _RAG_DESCRIPTION,
        "parameters": {
            "type": "object",
            "properties": {
                "question": {
                    "type": "string",
                    "description": "The specific question to search the knowledge base for.",
                }
            },
            "required": ["question"],
        },
    }

    async def _hangup_handler(params):
        await params.result_callback({"status": "ending"})
        await asyncio.sleep(2)
        try:
            hangup_call(call_sid)
        except Exception as exc:
            logger.error("Hangup error: %s", exc)

    def _make_skill_handler(s):
        async def _handler(params):
            result = await execute_skill(s, dict(params.arguments))
            await params.result_callback(result)
        return _handler

    seen_names: set[str] = {"end_call", "query_knowledge_base"}
    tool_defs: list = []
    skill_handlers: dict = {}
    for s in skills:
        t = skill_to_realtime_tool(s)
        name = t.get("name") if t else None
        if t and name not in seen_names:
            seen_names.add(name)
            tool_defs.append(t)
            skill_handlers[name] = _make_skill_handler(s)
        elif t:
            logger.warning("Skipping duplicate skill tool name: %r", name)
    tool_defs.append(_HANGUP_TOOL)
    tool_defs.append(_RAG_TOOL)

    # ── LLM ───────────────────────────────────────────────────────────────────
    session_props = _build_session_properties(effective_prompt, realtime_voice, language, tool_defs)
    prewarmed_ws = await claim_warm_connection(realtime_model, settings.OPENAI_API_KEY)
    llm = _PrewarmedRealtimeLLM(
        prewarmed_ws=prewarmed_ws,
        api_key=settings.OPENAI_API_KEY,
        settings=OpenAIRealtimeLLMService.Settings(
            model=realtime_model,
            session_properties=session_props,
        ),
    )
    for name, handler in skill_handlers.items():
        llm.register_function(name, handler)
    llm.register_function("end_call", _hangup_handler)
    llm.register_function("query_knowledge_base", _realtime_rag_handler)

    # ── Context (assistant aggregator only — user aggregator omitted) ─────────
    # The user aggregator must NOT be in the pipeline: it intercepts upstream
    # TranscriptionFrames (emitted by the realtime service after each user turn)
    # and treats them as new turn starts, broadcasting spurious interruptions
    # that prevent the bot from responding.
    context = LLMContext()
    context_aggregator = LLMContextAggregatorPair(context)

    # ── Frame processors ─────────────────────────────────────────────────────
    state: dict[str, Any] = {
        "last_speech": asyncio.get_running_loop().time(),
        "followup_count": 0,
    }
    conversation: list[dict] = []
    rt_metrics = _RealtimeMetricsCollector()
    llm._rt_metrics = rt_metrics
    audio_flow_logger = _AudioFlowLogger()
    speech_tracker = _SpeechTracker(state)
    user_conv_logger = _UserConvLogger(conversation, rt_metrics)  # LEFT of LLM — sees TranscriptionFrame upstream
    bot_conv_logger = _BotConvLogger(conversation, rt_metrics)    # RIGHT of LLM — sees TTSTextFrame downstream
    bot_audio_logger = _BotAudioLogger()
    error_collector = _ErrorCollector()

    # ── Pipeline ──────────────────────────────────────────────────────────────
    # NOTE: context_aggregator.user() is intentionally omitted — see note above.
    pipeline = Pipeline([
        transport.input(),
        audio_flow_logger,
        user_conv_logger,
        speech_tracker,
        llm,
        bot_conv_logger,
        bot_audio_logger,
        error_collector,
        transport.output(),
        context_aggregator.assistant(),   # needed for function call result handling
    ])

    task = PipelineTask(
        pipeline,
        params=PipelineParams(
            audio_in_sample_rate=24000,   # OpenAI Realtime expects 24kHz; serializer upsamples from Twilio's 8kHz
            audio_out_sample_rate=24000,  # Realtime service produces 24kHz; serializer downsamples to Twilio's 8kHz
            allow_interruptions=True,
        ),
        enable_rtvi=False,
    )

    monitor: asyncio.Task | None = None

    async def _realtime_speak(text: str) -> None:
        """Inject a user conversation item and trigger a response via the OpenAI Realtime API."""
        item = ConversationItem(
            type="message",
            role="user",
            content=[ItemContent(type="input_text", text=text)],
        )
        await llm.send_client_event(ConversationItemCreateEvent(item=item))
        await llm.send_client_event(ResponseCreateEvent())

    @transport.event_handler("on_client_connected")
    async def on_connected(transport, client):
        nonlocal monitor
        elapsed = asyncio.get_running_loop().time() - _startup_t
        logger.info("=== REALTIME: client connected (who_speaks_first=%s, startup_elapsed=%.2fs) ===",
                    who_speaks_first, elapsed)
        state["last_speech"] = asyncio.get_running_loop().time()
        if who_speaks_first != "user":
            # Send initial LLMContextFrame to trigger the opening response.
            # System prompt (with greeting instruction) is in session_properties.instructions.
            initial_ctx = LLMContext(messages=[{"role": "user", "content": "Hello"}])
            await task.queue_frames([LLMContextFrame(context=initial_ctx)])
        monitor = asyncio.create_task(_inactivity_monitor(task, call_sid, state, _realtime_speak))

    @transport.event_handler("on_client_disconnected")
    async def on_disconnected(transport, client):
        logger.info("=== REALTIME: client disconnected ===")
        if monitor:
            monitor.cancel()
        await task.cancel()

    runner = PipelineRunner(handle_sigint=False, force_gc=True)
    _startup_t = asyncio.get_running_loop().time()
    logger.info("=== REALTIME: starting pipeline runner ===")
    try:
        await runner.run(task)
    except Exception as exc:
        logger.error("Realtime pipeline error: %s", exc, exc_info=True)
    finally:
        logger.info("=== REALTIME: pipeline finished ===")
        if monitor:
            monitor.cancel()
        if call_sid and started_at:
            await update_call_completed(
                call_sid,
                conversation,
                started_at,
                barge_in_count=0,
                metrics=rt_metrics.get_summary(),
                pipeline_errors=error_collector.errors or None,
                engine_mode="realtime",
            )
