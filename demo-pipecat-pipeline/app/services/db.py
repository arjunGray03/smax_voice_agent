"""
MongoDB service using Motor (async driver).

Call document schema:
  {
    _id:              call_sid (str)
    direction:        "outbound" | "inbound"
    to:               "+91..."
    from_number:      "+1..."
    speaker:          "ritu"
    system_prompt:    "You are Pihu..."
    status:           "initiated" | "in-progress" | "completed"
    started_at:       datetime
    ended_at:         datetime | None
    duration_seconds: int | None
    barge_in_count:   int
    conversation:     [{"role": "user"|"assistant", "content": "..."}]
    recording_sid:    str | None
    recording_url:    str | None
    analysis: {
      status:               "pending" | "processing" | "done" | "failed"
      error:                str | None
      analyzed_at:          datetime | None
      recording_transcript: str | None
      score:                int (1-10)
      score_reason:         str
      intents:              list[str]
      key_info:             dict
      summary:              str
    }
  }

Agent document schema:
  {
    _id:        ObjectId (str)
    name:       "Pihu - PNB Assistant"
    prompt:     "You are Pihu..."
    speaker:    "priya"
    created_at: datetime
  }
"""
import logging
from datetime import datetime, timezone

from bson import ObjectId
import certifi
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorCollection

from app.config import settings

logger = logging.getLogger(__name__)

_client: AsyncIOMotorClient | None = None


def _get_client() -> AsyncIOMotorClient:
    global _client
    if _client is None:
        # tlsCAFile=certifi.where() bypasses Windows cert store + pyOpenSSL path,
        # avoiding the X509.get_extension() removal in pyOpenSSL 24+.
        _client = AsyncIOMotorClient(settings.MONGODB_URI, tlsCAFile=certifi.where())
    return _client


def _get_collection() -> AsyncIOMotorCollection:
    return _get_client()[settings.MONGODB_DB_NAME]["calls"]


def _get_agents_collection() -> AsyncIOMotorCollection:
    return _get_client()[settings.MONGODB_DB_NAME]["agents"]


def _get_skills_collection() -> AsyncIOMotorCollection:
    return _get_client()[settings.MONGODB_DB_NAME]["skills"]


# ---------------------------------------------------------------------------
# Agent CRUD
# ---------------------------------------------------------------------------

def _serialize_agent(doc: dict) -> dict:
    doc["_id"] = str(doc["_id"])
    if doc.get("created_at"):
        doc["created_at"] = doc["created_at"].isoformat()
    return doc


async def create_agent(
    name: str,
    prompt: str,
    speaker: str,
    skill_ids: list[str] | None = None,
    stt_provider: str = "",
    tts_provider: str = "",
    language: str = "",
    llm_provider: str = "",
    llm_model: str = "",
    greeting: str | None = None,
    engine_mode: str = "pipeline",
    realtime_model: str = "gpt-realtime-2",
    realtime_voice: str = "alloy",
    realtime_provider: str = "openai",
    agent_role: str | None = None,
    agent_goal: str | None = None,
    who_speaks_first: str = "agent",
    call_recording_enabled: bool = True,
    pronunciation_rules: list[dict] | None = None,
    dynamic_variables: list[dict] | None = None,
    elevenlabs_agent_id: str | None = None,
) -> dict:
    col = _get_agents_collection()
    doc = {
        "name": name,
        "prompt": prompt,
        "speaker": speaker,
        "skill_ids": skill_ids or [],
        "stt_provider": stt_provider,
        "tts_provider": tts_provider,
        "language": language,
        "llm_provider": llm_provider,
        "llm_model": llm_model,
        "greeting": greeting,
        "engine_mode": engine_mode,
        "realtime_model": realtime_model,
        "realtime_voice": realtime_voice,
        "realtime_provider": realtime_provider,
        "agent_role": agent_role,
        "agent_goal": agent_goal,
        "who_speaks_first": who_speaks_first,
        "call_recording_enabled": call_recording_enabled,
        "pronunciation_rules": pronunciation_rules,
        "dynamic_variables": dynamic_variables,
        "elevenlabs_agent_id": elevenlabs_agent_id,
        "created_at": utcnow(),
    }
    result = await col.insert_one(doc)
    doc["_id"] = str(result.inserted_id)
    doc["created_at"] = doc["created_at"].isoformat()
    return doc


async def list_agents() -> list[dict]:
    col = _get_agents_collection()
    docs = []
    async for doc in col.find({}).sort("created_at", -1):
        docs.append(_serialize_agent(doc))
    return docs


