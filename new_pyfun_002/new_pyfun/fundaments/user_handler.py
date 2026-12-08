"""Single-store PostgreSQL principals and opaque sessions.

DDL is applied by the operator, not by HTTP requests. Never store plaintext
session tokens; no module-global login state. All database failures deny.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import secrets

from .postgresql import Database


@dataclass(frozen=True)
class Principal:
    user_id: int
    name: str
    active: bool


class UserHandler:
    def __init__(self, db: Database):
        self._db = db

    async def create_session(self, principal: Principal, *, ttl_seconds: int = 3600) -> str:
        if not principal.active or ttl_seconds < 1 or ttl_seconds > 86400:
            raise PermissionError("session denied")
        token = secrets.token_urlsafe(32)
        digest = hashlib.sha256(token.encode()).digest()
        expires = datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds)
        await self._db.execute(
            "INSERT INTO hub_sessions(token_hash, user_id, expires_at) VALUES ($1,$2,$3)",
            digest, principal.user_id, expires,
        )
        return token

    async def validate(self, token: str) -> Principal | None:
        if not isinstance(token, str) or len(token) < 32:
            return None
        digest = hashlib.sha256(token.encode()).digest()
        row = await self._db.fetchrow(
            "SELECT u.id, u.name, u.active FROM hub_sessions s "
            "JOIN hub_users u ON u.id=s.user_id "
            "WHERE s.token_hash=$1 AND s.expires_at>now() AND u.active=TRUE", digest,
        )
        return Principal(row['id'], row['name'], row['active']) if row else None

    async def revoke(self, token: str) -> None:
        if not isinstance(token, str) or len(token) < 32:
            return
        await self._db.execute("DELETE FROM hub_sessions WHERE token_hash=$1", hashlib.sha256(token.encode()).digest())
