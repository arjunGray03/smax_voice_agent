"""
Pipecat-based call handler using Silero VAD for accurate barge-in detection.

Pipeline:
  Twilio WS → TwilioFrameSerializer → FastAPIWebsocketTransport
            → SarvamSTT
            → SileroVAD (inside LLMContextAggregatorPair)
            → OpenAI / Anthropic LLM
            → SarvamTTS
            → FastAPIWebsocketTransport → Twilio WS

Silero VAD is a neural-network model that accurately distinguishes real human
speech from speakerphone echo — replacing the fragile RMS-threshold approach.
Barge-in (interruption) is handled natively by Pipecat when allow_interruptions=True.
"""
import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any

from aiofiles import os
from fastapi import WebSocket
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.services.tts_service import TextAggregationMode
from pipecat.frames.frames import (
    ErrorFrame, Frame, LLMRunFrame, MetricsFrame, TranscriptionFrame,
    TTSSpeakFrame, TTSStartedFrame, UserStoppedSpeakingFrame,
)
from pipecat.metrics.metrics import (
    LLMUsageMetricsData, ProcessingMetricsData,
    TTFBMetricsData, TTSUsageMetricsData,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.serializers.twilio import TwilioFrameSerializer
from pipecat.services.sarvam.stt import SarvamSTTService
from pipecat.services.sarvam.tts import SarvamTTSService
from pipecat.transports.websocket.fastapi import (
    FastAPIWebsocketParams,
    FastAPIWebsocketTransport,
)
from pipecat.transcriptions.language import Language

from app.config import settings
from app.services.db import get_agent, get_skills_by_ids, update_call_completed
from app.services.twilio_service import hangup_call
from app.core.agent_utils import apply_dynamic_vars, build_pronunciation_note
from app.core.rag import _rag_query


# BCP-47 string → pipecat Language enum for Sarvam STT (uses _IN variants)
_STT_LANG: dict[str, Language] = {
    "en-IN": Language.EN_IN, "hi-IN": Language.HI_IN, "te-IN": Language.TE_IN,
    "ta-IN": Language.TA_IN, "kn-IN": Language.KN_IN, "ml-IN": Language.ML_IN,
    "mr-IN": Language.MR_IN, "gu-IN": Language.GU_IN, "pa-IN": Language.PA_IN,
    "bn-IN": Language.BN_IN, "as-IN": Language.AS_IN, "od-IN": Language.OR_IN,
    "en-US": Language.EN_IN, "en-GB": Language.EN_IN,
}

# BCP-47 string → pipecat Language enum for TTS / ElevenLabs STT (uses base variants)
_TTS_LANG: dict[str, Language] = {
    "en-IN": Language.EN, "hi-IN": Language.HI, "te-IN": Language.TE,
    "ta-IN": Language.TA, "kn-IN": Language.KN, "ml-IN": Language.ML,
    "mr-IN": Language.MR, "gu-IN": Language.GU, "pa-IN": Language.PA,
    "bn-IN": Language.BN, "od-IN": Language.OR,
    "en-US": Language.EN, "en-GB": Language.EN,
}

# BCP-47 string → Deepgram language code (short form)
_DEEPGRAM_LANG: dict[str, str] = {
    "en-IN": "en-IN", "hi-IN": "hi", "te-IN": "te", "ta-IN": "ta",
    "kn-IN": "kn", "ml-IN": "ml", "mr-IN": "mr", "gu-IN": "gu",
    "pa-IN": "pa", "bn-IN": "bn", "en-US": "en-US", "en-GB": "en-GB",
}

logger = logging.getLogger(__name__)



# ---------------------------------------------------------------------------
# Pipecat 0.0.104 compatibility fix
#
# LLMContextAggregatorPair (universal) stores tool results as:
#   {"role": "tool", "content": "...", "tool_call_id": "..."}  (OpenAI format)
#
# AnthropicLLMContext extends OpenAILLMContext (NOT the universal LLMContext),
# so _get_llm_invocation_params takes the legacy path and passes context.messages
# directly to the Anthropic API — skipping the adapter that would convert
# role="tool" → {"role":"user","content":[{"type":"tool_result",...}]}.
#
# Fix: override the `messages` property to apply from_standard_message conversion
# on the fly before returning, while keeping _messages in raw OpenAI format so
# that _update_function_call_result can still find and update tool results by
# tool_call_id.
# ---------------------------------------------------------------------------
class _AnthropicContextFixed:
    """Mixin that overrides .messages to convert OpenAI-format tool messages
    to Anthropic format just-in-time, without touching _messages."""

    @property
    def messages(self):  # type: ignore[override]
        import copy as _copy
        msgs = []
        for m in self._messages:  # type: ignore[attr-defined]
            converted = self.from_standard_message(_copy.deepcopy(m))  # type: ignore[attr-defined]
            msgs.append(converted)
        # Merge consecutive same-role messages (Anthropic requires alternating roles)
        i = 0
        while i < len(msgs) - 1:
            curr = msgs[i]
            nxt = msgs[i + 1]
            if curr["role"] == nxt["role"]:
                if isinstance(curr.get("content"), str):
                    curr["content"] = [{"type": "text", "text": curr["content"]}]
                if isinstance(nxt.get("content"), str):
                    nxt["content"] = [{"type": "text", "text": nxt["content"]}]
                if isinstance(curr.get("content"), list) and isinstance(nxt.get("content"), list):
                    curr["content"].extend(nxt["content"])
                msgs.pop(i + 1)
            else:
                i += 1
        return msgs


INACTIVITY_TIMEOUT_SECS = 30
MAX_FOLLOWUPS = 2
FOLLOWUP_PROMPTS = [
    "Are you still there? Is there anything I can help you with?",
    "I haven't heard from you. If you have no further questions, I'll end the call now. Goodbye!",
]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

class _SpeechTracker(FrameProcessor):
    """Intercepts TranscriptionFrames to reset the inactivity timer."""

    def __init__(self, state: dict[str, Any]):
        super().__init__()
        self._state = state

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)
        if isinstance(frame, TranscriptionFrame):
            self._state["last_speech"] = asyncio.get_running_loop().time()
            self._state["followup_count"] = 0


