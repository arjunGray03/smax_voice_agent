"""
Sarvam.ai STT and TTS service.

STT: POST https://api.sarvam.ai/speech-to-text
TTS: POST https://api.sarvam.ai/text-to-speech/stream  (streaming, 8kHz PCM)
     Streams raw PCM chunks → converted to mulaw on the fly → sent directly to Twilio.
"""
import base64
import io
import logging
from typing import AsyncGenerator

import httpx

from app.config import settings

logger = logging.getLogger(__name__)
SARVAM_BASE_URL = "https://api.sarvam.ai"

# Sarvam TTS hard limit per request
TTS_MAX_CHARS = 490

# 160 bytes of mulaw = 20ms @ 8kHz (1 byte per sample)
_MULAW_CHUNK_BYTES = 160


async def speech_to_text(wav_bytes: bytes, language: str | None = None) -> str:
    """Send WAV audio to Sarvam.ai and return the transcript."""
    logger.info("[STT] Sending %.1f KB to Sarvam.ai (lang=%s)", len(wav_bytes) / 1024, language or "auto")
    headers = {"api-subscription-key": settings.SARVAM_API_KEY}
    files = {
        "file": ("audio.wav", io.BytesIO(wav_bytes), "audio/wav"),
        "model": (None, "saaras:v3"),
    }
    if language:
        files["language_code"] = (None, language)
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(f"{SARVAM_BASE_URL}/speech-to-text", headers=headers, files=files)
        if response.status_code != 200:
            logger.error("[STT] Sarvam error %s: %s", response.status_code, response.text)
        response.raise_for_status()
        transcript = response.json().get("transcript", "").strip()
        logger.info("[STT] Transcript: %r", transcript)
        return transcript


async def stream_tts_chunks(text: str, speaker: str) -> AsyncGenerator[str, None]:
    """
    Stream TTS audio for `text` and yield base64-encoded mulaw chunks (20ms each).
    Uses Sarvam's streaming endpoint with 8kHz PCM output — no waiting for full audio.
    Automatically splits text > 490 chars at word boundaries.
    """
    for chunk_text in _split_text(text, TTS_MAX_CHARS):
        async for chunk_b64 in _stream_single(chunk_text, speaker):
            yield chunk_b64


async def _stream_single(text: str, speaker: str) -> AsyncGenerator[str, None]:
    """Single streaming TTS request for text ≤ 490 chars."""
    logger.info("[TTS] Streaming: %r", text[:80])
    headers = {
        "api-subscription-key": settings.SARVAM_API_KEY,
        "Content-Type": "application/json",
    }
    payload = {
        "text": text,
        "target_language_code": settings.SARVAM_LANGUAGE,
        "speaker": speaker,
        "model": "bulbul:v3",
        "speech_sample_rate": 8000,
        "output_audio_codec": "mulaw",  # native Twilio format — no conversion needed
        "enable_preprocessing": True,
    }

    async with httpx.AsyncClient(timeout=60) as client:
        async with client.stream(
            "POST", f"{SARVAM_BASE_URL}/text-to-speech/stream",
            headers=headers, json=payload,
        ) as response:
            if response.status_code != 200:
                body = await response.aread()
                logger.error("[TTS] Sarvam stream error %s: %s", response.status_code, body)
                response.raise_for_status()

            buf = b""
            async for raw in response.aiter_bytes(chunk_size=1024):
                if not raw:
                    continue
                buf += raw
                # Yield 20ms chunks (160 bytes of mulaw @ 8kHz)
                while len(buf) >= _MULAW_CHUNK_BYTES:
                    yield base64.b64encode(buf[:_MULAW_CHUNK_BYTES]).decode()
                    buf = buf[_MULAW_CHUNK_BYTES:]

            # Flush remainder
            if buf:
                yield base64.b64encode(buf).decode()

            logger.info("[TTS] Stream complete")


def _split_text(text: str, max_chars: int) -> list[str]:
    """Split text at word boundaries so each chunk is ≤ max_chars."""
    if len(text) <= max_chars:
        return [text]
    chunks: list[str] = []
    while text:
        if len(text) <= max_chars:
            chunks.append(text)
            break
        split_at = text.rfind(" ", 0, max_chars)
        if split_at == -1:
            split_at = max_chars
        chunks.append(text[:split_at].strip())
        text = text[split_at:].strip()
    return chunks
