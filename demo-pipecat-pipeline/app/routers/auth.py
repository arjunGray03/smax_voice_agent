import logging

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel

from app.core.auth_deps import get_current_user, require_admin
from app.services.auth import (
    create_access_token, create_user, delete_user,
    get_user_by_email, list_users, update_user, verify_password,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/auth", tags=["auth"])

_COOKIE = "talkk_token"
_MAX_AGE = 8 * 60 * 60  # 8 hours


class LoginBody(BaseModel):
    email: str
    password: str


class CreateUserBody(BaseModel):
    email: str
    name: str
    password: str
    role: str


class UpdateUserBody(BaseModel):
    name: str
    role: str
    is_active: bool


@router.post("/login")
async def login(body: LoginBody, response: Response):
    user = await get_user_by_email(body.email)
    if not user or not user.get("is_active") or not verify_password(body.password, user["hashed_password"]):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")
    token = create_access_token(str(user["_id"]), user["role"])
    response.set_cookie(key=_COOKIE, value=token, httponly=True, secure=True, samesite="lax", max_age=_MAX_AGE, path="/")
    return {"ok": True, "role": user["role"], "name": user["name"]}


@router.post("/logout")
async def logout(response: Response):
    response.delete_cookie(key=_COOKIE, path="/", secure=True)
    return {"ok": True}


@router.get("/me")
async def me(user: dict = Depends(get_current_user)):
    return {"id": user["_id"], "name": user["name"], "email": user["email"], "role": user["role"]}


@router.get("/users")
async def get_users(_=Depends(require_admin)):
    return await list_users()


@router.post("/users", status_code=201)
async def add_user(body: CreateUserBody, current: dict = Depends(require_admin)):
    if body.role not in ("admin", "operator", "viewer"):
        raise HTTPException(status_code=400, detail="role must be admin, operator, or viewer")
    if await get_user_by_email(body.email):
        raise HTTPException(status_code=409, detail="Email already in use")
    return await create_user(body.email, body.name, body.password, body.role, current["_id"])


@router.put("/users/{user_id}")
async def edit_user(user_id: str, body: UpdateUserBody, _=Depends(require_admin)):
    if body.role not in ("admin", "operator", "viewer"):
        raise HTTPException(status_code=400, detail="role must be admin, operator, or viewer")
    if not await update_user(user_id, body.name, body.role, body.is_active):
        raise HTTPException(status_code=404, detail="User not found")
    return {"ok": True}


@router.delete("/users/{user_id}")
async def remove_user(user_id: str, current: dict = Depends(require_admin)):
    if user_id == current["_id"]:
        raise HTTPException(status_code=400, detail="Cannot delete your own account")
    if not await delete_user(user_id):
        raise HTTPException(status_code=404, detail="User not found")
    return {"ok": True}
