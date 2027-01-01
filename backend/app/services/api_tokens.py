"""API keys: creation, lookup and the read-only identity a key acts as."""
import hashlib
import secrets
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.api_token import ApiToken
from app.models.user import User

PREFIX = "msk_"
TOUCH_EVERY = timedelta(minutes=5)          # last-used time is written at most this often, so reads stay read-only


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token() -> tuple[str, str, str]:
    """(key, hash, prefix). The key has 256 bits of randomness, so a plain SHA-256 is enough to store."""
    key = PREFIX + secrets.token_urlsafe(32)
    return key, hash_token(key), key[:len(PREFIX) + 4]


def looks_like_token(value: Optional[str]) -> bool:
    return bool(value) and value.startswith(PREFIX)


async def identity_for(db: AsyncSession, key: str) -> Optional[User]:
    """The acting user for a valid, unexpired key, or None. The user is never saved: it only carries rights."""
    row = (await db.execute(select(ApiToken).where(ApiToken.token_hash == hash_token(key)))).scalar_one_or_none()
    now = datetime.utcnow()
    if row is None or (row.expires_at is not None and row.expires_at <= now):
        return None
    if row.last_used_at is None or now - row.last_used_at > TOUCH_EVERY:
        row.last_used_at = now
        await db.commit()
    u = User(id=0, username=f"api:{row.name}", role="supervisor", is_active=True, can_listen=False,
             department_ids=row.department_ids or None, extensions="")
    u.is_api_token = True
    u.token_recordings = bool(row.allow_recordings)
    return u
