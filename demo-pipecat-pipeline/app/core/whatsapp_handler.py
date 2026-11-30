"""
WhatsApp Cloud API call handler (Meta / Pipecat).

Uses SmallWebRTCTransport (WebRTC audio) instead of Twilio's mulaw stream.
Supports both engine_mode paths:
  - "pipeline"  → Sarvam/Deepgram/ElevenLabs STT + OpenAI/Claude LLM + TTS
  - "realtime"  → OpenAI Realtime API (same as realtime_handler.py)
"""
import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.frames.frames import LLMRunFrame, TTSSpeakFrame, TranscriptionFrame, Frame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.tts_service import TextAggregationMode
from pipecat.transports.network.small_webrtc import SmallWebRTCTransport, SmallWebRTCParams

from app.config import settings
from app.services.db import get_agent, get_skills_by_ids, update_call_completed
from app.core.agent_utils import apply_dynamic_vars, build_pronunciation_note
from app.core.pipecat_handler import (
    _AnthropicContextFixed,
    _SpeechTracker,
    _MetricsLogger,
    _ErrorCollector,
    INACTIVITY_TIMEOUT_SECS,
    MAX_FOLLOWUPS,
    FOLLOWUP_PROMPTS,
    _STT_LANG,
    _TTS_LANG,
    _DEEPGRAM_LANG,
)

logger = logging.getLogger(__name__)


async def _inactivity_monitor(task: PipelineTask, state: dict[str, Any]) -> None:
    try:
        while True:
            await asyncio.sleep(1)
            now = asyncio.get_running_loop().time()
            if now - state["last_speech"] < INACTIVITY_TIMEOUT_SECS:
                continue
            idx = state["followup_count"]
            if idx >= MAX_FOLLOWUPS:
                logger.info("[WA] Inactivity: max follow-ups reached — ending session")
                await task.cancel()
                return
            prompt = FOLLOWUP_PROMPTS[idx]
            logger.info("[WA] Inactivity follow-up #%d", idx + 1)
            state["followup_count"] += 1
            state["last_speech"] = now
            await task.queue_frames([TTSSpeakFrame(text=prompt)])
    except asyncio.CancelledError:
        pass


# ---------------------------------------------------------------------------
# Pipeline path
# ---------------------------------------------------------------------------

