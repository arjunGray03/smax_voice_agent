"""
LiveKit agent builder — reads the same flat agent document as pipecat_handler.py
and builds livekit.plugins STT / LLM / TTS instances.

stt_provider format: "provider:model"  e.g. "sarvam:saarika:v2.5", "deepgram:nova-2"
tts_provider format: "provider:model"  e.g. "sarvam:bulbul:v3", "deepgram:aura", "elevenlabs"
"""
import inspect
import logging

from livekit.plugins import openai, deepgram, sarvam, elevenlabs
from livekit.plugins.openai import realtime as lk_realtime
from livekit.agents import stt as lk_stt, function_tool

from app.config import settings
from app.core.skill_executor import execute_skill

logger = logging.getLogger(__name__)


def _parse_provider(value: str) -> tuple[str, str]:
    """Split "provider:model" into (provider, model). Model may contain colons."""
    parts = value.split(":", 1)
    return parts[0], parts[1] if len(parts) > 1 else ""


def _resolve_lang(agent: dict, for_tts: bool = False) -> str:
    """Return the BCP-47 language code.
    STT auto-detect → 'unknown' (Sarvam triggers auto-detect on this value).
    TTS auto-detect → 'en-IN' (TTS always needs an explicit output language)."""
    raw = agent.get("language") or ""
    if raw in ("", "auto-detect"):
        return "en-IN" if for_tts else "unknown"
    return raw


def build_stt(agent: dict):
    raw = agent.get("stt_provider", "sarvam:saarika:v2.5")
    provider, model = _parse_provider(raw)
    language = _resolve_lang(agent)   # None = auto-detect
    logger.info("[build_stt] provider=%s model=%s language=%s", provider, model, language)

    if provider == "sarvam":
        return lk_stt.FallbackAdapter([
            sarvam.STT(
                language=language,
                model=model or "saarika:v2.5",
                api_key=settings.SARVAM_API_KEY,
            ),
            deepgram.STT(
                model="nova-2",
                api_key=settings.DEEPGRAM_API_KEY,
            ),
        ])

    if provider == "deepgram":
        return deepgram.STT(
            model=model or "nova-2",
            api_key=settings.DEEPGRAM_API_KEY,
        )

    if provider == "elevenlabs":
        return deepgram.STT(model="nova-2", api_key=settings.DEEPGRAM_API_KEY)

    return deepgram.STT(model="nova-2", api_key=settings.DEEPGRAM_API_KEY)


def build_llm(agent: dict):
    provider = agent.get("llm_provider", "openai")
    model = agent.get("llm_model", "") or "gpt-4o-mini"
    logger.info("[build_llm] provider=%s model=%s", provider, model)

    if provider == "openai":
        return openai.LLM(model=model, api_key=settings.OPENAI_API_KEY)

    return openai.LLM(model="gpt-4o-mini", api_key=settings.OPENAI_API_KEY)


def build_tts(agent: dict):
    raw = agent.get("tts_provider", "sarvam:bulbul:v3")
    provider, model = _parse_provider(raw)
    speaker = agent.get("speaker", "priya") or "priya"
    language = _resolve_lang(agent, for_tts=True)   # always a BCP-47 string
    logger.info("[build_tts] provider=%s model=%s speaker=%s language=%s", provider, model, speaker, language)

    if provider == "sarvam":
        return sarvam.TTS(
            target_language_code=language,
            model=model or "bulbul:v3",
            speaker=speaker,
            api_key=settings.SARVAM_API_KEY,
        )

    if provider == "elevenlabs":
        return elevenlabs.TTS(
            model=model or "eleven_turbo_v2_5",
            voice_id=speaker,
            api_key=settings.ELEVENLABS_API_KEY,
        )

    if provider == "deepgram":
        return deepgram.TTS(
            model=model or speaker,
            api_key=settings.DEEPGRAM_API_KEY,
        )

    return sarvam.TTS(
        target_language_code="en-IN",
        model="bulbul:v3",
        speaker="priya",
        api_key=settings.SARVAM_API_KEY,
    )


def build_instructions(agent: dict, variables: dict) -> str:
    prompt = agent.get("prompt", "You are a helpful voice assistant.")
    role = agent.get("agent_role", "") or ""
    goal = agent.get("agent_goal", "") or ""

    if role:
        prompt = f"Role: {role}\n\n{prompt}"
    if goal:
        prompt = f"{prompt}\n\nGoal: {goal}"

    # Resolve {variable} or {{variable}} placeholders
    import re
    # Strip any leading/trailing braces from stored names so lookup works regardless of format
    var_map = {
        re.sub(r"^\{+|\}+$", "", v["name"]): v.get("default", "")
        for v in (agent.get("dynamic_variables") or [])
        if v.get("name")
    }
    var_map.update({k: v for k, v in variables.items() if v})

    def _replace(m: re.Match) -> str:
        return var_map.get(m.group(1), m.group(0))

    # Match both {var} and {{var}} forms
    return re.sub(r"\{+(\w+)\}+", _replace, prompt)


def build_realtime_llm(agent: dict):
    """Build an OpenAI Realtime model for livekit_realtime engine mode.
    STT and TTS are handled natively by the model — no separate plugins needed."""
    provider = agent.get("realtime_provider", "openai")
    model    = agent.get("realtime_model", "gpt-realtime-1.5")
    voice    = agent.get("realtime_voice", "alloy")
    logger.info("[build_realtime_llm] provider=%s model=%s voice=%s", provider, model, voice)

    if provider == "openai":
        return lk_realtime.RealtimeModel(
            model=model,
            voice=voice,
            api_key=settings.OPENAI_API_KEY,
        )

    raise ValueError(f"Unsupported realtime provider: {provider}")


# ─── Skill → LiveKit function_tool ────────────────────────────────────────────

def _make_skill_tool(skill: dict):
    """Convert a skill node-graph into a LiveKit function_tool callable."""
    trigger = next((n for n in skill.get("nodes", []) if n["type"] == "trigger"), None)
    if not trigger:
        return None, None

    tool_name   = trigger["data"].get("toolName", "").strip()
    description = trigger["data"].get("description", "").strip()
    raw_params  = trigger["data"].get("params", [])  # [{name, type, description, required}]

    if not tool_name:
        return None, None

    # Build signature with only skill params — no ctx.
    # livekit-agents builds the JSON schema from __signature__ / __annotations__;
    # if ctx is present the schema builder raises KeyError: 'ctx'.
    sig_params: list[inspect.Parameter] = []
    annotations: dict = {}
    for p in raw_params:
        sig_params.append(
            inspect.Parameter(
                p["name"],
                inspect.Parameter.KEYWORD_ONLY,
                default="" if not p.get("required", True) else inspect.Parameter.empty,
                annotation=str,
            )
        )
        annotations[p["name"]] = str

    _skill = skill  # capture in closure

    async def _handler(**kwargs):
        result = await execute_skill(_skill, kwargs)
        return str(result) if result else "Done"

    _handler.__signature__   = inspect.Signature(sig_params)
    _handler.__annotations__ = annotations

    return tool_name, function_tool(_handler, name=tool_name, description=description)


def build_skill_tools(skills: list) -> list:
    """Return a list of function_tool instances for all valid skills."""
    tools = []
    seen  = set()
    for skill in skills:
        name, tool = _make_skill_tool(skill)
        if tool is None or not name or name in seen:
            continue
        tools.append(tool)
        seen.add(name)
        logger.info("Registered skill tool: %s", name)
    return tools
