"""
Audio utility functions for converting between Twilio's mulaw format
and standard WAV/PCM formats used by Sarvam.ai.

Twilio Media Streams:  mulaw, 8kHz, mono, base64 encoded
Sarvam STT input:      WAV (PCM), any sample rate
Sarvam TTS output:     WAV (PCM), 22050Hz typically
"""
import audioop
import base64
import io
import wave


def mulaw_to_wav(mulaw_bytes: bytes, sample_rate: int = 8000) -> bytes:
    """Convert raw mulaw bytes to WAV file bytes."""
    pcm_bytes = audioop.ulaw2lin(mulaw_bytes, 2)  # 2 bytes = 16-bit PCM

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def wav_to_mulaw_b64(wav_bytes: bytes, target_rate: int = 8000) -> list[str]:
    """
    Convert WAV bytes to mulaw base64 chunks suitable for Twilio Media Streams.
    Returns a list of base64-encoded chunks (each ~20ms at 8kHz = 160 samples).
    """
    buf = io.BytesIO(wav_bytes)
    with wave.open(buf, "rb") as wf:
        src_rate = wf.getframerate()
        src_width = wf.getsampwidth()
        n_channels = wf.getnchannels()
        pcm_bytes = wf.readframes(wf.getnframes())

    # Mix down to mono if stereo
    if n_channels == 2:
        pcm_bytes = audioop.tomono(pcm_bytes, src_width, 0.5, 0.5)

    # Normalize to 16-bit
    if src_width != 2:
        pcm_bytes = audioop.lin2lin(pcm_bytes, src_width, 2)

    # Resample to 8kHz for Twilio
    if src_rate != target_rate:
        pcm_bytes, _ = audioop.ratecv(pcm_bytes, 2, 1, src_rate, target_rate, None)

    # Convert PCM to mulaw
    mulaw_bytes = audioop.lin2ulaw(pcm_bytes, 2)

    # Split into ~20ms chunks (160 bytes at 8kHz)
    chunk_size = 160
    chunks = []
    for i in range(0, len(mulaw_bytes), chunk_size):
        chunk = mulaw_bytes[i : i + chunk_size]
        chunks.append(base64.b64encode(chunk).decode("utf-8"))
    return chunks


def calculate_rms(mulaw_bytes: bytes) -> float:
    """Calculate RMS amplitude of mulaw audio chunk for VAD."""
    if not mulaw_bytes:
        return 0.0
    pcm_bytes = audioop.ulaw2lin(mulaw_bytes, 2)
    return audioop.rms(pcm_bytes, 2)
