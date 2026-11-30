"""
External Agent router — trigger outbound calls via ElevenLabs Conversational AI.

Routes:
  GET  /api/external-agent/agents
  POST /api/external-agent/call
  PUT  /api/external-agent/call/records/elevenlabs/update   ← Lambda calls this

  POST /calls/elevenlabs/post-call   (public, webhook_router — no IP restriction)
    Handles ElevenLabs event types:
      post_call_transcription  → store transcript + trigger Claude analysis
      post_call_audio          → upload MP3 to S3, store recording_url
      call_initiation_failure  → mark call as failed
"""
import asyncio
import base64
import hashlib
import hmac
import json
import logging
import uuid

import boto3
import httpx
from fastapi import APIRouter, Depends, HTTPException, Request

from app.core.auth_deps import require_operator
from fastapi.responses import JSONResponse
from pydantic import BaseModel, field_validator

from app.config import settings
from app.services.db import (
    finalize_elevenlabs_call,
    get_agent,
    list_agents,
    save_call,
    update_call_recording,
    update_call_status,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/external-agent", tags=["external-agent"])

_ELEVENLABS_OUTBOUND_URL = "https://api.elevenlabs.io/v1/convai/twilio/outbound-call"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _verify_signature(raw_body: bytes, header: str, secret: str) -> bool:
    """Verify ElevenLabs-Signature HMAC-SHA256.

    Header format: "t=<timestamp>,v0=<hex_sig>"
    Signed payload: "<timestamp>.<raw_body_utf8>"
    """
    parts = {}
    for part in header.split(","):
        k, _, v = part.strip().partition("=")
        if k:
            parts[k] = v

    timestamp  = parts.get("t") or parts.get("timestamp")
    signature  = parts.get("v0") or parts.get("v1") or parts.get("signature") or parts.get("sig")

    if not timestamp or not signature:
        return False

    signed = f"{timestamp}.{raw_body.decode('utf-8', errors='replace')}"
    expected = hmac.new(secret.encode(), signed.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def _el_transcript_to_conversation(transcript: list[dict]) -> list[dict]:
    """Convert ElevenLabs transcript (role: agent|user) to our format."""
    result = []
    for msg in transcript:
        role = (msg.get("role") or "").lower()
        text = (msg.get("message") or msg.get("text") or msg.get("content") or "").strip()
        if not text:
            continue
        result.append({
            "role": "user" if role == "user" else "assistant",
            "content": text,
        })
    return result


def _lambda_transcript_to_conversation(transcript: list[dict]) -> list[dict]:
    """Convert Lambda transcript format ({User: ...} | {Bot: ...}) to our format."""
    result = []
    for msg in transcript:
        if not isinstance(msg, dict):
            continue
        if "User" in msg:
            result.append({"role": "user",      "content": msg["User"]})
        elif "Bot" in msg:
            result.append({"role": "assistant",  "content": msg["Bot"]})
    return result


async def _upload_audio_to_s3(conversation_id: str, audio_b64: str) -> str:
    """Decode base64 MP3 and upload to S3; return the public URL."""
    audio_bytes = base64.b64decode(audio_b64)
    key = f"elevenlabs-recordings/{conversation_id}.mp3"
    s3 = boto3.client(
        "s3",
        region_name=settings.AWS_REGION,
        # aws_access_key_id=settings.AWS_ACCESS_KEY_ID,
        # aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY,
    )
    loop = asyncio.get_event_loop()
    await loop.run_in_executor(
        None,
        lambda: s3.put_object(
            Bucket=settings.AWS_S3_BUCKET_NAME,
            Key=key,
            Body=audio_bytes,
            ContentType="audio/mpeg",
            ACL="public-read",
        ),
    )
    return (
        f"https://{settings.AWS_S3_BUCKET_NAME}"
        f".s3.{settings.AWS_REGION}.amazonaws.com/{key}"
    )


# ---------------------------------------------------------------------------
# Agent list + outbound call trigger
# ---------------------------------------------------------------------------

class ExternalCallRequest(BaseModel):
    agent_id: str
    to_number: str
    dynamic_variables: dict = {}

    @field_validator("to_number")
    @classmethod
    def must_be_e164(cls, v: str) -> str:
        if not v.startswith("+") or not v[1:].isdigit():
            raise ValueError("Phone number must be E.164 format, e.g. +919876543210")
        return v


@router.get("/agents")
async def list_external_agents(_=Depends(require_operator)) -> list[dict]:
    """Return agents that have an ElevenLabs agent ID configured."""
    all_agents = await list_agents()
    return [a for a in all_agents if a.get("elevenlabs_agent_id")]


@router.post("/call")
async def trigger_external_call(body: ExternalCallRequest, _=Depends(require_operator)) -> dict:
    """Initiate an outbound call through ElevenLabs Conversational AI via Twilio."""
    if not settings.ELEVENLABS_API_KEY:
        raise HTTPException(status_code=503, detail="ELEVENLABS_API_KEY not configured")
    if not settings.ELEVENLABS_PHONE_NUMBER_ID:
        raise HTTPException(status_code=503, detail="ELEVENLABS_PHONE_NUMBER_ID not configured")

    agent = await get_agent(body.agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")

    el_agent_id = agent.get("elevenlabs_agent_id")
    if not el_agent_id:
        raise HTTPException(
            status_code=400,
            detail="This agent does not have an ElevenLabs agent ID configured",
        )

    payload: dict = {
        "agent_id": el_agent_id,
        "agent_phone_number_id": settings.ELEVENLABS_PHONE_NUMBER_ID,
        "to_number": body.to_number,
    }
    if body.dynamic_variables:
        payload["conversation_initiation_client_data"] = {
            "dynamic_variables": body.dynamic_variables,
        }

    logger.info(
        "ElevenLabs outbound call | agent=%s | el_agent=%s | to=%s | vars=%s",
        body.agent_id, el_agent_id, body.to_number, list(body.dynamic_variables.keys()),
    )

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                _ELEVENLABS_OUTBOUND_URL,
                headers={
                    "xi-api-key": settings.ELEVENLABS_API_KEY,
                    "Content-Type": "application/json",
                },
                json=payload,
            )
            resp.raise_for_status()
            el_response = resp.json()
    except httpx.HTTPStatusError as exc:
        logger.error("ElevenLabs API error %s: %s", exc.response.status_code, exc.response.text)
        raise HTTPException(
            status_code=502,
            detail=f"ElevenLabs API error {exc.response.status_code}: {exc.response.text}",
        ) from exc
    except Exception as exc:
        logger.error("ElevenLabs call failed: %s", exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    call_id = (
        el_response.get("conversation_id")
        or el_response.get("call_sid")
        or f"el-{uuid.uuid4().hex[:16]}"
    )
    try:
        await save_call(
            call_sid=call_id,
            direction="outbound",
            to=body.to_number,
            from_number=settings.ELEVENLABS_PHONE_NUMBER_ID,
            speaker="elevenlabs",
            system_prompt=None,
            agent_name=agent.get("name"),
            dynamic_variables=body.dynamic_variables,
        )
    except Exception as exc:
        logger.warning("Failed to save ElevenLabs call record: %s", exc)

    logger.info("ElevenLabs call initiated | call_id=%s | response=%s", call_id, el_response)
    return {"status": "initiated", "call_id": call_id, "elevenlabs_response": el_response}


# ---------------------------------------------------------------------------
# Lambda update endpoint — called by the ElevenLabs Lambda with transcript
# or recording_url after it receives the webhook events
# ---------------------------------------------------------------------------

class ElevenLabsUpdateBody(BaseModel):
    conversation_id: str
    transcript: list[dict] | None = None   # [{User: "..."} | {Bot: "..."}] format
    recording_url: str | None = None


@router.put("/call/records/elevenlabs/update")
async def update_elevenlabs_record(body: ElevenLabsUpdateBody) -> dict:
    """
    Called by the Lambda to push transcript or recording_url.
    Exposed as /api/external-agent/call/records/elevenlabs/update but the
    Lambda is configured to call {BASE_URL}/api/v1/call/records/elevenlabs/update —
    both paths work once registered on the main app.
    """
    cid = body.conversation_id
    triggered_analysis = False

    if body.transcript is not None:
        conversation = _lambda_transcript_to_conversation(body.transcript)
        try:
            await finalize_elevenlabs_call(
                call_sid=cid,
                conversation=conversation,
                duration_seconds=None,
                recording_url=None,
            )
            logger.info("Lambda transcript update applied for %s (%d turns)", cid, len(conversation))
        except Exception as exc:
            logger.error("Lambda transcript update failed for %s: %s", cid, exc)

        try:
            from app.services.analysis import run_call_analysis
            asyncio.create_task(run_call_analysis(cid))
            triggered_analysis = True
        except Exception as exc:
            logger.warning("Failed to queue analysis for %s: %s", cid, exc)

    if body.recording_url:
        try:
            await update_call_recording(cid, recording_sid="", recording_url=body.recording_url)
            logger.info("Lambda recording_url update applied for %s", cid)
        except Exception as exc:
            logger.error("Lambda recording_url update failed for %s: %s", cid, exc)

    return {"success": True, "conversation_id": cid, "analysis_queued": triggered_analysis}


# ---------------------------------------------------------------------------
# Post-call webhook — under /calls/ so it bypasses IP restriction
# ---------------------------------------------------------------------------
webhook_router = APIRouter(prefix="/calls/elevenlabs", tags=["elevenlabs-webhook"])


@webhook_router.post("/post-call")
async def elevenlabs_post_call(request: Request):
    """
    ElevenLabs fires this when a conversation ends.

    Payload envelope:  {"type": "<event_type>", "data": {...}}

    Handled types:
      post_call_transcription  → store transcript, trigger Claude analysis
      post_call_audio          → decode base64 MP3, upload to S3, store URL
      call_initiation_failure  → mark call failed
    """
    raw_body = await request.body()

    # ── Signature verification ────────────────────────────────────────────
    secret = settings.ELEVENLABS_WEBHOOK_SECRET
    if secret:
        sig_header = (
            request.headers.get("ElevenLabs-Signature")
            or request.headers.get("elevenlabs-signature")
            or ""
        )
        if not sig_header or not _verify_signature(raw_body, sig_header, secret):
            logger.warning("ElevenLabs webhook: invalid signature — rejecting")
            return JSONResponse(status_code=401, content={"error": "Invalid signature"})
    else:
        logger.warning("ELEVENLABS_WEBHOOK_SECRET not set — skipping signature check")

    try:
        payload = json.loads(raw_body)
    except Exception:
        logger.error("ElevenLabs webhook: could not parse JSON body")
        return {"success": False, "error": "invalid JSON"}

    event_type      = payload.get("type", "")
    data            = payload.get("data") or {}
    conversation_id = data.get("conversation_id", "")

    logger.info("ElevenLabs webhook | type=%s | conversation_id=%s", event_type, conversation_id)

    # ── post_call_transcription ───────────────────────────────────────────
    if event_type == "post_call_transcription":
        if not conversation_id:
            logger.warning("post_call_transcription: missing conversation_id")
            return {"success": True, "skipped": True}

        # Fetch full conversation data from ElevenLabs API for complete metrics
        full_data: dict = {}
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                resp = await client.get(
                    f"https://api.elevenlabs.io/v1/convai/conversations/{conversation_id}",
                    headers={"xi-api-key": settings.ELEVENLABS_API_KEY},
                )
                resp.raise_for_status()
                full_data = resp.json()
            logger.info("Fetched full conversation data for %s", conversation_id)
        except Exception as exc:
            logger.warning("Could not fetch conversation details for %s: %s — falling back to webhook payload", conversation_id, exc)
            full_data = data  # fall back to webhook payload

        raw_transcript = full_data.get("transcript") or []
        conversation   = _el_transcript_to_conversation(raw_transcript)
        metadata       = full_data.get("metadata") or {}
        duration       = metadata.get("call_duration_secs")
        analysis_block = full_data.get("analysis") or {}

        # ElevenLabs native analysis fields saved as el_analysis for reference
        el_analysis = {
            "call_successful":             analysis_block.get("call_successful"),
            "transcript_summary":          analysis_block.get("transcript_summary"),
            "call_summary_title":          analysis_block.get("call_summary_title"),
            "evaluation_criteria_results": analysis_block.get("evaluation_criteria_results"),
            "data_collection_results":     analysis_block.get("data_collection_results"),
        } if analysis_block else None

        # ── Per-turn aggregation — same keys as Pipecat _MetricsLogger ──────
        llm_ttfbs: list[float] = []
        tts_ttfbs: list[float] = []
        asr_latencies: list[float] = []
        response_latencies: list[float] = []  # llm_ttfb + tts_ttfb per completed agent turn
        total_input_tokens = total_output_tokens = 0

        for turn in raw_transcript:
            m = (turn.get("conversation_turn_metrics") or {}).get("metrics") or {}
            llm_ttfb = (m.get("convai_llm_service_ttfb") or {}).get("elapsed_time")
            tts_ttfb = (m.get("convai_tts_service_ttfb") or {}).get("elapsed_time")
            asr_lat  = (m.get("convai_asr_trailing_service_latency") or {}).get("elapsed_time")
            if llm_ttfb is not None:
                llm_ttfbs.append(llm_ttfb * 1000)
            if tts_ttfb is not None:
                tts_ttfbs.append(tts_ttfb * 1000)
            if asr_lat is not None:
                asr_latencies.append(asr_lat * 1000)
            if llm_ttfb is not None and tts_ttfb is not None:
                response_latencies.append((llm_ttfb + tts_ttfb) * 1000)
            for model_data in (turn.get("llm_usage") or {}).get("model_usage", {}).values():
                total_input_tokens  += (model_data.get("input") or {}).get("tokens", 0)
                total_input_tokens  += (model_data.get("input_cache_read") or {}).get("tokens", 0)
                total_output_tokens += (model_data.get("output_total") or {}).get("tokens", 0)

        def _avg_ms(lst: list) -> int | None:
            return round(sum(lst) / len(lst)) if lst else None

        metrics: dict = {}
        if response_latencies:
            metrics["turns"]                   = len(response_latencies)
            metrics["avg_response_latency_ms"] = _avg_ms(response_latencies)
        if llm_ttfbs:          metrics["avg_llm_ttfb_ms"]        = _avg_ms(llm_ttfbs)
        if tts_ttfbs:          metrics["avg_tts_ttfb_ms"]        = _avg_ms(tts_ttfbs)
        if asr_latencies:      metrics["avg_stt_ttfb_ms"]        = _avg_ms(asr_latencies)
        if total_input_tokens: metrics["total_prompt_tokens"]     = total_input_tokens
        if total_output_tokens:metrics["total_completion_tokens"] = total_output_tokens
        _total = total_input_tokens + total_output_tokens
        if _total:             metrics["total_tokens"]            = _total

        # ── Charging totals from metadata ─────────────────────────────────
        charging  = metadata.get("charging") or {}
        tts_usage = charging.get("tts_usage") or {}
        asr_usage = charging.get("asr_usage") or {}
        if tts_usage.get("total_characters"):
            metrics["total_tts_chars"]         = tts_usage["total_characters"]
        if tts_usage.get("total_audio_output_seconds"):
            metrics["total_audio_output_secs"] = tts_usage["total_audio_output_seconds"]
        if asr_usage.get("total_audio_input_seconds"):
            metrics["total_asr_input_secs"]    = asr_usage["total_audio_input_seconds"]
        if charging.get("cost") is not None:
            metrics["cost"]                    = charging["cost"]

        try:
            await finalize_elevenlabs_call(
                call_sid=conversation_id,
                conversation=conversation,
                duration_seconds=duration,
                recording_url=None,
                el_analysis=el_analysis,
                metrics=metrics or None,
            )
        except Exception as exc:
            logger.error("post_call_transcription DB update failed for %s: %s", conversation_id, exc)

        try:
            from app.services.analysis import run_call_analysis
            asyncio.create_task(run_call_analysis(conversation_id))
            logger.info("Analysis task queued for %s", conversation_id)
        except Exception as exc:
            logger.warning("Failed to queue analysis for %s: %s", conversation_id, exc)

    # ── post_call_audio ───────────────────────────────────────────────────
    elif event_type == "post_call_audio":
        if not conversation_id:
            logger.warning("post_call_audio: missing conversation_id")
            return {"success": True, "skipped": True}

        audio_b64 = data.get("full_audio")
        if not audio_b64:
            logger.warning("post_call_audio: no full_audio in payload for %s", conversation_id)
            return {"success": True}

        try:
            recording_url = await _upload_audio_to_s3(conversation_id, audio_b64)
            await update_call_recording(
                call_sid=conversation_id,
                recording_sid="",
                recording_url=recording_url,
            )
            logger.info("Audio uploaded and recording_url set for %s: %s", conversation_id, recording_url)
        except Exception as exc:
            logger.error("post_call_audio S3 upload failed for %s: %s", conversation_id, exc)

    # ── call_initiation_failure ───────────────────────────────────────────
    elif event_type == "call_initiation_failure":
        failure_reason = data.get("failure_reason", "unknown")
        logger.warning(
            "ElevenLabs call initiation failure | conversation_id=%s | reason=%s",
            conversation_id, failure_reason,
        )
        if conversation_id:
            try:
                await update_call_status(conversation_id, "failed")
            except Exception as exc:
                logger.error("Failed to mark call failed for %s: %s", conversation_id, exc)

    else:
        logger.info("ElevenLabs webhook: ignoring unsupported event type '%s'", event_type)

    return {"success": True}
