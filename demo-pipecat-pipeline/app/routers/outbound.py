"""
Outbound call router.

Flow:
  1. Client POSTs to /calls/outbound/dial with phone number, speaker, system_prompt
  2. We call Twilio API to initiate the call; per-call settings stored by call_sid
  3. When the callee picks up, Twilio fetches TwiML from /calls/outbound/webhook
  4. We embed speaker+system_prompt as query params on the Media Stream WS URL
  5. Real-time conversation continues via WebSocket /calls/outbound/stream
"""
import asyncio
import html
import logging

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket
from app.core.auth_deps import require_operator
from fastapi.responses import Response
from pydantic import BaseModel, field_validator

from app.config import settings
from app.core.pipecat_handler import handle_media_stream
from app.core.realtime_handler import handle_realtime_stream
from app.services.analysis import run_call_analysis
from app.services.db import get_agent, save_call, update_call_recording
from app.services.twilio_service import initiate_outbound_call

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/calls/outbound", tags=["outbound"])

# Temporary per-call settings store keyed by call_sid
_call_settings: dict[str, dict] = {}



class DialRequest(BaseModel):
    to: str  # E.164 format, e.g. "+919876543210"
    speaker: str | None = None  # deprecated: now read from agent config
    language: str | None = None  # deprecated: now read from agent config
    system_prompt: str | None = None
    agent_name: str | None = None
    agent_id: str | None = None

    @field_validator("to")
    @classmethod
    def must_be_e164(cls, v: str) -> str:
        if not v.startswith("+") or not v[1:].isdigit():
            raise ValueError("Phone number must be in E.164 format, e.g. +919876543210")
        return v


