"""
Reports API — serves call history and stats from MongoDB.
"""
import asyncio
import logging

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, HTTPException, Query
from app.core.auth_deps import require_viewer

from app.config import settings
from app.services.analysis import run_call_analysis
from app.services.db import _get_collection

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/reports", tags=["reports"])


def _s3_key_from_location(location: str) -> tuple[str, str]:
    """Parse a LiveKit file_results location into (bucket, key).

    LiveKit returns the location as an S3 URI:  s3://bucket/path/to/file.mp3
    Falls back to using AWS_S3_BUCKET_NAME + treating the whole string as a key
    if the format doesn't match."""
    if location.startswith("s3://"):
        without_scheme = location[5:]          # bucket/path/to/file.mp3
        bucket, _, key = without_scheme.partition("/")
        return bucket or settings.AWS_S3_BUCKET_NAME, key
    # Already a plain key or unknown format — use configured bucket
    return settings.AWS_S3_BUCKET_NAME, location


def _presign_recording(doc: dict) -> None:
    """If a call has a recording_s3_key but no recording_url, generate a
    fresh 7-day pre-signed S3 URL and inject it as recording_url in-place.
    Falls back gracefully — never raises."""
    if doc.get("recording_url") or not doc.get("recording_s3_key"):
        return
    if not settings.AWS_S3_BUCKET_NAME:
        return
    try:
        bucket, key = _s3_key_from_location(doc["recording_s3_key"])
        client = boto3.client(
            "s3",
            region_name=settings.AWS_REGION,
            # aws_access_key_id=settings.AWS_ACCESS_KEY_ID,
            # aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY,
        )
        doc["recording_url"] = client.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": bucket,
                "Key": key,
                # Force browser to play inline regardless of the
                # Content-Type LiveKit set during upload.
                "ResponseContentType": "audio/mpeg",
                "ResponseContentDisposition": "inline",
            },
            ExpiresIn=604800,  # 7 days — AWS maximum for pre-signed URLs
        )
    except (BotoCoreError, ClientError, Exception) as exc:
        logger.warning("Could not generate pre-signed URL for %s: %s", doc.get("_id"), exc)


@router.get("/calls")
async def list_calls(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    status: str | None = None,
    engine_mode: str | None = None,
    direction: str | None = None,
    _=Depends(require_viewer),
) -> dict:
    """List calls with pagination. Filter by status, engine_mode, or direction."""
    col = _get_collection()
    query: dict = {}
    if status:
        query["status"] = status
    if engine_mode:
        query["engine_mode"] = engine_mode
    if direction:
        query["direction"] = direction

    skip = (page - 1) * limit
    total = await col.count_documents(query)

    cursor = col.find(query, {"conversation": 0}).sort("started_at", -1).skip(skip).limit(limit)
    calls = []
    async for doc in cursor:
        doc["_id"] = str(doc["_id"])
        if doc.get("started_at"):
            doc["started_at"] = doc["started_at"].isoformat()
        if doc.get("ended_at"):
            doc["ended_at"] = doc["ended_at"].isoformat()
        _presign_recording(doc)
        calls.append(doc)

    return {"total": total, "page": page, "limit": limit, "calls": calls}


@router.get("/calls/{call_sid}")
async def get_call(call_sid: str, _=Depends(require_viewer)) -> dict:
    """Get full call detail including conversation transcript."""
    col = _get_collection()
    doc = await col.find_one({"_id": call_sid})
    if not doc:
        raise HTTPException(status_code=404, detail="Call not found")
    doc["_id"] = str(doc["_id"])
    if doc.get("started_at"):
        doc["started_at"] = doc["started_at"].isoformat()
    if doc.get("ended_at"):
        doc["ended_at"] = doc["ended_at"].isoformat()
    _presign_recording(doc)
    return doc


