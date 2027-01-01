"""Login and current-user endpoints (v2.3.0). Roles/permissions are enforced in a later step."""
import logging
import os
import secrets
import time
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.database import get_db
from app.models.user import User
from app.services import audit
from app.services import api_tokens
from app.services.permissions import attach_scope, effective_permissions, has_permission
from app.services.security import (
    create_token, decode_claims, hash_password, password_fingerprint, verify_password,
)

logger = logging.getLogger(__name__)
router = APIRouter()


class LoginRequest(BaseModel):
    username: str
    password: str


class UserOut(BaseModel):
    id: int
    username: str
    display_name: Optional[str] = None
    role: str
    extensions: list[str] = []
    permissions: list[str] = []   # "*" means everything

    @classmethod
    def of(cls, u: User) -> "UserOut":
        return cls(id=u.id, username=u.username, display_name=u.display_name,
                   role=u.role, extensions=u.extension_list,
                   permissions=sorted(effective_permissions(u)))


async def get_current_user(
    request: Request, authorization: Optional[str] = Header(None), db: AsyncSession = Depends(get_db)
) -> User:
    token = authorization[7:] if authorization and authorization.lower().startswith("bearer ") else None
    if api_tokens.looks_like_token(token):
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            raise HTTPException(status_code=403, detail="API keys can only read data")
        key_user = await api_tokens.identity_for(db, token)
        if key_user is None:
            raise HTTPException(status_code=401, detail="Not authenticated", headers={"WWW-Authenticate": "Bearer"})
        await attach_scope(db, key_user)
        return key_user
    claims = decode_claims(token) if token else None
    user = await db.get(User, claims["sub"]) if claims else None
    # A token issued before the last password change is no longer valid
    stale = bool(claims and claims.get("pwv") and user and claims["pwv"] != password_fingerprint(user.password_hash))
    if user is None or not user.is_active or stale:
        raise HTTPException(status_code=401, detail="Not authenticated",
                            headers={"WWW-Authenticate": "Bearer"})
    await attach_scope(db, user)
    return user


def require(*permissions: str):
    """Dependency: the current user must hold at least one of the given permissions."""
    async def dependency(user: User = Depends(get_current_user)) -> User:
        if not any(has_permission(user, p) for p in permissions):
            raise HTTPException(status_code=403, detail="You do not have permission to do this")
        return user
    return dependency


# ── sign-in throttle: too many failures for one address+username pause further attempts ──
MAX_FAILED_LOGINS = 10
LOGIN_WINDOW_SECONDS = 300
_failed_logins: dict[str, list[float]] = {}
_dummy_hash: Optional[str] = None


def _throttle_key(request: Request, username: str) -> str:
    ip = request.client.host if request.client else "?"
    return f"{ip}|{username.lower()[:64]}"


def _recent_failures(key: str) -> list[float]:
    cutoff = time.monotonic() - LOGIN_WINDOW_SECONDS
    recent = [t for t in _failed_logins.get(key, []) if t > cutoff]
    if recent:
        _failed_logins[key] = recent
    else:
        _failed_logins.pop(key, None)
    return recent


def _verify_with_constant_work(user: Optional[User], password: str) -> bool:
    """Always spend one password-hash of effort so an unknown username takes as long as a wrong password."""
    global _dummy_hash
    if user is None or not user.is_active:
        if _dummy_hash is None:
            _dummy_hash = hash_password(secrets.token_hex(8))
        verify_password(password, _dummy_hash)
        return False
    return verify_password(password, user.password_hash)


@router.post("/login")
async def login(body: LoginRequest, request: Request, db: AsyncSession = Depends(get_db)):
    username = body.username.strip()
    key = _throttle_key(request, username)
    if len(_recent_failures(key)) >= MAX_FAILED_LOGINS:
        raise HTTPException(status_code=429, detail="Too many failed sign-in attempts. Please wait a few minutes and try again.")
    user = (await db.execute(select(User).where(User.username == username))).scalar_one_or_none()
    # Same error for unknown user and wrong password
    if not _verify_with_constant_work(user, body.password):
        if len(_failed_logins) > 5000:      # bound memory under a spray of random usernames:
            for stale in list(_failed_logins)[:1000]:      # drop the oldest entries, never everyone's lockouts
                _failed_logins.pop(stale, None)
        _failed_logins.setdefault(key, []).append(time.monotonic())
        await audit.record(db, user, "login_failed", request=request, username=username[:64])
        raise HTTPException(status_code=401, detail="Invalid username or password")
    _failed_logins.pop(key, None)
    user.last_login = datetime.utcnow()
    await audit.record(db, user, "login", request=request)
    return {"token": create_token(user.id, pwv=password_fingerprint(user.password_hash)), "user": UserOut.of(user)}


class PasswordChange(BaseModel):
    current_password: str
    new_password: str = Field(min_length=8)


@router.post("/change-password")
async def change_password(body: PasswordChange, request: Request, user: User = Depends(get_current_user),
                          db: AsyncSession = Depends(get_db)):
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(status_code=400, detail="Current password is incorrect")
    user.password_hash = hash_password(body.new_password)
    await audit.record(db, user, "password.change", request=request)
    # Every older sign-in just ended; hand this one back a fresh token so they stay signed in
    return {"status": "ok", "token": create_token(user.id, pwv=password_fingerprint(user.password_hash))}


@router.get("/me", response_model=UserOut)
async def me(user: User = Depends(get_current_user)):
    return UserOut.of(user)


def _write_initial_password(username: str, password: str) -> Optional[str]:
    """Save the generated first-admin password in an owner-only file (never in the log)."""
    path = os.path.join(os.getenv("DATA_DIR", "./data"), "initial_admin_password.txt")
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(f"username: {username}\npassword: {password}\n")
        return path
    except OSError:
        logger.exception("Could not save the generated admin password")
        return None


async def bootstrap_admin(session_factory: async_sessionmaker) -> Optional[str]:
    """
    On a fresh install (no users) create the first admin from ADMIN_USERNAME /
    ADMIN_PASSWORD. Without ADMIN_PASSWORD a random one is generated and written to
    DATA_DIR/initial_admin_password.txt (owner-only); the log names the file but never the password.
    Returns the generated password if one was created, else None.
    """
    async with session_factory() as db:
        if (await db.execute(select(func.count(User.id)))).scalar():
            return None
        username = os.getenv("ADMIN_USERNAME", "admin")
        password = os.getenv("ADMIN_PASSWORD")
        generated = None
        if not password:
            password = generated = secrets.token_urlsafe(12)
        db.add(User(username=username, display_name="Administrator",
                    password_hash=hash_password(password), role="admin"))
        await db.commit()
    if generated:
        path = _write_initial_password(username, generated)
        where = f"saved in {path}" if path else "could not be saved (set ADMIN_PASSWORD and recreate the data folder)"
        logger.warning(f"Created first admin '{username}' with a generated password, {where}. "
                       "Sign in, change it, then delete that file.")
    else:
        logger.info(f"Created first admin '{username}'")
    return generated