class _MetricsLogger(FrameProcessor):
    """Logs per-turn latency breakdown and LLM token usage, and accumulates call-level metrics."""

    def __init__(self):
        super().__init__()
        self._turn_start: float | None = None
        # accumulators
        self._response_latencies: list[float] = []
        self._stt_ttfbs: list[float] = []
        self._llm_ttfbs: list[float] = []
        self._tts_ttfbs: list[float] = []
        self._prompt_tokens: int = 0
        self._completion_tokens: int = 0
        self._total_tokens: int = 0
        self._tts_chars: int = 0

    def get_summary(self) -> dict:
        """Return aggregated call-level metrics for saving to the DB."""
        def avg(lst):
            return round(sum(lst) / len(lst)) if lst else None
        return {
            "turns": len(self._response_latencies),
            "avg_response_latency_ms": avg(self._response_latencies),
            "avg_stt_ttfb_ms": avg(self._stt_ttfbs),
            "avg_llm_ttfb_ms": avg(self._llm_ttfbs),
            "avg_tts_ttfb_ms": avg(self._tts_ttfbs),
            "total_prompt_tokens": self._prompt_tokens,
            "total_completion_tokens": self._completion_tokens,
            "total_tokens": self._total_tokens,
            "total_tts_chars": self._tts_chars,
        }

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)

        now = asyncio.get_running_loop().time()

        if isinstance(frame, UserStoppedSpeakingFrame):
            self._turn_start = now
            logger.info("[LAG] ── user stopped speaking ──")

        elif isinstance(frame, TTSStartedFrame):
            if self._turn_start is not None:
                ms = (now - self._turn_start) * 1000
                self._response_latencies.append(ms)
                logger.info("[LAG] ▶ bot started speaking — total response latency: %.0f ms", ms)
                self._turn_start = None

        elif isinstance(frame, MetricsFrame):
            for m in frame.data:
                if isinstance(m, TTFBMetricsData):
                    ms = m.value * 1000
                    p = m.processor
                    if "STT" in p:
                        self._stt_ttfbs.append(ms)
                    elif "LLM" in p:
                        self._llm_ttfbs.append(ms)
                    elif "TTS" in p:
                        self._tts_ttfbs.append(ms)
                    logger.info("[LAG] TTFB %s (%s): %.0f ms", p, m.model or "-", ms)
                elif isinstance(m, ProcessingMetricsData):
                    logger.info(
                        "[LAG] Processing %s (%s): %.0f ms",
                        m.processor, m.model or "-", m.value * 1000,
                    )
                elif isinstance(m, LLMUsageMetricsData):
                    u = m.value
                    self._prompt_tokens += u.prompt_tokens
                    self._completion_tokens += u.completion_tokens
                    self._total_tokens += u.total_tokens
                    logger.info(
                        "[TOKENS] %s (%s) — prompt: %d  completion: %d  total: %d",
                        m.processor, m.model or "-",
                        u.prompt_tokens, u.completion_tokens, u.total_tokens,
                    )
                elif isinstance(m, TTSUsageMetricsData):
                    self._tts_chars += m.value
                    logger.info("[TOKENS] TTS chars %s: %d", m.processor, m.value)