async def _run_pipeline(transport: SmallWebRTCTransport, agent: dict, call_id: str) -> list[dict]:
    from pipecat.transcriptions.language import Language

    lang        = agent.get("language") or None
    speaker     = agent.get("speaker") or "priya"
    stt_prov    = agent.get("stt_provider") or "sarvam:saarika:v2.5"
    tts_prov    = agent.get("tts_provider") or "sarvam:bulbul:v3"
    llm_prov    = agent.get("llm_provider") or settings.LLM_PROVIDER
    llm_model   = agent.get("llm_model") or ""
    greeting    = agent.get("greeting") or ""
    who_first   = agent.get("who_speaks_first") or "agent"
    pron_rules  = agent.get("pronunciation_rules") or []
    prompt      = agent.get("prompt") or settings.SYSTEM_PROMPT

    prompt = apply_dynamic_vars(prompt, agent, {})
    pron_note = build_pronunciation_note(pron_rules)
    if pron_note:
        prompt = prompt.rstrip() + "\n\n" + pron_note

    # ── STT ──────────────────────────────────────────────────────
    _el_stt_session = None
    if stt_prov.startswith("deepgram"):
        from deepgram import LiveOptions
        from pipecat.services.deepgram import DeepgramSTTService
        _dg_model = stt_prov.split(":", 1)[1] if ":" in stt_prov else "nova-2"
        _dg_lang  = _DEEPGRAM_LANG.get(lang, "multi") if lang else "multi"
        stt = DeepgramSTTService(
            api_key=settings.DEEPGRAM_API_KEY,
            live_options=LiveOptions(model=_dg_model, language=_dg_lang, smart_format=True),
        )
    elif stt_prov.startswith("elevenlabs"):
        import aiohttp
        from pipecat.services.elevenlabs import ElevenLabsSTTService
        _el_stt_session = aiohttp.ClientSession()
        _el_lang = _TTS_LANG.get(lang) if lang else None
        stt = ElevenLabsSTTService(
            api_key=settings.ELEVENLABS_API_KEY,
            aiohttp_session=_el_stt_session,
            model="scribe_v2",
            params=ElevenLabsSTTService.InputParams(language=_el_lang) if _el_lang else None,
        )
    else:
        from pipecat.services.sarvam.stt import SarvamSTTService
        _sarvam_model = stt_prov.split(":", 1)[1] if ":" in stt_prov else "saarika:v2.5"
        stt = SarvamSTTService(
            api_key=settings.SARVAM_API_KEY,
            model=_sarvam_model,
            params=SarvamSTTService.InputParams(
                language=_STT_LANG.get(lang) if lang else None
            ),
        )

    # ── LLM ──────────────────────────────────────────────────────
    if llm_prov == "claude":
        from pipecat.services.anthropic.llm import AnthropicLLMService
        llm = AnthropicLLMService(
            api_key=settings.ANTHROPIC_API_KEY,
            model=llm_model or settings.ANTHROPIC_MODEL,
        )
    else:
        from pipecat.services.openai.llm import OpenAILLMService
        llm = OpenAILLMService(
            api_key=settings.OPENAI_API_KEY,
            model=llm_model or settings.OPENAI_MODEL,
        )

    # ── TTS ──────────────────────────────────────────────────────
    if tts_prov == "elevenlabs":
        from pipecat.services.elevenlabs import ElevenLabsTTSService
        tts = ElevenLabsTTSService(
            api_key=settings.ELEVENLABS_API_KEY,
            voice_id=speaker,
            model="eleven_turbo_v2_5",
            sample_rate=16000,
            text_aggregation_mode=TextAggregationMode.SENTENCE,
        )
    elif tts_prov.startswith("deepgram"):
        from pipecat.services.deepgram import DeepgramTTSService
        tts = DeepgramTTSService(
            api_key=settings.DEEPGRAM_API_KEY,
            voice=speaker,
            sample_rate=16000,
        )
    else:
        from pipecat.services.sarvam.tts import SarvamTTSService
        from pipecat.transcriptions.language import Language
        _tts_lang_str = lang or settings.SARVAM_LANGUAGE
        tts = SarvamTTSService(
            api_key=settings.SARVAM_API_KEY,
            model="bulbul:v3",
            voice_id=speaker,
            sample_rate=16000,
            text_aggregation_mode=TextAggregationMode.SENTENCE,
            params=SarvamTTSService.InputParams(
                language=_TTS_LANG.get(_tts_lang_str, Language.HI),
            ),
        )

    # ── Tools / context ───────────────────────────────────────────
    skills: list[dict] = []
    if agent.get("skill_ids"):
        skills = await get_skills_by_ids(agent["skill_ids"])

    from app.core.skill_executor import execute_skill

    def _make_skill_handler(s):
        async def _handler(params):
            result = await execute_skill(s, dict(params.arguments))
            await params.result_callback(result)
        return _handler

    _HANGUP_OPENAI = {"type": "function", "function": {
        "name": "end_call",
        "description": "End the WhatsApp call. Say farewell before calling this.",
        "parameters": {"type": "object", "properties": {}, "required": []},
    }}
    _HANGUP_CLAUDE = {
        "name": "end_call",
        "description": "End the WhatsApp call. Say farewell before calling this.",
        "input_schema": {"type": "object", "properties": {}, "required": []},
    }

    async def _hangup_handler(params):
        await params.result_callback({"status": "ending"})
        await asyncio.sleep(2)
        await task.cancel()

    if llm_prov == "claude":
        from pipecat.services.anthropic.llm import AnthropicLLMContext
        from app.core.skill_executor import skill_to_claude_tool

        class _FixedCtx(_AnthropicContextFixed, AnthropicLLMContext):
            pass

        seen: set[str] = {"end_call"}
        tool_defs = []
        for s in skills:
            t = skill_to_claude_tool(s)
            if t and t.get("name") not in seen:
                seen.add(t["name"]); tool_defs.append(t)
                llm.register_function(t["name"], _make_skill_handler(s))
        tool_defs.append(_HANGUP_CLAUDE)
        llm.register_function("end_call", _hangup_handler)
        context = _FixedCtx(messages=[], tools=tool_defs, system=prompt)
    else:
        from pipecat.processors.aggregators.openai_llm_context import OpenAILLMContext
        from app.core.skill_executor import skill_to_openai_tool

        seen: set[str] = {"end_call"}
        tool_defs = []
        for s in skills:
            t = skill_to_openai_tool(s)
            name = t.get("function", {}).get("name") if t else None
            if t and name not in seen:
                seen.add(name); tool_defs.append(t)
                llm.register_function(name, _make_skill_handler(s))
        tool_defs.append(_HANGUP_OPENAI)
        llm.register_function("end_call", _hangup_handler)
        context = OpenAILLMContext(
            messages=[{"role": "system", "content": prompt}],
            tools=tool_defs,
        )

    state = {"last_speech": asyncio.get_running_loop().time(), "followup_count": 0}
    speech_tracker  = _SpeechTracker(state)
    metrics_logger  = _MetricsLogger()
    error_collector = _ErrorCollector()

    user_agg, asst_agg = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(
            vad_analyzer=SileroVADAnalyzer(
                params=VADParams(confidence=0.7, start_secs=0.2, stop_secs=0.5, min_volume=0.3)
            ),
        ),
    )

    pipeline = Pipeline([
        transport.input(),
        stt, speech_tracker, user_agg,
        llm, tts,
        metrics_logger, error_collector,
        transport.output(),
        asst_agg,
    ])

    task = PipelineTask(
        pipeline,
        params=PipelineParams(
            audio_in_sample_rate=16000,
            audio_out_sample_rate=16000,
            allow_interruptions=True,
            enable_metrics=True,
            enable_usage_metrics=True,
        ),
    )

    monitor: asyncio.Task | None = None

    @transport.event_handler("on_client_connected")
    async def on_connected(transport, client):
        nonlocal monitor
        state["last_speech"] = asyncio.get_running_loop().time()
        if who_first != "user":
            if greeting:
                await task.queue_frames([TTSSpeakFrame(text=greeting)])
            else:
                context.add_message({"role": "user", "content": "Hello"})
                await task.queue_frames([LLMRunFrame()])
        monitor = asyncio.create_task(_inactivity_monitor(task, state))

    @transport.event_handler("on_client_disconnected")
    async def on_disconnected(transport, client):
        if monitor:
            monitor.cancel()
        await task.cancel()

    runner = PipelineRunner(handle_sigint=False, force_gc=True)
    try:
        await runner.run(task)
    finally:
        if monitor:
            monitor.cancel()
        if _el_stt_session and not _el_stt_session.closed:
            await _el_stt_session.close()

    return [
        {"role": m["role"], "content": m["content"]}
        for m in (context.messages or [])
        if isinstance(m, dict) and m.get("role") in ("user", "assistant")
        and isinstance(m.get("content"), str)
    ]


