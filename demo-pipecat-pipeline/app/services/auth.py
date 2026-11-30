import logging
from datetime import datetime, timedelta, timezone

from bson import ObjectId
from jose import JWTError, jwt
from passlib.context import CryptContext

from app.config import settings
from app.services.db import _get_client

logger = logging.getLogger(__name__)

_pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
_ALGORITHM = "HS256"


def hash_password(password: str) -> str:
    return _pwd_context.hash(password)


def verify_password(plain: str, hashed: str) -> bool:
    return _pwd_context.verify(plain, hashed)


def create_access_token(user_id: str, role: str) -> str:
    expiry = datetime.now(timezone.utc) + timedelta(hours=settings.JWT_EXPIRY_HOURS)
    return jwt.encode({"sub": user_id, "role": role, "exp": expiry}, settings.JWT_SECRET, algorithm=_ALGORITHM)


def decode_token(token: str) -> dict:
    return jwt.decode(token, settings.JWT_SECRET, algorithms=[_ALGORITHM])


def _users_col():
    return _get_client()[settings.MONGODB_DB_NAME]["users"]


def _serialize(doc: dict) -> dict:
    doc = dict(doc)
    doc["_id"] = str(doc["_id"])
    doc.pop("hashed_password", None)
    if doc.get("created_at"):
        doc["created_at"] = doc["created_at"].isoformat()
    return doc


async def get_user_by_email(email: str) -> dict | None:
    """Returns raw doc including hashed_password — for login verification only."""
    return await _users_col().find_one({"email": email.lower()})


async def get_user_by_id(user_id: str) -> dict | None:
    try:
        doc = await _users_col().find_one({"_id": ObjectId(user_id)})
    except Exception:
        return None
    return _serialize(doc) if doc else None


async def create_user(email: str, name: str, password: str, role: str, created_by: str) -> dict:
    doc = {
        "email": email.lower(),
        "name": name,
        "hashed_password": hash_password(password),
        "role": role,
        "is_active": True,
        "created_at": datetime.now(timezone.utc),
        "created_by": created_by,
    }
    result = await _users_col().insert_one(doc)
    doc["_id"] = str(result.inserted_id)
    return _serialize(doc)


async def list_users() -> list[dict]:
    docs = []
    async for doc in _users_col().find({}).sort("created_at", -1):
        docs.append(_serialize(doc))
    return docs


async def update_user(user_id: str, name: str, role: str, is_active: bool) -> bool:
    try:
        result = await _users_col().update_one(
            {"_id": ObjectId(user_id)},
            {"$set": {"name": name, "role": role, "is_active": is_active}},
        )
    except Exception:
        return False
    return result.matched_count > 0


async def delete_user(user_id: str) -> bool:
    try:
        result = await _users_col().delete_one({"_id": ObjectId(user_id)})
    except Exception:
        return False
    return result.deleted_count > 0


async def ensure_indexes() -> None:
    await _users_col().create_index("email", unique=True)
