"""
Browser WebSocket voice handler — no Twilio required.

Browser sends raw Int16 PCM at 16 kHz mono (binary WebSocket frames).
Server sends raw Int16 PCM at 16 kHz mono (binary WebSocket frames).

On connect the browser sends a JSON config message first:
  {"type": "config", "prompt": "...", "stt_provider": "...", ...}
This overrides any DB-loaded values so the live preview always uses
the current form state, not the last-saved version.

Pipeline:
  Browser WS (raw PCM) → BrowserFrameSerializer → FastAPIWebsocketTransport
    → STT
    → SpeechTracker
    → LLMUserAggregator (with SileroVAD)
    → LLM
    → ThinkingTracker
    → BotResponseTracker
    → TTS (16 kHz)
    → FastAPIWebsocketTransport → Browser WS
    → LLMAssistantAggregator
"""
import asyncio
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import WebSocket

# VAD
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams

# Frames
from pipecat.frames.frames import (
    AudioRawFrame,
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    ErrorFrame,
    Frame,
    InputAudioRawFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMRunFrame,
    LLMTextFrame,
    StartInterruptionFrame,
    TranscriptionFrame,
    TTSSpeakFrame,
    TTSStartedFrame,
    TTSTextFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)

# Pipeline
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineParams, PipelineTask  # deprecated — use pipecat.pipeline.worker
# from pipecat.pipeline.worker import PipelineParams, PipelineTask

from pipecat.adapters.schemas.function_schema import FunctionSchema
from pipecat.adapters.schemas.tools_schema import ToolsSchema

# Universal LLM context aggregators
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)

# Frame processor
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

# Serializer
from pipecat.serializers.base_serializer import FrameSerializer

# TTS
from pipecat.services.tts_service import TextAggregationMode

# Transport
from pipecat.transports.websocket.fastapi import (
    FastAPIWebsocketParams,
    FastAPIWebsocketTransport,
)

# OpenAI Realtime
from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService
from pipecat.services.openai.realtime.events import (
    SessionProperties,
    AudioConfiguration,
    AudioInput,
    AudioOutput,
    InputAudioTranscription,
    SemanticTurnDetection,
)

# Language
from pipecat.transcriptions.language import Language

# App config & utils
from app.config import settings
from app.core.agent_utils import apply_dynamic_vars, build_pronunciation_note
from app.core.rag import _rag_query
from app.services.db import get_agent, get_skills_by_ids

logger = logging.getLogger(__name__)

_RAG_DESC = (
    "Query the knowledge base for information about employees, office "
    "policies, rules, procedures, or any other topic stored in the knowledge base. "
    "Call this exactly once before answering any question that may be in the knowledge base."
)

async def _realtime_rag_handler(params):
    question = (params.arguments or {}).get("question", "")
    result = await _rag_query(question)
    await params.result_callback(result)

BROWSER_SAMPLE_RATE = 16000

# BCP-47 string → pipecat Language enum for Sarvam STT (uses _IN variants)
_STT_LANG: dict[str, Language] = {
    "en-IN": Language.EN_IN, "hi-IN": Language.HI_IN, "te-IN": Language.TE_IN,
    "ta-IN": Language.TA_IN, "kn-IN": Language.KN_IN, "ml-IN": Language.ML_IN,
    "mr-IN": Language.MR_IN, "gu-IN": Language.GU_IN, "pa-IN": Language.PA_IN,
    "bn-IN": Language.BN_IN, "as-IN": Language.AS_IN, "od-IN": Language.OR_IN,
    "en-US": Language.EN_IN, "en-GB": Language.EN_IN,
}

_TTS_LANG: dict[str, Language] = {
    "en-IN": Language.EN, "hi-IN": Language.HI, "te-IN": Language.TE,
    "ta-IN": Language.TA, "kn-IN": Language.KN, "ml-IN": Language.ML,
    "mr-IN": Language.MR, "gu-IN": Language.GU, "pa-IN": Language.PA,
    "bn-IN": Language.BN, "od-IN": Language.OR,
    "en-US": Language.EN, "en-GB": Language.EN,
}

_DEEPGRAM_LANG: dict[str, str] = {
    "en-IN": "en-IN", "hi-IN": "hi", "te-IN": "te", "ta-IN": "ta",
    "kn-IN": "kn", "ml-IN": "ml", "mr-IN": "mr", "gu-IN": "gu",
    "pa-IN": "pa", "bn-IN": "bn", "en-US": "en-US", "en-GB": "en-GB",
}