class _ErrorCollector(FrameProcessor):
    """Collects ErrorFrames so they can be saved to the DB after the call ends."""

    def __init__(self):
        super().__init__()
        self.errors: list[str] = []

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)
        if isinstance(frame, ErrorFrame) and frame.error:
            self.errors.append(str(frame.error))


async def _inactivity_monitor(
    task: PipelineTask,
    call_sid: str | None,
    state: dict[str, Any],
) -> None:
    """Poll every second; send follow-up prompts after silence, then hang up."""
    try:
        while True:
            await asyncio.sleep(1)
            now = asyncio.get_running_loop().time()
            if now - state["last_speech"] < INACTIVITY_TIMEOUT_SECS:
                continue

            idx = state["followup_count"]
            if idx >= MAX_FOLLOWUPS:
                logger.info("Inactivity: max follow-ups reached — hanging up %s", call_sid)
                if call_sid:
                    try:
                        hangup_call(call_sid)
                    except Exception as exc:
                        logger.error("Hangup error: %s", exc)
                return

            prompt = FOLLOWUP_PROMPTS[idx]
            logger.info("Inactivity follow-up #%d: %r", idx + 1, prompt)
            state["followup_count"] += 1
            state["last_speech"] = now
            await task.queue_frames([TTSSpeakFrame(text=prompt)])
    except asyncio.CancelledError:
        pass


async def _read_start_event(websocket: WebSocket) -> dict:
    """
    Consume WebSocket messages until Twilio sends the 'start' event.
    Returns the contents of msg["start"]. The websocket remains usable
    for the subsequent Pipecat transport (which reads via websocket.receive()).
    """
    while True:
        raw = await websocket.receive_text()
        msg = json.loads(raw)
        if msg.get("event") == "start":
            return msg["start"]


# ---------------------------------------------------------------------------
# Main entry point (called by inbound and outbound routers)
# ---------------------------------------------------------------------------

