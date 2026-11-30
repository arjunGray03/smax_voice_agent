"""
Telephony Integrations API — CRUD for telephony provider connections.

Supports: Twilio, WhatsApp (via Twilio), SIP trunk.
Auth tokens are stored in MongoDB but masked in all API responses.
Calls still use .env credentials — this is UI/storage only for now.
"""
import logging
from datetime import datetime, timezone

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException
from app.core.auth_deps import require_admin, require_operator
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel

from app.config import settings

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/telephony", tags=["telephony"])

_client: AsyncIOMotorClient | None = None


def _db():
    global _client
    if _client is None:
        _client = AsyncIOMotorClient(settings.MONGODB_URI)
    return _client[settings.MONGODB_DB_NAME]


def _col():
    return _db()["telephony_providers"]


def _num_col():
    return _db()["phone_number_configs"]


def _mask(doc: dict) -> dict:
    creds = dict(doc.get("credentials", {}))
    if "auth_token" in creds:
        creds["auth_token"] = "••••••••"
    if "sip_password" in creds:
        creds["sip_password"] = "••••••••"
    return {**doc, "credentials": creds}


def _serialize(doc: dict) -> dict:
    doc = dict(doc)
    doc["_id"] = str(doc["_id"])
    if "created_at" in doc and isinstance(doc["created_at"], datetime):
        doc["created_at"] = doc["created_at"].isoformat()
    return _mask(doc)


async def _get_provider_raw(provider_id: str) -> dict:
    try:
        oid = ObjectId(provider_id)
    except Exception:
        raise HTTPException(400, "Invalid provider ID")
    doc = await _col().find_one({"_id": oid})
    if not doc:
        raise HTTPException(404, "Provider not found")
    return doc


class TelephonyBody(BaseModel):
    provider: str
    name: str = ""
    credentials: dict


class ConfigureNumberBody(BaseModel):
    phone_number: str
    friendly_name: str = ""
    agent_id: str = ""


@router.get("")
async def list_providers(_=Depends(require_operator)) -> list[dict]:
    docs = await _col().find({}).sort("created_at", -1).to_list(length=100)
    return [_serialize(d) for d in docs]


@router.post("", status_code=201)
async def add_provider(body: TelephonyBody, _=Depends(require_admin)) -> dict:
    provider = body.provider.lower()
    if provider not in ("twilio", "whatsapp_meta", "sip"):
        raise HTTPException(400, "provider must be twilio, whatsapp_meta, or sip")

    creds = dict(body.credentials)
    status = "active"
    fingerprint = ""

    if provider == "twilio":
        sid   = creds.get("account_sid", "").strip()
        token = creds.get("auth_token", "").strip()
        if not sid or not token:
            raise HTTPException(400, "account_sid and auth_token are required")

        try:
            from twilio.rest import Client as TwilioClient
            twilio = TwilioClient(sid, token)
            account = twilio.api.accounts(sid).fetch()
            status = "active" if account.status == "active" else "error"
        except Exception as exc:
            raise HTTPException(400, f"Twilio verification failed: {exc}")

        if provider == "twilio":
            try:
                numbers = twilio.incoming_phone_numbers.list(limit=50)
                creds["phone_numbers"] = [
                    {
                        "phone_number":   n.phone_number,
                        "friendly_name":  n.friendly_name,
                        "sid":            n.sid,
                        "voice_url":      n.voice_url or "",
                        "sms_url":        n.sms_url or "",
                    }
                    for n in numbers
                ]
            except Exception:
                creds["phone_numbers"] = []

        fingerprint = sid[-12:] if len(sid) >= 12 else sid

    elif provider == "whatsapp_meta":
        phone_num_id = creds.get("phone_number_id", "").strip()
        token        = creds.get("token", "").strip()
        if not phone_num_id or not token:
            raise HTTPException(400, "phone_number_id and token are required")
        fingerprint = phone_num_id[-12:] if len(phone_num_id) >= 12 else phone_num_id
        # Include the webhook URL so the UI can display it
        creds["webhook_url"] = f"{settings.BASE_URL.rstrip('/')}/calls/whatsapp/webhook"

    elif provider == "sip":
        trunk_uri = creds.get("sip_trunk_uri", "").strip()
        if not trunk_uri:
            raise HTTPException(400, "sip_trunk_uri is required")
        fingerprint = trunk_uri[-12:] if len(trunk_uri) >= 12 else trunk_uri

    doc = {
        "provider":    provider,
        "name":        body.name.strip(),
        "credentials": creds,
        "status":      status,
        "fingerprint": fingerprint,
        "created_at":  datetime.now(timezone.utc),
    }
    result = await _col().insert_one(doc)
    doc["_id"] = result.inserted_id
    return _serialize(doc)


