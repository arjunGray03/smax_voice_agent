"""
Agents API — CRUD for AI assistant profiles (name, prompt, speaker).
"""
import base64
import logging
from pathlib import Path

import httpx
from anthropic import AsyncAnthropic
from fastapi import APIRouter, Depends, HTTPException, Query
from app.core.auth_deps import require_admin, require_viewer
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from app.config import settings
from app.services.db import create_agent, delete_agent, get_agent, list_agents, update_agent

SAMPLES_DIR = Path(__file__).parent.parent.parent / "static" / "voice-samples"
SAMPLES_DIR.mkdir(parents=True, exist_ok=True)

_PREVIEW_TEXT = "Hello! I'm your AI voice assistant. How can I help you today?"

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/agents", tags=["agents"])


class AgentBody(BaseModel):
    # Required — no defaults
    name: str
    prompt: str
    engine_mode: str
    speaker: str
    stt_provider: str
    language: str           # BCP-47 e.g. "hi-IN"; "" = auto-detect
    llm_provider: str       # "openai" or "claude"
    llm_model: str          # empty = use env default
    tts_provider: str
    # Optional — default None or sensible value
    greeting: str | None = None
    agent_role: str | None = None
    agent_goal: str | None = None
    who_speaks_first: str = "agent"
    skill_ids: list[str] = []
    call_recording_enabled: bool = True
    pronunciation_rules: list[dict] | None = None
    dynamic_variables: list[dict] | None = None
    realtime_model: str = "gpt-realtime-2"
    realtime_voice: str = "alloy"
    realtime_provider: str = "openai"
    elevenlabs_agent_id: str | None = None


@router.get("")
async def get_agents(_=Depends(require_viewer)) -> list[dict]:
    return await list_agents()


@router.post("", status_code=201)
async def add_agent(body: AgentBody, _=Depends(require_admin)) -> dict:
    return await create_agent(
        body.name, body.prompt, body.speaker, body.skill_ids,
        body.stt_provider, body.tts_provider, body.language,
        body.llm_provider, body.llm_model, body.greeting,
        body.engine_mode, body.realtime_model, body.realtime_voice, body.realtime_provider,
        body.agent_role, body.agent_goal, body.who_speaks_first,
        body.call_recording_enabled, body.pronunciation_rules, body.dynamic_variables,
        body.elevenlabs_agent_id,
    )