INACTIVITY_TIMEOUT_SECS = 60  # longer timeout for browser testing
MAX_FOLLOWUPS = 2
FOLLOWUP_PROMPTS = [
    "Are you still there? Is there anything I can help you with?",
    "I haven't heard from you. I'll end the session now. Goodbye!",
]


# ---------------------------------------------------------------------------
# Browser frame serializer — raw Int16 PCM binary frames
# ---------------------------------------------------------------------------

class BrowserFrameSerializer(FrameSerializer):
    """
    Serializes/deserializes raw Int16 PCM audio at BROWSER_SAMPLE_RATE.
    The browser sends binary WebSocket messages containing Int16 PCM samples.
    The server sends binary WebSocket messages containing Int16 PCM samples.
    """

    async def serialize(self, frame: Frame) -> bytes | None:
        if isinstance(frame, AudioRawFrame):
            return frame.audio
        return None

    async def deserialize(self, data: str | bytes) -> Frame | None:
        if isinstance(data, bytes) and len(data) > 0:
            return InputAudioRawFrame(
                audio=data,
                num_channels=1,
                sample_rate=BROWSER_SAMPLE_RATE,
            )
        return None


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

async def _ws_send_event(websocket: WebSocket, event: dict) -> None:
    """Send a JSON event to the browser (transcript, error, status, etc.)."""
    try:
        await websocket.send_text(json.dumps(event))
    except Exception:
        pass


async def _read_config_message(websocket: WebSocket) -> dict:
    """
    Read the first WebSocket message expecting a JSON config payload.
    Returns the parsed dict or {} on timeout/error.
    """
    try:
        raw = await asyncio.wait_for(websocket.receive(), timeout=3.0)
        if raw.get("text"):
            data = json.loads(raw["text"])
            if isinstance(data, dict) and data.get("type") == "config":
                logger.info(
                    "_read_config_message: received config with keys=%s prompt_len=%d",
                    [k for k in data if k != "prompt"],
                    len(data.get("prompt") or ""),
                )
                return data
        logger.warning("_read_config_message: first message was not a text config (raw keys=%s)", list(raw.keys()))
    except asyncio.TimeoutError:
        logger.warning("_read_config_message: timed out waiting for config (3s)")
    except Exception as exc:
        logger.warning("_read_config_message: error reading config: %s", exc)
    return {}


class _SpeechTracker(FrameProcessor):
    def __init__(self, state: dict[str, Any], websocket: WebSocket):
        super().__init__()
        self._state = state
        self._ws = websocket

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)
        if isinstance(frame, UserStartedSpeakingFrame):
            logger.info("[BROWSER DBG] UserStartedSpeaking")
        elif isinstance(frame, UserStoppedSpeakingFrame):
            logger.info("[BROWSER DBG] UserStoppedSpeaking")
        elif isinstance(frame, TranscriptionFrame):
            self._state["last_speech"] = asyncio.get_running_loop().time()
            self._state["followup_count"] = 0
            logger.info("[BROWSER DBG] Transcription: %r", frame.text)
            if frame.text and frame.text.strip():
                await _ws_send_event(self._ws, {"type": "transcript", "role": "user", "text": frame.text.strip()})


class _PipelineDebugLogger(FrameProcessor):
    """Logs every notable frame passing between user_aggregator and the LLM."""

    _AUDIO_LOG_EVERY = 200  # log a heartbeat every N InputAudioRawFrames

    def __init__(self, label: str):
        super().__init__()
        self._label = label
        self._audio_count = 0

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)
        dir_s = "↓" if direction == FrameDirection.DOWNSTREAM else "↑"
        if isinstance(frame, InputAudioRawFrame):
            self._audio_count += 1
            if self._audio_count % self._AUDIO_LOG_EVERY == 0:
                logger.info("[BROWSER DBG] %s %s audio heartbeat #%d", self._label, dir_s, self._audio_count)
        elif isinstance(frame, (
            UserStartedSpeakingFrame, UserStoppedSpeakingFrame,
            BotStartedSpeakingFrame, BotStoppedSpeakingFrame,
            TranscriptionFrame,
            LLMFullResponseStartFrame, LLMFullResponseEndFrame,
            StartInterruptionFrame,
            TTSStartedFrame,
            ErrorFrame,
        )):
            extra = ""
            if isinstance(frame, TranscriptionFrame):
                extra = f" text={frame.text!r}"
            elif isinstance(frame, ErrorFrame):
                extra = f" error={frame.error!r}"
            logger.info(
                "[BROWSER DBG] %s %s %s%s",
                self._label, dir_s, type(frame).__name__, extra,
            )
        elif not isinstance(frame, (AudioRawFrame, InputAudioRawFrame)):
            logger.debug(
                "[BROWSER DBG] %s %s %s",
                self._label, dir_s, type(frame).__name__,
            )