async def get_agent(agent_id: str) -> dict | None:
    col = _get_agents_collection()
    try:
        doc = await col.find_one({"_id": ObjectId(agent_id)})
    except Exception as exc:
        logger.error("get_agent(%s) exception: %s", agent_id, exc)
        return None
    if doc is None:
        logger.warning("get_agent(%s): document not found in %s.agents", agent_id, col.database.name)
    return _serialize_agent(doc) if doc else None


async def update_agent(
    agent_id: str,
    name: str,
    prompt: str,
    speaker: str,
    skill_ids: list[str] | None = None,
    stt_provider: str = "",
    tts_provider: str = "",
    language: str = "",
    llm_provider: str = "",
    llm_model: str = "",
    greeting: str | None = None,
    engine_mode: str = "pipeline",
    realtime_model: str = "gpt-realtime-2",
    realtime_voice: str = "alloy",
    realtime_provider: str = "openai",
    agent_role: str | None = None,
    agent_goal: str | None = None,
    who_speaks_first: str = "agent",
    call_recording_enabled: bool = True,
    pronunciation_rules: list[dict] | None = None,
    dynamic_variables: list[dict] | None = None,
    elevenlabs_agent_id: str | None = None,
) -> bool:
    col = _get_agents_collection()
    try:
        result = await col.update_one(
            {"_id": ObjectId(agent_id)},
            {"$set": {
                "name": name, "prompt": prompt, "speaker": speaker,
                "skill_ids": skill_ids or [],
                "stt_provider": stt_provider, "tts_provider": tts_provider,
                "language": language,
                "llm_provider": llm_provider, "llm_model": llm_model,
                "greeting": greeting,
                "engine_mode": engine_mode,
                "realtime_model": realtime_model,
                "realtime_voice": realtime_voice,
                "realtime_provider": realtime_provider,
                "agent_role": agent_role,
                "agent_goal": agent_goal,
                "who_speaks_first": who_speaks_first,
                "call_recording_enabled": call_recording_enabled,
                "pronunciation_rules": pronunciation_rules,
                "dynamic_variables": dynamic_variables,
                "elevenlabs_agent_id": elevenlabs_agent_id,
            }},
        )
    except Exception:
        return False
    return result.matched_count > 0


async def delete_agent(agent_id: str) -> bool:
    col = _get_agents_collection()
    try:
        result = await col.delete_one({"_id": ObjectId(agent_id)})
    except Exception:
        return False
    return result.deleted_count > 0


async def finalize_elevenlabs_call(
    call_sid: str,
    conversation: list[dict],
    duration_seconds: int | None,
    recording_url: str | None,
    el_analysis: dict | None = None,
    metrics: dict | None = None,
) -> None:
    """Update an ElevenLabs call record when the post-call webhook fires."""
    col = _get_collection()
    fields: dict = {
        "status": "completed",
        "ended_at": utcnow(),
        "conversation": conversation,
    }
    if duration_seconds is not None:
        fields["duration_seconds"] = int(duration_seconds)
    if recording_url:
        fields["recording_url"] = recording_url
    if el_analysis:
        fields["el_analysis"] = el_analysis
    if metrics:
        fields["metrics"] = metrics
    try:
        await col.update_one({"_id": call_sid}, {"$set": fields})
        logger.info("[DB] ElevenLabs call finalized: %s | duration=%s | turns=%d",
                    call_sid, duration_seconds, len(conversation))
    except Exception as exc:
        logger.error("[DB] finalize_elevenlabs_call failed for %s: %s", call_sid, exc)


async def update_call_status(call_sid: str, status: str) -> None:
    """Update call status; also stamps started_at when moving to in-progress."""
    col = _get_collection()
    fields: dict = {"status": status}
    if status == "in-progress":
        fields["started_at"] = utcnow()
    try:
        await col.update_one({"_id": call_sid}, {"$set": fields})
        logger.info("[DB] Call status → %s for %s", status, call_sid)
    except Exception as exc:
        logger.error("[DB] update_call_status failed for %s: %s", call_sid, exc)


async def set_agent_engine_mode(agent_id: str, engine_mode: str) -> None:
    """Patch only the engine_mode field of an agent document."""
    col = _get_agents_collection()
    try:
        await col.update_one(
            {"_id": ObjectId(agent_id)},
            {"$set": {"engine_mode": engine_mode}},
        )
    except Exception as exc:
        logger.warning("set_agent_engine_mode: failed for %s: %s", agent_id, exc)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Skills CRUD
# ---------------------------------------------------------------------------

def _serialize_skill(doc: dict) -> dict:
    doc["_id"] = str(doc["_id"])
    if doc.get("created_at"):
        doc["created_at"] = doc["created_at"].isoformat()
    return doc


