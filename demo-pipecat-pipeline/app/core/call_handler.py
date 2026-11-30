"""
Core WebSocket call handler for Twilio Media Streams.

Audio pipeline per turn:
  1. VAD buffers mulaw chunks, detects end-of-speech (400ms silence after ≥160ms speech)
  2. Captured audio → Sarvam STT → transcript
  3. Transcript → LLM (streaming) → sentences
  4. Each sentence → Sarvam TTS immediately (pipelined)
  5. Audio chunks streamed back to Twilio

Audio drop + cooldown:
  - All incoming audio is dropped while the AI task is active (greeting/STT/LLM/TTS)
  - After the task ends, audio is discarded for TTS_COOLDOWN_SECS (1.5 s) to let
    speakerphone echo / TTS tail dissipate before VAD resumes listening
  - This prevents empty-transcript STT calls caused by inter-sentence echo gaps
"""
import asyncio
import base64
import json
import logging
from datetime import datetime, timezone
from typing import Any

from fastapi import WebSocket

from app.core.audio_utils import calculate_rms, mulaw_to_wav
from app.services.db import get_agent, get_skills_by_ids, update_call_completed
from app.services.llm import stream_llm_sentences
from app.services.sarvam import speech_to_text, stream_tts_chunks
from app.services.twilio_service import hangup_call

logger = logging.getLogger(__name__)

# VAD
SILENCE_RMS_THRESHOLD = 200
SILENCE_CHUNKS_REQUIRED = 20   # ~400ms
MIN_SPEECH_CHUNKS = 8          # ~160ms

# Inactivity follow-up
INACTIVITY_TIMEOUT_SECS = 30   # seconds of silence before follow-up
MAX_FOLLOWUPS           = 2    # hang up after this many unanswered follow-ups

# After AI finishes speaking, ignore incoming audio for this long to let
# speakerphone echo / TTS tail dissipate before starting VAD.
TTS_COOLDOWN_SECS = 1.5