class _ThinkingTracker(FrameProcessor):
    """Sends thinking start/end events to the browser so it can show an indicator."""

    def __init__(self, websocket: WebSocket):
        super().__init__()
        self._ws = websocket

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)
        if isinstance(frame, LLMFullResponseStartFrame):
            await _ws_send_event(self._ws, {"type": "thinking"})
        elif isinstance(frame, LLMFullResponseEndFrame):
            await _ws_send_event(self._ws, {"type": "thinking_done"})


class _BotResponseTracker(FrameProcessor):
    """Collects LLM text tokens and sends the full bot turn to the browser.

    Uses a _collecting flag (gated by LLMFullResponseStartFrame/EndFrame) plus
    per-frame ID deduplication. This handles Pipecat 0.0.108's RTVIProcessor
    which re-emits TextFrames a second time — frames re-emitted after the
    EndFrame arrive while _collecting=False and are silently dropped, so they
    never contaminate the next turn's buffer.
    """

    def __init__(self, websocket: WebSocket):
        super().__init__()
        self._ws = websocket
        self._buf: list[str] = []
        self._seen: set[int] = set()
        self._collecting = False

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)

        dir_s = "↓DS" if direction == FrameDirection.DOWNSTREAM else "↑US"

        if isinstance(frame, StartInterruptionFrame):
            logger.info("[BOT-TRACKER] StartInterruption %s — reset", dir_s)
            self._buf = []
            self._seen.clear()
            self._collecting = False
            return
        if isinstance(frame, (LLMFullResponseStartFrame, LLMFullResponseEndFrame,
                               LLMTextFrame, TTSSpeakFrame)):
            in_seen = frame.id in self._seen
            logger.info(
                "[BOT-TRACKER] %s %s id=%s in_seen=%s collecting=%s buf_len=%d text=%r",
                type(frame).__name__, dir_s, frame.id, in_seen,
                self._collecting, len(self._buf),
                getattr(frame, "text", "")[:40] if isinstance(frame, LLMTextFrame) else "",
            )
        if direction != FrameDirection.DOWNSTREAM:
            return
        if isinstance(frame, TTSSpeakFrame) and frame.text:
            if frame.id not in self._seen:
                self._seen.add(frame.id)
                await _ws_send_event(self._ws, {"type": "transcript", "role": "bot", "text": frame.text})
        elif isinstance(frame, LLMFullResponseStartFrame):
            if frame.id not in self._seen:
                self._buf = []
                self._seen = {frame.id}
                self._collecting = True
                logger.info("[BOT-TRACKER] → collecting=True (new turn)")
        elif isinstance(frame, LLMTextFrame) and frame.text:
            if self._collecting and frame.id not in self._seen:
                self._seen.add(frame.id)
                self._buf.append(frame.text)
        elif isinstance(frame, LLMFullResponseEndFrame):
            if self._collecting and frame.id not in self._seen:
                self._collecting = False
                self._seen.add(frame.id)
                if self._buf:
                    text = "".join(self._buf).strip()
                    self._buf = []
                    logger.info("[BOT-TRACKER] → sending transcript len=%d", len(text))
                    if text:
                        await _ws_send_event(self._ws, {"type": "transcript", "role": "bot", "text": text})


class _ErrorCollector(FrameProcessor):
    """Collects ErrorFrames and forwards them to the browser as error events."""

    def __init__(self, websocket: WebSocket):
        super().__init__()
        self._ws = websocket
        self.errors: list[str] = []

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)
        if isinstance(frame, ErrorFrame) and frame.error:
            msg = str(frame.error)
            self.errors.append(msg)
            await _ws_send_event(self._ws, {"type": "error", "message": msg})


# Compatibility fix for Anthropic context with universal aggregator
class _AnthropicContextFixed:
    @property
    def messages(self):
        import copy as _copy
        msgs = []
        for m in self._messages:
            converted = self.from_standard_message(_copy.deepcopy(m))
            msgs.append(converted)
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


async def _inactivity_monitor(
    task: PipelineTask,
    state: dict[str, Any],
    speak_fn,  # async callable(text: str) → sends the follow-up to the pipeline
) -> None:
    try:
        while True:
            await asyncio.sleep(1)
            now = asyncio.get_running_loop().time()
            if now - state["last_speech"] < INACTIVITY_TIMEOUT_SECS:
                continue
            idx = state["followup_count"]
            if idx >= MAX_FOLLOWUPS:
                logger.info("Browser session: inactivity max follow-ups — ending")
                await task.cancel()
                return
            prompt = FOLLOWUP_PROMPTS[idx]
            logger.info("Browser inactivity follow-up #%d: %r", idx + 1, prompt)
            state["followup_count"] += 1
            state["last_speech"] = now
            await speak_fn(prompt)
    except asyncio.CancelledError:
        pass