async def create_skill(name: str, nodes: list, edges: list) -> dict:
    col = _get_skills_collection()
    doc = {"name": name, "nodes": nodes, "edges": edges, "created_at": utcnow()}
    result = await col.insert_one(doc)
    doc["_id"] = str(result.inserted_id)
    doc["created_at"] = doc["created_at"].isoformat()
    return doc


async def list_skills() -> list[dict]:
    col = _get_skills_collection()
    docs = []
    async for doc in col.find({}).sort("created_at", -1):
        docs.append(_serialize_skill(doc))
    return docs


async def get_skill(skill_id: str) -> dict | None:
    col = _get_skills_collection()
    try:
        doc = await col.find_one({"_id": ObjectId(skill_id)})
    except Exception:
        return None
    return _serialize_skill(doc) if doc else None


async def update_skill(skill_id: str, name: str, nodes: list, edges: list) -> bool:
    col = _get_skills_collection()
    try:
        result = await col.update_one(
            {"_id": ObjectId(skill_id)},
            {"$set": {"name": name, "nodes": nodes, "edges": edges}},
        )
    except Exception:
        return False
    return result.matched_count > 0


async def delete_skill(skill_id: str) -> bool:
    col = _get_skills_collection()
    try:
        result = await col.delete_one({"_id": ObjectId(skill_id)})
    except Exception:
        return False
    return result.deleted_count > 0


async def get_skills_by_ids(skill_ids: list[str]) -> list[dict]:
    if not skill_ids:
        return []
    col = _get_skills_collection()
    oids = []
    for sid in skill_ids:
        try:
            oids.append(ObjectId(sid))
        except Exception:
            pass
    docs = []
    async for doc in col.find({"_id": {"$in": oids}}):
        docs.append(_serialize_skill(doc))
    return docs


async def save_call(
    call_sid: str,
    direction: str,
    to: str,
    from_number: str,
    speaker: str,
    system_prompt: str | None,
    agent_name: str | None = None,
    dynamic_variables: dict | None = None,
) -> None:
    """Insert a new call document when a call is initiated."""
    col = _get_collection()
    doc = {
        "_id": call_sid,
        "call_sid": call_sid,
        "direction": direction,
        "to": to,
        "from_number": from_number,
        "speaker": speaker,
        "system_prompt": system_prompt,
        "agent_name": agent_name,
        "dynamic_variables": dynamic_variables or {},
        "status": "initiated",
        "started_at": utcnow(),
        "ended_at": None,
        "duration_seconds": None,
        "barge_in_count": 0,
        "conversation": [],
        "recording_sid": None,
        "recording_url": None,
        "analysis": {"status": "pending", "error": None, "analyzed_at": None},
    }
    try:
        await col.insert_one(doc)
        logger.info("[DB] Call record created: %s", call_sid)
    except Exception as exc:
        logger.error("[DB] Failed to create call record %s: %s", call_sid, exc)


async def update_call_completed(
    call_sid: str,
    conversation: list[dict],
    started_at: datetime,
    barge_in_count: int = 0,
    metrics: dict | None = None,
    pipeline_errors: list[str] | None = None,
    engine_mode: str = "pipeline",
) -> None:
    """Update call with conversation, metrics and end time when stream closes."""
    ended_at = utcnow()
    duration = int((ended_at - started_at).total_seconds())
    col = _get_collection()
    update: dict = {
        "status": "completed",
        "ended_at": ended_at,
        "duration_seconds": duration,
        "barge_in_count": barge_in_count,
        "conversation": conversation,
        "engine_mode": engine_mode,
    }
    if metrics:
        update["metrics"] = metrics
    if pipeline_errors:
        update["pipeline_errors"] = pipeline_errors
    try:
        await col.update_one({"_id": call_sid}, {"$set": update}, upsert=True)
        logger.info("[DB] Call completed: %s | duration=%ds | turns=%d | barge_ins=%d",
                    call_sid, duration, len(conversation), barge_in_count)
    except Exception as exc:
        logger.error("[DB] Failed to update call %s: %s", call_sid, exc)


async def save_livekit_call(
    call_id: str,
    agent_id: str,
    agent_name: str | None,
    room_name: str,
    to: str,
) -> None:
    """Insert a call record for a LiveKit outbound call."""
    col = _get_collection()
    doc = {
        "_id": call_id,
        "call_sid": call_id,
        "direction": "outbound",
        "engine_mode": "livekit",
        "agent_id": agent_id,
        "agent_name": agent_name,
        "livekit_room_name": room_name,
        "to": to,
        "status": "initiated",
        "started_at": utcnow(),
        "ended_at": None,
        "duration_seconds": None,
        "conversation": [],
        "recording_url": None,
        "analysis": {"status": "pending", "error": None, "analyzed_at": None},
    }
    try:
        await col.insert_one(doc)
        logger.info("[DB] LiveKit call record created: %s", call_id)
    except Exception as exc:
        logger.error("[DB] Failed to create LiveKit call record %s: %s", call_id, exc)