@router.post("/calls/{call_sid}/analyze")
async def analyze_call(call_sid: str, _=Depends(require_viewer)) -> dict:
    """
    Trigger (or retry) call analysis for the given call_sid.
    Downloads the recording, transcribes it, and runs Claude analysis.
    Returns immediately; analysis runs in the background.
    """
    col = _get_collection()
    doc = await col.find_one({"_id": call_sid}, {"analysis": 1, "recording_url": 1})
    if not doc:
        raise HTTPException(status_code=404, detail="Call not found")

    current_status = (doc.get("analysis") or {}).get("status")
    if current_status == "processing":
        return {"status": "processing", "message": "Analysis already in progress"}

    asyncio.create_task(run_call_analysis(call_sid))
    return {"status": "started", "call_sid": call_sid}


@router.get("/governance/summary")
async def governance_summary(_=Depends(require_viewer)) -> dict:
    """Aggregate governance metrics: scores, intents, errors, latency."""
    col = _get_collection()

    # Base: completed calls only
    base = {"status": "completed"}

    total_completed = await col.count_documents(base)

    # Flagged = score < 6 OR has pipeline errors
    flagged_count = await col.count_documents({
        "status": "completed",
        "$or": [
            {"analysis.score": {"$lt": 6, "$exists": True}},
            {"pipeline_errors": {"$exists": True, "$not": {"$size": 0}}},
        ],
    })

    # Calls with pipeline errors
    error_calls = await col.count_documents({
        "status": "completed",
        "pipeline_errors": {"$exists": True, "$not": {"$size": 0}},
    })

    # Score distribution and averages via aggregation
    score_pipeline = [
        {"$match": {"status": "completed", "analysis.score": {"$exists": True, "$ne": None}}},
        {"$group": {
            "_id": None,
            "avg_score": {"$avg": "$analysis.score"},
            "scored_calls": {"$sum": 1},
            "scores": {"$push": "$analysis.score"},
        }},
    ]
    score_result = await col.aggregate(score_pipeline).to_list(1)
    avg_score = 0.0
    scored_calls = 0
    score_distribution = [0] * 10  # index 0 = score 1, index 9 = score 10
    if score_result:
        avg_score = round(score_result[0].get("avg_score") or 0, 1)
        scored_calls = score_result[0].get("scored_calls", 0)
        for s in score_result[0].get("scores", []):
            if isinstance(s, (int, float)) and 1 <= s <= 10:
                score_distribution[int(s) - 1] += 1

    # Intent counts
    intent_pipeline = [
        {"$match": {"status": "completed", "analysis.intents": {"$exists": True, "$ne": []}}},
        {"$unwind": "$analysis.intents"},
        {"$group": {"_id": "$analysis.intents", "count": {"$sum": 1}}},
        {"$sort": {"count": -1}},
        {"$limit": 15},
    ]
    intent_result = await col.aggregate(intent_pipeline).to_list(15)
    intent_counts = {r["_id"]: r["count"] for r in intent_result if r.get("_id")}

    # Agent avg scores
    agent_pipeline = [
        {"$match": {"status": "completed", "analysis.score": {"$exists": True, "$ne": None}, "agent_name": {"$exists": True, "$ne": None}}},
        {"$group": {
            "_id": "$agent_name",
            "avg_score": {"$avg": "$analysis.score"},
            "calls": {"$sum": 1},
        }},
        {"$sort": {"calls": -1}},
        {"$limit": 10},
    ]
    agent_result = await col.aggregate(agent_pipeline).to_list(10)
    agent_avg_scores = [
        {"agent": r["_id"], "avg_score": round(r["avg_score"], 1), "calls": r["calls"]}
        for r in agent_result
    ]

    # Avg pipeline metrics
    metrics_pipeline = [
        {"$match": {"status": "completed", "metrics": {"$exists": True}}},
        {"$group": {
            "_id": None,
            "avg_response_latency_ms": {"$avg": "$metrics.avg_response_latency_ms"},
            "avg_stt_ttfb_ms": {"$avg": "$metrics.avg_stt_ttfb_ms"},
            "avg_llm_ttfb_ms": {"$avg": "$metrics.avg_llm_ttfb_ms"},
            "avg_tts_ttfb_ms": {"$avg": "$metrics.avg_tts_ttfb_ms"},
        }},
    ]
    metrics_result = await col.aggregate(metrics_pipeline).to_list(1)
    avg_metrics = {}
    if metrics_result:
        m = metrics_result[0]
        avg_metrics = {
            "avg_response_latency_ms": round(m.get("avg_response_latency_ms") or 0),
            "avg_stt_ttfb_ms": round(m.get("avg_stt_ttfb_ms") or 0),
            "avg_llm_ttfb_ms": round(m.get("avg_llm_ttfb_ms") or 0),
            "avg_tts_ttfb_ms": round(m.get("avg_tts_ttfb_ms") or 0),
        }

    return {
        "avg_score": avg_score,
        "scored_calls": scored_calls,
        "total_completed": total_completed,
        "flagged_count": flagged_count,
        "error_rate": round(error_calls / total_completed, 3) if total_completed else 0,
        "score_distribution": score_distribution,
        "intent_counts": intent_counts,
        "agent_avg_scores": agent_avg_scores,
        "avg_metrics": avg_metrics,
    }


