"""
LiveKit API wrapper — token generation and agent dispatch.
SIP participant creation happens inside the worker (ctx.api.sip.*).
"""
import datetime
import json
import uuid

from livekit import api

from app.config import settings


def _client() -> api.LiveKitAPI:
    return api.LiveKitAPI(
        url=settings.LIVEKIT_URL,
        api_key=settings.LIVEKIT_API_KEY,
        api_secret=settings.LIVEKIT_API_SECRET,
    )


def generate_token(
    identity: str,
    room: str | None = None,
    ttl_hours: int | None = 6,
) -> str:
    token = (
        api.AccessToken(
            api_key=settings.LIVEKIT_API_KEY,
            api_secret=settings.LIVEKIT_API_SECRET,
        )
        .with_identity(identity)
        .with_grants(
            api.VideoGrants(
                room_join=bool(room),
                room=room or "",
                room_create=True,
                can_publish=True,
                can_subscribe=True,
            )
        )
        .with_sip_grants(api.SIPGrants(admin=True, call=True))
    )
    ttl = (
        datetime.timedelta(days=365 * 100)
        if ttl_hours is None
        else datetime.timedelta(hours=ttl_hours)
    )
    token.with_ttl(ttl)
    return token.to_jwt()


async def dispatch_agent(
    room_name: str,
    agent_name: str,
    metadata: dict,
) -> str:
    """Dispatch a LiveKit agent worker to a room. Returns dispatch ID.

    The metadata dict is written to BOTH the dispatch job and the room so
    the worker can fall back to room metadata if ctx.job.metadata arrives empty.
    """
    meta_json = json.dumps(metadata)
    lkapi = _client()
    try:
        # Create room first with metadata embedded — this guarantees the room
        # carries the agent_id even if the dispatch job metadata is lost.
        await lkapi.room.create_room(
            api.CreateRoomRequest(
                name=room_name,
                metadata=meta_json,
            )
        )
        dispatch = await lkapi.agent_dispatch.create_dispatch(
            api.CreateAgentDispatchRequest(
                agent_name=agent_name,
                room=room_name,
                metadata=meta_json,
            )
        )
        return dispatch.id
    finally:
        await lkapi.aclose()


async def create_room(room_name: str) -> None:
    """Ensure a LiveKit room exists."""
    lkapi = _client()
    try:
        await lkapi.room.create_room(
            api.CreateRoomRequest(name=room_name)
        )
    finally:
        await lkapi.aclose()


def make_room_name(agent_id: str, prefix: str = "call") -> str:
    return f"{prefix}-{agent_id[:8]}-{uuid.uuid4().hex[:8]}"