# ---------------------------------------------------------------------------
# Realtime path
# ---------------------------------------------------------------------------

async def _run_realtime(transport: SmallWebRTCTransport, agent: dict, call_id: str) -> list[dict]:
    """OpenAI Realtime via SmallWebRTCTransport — mirrors realtime_handler.py."""
    from app.core.realtime_handler import handle_realtime_stream_with_transport
    return await handle_realtime_stream_with_transport(transport, agent, call_id)


# ---------------------------------------------------------------------------
# Public entry point (called by whatsapp router)
# ---------------------------------------------------------------------------

async def handle_whatsapp_call(webrtc_connection, agent_id: str, call_id: str) -> None:
    """
    Main entry point for a WhatsApp call.
    webrtc_connection — SmallWebRTCConnection created from Meta's SDP offer.
    """
    started_at = datetime.now(timezone.utc)
    logger.info("[WA] Call started: call_id=%s agent_id=%s", call_id, agent_id)

    agent: dict = {}
    try:
        agent = await get_agent(agent_id) or {}
    except Exception as exc:
        logger.error("[WA] Failed to load agent %s: %s", agent_id, exc)

    engine_mode = agent.get("engine_mode", "pipeline")

    transport = SmallWebRTCTransport(
        webrtc_connection=webrtc_connection,
        params=SmallWebRTCParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
        ),
    )

    conversation: list[dict] = []
    try:
        if engine_mode == "realtime":
            conversation = await _run_realtime(transport, agent, call_id)
        else:
            conversation = await _run_pipeline(transport, agent, call_id)
    except Exception as exc:
        logger.error("[WA] Handler error: %s", exc, exc_info=True)
    finally:
        logger.info("[WA] Call ended: call_id=%s", call_id)
        if call_id:
            try:
                await update_call_completed(
                    call_id, conversation, started_at,
                    barge_in_count=0,
                    engine_mode=engine_mode,
                )
            except Exception as exc:
                logger.warning("[WA] Failed to save call record: %s", exc)