@router.get("/governance/flagged")
async def governance_flagged(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    _=Depends(require_viewer),
) -> dict:
    """Return calls flagged for low score (< 6) or pipeline errors."""
    col = _get_collection()
    query = {
        "status": "completed",
        "$or": [
            {"analysis.score": {"$lt": 6, "$exists": True}},
            {"pipeline_errors": {"$exists": True, "$not": {"$size": 0}}},
        ],
    }
    total = await col.count_documents(query)
    projection = {
        "call_sid": 1, "agent_name": 1, "direction": 1, "to": 1, "from_number": 1,
        "started_at": 1, "duration_seconds": 1, "engine_mode": 1,
        "analysis.score": 1, "analysis.score_reason": 1, "analysis.intents": 1,
        "pipeline_errors": 1,
    }
    cursor = col.find(query, projection).sort("started_at", -1).skip(offset).limit(limit)
    calls = []
    async for doc in cursor:
        doc["_id"] = str(doc["_id"])
        if doc.get("started_at"):
            doc["started_at"] = doc["started_at"].isoformat()
        analysis = doc.get("analysis") or {}
        calls.append({
            "call_sid": doc.get("call_sid") or doc["_id"],
            "agent_name": doc.get("agent_name") or "—",
            "direction": doc.get("direction", ""),
            "to": doc.get("to", ""),
            "from_number": doc.get("from_number", ""),
            "started_at": doc.get("started_at"),
            "duration_seconds": doc.get("duration_seconds"),
            "engine_mode": doc.get("engine_mode", "pipeline"),
            "score": analysis.get("score"),
            "score_reason": analysis.get("score_reason", ""),
            "intents": analysis.get("intents") or [],
            "pipeline_errors": doc.get("pipeline_errors") or [],
        })
    return {"total": total, "calls": calls}


@router.get("/stats")
async def get_stats(_=Depends(require_viewer)) -> dict:
    """Aggregate stats across all calls."""
    col = _get_collection()
    pipeline = [
        {
            "$group": {
                "_id": None,
                "total_calls": {"$sum": 1},
                "completed_calls": {"$sum": {"$cond": [{"$eq": ["$status", "completed"]}, 1, 0]}},
                "total_duration_seconds": {"$sum": {"$ifNull": ["$duration_seconds", 0]}},
                "avg_duration_seconds": {"$avg": {"$ifNull": ["$duration_seconds", 0]}},
                "calls_with_recording": {"$sum": {"$cond": [
                    {"$or": [
                        {"$ne": [{"$ifNull": ["$recording_url", None]}, None]},
                        {"$ne": [{"$ifNull": ["$recording_s3_key", None]}, None]},
                    ]},
                    1, 0,
                ]}},
            }
        }
    ]
    result = await col.aggregate(pipeline).to_list(1)
    if not result:
        return {
            "total_calls": 0,
            "completed_calls": 0,
            "total_duration_seconds": 0,
            "avg_duration_seconds": 0,
            "calls_with_recording": 0,
        }
    stats = result[0]
    stats.pop("_id", None)
    stats["avg_duration_seconds"] = round(stats.get("avg_duration_seconds") or 0, 1)
    return stats
