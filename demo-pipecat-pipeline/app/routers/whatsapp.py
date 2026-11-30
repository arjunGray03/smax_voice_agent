"""
WhatsApp Cloud API webhook router (Meta).

Endpoints:
  GET  /calls/whatsapp/webhook  — Meta hub.challenge verification
  POST /calls/whatsapp/webhook  — Incoming call events (SDP offer exchange)
"""
import asyncio
import json
import logging

from fastapi import APIRouter, BackgroundTasks, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from app.config import settings

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/calls/whatsapp", tags=["whatsapp"])


def _get_token() -> str:
    """Read webhook verification token from the DB-stored integration config.

    Falls back to env var WHATSAPP_WEBHOOK_VERIFICATION_TOKEN if set.
    """
    import os
    return os.environ.get("WHATSAPP_WEBHOOK_VERIFICATION_TOKEN", "")


# ---------------------------------------------------------------------------
# GET — webhook verification (Meta hub.challenge handshake)
# ---------------------------------------------------------------------------

@router.get("/webhook")
async def verify_webhook(
    hub_mode: str | None = Query(None, alias="hub.mode"),
    hub_verify_token: str | None = Query(None, alias="hub.verify_token"),
    hub_challenge: str | None = Query(None, alias="hub.challenge"),
) -> PlainTextResponse:
    """
    Meta calls this endpoint when you save the webhook URL in the
    Meta Developer Console. Return hub.challenge only if the
    verify_token matches what was set when adding the integration.
    """
    # Try to fetch token from the DB (stored in telephony_providers)
    expected_token = await _get_verification_token()

    if hub_mode == "subscribe" and hub_verify_token == expected_token and hub_challenge:
        logger.info("[WA Webhook] Verification successful")
        return PlainTextResponse(hub_challenge)

    logger.warning(
        "[WA Webhook] Verification failed — mode=%s token_match=%s",
        hub_mode,
        hub_verify_token == expected_token,
    )
    return PlainTextResponse("Forbidden", status_code=403)


async def _get_verification_token() -> str:
    """Look up webhook_verification_token from the telephony_providers collection."""
    try:
        from motor.motor_asyncio import AsyncIOMotorClient
        client = AsyncIOMotorClient(settings.MONGODB_URI)
        col = client[settings.MONGODB_DB_NAME]["telephony_providers"]
        doc = await col.find_one({"provider": "whatsapp_meta"})
        if doc:
            return doc.get("credentials", {}).get("webhook_verification_token", "")
    except Exception as exc:
        logger.warning("[WA Webhook] Could not fetch token from DB: %s", exc)
    import os
    return os.environ.get("WHATSAPP_WEBHOOK_VERIFICATION_TOKEN", "")


# ---------------------------------------------------------------------------
# POST — call events
# ---------------------------------------------------------------------------

@router.post("/webhook")
async def receive_event(request: Request, background_tasks: BackgroundTasks) -> JSONResponse:
    """
    Meta sends call events here. For a 'calls' event with status 'initiated'
    we extract the SDP offer, look up the agent by phone_number_id, and
    start the Pipecat pipeline in the background.

    We must respond quickly (< 20s) with an SDP answer so Meta can complete
    the WebRTC handshake.
    """
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "invalid JSON"}, status_code=400)

    logger.debug("[WA Webhook] Event: %s", json.dumps(body)[:500])

    # Meta wraps events in an 'entry' / 'changes' structure
    entry_list = body.get("entry", [])
    for entry in entry_list:
        for change in entry.get("changes", []):
            value = change.get("value", {})
            calls = value.get("calls", [])
            for call in calls:
                if call.get("status") == "initiated":
                    return await _handle_call_initiated(call, background_tasks)

    # Unknown or non-call event — acknowledge silently
    return JSONResponse({"status": "ok"})


async def _handle_call_initiated(call: dict, background_tasks: BackgroundTasks) -> JSONResponse:
    """
    Extract SDP offer, look up agent, build WebRTC connection, return SDP answer.

    Expected call object shape (Meta WhatsApp Cloud API):
    {
      "call_id": "...",
      "phone_number_id": "...",
      "from": "+91...",
      "sdp": { "type": "offer", "sdp": "v=0..." }
    }
    """
    call_id        = call.get("call_id", "")
    phone_num_id   = call.get("phone_number_id", "")
    sdp_payload    = call.get("sdp", {})
    sdp_offer      = sdp_payload.get("sdp", "")
    sdp_type       = sdp_payload.get("type", "offer")

    logger.info("[WA] Call initiated: call_id=%s phone_number_id=%s", call_id, phone_num_id)

    if not sdp_offer:
        logger.error("[WA] No SDP offer in call event")
        return JSONResponse({"error": "no SDP offer"}, status_code=400)

    # Look up agent assigned to this phone_number_id
    agent_id = await _lookup_agent(phone_num_id)
    if not agent_id:
        logger.warning("[WA] No agent configured for phone_number_id=%s", phone_num_id)
        return JSONResponse({"error": "no agent configured for this number"}, status_code=404)

    # Create WebRTC connection and get SDP answer
    try:
        from pipecat.transports.network.small_webrtc import SmallWebRTCConnection
        conn = SmallWebRTCConnection()
        answer_sdp = await conn.set_offer(sdp_offer)
    except Exception as exc:
        logger.error("[WA] WebRTC setup failed: %s", exc)
        return JSONResponse({"error": f"WebRTC setup failed: {exc}"}, status_code=500)

    # Start the pipeline in the background — we return the SDP answer immediately
    from app.core.whatsapp_handler import handle_whatsapp_call
    background_tasks.add_task(handle_whatsapp_call, conn, agent_id, call_id)

    logger.info("[WA] SDP answer ready, pipeline starting in background")
    return JSONResponse({
        "sdp": {"type": "answer", "sdp": answer_sdp},
    })


async def _lookup_agent(phone_number_id: str) -> str | None:
    """Find the agent_id assigned to a WhatsApp phone_number_id in phone_number_configs."""
    try:
        from motor.motor_asyncio import AsyncIOMotorClient
        client = AsyncIOMotorClient(settings.MONGODB_URI)
        col = client[settings.MONGODB_DB_NAME]["phone_number_configs"]
        doc = await col.find_one({"phone_number": phone_number_id})
        if doc and doc.get("agent_id"):
            return doc["agent_id"]
    except Exception as exc:
        logger.warning("[WA] DB lookup failed for phone_number_id=%s: %s", phone_number_id, exc)
    return None