async def handle_media_stream(
    websocket: WebSocket,
    speaker: str = "priya",
    system_prompt: str | None = None,
) -> None:
    await websocket.accept()

    stream_sid: str | None = None
    call_sid: str | None = None
    started_at: datetime | None = None
    audio_buffer: list[bytes] = []
    silence_count: int = 0
    speech_detected: bool = False
    conversation_history: list[dict] = []
    skills: list[dict] = []
    stt_language: str | None = None

    # state["task"]           — current active asyncio.Task (None when idle)
    # state["generation"]     — incremented on every barge-in; prevents stale finally
    #                           blocks from clearing state that belongs to a newer task
    # state["speaking"]       — True while TTS chunks are being sent to Twilio
    # state["tts_end"]        — monotonic time when last TTS chunk was sent
    # state["last_speech"]    — monotonic time of last user speech (updated on STT hit)
    # state["followup_count"] — number of unanswered follow-up prompts sent
    # state["barge_in_count"] — total confirmed barge-ins this call
    state: dict[str, Any] = {
        "task": None, "generation": 0,
        "speaking": False, "tts_end": 0.0,
        "last_speech": 0.0, "followup_count": 0,
        "barge_in_count": 0,
    }
    monitor_task: asyncio.Task | None = None

    try:
        async for raw_message in websocket.iter_text():
            message: dict[str, Any] = json.loads(raw_message)
            msg_type = message.get("event")

            if msg_type == "connected":
                logger.info("Media stream connected")

            elif msg_type == "start":
                stream_sid = message["start"]["streamSid"]
                call_sid = message["start"].get("callSid")
                started_at = datetime.now(timezone.utc)
                # Per-call config arrives via Twilio <Parameter> elements
                custom = message["start"].get("customParameters", {})
                if custom.get("speaker"):
                    speaker = custom["speaker"]
                if custom.get("language"):
                    stt_language = custom["language"]
                if custom.get("system_prompt"):
                    system_prompt = custom["system_prompt"]
                # Load skills if an agent_id was passed
                agent_id = custom.get("agent_id")
                if agent_id:
                    try:
                        agent = await get_agent(agent_id)
                        if agent and agent.get("skill_ids"):
                            skills = await get_skills_by_ids(agent["skill_ids"])
                            logger.info("Loaded %d skill(s) for agent %s", len(skills), agent_id)
                    except Exception as exc:
                        logger.error("Failed to load agent skills: %s", exc)
                logger.info("Stream started: %s | call=%s | speaker=%s | skills=%d | prompt=%r",
                            stream_sid, call_sid, speaker, len(skills), (system_prompt or "")[:60])
                state["last_speech"] = asyncio.get_event_loop().time()
                state["task"] = asyncio.create_task(
                    _send_greeting(websocket, stream_sid, conversation_history, state, speaker, system_prompt)
                )
                monitor_task = asyncio.create_task(
                    _inactivity_monitor(websocket, stream_sid, call_sid, conversation_history, state, speaker, system_prompt)
                )

            elif msg_type == "media":
                chunk = base64.b64decode(message["media"]["payload"])
                rms = calculate_rms(chunk)

                # ── Drop all audio while AI task is running (TTS or STT/LLM) ──
                # Clear the buffer so no stale echo is captured.
                if state["task"] and not state["task"].done():
                    audio_buffer = []
                    silence_count = 0
                    speech_detected = False
                    continue

                # ── TTS cooldown: discard audio briefly after AI finishes ──────
                # Gives speakerphone echo / TTS tail ~1.5 s to dissipate before
                # VAD starts listening, preventing empty-transcript STT calls.
                if (asyncio.get_event_loop().time() - state["tts_end"]) < TTS_COOLDOWN_SECS:
                    audio_buffer = []
                    silence_count = 0
                    speech_detected = False
                    continue

                # ── VAD — only runs when AI is fully idle and cooldown elapsed ──
                if rms > SILENCE_RMS_THRESHOLD:
                    audio_buffer.append(chunk)
                    silence_count = 0
                    speech_detected = True
                elif speech_detected:
                    silence_count += 1
                    audio_buffer.append(chunk)

                    if silence_count >= SILENCE_CHUNKS_REQUIRED:
                        if len(audio_buffer) >= MIN_SPEECH_CHUNKS:
                            captured = bytes().join(audio_buffer)
                            state["task"] = asyncio.create_task(
                                _process_speech(
                                    websocket, stream_sid, captured,
                                    conversation_history, state, speaker, system_prompt, skills,
                                    stt_language,
                                )
                            )
                        audio_buffer = []
                        silence_count = 0
                        speech_detected = False

            elif msg_type == "stop":
                logger.info("Stream stopped: %s", stream_sid)
                break

    except Exception as exc:
        logger.error("WebSocket error: %s", exc, exc_info=True)
    finally:
        if monitor_task:
            monitor_task.cancel()
        if state["task"]:
            state["task"].cancel()
        if call_sid and started_at:
            await update_call_completed(call_sid, conversation_history, started_at,
                                        barge_in_count=state["barge_in_count"])
        try:
            await websocket.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

async def _send_greeting(
    websocket: WebSocket,
    stream_sid: str,
    history: list[dict],
    state: dict,
    speaker: str = "priya",
    system_prompt: str | None = None,
) -> None:
    my_generation = state["generation"]
    try:
        state["speaking"] = True
        async for chunk_b64 in stream_tts_chunks("Hello", speaker):
            try:
                await websocket.send_text(json.dumps({
                    "event": "media", "streamSid": stream_sid,
                    "media": {"payload": chunk_b64},
                }))
            except RuntimeError:
                return
    except asyncio.CancelledError:
        logger.info("Greeting cancelled (barge-in)")
    except Exception as exc:
        logger.error("Greeting error: %s", exc, exc_info=True)
    finally:
        state["speaking"] = False
        state["tts_end"] = asyncio.get_event_loop().time()
        if state["generation"] == my_generation:
            state["task"] = None


async def _process_speech(
    websocket: WebSocket,
    stream_sid: str | None,
    raw_audio: bytes,
    history: list[dict],
    state: dict,
    speaker: str = "priya",
    system_prompt: str | None = None,
    skills: list[dict] | None = None,
    stt_language: str | None = None,
) -> None:
    my_generation = state["generation"]
    try:
        wav_bytes = mulaw_to_wav(raw_audio)
        transcript = await speech_to_text(wav_bytes, language=stt_language)
        if not transcript:
            logger.debug("Empty transcript — skipping")
            return
        logger.info("User said: %s", transcript)
        # Reset inactivity tracking on real speech
        state["last_speech"] = asyncio.get_event_loop().time()
        state["followup_count"] = 0

        await _run_llm_tts_pipeline(
            websocket, stream_sid, transcript,
            history, state, speaker, system_prompt, skills,
        )
    except asyncio.CancelledError:
        logger.info("Processing cancelled (barge-in)")
    except Exception as exc:
        logger.error("Processing error: %s", exc, exc_info=True)
    finally:
        if state["generation"] == my_generation:
            state["task"] = None