# ---------------------------------------------------------------------------
# Main entry point (called by browser router)
# ---------------------------------------------------------------------------

async def handle_browser_stream(
    websocket: WebSocket,
    agent_id: str | None = None,
) -> None:
    await websocket.accept()
    session_id = str(uuid.uuid4())[:8]
    logger.info("=== BROWSER HANDLER: session %s started ===", session_id)

    # Read form config sent by the browser before audio starts
    config_override = await _read_config_message(websocket)
    if config_override:
        logger.info("Browser session %s: received form config override", session_id)

    # Use agent_id from config if not provided in query param
    effective_agent_id = agent_id or config_override.get("agent_id") or None

    # Defaults
    speaker = settings.__dict__.get("SARVAM_DEFAULT_SPEAKER", "priya")
    language: str | None = None
    stt_provider = "sarvam:saarika:v2.5"
    tts_provider = "sarvam:bulbul:v3"
    llm_provider = settings.LLM_PROVIDER
    llm_model = ""
    greeting = ""
    effective_prompt = settings.SYSTEM_PROMPT
    who_speaks_first = "agent"
    skills: list[dict] = []
    agent: dict | None = None

    if effective_agent_id:
        try:
            agent = await get_agent(effective_agent_id)
            if agent:
                if agent.get("skill_ids"):
                    skills = await get_skills_by_ids(agent["skill_ids"])
                    logger.info("Loaded %d skill(s)", len(skills))
                if agent.get("prompt"):
                    effective_prompt = agent["prompt"]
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
        except Exception as exc:
            logger.error("Failed to load agent config: %s", exc)

    # Apply form config overrides (current form values take priority over DB)
    if config_override.get("prompt"):
        effective_prompt = config_override["prompt"]
    if config_override.get("stt_provider"):
        stt_provider = config_override["stt_provider"]
    if config_override.get("tts_provider"):
        tts_provider = config_override["tts_provider"]
    if config_override.get("speaker"):
        speaker = config_override["speaker"]
    if config_override.get("language") is not None:
        language = config_override["language"] or None
    if config_override.get("llm_provider"):
        llm_provider = config_override["llm_provider"]
    if config_override.get("llm_model"):
        llm_model = config_override["llm_model"]
    if "greeting" in config_override:
        greeting = config_override["greeting"] or ""
    if config_override.get("who_speaks_first"):
        who_speaks_first = config_override["who_speaks_first"]

    # Apply pronunciation rules and dynamic variables to prompt
    # Form override values take priority over DB values for both
    pron_rules = config_override.get("pronunciation_rules") or (agent or {}).get("pronunciation_rules") or []
    eff_agent = dict(agent or {})
    if config_override.get("dynamic_variables") is not None:
        eff_agent["dynamic_variables"] = config_override["dynamic_variables"]
    effective_prompt = apply_dynamic_vars(effective_prompt, eff_agent, {})
    if pron_rules:
        effective_prompt += "\n\n" + build_pronunciation_note(pron_rules)

    logger.info(
        "Browser session %s | agent=%s | stt=%s | tts=%s | llm=%s/%s | lang=%s | who_speaks_first=%s | config_override_keys=%s",
        session_id, effective_agent_id, stt_provider, tts_provider, llm_provider, llm_model or "default",
        language, who_speaks_first, list(config_override.keys()) if config_override else "none",
    )

    # ── Transport ─────────────────────────────────────────────────────────────
    transport = FastAPIWebsocketTransport(
        websocket=websocket,
        params=FastAPIWebsocketParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            add_wav_header=False,
            serializer=BrowserFrameSerializer(),
        ),
    )

    # ── STT ───────────────────────────────────────────────────────────────────
    _el_stt_session = None
    if stt_provider.startswith("deepgram"):
        from pipecat.services.deepgram import DeepgramSTTService
        _dg_model = stt_provider.split(":", 1)[1] if ":" in stt_provider else "nova-2"
        _dg_lang = _DEEPGRAM_LANG.get(language, "multi") if language else "multi"
        stt = DeepgramSTTService(
            api_key=settings.DEEPGRAM_API_KEY,
            settings=DeepgramSTTService.Settings(
                model=_dg_model,
                language=_dg_lang,
                smart_format=True,
            ),
        )
    elif stt_provider.startswith("elevenlabs"):
        import aiohttp
        from pipecat.services.elevenlabs import ElevenLabsSTTService
        _el_stt_session = aiohttp.ClientSession()
        _el_stt_lang = _TTS_LANG.get(language) if language else None
        stt = ElevenLabsSTTService(
            api_key=settings.ELEVENLABS_API_KEY,
            aiohttp_session=_el_stt_session,
            settings=ElevenLabsSTTService.Settings(
                model="scribe_v2",
                language=_el_stt_lang if _el_stt_lang else None,
            ),
        )
    else:
        from pipecat.services.sarvam.stt import SarvamSTTService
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

    # ── TTS (16 kHz for browser) ───────────────────────────────────────────────
    if tts_provider == "elevenlabs":
        from pipecat.services.elevenlabs import ElevenLabsTTSService
        tts = ElevenLabsTTSService(
            api_key=settings.ELEVENLABS_API_KEY,
            sample_rate=BROWSER_SAMPLE_RATE,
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
            sample_rate=BROWSER_SAMPLE_RATE,
            settings=DeepgramTTSService.Settings(
                voice=speaker,
            ),
        )
    else:
        from pipecat.services.sarvam.tts import SarvamTTSService
        _tts_lang_str = language or settings.SARVAM_LANGUAGE
        tts = SarvamTTSService(
            api_key=settings.SARVAM_API_KEY,
            sample_rate=BROWSER_SAMPLE_RATE,
            text_aggregation_mode=TextAggregationMode.SENTENCE,
            settings=SarvamTTSService.Settings(
                model="bulbul:v3",
                voice=speaker,
                language=_TTS_LANG.get(_tts_lang_str, Language.HI),
            ),
        )

    # ── Context & tools ────────────────────────────────────────────────────────
    def _make_skill_handler(s):
        async def _handler(params):
            from app.core.skill_executor import execute_skill
            result = await execute_skill(s, dict(params.arguments))
            await params.result_callback(result)
        return _handler

    _HANGUP_TOOL_CLAUDE = {
        "name": "end_call",
        "description": (
            "End the conversation session. Call this when the user says goodbye "
            "or the conversation is naturally complete. Always say a brief farewell first."
        ),
        "input_schema": {"type": "object", "properties": {}, "required": []},
    }
    _RAG_TOOL_CLAUDE = {
        "name": "query_knowledge_base",
        "description": _RAG_DESC,
        "input_schema": {
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "The specific question to search the knowledge base for."}
            },
            "required": ["question"],
        },
    }

    # Will be set after task is created
    _task_ref: list[PipelineTask] = []

    async def _hangup_handler(params):
        await params.result_callback({"status": "ending"})
        await asyncio.sleep(2)
        await _ws_send_event(websocket, {"type": "end"})
        if _task_ref:
            await _task_ref[0].cancel()

    if llm_provider == "claude":
        from pipecat.services.anthropic.llm import AnthropicLLMContext
        from app.core.skill_executor import skill_to_claude_tool

        class _FixedAnthropicContext(_AnthropicContextFixed, AnthropicLLMContext):
            pass

        seen_names: set[str] = {"end_call"}
        tool_defs: list[FunctionSchema] = []
        for s in skills:
            t = skill_to_claude_tool(s)
            if t and t.get("name") not in seen_names:
                seen_names.add(t["name"])
                tool_defs.append(t)
                llm.register_function(t["name"], _make_skill_handler(s))
        tool_defs.append(_HANGUP_TOOL_CLAUDE)
        tool_defs.append(_RAG_TOOL_CLAUDE)
        tools = ToolsSchema(standard_tools=tool_defs)
        llm.register_function("end_call", _hangup_handler)
        llm.register_function("query_knowledge_base", _realtime_rag_handler)
        context = _FixedAnthropicContext(messages=[], tools=tools, system=effective_prompt)
    else:
        from pipecat.processors.aggregators.llm_context import LLMContext
        from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
        from app.core.skill_executor import skill_to_openai_tool

        seen_names: set[str] = {"end_call"}
        tool_defs: list[FunctionSchema] = []

        for s in skills:
            t = skill_to_openai_tool(s)
            name = t.get("function", {}).get("name") if t else None
            if t and name not in seen_names:
                seen_names.add(name)
                func = t.get("function", {})
                params_schema = func.get("parameters", {})
                tool_defs.append(
                    FunctionSchema(
                        name=func.get("name"),
                        description=func.get("description", ""),
                        properties=params_schema.get("properties", {}),
                        required=params_schema.get("required", []),
                    )
                )
                llm.register_function(name, _make_skill_handler(s))

        # Add hangup tool as FunctionSchema
        tool_defs.append(
            FunctionSchema(
                name="end_call",
                description=(
                    "End the conversation session. Call this when the user says goodbye "
                    "or the conversation is naturally complete. Always say a brief farewell first."
                ),
                properties={},
                required=[],
            )
        )
        tool_defs.append(
            FunctionSchema(
                name="query_knowledge_base",
                description=_RAG_DESC,
                properties={"question": {"type": "string", "description": "The specific question to search the knowledge base for."}},
                required=["question"],
            )
        )
        llm.register_function("end_call", _hangup_handler)
        llm.register_function("query_knowledge_base", _realtime_rag_handler)

        tools = ToolsSchema(standard_tools=tool_defs)
        messages = [{"role": "system", "content": effective_prompt}]
        context = LLMContext(messages=messages, tools=tools)

    state: dict[str, Any] = {
        "last_speech": asyncio.get_running_loop().time(),
        "followup_count": 0,
    }
    speech_tracker   = _SpeechTracker(state, websocket)
    thinking_tracker = _ThinkingTracker(websocket)
    bot_tracker      = _BotResponseTracker(websocket)
    error_collector  = _ErrorCollector(websocket)
    pre_llm_logger   = _PipelineDebugLogger("pre-llm")
    post_llm_logger  = _PipelineDebugLogger("post-llm")

    user_aggregator, assistant_aggregator = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(
            vad_analyzer=SileroVADAnalyzer(
                params=VADParams(confidence=0.5, start_secs=0.2, stop_secs=0.8, min_volume=0.05)
            ),
        ),
    )

    # ── Pipeline ──────────────────────────────────────────────────────────────
    pipeline = Pipeline([
        transport.input(),
        stt,
        speech_tracker,
        user_aggregator,
        pre_llm_logger,
        llm,
        post_llm_logger,
        thinking_tracker,
        bot_tracker,
        tts,
        error_collector,
        transport.output(),
        assistant_aggregator,
    ])

    task = PipelineTask(
        pipeline,
        params=PipelineParams(
            audio_in_sample_rate=BROWSER_SAMPLE_RATE,
            audio_out_sample_rate=BROWSER_SAMPLE_RATE,
            allow_interruptions=True,
            enable_metrics=True,
        ),
    )
    _task_ref.append(task)

    monitor: asyncio.Task | None = None

    @transport.event_handler("on_client_connected")
    async def on_connected(transport, client):
        nonlocal monitor
        logger.info("=== BROWSER: client connected, session %s ===", session_id)
        state["last_speech"] = asyncio.get_running_loop().time()
        if who_speaks_first == "agent":
            if greeting:
                await task.queue_frames([TTSSpeakFrame(text=greeting)])
            else:
                context.add_message({"role": "user", "content": "Hello"})
                await task.queue_frames([LLMRunFrame()])

        async def _pipeline_speak(text: str) -> None:
            await task.queue_frames([TTSSpeakFrame(text=text)])

        monitor = asyncio.create_task(_inactivity_monitor(task, state, _pipeline_speak))

    @transport.event_handler("on_client_disconnected")
    async def on_disconnected(transport, client):
        logger.info("=== BROWSER: client disconnected, session %s ===", session_id)
        if monitor:
            monitor.cancel()
        await task.cancel()

    runner = PipelineRunner(handle_sigint=False, force_gc=True)
    try:
        await runner.run(task)
    except Exception as exc:
        logger.error("Browser pipeline error: %s", exc, exc_info=True)
        await _ws_send_event(websocket, {"type": "error", "message": str(exc)})
    finally:
        logger.info("=== BROWSER: pipeline finished, session %s ===", session_id)
        if monitor:
            monitor.cancel()
        if _el_stt_session and not _el_stt_session.closed:
            await _el_stt_session.close()