async def complete_livekit_call(
    call_id: str,
    report: dict,
    overall_metrics: dict | None = None,
    conversation: list | None = None,
    recording_s3_key: str | None = None,
) -> None:
    """Update a LiveKit call with its session report and metrics.
    upsert=True handles cases where save_livekit_call never ran."""
    col = _get_collection()
    try:
        fields = {
            "status": "completed",
            "engine_mode": "livekit",
            "report": report,
            "conversation": conversation if conversation is not None else report.get("conversation", []),
            "duration_seconds": report.get("duration", 0),
            "usage": report.get("usage", {}),
            "ended_at": utcnow(),
        }
        if overall_metrics is not None:
            fields["overall_metrics"] = overall_metrics
        if recording_s3_key is not None:
            fields["recording_s3_key"] = recording_s3_key
        await col.update_one({"_id": call_id}, {"$set": fields}, upsert=True)
        logger.info("[DB] LiveKit call completed: %s", call_id)
    except Exception as exc:
        logger.error("[DB] Failed to complete LiveKit call %s: %s", call_id, exc)


async def update_call_recording(
    call_sid: str,
    recording_sid: str,
    recording_url: str,
) -> None:
    """Update call with Twilio recording details."""
    col = _get_collection()
    try:
        await col.update_one(
            {"_id": call_sid},
            {"$set": {
                "recording_sid": recording_sid,
                "recording_url": recording_url,
            }},
        )
        logger.info("[DB] Recording saved for %s: %s", call_sid, recording_sid)
    except Exception as exc:
        logger.error("[DB] Failed to save recording for %s: %s", call_sid, exc)


# ---------------------------------------------------------------------------
# Egress webhook helpers
# ---------------------------------------------------------------------------

async def save_egress_id(call_id: str, egress_id: str) -> None:
    """Persist egress_id on the call document immediately after egress starts.

    This allows the webhook handler to look up the call by egress_id even if
    the worker restarts before the egress_ended event fires.
    """
    col = _get_collection()
    try:
        await col.update_one(
            {"_id": call_id},
            {"$set": {
                "egress_id": egress_id,
                "recording_status": "started",
            }},
            upsert=True,
        )
        logger.info("[DB] egress_id saved for call %s: %s", call_id, egress_id)
    except Exception as exc:
        logger.error("[DB] Failed to save egress_id for call %s: %s", call_id, exc)


async def finalize_recording(
    egress_id: str,
    status: str,
    error: str | None,
    location: str | None,
) -> None:
    """Called by the webhook handler when egress_ended fires.

    Looks up the call by egress_id and writes the final recording location
    plus status.  Uses upsert=False because we never create new documents
    here — if the call document is missing it means something went very wrong
    upstream and we just log.
    """
    col = _get_collection()

    update_fields: dict = {
        "recording_status": status,
        "recording_finalized_at": utcnow(),
    }
    if error:
        update_fields["recording_error"] = error
    if location:
        update_fields["recording_s3_key"] = location
        # Mirror into recording_url for UI convenience
        update_fields["recording_url"] = location

    try:
        result = await col.update_one(
            {"egress_id": egress_id},
            {"$set": update_fields},
        )
        if result.matched_count == 0:
            logger.warning(
                "[DB] finalize_recording: no call found for egress_id=%s "
                "(worker may have restarted before save_egress_id ran)",
                egress_id,
            )
        else:
            logger.info(
                "[DB] Recording finalized for egress_id=%s | status=%s | location=%s",
                egress_id, status, location,
            )
    except Exception as exc:
        logger.error(
            "[DB] Failed to finalize recording for egress_id=%s: %s",
            egress_id, exc,
        )


async def mark_recording_started(egress_id: str) -> None:
    """Optional: update recording_status when egress_started webhook fires.

    Useful for dashboards that want to show 'recording in progress'.
    """
    col = _get_collection()
    try:
        await col.update_one(
            {"egress_id": egress_id},
            {"$set": {"recording_status": "in_progress"}},
        )
        logger.info("[DB] Recording marked in_progress for egress_id=%s", egress_id)
    except Exception as exc:
        logger.error(
            "[DB] Failed to mark recording started for egress_id=%s: %s",
            egress_id, exc,
        )