async def handle_media_stream(
    websocket: WebSocket,
    speaker: str = "priya",
    system_prompt: str | None = None,
) -> None:
    await websocket.accept()
    logger.info("=== PIPECAT HANDLER: websocket accepted ===")

    try:
        # Read Twilio start event to get stream/call identifiers and per-call config
        start = await _read_start_event(websocket)
        stream_sid: str = start.get("streamSid", "")
        call_sid: str = start.get("callSid", "")
        custom: dict = start.get("customParameters", {})
        started_at = datetime.now(timezone.utc)
    except Exception as exc:
        logger.error("Failed to read Twilio start event: %s", exc, exc_info=True)
        return

    if custom.get("speaker"):
        speaker = custom["speaker"]
    language: str | None = custom.get("language") or None
    if custom.get("system_prompt"):
        system_prompt = custom["system_prompt"]

    effective_prompt = system_prompt or settings.SYSTEM_PROMPT

    # Load agent config (skills + provider settings)
    skills: list[dict] = []
    stt_provider = "sarvam:saarika:v2.5"
    tts_provider = "sarvam:bulbul:v3"
    llm_provider = settings.LLM_PROVIDER
    llm_model = ""
    greeting = ""
    who_speaks_first = "agent"
    pronunciation_rules: list[dict] = []
    dynamic_variables: list[dict] = []
    agent: dict = {}
    agent_id = custom.get("agent_id")
    if agent_id:
        try:
            agent = await get_agent(agent_id)
            if agent:
                if agent.get("skill_ids"):
                    skills = await get_skills_by_ids(agent["skill_ids"])
                    logger.info("Loaded %d skill(s) for agent %s", len(skills), agent_id)
                if agent.get("stt_provider"):
                    stt_provider = agent["stt_provider"]
                if agent.get("tts_provider"):
                    tts_provider = agent["tts_provider"]
                if agent.get("speaker"):
                    speaker = agent["speaker"]
                if agent.get("language"):
                    language = agent["language"]
                if agent.get("llm_provider"):
                    llm_provider = agent["llm_provider"]
                if agent.get("llm_model"):
                    llm_model = agent["llm_model"]
                greeting = agent.get("greeting") or ""
                who_speaks_first = agent.get("who_speaks_first") or "agent"
                pronunciation_rules = agent.get("pronunciation_rules") or []
                dynamic_variables = agent.get("dynamic_variables") or []
        except Exception as exc:
            logger.error("Failed to load agent config: %s", exc)

    logger.info(
        "Stream started: %s | call=%s | speaker=%s | lang=%s | prompt=%r",
        stream_sid, call_sid, speaker, language, effective_prompt[:60],
    )

    # Apply dynamic variable substitution ({{name}} tokens in prompt)
    effective_prompt = apply_dynamic_vars(effective_prompt, agent, custom)

    # Append pronunciation rules to system prompt
    pron_note = build_pronunciation_note(pronunciation_rules)
    if pron_note:
        effective_prompt = effective_prompt.rstrip() + "\n\n" + pron_note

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

    # ── STT ───────────────────────────────────────────────────────────────────
    _el_stt_session = None  # track aiohttp session for ElevenLabs STT cleanup
    logger.info("STT provider: %s | TTS provider: %s | speaker: %s", stt_provider, tts_provider, speaker)
    if stt_provider.startswith("deepgram"):
        from deepgram import LiveOptions
        from pipecat.services.deepgram import DeepgramSTTService
        _dg_model = stt_provider.split(":", 1)[1] if ":" in stt_provider else "nova-2"
        _dg_lang = _DEEPGRAM_LANG.get(language, "multi") if language else "multi"
        stt = DeepgramSTTService(
            api_key=settings.DEEPGRAM_API_KEY,
            live_options=LiveOptions(
                model=_dg_model,
                language=_dg_lang,
                smart_format=True,
            ),
        )
    elif stt_provider.startswith("elevenlabs"):
        import aiohttp
        from pipecat.services.elevenlabs import ElevenLabsSTTService
        _el_stt_session: aiohttp.ClientSession | None = aiohttp.ClientSession()
        _el_stt_lang = _TTS_LANG.get(language) if language else None
        stt = ElevenLabsSTTService(
            api_key=settings.ELEVENLABS_API_KEY,
            aiohttp_session=_el_stt_session,
            settings=ElevenLabsSTTService.Settings(
                model="scribe",
                language=_el_stt_lang if _el_stt_lang else None,
            ),
        )
    else:
        _sarvam_stt_model = stt_provider.split(":", 1)[1] if ":" in stt_provider else "saarika:v2.5"
        stt = SarvamSTTService(
            api_key=settings.SARVAM_API_KEY,
            settings=SarvamSTTService.Settings(
                model=_sarvam_stt_model,
                language=_STT_LANG.get(language) if language else None,
            ),
        )

    # ── LLM ───────────────────────────────────────────────────────────────────
    if llm_provider == "claude":
        from pipecat.services.anthropic.llm import AnthropicLLMService
        llm = AnthropicLLMService(
            api_key=settings.ANTHROPIC_API_KEY,
            settings=AnthropicLLMService.Settings(
                model=llm_model or settings.ANTHROPIC_MODEL,
            ),
        )
    else:
        from pipecat.services.openai.llm import OpenAILLMService
        llm = OpenAILLMService(
            api_key=settings.OPENAI_API_KEY,
            settings=OpenAILLMService.Settings(
                model=llm_model or settings.OPENAI_MODEL,
            ),
        )

    # ── TTS ───────────────────────────────────────────────────────────────────
    if tts_provider == "elevenlabs":
        from pipecat.services.elevenlabs import ElevenLabsTTSService
        tts = ElevenLabsTTSService(
            api_key=settings.ELEVENLABS_API_KEY,
            sample_rate=8000,
            text_aggregation_mode=TextAggregationMode.SENTENCE,
            settings=ElevenLabsTTSService.Settings(
                voice=speaker,
                model="eleven_turbo_v2_5",
            ),
        )
    elif tts_provider.startswith("deepgram"):
        from pipecat.services.deepgram import DeepgramTTSService
        tts = DeepgramTTSService(
            api_key=settings.DEEPGRAM_API_KEY,
            sample_rate=8000,
            settings=DeepgramTTSService.Settings(
                voice=speaker,
            ),
        )
    else:
        _tts_lang_str = language or settings.SARVAM_LANGUAGE  # e.g. "hi-IN"
        tts = SarvamTTSService(
            api_key=settings.SARVAM_API_KEY,
            sample_rate=8000,
            text_aggregation_mode=TextAggregationMode.SENTENCE,
            settings=SarvamTTSService.Settings(
                model="bulbul:v3",
                voice=speaker,
                language=_TTS_LANG.get(_tts_lang_str, Language.HI),
            ),
        )

    # ── Context & aggregators ─────────────────────────────────────────────────
    messages = [{"role": "system", "content": effective_prompt}]

    def _make_skill_handler(s):
        async def _handler(params):
            result = await execute_skill(s, dict(params.arguments))
            await params.result_callback(result)
        return _handler

    # Built-in tools — always registered for every agent

    _RAG_TOOL_OPENAI = {
        "type": "function",
        "function": {
            "name": "query_knowledge_base",
            "description": (
                "Query the knowledge base for information about employees, office "
                "policies, rules, procedures, or any other topic stored in the knowledge base. "
                "Call this exactly once before answering any question that may be in the knowledge base."
            ),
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
        },
    }
    _RAG_TOOL_CLAUDE = {
        "name": "query_knowledge_base",
        "description": (
            "Query the knowledge base for information about employees, office "
            "policies, rules, procedures, or any other topic stored in the knowledge base. "
            "Call this exactly once before answering any question that may be in the knowledge base."
        ),
        "input_schema": {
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

    async def _rag_handler(params):
        await task.queue_frame(TTSSpeakFrame("Let me check that for you."))
        question = (params.arguments or {}).get("question", "")
        result = await _rag_query(question)
        await params.result_callback(result)

    # Built-in end_call tool — always registered for every agent
    _HANGUP_TOOL_OPENAI = {
        "type": "function",
        "function": {
            "name": "end_call",
            "description": (
                "Hang up the phone call. Call this when the user says goodbye, "
                "thank you and goodbye, wants to end the call, or the conversation "
                "is naturally complete. Always say a brief farewell before calling this."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    }
    _HANGUP_TOOL_CLAUDE = {
        "name": "end_call",
        "description": (
            "Hang up the phone call. Call this when the user says goodbye, "
            "thank you and goodbye, wants to end the call, or the conversation "
            "is naturally complete. Always say a brief farewell before calling this."
        ),
        "input_schema": {"type": "object", "properties": {}, "required": []},
    }

    async def _hangup_handler(params):
        await params.result_callback({"status": "ending"})
        await asyncio.sleep(2)  # Let the farewell TTS finish playing
        try:
            hangup_call(call_sid)
        except Exception as exc:
            logger.error("Hangup error: %s", exc)

    if llm_provider == "claude":
        from pipecat.services.anthropic.llm import AnthropicLLMContext
        from app.core.skill_executor import execute_skill, skill_to_claude_tool

        # Apply the Pipecat 0.0.104 compatibility fix (see _AnthropicContextFixed above)
        class _FixedAnthropicContext(_AnthropicContextFixed, AnthropicLLMContext):
            pass

        seen_names: set[str] = {"end_call"}  # reserve built-in name
        tool_defs = []
        for s in skills:
            t = skill_to_claude_tool(s)
            if t and t.get("name") not in seen_names:
                seen_names.add(t["name"])
                tool_defs.append(t)
                llm.register_function(t["name"], _make_skill_handler(s))
            elif t:
                logger.warning("Skipping duplicate skill tool name: %r", t.get("name"))
        tool_defs.append(_HANGUP_TOOL_CLAUDE)
        tool_defs.append(_RAG_TOOL_CLAUDE)
        llm.register_function("end_call", _hangup_handler)
        llm.register_function("query_knowledge_base", _rag_handler)
        context = _FixedAnthropicContext(
            messages=[],
            tools=tool_defs,
            system=effective_prompt,
        )
    else:  # openai
        from pipecat.processors.aggregators.openai_llm_context import OpenAILLMContext
        from app.core.skill_executor import execute_skill, skill_to_openai_tool
        seen_names: set[str] = {"end_call"}  # reserve built-in name
        tool_defs = []
        for s in skills:
            t = skill_to_openai_tool(s)
            name = t.get("function", {}).get("name") if t else None
            if t and name not in seen_names:
                seen_names.add(name)
                tool_defs.append(t)
                llm.register_function(name, _make_skill_handler(s))
            elif t:
                logger.warning("Skipping duplicate skill tool name: %r", name)
        tool_defs.append(_HANGUP_TOOL_OPENAI)
        tool_defs.append(_RAG_TOOL_OPENAI)
        llm.register_function("end_call", _hangup_handler)
        llm.register_function("query_knowledge_base", _rag_handler)
        context = OpenAILLMContext(messages=messages, tools=tool_defs)

    state: dict[str, Any] = {
        "last_speech": asyncio.get_running_loop().time(),
        "followup_count": 0,
    }
    speech_tracker = _SpeechTracker(state)
    metrics_logger = _MetricsLogger()
    error_collector = _ErrorCollector()

    user_aggregator, assistant_aggregator = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(
            vad_analyzer=SileroVADAnalyzer(
                params=VADParams(
                    confidence=0.7,
                    start_secs=0.2,
                    stop_secs=0.5,
                    min_volume=0.3,
                )
            ),
        ),
    )
    # ── Pipeline ──────────────────────────────────────────────────────────────
    pipeline = Pipeline([
        transport.input(),
        stt,
        speech_tracker,
        user_aggregator,
        llm,
        tts,
        metrics_logger,
        error_collector,
        transport.output(),
        assistant_aggregator,
    ])

    task = PipelineTask(
        pipeline,
        params=PipelineParams(
            audio_in_sample_rate=8000,
            audio_out_sample_rate=8000,
            allow_interruptions=True,
            enable_metrics=True,
            enable_usage_metrics=True,
        ),
    )

    monitor: asyncio.Task | None = None

    @transport.event_handler("on_client_connected")
    async def on_connected(transport, client):
        nonlocal monitor
        logger.info("=== PIPECAT: client connected (who_speaks_first=%s) ===", who_speaks_first)
        state["last_speech"] = asyncio.get_running_loop().time()
        if who_speaks_first != "user":
            if greeting:
                await task.queue_frames([TTSSpeakFrame(text=greeting)])
            else:
                context.add_message({"role": "user", "content": "Hello"})
                await task.queue_frames([LLMRunFrame()])
        monitor = asyncio.create_task(
            _inactivity_monitor(task, call_sid, state)
        )

    @transport.event_handler("on_client_disconnected")
    async def on_disconnected(transport, client):
        logger.info("=== PIPECAT: client disconnected ===")
        if monitor:
            monitor.cancel()
        await task.cancel()

    runner = PipelineRunner(handle_sigint=False, force_gc=True)
    logger.info("=== PIPECAT: starting pipeline runner ===")
    try:
        await runner.run(task)
    except Exception as exc:
        logger.error("Pipeline runner error: %s", exc, exc_info=True)
    finally:
        logger.info("=== PIPECAT: pipeline finished ===")
        if monitor:
            monitor.cancel()
        # Save conversation history to DB (filter to user/assistant turns only)
        conversation = [
            {"role": m["role"], "content": m["content"]}
            for m in (context.messages or [])
            if isinstance(m, dict) and m.get("role") in ("user", "assistant")
            and isinstance(m.get("content"), str)
        ]
        if call_sid and started_at:
            await update_call_completed(
                call_sid, conversation, started_at,
                barge_in_count=0,
                metrics=metrics_logger.get_summary(),
                pipeline_errors=error_collector.errors or None,
                engine_mode="pipeline",
            )
        if _el_stt_session and not _el_stt_session.closed:
            await _el_stt_session.close()