@router.post("/dial")
async def dial(body: DialRequest, _=Depends(require_operator)) -> dict:
    """
    Initiate an outbound call to the given phone number.
    """
    twiml_url = f"{settings.BASE_URL.rstrip('/')}/calls/outbound/webhook"
    logger.info("=== OUTBOUND CALL INITIATED ===")
    logger.info("  To         : %s", body.to)
    logger.info("  Agent ID   : %s", body.agent_id)
    logger.info("  TwiML URL  : %s", twiml_url)

    # Pre-load agent so we can read recording preference, name, and engine_mode
    _ag: dict | None = None
    if body.agent_id:
        try:
            _ag = await get_agent(body.agent_id)
        except Exception as exc:
            logger.warning("Could not fetch agent %s: %s", body.agent_id, exc)

    record = bool((_ag or {}).get("call_recording_enabled", True))

    try:
        call_sid = initiate_outbound_call(body.to, twiml_url, record=record)
    except Exception as exc:
        logger.error("  Twilio error: %s", exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    # Store per-call settings; None values are excluded from TwiML <Parameter> elements
    cfg: dict = {}
    if body.agent_id:
        cfg["agent_id"] = body.agent_id
    if body.system_prompt:
        cfg["system_prompt"] = body.system_prompt
    if body.speaker:
        cfg["speaker"] = body.speaker
    if body.language:
        cfg["language"] = body.language
    _call_settings[call_sid] = cfg

    agent_name = (_ag or {}).get("name") or body.agent_name
    await save_call(
        call_sid=call_sid,
        direction="outbound",
        to=body.to,
        from_number=settings.TWILIO_PHONE_NUMBER,
        speaker=body.speaker or (_ag or {}).get("speaker") or "agent",
        system_prompt=body.system_prompt,
        agent_name=agent_name,
    )
    logger.info("  CallSid    : %s", call_sid)
    logger.info("  call_cfg   : %s", cfg)

    # Belt-and-suspenders: pre-warm realtime connection pool before Twilio connects
    if (_ag or {}).get("engine_mode") == "realtime":
        try:
            from app.core.realtime_prewarm import start_warmup
            _agent_model = _ag.get("realtime_model") or "gpt-realtime-2"
            start_warmup(_agent_model, settings.OPENAI_API_KEY)
        except Exception:
            pass

    return {"status": "initiated", "call_sid": call_sid, "to": body.to}


@router.post("/webhook")
async def outbound_webhook(request: Request) -> Response:
    """
    Twilio fetches this TwiML when the outbound call is answered.
    """
    form = await request.form()
    call_sid = form.get("CallSid", "unknown")
    call_status = form.get("CallStatus", "unknown")
    logger.info("=== OUTBOUND WEBHOOK HIT ===")
    logger.info("  CallSid    : %s", call_sid)
    logger.info("  CallStatus : %s", call_status)

    ws_url = settings.BASE_URL.rstrip("/").replace("https://", "wss://").replace("http://", "ws://")
    stream_url = f"{ws_url}/calls/outbound/stream"
    call_cfg = _call_settings.pop(call_sid, {})
    logger.info("  call_cfg found : %s", bool(call_cfg))
    logger.info("  call_cfg       : speaker=%r | system_prompt=%r",
                call_cfg.get("speaker"), (call_cfg.get("system_prompt") or "")[:60] or None)
    logger.info("  Stream WS URL: %s", stream_url)

    # Build <Parameter> elements — Twilio delivers these in the start event's
    # customParameters field. Query params on <Stream url> are silently stripped by Twilio.
    param_elems = ""
    for key, val in call_cfg.items():
        if val is not None:
            param_elems += f'    <Parameter name="{html.escape(key)}" value="{html.escape(str(val))}" />\n'

    twiml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
  <Connect>
    <Stream url="{stream_url}">
{param_elems}    </Stream>
  </Connect>
</Response>"""

    logger.info("  Responding with TwiML — connecting to Media Stream")
    return Response(content=twiml, media_type="application/xml")


class _ReplayWebSocket:
    """Wraps an already-accepted WebSocket, replaying buffered messages first."""

    def __init__(self, ws: WebSocket, buffer: list[str]):
        self._ws = ws
        self._buf = list(buffer)

    async def accept(self) -> None:
        pass  # already accepted

    async def receive_text(self) -> str:
        if self._buf:
            return self._buf.pop(0)
        return await self._ws.receive_text()

    def __getattr__(self, name: str):
        return getattr(self._ws, name)


async def _dispatch_outbound_stream(websocket: WebSocket) -> None:
    """Read the Twilio start event, check engine_mode, route to handler."""
    import json
    buf: list[str] = []
    start_params: dict = {}
    while True:
        raw = await websocket.receive_text()
        buf.append(raw)
        try:
            msg = json.loads(raw)
        except Exception:
            continue
        if msg.get("event") == "start":
            start_params = msg.get("start", {}).get("customParameters", {})
            break

    agent_id = start_params.get("agent_id", "")
    engine_mode = "pipeline"
    if agent_id:
        try:
            agent = await get_agent(agent_id)
            if agent:
                engine_mode = agent.get("engine_mode", "pipeline")
        except Exception as exc:
            logger.error("Failed to fetch agent for routing: %s", exc)

    replay_ws = _ReplayWebSocket(websocket, buf)
    if engine_mode == "realtime":
        logger.info("Outbound stream routing to REALTIME (Pipecat) handler (agent=%s)", agent_id)
        await handle_realtime_stream(replay_ws)
    else:
        logger.info("Outbound stream routing to PIPELINE handler (agent=%s)", agent_id)
        await handle_media_stream(replay_ws)


@router.websocket("/stream")
async def outbound_stream(websocket: WebSocket) -> None:
    """WebSocket endpoint for Twilio Media Streams (outbound calls)."""
    logger.info("=== OUTBOUND WEBSOCKET CONNECTED ===")
    await websocket.accept()
    await _dispatch_outbound_stream(websocket)
    logger.info("=== OUTBOUND WEBSOCKET CLOSED ===")


@router.post("/recording/callback")
async def recording_callback(request: Request) -> dict:
    """
    Twilio posts here when a call recording is ready.
    Updates the call document with the recording SID and URL.
    """
    form = await request.form()
    call_sid = form.get("CallSid", "")
    recording_sid = form.get("RecordingSid", "")
    recording_url = str(form.get("RecordingUrl", ""))
    status = form.get("RecordingStatus", "")
    logger.info("Recording ready | call=%s | sid=%s | status=%s", call_sid, recording_sid, status)
    if call_sid and recording_sid and status == "completed":
        await update_call_recording(call_sid, recording_sid, recording_url + ".mp3")
        # Auto-trigger analysis in background now that recording is ready
        asyncio.create_task(run_call_analysis(call_sid))
        logger.info("Analysis triggered for call %s", call_sid)
    return {"received": True}