# NOTE: /voice-sample and /improve-prompt must be declared BEFORE /{agent_id}
# so FastAPI doesn't match the literal strings as agent IDs.
@router.get("/voice-sample")
async def voice_sample(
    provider: str = Query(...),
    voice: str = Query(...),
    lang: str = Query("en-IN"),
    _=Depends(require_viewer),
):
    """Return a TTS audio sample for the given voice. Generated once and cached on disk."""
    # Sanitise filename (no path traversal)
    safe_provider = provider.replace(":", "-").replace("/", "-")
    safe_voice = voice.replace("/", "-").replace("\\", "-")
    ext = "wav" if provider.startswith("sarvam") else "mp3"
    filename = f"{safe_provider}-{safe_voice}.{ext}"
    cache_path = SAMPLES_DIR / filename

    if cache_path.exists():
        media = "audio/wav" if ext == "wav" else "audio/mpeg"
        return FileResponse(cache_path, media_type=media)

    # Generate sample
    try:
        if provider == "openai":
            audio = await _gen_openai(voice)
        elif provider == "elevenlabs":
            audio = await _gen_elevenlabs(voice)
        elif provider.startswith("deepgram"):
            audio = await _gen_deepgram(voice)
        else:
            audio = await _gen_sarvam(voice, lang)
    except Exception as exc:
        logger.error("Voice sample generation failed provider=%s voice=%s: %s", provider, voice, exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    cache_path.write_bytes(audio)
    media = "audio/wav" if ext == "wav" else "audio/mpeg"
    return Response(content=audio, media_type=media)


async def _gen_sarvam(voice: str, lang: str) -> bytes:
    tts_lang = lang or "en-IN"
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.post(
            "https://api.sarvam.ai/text-to-speech",
            headers={"api-subscription-key": settings.SARVAM_API_KEY or ""},
            json={
                "inputs": [_PREVIEW_TEXT],
                "target_language_code": tts_lang,
                "speaker": voice,
                "model": "bulbul:v3",
                "enable_preprocessing": True,
            },
        )
        r.raise_for_status()
        data = r.json()
    # Sarvam returns base64-encoded WAV in audios[0]
    return base64.b64decode(data["audios"][0])


async def _gen_deepgram(voice: str) -> bytes:
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.post(
            f"https://api.deepgram.com/v1/speak?model={voice}",
            headers={
                "Authorization": f"Token {settings.DEEPGRAM_API_KEY or ''}",
                "Content-Type": "application/json",
            },
            json={"text": _PREVIEW_TEXT},
        )
        r.raise_for_status()
        return r.content


async def _gen_openai(voice: str) -> bytes:
    from openai import AsyncOpenAI
    client = AsyncOpenAI(api_key=settings.OPENAI_API_KEY)
    response = await client.audio.speech.create(
        model="tts-1",
        voice=voice,
        input=_PREVIEW_TEXT,
    )
    return response.content


async def _gen_elevenlabs(voice: str) -> bytes:
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.post(
            f"https://api.elevenlabs.io/v1/text-to-speech/{voice}",
            headers={
                "xi-api-key": settings.ELEVENLABS_API_KEY or "",
                "Content-Type": "application/json",
            },
            json={"text": _PREVIEW_TEXT, "model_id": "eleven_turbo_v2_5"},
        )
        r.raise_for_status()
        return r.content


@router.get("/{agent_id}")
async def fetch_agent(agent_id: str, _=Depends(require_viewer)) -> dict:
    doc = await get_agent(agent_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Agent not found")
    return doc


@router.put("/{agent_id}")
async def edit_agent(agent_id: str, body: AgentBody, _=Depends(require_admin)) -> dict:
    ok = await update_agent(
        agent_id, body.name, body.prompt, body.speaker, body.skill_ids,
        body.stt_provider, body.tts_provider, body.language,
        body.llm_provider, body.llm_model, body.greeting,
        body.engine_mode, body.realtime_model, body.realtime_voice, body.realtime_provider,
        body.agent_role, body.agent_goal, body.who_speaks_first,
        body.call_recording_enabled, body.pronunciation_rules, body.dynamic_variables,
        body.elevenlabs_agent_id,
    )
    if not ok:
        raise HTTPException(status_code=404, detail="Agent not found")
    return await get_agent(agent_id)


@router.delete("/{agent_id}", status_code=204)
async def remove_agent(agent_id: str, _=Depends(require_admin)) -> None:
    ok = await delete_agent(agent_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Agent not found")


class ImprovePromptBody(BaseModel):
    prompt: str
    name: str = ""


@router.post("/improve-prompt")
async def improve_prompt(body: ImprovePromptBody, _=Depends(require_admin)) -> dict:
    """Use Claude to rewrite the system prompt into a high-quality voice-AI prompt."""
    if not settings.ANTHROPIC_API_KEY:
        raise HTTPException(status_code=503, detail="ANTHROPIC_API_KEY not configured")
    if not body.prompt.strip():
        raise HTTPException(status_code=400, detail="Prompt is empty")

    meta = f" The assistant's name is \"{body.name}\"." if body.name.strip() else ""
    instruction = (
        "You are an expert at writing system prompts for real-time voice AI assistants that run over phone calls using TTS (text-to-speech)."
        f"{meta}"
        " The user has written a rough system prompt. Rewrite it into a high-quality voice AI system prompt that covers these three areas naturally in flowing prose:\n\n"
        "1. ROLE & CONTEXT — Who the assistant is, what it does, and for which business or use case.\n"
        "2. VOICE & PERSONA — Tone, personality, warmth, energy level, and how it should sound to the caller (e.g. friendly, professional, calm, confident).\n"
        "3. SPEAKING STYLE — How to communicate over voice: short sentences, no markdown or lists, no URLs or symbols, speak numbers and dates naturally, pause naturally between thoughts, never say 'bullet point' or 'asterisk'.\n\n"
        "Hard rules:\n"
        "- Write entirely in second person (\"You are...\", \"You speak...\")\n"
        "- Plain prose only — no bullet points, headers, or markdown\n"
        "- Keep it under 180 words\n"
        "- Preserve the original intent, role, and persona\n"
        "Return ONLY the improved prompt text, nothing else."
    )

    client = AsyncAnthropic(api_key=settings.ANTHROPIC_API_KEY)
    try:
        message = await client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=400,
            messages=[{"role": "user", "content": f"Original prompt:\n{body.prompt.strip()}"}],
            system=instruction,
        )
        improved = message.content[0].text.strip()
    except Exception as exc:
        logger.error("Prompt improve error: %s", exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return {"improved": improved}
