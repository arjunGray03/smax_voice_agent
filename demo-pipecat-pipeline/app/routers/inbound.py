"""
Inbound call router.

Twilio Flow:
  1. Twilio dials our number → POST /calls/inbound/webhook
  2. We return TwiML instructing Twilio to open a Media Stream WebSocket
  3. Twilio opens WebSocket → GET /calls/inbound/stream
  4. Real-time audio flows through the WebSocket
"""
import json
import logging

from fastapi import APIRouter, Request, WebSocket
from fastapi.responses import Response

from app.config import settings
from app.core.pipecat_handler import handle_media_stream
from app.core.realtime_handler import handle_realtime_stream
from app.services.db import get_agent

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/calls/inbound", tags=["inbound"])


@router.post("/webhook")
async def inbound_webhook(request: Request) -> Response:
    """
    Twilio calls this when someone dials our number.
    We respond with TwiML to connect the call to a Media Stream.
    """
    form = await request.form()
    caller = form.get("From", "unknown")
    called = form.get("To", "unknown")
    call_sid = form.get("CallSid", "unknown")
    logger.info("=== INBOUND CALL RECEIVED ===")
    logger.info("  CallSid : %s", call_sid)
    logger.info("  From    : %s", caller)
    logger.info("  To      : %s", called)

    ws_url = settings.BASE_URL.rstrip("/").replace("https://", "wss://").replace("http://", "ws://")
    stream_url = f"{ws_url}/calls/inbound/stream"
    logger.info("  Stream WS URL: %s", stream_url)

    twiml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
  <Connect>
    <Stream url="{stream_url}" />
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


async def _dispatch_inbound_stream(websocket: WebSocket) -> None:
    """Read the Twilio start event, check engine_mode, route to handler."""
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
        logger.info(
            "Inbound stream routing to REALTIME (Pipecat) handler (agent=%s)", agent_id
        )
        await handle_realtime_stream(replay_ws)
    else:
        logger.info("Inbound stream routing to PIPELINE handler (agent=%s)", agent_id)
        await handle_media_stream(replay_ws)


@router.websocket("/stream")
async def inbound_stream(websocket: WebSocket) -> None:
    """WebSocket endpoint for Twilio Media Streams (inbound calls)."""
    logger.info("=== INBOUND WEBSOCKET CONNECTED ===")
    await websocket.accept()
    await _dispatch_inbound_stream(websocket)
    logger.info("=== INBOUND WEBSOCKET CLOSED ===")
