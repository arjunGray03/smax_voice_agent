import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.core.browser_handler import handle_browser_realtime_stream, handle_browser_stream
from app.services.db import get_agent

logger = logging.getLogger(__name__)
router = APIRouter()


@router.websocket("/ws/browser-test")
async def browser_test_ws(
    websocket: WebSocket,
    agent_id: str | None = None,
    engine_mode: str | None = None,
):
    """
    Browser-based voice test WebSocket.
    Query params: ?agent_id=<id>&engine_mode=pipeline|realtime
    engine_mode takes priority; falls back to DB lookup via agent_id.
    Receives and sends raw Int16 PCM at 16 kHz mono (binary frames).
    """
    if not engine_mode:
        if agent_id:
            try:
                agent = await get_agent(agent_id)
                if agent:
                    engine_mode = agent.get("engine_mode", "pipeline")
            except Exception as exc:
                logger.error("Failed to fetch agent for routing: %s", exc)
        engine_mode = engine_mode or "pipeline"

    try:
        if engine_mode == "realtime":
            await handle_browser_realtime_stream(websocket, agent_id=agent_id)
        else:
            await handle_browser_stream(websocket, agent_id=agent_id)
    except WebSocketDisconnect:
        logger.info("Browser test WebSocket disconnected")
    except Exception as exc:
        logger.error("Browser test WebSocket error: %s", exc, exc_info=True)