async def _run_llm_tts_pipeline(
    websocket: WebSocket,
    stream_sid: str | None,
    user_message: str,
    history: list[dict],
    state: dict,
    speaker: str,
    system_prompt: str | None,
    skills: list[dict] | None = None,
) -> None:
    """
    LLM streams sentences → each sentence immediately fed into streaming TTS →
    mulaw chunks sent to Twilio as they arrive. First audio plays within
    milliseconds of the first sentence completing, with no wait for full audio.
    """
    state["speaking"] = True
    try:
        async for sentence in stream_llm_sentences(user_message, history, system_prompt, skills or []):
            async for chunk_b64 in stream_tts_chunks(sentence, speaker):
                try:
                    await websocket.send_text(json.dumps({
                        "event": "media",
                        "streamSid": stream_sid,
                        "media": {"payload": chunk_b64},
                    }))
                except RuntimeError:
                    logger.info("WebSocket closed while speaking")
                    raise
    finally:
        state["speaking"] = False
        state["tts_end"] = asyncio.get_event_loop().time()


async def _inactivity_monitor(
    websocket: WebSocket,
    stream_sid: str | None,
    call_sid: str | None,
    history: list[dict],
    state: dict,
    speaker: str,
    system_prompt: str | None,
) -> None:
    """
    Polls every second. If the user hasn't spoken for INACTIVITY_TIMEOUT_SECS:
      - Send a follow-up prompt (up to MAX_FOLLOWUPS times).
      - After MAX_FOLLOWUPS with no response, hang up the call.
    """
    FOLLOWUP_PROMPTS = [
        "Are you still there? Is there anything I can help you with?",
        "I haven't heard from you. If you have no further questions, I'll end the call now. Goodbye!",
    ]
    try:
        while True:
            await asyncio.sleep(1)
            loop_time = asyncio.get_event_loop().time()
            idle_secs = loop_time - state["last_speech"]

            if idle_secs < INACTIVITY_TIMEOUT_SECS:
                continue
            if state["task"] and not state["task"].done():
                # AI is busy — reset the clock so we measure from when it finishes
                state["last_speech"] = loop_time
                continue

            followup_idx = state["followup_count"]
            if followup_idx >= MAX_FOLLOWUPS:
                # Both follow-ups sent with no reply — hang up
                logger.info("Inactivity: max follow-ups reached — hanging up call %s", call_sid)
                if call_sid:
                    try:
                        hangup_call(call_sid)
                    except Exception as exc:
                        logger.error("Hangup error: %s", exc)
                return

            prompt = FOLLOWUP_PROMPTS[followup_idx]
            logger.info("Inactivity follow-up #%d: %r", followup_idx + 1, prompt)
            state["followup_count"] += 1
            state["last_speech"] = loop_time  # reset so we wait another 15s

            state["task"] = asyncio.create_task(
                _run_followup(websocket, stream_sid, prompt, history, state, speaker, system_prompt)
            )

    except asyncio.CancelledError:
        pass


async def _run_followup(
    websocket: WebSocket,
    stream_sid: str | None,
    prompt: str,
    history: list[dict],
    state: dict,
    speaker: str,
    system_prompt: str | None,
) -> None:
    """Speak a follow-up line directly (no STT, no LLM — fixed text via TTS only)."""
    my_generation = state["generation"]
    try:
        state["speaking"] = True
        async for chunk_b64 in stream_tts_chunks(prompt, speaker):
            try:
                await websocket.send_text(json.dumps({
                    "event": "media",
                    "streamSid": stream_sid,
                    "media": {"payload": chunk_b64},
                }))
            except RuntimeError:
                return
    except asyncio.CancelledError:
        logger.info("Follow-up cancelled (barge-in)")
    except Exception as exc:
        logger.error("Follow-up error: %s", exc, exc_info=True)
    finally:
        state["speaking"] = False
        state["tts_end"] = asyncio.get_event_loop().time()
        if state["generation"] == my_generation:
            state["task"] = None