@router.delete("/{provider_id}", status_code=204)
async def remove_provider(provider_id: str, _=Depends(require_admin)) -> None:
    try:
        oid = ObjectId(provider_id)
    except Exception:
        raise HTTPException(400, "Invalid provider ID")
    result = await _col().delete_one({"_id": oid})
    if result.deleted_count == 0:
        raise HTTPException(404, "Provider not found")


@router.get("/{provider_id}/numbers")
async def get_numbers(provider_id: str, _=Depends(require_operator)) -> list[dict]:
    """Fetch live phone number data from Twilio + merge with our agent assignments."""
    doc = await _get_provider_raw(provider_id)
    if doc["provider"] != "twilio":
        return []

    sid   = doc["credentials"].get("account_sid", "")
    token = doc["credentials"].get("auth_token", "")

    # Fetch fresh from Twilio
    try:
        from twilio.rest import Client as TwilioClient
        twilio = TwilioClient(sid, token)
        numbers = twilio.incoming_phone_numbers.list(limit=50)
        raw = [
            {
                "phone_number":  n.phone_number,
                "friendly_name": n.friendly_name,
                "sid":           n.sid,
                "voice_url":     n.voice_url or "",
                "sms_url":       n.sms_url or "",
            }
            for n in numbers
        ]
    except Exception as exc:
        logger.warning("Failed to fetch numbers from Twilio: %s", exc)
        raw = doc["credentials"].get("phone_numbers", [])
        if raw and isinstance(raw[0], str):
            raw = [{"phone_number": n, "friendly_name": "", "sid": "", "voice_url": "", "sms_url": ""} for n in raw]

    # Merge with our stored agent assignments
    configs = {
        c["phone_number"]: c
        async for c in _num_col().find({"provider_id": provider_id})
    }

    base_url = settings.BASE_URL.rstrip("/")
    result = []
    for n in raw:
        num = n["phone_number"]
        cfg = configs.get(num, {})
        voice_url = n.get("voice_url", "")
        if not voice_url:
            ownership = "unassigned"
        elif voice_url.startswith(base_url):
            ownership = "ours"
        else:
            ownership = "elsewhere"

        result.append({
            **n,
            "ownership":    ownership,
            "agent_id":     cfg.get("agent_id", ""),
            "custom_friendly_name": cfg.get("friendly_name", ""),
        })
    return result


@router.post("/{provider_id}/numbers/configure")
async def configure_number(provider_id: str, body: ConfigureNumberBody, _=Depends(require_admin)) -> dict:
    """Assign a voice agent to a phone number and update its Twilio webhook."""
    doc = await _get_provider_raw(provider_id)
    if doc["provider"] != "twilio":
        raise HTTPException(400, "Only Twilio numbers can be configured")

    sid   = doc["credentials"].get("account_sid", "")
    token = doc["credentials"].get("auth_token", "")
    num   = body.phone_number.strip()
    if not num:
        raise HTTPException(400, "phone_number is required")

    # Update Twilio webhook to our inbound handler
    inbound_url = f"{settings.BASE_URL.rstrip('/')}/calls/inbound/webhook"
    try:
        from twilio.rest import Client as TwilioClient
        twilio = TwilioClient(sid, token)
        numbers = twilio.incoming_phone_numbers.list(phone_number=num, limit=1)
        if not numbers:
            raise HTTPException(404, f"Number {num} not found in this Twilio account")
        numbers[0].update(voice_url=inbound_url, voice_method="POST")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(400, f"Failed to update Twilio webhook: {exc}")

    # Upsert agent assignment in our DB
    await _num_col().update_one(
        {"provider_id": provider_id, "phone_number": num},
        {"$set": {
            "provider_id":   provider_id,
            "phone_number":  num,
            "friendly_name": body.friendly_name.strip(),
            "agent_id":      body.agent_id.strip(),
            "voice_url":     inbound_url,
            "configured_at": datetime.now(timezone.utc),
        }},
        upsert=True,
    )

    return {
        "phone_number": num,
        "voice_url":    inbound_url,
        "agent_id":     body.agent_id,
        "friendly_name": body.friendly_name,
        "ownership":    "ours",
    }
