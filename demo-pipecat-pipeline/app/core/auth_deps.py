import os

from fastapi import Cookie, Depends, HTTPException, Request, status
from jose import JWTError

from app.config import settings
from app.services.auth import decode_token, get_user_by_id

_401 = HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
_403 = HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient permissions")

_BYPASS_USER = {"_id": "bypass", "name": "System", "email": "system@talkk.ai", "role": "admin", "is_active": True}


def _bypass_origins() -> set[str]:
    return {o.strip() for o in settings.BYPASS_AUTH_ORIGINS.split(",") if o.strip()}


def _is_bypassed(request: Request) -> bool:
    if os.getenv("DISABLE_AUTH", "").lower() in ("1", "true", "yes"):
        return True
    origin = request.headers.get("origin", "")
    return bool(origin and origin in _bypass_origins())


async def get_current_user(request: Request, talkk_token: str | None = Cookie(default=None)) -> dict:
    if _is_bypassed(request):
        return _BYPASS_USER
    if not talkk_token:
        raise _401
    try:
        payload = decode_token(talkk_token)
    except JWTError:
        raise _401
    user = await get_user_by_id(payload["sub"])
    if not user or not user.get("is_active"):
        raise _401
    return user


async def require_viewer(user: dict = Depends(get_current_user)) -> dict:
    return user


async def require_operator(user: dict = Depends(get_current_user)) -> dict:
    if user.get("_id") == "bypass":
        return user
    if user["role"] not in ("admin", "operator"):
        raise _403
    return user


async def require_admin(user: dict = Depends(get_current_user)) -> dict:
    if user.get("_id") == "bypass":
        return user
    if user["role"] != "admin":
        raise _403
    return user
