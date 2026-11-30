"""
LiveKit API routes — outbound calls, browser test sessions, token generation,
and egress webhook handler.

Agent CRUD is handled by the existing /api/agents routes.
"""
import asyncpg
import logging
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request

from app.core.auth_deps import require_operator
from livekit import api
from livekit.api import WebhookReceiver
from livekit.api.access_token import TokenVerifier
from pydantic import BaseModel

from app.config import settings
from app.services.db import (
    finalize_recording,
    get_agent,
    mark_recording_started,
    set_agent_engine_mode,
)
from app.services.livekit_service import (
    dispatch_agent,
    generate_token,
    make_room_name,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/livekit", tags=["livekit"])

AGENT_NAME = "voice-platform-agent"

_DB_CONFIG = {
    "host": settings.ASTERISK_IP,
    "port": 5432,
    "database": "asterisk_realtime",
    "user": "asterisk",
    "password": "Asterisk@123",
}

# One receiver instance — thread-safe, reused across requests.
_webhook_receiver = WebhookReceiver(
    token_verifier=TokenVerifier(
        api_key=settings.LIVEKIT_API_KEY,
        api_secret=settings.LIVEKIT_API_SECRET,
    )
)


# ─── Pydantic models ──────────────────────────────────────────────────────────

class CallRequest(BaseModel):
    phone_number: str
    variables: Optional[dict] = {}


class TokenRequest(BaseModel):
    identity: str
    room: Optional[str] = None
    ttl_hours: Optional[int] = 6


class CustomerRegisterRequest(BaseModel):
    customer_id: str
    sip_uri: str
    sip_username: str
    sip_password: str
    phone_number: str
    sip_provider_ip: str


# ─── Outbound call ────────────────────────────────────────────────────────────

@router.post("/agent/{agent_id}/call")
async def call_agent(agent_id: str, request: CallRequest, _=Depends(require_operator)) -> dict:
    """Initiate an outbound call using a LiveKit agent."""
    agent = await get_agent(agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")

    if agent.get("engine_mode") not in ("livekit", "livekit_realtime"):
        await set_agent_engine_mode(agent_id, "livekit")

    room_name = make_room_name(agent_id)
    try:
        dispatch_id = await dispatch_agent(
            room_name=room_name,
            agent_name=AGENT_NAME,
            metadata={
                "agent_id": agent_id,
                "phone_number": request.phone_number,
                "variables": request.variables or {},
            },
        )
    except Exception as exc:
        logger.error("Dispatch failed for agent %s: %s", agent_id, exc)
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    return {
        "success": True,
        "dispatch_id": dispatch_id,
        "room_name": room_name,
        "phone_number": request.phone_number,
        "status": "dialing",
    }


# ─── Browser test session ─────────────────────────────────────────────────────

@router.post("/agent/{agent_id}/test")
async def test_agent(agent_id: str, _=Depends(require_operator)) -> dict:
    """Spin up a browser WebRTC test session for an agent (no SIP)."""
    agent = await get_agent(agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")

    if agent.get("engine_mode") not in ("livekit", "livekit_realtime"):
        await set_agent_engine_mode(agent_id, "livekit")

    room_name = make_room_name(agent_id, prefix="test")
    try:
        dispatch_id = await dispatch_agent(
            room_name=room_name,
            agent_name=AGENT_NAME,
            metadata={"agent_id": agent_id},
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    token = generate_token(
        identity=f"test-user-{uuid.uuid4().hex[:6]}",
        room=room_name,
        ttl_hours=1,
    )

    return {
        "success": True,
        "dispatch_id": dispatch_id,
        "room_name": room_name,
        "token": token,
        "livekit_url": settings.LIVEKIT_URL,
    }


# ─── Token generation ─────────────────────────────────────────────────────────

@router.post("/token")
async def generate_access_token(request: TokenRequest, _=Depends(require_operator)) -> dict:
    try:
        token = generate_token(
            identity=request.identity,
            room=request.room,
            ttl_hours=request.ttl_hours,
        )
        return {"success": True, "token": token}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


# ─── Egress webhook ───────────────────────────────────────────────────────────

@router.post("/webhook")
async def livekit_webhook(request: Request) -> dict:
    """Receive egress lifecycle events from LiveKit.

    LiveKit signs every webhook with a JWT in the Authorization header.
    We verify the signature before processing.  The endpoint must be
    reachable over public HTTPS and must respond with 200 quickly —
    all DB writes happen inline but are fast (single MongoDB update_one).

    Events handled:
        egress_started  → marks recording as in_progress in DB
        egress_ended    → writes final S3 location + status to DB
    All other events are acknowledged and ignored.
    """
    raw_body: bytes = await request.body()
    auth_header: str = request.headers.get("Authorization", "")

    try:
        event = await _webhook_receiver.receive(raw_body, auth_header)
    except Exception as exc:
        logger.warning("LiveKit webhook signature validation failed: %s", exc)
        raise HTTPException(status_code=401, detail="Invalid webhook signature") from exc

    event_name: str = getattr(event, "event", "")
    egress_info = getattr(event, "egress_info", None)

    logger.info("LiveKit webhook: event=%s egress_id=%s",
                event_name, getattr(egress_info, "egress_id", None))

    # Ignore events unrelated to egress
    if egress_info is None:
        return {"ok": True}

    egress_id: str = egress_info.egress_id

    if event_name == "egress_started":
        # Non-critical — best-effort status update for live dashboards
        try:
            await mark_recording_started(egress_id)
        except Exception as exc:
            logger.error("mark_recording_started failed for %s: %s", egress_id, exc)

    elif event_name == "egress_ended":
        status: str = str(egress_info.status)
        error: str | None = egress_info.error or None

        location: str | None = None
        if egress_info.file_results:
            location = egress_info.file_results[0].location

        if egress_info.status == api.EgressStatus.EGRESS_FAILED:
            logger.error(
                "Egress FAILED | id=%s | error=%s | code=%s",
                egress_id, egress_info.error, egress_info.error_code,
            )
        else:
            logger.info(
                "Egress COMPLETE | id=%s | location=%s",
                egress_id, location,
            )

        try:
            await finalize_recording(
                egress_id=egress_id,
                status=status,
                error=error,
                location=location,
            )
        except Exception as exc:
            # Log but still return 200 so LiveKit does not retry indefinitely
            logger.error("finalize_recording failed for %s: %s", egress_id, exc)

    else:
        logger.debug("LiveKit webhook: unhandled egress event %s — ignoring", event_name)

    # Always return 200; LiveKit retries on non-2xx
    return {"ok": True}


# ─── Customer SIP registration ────────────────────────────────────────────────

@router.post("/customer/register")
async def register_customer(request: CustomerRegisterRequest, _=Depends(require_operator)) -> dict:
    """
    One-shot customer onboarding:
    1. Creates Asterisk PJSIP endpoint in PostgreSQL (no restart needed)
    2. Creates LiveKit inbound + outbound SIP trunks
    3. Creates LiveKit dispatch rule
    Returns trunk IDs + instructions for the customer's SIP provider.
    """
    lkapi = api.LiveKitAPI(
        url=settings.LIVEKIT_URL,
        api_key=settings.LIVEKIT_API_KEY,
        api_secret=settings.LIVEKIT_API_SECRET,
    )

    try:
        conn = await asyncpg.connect(**_DB_CONFIG)

        endpoint_id = f"customer_{request.customer_id}"
        auth_id = f"{endpoint_id}_auth"
        aor_id = f"{endpoint_id}_aor"
        identify_id = f"{endpoint_id}_identify"

        await conn.execute("""
            INSERT INTO ps_endpoints
              (id, context, auth, aors, disallow, allow, direct_media,
               rtp_symmetric, force_rport, rewrite_contact, media_address, outbound_auth)
            VALUES ($1,$2,$3,$4,'all','ulaw','no','yes','yes','yes',$5,$3)
            ON CONFLICT (id) DO UPDATE SET auth=EXCLUDED.auth, aors=EXCLUDED.aors
        """, endpoint_id, "from-customer", auth_id, aor_id, settings.ASTERISK_IP)

        await conn.execute("""
            INSERT INTO ps_auths (id, auth_type, username, password)
            VALUES ($1,'userpass',$2,$3)
            ON CONFLICT (id) DO UPDATE SET username=EXCLUDED.username, password=EXCLUDED.password
        """, auth_id, request.sip_username, request.sip_password)

        await conn.execute("""
            INSERT INTO ps_aors (id, contact)
            VALUES ($1,$2)
            ON CONFLICT (id) DO UPDATE SET contact=EXCLUDED.contact
        """, aor_id, f"sip:{request.sip_uri}")

        await conn.execute("""
            INSERT INTO ps_identify (id, endpoint, match)
            VALUES ($1,$2,$3)
            ON CONFLICT (id) DO UPDATE SET match=EXCLUDED.match
        """, identify_id, endpoint_id, request.sip_provider_ip)

        await conn.close()

        inbound_trunk = await lkapi.sip.create_sip_inbound_trunk(
            api.CreateSIPInboundTrunkRequest(
                trunk=api.SIPInboundTrunkInfo(
                    name=f"Inbound-{request.customer_id}",
                    numbers=[request.phone_number],
                    allowed_addresses=[request.sip_provider_ip],
                    auth_username=request.sip_username,
                    auth_password=request.sip_password,
                )
            )
        )

        outbound_trunk = await lkapi.sip.create_sip_outbound_trunk(
            api.CreateSIPOutboundTrunkRequest(
                trunk=api.SIPOutboundTrunkInfo(
                    name=f"Outbound-{request.customer_id}",
                    address=request.sip_uri,
                    numbers=[request.phone_number],
                    auth_username=request.sip_username,
                    auth_password=request.sip_password,
                )
            )
        )

        dispatch_rule = await lkapi.sip.create_sip_dispatch_rule(
            api.CreateSIPDispatchRuleRequest(
                rule=api.SIPDispatchRule(
                    dispatch_rule_individual=api.SIPDispatchRuleIndividual(
                        room_prefix=f"call-{request.customer_id}-"
                    )
                ),
                trunk_ids=[inbound_trunk.sid],
                name=f"Dispatch-{request.customer_id}",
            )
        )

        token = generate_token(identity=request.customer_id, ttl_hours=None)

        return {
            "success": True,
            "customer_id": request.customer_id,
            "livekit": {
                "inbound_trunk_id": inbound_trunk.sid,
                "outbound_trunk_id": outbound_trunk.sid,
                "dispatch_rule_id": dispatch_rule.sid,
            },
            "token": token,
            "instructions": {
                "message": "Add to your SIP provider origination settings",
                "origination_uri": f"sip:{settings.ASTERISK_IP}:5060",
                "whitelist_ip": settings.ASTERISK_IP,
            },
        }

    except api.TwirpError as exc:
        raise HTTPException(status_code=500, detail=f"LiveKit error: {exc.message}") from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    finally:
        await lkapi.aclose()