# ---------------------------------------------------------------------------
# Realtime entry point (browser ↔ OpenAI Realtime via proxy)
# ---------------------------------------------------------------------------

async def handle_browser_realtime_stream(
    websocket: WebSocket,
    agent_id: str | None = None,
) -> None:
    # from pipecat.services.openai_realtime_beta.openai import OpenAIRealtimeBetaLLMService
    # from pipecat.services.openai_realtime_beta.context import OpenAIRealtimeLLMContext
    from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService
    from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
)
    # from pipecat.services.openai_realtime.context import OpenAIRealtimeLLMContext
    await websocket.accept()
    session_id = str(uuid.uuid4())[:8]
    logger.info("=== BROWSER REALTIME: session %s started ===", session_id)

    # Read form config sent by the browser before audio starts
    config_override = await _read_config_message(websocket)
    if config_override:
        logger.info("Browser realtime session %s: received form config override", session_id)

    effective_agent_id = agent_id or config_override.get("agent_id") or None

    realtime_model = "gpt-realtime-2"
    realtime_voice = "alloy"
    effective_prompt = settings.SYSTEM_PROMPT
    greeting = ""
    language = ""
    who_speaks_first = "agent"
    skills: list[dict] = []
    agent: dict | None = None

    if effective_agent_id:
        try:
            agent = await get_agent(effective_agent_id)
            if agent:
                if agent.get("skill_ids"):
                    skills = await get_skills_by_ids(agent["skill_ids"])
                if agent.get("prompt"):
                    effective_prompt = agent["prompt"]
                if agent.get("realtime_model"):
                    realtime_model = agent["realtime_model"]
                if agent.get("realtime_voice"):
                    realtime_voice = agent["realtime_voice"]
                greeting = agent.get("greeting") or ""
                language = agent.get("language") or ""
                who_speaks_first = agent.get("who_speaks_first") or "agent"
        except Exception as exc:
            logger.error("Failed to load agent config: %s", exc)

    # Apply form config overrides
    if config_override.get("prompt"):
        effective_prompt = config_override["prompt"]
    if config_override.get("realtime_model"):
        realtime_model = config_override["realtime_model"]
    if config_override.get("realtime_voice"):
        realtime_voice = config_override["realtime_voice"]
    if "greeting" in config_override:
        greeting = config_override["greeting"] or ""
    if config_override.get("language") is not None:
        language = config_override["language"] or ""
    if config_override.get("who_speaks_first"):
        who_speaks_first = config_override["who_speaks_first"]

    # Apply pronunciation rules and dynamic variables to prompt
    pron_rules = config_override.get("pronunciation_rules") or (agent or {}).get("pronunciation_rules") or []
    eff_agent = dict(agent or {})
    if config_override.get("dynamic_variables") is not None:
        eff_agent["dynamic_variables"] = config_override["dynamic_variables"]
    effective_prompt = apply_dynamic_vars(effective_prompt, eff_agent, {})
    if pron_rules:
        effective_prompt += "\n\n" + build_pronunciation_note(pron_rules)

    from app.core.realtime_shared import build_realtime_prompt, LANG_ISO
    effective_prompt = build_realtime_prompt(effective_prompt, language)

    if greeting and who_speaks_first == "agent":
        effective_prompt += f'\n\nIMPORTANT: Open this conversation by saying exactly: "{greeting}"'

    logger.info(
        "Browser realtime session %s | agent=%s | model=%s | voice=%s | who_speaks_first=%s | config_override_keys=%s",
        session_id, effective_agent_id, realtime_model, realtime_voice, who_speaks_first,
        list(config_override.keys()) if config_override else "none",
    )

    transport = FastAPIWebsocketTransport(
        websocket=websocket,
        params=FastAPIWebsocketParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            add_wav_header=False,
            serializer=BrowserFrameSerializer(),
        ),
    )

    # Build tool_defs before LLM so they can be included in session_properties
    _END_SESSION_TOOL = {
        "type": "function",
        "name": "end_call",
        "description": (
            "End the conversation session. Call this when the user says goodbye "
            "or the conversation is naturally complete. Always say a brief farewell first."
        ),
        "parameters": {"type": "object", "properties": {}, "required": []},
    }

    _task_ref: list[PipelineTask] = []

    async def _end_session_handler(params):
        await params.result_callback({"status": "ending"})
        await asyncio.sleep(2)
        await _ws_send_event(websocket, {"type": "end"})
        if _task_ref:
            await _task_ref[0].cancel()

    def _make_skill_handler(s):
        async def _handler(params):
            from app.core.skill_executor import execute_skill
            result = await execute_skill(s, dict(params.arguments))
            await params.result_callback(result)
        return _handler

    from app.core.skill_executor import skill_to_realtime_tool
    seen_names: set[str] = {"end_call"}
    tool_defs = []
    skill_handlers: dict = {}
    for s in skills:
        t = skill_to_realtime_tool(s)
        name = t.get("name") if t else None
        if t and name not in seen_names:
            seen_names.add(name)
            tool_defs.append(
                FunctionSchema(
                    name=t.get("name"),
                    description=t.get("description", ""),
                    properties=t.get("parameters", {}).get("properties", {}),
                    required=t.get("parameters", {}).get("required", []),
                )
            )
            skill_handlers[name] = _make_skill_handler(s)

    tool_defs.append(
        FunctionSchema(
            name="end_call",
            description="End the call",
            properties={},
            required=[],
        )
    )
    tool_defs.append(
        FunctionSchema(
            name="query_knowledge_base",
            description=_RAG_DESC,
            properties={"question": {"type": "string", "description": "The specific question to search the knowledge base for."}},
            required=["question"],
        )
    )

    tools = ToolsSchema(standard_tools=tool_defs)

    # Build session_properties using the beta events format
    from pipecat.services.openai_realtime.events import (
        SessionProperties as SessionProperties,
        TurnDetection as TurnDetection,
        InputAudioTranscription as InputAudioTranscription,
    )
    iso = LANG_ISO.get(language) if language else None
    session_properties = SessionProperties(
        instructions=effective_prompt,
        voice=realtime_voice,
        input_audio_transcription=InputAudioTranscription(model="whisper-1", language=iso),
        turn_detection=TurnDetection(
            type="server_vad",
            threshold=0.5,
            prefix_padding_ms=200,
            silence_duration_ms=500,
        ),
        tools=tools,
    )

    llm = OpenAIRealtimeLLMService(
        api_key=settings.OPENAI_API_KEY,
        settings=OpenAIRealtimeLLMService.Settings(
            model=realtime_model,
            session_properties=session_properties,
        ),
    )
    for name, handler in skill_handlers.items():
        llm.register_function(name, handler)
    llm.register_function("end_call", _end_session_handler)
    llm.register_function("query_knowledge_base", _realtime_rag_handler)

    context = LLMContext(
        messages=[
            {
                "role": "system",
                "content": effective_prompt,
            }
        ],
        tools=tools,
    )

    context_aggregator = LLMContextAggregatorPair(context)

    state: dict[str, Any] = {
        "last_speech": asyncio.get_running_loop().time(),
        "followup_count": 0,
    }
    # In realtime mode TranscriptionFrame is emitted DOWNSTREAM from llm,
    # so speech_tracker must be placed after llm to intercept user transcripts.
    speech_tracker = _SpeechTracker(state, websocket)
    bot_tracker    = _BotResponseTracker(websocket)

    pipeline = Pipeline([
        transport.input(),
        speech_tracker, # before llm — catches upstream TranscriptionFrames
        context_aggregator.user(),
        llm,   
        bot_tracker,
        transport.output(),
        context_aggregator.assistant(),
    ])

    task = PipelineTask(
        pipeline,
        params=PipelineParams(
            audio_in_sample_rate=BROWSER_SAMPLE_RATE,
            audio_out_sample_rate=BROWSER_SAMPLE_RATE,
            allow_interruptions=True,
        ),
    )
    _task_ref.append(task)

    monitor: asyncio.Task | None = None

    @transport.event_handler("on_client_connected")
    async def on_connected(transport, client):
        nonlocal monitor
        logger.info("=== BROWSER REALTIME: client connected, session %s ===", session_id)
        state["last_speech"] = asyncio.get_running_loop().time()
        if who_speaks_first == "agent":
            # TTSSpeakFrame is not handled by OpenAIRealtimeBetaLLMService.
            # Greeting text (if any) was injected into the system prompt above;
            # just trigger the LLM and it will open with that greeting.
            context.add_message({"role": "user", "content": "Hello"})
            await task.queue_frames([LLMRunFrame()])

        async def _realtime_speak(text: str) -> None:
            # Realtime API doesn't process TTSSpeakFrame; inject as user message
            # so the LLM generates and speaks the follow-up via the Realtime API.
            context.add_message({"role": "user", "content": text})
            await task.queue_frames([LLMRunFrame()])

        monitor = asyncio.create_task(_inactivity_monitor(task, state, _realtime_speak))

    @transport.event_handler("on_client_disconnected")
    async def on_disconnected(transport, client):
        logger.info("=== BROWSER REALTIME: client disconnected, session %s ===", session_id)
        if monitor:
            monitor.cancel()
        await task.cancel()

    runner = PipelineRunner(handle_sigint=False, force_gc=True)
    try:
        await runner.run(task)
    except Exception as exc:
        logger.error("Browser realtime pipeline error: %s", exc, exc_info=True)
        await _ws_send_event(websocket, {"type": "error", "message": str(exc)})
    finally:
        logger.info("=== BROWSER REALTIME: pipeline finished, session %s ===", session_id)
        if monitor:
            monitor.cancel()