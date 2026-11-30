"""
Call analysis service.

Flow:
  1. Download Twilio recording (MP3) using basic auth
  2. Transcribe via Sarvam STT
  3. Analyse with Claude → score, intents, key_info, summary
  4. Save result to call document under `analysis` key

analysis document structure:
  {
    status:               "pending" | "processing" | "done" | "failed"
    error:                str | None
    analyzed_at:          datetime | None
    recording_transcript: str | None   (from downloaded recording)
    score:                int (1–10)
    score_reason:         str
    intents:              list[str]
    key_info:             dict
    summary:              str
  }
"""
import io
import json
import logging

import httpx
from anthropic import AsyncAnthropic

from app.config import settings
from app.services.db import _get_collection, utcnow

logger = logging.getLogger(__name__)

_ANALYSIS_SYSTEM = """You are an expert call quality analyst for a voice AI assistant platform.
Analyse the provided phone call transcript between an AI assistant and a customer.

Return ONLY a valid JSON object with exactly these fields:
{
  "score": <integer 1-10, overall call quality and goal completion>,
  "score_reason": "<one concise sentence explaining the score>",
  "intents": [<list of customer intents detected, e.g. "balance_inquiry", "loan_query", "complaint">],
  "key_info": {<key-value pairs of important information extracted, e.g. {"customer_issue": "...", "resolution": "...", "follow_up_needed": true}>},
  "summary": "<2-3 sentence summary of what happened in the call>"
}"""


async def run_call_analysis(call_sid: str) -> None:
    """
    Download recording, transcribe, analyse with Claude, and save to DB.
    Designed to be called as an asyncio background task.
    """
    col = _get_collection()
    await col.update_one(
        {"_id": call_sid},
        {"$set": {"analysis.status": "processing", "analysis.error": None}},
    )

    try:
        doc = await col.find_one({"_id": call_sid})
        if not doc:
            raise ValueError(f"Call {call_sid} not found")

        recording_url = doc.get("recording_url")
        conversation = doc.get("conversation", [])

        recording_transcript: str | None = None
        engine_mode = doc.get("engine_mode", "pipeline")

        if engine_mode == "realtime":
            # Realtime calls: in-call transcript already saved — skip Sarvam STT
            recording_transcript = _conversation_to_text(conversation)
            logger.info("[Analysis] Realtime call — using saved conversation transcript (%d chars)", len(recording_transcript))
        elif recording_url:
            # Pipeline calls: download + transcribe the Twilio recording
            try:
                recording_transcript = await _transcribe_recording(recording_url)
                logger.info("[Analysis] Recording transcript length: %d chars", len(recording_transcript))
            except Exception as exc:
                logger.warning("[Analysis] Recording transcription failed, falling back to conversation history: %s", exc)

        # Fall back to conversation history if recording transcription didn't work
        analysis_source = recording_transcript or _conversation_to_text(conversation)

        if not analysis_source.strip():
            raise ValueError("No transcript available — conversation history is empty and recording transcription failed")

        analysis_data = await _analyse_with_claude(analysis_source)

        await col.update_one(
            {"_id": call_sid},
            {"$set": {
                "analysis.status": "done",
                "analysis.recording_transcript": recording_transcript,
                "analysis.score": analysis_data.get("score"),
                "analysis.score_reason": analysis_data.get("score_reason"),
                "analysis.intents": analysis_data.get("intents", []),
                "analysis.key_info": analysis_data.get("key_info", {}),
                "analysis.summary": analysis_data.get("summary"),
                "analysis.analyzed_at": utcnow(),
                "analysis.error": None,
            }},
        )
        logger.info("[Analysis] Completed for %s | score=%s | intents=%s",
                    call_sid, analysis_data.get("score"), analysis_data.get("intents"))

    except Exception as exc:
        logger.error("[Analysis] Failed for %s: %s", call_sid, exc)
        await col.update_one(
            {"_id": call_sid},
            {"$set": {
                "analysis.status": "failed",
                "analysis.error": str(exc),
                "analysis.analyzed_at": utcnow(),
            }},
        )


_SARVAM_CHUNK_BYTES = 100 * 1024  # ~25 s of Twilio 8kHz mono MP3


async def _transcribe_recording(recording_url: str) -> str:
    """Download Twilio MP3 recording and transcribe via Sarvam STT.

    Recordings longer than ~25 s are split into 100 KB chunks and transcribed
    sequentially; results are joined into a single transcript string.
    """
    logger.info("[Analysis] Downloading recording: %s", recording_url)
    async with httpx.AsyncClient(
        timeout=120,
        auth=(settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN),
    ) as client:
        resp = await client.get(recording_url)
        resp.raise_for_status()
        audio_bytes = resp.content

    size_kb = len(audio_bytes) / 1024
    logger.info("[Analysis] Downloaded %.1f KB", size_kb)

    fmt = "mp3" if recording_url.endswith(".mp3") else "wav"
    mime = "audio/mpeg" if fmt == "mp3" else "audio/wav"

    # Split into ≤100 KB chunks so each stays within Sarvam's 30-second limit
    chunks = [
        audio_bytes[i: i + _SARVAM_CHUNK_BYTES]
        for i in range(0, len(audio_bytes), _SARVAM_CHUNK_BYTES)
    ]
    logger.info("[Analysis] Transcribing %d chunk(s) (%.1f KB total)", len(chunks), size_kb)

    parts: list[str] = []
    for idx, chunk in enumerate(chunks):
        try:
            text = await _sarvam_stt(chunk, fmt, mime)
            if text:
                parts.append(text)
        except Exception as exc:
            logger.warning("[Analysis] Chunk %d/%d transcription failed: %s", idx + 1, len(chunks), exc)

    if not parts:
        raise ValueError("All audio chunks failed Sarvam STT transcription")

    return " ".join(parts)


async def _sarvam_stt(audio_bytes: bytes, fmt: str, mime: str) -> str:
    """Send a single audio chunk to Sarvam STT and return the transcript."""
    headers = {"api-subscription-key": settings.SARVAM_API_KEY}
    files = {
        "file": (f"recording.{fmt}", io.BytesIO(audio_bytes), mime),
        "model": (None, "saaras:v3"),
    }
    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.post(
            "https://api.sarvam.ai/speech-to-text",
            headers=headers,
            files=files,
        )
        if response.status_code != 200:
            logger.error("[Analysis] Sarvam STT error %s: %s", response.status_code, response.text)
        response.raise_for_status()
        return response.json().get("transcript", "").strip()


def _conversation_to_text(conversation: list[dict]) -> str:
    """Convert saved conversation history to a readable transcript string."""
    lines = []
    for msg in conversation:
        role = "Customer" if msg.get("role") == "user" else "Agent"
        lines.append(f"{role}: {msg.get('content', '')}")
    return "\n".join(lines)


async def _analyse_with_claude(transcript: str) -> dict:
    """Send transcript to Claude and return structured analysis dict."""
    client = AsyncAnthropic(api_key=settings.ANTHROPIC_API_KEY)
    response = await client.messages.create(
        model=settings.ANTHROPIC_MODEL,
        max_tokens=1000,
        system=_ANALYSIS_SYSTEM,
        messages=[{"role": "user", "content": f"Call transcript:\n\n{transcript}"}],
    )
    text = response.content[0].text.strip()
    # Strip markdown code fences if Claude wraps it
    if text.startswith("```"):
        text = text[text.index("\n") + 1:]
        if text.endswith("```"):
            text = text[: text.rfind("```")]
    return json.loads(text.strip())
